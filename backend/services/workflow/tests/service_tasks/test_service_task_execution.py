"""服务任务执行、安全边界与调用留痕测试（Kiwi 3590，03_06）。

覆盖：
- 执行器进程内 / capability 实现方式、`platform.echo` / `platform.user.lookup` 与通用能力调用；
- 入参 / 出参执行期复检、超时 / 重试 / 错误策略 / 退避 / 限流策略映射；
- 失败分层：启动 60002 回滚、推进 60009 置 `abnormal`、恢复与事件触发路径；
- 确定性 `invocation_key` 与能力调用 `Idempotency-Key` 透传；
- 脱敏截断结构化日志与指标（失败旁路不影响业务）；
- HTTP 全链装配（校验器注入注册表 + 引擎工厂注入执行器）与既有契约对齐。
"""

# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportPrivateUsage=false, reportAttributeAccessIssue=false

from __future__ import annotations

import asyncio
import inspect
import json
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from typing import Any, cast

import pytest

from bms_core.collaboration.topology import (
    DEFAULT_TOPOLOGY_TENANT,
    TopologyEntry,
    TopologySnapshot,
    register_topology_snapshot,
)
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableFrozenSet,
    ConcurrentStableList,
)
from bms_core.core.context import reset_current_user_id, set_current_user_id
from bms_core.core.exceptions import ParamError, RateLimitError, ServiceUnavailableError
from bms_core.core.roots import BaseFrameworkObject
from bms_core.core.serialization import normalize_collections
from bms_core.db.session import DbSession
from bms_core.lock.null import NullDistributedLock
from bms_core.metrics.base import BaseMetrics, MetricLabels
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest, ServiceResponse
from bms_core.services.module_registry import (
    CollaborationRecord,
    register_collaboration_records,
    register_domain_services,
)
from bms_core.workflow.base import ProcessDefinition, ProcessInstance, WorkflowAction
from bms_core.workflow.errors import WorkflowEngineError, WorkflowInstanceStartError
from bms_workflow.domains.workflow.models.instance import WfInstance
from bms_workflow.domains.workflow.repositories.instance import WfInstanceRepository
from bms_workflow.domains.workflow.repositories.task import WfTaskRepository
from bms_workflow.domains.workflow.services.engine.engine_service import WorkflowEngineService
from bms_workflow.domains.workflow.services.engine.executor import AsyncThreadRunner
from bms_workflow.domains.workflow.services.engine.snapshot import SnapshotCodec
from bms_workflow.domains.workflow.services.engine.spiff_runtime import SpiffRuntime
from bms_workflow.domains.workflow.services.event.service import WorkflowEventService
from bms_workflow.domains.workflow.services.service_task import executor as executor_module
from bms_workflow.domains.workflow.services.service_task.builtin import (
    PLATFORM_ECHO_HANDLER_KEY,
    PLATFORM_USER_LOOKUP_HANDLER_KEY,
    PlatformUserLookupHandler,
    default_service_task_registry,
)
from bms_workflow.domains.workflow.services.service_task.contracts import parse_output_mapping
from bms_workflow.domains.workflow.services.service_task.descriptors import (
    ERROR_POLICY_FAIL,
    ERROR_POLICY_RETRY,
    IMPLEMENTATION_CAPABILITY,
    IMPLEMENTATION_IN_PROCESS,
    REASON_FAILED,
    REASON_INPUT_INVALID,
    REASON_OUTPUT_INVALID,
    REASON_TIMEOUT,
    REASON_UNREGISTERED,
    ServiceTaskFieldSchema,
    ServiceTaskHandlerDescriptor,
)
from bms_workflow.domains.workflow.services.service_task.executor import (
    ServiceTaskCallRequest,
    ServiceTaskExecutor,
)
from bms_workflow.domains.workflow.services.service_task.handlers import (
    BaseServiceTaskHandler,
    CapabilityInvoker,
    ServiceTaskExecutionFailure,
    ServiceTaskHandlerContext,
    ServiceTaskInvocation,
)
from bms_workflow.domains.workflow.services.service_task.registry import ServiceTaskHandlerRegistry
from bms_workflow.domains.workflow.services.service_task.runtime import (
    ServiceTaskRuntimeContext,
    current_service_task_context,
    using_service_task_context,
)
from tests_support.collaboration import isolated_collaboration_catalogs
from tests_support.service_cases import ServiceUnitCase, WorkflowCase, WorkflowDbCase
from tests_support.shared_access import shared_session, shared_tenant_url

pytestmark = pytest.mark.kiwi_id(3590)

_NS = (
    'xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:bms="http://bms.local/schema/bpmn" '
    'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
)
_TASK = ' bms:assigneeSource="user" bms:assigneeValue="1001" bms:multiRule="any"'
_PROCESSES = "/api/v1/wf/processes"
_INSTANCES = "/api/v1/wf/instances"


def _attr(name: str, value: str) -> str:
    """构造单行扩展属性（单引号值）。"""
    return f" bms:{name}='{value}'"


def _defs(processes: str, *, extra: str = "") -> str:
    """包装 BPMN definitions。"""
    return (
        f'<bpmn:definitions {_NS} id="D_svc" targetNamespace="http://bms.local/bpmn">'
        f"{extra}{processes}</bpmn:definitions>"
    )


def _proc(pid: str, body: str, name: str = "服务任务流程") -> str:
    """包装可执行流程。"""
    return f'<bpmn:process id="{pid}" name="{name}" isExecutable="true">{body}</bpmn:process>'


def _flow(fid: str, source: str, target: str, condition: str = "") -> str:
    """构造顺序流（可选条件）。"""
    cond = (
        f'<bpmn:conditionExpression xsi:type="bpmn:tFormalExpression">{condition}</bpmn:conditionExpression>'
        if condition
        else ""
    )
    return f'<bpmn:sequenceFlow id="{fid}" sourceRef="{source}" targetRef="{target}">{cond}</bpmn:sequenceFlow>'


def _user(tid: str, name: str) -> str:
    """构造带必填审批属性的用户任务。"""
    return f'<bpmn:userTask id="{tid}" name="{name}"{_TASK}/>'


def _service_task(attrs: str) -> str:
    """构造服务任务节点。"""
    return f'<bpmn:serviceTask id="svc" name="服务任务"{attrs}/>'


def _gateway_output_xml(handler_attrs: str, condition: str) -> str:
    """服务任务 → 排他网关按输出变量分支 → 通过 / 未通过用户任务。"""
    body = (
        '<bpmn:startEvent id="s"/>'
        + _service_task(handler_attrs)
        + '<bpmn:exclusiveGateway id="gw" name="条件网关" default="f_bad"/>'
        + _user("ok", "通过")
        + _user("bad", "未通过")
        + '<bpmn:endEvent id="e_ok"/><bpmn:endEvent id="e_bad"/>'
        + _flow("f1", "s", "svc")
        + _flow("f2", "svc", "gw")
        + _flow("f3", "gw", "ok", condition)
        + _flow("f_bad", "gw", "bad")
        + _flow("f4", "ok", "e_ok")
        + _flow("f5", "bad", "e_bad")
    )
    return _defs(_proc("p_gateway_svc", body))


def _advance_xml(handler_attrs: str) -> str:
    """用户任务 → 服务任务 → 用户任务（推进期执行服务任务）。"""
    body = (
        '<bpmn:startEvent id="s"/>'
        + _user("first", "首个审批")
        + _service_task(handler_attrs)
        + _user("after", "服务后审批")
        + '<bpmn:endEvent id="e"/>'
        + _flow("f1", "s", "first")
        + _flow("f2", "first", "svc")
        + _flow("f3", "svc", "after")
        + _flow("f4", "after", "e")
    )
    return _defs(_proc("p_advance_svc", body))


def _event_xml(handler_attrs: str, condition: str) -> str:
    """消息等待事件 → 服务任务 → 排他网关分支。"""
    extra = '<bpmn:message id="Msg_evt" name="evt_msg"/>'
    body = (
        '<bpmn:startEvent id="s"/>'
        '<bpmn:intermediateCatchEvent id="wait" name="等待消息">'
        '<bpmn:messageEventDefinition messageRef="Msg_evt"/></bpmn:intermediateCatchEvent>'
        + _service_task(handler_attrs)
        + '<bpmn:exclusiveGateway id="gw" name="条件网关" default="f_bad"/>'
        + _user("ok", "已触发")
        + _user("bad", "未触发")
        + '<bpmn:endEvent id="e_ok"/><bpmn:endEvent id="e_bad"/>'
        + _flow("f1", "s", "wait")
        + _flow("f2", "wait", "svc")
        + _flow("f3", "svc", "gw")
        + _flow("f4", "gw", "ok", condition)
        + _flow("f_bad", "gw", "bad")
        + _flow("f5", "ok", "e_ok")
        + _flow("f6", "bad", "e_bad")
    )
    return _defs(_proc("p_event_svc", body), extra=extra)


def _collaboration_records() -> ConcurrentStableList[CollaborationRecord]:
    """注册测试能力目录（平台用户查询）。"""
    return ConcurrentStableList(
        (
            CollaborationRecord(
                name="platform.user.query",
                domain="user",
                kind="read",
                path="/api/v1/platform/internal/users/query",
                contract_version="0.3.0",
            ),
        )
    )


def _register_collaboration_fixture() -> None:
    """装载能力目录 / 业务域 / 拓扑快照（隔离上下文内）。"""
    register_domain_services(ConcurrentStableFrozenDict({"mdm": "mdm", "user": "platform"}))
    register_topology_snapshot(
        TopologySnapshot(
            tenant_id=DEFAULT_TOPOLOGY_TENANT,
            version=1,
            entries=ConcurrentStableFrozenDict(
                {"mdm": TopologyEntry(unit_key="mdm"), "user": TopologyEntry(unit_key="platform")}
            ),
        )
    )
    register_collaboration_records(_collaboration_records())


def _resp(payload: object, *, status_code: int = 200) -> ServiceResponse:
    """构造统一 JSON 响应。"""
    content = json.dumps(normalize_collections(payload), ensure_ascii=False).encode("utf-8")
    return ServiceResponse(status_code=status_code, content=content)


def _outputs(**fields: object) -> ConcurrentStableDict[str, object]:
    """构造并发结果映射。"""
    result: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    for key, value in fields.items():
        result.set(key, value)
    return result


def _frozen_vars(**fields: object) -> ConcurrentStableFrozenDict[str, object]:
    """构造变量冻结映射。"""
    result: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    for key, value in fields.items():
        result.set(key, value)
    return ConcurrentStableFrozenDict(result)


def _fields(*items: ServiceTaskFieldSchema) -> ConcurrentStableFrozenList[ServiceTaskFieldSchema]:
    """构造字段契约冻结列表。"""
    return ConcurrentStableFrozenList(items)


def _descriptor(
    key: str,
    *,
    inputs: ConcurrentStableFrozenList[ServiceTaskFieldSchema],
    outputs: ConcurrentStableFrozenList[ServiceTaskFieldSchema],
    implementation: str = IMPLEMENTATION_IN_PROCESS,
    capability_name: str | None = None,
    timeout_seconds: float = 5.0,
    error_policy: str = ERROR_POLICY_FAIL,
    max_retries: int = 0,
    retry_backoff_seconds: float = 0.0,
    rate_limit_per_minute: int = 0,
    sensitive_input_fields: ConcurrentStableFrozenSet[str] | None = None,
) -> ServiceTaskHandlerDescriptor:
    """构造测试处理器描述符。"""
    return ServiceTaskHandlerDescriptor(
        handler_key=key,
        name=f"测试处理器 {key}",
        implementation=implementation,
        capability_name=capability_name,
        input_fields=inputs,
        output_fields=outputs,
        timeout_seconds=timeout_seconds,
        error_policy=error_policy,
        max_retries=max_retries,
        retry_backoff_seconds=retry_backoff_seconds,
        rate_limit_per_minute=rate_limit_per_minute,
        sensitive_input_fields=sensitive_input_fields or ConcurrentStableFrozenSet(),
    )


def _request(
    handler_key: str,
    *,
    input_mapping: str = "",
    output_mapping: str = "",
    variables: ConcurrentStableFrozenDict[str, object] | None = None,
    instance_id: str = "1001",
    node_id: str = "svc",
    occurrence: int = 1,
    tenant_id: str | None = None,
) -> ServiceTaskCallRequest:
    """构造执行请求。"""
    return ServiceTaskCallRequest(
        handler_key=handler_key,
        node_id=node_id,
        instance_id=instance_id,
        occurrence=occurrence,
        input_mapping=input_mapping,
        output_mapping=output_mapping,
        variables=variables if variables is not None else _frozen_vars(),
        tenant_id=tenant_id,
    )


class _ScriptedHandler(BaseServiceTaskHandler):
    """可脚本化测试处理器（记录调用并执行动作）。"""

    def __init__(
        self,
        key: str,
        action: Callable[
            [ServiceTaskInvocation, ServiceTaskHandlerContext], Awaitable[ConcurrentStableDict[str, object]]
        ],
    ) -> None:
        self.handler_key = key
        self._action = action
        self.calls: ConcurrentStableList[ServiceTaskInvocation] = ConcurrentStableList()

    async def execute(
        self,
        invocation: ServiceTaskInvocation,
        context: ServiceTaskHandlerContext,
    ) -> ConcurrentStableDict[str, object]:
        self.calls.add(invocation)
        return await self._action(invocation, context)


class _NoopHandler(BaseServiceTaskHandler):
    """通用能力实现方式占位处理器（不被调用）。"""

    def __init__(self, key: str) -> None:
        self.handler_key = key
        self.calls = 0

    async def execute(
        self,
        invocation: ServiceTaskInvocation,
        context: ServiceTaskHandlerContext,
    ) -> ConcurrentStableDict[str, object]:
        del invocation, context
        self.calls += 1
        return ConcurrentStableDict()


class _FakeClient(BaseServiceClient):
    """服务间客户端替身：记录请求并按队列脚本响应 / 抛错 / 延迟。"""

    auto_register = False
    plugin_name = "service_task_fake"

    def __init__(self) -> None:
        self.requests: ConcurrentStableList[ServiceRequest] = ConcurrentStableList()
        self.script: ConcurrentStableList[object] = ConcurrentStableList()
        self.default: object = {"code": 0, "data": {}}

    def enqueue(self, item: object) -> None:
        self.script.add(item)

    async def call(self, request: ServiceRequest) -> ServiceResponse:
        self.requests.add(request)
        item: object = self.script.pop(0) if len(self.script) > 0 else self.default
        if callable(item):
            produced = cast("Any", item)(request)
            if inspect.isawaitable(produced):
                produced = await cast("Awaitable[object]", produced)
            item = produced
        if isinstance(item, Exception):
            raise item
        if isinstance(item, ServiceResponse):
            return item
        return _resp(item)


class _RecordingMetrics(BaseMetrics):
    """指标记录替身。"""

    auto_register = False
    plugin_name = "service_task_recording"

    def __init__(self) -> None:
        self.counters: ConcurrentStableList[tuple[str, ConcurrentStableDict[str, str]]] = ConcurrentStableList()
        self.histograms: ConcurrentStableList[tuple[str, float, ConcurrentStableDict[str, str]]] = (
            ConcurrentStableList()
        )

    async def counter(self, name: str, *, value: float = 1.0, labels: MetricLabels | None = None) -> None:
        del value
        stored: ConcurrentStableDict[str, str] = ConcurrentStableDict(labels or ConcurrentStableDict())
        self.counters.add((name, stored))

    async def gauge(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        del name, value, labels

    async def histogram(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        stored: ConcurrentStableDict[str, str] = ConcurrentStableDict(labels or ConcurrentStableDict())
        self.histograms.add((name, value, stored))


class _FailingMetrics(BaseMetrics):
    """指标失败替身（验证旁路失败不影响业务）。"""

    auto_register = False
    plugin_name = "service_task_failing"

    async def counter(self, name: str, *, value: float = 1.0, labels: MetricLabels | None = None) -> None:
        del name, value, labels
        raise RuntimeError("metrics down")

    async def gauge(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        del name, value, labels
        raise RuntimeError("metrics down")

    async def histogram(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        del name, value, labels
        raise RuntimeError("metrics down")


class _RecordingLogger(BaseFrameworkObject):
    """结构化日志记录替身。"""

    def __init__(self) -> None:
        self.events: ConcurrentStableList[tuple[str, str, ConcurrentStableDict[str, object]]] = ConcurrentStableList()

    def info(self, event: str, **fields: object) -> None:
        self.events.add(("info", event, ConcurrentStableDict(fields)))

    def warning(self, event: str, **fields: object) -> None:
        self.events.add(("warning", event, ConcurrentStableDict(fields)))


class _FailingLogger(BaseFrameworkObject):
    """写入即抛错日志替身（验证日志旁路失败不影响业务）。"""

    def info(self, event: str, **fields: object) -> None:
        del event, fields
        raise RuntimeError("log down")

    def warning(self, event: str, **fields: object) -> None:
        del event, fields
        raise RuntimeError("log down")


class _Unserializable(BaseFrameworkObject):
    """序列化即抛错对象（覆盖入参摘要异常兜底分支）。"""

    def __str__(self) -> str:
        raise RuntimeError("cannot str")


class _Toggle(BaseFrameworkObject):
    """可变布尔开关（处理器行为切换）。"""

    def __init__(self, *, fail: bool = True) -> None:
        self.fail = fail


class _ExecutorCase(ServiceUnitCase):
    """执行器单测基类：隔离能力目录并注册平台用户查询能力。"""

    async def setup_layer(self) -> None:
        await super().setup_layer()
        self._stack.enter_context(isolated_collaboration_catalogs())
        _register_collaboration_fixture()

    def _recording_logger(self) -> _RecordingLogger:
        logger = _RecordingLogger()
        self.monkeypatch.setattr(executor_module, "_LOGGER", logger)
        return logger


class TestServiceTaskExecutorUnit(_ExecutorCase):
    """执行器单测：进程内 / 能力模式 / 重试超时 / 输出映射 / 日志指标。"""

    async def test_echo_lookup_and_generic_capability_execution(self) -> None:
        """内建 echo / user.lookup 与通用 capability 实现方式执行、请求构造与输出映射。"""
        client = _FakeClient()
        executor = ServiceTaskExecutor(registry=default_service_task_registry(), client=client)
        echo = await executor.invoke(
            _request(
                PLATFORM_ECHO_HANDLER_KEY,
                input_mapping='{"value": {"$var": "amount"}}',
                output_mapping='{"echo": "mapped"}',
                variables=_frozen_vars(amount=7),
                tenant_id="tenant-9",
            )
        )
        assert echo.to_dict() == {"mapped": 7}
        default_echo = await executor.invoke(_request(PLATFORM_ECHO_HANDLER_KEY, input_mapping='{"value":"hi"}'))
        assert default_echo.to_dict() == {"echo": "hi"}
        empty_echo = await executor.invoke(_request(PLATFORM_ECHO_HANDLER_KEY))
        assert empty_echo.to_dict() == {"echo": None}

        client.enqueue({"code": 0, "data": {"list": [{"id": 7, "name": "张三", "status": "enabled"}], "total": 1}})
        lookup = await executor.invoke(
            _request(
                PLATFORM_USER_LOOKUP_HANDLER_KEY,
                input_mapping='{"user_id": 7}',
                tenant_id="tenant-9",
            )
        )
        assert lookup.to_dict() == {"found": True, "name": "张三", "status": "enabled"}
        request = client.requests[0]
        assert (request.method, request.path) == ("POST", "/api/v1/platform/internal/users/query")
        assert request.tenant_id == "tenant-9"
        assert request.policy.timeout == 5.0
        assert request.policy.max_retries == 0
        assert request.policy.circuit_breaker is True
        assert request.policy.rate_limit is None
        assert request.headers is not None and request.headers.get("Idempotency-Key") == "wf-svc:1001:svc:1"
        body = request.json_body
        assert body is not None
        assert body.get("ids") == [7]
        assert body.get("page") == 1 and body.get("size") == 1

        client.enqueue({"code": 0, "data": {"list": [], "total": 0}})
        missing = await executor.invoke(_request(PLATFORM_USER_LOOKUP_HANDLER_KEY, input_mapping='{"user_id": 8}'))
        assert missing.to_dict() == {"found": False}

        registry = ServiceTaskHandlerRegistry()
        capability_descriptor = _descriptor(
            "demo.capability",
            implementation=IMPLEMENTATION_CAPABILITY,
            capability_name="platform.user.query",
            inputs=_fields(ServiceTaskFieldSchema(name="ids", type="list", required=True)),
            outputs=_fields(
                ServiceTaskFieldSchema(name="list", type="list", required=True),
                ServiceTaskFieldSchema(name="total", type="number", required=True),
            ),
            timeout_seconds=1.5,
            error_policy=ERROR_POLICY_RETRY,
            max_retries=2,
            retry_backoff_seconds=0.01,
            rate_limit_per_minute=30,
        )
        noop = _NoopHandler("demo.capability")
        registry.register(capability_descriptor, noop)
        capability_executor = ServiceTaskExecutor(registry=registry, client=client)
        client.enqueue({"code": 0, "data": {"list": [1], "total": 1}})
        outputs = await capability_executor.invoke(
            _request("demo.capability", input_mapping='{"ids": [1]}', instance_id="9", node_id="cap", occurrence=3)
        )
        assert outputs.to_dict() == {"list": [1], "total": 1}
        assert noop.calls == 0
        cap_request = client.requests[-1]
        assert cap_request.headers is not None and cap_request.headers.get("Idempotency-Key") == "wf-svc:9:cap:3"
        assert cap_request.policy.timeout == 1.5
        assert cap_request.policy.rate_limit is not None and cap_request.policy.rate_limit.limit == 30
        assert cap_request.policy.rate_limit.window == 60

    async def test_capability_failure_classification_and_retry(self) -> None:
        """能力调用失败分类：可重试异常按策略重试；非重试失败 / 响应非法不重试。"""
        registry = ServiceTaskHandlerRegistry()
        descriptor = _descriptor(
            "demo.cap",
            implementation=IMPLEMENTATION_CAPABILITY,
            capability_name="platform.user.query",
            inputs=_fields(),
            outputs=_fields(ServiceTaskFieldSchema(name="total", type="number", required=True)),
            error_policy=ERROR_POLICY_RETRY,
            max_retries=2,
            retry_backoff_seconds=0.001,
        )
        registry.register(descriptor, _NoopHandler("demo.cap"))
        client = _FakeClient()
        executor = ServiceTaskExecutor(registry=registry, client=client)

        client.enqueue(ServiceUnavailableError("down"))
        client.enqueue({"code": 0, "data": {"total": 2}})
        outputs = await executor.invoke(_request("demo.cap"))
        assert outputs.to_dict() == {"total": 2}
        assert len(client.requests) == 2

        client.enqueue(ServiceUnavailableError("down"))
        client.enqueue(ServiceUnavailableError("down"))
        client.enqueue(ServiceUnavailableError("down"))
        with pytest.raises(WorkflowEngineError) as exhausted:
            await executor.invoke(_request("demo.cap"))
        assert _reason(exhausted.value) == REASON_FAILED
        assert len(client.requests) == 5

        for error in (RateLimitError("limited"), ParamError("bad")):
            client.enqueue(error)
            before = len(client.requests)
            with pytest.raises(WorkflowEngineError) as denied:
                await executor.invoke(_request("demo.cap"))
            assert _reason(denied.value) == REASON_FAILED
            assert len(client.requests) == before + 1

        response_cases = [
            (_resp({"code": 0, "data": {"total": 1}}, status_code=400), False),
            (_resp({"code": 0, "data": {"total": 1}}, status_code=500), True),
            (ServiceResponse(status_code=200, content=b"<"), False),
            ({"code": 9, "data": {}}, False),
            ({"code": 0, "data": []}, False),
        ]
        for item, should_retry in response_cases:
            client.enqueue(item)
            if should_retry:
                client.enqueue({"code": 0, "data": {"total": 1}})
            before = len(client.requests)
            if should_retry:
                await executor.invoke(_request("demo.cap"))
                assert len(client.requests) == before + 2
            else:
                with pytest.raises(WorkflowEngineError) as failed:
                    await executor.invoke(_request("demo.cap"))
                assert _reason(failed.value) == REASON_FAILED
                assert len(client.requests) == before + 1

        client.enqueue(TimeoutError())
        client.enqueue({"code": 0, "data": {"total": 1}})
        assert (await executor.invoke(_request("demo.cap"))).to_dict() == {"total": 1}

        client.enqueue(RuntimeError("unexpected"))
        client.enqueue({"code": 0, "data": {"total": 1}})
        assert (await executor.invoke(_request("demo.cap"))).to_dict() == {"total": 1}

        no_client = ServiceTaskExecutor(registry=registry)
        with pytest.raises(WorkflowEngineError) as missing_client:
            await no_client.invoke(_request("demo.cap"))
        assert _reason(missing_client.value) == REASON_FAILED

        self.monkeypatch.setattr(executor_module, "resolve_capability", _resolve_boom)
        with pytest.raises(WorkflowEngineError) as unresolved:
            await executor.invoke(_request("demo.cap"))
        assert _reason(unresolved.value) == REASON_FAILED

    async def test_in_process_retry_timeout_and_output_errors(self) -> None:
        """进程内处理器：重试成功 / 耗尽 / 不重试 / 超时 / 输出非法 / 日志与指标。"""
        logger = self._recording_logger()
        metrics = _RecordingMetrics()
        registry = ServiceTaskHandlerRegistry()
        calls_seen = ConcurrentStableList[int]()

        async def flaky(
            invocation: ServiceTaskInvocation, context: ServiceTaskHandlerContext
        ) -> ConcurrentStableDict[str, object]:
            del context
            calls_seen.add(invocation.attempt)
            if len(calls_seen) < 2:
                raise RuntimeError("boom")
            return _outputs(echo=f"ok-{invocation.attempt}")

        handler = _ScriptedHandler("demo.flaky", flaky)
        registry.register(
            _descriptor(
                "demo.flaky",
                inputs=_fields(),
                outputs=_fields(ServiceTaskFieldSchema(name="echo", type="string", required=True)),
                error_policy=ERROR_POLICY_RETRY,
                max_retries=2,
                retry_backoff_seconds=0.001,
            ),
            handler,
        )
        executor = ServiceTaskExecutor(registry=registry, metrics=metrics)
        assert executor._wait_budget(_request("demo.flaky")) > 2.0
        outputs = await executor.invoke(_request("demo.flaky"))
        assert outputs.to_dict() == {"echo": "ok-2"}
        assert len(handler.calls) == 2
        assert [item.attempt for item in handler.calls] == [1, 2]
        assert any(name == executor_module._LOG_EVENT_INVOKED for _kind, name, _fields in logger.events)
        event_fields = [fields for _kind, name, fields in logger.events if name == executor_module._LOG_EVENT_INVOKED][
            -1
        ]
        assert event_fields.get("handler_key") == "demo.flaky"
        assert event_fields.get("attempts") == 2
        assert event_fields.get("outcome") == "ok"
        assert "error_code" not in event_fields
        assert len(metrics.counters) == 1
        counter_name, labels = metrics.counters[0]
        assert counter_name.endswith("bms_workflow_engine_execute_total")
        assert labels.get("operation") == "service_task"
        assert labels.get("result") == "ok"
        assert labels.get("handler_key") == "demo.flaky"
        assert len(metrics.histograms) == 1

        exhausted_handler = _ScriptedHandler("demo.exhausted", _always_failure)
        registry.register(
            _descriptor(
                "demo.exhausted",
                inputs=_fields(),
                outputs=_fields(ServiceTaskFieldSchema(name="echo", type="string", required=True)),
                error_policy=ERROR_POLICY_RETRY,
                max_retries=1,
            ),
            exhausted_handler,
        )
        with pytest.raises(WorkflowEngineError) as exhausted:
            await executor.invoke(_request("demo.exhausted"))
        assert _reason(exhausted.value) == REASON_FAILED
        assert len(exhausted_handler.calls) == 2

        non_retry_handler = _ScriptedHandler("demo.nonretry", _non_retryable_failure)
        registry.register(
            _descriptor(
                "demo.nonretry",
                inputs=_fields(),
                outputs=_fields(ServiceTaskFieldSchema(name="echo", type="string", required=True)),
                error_policy=ERROR_POLICY_RETRY,
                max_retries=2,
            ),
            non_retry_handler,
        )
        with pytest.raises(WorkflowEngineError) as non_retry:
            await executor.invoke(_request("demo.nonretry"))
        assert _reason(non_retry.value) == REASON_INPUT_INVALID
        assert len(non_retry_handler.calls) == 1

        slow_handler = _ScriptedHandler("demo.slow", _slow_handler)
        registry.register(
            _descriptor(
                "demo.slow",
                inputs=_fields(),
                outputs=_fields(ServiceTaskFieldSchema(name="echo", type="string", required=True)),
                timeout_seconds=0.1,
            ),
            slow_handler,
        )
        with pytest.raises(WorkflowEngineError) as timed_out:
            await executor.invoke(_request("demo.slow"))
        assert _reason(timed_out.value) == REASON_TIMEOUT
        assert len(slow_handler.calls) == 1

        for key, output in (
            ("demo.bad_nonmap", cast("object", ["x"])),
            ("demo.bad_unknown", _outputs(unknown=1)),
            ("demo.bad_type", _outputs(echo=1)),
            ("demo.bad_missing", _outputs()),
        ):
            handler = _ScriptedHandler(key, _static_output(output))
            registry.register(
                _descriptor(
                    key,
                    inputs=_fields(),
                    outputs=_fields(ServiceTaskFieldSchema(name="echo", type="string", required=True)),
                ),
                handler,
            )
            with pytest.raises(WorkflowEngineError) as output_failed:
                await executor.invoke(_request(key))
            assert _reason(output_failed.value) == REASON_OUTPUT_INVALID
            assert len(handler.calls) == 1

        validated = parse_output_mapping(
            _descriptor(
                "demo.mapping_check",
                inputs=_fields(),
                outputs=_fields(ServiceTaskFieldSchema(name="echo", type="string", required=True)),
            ),
            '{"echo": "mapped"}',
        )
        assert validated.to_dict() == {"echo": "mapped"}
        with pytest.raises(WorkflowEngineError) as bad_mapping:
            await executor.invoke(_request("demo.nonretry", output_mapping='{"missing":"x"}'))
        assert _reason(bad_mapping.value) in (REASON_INPUT_INVALID, REASON_OUTPUT_INVALID)

    async def test_input_invalid_unregistered_and_masking(self) -> None:
        """入参非法 / 未登记不调用处理器；敏感入参脱敏截断；指标与日志异常旁路。"""
        logger = self._recording_logger()
        metrics = _RecordingMetrics()
        registry = ServiceTaskHandlerRegistry()
        handler = _ScriptedHandler(
            "demo.secret",
            _echo_secret,
        )
        registry.register(
            _descriptor(
                "demo.secret",
                inputs=_fields(
                    ServiceTaskFieldSchema(name="secret", type="string", required=True),
                    ServiceTaskFieldSchema(name="plain", type="string", required=False),
                ),
                outputs=_fields(ServiceTaskFieldSchema(name="echo", type="string", required=True)),
                sensitive_input_fields=ConcurrentStableFrozenSet({"secret"}),
            ),
            handler,
        )
        executor = ServiceTaskExecutor(registry=registry, metrics=metrics)
        outputs = await executor.invoke(
            _request("demo.secret", input_mapping='{"secret":"s3cr3t","plain":"' + "p" * 600 + '"}')
        )
        assert outputs.to_dict() == {"echo": "ok"}
        event_fields = [fields for _kind, name, fields in logger.events if name == executor_module._LOG_EVENT_INVOKED][
            -1
        ]
        preview = str(event_fields.get("input_preview"))
        assert "s3cr3t" not in preview
        assert len(preview) <= 512
        assert event_fields.get("input_keys") == ["secret", "plain"]

        invalid_cases = [
            _request("demo.secret", input_mapping="{bad"),
            _request("demo.secret", input_mapping='{"secret": 1}'),
            _request("demo.secret", input_mapping='{"hidden": "x"}'),
            _request("demo.secret", input_mapping=""),
        ]
        for request in invalid_cases:
            before = len(handler.calls)
            with pytest.raises(WorkflowEngineError) as failed:
                await executor.invoke(request)
            assert _reason(failed.value) == REASON_INPUT_INVALID
            assert len(handler.calls) == before

        for request in (_request(""), _request("missing.handler")):
            with pytest.raises(WorkflowEngineError) as unregistered:
                await executor.invoke(request)
            assert _reason(unregistered.value) == REASON_UNREGISTERED
        unregistered_fields = [
            fields
            for kind, name, fields in logger.events
            if kind == "warning" and name == executor_module._LOG_EVENT_INVOKED
        ][-1]
        assert unregistered_fields.get("attempts") == 0
        assert unregistered_fields.get("input_keys") == []

        unserializable = _Unserializable()
        descriptor = registry.get_handler("demo.secret")
        assert descriptor is not None
        preview = executor_module._masked_preview(
            descriptor,
            _outputs(plain=unserializable),
        )
        assert preview == "<unserializable>"

        self.monkeypatch.setattr(executor_module, "_LOGGER", _FailingLogger())
        failing_metrics = ServiceTaskExecutor(registry=registry, metrics=_FailingMetrics())
        assert (await failing_metrics.invoke(_request("demo.secret", input_mapping='{"secret":"x"}'))).to_dict() == {
            "echo": "ok"
        }
        with pytest.raises(WorkflowEngineError):
            await failing_metrics.invoke(_request("demo.secret", input_mapping="{bad"))
        assert ServiceTaskExecutor(registry=registry).client is None
        assert ServiceTaskExecutor(registry=registry).registry is registry

        self.monkeypatch.setattr(executor_module, "_LOGGER", logger)
        assert current_service_task_context() is None
        no_context_executor = ServiceTaskExecutor(registry=registry)
        with pytest.raises(WorkflowEngineError) as no_context:
            no_context_executor.invoke_from_engine(_request("demo.secret", input_mapping='{"secret":"x"}'))
        assert _reason(no_context.value) == REASON_FAILED

    async def test_invoke_from_engine_bridge_timeout_and_metric_budget(self) -> None:
        """线程桥接成功 / 超时分支与等待预算计算。"""
        logger = self._recording_logger()
        executor = ServiceTaskExecutor(registry=default_service_task_registry())
        request = _request(PLATFORM_ECHO_HANDLER_KEY, input_mapping='{"value": "bridged"}')
        loop = asyncio.get_running_loop()
        with using_service_task_context(
            executor=executor,
            event_loop=loop,
            instance_id="1001",
            tenant_id="tenant-1",
        ):
            current = current_service_task_context()
            assert current is not None
            assert current.tenant_id == "tenant-1"
            result = await asyncio.to_thread(executor.invoke_from_engine, request)
            assert result.to_dict() == {"echo": "bridged"}

            clock = executor._wait_budget(_request("unknown.key"))
            assert clock == 2.0
            assert executor._wait_budget(request) > 2.0

            slow_registry = ServiceTaskHandlerRegistry()
            slow_registry.register(
                _descriptor(
                    "demo.bridge_slow",
                    inputs=_fields(),
                    outputs=_fields(ServiceTaskFieldSchema(name="echo", type="string", required=True)),
                    timeout_seconds=0.5,
                ),
                _ScriptedHandler("demo.bridge_slow", _slow_handler),
            )
            slow_executor = ServiceTaskExecutor(registry=slow_registry)

            def _budget(_request: ServiceTaskCallRequest) -> float:
                del _request
                return 0.01

            self.monkeypatch.setattr(slow_executor, "_wait_budget", _budget)
            with pytest.raises(WorkflowEngineError) as timed_out:
                await asyncio.to_thread(slow_executor.invoke_from_engine, _request("demo.bridge_slow"))
            assert _reason(timed_out.value) == REASON_TIMEOUT
        assert logger.events.to_list()  # 至少记录一次调用日志

    async def test_handler_context_capability_authorization_and_lookup_validation(self) -> None:
        """处理器上下文能力授权边界与用户查询处理器入参 / 响应校验分支。"""
        calls: ConcurrentStableList[str] = ConcurrentStableList()

        async def invoker(
            name: str, payload: ConcurrentStableFrozenDict[str, object]
        ) -> ConcurrentStableDict[str, object]:
            del payload
            calls.add(name)
            return _outputs(ok=True)

        unauthorized = ServiceTaskHandlerContext(
            invoke_capability=invoker,
            capability_name=None,
            allowed_capabilities=ConcurrentStableFrozenSet({"platform.user.query"}),
        )
        with pytest.raises(ServiceTaskExecutionFailure) as denied:
            await unauthorized.call_capability("platform.user.query", payload=ConcurrentStableFrozenDict({"a": 1}))
        assert denied.value.reason == REASON_FAILED and denied.value.retryable is False

        wrong = ServiceTaskHandlerContext(
            invoke_capability=invoker,
            capability_name="platform.user.query",
            allowed_capabilities=ConcurrentStableFrozenSet({"platform.user.query"}),
        )
        with pytest.raises(ServiceTaskExecutionFailure):
            await wrong.call_capability("other.cap", payload=ConcurrentStableFrozenDict())
        allowed = ServiceTaskHandlerContext(
            invoke_capability=invoker,
            capability_name="platform.user.query",
            allowed_capabilities=ConcurrentStableFrozenSet({"platform.user.query"}),
        )
        result = await allowed.call_capability("platform.user.query", payload=ConcurrentStableFrozenDict({"a": 1}))
        assert result.to_dict() == {"ok": True}
        assert calls.to_list() == ["platform.user.query"]

        lookup_errors: ConcurrentStableList[tuple[object, str]] = ConcurrentStableList(
            (
                (1.5, REASON_INPUT_INVALID),
                (0, REASON_INPUT_INVALID),
                (True, REASON_INPUT_INVALID),
                ("7", REASON_INPUT_INVALID),
            )
        )
        for payload, expected in lookup_errors:

            async def invoker_payload(
                name: str,
                body: ConcurrentStableFrozenDict[str, object],
                *,
                payload_value: object = payload,
            ) -> ConcurrentStableDict[str, object]:
                del name, body, payload_value
                return _outputs(ok=True)

            async def invoker_plain(
                name: str,
                body: ConcurrentStableFrozenDict[str, object],
                _fn: Any = invoker_payload,
            ) -> ConcurrentStableDict[str, object]:
                return await _fn(name, body)

            context = ServiceTaskHandlerContext(
                invoke_capability=invoker_plain,
                capability_name="platform.user.query",
                allowed_capabilities=ConcurrentStableFrozenSet({"platform.user.query"}),
            )
            invocation = ServiceTaskInvocation(
                handler_key=PLATFORM_USER_LOOKUP_HANDLER_KEY,
                instance_id="1",
                node_id="svc",
                invocation_key="k",
                inputs=_outputs(user_id=payload),
            )
            with pytest.raises(ServiceTaskExecutionFailure) as failed:
                await PlatformUserLookupHandler().execute(invocation, context)
            assert failed.value.reason == expected

        bad_responses: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList(
            (
                _outputs(),
                _outputs(list=[1]),
                _outputs(list=[{"name": 1, "status": "enabled"}]),
            )
        )
        for data in bad_responses:
            context = ServiceTaskHandlerContext(
                invoke_capability=_invoker_for(data),
                capability_name="platform.user.query",
                allowed_capabilities=ConcurrentStableFrozenSet({"platform.user.query"}),
            )
            invocation = ServiceTaskInvocation(
                handler_key=PLATFORM_USER_LOOKUP_HANDLER_KEY,
                instance_id="1",
                node_id="svc",
                invocation_key="k",
                inputs=_outputs(user_id=1),
            )
            with pytest.raises(ServiceTaskExecutionFailure) as failed:
                await PlatformUserLookupHandler().execute(invocation, context)
            assert failed.value.reason == REASON_FAILED
        runtime_context = ServiceTaskRuntimeContext(
            executor=ServiceTaskExecutor(registry=default_service_task_registry()),
            event_loop=cast("Any", None),
            instance_id="1",
            tenant_id="tenant-1",
        )
        assert runtime_context.tenant_id == "tenant-1"
        default_invocation = ServiceTaskInvocation(
            handler_key="k",
            instance_id="1",
            node_id="svc",
            invocation_key="key",
        )
        assert default_invocation.inputs == ConcurrentStableDict()
        default_request = ServiceTaskCallRequest(handler_key="k", node_id="svc", instance_id="1", occurrence=1)
        assert default_request.variables == ConcurrentStableFrozenDict()


def _invoker_for(value: ConcurrentStableDict[str, object]) -> CapabilityInvoker:
    """构造固定返回指定映射的能力调用器（避免循环变量晚绑定）。"""

    async def _invoke(
        capability_name: str,
        payload: ConcurrentStableFrozenDict[str, object],
    ) -> ConcurrentStableDict[str, object]:
        del capability_name, payload
        return value

    return _invoke


def _reason(error: Exception) -> str:
    """读取业务异常 data.reason。"""
    data: object = getattr(error, "data", None)
    assert data is not None
    return str(cast("Mapping[str, object]", data).get("reason"))


def _resolve_boom(name: str) -> object:
    """能力解析失败替身。"""
    del name
    raise ParamError("capability missing")


async def _always_failure(
    invocation: ServiceTaskInvocation, context: ServiceTaskHandlerContext
) -> ConcurrentStableDict[str, object]:
    del invocation, context
    raise RuntimeError("always")


async def _non_retryable_failure(
    invocation: ServiceTaskInvocation, context: ServiceTaskHandlerContext
) -> ConcurrentStableDict[str, object]:
    del invocation, context
    raise ServiceTaskExecutionFailure(REASON_INPUT_INVALID, "bad", retryable=False)


async def _slow_handler(
    invocation: ServiceTaskInvocation, context: ServiceTaskHandlerContext
) -> ConcurrentStableDict[str, object]:
    del invocation, context
    await asyncio.Event().wait()
    return _outputs(echo="slow")


def _static_output(
    value: object,
) -> Callable[[ServiceTaskInvocation, ServiceTaskHandlerContext], Awaitable[ConcurrentStableDict[str, object]]]:
    """返回固定输出的异步动作。"""

    async def _action(
        invocation: ServiceTaskInvocation, context: ServiceTaskHandlerContext
    ) -> ConcurrentStableDict[str, object]:
        del invocation, context
        return cast("ConcurrentStableDict[str, object]", value)

    return _action


async def _echo_secret(
    invocation: ServiceTaskInvocation,
    context: ServiceTaskHandlerContext,
) -> ConcurrentStableDict[str, object]:
    del invocation, context
    return _outputs(echo="ok")


@asynccontextmanager
async def _open_session() -> AsyncGenerator[DbSession]:
    """打开租户库会话（共享测试库）。"""
    async with shared_session(shared_tenant_url(), read_only=False) as session:
        yield cast("DbSession", session)


class _ExecDbCase(WorkflowDbCase):
    """服务任务库级用例基类。"""

    async def setup_layer(self) -> None:
        await super().setup_layer()
        self._stack.enter_context(isolated_collaboration_catalogs())
        _register_collaboration_fixture()
        self._runners: ConcurrentStableList[AsyncThreadRunner] = ConcurrentStableList()
        self._token = set_current_user_id(self.user_id())

    async def cleanup_layer(self) -> None:
        reset_current_user_id(self._token)
        for runner in self._runners.to_list():
            await runner.aclose()
        await super().cleanup_layer()

    def _engine(
        self,
        *,
        service_tasks: ServiceTaskExecutor | None = None,
        metrics: BaseMetrics | None = None,
    ) -> WorkflowEngineService:
        runner = AsyncThreadRunner(max_workers=2)
        self._runners.add(runner)
        return WorkflowEngineService(
            sessions=_open_session,
            runtime=SpiffRuntime(),
            codec=SnapshotCodec(),
            runner=runner,
            timeout_seconds=10.0,
            lock=NullDistributedLock(),
            metrics=metrics,
            service_tasks=service_tasks,
        )

    def _executor(
        self, *, registry: ServiceTaskHandlerRegistry | None = None, client: BaseServiceClient | None = None
    ) -> ServiceTaskExecutor:
        return ServiceTaskExecutor(
            registry=registry if registry is not None else default_service_task_registry(),
            client=client,
        )

    async def _deploy(self, engine: WorkflowEngineService, suffix: str, xml: str) -> str:
        key = self.slug(suffix)
        await engine.deploy(ProcessDefinition(definition_key=key, bpmn_xml=xml))
        return key

    async def _start(
        self,
        engine: WorkflowEngineService,
        key: str,
        suffix: str,
        *,
        variables: ConcurrentStableDict[str, object] | None = None,
    ) -> ProcessInstance:
        return await engine.start(
            key,
            business_type="test_bill",
            business_id=self.slug(suffix),
            variables=variables,
        )

    async def _pending_ids(self, instance_id: int) -> ConcurrentStableList[int]:
        async with _open_session() as session:
            rows = await WfTaskRepository(session).list_pending_for_instance(instance_id)
            return ConcurrentStableList(int(row.id) for row in rows)

    async def _row(self, instance_id: int) -> WfInstance | None:
        async with _open_session() as session:
            return await WfInstanceRepository(session).get(instance_id)

    async def _business_rows(self, business_id: str) -> ConcurrentStableList[WfInstance]:
        async with _open_session() as session:
            rows = await WfInstanceRepository(session).list_by_business("test_bill", business_id)
            return ConcurrentStableList(rows)

    async def _approve_first(self, engine: WorkflowEngineService, instance_id: int) -> ProcessInstance:
        pending = await self._pending_ids(instance_id)
        assert pending, "实例当前无可审批待办"
        return await engine.complete_task(str(pending.to_list()[0]), action=WorkflowAction.APPROVE, variables=None)

    async def _finish_all(self, engine: WorkflowEngineService, instance: ProcessInstance) -> ProcessInstance:
        current = instance
        while current.status == "running":
            current = await self._approve_first(engine, int(current.process_id))
        return current


class TestServiceTaskEngineExecution(_ExecDbCase):
    """库级端到端：样例输出映射、推进 / 恢复 / 事件路径与失败分层。"""

    async def test_echo_gateway_output_mapping_and_advance(self) -> None:
        """platform.echo 输出经 outputMapping / 默认同名写回并驱动网关分支推进至完成。"""
        engine = self._engine()
        mapped_xml = _gateway_output_xml(
            _attr("handlerKey", PLATFORM_ECHO_HANDLER_KEY)
            + _attr("inputMapping", '{"value":{"$var":"amount"}}')
            + _attr("outputMapping", '{"echo":"mapped_echo"}'),
            "mapped_echo == 7",
        )
        mapped_key = await self._deploy(engine, "echo_mapped", mapped_xml)
        started = await self._start(
            engine,
            mapped_key,
            "echo_mapped_biz",
            variables=ConcurrentStableDict({"amount": 7}),
        )
        assert started.status == "running"
        assert started.current_node == "ok"
        finished = await self._finish_all(engine, started)
        assert finished.status == "finished"

        default_xml = _gateway_output_xml(
            _attr("handlerKey", PLATFORM_ECHO_HANDLER_KEY) + _attr("inputMapping", '{"value":3}'),
            "echo == 3",
        )
        default_key = await self._deploy(engine, "echo_default", default_xml)
        default_started = await self._start(engine, default_key, "echo_default_biz")
        assert default_started.status == "running" and default_started.current_node == "ok"

    async def test_user_lookup_capability_end_to_end_and_start_failure(self) -> None:
        """platform.user.lookup 经能力契约命中 / 未命中分支；能力失败在启动期 60002 回滚无实例。"""
        client = _FakeClient()
        executor = self._executor(client=client)
        engine = self._engine(service_tasks=executor)
        xml = _gateway_output_xml(
            _attr("handlerKey", PLATFORM_USER_LOOKUP_HANDLER_KEY)
            + _attr("inputMapping", '{"user_id":{"$var":"uid"}}')
            + _attr("outputMapping", '{"found":"hit","name":"username"}'),
            "hit",
        )
        key = await self._deploy(engine, "lookup_flow", xml)
        client.enqueue({"code": 0, "data": {"list": [{"id": 7, "name": "张三", "status": "enabled"}], "total": 1}})
        hit = await self._start(engine, key, "lookup_hit", variables=ConcurrentStableDict({"uid": 7}))
        assert hit.status == "running" and hit.current_node == "ok"
        assert len(client.requests) == 1
        request = client.requests[0]
        assert request.headers is not None and request.headers.get("Idempotency-Key") is not None
        assert "wf-svc:" in str(request.headers.get("Idempotency-Key"))

        client.enqueue({"code": 0, "data": {"list": [], "total": 0}})
        missing = await self._start(engine, key, "lookup_miss", variables=ConcurrentStableDict({"uid": 8}))
        assert missing.status == "running" and missing.current_node == "bad"

        client.enqueue(ServiceUnavailableError("down"))
        biz = self.slug("lookup_fail_biz")
        with pytest.raises(WorkflowInstanceStartError) as failed:
            await engine.start(
                key,
                business_type="test_bill",
                business_id=biz,
                variables=ConcurrentStableDict({"uid": 9}),
            )
        assert _reason(failed.value) == REASON_FAILED
        assert list(await self._business_rows(biz)) == []

    async def test_start_failure_reasons_rollback(self) -> None:
        """启动期未登记 / 入参非法 / 处理器失败映射 60002 且无实例残留。"""
        registry = ServiceTaskHandlerRegistry()
        failing = _ScriptedHandler("demo.fail", _always_failure)
        registry.register(
            _descriptor(
                "demo.fail",
                inputs=_fields(),
                outputs=_fields(ServiceTaskFieldSchema(name="echo", type="string", required=True)),
            ),
            failing,
        )
        engine = self._engine(service_tasks=self._executor(registry=registry))
        key = await self._deploy(
            engine,
            "start_fail",
            _gateway_output_xml(_attr("handlerKey", "demo.fail"), "True"),
        )
        biz_fail = self.slug("start_fail_biz")
        with pytest.raises(WorkflowInstanceStartError) as failed:
            await engine.start(key, business_type="test_bill", business_id=biz_fail)
        assert _reason(failed.value) == REASON_FAILED
        assert list(await self._business_rows(biz_fail)) == []

        unregistered_key = await self._deploy(
            engine,
            "start_unregistered",
            _gateway_output_xml(_attr("handlerKey", "missing.handler"), "True"),
        )
        biz_missing = self.slug("start_unregistered_biz")
        with pytest.raises(WorkflowInstanceStartError) as missing:
            await engine.start(unregistered_key, business_type="test_bill", business_id=biz_missing)
        assert _reason(missing.value) == REASON_UNREGISTERED
        assert list(await self._business_rows(biz_missing)) == []

        invalid_key = await self._deploy(
            engine,
            "start_input_invalid",
            _gateway_output_xml(
                _attr("handlerKey", "demo.fail") + _attr("inputMapping", '{"unknown": "bad"}'),
                "True",
            ),
        )
        biz_invalid = self.slug("start_input_invalid_biz")
        with pytest.raises(WorkflowInstanceStartError) as invalid:
            await engine.start(invalid_key, business_type="test_bill", business_id=biz_invalid)
        assert _reason(invalid.value) == REASON_INPUT_INVALID
        assert list(await self._business_rows(biz_invalid)) == []

    async def test_advance_failure_marks_abnormal_and_retry_after_resume(self) -> None:
        """推进期服务任务失败置 abnormal（60009 + reason）；恢复后重试成功并保持 invocation_key 稳定。"""
        toggle = _Toggle(fail=True)
        registry = ServiceTaskHandlerRegistry()

        async def action(
            invocation: ServiceTaskInvocation, context: ServiceTaskHandlerContext
        ) -> ConcurrentStableDict[str, object]:
            del invocation, context
            if toggle.fail:
                raise RuntimeError("boom")
            return _outputs(echo="ok")

        handler = _ScriptedHandler("demo.toggle", action)
        registry.register(
            _descriptor(
                "demo.toggle",
                inputs=_fields(),
                outputs=_fields(ServiceTaskFieldSchema(name="echo", type="string", required=True)),
            ),
            handler,
        )
        engine = self._engine(service_tasks=self._executor(registry=registry))
        key = await self._deploy(engine, "advance_fail", _advance_xml(_attr("handlerKey", "demo.toggle")))
        started = await self._start(engine, key, "advance_fail_biz")
        instance_id = int(started.process_id)
        assert started.status == "running" and started.current_node == "first"
        pending = await self._pending_ids(instance_id)
        with pytest.raises(WorkflowEngineError) as failed:
            await engine.complete_task(str(pending.to_list()[0]), action=WorkflowAction.APPROVE, variables=None)
        assert _reason(failed.value) == REASON_FAILED
        row = await self._row(instance_id)
        assert row is not None
        assert row.status == "abnormal"
        assert REASON_FAILED in str(row.abnormal_reason)
        assert len(handler.calls) == 1

        toggle.fail = False
        resumed = await engine.resume_instance(
            str(instance_id),
            operator_id=self.user_id(),
            idempotency_key=self.slug("resume_after_svc_fail"),
        )
        assert resumed.status == "running"
        progressed = await self._approve_first(engine, instance_id)
        assert progressed.status == "running" and progressed.current_node == "after"
        finished = await self._approve_first(engine, instance_id)
        assert finished.status == "finished"
        assert len(handler.calls) == 2
        assert handler.calls[0].invocation_key == handler.calls[1].invocation_key
        assert handler.calls[0].node_id == "svc"

    async def test_event_trigger_executes_service_task(self) -> None:
        """消息触发唤醒等待后执行服务任务并写回输出，继续推进到用户任务。"""
        engine = self._engine()
        xml = _event_xml(
            _attr("handlerKey", PLATFORM_ECHO_HANDLER_KEY)
            + _attr("inputMapping", '{"value":"evt"}')
            + _attr("outputMapping", '{"echo":"mapped"}'),
            "mapped == 'evt'",
        )
        key = await self._deploy(engine, "event_svc", xml)
        business_id = self.slug("event_svc_biz")
        started = await engine.start(key, business_type="test_bill", business_id=business_id)
        assert started.status == "running" and started.current_node == ""
        event_service = WorkflowEventService(engine=engine)
        result = await event_service.trigger_event(
            "message",
            "evt_msg",
            correlation_key=business_id,
            idempotency_key=self.slug("event_svc_idem"),
        )
        assert result.status == "triggered" and result.triggered == 1
        row = await self._row(int(started.process_id))
        assert row is not None and row.current_node_id == "ok"
        assert row.status == "running"
        task_rows = await self._pending_ids(int(started.process_id))
        assert len(task_rows) == 1
        finished = await engine.complete_task(
            str(task_rows.to_list()[0]), action=WorkflowAction.APPROVE, variables=None
        )
        assert finished.status == "finished"


class TestServiceTaskHttpIntegration(WorkflowCase):
    """HTTP 全链：保存校验注入默认注册表 + 引擎工厂注入执行器。"""

    async def test_save_deploy_start_echo_flow_and_invalid_handler_rejected(self) -> None:
        """合法服务任务保存 / 发布 / 启动执行 echo 进入下一用户任务；未登记处理器保存被拒 60006。"""
        key = self.slug("svc_http")
        xml = _defs(
            _proc(
                "p_http_svc",
                '<bpmn:startEvent id="s"/>'
                + _service_task(
                    _attr("handlerKey", PLATFORM_ECHO_HANDLER_KEY)
                    + _attr("inputMapping", '{"value":"hi"}')
                    + _attr("outputMapping", '{"echo":"mapped"}')
                )
                + _user("after", "后续审批")
                + '<bpmn:endEvent id="e"/>'
                + _flow("f1", "s", "svc")
                + _flow("f2", "svc", "after")
                + _flow("f3", "after", "e"),
            )
        )
        saved = await self.http.post(_PROCESSES, json={"definition_key": key, "bpmn_xml": xml})
        self.assert_no_error(saved)
        deployed = await self.http.post(f"{_PROCESSES}/{key}/deploy")
        self.assert_no_error(deployed)
        started = await self.http.post(
            _INSTANCES,
            json={
                "definition_key": key,
                "business_type": "test_bill",
                "business_id": self.slug("svc_http_biz"),
                "variables": {},
            },
            headers={"Idempotency-Key": self.slug("svc_http_start")},
        )
        self.assert_no_error(started)
        data = started.json()["data"]
        assert data["status"] == "running"
        assert data["current_node_id"] == "after" and data["current_node_name"] == "后续审批"

        bad_key = self.slug("svc_http_bad")
        bad_xml = _defs(
            _proc(
                "p_http_bad",
                '<bpmn:startEvent id="s"/>'
                + _service_task(_attr("handlerKey", "missing.handler"))
                + '<bpmn:endEvent id="e"/>'
                + _flow("f1", "s", "svc")
                + _flow("f2", "svc", "e"),
            )
        )
        rejected = await self.http.post(_PROCESSES, json={"definition_key": bad_key, "bpmn_xml": bad_xml})
        body = rejected.json()
        assert rejected.status_code == 200 and body["code"] == 60006
        assert body["data"]["errors"][0]["code"] == "SERVICE_HANDLER_UNREGISTERED"
        assert body["data"]["errors"][0]["elementId"] == "svc"

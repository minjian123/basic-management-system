"""服务任务处理器执行器（03_06）：执行期复检、能力契约调用、超时重试、幂等键、日志与指标。

流程（主事件循环内异步执行，由引擎线程经 `invoke_from_engine` 桥接）：
1. 描述符复检（未登记 `service_task_unregistered`，不调用）；
2. 入参映射复检 + `$var` 变量解析 + 类型复检（`service_task_input_invalid`）；
3. 按描述符策略执行：
   - `in_process`：`BaseServiceTaskHandler.execute`（超时保护，嵌套能力调用经受控上下文）；
   - `capability`：`resolve_capability` + `build_capability_request` + `BaseServiceClient.call`
     （统一服务 JWT 鉴权、超时、熔断、可选限流；幂等键作为 `Idempotency-Key` 可选请求头透传）；
4. 超时 / 失败按 `error_policy` + `max_retries` + `retry_backoff_seconds` 重试；输入 / 输出 / 未登记不重试；
5. 出参对象按描述符 `output_fields` 复检并按 `outputMapping` / 默认同名映射为流程变量；
6. 每次调用结束写结构化日志（脱敏截断入参摘要）并记复用引擎指标；不新增表 / 不写业务表。
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import cast

from bms_core.collaboration.grant import granted_scopes
from bms_core.collaboration.request import build_capability_request
from bms_core.collaboration.resolver import resolve_capability
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenSet,
    ConcurrentStableList,
)
from bms_core.core.config import get_settings
from bms_core.core.exceptions import ParamError, RateLimitError, ServiceUnavailableError
from bms_core.core.logging import get_logger, mask_sensitive
from bms_core.core.objects import BaseValueObject
from bms_core.core.roots import BaseFrameworkObject
from bms_core.core.serialization import normalize_collections, stable_json_dumps
from bms_core.metrics.base import BaseMetrics
from bms_core.ratelimit.base import RateLimitRule
from bms_core.servicecall.base import BaseServiceClient, ServiceCallPolicy
from bms_core.workflow.errors import WORKFLOW_ENGINE_ERROR, WorkflowEngineError
from bms_workflow.domains.workflow.services.service_task.contracts import (
    apply_output_mapping,
    parse_json_mapping,
    parse_output_mapping,
    resolve_input_mapping,
    validate_outputs,
)
from bms_workflow.domains.workflow.services.service_task.descriptors import (
    ERROR_POLICY_RETRY,
    IMPLEMENTATION_CAPABILITY,
    MAX_TIMEOUT_SECONDS,
    REASON_FAILED,
    REASON_TIMEOUT,
    REASON_UNREGISTERED,
    ServiceTaskHandlerDescriptor,
)
from bms_workflow.domains.workflow.services.service_task.handlers import (
    BaseServiceTaskHandler,
    CapabilityInvoker,
    ServiceTaskExecutionFailure,
    ServiceTaskHandlerContext,
    ServiceTaskInvocation,
)
from bms_workflow.domains.workflow.services.service_task.registry import (
    RegisteredServiceTaskHandler,
    ServiceTaskHandlerRegistry,
)
from bms_workflow.domains.workflow.services.service_task.runtime import current_service_task_context

__all__ = ["ServiceTaskCallRequest", "ServiceTaskExecutor"]

_LOGGER = get_logger("bms.workflow.service_task")
"""服务任务结构化日志通道（测试可替换为记录替身）。"""

_PREVIEW_MAX_CHARS = 512
"""脱敏入参摘要最大字符数。"""

_DETAIL_MAX_CHARS = 256
"""失败描述 / 异常诊断最大字符数。"""

_LOG_EVENT_INVOKED = "workflow_service_task_invoked"
"""调用结束结构化日志事件名。"""

_LOG_EVENT_METRICS_FAILED = "workflow_service_task_metrics_failed"
"""指标记录失败日志事件名。"""

_CAPABILITY_EXTRA_WAIT_SECONDS = 0.2
"""能力调用外层等待（超时保护）附加余量秒数。"""


def _empty_variables() -> ConcurrentStableFrozenDict[str, object]:
    """构造空变量映射默认值（dataclass 默认工厂类型推断）。

    Returns:
        ConcurrentStableFrozenDict[str, object]: 空冻结映射。
    """
    return ConcurrentStableFrozenDict()


@dataclass(frozen=True)
class ServiceTaskCallRequest(BaseValueObject):
    """服务任务执行请求（引擎线程 → 执行器；值对象）。"""

    handler_key: str
    """处理器键（`bms:handlerKey`）。"""

    node_id: str
    """BPMN 服务任务节点标识。"""

    instance_id: str
    """流程实例主键字符串（缺失空串）。"""

    occurrence: int
    """节点在快照中的进入序号（1 起；用于确定性幂等键）。"""

    input_mapping: str = ""
    """入参映射原始 JSON 文本（空串按空对象）。"""

    output_mapping: str = ""
    """出参映射原始 JSON 文本（空串按空对象 / 默认同名）。"""

    variables: ConcurrentStableFrozenDict[str, object] = field(default_factory=_empty_variables)
    """任务数据与流程数据合并映射（入参 `$var` 解析来源）。"""

    tenant_id: str | None = None
    """调用方租户主键（能力调用随服务 JWT 透传；可空）。"""


def _engine_error(
    *,
    reason: str,
    detail: str,
    handler_key: str,
    node_id: str,
    instance_id: str,
) -> WorkflowEngineError:
    """构造服务任务引擎失败异常（60009 + reason + 标识；不含输入 / 输出原文）。

    Args:
        reason: 失败原因（五个 `service_task_*` 之一）。
        detail: 中文失败描述。
        handler_key: 处理器键。
        node_id: 节点标识。
        instance_id: 实例主键字符串。

    Returns:
        WorkflowEngineError: 60009 引擎异常。
    """
    data: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    data.set("reason", reason)
    data.set("handler_key", handler_key)
    data.set("node_id", node_id)
    data.set("instance_id", instance_id)
    data.set("detail", detail[:256])
    return WorkflowEngineError("服务任务执行失败", data=normalize_collections(data))


def _masked_tree(
    value: object,
    *,
    sensitive: ConcurrentStableFrozenSet[str],
) -> object:
    """递归遮蔽敏感键值（映射 / 数组递归；非 JSON 容器原样返回）。

    Args:
        value: 待处理值。
        sensitive: 敏感字段名集合。

    Returns:
        object: 遮蔽后的副本。
    """
    if isinstance(value, Mapping):
        mapping = cast("Mapping[object, object]", value)
        masked: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        for key, item in mapping.items():
            key_text = str(key)
            if key_text in sensitive:
                masked.set(key_text, "***")
            else:
                masked.set(key_text, _masked_tree(item, sensitive=sensitive))
        return masked
    if isinstance(value, (list, tuple)):
        items = cast("list[object] | tuple[object, ...]", value)
        masked_items: ConcurrentStableList[object] = ConcurrentStableList()
        for item in items:
            masked_items.add(_masked_tree(item, sensitive=sensitive))
        return masked_items
    return value


def _masked_preview(
    descriptor: ServiceTaskHandlerDescriptor,
    inputs: ConcurrentStableDict[str, object],
) -> str:
    """构造脱敏且截断的入参摘要（≤512 字符；序列化失败返回占位）。

    Args:
        descriptor: 处理器描述符（取 `sensitive_input_fields`）。
        inputs: 入参映射（原始或解析后）。

    Returns:
        str: JSON 摘要字符串（已脱敏 / 截断）。
    """
    try:
        masked = mask_sensitive(_masked_tree(inputs, sensitive=descriptor.sensitive_input_fields))
        text = stable_json_dumps(masked)
    except Exception:
        return "<unserializable>"
    return text[:_PREVIEW_MAX_CHARS]


class ServiceTaskExecutor(BaseFrameworkObject):
    """服务任务执行器（描述符策略 / 能力调用 / 超时重试 / 日志指标）。"""

    def __init__(
        self,
        *,
        registry: ServiceTaskHandlerRegistry,
        client: BaseServiceClient | None = None,
        metrics: BaseMetrics | None = None,
    ) -> None:
        """初始化执行器。

        Args:
            registry: 处理器注册表（只读目录 + 默认允许能力集合）。
            client: 服务间同步调用客户端（capability 模式必需；缺省 None 按不可用失败）。
            metrics: 指标出口（可选；None 不记录）。
        """
        self._registry = registry
        self._client = client
        self._metrics = metrics

    @property
    def registry(self) -> ServiceTaskHandlerRegistry:
        """执行器使用的处理器注册表。

        Returns:
            ServiceTaskHandlerRegistry: 注册表。
        """
        return self._registry

    @property
    def client(self) -> BaseServiceClient | None:
        """执行器使用的服务间调用客户端（可空）。

        Returns:
            BaseServiceClient | None: 客户端。
        """
        return self._client

    def invoke_from_engine(self, request: ServiceTaskCallRequest) -> ConcurrentStableDict[str, object]:
        """引擎线程入口：经主事件循环桥接执行 `invoke` 并等待结果。

        Args:
            request: 服务任务执行请求。

        Returns:
            ConcurrentStableDict[str, object]: 目标流程变量映射。

        Raises:
            WorkflowEngineError: 执行上下文缺失 / 等待超时 / 执行失败（60009 + reason）。
        """
        context = current_service_task_context()
        if context is None:
            raise _engine_error(
                reason=REASON_FAILED,
                detail="服务任务执行上下文未装配",
                handler_key=request.handler_key,
                node_id=request.node_id,
                instance_id=request.instance_id,
            )
        future = asyncio.run_coroutine_threadsafe(self.invoke(request), context.event_loop)
        wait_seconds = self._wait_budget(request)
        try:
            return future.result(timeout=wait_seconds)
        except TimeoutError as exc:
            future.cancel()
            raise _engine_error(
                reason=REASON_TIMEOUT,
                detail="等待服务任务执行结果超时",
                handler_key=request.handler_key,
                node_id=request.node_id,
                instance_id=request.instance_id,
            ) from exc

    def _wait_budget(self, request: ServiceTaskCallRequest) -> float:
        """计算引擎线程等待预算（按描述符策略给出足够余量）。

        Args:
            request: 服务任务执行请求。

        Returns:
            float: 等待秒数（≥2.0）。
        """
        registered = self._registry.get(request.handler_key)
        if registered is None:
            return 2.0
        descriptor = registered.descriptor
        timeout = min(float(descriptor.timeout_seconds), MAX_TIMEOUT_SECONDS)
        attempts = 1 + (descriptor.max_retries if descriptor.error_policy == ERROR_POLICY_RETRY else 0)
        backoff = 0.0
        for index in range(1, attempts):
            backoff += descriptor.retry_backoff_seconds * (2 ** (index - 1))
        return max(2.0, attempts * (timeout + _CAPABILITY_EXTRA_WAIT_SECONDS) + backoff + 2.0)

    async def invoke(self, request: ServiceTaskCallRequest) -> ConcurrentStableDict[str, object]:
        """执行一次服务任务（复检 → 调用 → 重试 → 输出校验与映射）。

        Args:
            request: 服务任务执行请求。

        Returns:
            ConcurrentStableDict[str, object]: 目标流程变量映射（仅在全部校验通过后返回）。

        Raises:
            WorkflowEngineError: 执行失败（60009 + reason + 标识）。
        """
        started = time.perf_counter()
        registered: RegisteredServiceTaskHandler | None = None
        descriptor: ServiceTaskHandlerDescriptor | None = None
        log_inputs: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        attempts = 0
        outcome = "ok"
        failure_reason: str | None = None
        detail = ""
        invocation_key = f"wf-svc:{request.instance_id}:{request.node_id}:{request.occurrence}"
        try:
            if not request.handler_key.strip():
                raise ServiceTaskExecutionFailure(REASON_UNREGISTERED, "服务任务处理器键为空", retryable=False)
            registered = self._registry.get(request.handler_key)
            if registered is None:
                raise ServiceTaskExecutionFailure(
                    REASON_UNREGISTERED,
                    f"服务任务处理器未登记：{request.handler_key}",
                    retryable=False,
                )
            descriptor = registered.descriptor
            try:
                log_inputs = parse_json_mapping(request.input_mapping)
            except ValueError:
                log_inputs = ConcurrentStableDict()
            resolved_inputs = resolve_input_mapping(descriptor, request.input_mapping, request.variables)
            log_inputs = resolved_inputs
            outputs, attempts = await self._execute_with_policy(
                registered=registered,
                descriptor=descriptor,
                request=request,
                inputs=resolved_inputs,
                invocation_key=invocation_key,
            )
            mapping = parse_output_mapping(descriptor, request.output_mapping)
            validated_outputs = validate_outputs(descriptor, outputs)
            return apply_output_mapping(descriptor, validated_outputs, mapping)
        except ServiceTaskExecutionFailure as exc:
            failure_reason = exc.reason
            detail = exc.detail
            outcome = "timeout" if exc.reason == REASON_TIMEOUT else "error"
            raise _engine_error(
                reason=exc.reason,
                detail=exc.detail,
                handler_key=request.handler_key,
                node_id=request.node_id,
                instance_id=request.instance_id,
            ) from exc
        except Exception as exc:  # pragma: no cover - 防御兜底（内部均应显式分类）
            failure_reason = REASON_FAILED
            detail = f"{type(exc).__name__}: {exc}"[:_DETAIL_MAX_CHARS]
            outcome = "error"
            raise _engine_error(
                reason=REASON_FAILED,
                detail=detail,
                handler_key=request.handler_key,
                node_id=request.node_id,
                instance_id=request.instance_id,
            ) from exc
        finally:
            duration_seconds = max(time.perf_counter() - started, 0.0)
            await self._observe_invocation(
                descriptor=descriptor,
                request=request,
                invocation_key=invocation_key,
                log_inputs=log_inputs,
                attempts=attempts,
                outcome=outcome,
                failure_reason=failure_reason,
                detail=detail,
                duration_seconds=duration_seconds,
            )

    async def _execute_with_policy(
        self,
        *,
        registered: RegisteredServiceTaskHandler,
        descriptor: ServiceTaskHandlerDescriptor,
        request: ServiceTaskCallRequest,
        inputs: ConcurrentStableDict[str, object],
        invocation_key: str,
    ) -> tuple[object, int]:
        """按描述符策略执行处理器（重试仅针对可重试失败且 `error_policy=retry`）。

        Args:
            registered: 已登记处理器项。
            descriptor: 处理器描述符。
            request: 原始调用请求（节点 / 实例 / 租户信息）。
            inputs: 已解析入参。
            invocation_key: 确定性幂等键。

        Returns:
            tuple[object, int]: `(处理器原始输出对象, 实际尝试次数)`。

        Raises:
            ServiceTaskExecutionFailure: 最终失败（含 reason / retryable）。
        """
        attempts = 1 + (descriptor.max_retries if descriptor.error_policy == ERROR_POLICY_RETRY else 0)
        attempt = 1
        while True:
            try:
                if descriptor.implementation == IMPLEMENTATION_CAPABILITY:
                    outputs = await self._call_capability_entry(descriptor, inputs, invocation_key, request)
                else:
                    outputs = await self._call_in_process(
                        descriptor=descriptor,
                        handler=registered.handler,
                        inputs=inputs,
                        invocation_key=invocation_key,
                        request=request,
                        attempt=attempt,
                    )
                return outputs, attempt
            except ServiceTaskExecutionFailure as exc:
                retryable = exc.retryable and descriptor.error_policy == ERROR_POLICY_RETRY and attempt < attempts
                if not retryable:
                    raise
                delay = descriptor.retry_backoff_seconds * (2 ** (attempt - 1))
                if delay > 0:
                    await asyncio.sleep(delay)
                attempt += 1

    async def _call_in_process(
        self,
        *,
        descriptor: ServiceTaskHandlerDescriptor,
        handler: BaseServiceTaskHandler,
        inputs: ConcurrentStableDict[str, object],
        invocation_key: str,
        request: ServiceTaskCallRequest,
        attempt: int,
    ) -> object:
        """调用进程内处理器（超时保护 + 异常分类）。

        Args:
            descriptor: 处理器描述符。
            handler: 处理器实现。
            inputs: 已解析入参。
            invocation_key: 确定性幂等键。
            request: 原始调用请求。
            attempt: 当前尝试序号。

        Returns:
            object: 处理器原始返回。

        Raises:
            ServiceTaskExecutionFailure: 超时 / 处理器失败（按可重试分类）。
        """
        invocation = ServiceTaskInvocation(
            handler_key=descriptor.handler_key,
            instance_id=request.instance_id,
            node_id=request.node_id,
            invocation_key=invocation_key,
            inputs=inputs,
            attempt=attempt,
        )
        context = ServiceTaskHandlerContext(
            invoke_capability=self._capability_invoker(descriptor, invocation_key, request),
            capability_name=descriptor.capability_name,
            allowed_capabilities=self._registry.allowed_capabilities,
        )
        try:
            return await asyncio.wait_for(
                handler.execute(invocation, context),
                timeout=descriptor.timeout_seconds,
            )
        except ServiceTaskExecutionFailure:
            raise
        except TimeoutError as exc:
            raise ServiceTaskExecutionFailure(REASON_TIMEOUT, "服务任务处理器执行超时", retryable=True) from exc
        except Exception as exc:
            raise ServiceTaskExecutionFailure(
                REASON_FAILED,
                f"服务任务处理器执行失败：{type(exc).__name__}",
                retryable=True,
            ) from exc

    async def _call_capability_entry(
        self,
        descriptor: ServiceTaskHandlerDescriptor,
        inputs: ConcurrentStableDict[str, object],
        invocation_key: str,
        request: ServiceTaskCallRequest,
    ) -> object:
        """按 `capability` 实现方式调用已登记能力（入参映射作为 JSON 体）。

        Args:
            descriptor: 处理器描述符（须有 `capability_name`）。
            inputs: 已解析入参。
            invocation_key: 确定性幂等键。
            request: 原始调用请求。

        Returns:
            object: 能力统一响应 `data` 映射。

        Raises:
            ServiceTaskExecutionFailure: 能力名缺失 / 调用失败（按可重试分类）。
        """
        capability_name = descriptor.capability_name
        if capability_name is None:  # pragma: no cover - 描述符校验已保证 capability 必填
            raise ServiceTaskExecutionFailure(REASON_FAILED, "能力处理器未声明能力名", retryable=False)
        payload = ConcurrentStableFrozenDict(inputs)
        return await self._call_capability_once(
            capability_name=capability_name,
            payload=payload,
            descriptor=descriptor,
            invocation_key=invocation_key,
            request=request,
        )

    def _capability_invoker(
        self,
        descriptor: ServiceTaskHandlerDescriptor,
        invocation_key: str,
        request: ServiceTaskCallRequest,
    ) -> CapabilityInvoker:
        """构造进程内处理器的嵌套能力调用回调（复用统一能力调用实现）。

        Args:
            descriptor: 处理器描述符。
            invocation_key: 确定性幂等键。
            request: 原始调用请求。

        Returns:
            CapabilityInvoker: 异步回调 `(能力名, 冻结 JSON 体) -> 统一响应 data 映射`。
        """

        async def _invoke(
            capability_name: str,
            payload: ConcurrentStableFrozenDict[str, object],
        ) -> ConcurrentStableDict[str, object]:
            return await self._call_capability_once(
                capability_name=capability_name,
                payload=payload,
                descriptor=descriptor,
                invocation_key=invocation_key,
                request=request,
            )

        return _invoke

    async def _call_capability_once(
        self,
        *,
        capability_name: str,
        payload: ConcurrentStableFrozenDict[str, object],
        descriptor: ServiceTaskHandlerDescriptor,
        invocation_key: str,
        request: ServiceTaskCallRequest,
    ) -> ConcurrentStableDict[str, object]:
        """调用一次已登记能力（统一鉴权 / 超时 / 熔断 / 可选限流 / 幂等头 / 响应契约）。

        Args:
            capability_name: 能力名。
            payload: JSON 请求体（冻结并发映射）。
            descriptor: 处理器描述符（取超时 / 退避 / 限流策略）。
            invocation_key: 确定性幂等键（写入可选请求头 `Idempotency-Key`）。
            request: 原始调用请求（取租户主键）。

        Returns:
            ConcurrentStableDict[str, object]: 统一响应 `data` 映射。

        Raises:
            ServiceTaskExecutionFailure: 能力未声明 / 未装配客户端 / 调用失败 / 响应非法。
        """
        try:
            endpoint = resolve_capability(capability_name)
        except Exception as exc:
            raise ServiceTaskExecutionFailure(
                REASON_FAILED,
                f"服务任务能力未声明或不可用：{capability_name}",
                retryable=False,
            ) from exc
        client = self._client
        if client is None:
            raise ServiceTaskExecutionFailure(REASON_FAILED, "服务间调用客户端未装配", retryable=False)
        rate_limit: RateLimitRule | None = None
        if descriptor.rate_limit_per_minute > 0:
            rate_limit = RateLimitRule(limit=descriptor.rate_limit_per_minute, window=60)
        policy = ServiceCallPolicy(
            timeout=descriptor.timeout_seconds,
            max_retries=0,
            retry_backoff=descriptor.retry_backoff_seconds,
            circuit_breaker=True,
            rate_limit=rate_limit,
            scopes=granted_scopes(get_settings().app.service),
        )
        headers: ConcurrentStableFrozenDict[str, str] = ConcurrentStableFrozenDict({"Idempotency-Key": invocation_key})
        try:
            service_request = build_capability_request(
                endpoint,
                method="POST",
                json_body=payload,
                headers=headers,
                tenant_id=request.tenant_id,
                policy=policy,
            )
            response = await asyncio.wait_for(
                client.call(service_request),
                timeout=descriptor.timeout_seconds + _CAPABILITY_EXTRA_WAIT_SECONDS,
            )
        except TimeoutError as exc:
            raise ServiceTaskExecutionFailure(REASON_TIMEOUT, "服务任务能力调用超时", retryable=True) from exc
        except ServiceUnavailableError as exc:
            raise ServiceTaskExecutionFailure(REASON_FAILED, "服务任务能力调用不可用", retryable=True) from exc
        except (RateLimitError, ParamError) as exc:
            raise ServiceTaskExecutionFailure(
                REASON_FAILED,
                f"服务任务能力调用被拒：{type(exc).__name__}",
                retryable=False,
            ) from exc
        except Exception as exc:
            raise ServiceTaskExecutionFailure(
                REASON_FAILED,
                f"服务任务能力调用失败：{type(exc).__name__}",
                retryable=True,
            ) from exc
        if response.status_code != 200:
            retryable_status = response.status_code >= 500 or response.status_code == 429
            raise ServiceTaskExecutionFailure(
                REASON_FAILED,
                f"服务任务能力调用返回非 200 状态：{response.status_code}",
                retryable=retryable_status,
            )
        parsed = response.payload()
        if not isinstance(parsed, Mapping):
            raise ServiceTaskExecutionFailure(REASON_FAILED, "服务任务能力响应体非法", retryable=False)
        envelope = cast("Mapping[str, object]", parsed)
        code = envelope.get("code")
        if isinstance(code, bool) or code != 0:
            raise ServiceTaskExecutionFailure(
                REASON_FAILED,
                f"服务任务能力业务失败：code={code!r}",
                retryable=False,
            )
        data = envelope.get("data")
        if not isinstance(data, Mapping):
            raise ServiceTaskExecutionFailure(REASON_FAILED, "服务任务能力响应 data 非法", retryable=False)
        result: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        for key, value in cast("Mapping[str, object]", data).items():
            result.set(key, value)
        return result

    async def _observe_invocation(
        self,
        *,
        descriptor: ServiceTaskHandlerDescriptor | None,
        request: ServiceTaskCallRequest,
        invocation_key: str,
        log_inputs: ConcurrentStableDict[str, object],
        attempts: int,
        outcome: str,
        failure_reason: str | None,
        detail: str,
        duration_seconds: float,
    ) -> None:
        """记录一次调用的指标与结构化日志（旁路失败不掩盖业务结果）。

        Args:
            descriptor: 处理器描述符（未登记时为 None）。
            request: 原始调用请求。
            invocation_key: 确定性幂等键。
            log_inputs: 用于脱敏摘要的入参映射。
            attempts: 实际尝试次数。
            outcome: 结果分类（`ok` / `timeout` / `error`）。
            failure_reason: 失败原因（成功为 None）。
            detail: 失败描述。
            duration_seconds: 总耗时秒数。
        """
        handler_key = descriptor.handler_key if descriptor is not None else request.handler_key
        await self._record_metrics(
            handler_key=handler_key,
            outcome=outcome,
            duration_seconds=duration_seconds,
        )
        input_keys: ConcurrentStableList[str] = ConcurrentStableList(str(key) for key in log_inputs)
        preview = _masked_preview(descriptor, log_inputs) if descriptor is not None else ""
        fields: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        fields.set("handler_key", handler_key)
        fields.set("implementation", descriptor.implementation if descriptor is not None else "")
        fields.set("capability_name", descriptor.capability_name if descriptor is not None else None)
        fields.set("instance_id", request.instance_id)
        fields.set("node_id", request.node_id)
        fields.set("invocation_key", invocation_key)
        fields.set("attempts", attempts)
        fields.set("outcome", outcome)
        fields.set("duration_ms", round(duration_seconds * 1000.0, 3))
        fields.set("input_keys", input_keys.to_list())
        fields.set("input_preview", preview)
        if failure_reason is not None:
            fields.set("error_code", WORKFLOW_ENGINE_ERROR)
            fields.set("reason", failure_reason)
            fields.set("detail", detail[:_DETAIL_MAX_CHARS])
        try:
            if failure_reason is None:
                _LOGGER.info(_LOG_EVENT_INVOKED, **fields.to_dict())
            else:
                _LOGGER.warning(_LOG_EVENT_INVOKED, **fields.to_dict())
        except Exception:  # pragma: no cover - 日志旁路失败不掩盖业务
            pass

    async def _record_metrics(self, *, handler_key: str, outcome: str, duration_seconds: float) -> None:
        """记录服务任务调用指标（复用引擎指标名；失败只告警）。

        Args:
            handler_key: 处理器键。
            outcome: 结果分类（`ok` / `timeout` / `error`）。
            duration_seconds: 总耗时秒数。
        """
        metrics = self._metrics
        if metrics is None:
            return
        from bms_workflow.domains.workflow.services.engine.engine_service import (
            METRIC_WORKFLOW_ENGINE_EXECUTE_SECONDS,
            METRIC_WORKFLOW_ENGINE_EXECUTE_TOTAL,
        )

        total_labels: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        total_labels.set("operation", "service_task")
        total_labels.set("result", outcome)
        total_labels.set("handler_key", handler_key)
        duration_labels: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        duration_labels.set("operation", "service_task")
        duration_labels.set("handler_key", handler_key)
        try:
            await metrics.counter(METRIC_WORKFLOW_ENGINE_EXECUTE_TOTAL, labels=total_labels)
            await metrics.histogram(
                METRIC_WORKFLOW_ENGINE_EXECUTE_SECONDS,
                value=duration_seconds,
                labels=duration_labels,
            )
        except Exception:
            with contextlib.suppress(Exception):
                _LOGGER.warning(
                    _LOG_EVENT_METRICS_FAILED,
                    handler_key=handler_key,
                    result=outcome,
                )

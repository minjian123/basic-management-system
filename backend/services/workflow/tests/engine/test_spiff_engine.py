"""工作流引擎真实插件解析线程池与配置切换（Kiwi 3566）。

覆盖：运行选项解析与范围校验；专用线程池生命周期 / 超时映射；审批人默认解析；
SpiffWorkflow 受控条件环境 / 服务任务拒绝 / 脚本任务拒绝 / 解析入口选择；
提供者契约与工厂构造；服务默认 provider 切换与插件登记。
"""

# pyright: reportMissingTypeStubs=false, reportPrivateUsage=false, reportUnknownLambdaType=false

from __future__ import annotations

import contextlib
import threading
import time
from collections.abc import AsyncGenerator
from types import SimpleNamespace
from typing import Any, cast

import pytest
from SpiffWorkflow.bpmn.parser.BpmnParser import BpmnParser
from SpiffWorkflow.bpmn.script_engine.python_engine import PythonScriptEngine
from SpiffWorkflow.exceptions import SpiffWorkflowException

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.context import reset_current_user_id, set_current_user_id
from bms_core.core.exceptions import PluginError
from bms_core.core.plugin import BasePluggable
from bms_core.core.roots import BaseFrameworkObject
from bms_core.workflow.base import (
    BaseWorkflowEngine,
    ProcessDefinition,
    ProcessInstance,
    WorkflowAction,
)
from bms_core.workflow.errors import WorkflowEngineError, WorkflowTaskActionError
from bms_workflow.domains.workflow.services.engine import factory as factory_module
from bms_workflow.domains.workflow.services.engine import spiff_runtime as runtime_module
from bms_workflow.domains.workflow.services.engine.assignee import (
    AssignmentContext,
    CurrentUserAssigneeResolver,
    TaskAssignee,
)
from bms_workflow.domains.workflow.services.engine.executor import AsyncThreadRunner
from bms_workflow.domains.workflow.services.engine.factory import (
    SPIFF_PROVIDER_NAME,
    SpiffWorkflowEngine,
    SpiffWorkflowEngineFactory,
    register_spiff_workflow_engine,
)
from bms_workflow.domains.workflow.services.engine.options import (
    DEFAULT_MAX_WORKERS,
    DEFAULT_TIMEOUT_SECONDS,
    WorkflowEngineOptions,
)
from bms_workflow.domains.workflow.services.engine.spiff_runtime import (
    ReadyUserTask,
    SafeWorkflowScriptEnvironment,
    SpiffRuntime,
)
from bms_workflow.main import ApplicationFactory
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3566)

_SEQ_BPMN = (
    '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'id="D1" targetNamespace="http://bms.local/bpmn">'
    '<bpmn:process id="p_seq" name="顺序审批" isExecutable="true">'
    '<bpmn:startEvent id="start"/>'
    '<bpmn:userTask id="first" name="第一步"/>'
    '<bpmn:userTask id="second" name="第二步"/>'
    '<bpmn:endEvent id="end"/>'
    '<bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="first"/>'
    '<bpmn:sequenceFlow id="f2" sourceRef="first" targetRef="second"/>'
    '<bpmn:sequenceFlow id="f3" sourceRef="second" targetRef="end"/>'
    "</bpmn:process></bpmn:definitions>"
)


class _StubService(BaseFrameworkObject):
    """编排服务替身：记录提供者委派调用并返回固定契约对象。"""

    def __init__(self) -> None:
        self.calls: ConcurrentStableList[str] = ConcurrentStableList()
        self.variables: ConcurrentStableDict[str, object] | None = None

    async def deploy(self, definition: ProcessDefinition) -> None:
        del definition
        self.calls.add("deploy")

    async def start(
        self,
        definition_key: str,
        *,
        business_type: str,
        business_id: str,
        variables: ConcurrentStableDict[str, object] | None = None,
        idempotency_key: str | None = None,
        initiator_id: int | None = None,
        initiator_name: str | None = None,
    ) -> ProcessInstance:
        del variables, idempotency_key, initiator_id, initiator_name
        self.calls.add("start")
        return ProcessInstance(
            process_id="1",
            definition_key=definition_key,
            business_type=business_type,
            business_id=business_id,
            status="running",
        )

    async def complete_task(
        self,
        task_id: str,
        *,
        action: WorkflowAction,
        variables: ConcurrentStableDict[str, object] | None = None,
        comment: str | None = None,
        attachments: object = None,
        reject_mode: str | None = None,
        target_node_id: str | None = None,
        operator_id: int | None = None,
        idempotency_key: str | None = None,
    ) -> ProcessInstance:
        del task_id, action, comment, attachments, reject_mode, target_node_id, operator_id, idempotency_key
        self.calls.add("complete_task")
        self.variables = variables
        return ProcessInstance(process_id="1", status="finished")

    async def withdraw_instance(
        self,
        instance_id: str,
        *,
        operator_id: int | None = None,
        comment: str | None = None,
        attachments: object = None,
        idempotency_key: str | None = None,
    ) -> ProcessInstance:
        del instance_id, operator_id, comment, attachments, idempotency_key
        self.calls.add("withdraw_instance")
        return ProcessInstance(process_id="1", status="rejected")

    async def transfer_task(
        self,
        task_id: str,
        *,
        target_user_id: int,
        comment: str | None = None,
        operator_id: int | None = None,
        idempotency_key: str | None = None,
    ) -> ProcessInstance:
        del task_id, target_user_id, comment, operator_id, idempotency_key
        self.calls.add("transfer_task")
        return ProcessInstance(process_id="1", status="running")

    async def abort_instance(
        self,
        instance_id: str,
        *,
        operator_id: int | None = None,
        comment: str | None = None,
        idempotency_key: str | None = None,
    ) -> ProcessInstance:
        del instance_id, operator_id, comment, idempotency_key
        self.calls.add("abort_instance")
        return ProcessInstance(process_id="1", status="rejected")

    async def resume_instance(
        self,
        instance_id: str,
        *,
        operator_id: int | None = None,
        comment: str | None = None,
        idempotency_key: str | None = None,
    ) -> ProcessInstance:
        del instance_id, operator_id, comment, idempotency_key
        self.calls.add("resume_instance")
        return ProcessInstance(process_id="1", status="running")


class TestOptions(ServiceUnitCase):
    """`WorkflowEngineOptions` 解析与校验。"""

    async def test_defaults_and_valid_values(self) -> None:
        """缺省值与数字 / 数字字符串配置解析。"""
        defaults = WorkflowEngineOptions()

        assert (defaults.timeout_seconds, defaults.max_workers) == (DEFAULT_TIMEOUT_SECONDS, DEFAULT_MAX_WORKERS)
        parsed = WorkflowEngineOptions.from_selection(ConcurrentStableDict({"timeout_seconds": 3, "max_workers": 8}))
        assert (parsed.timeout_seconds, parsed.max_workers) == (3.0, 8)
        from_strings = WorkflowEngineOptions.from_selection(
            ConcurrentStableDict({"timeout_seconds": "2.5", "max_workers": "6"})
        )
        assert (from_strings.timeout_seconds, from_strings.max_workers) == (2.5, 6)

    async def test_unknown_key_rejected(self) -> None:
        """未知配置键拒绝（fail-closed）。"""
        with pytest.raises(PluginError, match="未知"):
            WorkflowEngineOptions.from_selection(ConcurrentStableDict({"unknown": 1}))

    async def test_timeout_invalid_values(self) -> None:
        """超时类型 / 非数字字符串 / 范围 / 非有限数均拒绝。"""
        for raw in (True, [1], "abc", 0, -1, 301, float("nan"), float("inf")):
            with pytest.raises(PluginError, match="timeout_seconds"):
                WorkflowEngineOptions.from_selection(ConcurrentStableDict({"timeout_seconds": raw}))

    async def test_max_workers_invalid_values(self) -> None:
        """线程数类型 / 非整数字符串 / 范围均拒绝。"""
        for raw in (True, 1.5, "abc", 0, 65):
            with pytest.raises(PluginError, match="max_workers"):
                WorkflowEngineOptions.from_selection(ConcurrentStableDict({"max_workers": raw}))


class TestAsyncThreadRunner(ServiceUnitCase):
    """专用线程池生命周期与超时。"""

    async def test_lifecycle_and_run(self) -> None:
        """setup 幂等创建、run 执行返回值、aclose 释放后惰性重建。"""
        runner = AsyncThreadRunner(max_workers=2)
        assert runner.executor is None

        await runner.setup()
        first = runner.executor
        await runner.setup()
        assert first is not None and runner.executor is first
        assert await runner.run(lambda: 42, timeout_seconds=1.0) == 42

        await runner.aclose()
        assert runner.executor is None
        await runner.aclose()
        assert await runner.run(lambda: 7, timeout_seconds=1.0) == 7
        assert runner.executor is not None
        await runner.aclose()

    async def test_timeout_maps_60009(self) -> None:
        """工作单元超时映射 `WorkflowEngineError(60009)` 且 reason=timeout。"""
        runner = AsyncThreadRunner(max_workers=1)
        started = time.perf_counter()

        with pytest.raises(WorkflowEngineError) as caught:
            await runner.run(lambda: threading.Event().wait(0.08), timeout_seconds=0.001)

        assert caught.value.code == 60009
        data = cast("ConcurrentStableDict[str, object]", caught.value.data)
        assert data.get("reason") == "timeout"
        assert time.perf_counter() - started < 0.08
        await runner.aclose()


class TestAssigneeResolver(ServiceUnitCase):
    """默认审批人解析与解析上下文。"""

    async def test_default_context_fields(self) -> None:
        """上下文默认变量为空映射；审批人展示名缺省空串。"""
        context = AssignmentContext(node_id="n1", node_name="节点")
        assignee = TaskAssignee(user_id=9)

        assert dict(context.variables) == {}
        assert assignee.name == ""
        ready = ReadyUserTask(spiff_task_id="uuid", node_id="n1", node_name="节点")
        assert dict(ready.variables) == {}

    async def test_current_user_resolver(self) -> None:
        """有当前用户返回单审批人；无上下文返回空清单。"""
        resolver = CurrentUserAssigneeResolver()
        context = AssignmentContext(node_id="n1", node_name="节点")

        assert (await resolver.resolve(context)).to_list() == []

        token = set_current_user_id(12345)
        try:
            resolved = await resolver.resolve(context)
        finally:
            reset_current_user_id(token)
        assert resolved.to_list() == [TaskAssignee(user_id=12345)]


class TestSafeEnvironment(ServiceUnitCase):
    """受控条件环境：允许子集求值，危险语法与脚本 / 服务调用拒绝。"""

    async def test_evaluate_allowed_subset(self) -> None:
        """变量 / 比较 / 算术 / 逻辑表达式可求值，外部上下文可覆盖。"""
        environment = SafeWorkflowScriptEnvironment()
        context: ConcurrentStableDict[str, object] = ConcurrentStableDict({"amount": 5, "vip": True})
        only_vip: ConcurrentStableDict[str, object] = ConcurrentStableDict({"vip": True})

        assert environment.evaluate("amount * 2 > 9 and vip", context) is True
        assert environment.evaluate("amount > 3", only_vip, ConcurrentStableDict({"amount": 1})) is False

    async def test_evaluate_rejects_unsafe_and_invalid(self) -> None:
        """语法错误 / 禁止语法（属性、调用）/ 求值异常均抛 ValueError。"""
        environment = SafeWorkflowScriptEnvironment()
        context: ConcurrentStableDict[str, object] = ConcurrentStableDict({"amount": 5})

        with pytest.raises(ValueError, match="语法非法"):
            environment.evaluate("amount >", context)
        with pytest.raises(ValueError, match="不允许的语法"):
            environment.evaluate("__import__('os')", context)
        with pytest.raises(ValueError, match="求值失败"):
            environment.evaluate("missing > 1", context)

    async def test_execute_and_service_call_denied(self) -> None:
        """受控脚本执行接入统一引擎；危险脚本与服务调用仍拒绝。"""
        environment = SafeWorkflowScriptEnvironment()
        context: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        assert environment.execute("x = 1", context) is True
        assert context.get("x") == 1
        with pytest.raises(ValueError, match="不允许的语法"):
            bad_context: ConcurrentStableDict[str, object] = ConcurrentStableDict()
            environment.execute("import os", bad_context)
        with pytest.raises(ValueError, match="处理器白名单"):
            environment.call_service(context)


class TestSpiffRuntime(ServiceUnitCase):
    """同步适配内核：定义解析、流程创建推进、安全拒绝与扩展接缝。"""

    async def test_run_and_complete_sequence(self) -> None:
        """顺序用户任务逐步完成；变量合并与重复完成任务拒绝。"""
        runtime = SpiffRuntime()
        workflow = runtime.create_workflow(_SEQ_BPMN)
        assert runtime.is_completed(workflow) is False
        first = runtime.ready_user_tasks(workflow)
        assert len(first) == 1 and first[0].node_id == "first" and first[0].node_name == "第一步"

        variables: ConcurrentStableDict[str, object] = ConcurrentStableDict({"approved": True})
        runtime.complete_user_task(workflow, first[0].spiff_task_id, variables)
        second = runtime.ready_user_tasks(workflow)
        assert len(second) == 1 and second[0].node_id == "second"
        runtime.complete_user_task(workflow, second[0].spiff_task_id)
        assert runtime.is_completed(workflow) is True

        with pytest.raises(WorkflowTaskActionError) as caught:
            runtime.complete_user_task(workflow, first[0].spiff_task_id, variables)
        assert caught.value.code == 60004

    async def test_parse_definition_name_and_entry_selection(self) -> None:
        """流程名取 BPMN name（空回落流程标识）；调用活动入口排除被调流程。"""
        runtime = SpiffRuntime()
        named = runtime.parse_definition(_SEQ_BPMN)
        assert (named.process_id, named.name) == ("p_seq", "顺序审批")

        unnamed_xml = _SEQ_BPMN.replace('name="顺序审批"', 'name=""')
        unnamed = runtime.parse_definition(unnamed_xml)
        assert (unnamed.process_id, unnamed.name) == ("p_seq", "p_seq")

        called = (
            '<bpmn:process id="called" name="被调" isExecutable="true">'
            '<bpmn:startEvent id="cs"/><bpmn:endEvent id="ce"/>'
            '<bpmn:sequenceFlow id="cf" sourceRef="cs" targetRef="ce"/></bpmn:process>'
        )
        main = (
            '<bpmn:process id="main" name="主流程" isExecutable="true">'
            '<bpmn:startEvent id="ms"/>'
            '<bpmn:callActivity id="call" calledElement="called"/>'
            '<bpmn:endEvent id="me"/>'
            '<bpmn:sequenceFlow id="mf1" sourceRef="ms" targetRef="call"/>'
            '<bpmn:sequenceFlow id="mf2" sourceRef="call" targetRef="me"/></bpmn:process>'
        )
        xml = (
            '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
            f'id="D2" targetNamespace="http://bms.local/bpmn">{called}{main}</bpmn:definitions>'
        )
        parsed = runtime.parse_definition(xml)
        assert parsed.process_id == "main"

        cyclic_main = (
            '<bpmn:process id="cyclic" name="自调用" isExecutable="true">'
            '<bpmn:startEvent id="ms"/>'
            '<bpmn:callActivity id="call" calledElement="cyclic"/>'
            '<bpmn:endEvent id="me"/>'
            '<bpmn:sequenceFlow id="mf1" sourceRef="ms" targetRef="call"/>'
            '<bpmn:sequenceFlow id="mf2" sourceRef="call" targetRef="me"/></bpmn:process>'
        )
        cyclic_xml = (
            '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
            f'id="D3" targetNamespace="http://bms.local/bpmn">{cyclic_main}</bpmn:definitions>'
        )
        assert runtime.parse_definition(cyclic_xml).process_id == "cyclic"

    async def test_parse_definition_no_executable_rejected(self) -> None:
        """无可执行流程拒绝解析。"""
        runtime = SpiffRuntime()
        xml = _SEQ_BPMN.replace('isExecutable="true"', 'isExecutable="false"')

        with pytest.raises(ValueError, match="可执行流程"):
            runtime.parse_definition(xml)

    async def test_service_and_script_tasks_denied(self) -> None:
        """服务任务默认拒绝；脚本任务经统一引擎受控执行且危险脚本被拒。"""
        runtime = SpiffRuntime()
        service_xml = (
            '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
            'id="D3" targetNamespace="http://bms.local/bpmn">'
            '<bpmn:process id="p_svc" isExecutable="true"><bpmn:startEvent id="s"/>'
            '<bpmn:serviceTask id="svc" name="服务"/>'
            '<bpmn:endEvent id="e"/>'
            '<bpmn:sequenceFlow id="a" sourceRef="s" targetRef="svc"/>'
            '<bpmn:sequenceFlow id="b" sourceRef="svc" targetRef="e"/></bpmn:process></bpmn:definitions>'
        )
        with pytest.raises(WorkflowEngineError, match="服务任务执行失败"):
            runtime.create_workflow(service_xml)

        script_xml = (
            '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
            'id="D4" targetNamespace="http://bms.local/bpmn">'
            '<bpmn:process id="p_js" isExecutable="true"><bpmn:startEvent id="s"/>'
            '<bpmn:scriptTask id="js" name="脚本"><bpmn:script>x = 1</bpmn:script></bpmn:scriptTask>'
            '<bpmn:endEvent id="e"/>'
            '<bpmn:sequenceFlow id="a" sourceRef="s" targetRef="js"/>'
            '<bpmn:sequenceFlow id="b" sourceRef="js" targetRef="e"/></bpmn:process></bpmn:definitions>'
        )
        workflow = runtime.create_workflow(script_xml)
        assert runtime.is_completed(workflow) is True
        bad_script_xml = script_xml.replace("x = 1", "import os")
        with pytest.raises(SpiffWorkflowException, match="不允许的语法"):
            runtime.create_workflow(bad_script_xml)

    async def test_runtime_injection_and_node_name_fallback(self) -> None:
        """注入脚本引擎 / 解析器工厂可用；节点名回落分支与就绪过滤分支覆盖。"""
        runtime = SpiffRuntime(
            script_engine=PythonScriptEngine(environment=SafeWorkflowScriptEnvironment()),
            parser_factory=BpmnParser,
        )
        workflow = runtime.create_workflow(_SEQ_BPMN)
        assert runtime.ready_user_tasks(workflow)[0].node_id == "first"

        plain = SimpleNamespace(bpmn_name=None, description="", name="node_id")
        assert runtime_module._node_name(plain) == "node_id"
        described = SimpleNamespace(bpmn_name=None, description="描述", name="node_id")
        assert runtime_module._node_name(described) == "描述"
        named = SimpleNamespace(bpmn_name="名称", description="描述", name="node_id")
        assert runtime_module._node_name(named) == "名称"

        non_manual = SimpleNamespace(task_spec=SimpleNamespace(manual=False, name="gateway"))
        manual = SimpleNamespace(
            id="00000000-0000-0000-0000-000000000001",
            task_spec=SimpleNamespace(manual=True, bpmn_name="人工节点", description="", name="manual"),
        )
        fake_workflow = SimpleNamespace(get_tasks=lambda **_kwargs: [non_manual, manual])
        ready = runtime.ready_user_tasks(cast("Any", fake_workflow))
        assert [item.node_id for item in ready] == ["manual"]


class TestProviderAndFactory(ServiceUnitCase):
    """提供者契约、方法委派、工厂构造与服务默认配置切换。"""

    async def test_provider_contract_and_delegation(self) -> None:
        """提供者继承契约、实现名 spiff，三方法委派编排服务，生命周期管理线程池。"""
        stub = _StubService()
        runner = AsyncThreadRunner(max_workers=1)
        provider = SpiffWorkflowEngine(service=cast("Any", stub), runner=runner)

        assert isinstance(provider, BaseWorkflowEngine)
        assert isinstance(provider, BasePluggable)
        assert (provider.key, provider.plugin_key, provider.plugin_name) == (
            "workflow_engine",
            "workflow_engine",
            "spiff",
        )
        assert provider.contract_version == BaseWorkflowEngine.contract_version
        assert SPIFF_PROVIDER_NAME == "spiff"

        await provider.setup()
        assert runner.executor is not None
        await provider.deploy(ProcessDefinition(definition_key="leave", bpmn_xml="<xml/>"))
        started = await provider.start("leave", business_type="hr_leave", business_id="42")
        assert started.definition_key == "leave"
        variables: ConcurrentStableDict[str, object] = ConcurrentStableDict({"k": 1})
        finished = await provider.complete_task("t1", action=WorkflowAction.APPROVE, variables=variables)
        assert finished.status == "finished"
        withdrawn = await provider.withdraw_instance("1", operator_id=1001, comment="撤回")
        assert withdrawn.status == "rejected"
        transferred = await provider.transfer_task("t1", target_user_id=22, comment="请处理")
        assert transferred.status == "running"
        aborted = await provider.abort_instance("1", operator_id=1001, comment="中止")
        assert aborted.status == "rejected"
        resumed = await provider.resume_instance("1", operator_id=1001, comment="恢复")
        assert resumed.status == "running"
        assert stub.calls.to_list() == [
            "deploy",
            "start",
            "complete_task",
            "withdraw_instance",
            "transfer_task",
            "abort_instance",
            "resume_instance",
        ]
        assert stub.variables is variables
        await provider.aclose()
        assert runner.executor is None

    async def test_factory_create_and_invalid_options(self) -> None:
        """工厂按键与实现名登记、构造提供者；非法 options 抛 PluginError。"""
        settings = Settings.model_validate(
            {"workflow_engine": {"provider": "spiff", "options": {"timeout_seconds": 5, "max_workers": 2}}}
        )
        app = SimpleNamespace(state=SimpleNamespace())
        resolved: ConcurrentStableList[tuple[str, str]] = ConcurrentStableList()

        def fake_resolve(
            plugin_key: str, provider: str | None = None, *, expected_version: str | None = None
        ) -> object:
            del expected_version
            resolved.add((plugin_key, provider or ""))
            return SimpleNamespace(plugin_key=plugin_key)

        self.monkeypatch.setattr(factory_module, "resolve_plugin", fake_resolve)
        factory = SpiffWorkflowEngineFactory(settings, cast("Any", app))

        assert (factory.plugin_key, factory.plugin_name) == ("workflow_engine", "spiff")
        provider = factory.create(None)
        assert isinstance(provider, SpiffWorkflowEngine)
        assert provider.plugin_name == "spiff"
        assert resolved.to_list() == [
            ("outbox_store", settings.outbox_store.provider),
            ("idempotency", settings.idempotency.provider),
            ("distributed_lock", settings.distributed_lock.provider),
            ("service_client", settings.service_client.provider),
            ("config_source", settings.config_source.provider),
        ]

        bad_settings = Settings.model_validate({"workflow_engine": {"options": {"timeout_seconds": -1}}})
        with pytest.raises(PluginError, match="timeout_seconds"):
            SpiffWorkflowEngineFactory(bad_settings, cast("Any", app)).create(None)

    async def test_session_opener_reads_app_state(self) -> None:
        """工厂会话开启器从应用 state 读取引擎注册表与会话工厂并委托 session_scope。"""
        registry_marker = SimpleNamespace(name="registry")
        factory_marker = SimpleNamespace(name="factory")
        app = SimpleNamespace(state=SimpleNamespace(engine_registry=registry_marker, session_factory=factory_marker))
        recorded: ConcurrentStableList[tuple[object, object]] = ConcurrentStableList()

        @contextlib.asynccontextmanager
        async def fake_scope(registry: object, *, factory: object = None) -> AsyncGenerator[str]:
            recorded.add((registry, factory))
            yield "session"

        self.monkeypatch.setattr(factory_module, "session_scope", fake_scope)
        opener = factory_module._session_opener(cast("Any", app))
        async with opener() as session:
            assert session == "session"
        assert recorded.to_list() == [(registry_marker, factory_marker)]

    async def test_register_plugin_factory(self) -> None:
        """登记函数把 `spiff` 工厂写入默认注册表（隔离为替身登记器）。"""
        recorded: ConcurrentStableList[tuple[str, str, object]] = ConcurrentStableList()
        settings = Settings.model_validate({"workflow_engine": {"provider": "spiff"}})
        app = SimpleNamespace(state=SimpleNamespace())

        def fake_register(key: str, name: str, impl: object) -> None:
            recorded.add((key, name, impl))

        self.monkeypatch.setattr("bms_workflow.domains.workflow.services.engine.factory.register_plugin", fake_register)
        register_spiff_workflow_engine(settings, cast("Any", app))

        assert len(recorded) == 1
        key, name, impl = recorded[0]
        assert (key, name) == ("workflow_engine", "spiff")
        assert isinstance(impl, SpiffWorkflowEngineFactory)

    async def test_application_factory_default_provider_switch(self) -> None:
        """服务 prepare_settings 缺省置 spiff、显式 null 保留；configure_plugins 按配置登记。"""
        factory = ApplicationFactory()
        default_settings = Settings.model_validate({})
        explicit_null = Settings.model_validate({"workflow_engine": {"provider": "null"}})
        factory.prepare_settings(default_settings)
        factory.prepare_settings(explicit_null)
        assert default_settings.workflow_engine.provider == "spiff"
        assert explicit_null.workflow_engine.provider == "null"

        registered: ConcurrentStableList[str] = ConcurrentStableList()

        def fake_register(settings: Settings, app: Any) -> None:
            del settings, app
            registered.add("registered")

        self.monkeypatch.setattr("bms_workflow.main.register_spiff_workflow_engine", fake_register)
        factory.configure_plugins(cast("Any", SimpleNamespace(state=SimpleNamespace())), default_settings)
        factory.configure_plugins(cast("Any", SimpleNamespace(state=SimpleNamespace())), explicit_null)
        assert registered.to_list() == ["registered"]

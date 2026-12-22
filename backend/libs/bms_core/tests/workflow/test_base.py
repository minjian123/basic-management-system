"""工作流引擎契约与依赖注入提供者（Kiwi 2876）。

为什么钉住：工作流引擎是审批类业务唯一的能力入口，三处口径错了都不会在编译期暴露——
① 插件键写错（`workflow_engine`）会让装配期解析不到实现，服务直接拒启；
② 提供者读错配置段就会拿到别的实现（把别的插件当流程引擎用）；
③ 状态清单与占位 id 是前后端与实例表共用的常量，改一处就与既有实例数据对不上。
"""

from __future__ import annotations

import inspect
from types import SimpleNamespace
from typing import Any, cast

import pytest
from starlette.requests import Request

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.config import Settings
from bms_core.core.plugin import DEFAULT_CONTRACT_VERSION
from bms_core.testing.case import UnitCase
from bms_core.workflow import base as base_module
from bms_core.workflow.base import (
    NULL_INSTANCE_ID,
    NULL_TASK_ID,
    WORKFLOW_STATUS,
    WORKFLOW_STATUS_TRANSITIONS,
    BaseWorkflowEngine,
    ProcessDefinition,
    ProcessInstance,
    WorkflowAction,
    WorkflowEventInstanceResultValue,
    WorkflowEventTriggerResultValue,
    WorkflowTask,
    get_workflow_engine,
    is_valid_workflow_transition,
)

pytestmark = pytest.mark.kiwi_id(2876)


def _request(settings: Settings) -> Request:
    """构造带配置的请求对象（提供者只读 `app.state.settings`）。

    Args:
        settings: 应用配置。

    Returns:
        Request: 请求对象。
    """
    scope: dict[str, Any] = {  # bare-collections:allow - ASGI scope 由框架强制为内置 dict
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/",
        "raw_path": b"/",
        "query_string": b"",
        "root_path": "",
        "headers": [],
        "client": ("127.0.0.1", 4321),
        "server": ("testserver", 80),
        "state": ConcurrentStableDict(),
        "app": SimpleNamespace(state=SimpleNamespace(settings=settings)),
    }
    return Request(scope)


class TestConstants(UnitCase):
    """常量：实例状态清单、占位标识与审批动作取值。"""

    def test_status_list_covers_lifecycle(self) -> None:
        """状态清单为运行中 / 已完成 / 已驳回 / 异常四态（顺序即展示序）。"""
        assert list(WORKFLOW_STATUS) == ["running", "finished", "rejected", "abnormal"]

    def test_placeholder_ids_are_distinct(self) -> None:
        """占位实例 id 与占位任务 id 不同（前端据此区分「未落库」）。"""
        assert NULL_INSTANCE_ID != NULL_TASK_ID
        assert NULL_INSTANCE_ID and NULL_TASK_ID

    def test_workflow_action_values(self) -> None:
        """审批动作五个取值与契约字符串一致（写库与事件负载直接用）。"""
        assert [item.value for item in WorkflowAction] == [
            "approve",
            "reject",
            "withdraw",
            "transfer",
            "comment",
        ]

    def test_status_transition_table(self) -> None:
        """合法迁移表：运行中可进入各终态；异常可恢复为运行中 / 完成或人工中止为已驳回；完成与已驳回无出边。"""
        assert {key: list(value) for key, value in WORKFLOW_STATUS_TRANSITIONS.items()} == {
            "running": ["finished", "rejected", "abnormal"],
            "finished": [],
            "rejected": [],
            "abnormal": ["running", "finished", "rejected"],
        }

    def test_is_valid_workflow_transition(self) -> None:
        """迁移谓词：运行中 / 异常合法出边放行、终态出边与非法目标均拒绝。"""
        assert is_valid_workflow_transition("running", "finished") is True
        assert is_valid_workflow_transition("running", "rejected") is True
        assert is_valid_workflow_transition("running", "abnormal") is True
        for target in ("running", "finished", "rejected"):
            assert is_valid_workflow_transition("abnormal", target) is True
        for terminal in ("finished", "rejected"):
            assert is_valid_workflow_transition(terminal, "running") is False
            assert is_valid_workflow_transition(terminal, terminal) is False
            assert is_valid_workflow_transition(terminal, "abnormal") is False
        assert is_valid_workflow_transition("abnormal", "abnormal") is False
        assert is_valid_workflow_transition("unknown", "finished") is False
        assert is_valid_workflow_transition("running", "unknown") is False


class TestValueObjects(UnitCase):
    """数据契约缺省值：新实例 / 新任务的初始状态。"""

    def test_process_definition_defaults(self) -> None:
        """流程定义缺省版本为 1（同 key 多版本共享 `definition_key`）。"""
        definition = ProcessDefinition(definition_key="leave", bpmn_xml="<xml/>")

        assert definition.version == 1
        assert definition.definition_key == "leave"

    def test_process_instance_defaults(self) -> None:
        """流程实例缺省为运行中、业务位与当前节点为空、摘要回放载荷缺省 None。"""
        instance = ProcessInstance(process_id="p-1")

        assert instance.status == "running"
        assert instance.definition_key == ""
        assert instance.business_type == ""
        assert instance.business_id == ""
        assert instance.current_node == ""
        assert instance.summary_payload is None

    def test_workflow_task_defaults(self) -> None:
        """待办任务缺省为待处理。"""
        task = WorkflowTask(task_id="t-1", instance_id="p-1", node_id="n-1", assignee="7")

        assert task.status == "pending"

    def test_contracts_are_frozen(self) -> None:
        """契约值对象冻结且事件触发结果默认空列表 / 零计数。"""
        result = WorkflowEventTriggerResultValue(event_type="message", event_name="m", status="unmatched")
        assert result.matched == 0 and result.truncated is False and list(result.instances) == []
        item = WorkflowEventInstanceResultValue(wait_id="1", instance_id="2", node_id="n", outcome="triggered")
        assert item.instance_status == "" and item.current_node_id == ""
        with pytest.raises(AttributeError):
            result.status = "triggered"  # type: ignore[misc]
        instance = ProcessInstance(process_id="p-1")
        with pytest.raises(Exception):  # noqa: B017 - frozen dataclass 写保护异常类型由 dataclasses 给定
            cast("Any", instance).status = "finished"


class TestContractShape(UnitCase):
    """契约形状：插件键、缺省实现名、契约版本与抽象性。"""

    def test_plugin_keys(self) -> None:
        """能力域键与插件键同为 `workflow_engine`（装配期按此解析）。"""
        assert (BaseWorkflowEngine.key, BaseWorkflowEngine.plugin_key) == ("workflow_engine", "workflow_engine")

    def test_default_implementation_is_null(self) -> None:
        """未声明实现名时登记为 null（占位实现承接，服务仍可启动）。"""
        assert BaseWorkflowEngine.plugin_name == "null"
        assert BaseWorkflowEngine.contract_version == DEFAULT_CONTRACT_VERSION

    def test_contract_is_abstract(self) -> None:
        """契约不可直接实例化（部署 / 启动 / 动作 / 撤回 / 转办 / 中止 / 恢复方法必须实现）。"""
        with pytest.raises(TypeError):
            cast("Any", BaseWorkflowEngine)()

    def test_start_accepts_optional_lifecycle_kwargs(self) -> None:
        """启动契约只增可选关键字参数，缺省 None 保持既有位置调用兼容。"""
        parameters = inspect.signature(BaseWorkflowEngine.start).parameters
        for name in ("definition_key", "business_type", "business_id"):
            assert parameters[name].default is inspect.Parameter.empty
        for name in ("variables", "idempotency_key", "initiator_id", "initiator_name"):
            assert parameters[name].kind is inspect.Parameter.KEYWORD_ONLY
            assert parameters[name].default is None

    def test_abnormal_management_methods_are_abstract(self) -> None:
        """中止 / 恢复 / 事件触发为抽象契约方法，可选关键字参数以保持旧调用兼容。"""
        for method_name in ("abort_instance", "resume_instance"):
            method = getattr(BaseWorkflowEngine, method_name)
            assert getattr(method, "__isabstractmethod__", False) is True
            parameters = inspect.signature(method).parameters
            assert parameters["instance_id"].default is inspect.Parameter.empty
            for name in ("operator_id", "comment", "idempotency_key"):
                assert parameters[name].kind is inspect.Parameter.KEYWORD_ONLY
                assert parameters[name].default is None
        trigger = BaseWorkflowEngine.trigger_event
        assert getattr(trigger, "__isabstractmethod__", False) is True
        trigger_params = inspect.signature(trigger).parameters
        assert trigger_params["event_type"].default is inspect.Parameter.empty
        assert trigger_params["event_name"].default is inspect.Parameter.empty
        for name in (
            "correlation_key",
            "business_type",
            "business_id",
            "payload",
            "trigger_ref",
            "idempotency_key",
        ):
            assert trigger_params[name].kind is inspect.Parameter.KEYWORD_ONLY
            assert trigger_params[name].default is None


class TestProvider(UnitCase):
    """提供者：读 `[workflow_engine].provider` 并带契约版本解析。"""

    def test_provider_resolves_configured_implementation(self) -> None:
        """解析时使用配置中的实现名与契约版本（解析结果原样返回）。"""
        settings = Settings.model_validate({"workflow_engine": {"provider": "spiff"}})
        recorded: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        sentinel = object()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            recorded.set("plugin_key", plugin_key)
            recorded.set("provider", provider or "")
            recorded.set("version", expected_version or "")
            return sentinel

        self.monkeypatch.setattr(base_module, "resolve_plugin", _resolve)

        resolved = get_workflow_engine(_request(settings))

        assert resolved is sentinel
        assert dict(recorded) == {
            "plugin_key": "workflow_engine",
            "provider": "spiff",
            "version": DEFAULT_CONTRACT_VERSION,
        }

    def test_provider_passes_through_empty_provider(self) -> None:
        """未配置实现名时把空串传给解析层（由注册表回落 null 实现）。"""
        settings = Settings.model_validate({"workflow_engine": {}})
        recorded: ConcurrentStableDict[str, str] = ConcurrentStableDict()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            recorded.set("provider", provider or "")
            return object()

        self.monkeypatch.setattr(base_module, "resolve_plugin", _resolve)

        get_workflow_engine(_request(settings))

        assert recorded.get("provider") == ""

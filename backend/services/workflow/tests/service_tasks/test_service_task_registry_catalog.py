"""服务任务处理器登记、清单与校验测试（Kiwi 3589，03_06）。

覆盖：
- 平台内建处理器声明 / 注册表契约 / 注册通道重复键与非法描述符拒启；
- 映射契约纯函数（JSON 解析 / `$var` 变量引用 / 类型匹配 / 入参解析 / 出参校验 / 输出映射）；
- BPMN `serviceTask` 属性与映射契约校验（处理器存在 / 入参 / 出参 / 定位）；
- 清单接口 HTTP 契约（登录态 / `wf:query` / 响应结构 / 排序 / 空目录 / 权限绑定拒绝）。
"""

# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportPrivateUsage=false

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi.routing import APIRoute

from bms_core.collaboration.usage import DEGRADE_EMPTY, DEGRADE_NONE, CapabilityUsage
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableFrozenSet,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.exceptions import CatalogError
from bms_core.core.exceptions import PermissionError as BizPermissionError
from bms_core.permission.base import BasePermissionChecker
from bms_workflow.domains.workflow.api.service_task import (
    list_service_task_handlers,
)
from bms_workflow.domains.workflow.api.service_task import (
    router as service_task_router,
)
from bms_workflow.domains.workflow.schemas.service_task import (
    ServiceTaskFieldItem,
    ServiceTaskHandlerItem,
    ServiceTaskHandlerListResult,
)
from bms_workflow.domains.workflow.services.definition.bpmn_validator import BpmnDefinitionValidator
from bms_workflow.domains.workflow.services.definition.service_tasks import EmptyServiceTaskHandlerCatalog
from bms_workflow.domains.workflow.services.service_task import (
    registry as registry_module,
)
from bms_workflow.domains.workflow.services.service_task.builtin import (
    PLATFORM_ECHO_HANDLER_KEY,
    PLATFORM_USER_LOOKUP_HANDLER_KEY,
    PlatformEchoHandler,
    PlatformUserLookupHandler,
    builtin_declarations,
    default_service_task_registry,
)
from bms_workflow.domains.workflow.services.service_task.contracts import (
    apply_output_mapping,
    extract_var_reference_path,
    is_variable_reference,
    matches_type,
    parse_json_mapping,
    parse_output_mapping,
    resolve_input_mapping,
    resolve_variable_path,
    validate_input_mapping_object,
    validate_json_value_for_vars,
    validate_output_mapping_object,
    validate_outputs,
)
from bms_workflow.domains.workflow.services.service_task.descriptors import (
    ERROR_POLICY_FAIL,
    ERROR_POLICY_RETRY,
    IMPLEMENTATION_CAPABILITY,
    IMPLEMENTATION_IN_PROCESS,
    ServiceTaskFieldSchema,
    ServiceTaskHandlerDescriptor,
    validate_handler_descriptor,
)
from bms_workflow.domains.workflow.services.service_task.handlers import (
    BaseServiceTaskHandler,
    ServiceTaskExecutionFailure,
    ServiceTaskHandlerContext,
    ServiceTaskInvocation,
)
from bms_workflow.domains.workflow.services.service_task.registry import (
    ServiceTaskHandlerRegistry,
    default_allowed_capabilities,
)
from tests_support.service_cases import ServiceUnitCase, WorkflowCase

pytestmark = pytest.mark.kiwi_id(3589)

_NS = (
    'xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:bms="http://bms.local/schema/bpmn" '
    'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
)


def _service_xml(attrs: str) -> str:
    """构造单服务任务最小流程（start → serviceTask → end）。"""
    body = (
        '<bpmn:startEvent id="s"/>'
        f'<bpmn:serviceTask id="svc" name="服务任务"{attrs}/>'
        '<bpmn:endEvent id="e"/>'
        '<bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="svc"/>'
        '<bpmn:sequenceFlow id="f2" sourceRef="svc" targetRef="e"/>'
    )
    return (
        f'<bpmn:definitions {_NS} id="D1" targetNamespace="http://bms.local/bpmn">'
        f'<bpmn:process id="p1" name="服务任务流程" isExecutable="true">{body}</bpmn:process>'
        "</bpmn:definitions>"
    )


def _attr(name: str, value: str) -> str:
    """构造单行扩展属性（单引号值避免 JSON 双引号转义）。"""
    return f" bms:{name}='{value}'"


def _codes(xml: str, *, validator: BpmnDefinitionValidator) -> ConcurrentStableList[str]:
    """执行结构校验并返回全部问题码（并发集合）。"""
    report = validator.validate(xml)
    return ConcurrentStableList(issue.code for issue in report.issues.to_list())


def _validator() -> BpmnDefinitionValidator:
    """构造使用默认内建注册表的校验器。"""
    return BpmnDefinitionValidator(handler_catalog=default_service_task_registry())


class _EchoHandler(BaseServiceTaskHandler):
    """可重用回显处理器（自定义注册表测试使用）。"""

    handler_key: str = "demo.handler"

    async def execute(
        self,
        invocation: ServiceTaskInvocation,
        context: ServiceTaskHandlerContext,
    ) -> ConcurrentStableDict[str, object]:
        del context
        result: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        result.set("echo", invocation.inputs.get("value"))
        return result


class _EmptyHandler(BaseServiceTaskHandler):
    """空处理器（仅用于注册拒绝测试的 handler_key 不匹配场景）。"""

    handler_key: str = "other.handler"

    async def execute(
        self,
        invocation: ServiceTaskInvocation,
        context: ServiceTaskHandlerContext,
    ) -> ConcurrentStableDict[str, object]:
        del invocation, context
        return ConcurrentStableDict()


def _descriptor(**overrides: object) -> ServiceTaskHandlerDescriptor:
    """构造合法基础描述符（覆写字段用于非法校验测试）。"""
    base = ServiceTaskHandlerDescriptor(
        handler_key="demo.handler",
        name="示例处理器",
        description="示例说明",
        implementation=IMPLEMENTATION_IN_PROCESS,
        capability_name=None,
        input_fields=ConcurrentStableFrozenList(
            (
                ServiceTaskFieldSchema(name="value", type="any", required=False, description="值"),
                ServiceTaskFieldSchema(name="count", type="number", required=True, description="数量"),
            )
        ),
        output_fields=ConcurrentStableFrozenList(
            (ServiceTaskFieldSchema(name="echo", type="string", required=True, description="回显"),)
        ),
        timeout_seconds=5.0,
        error_policy=ERROR_POLICY_FAIL,
        max_retries=0,
        retry_backoff_seconds=0.0,
        rate_limit_per_minute=0,
        required_permission=None,
        sensitive_input_fields=ConcurrentStableFrozenSet(("value",)),
    )
    return replace(base, **cast("Any", overrides))


def _fields(*items: ServiceTaskFieldSchema) -> ConcurrentStableFrozenList[ServiceTaskFieldSchema]:
    """构造字段契约冻结列表。"""
    return ConcurrentStableFrozenList(items)


class TestBuiltinRegistry(ServiceUnitCase):
    """内建声明、默认注册表与注册通道契约。"""

    async def test_default_registry_lists_builtin_handlers_sorted(self) -> None:
        """默认注册表仅含两个内建处理器，描述符完整且按处理器键升序。"""
        registry = default_service_task_registry()
        assert registry is default_service_task_registry()
        assert default_allowed_capabilities() == ConcurrentStableFrozenSet(
            {"mdm.mdm.approver-resolve", "platform.user.query"}
        )
        assert registry.registered_handler_keys() == ConcurrentStableFrozenSet(
            {PLATFORM_ECHO_HANDLER_KEY, PLATFORM_USER_LOOKUP_HANDLER_KEY}
        )
        descriptors = registry.descriptors()
        assert [item.handler_key for item in descriptors] == [
            PLATFORM_ECHO_HANDLER_KEY,
            PLATFORM_USER_LOOKUP_HANDLER_KEY,
        ]
        echo = descriptors[0]
        assert echo.implementation == IMPLEMENTATION_IN_PROCESS
        assert echo.capability_name is None
        assert [(item.name, item.type, item.required) for item in echo.input_fields] == [("value", "any", False)]
        assert [(item.name, item.type, item.required) for item in echo.output_fields] == [("echo", "any", True)]
        assert (echo.timeout_seconds, echo.error_policy, echo.max_retries) == (5.0, ERROR_POLICY_FAIL, 0)
        assert (echo.retry_backoff_seconds, echo.rate_limit_per_minute) == (0.0, 0)
        assert echo.required_permission is None
        lookup = descriptors[1]
        assert lookup.implementation == IMPLEMENTATION_IN_PROCESS
        assert lookup.capability_name == "platform.user.query"
        assert [(item.name, item.type, item.required) for item in lookup.input_fields] == [("user_id", "number", True)]
        assert [(item.name, item.type, item.required) for item in lookup.output_fields] == [
            ("found", "boolean", True),
            ("name", "string", False),
            ("status", "string", False),
        ]
        assert registry.get(PLATFORM_ECHO_HANDLER_KEY) is not None
        assert registry.get("missing") is None
        assert registry.get_handler(PLATFORM_ECHO_HANDLER_KEY) == echo
        assert registry.get_handler("missing") is None
        empty_catalog = EmptyServiceTaskHandlerCatalog()
        assert empty_catalog.registered_handler_keys() == ConcurrentStableFrozenSet()
        assert empty_catalog.get_handler("anything") is None
        declarations = builtin_declarations()
        assert [descriptor.handler_key for descriptor, _handler in declarations] == [
            PLATFORM_ECHO_HANDLER_KEY,
            PLATFORM_USER_LOOKUP_HANDLER_KEY,
        ]
        assert isinstance(declarations.to_list()[0][1], PlatformEchoHandler)
        assert isinstance(declarations.to_list()[1][1], PlatformUserLookupHandler)

        self.monkeypatch.setattr(
            registry_module,
            "WORKFLOW_CAPABILITY_USAGES",
            ConcurrentStableList(
                (
                    CapabilityUsage(name="x.y.z", degrade=DEGRADE_EMPTY, reason="降级"),
                    CapabilityUsage(name="platform.user.query", degrade=DEGRADE_NONE),
                )
            ),
        )
        assert default_allowed_capabilities() == ConcurrentStableFrozenSet({"platform.user.query"})

    async def test_register_channel_duplicate_mismatch_and_type(self) -> None:
        """注册通道：重复键 / 处理器键不一致 / 处理器类型非法均拒；独立实例不污染默认表。"""
        registry = ServiceTaskHandlerRegistry(allowed_capabilities=ConcurrentStableFrozenSet({"platform.user.query"}))
        handler = _EchoHandler()
        descriptor = _descriptor()
        registry.register(descriptor, handler)
        assert registry.get("demo.handler") is not None
        with pytest.raises(CatalogError, match="处理器键重复登记"):
            registry.register(descriptor, handler)
        with pytest.raises(CatalogError, match="处理器键不一致"):
            registry.register(_descriptor(), _EmptyHandler())
        with pytest.raises(CatalogError, match="处理器实现类型非法"):
            registry.register(_descriptor(), cast("Any", object()))
        assert "demo.handler" not in default_service_task_registry().registered_handler_keys()

    async def test_descriptor_validation_rejects_invalid_values(self) -> None:
        """描述符校验覆盖键 / 名称 / 实现 / 能力 / 字段 / 策略 / 权限的全部非法分支。"""
        allowed = ConcurrentStableFrozenSet({"platform.user.query"})
        invalid_descriptors = [
            _descriptor(handler_key="1bad"),
            _descriptor(handler_key="x" * 129),
            _descriptor(name=""),
            _descriptor(name="名" * 129),
            _descriptor(description="说" * 513),
            _descriptor(implementation="remote"),
            _descriptor(implementation=IMPLEMENTATION_CAPABILITY, capability_name=None),
            _descriptor(implementation=IMPLEMENTATION_CAPABILITY, capability_name=""),
            _descriptor(implementation=IMPLEMENTATION_CAPABILITY, capability_name="platform.other.cap"),
            _descriptor(input_fields=_fields(ServiceTaskFieldSchema(name="bad key", type="any"))),
            _descriptor(
                input_fields=_fields(
                    ServiceTaskFieldSchema(name="dup", type="any"),
                    ServiceTaskFieldSchema(name="dup", type="string"),
                )
            ),
            _descriptor(input_fields=_fields(ServiceTaskFieldSchema(name="value", type="decimal"))),
            _descriptor(input_fields=_fields(ServiceTaskFieldSchema(name="value", type="any", description="描" * 257))),
            _descriptor(input_fields=_fields(cast("Any", object()))),
            _descriptor(sensitive_input_fields=ConcurrentStableFrozenSet({"missing"})),
            _descriptor(timeout_seconds=0.0),
            _descriptor(timeout_seconds=cast("Any", "5")),
            _descriptor(timeout_seconds=31.0),
            _descriptor(timeout_seconds=float("nan")),
            _descriptor(error_policy="ignore"),
            _descriptor(error_policy=ERROR_POLICY_FAIL, max_retries=1),
            _descriptor(error_policy=ERROR_POLICY_RETRY, max_retries=6),
            _descriptor(error_policy=ERROR_POLICY_RETRY, max_retries=-1),
            _descriptor(retry_backoff_seconds=-1.0),
            _descriptor(retry_backoff_seconds=11.0),
            _descriptor(retry_backoff_seconds=float("inf")),
            _descriptor(rate_limit_per_minute=-1),
            _descriptor(rate_limit_per_minute=100001),
            _descriptor(required_permission="BadPermission"),
        ]
        for descriptor in invalid_descriptors:
            with pytest.raises(CatalogError) as caught:
                validate_handler_descriptor(descriptor, allowed_capabilities=allowed)
            assert "服务任务处理器描述符非法" in str(caught.value)
        validate_handler_descriptor(_descriptor(), allowed_capabilities=allowed)
        validate_handler_descriptor(
            _descriptor(
                implementation=IMPLEMENTATION_CAPABILITY,
                capability_name="platform.user.query",
                timeout_seconds=30.0,
                error_policy=ERROR_POLICY_RETRY,
                max_retries=5,
                retry_backoff_seconds=10.0,
                rate_limit_per_minute=100000,
                required_permission="wf:define",
            ),
            allowed_capabilities=allowed,
        )


class TestMappingContracts(ServiceUnitCase):
    """映射契约纯函数（解析 / 变量引用 / 类型 / 入参 / 出参）。"""

    async def test_parse_and_variable_reference_helpers(self) -> None:
        """JSON 映射解析与 `$var` 引用对象形态校验。"""
        assert parse_json_mapping("") == ConcurrentStableDict()
        parsed = parse_json_mapping('{"a": 1, "b": {"$var": "x.y"}}')
        assert parsed.get("a") == 1
        for raw in ("{bad", "[]", "123"):
            with pytest.raises(ValueError):
                parse_json_mapping(raw)
        assert is_variable_reference({"$var": "a"}) is True
        assert is_variable_reference({"$var": "a", "x": 1}) is True
        assert is_variable_reference({"x": 1}) is False
        assert is_variable_reference("text") is False
        assert extract_var_reference_path({"$var": " amount.total "}) == "amount.total"
        with pytest.raises(ValueError, match="不是变量引用对象"):
            extract_var_reference_path({"x": 1})
        for bad in (
            {"$var": "a", "x": 1},
            {"$var": 1},
            {"$var": ""},
            {"$var": "x" * 129},
            {"$var": "a..b"},
        ):
            with pytest.raises(ValueError):
                extract_var_reference_path(bad)
        assert validate_json_value_for_vars({"a": [{"$var": "x.y"}, {"n": {"$var": "z"}}]}) is None
        assert validate_json_value_for_vars({"$var": "a", "b": 1}) is not None
        assert validate_json_value_for_vars({"$var": "a", 1: 2}) is not None
        assert validate_json_value_for_vars({"$var": ""}) is not None
        assert validate_json_value_for_vars({"a": {"$var": "bad-path"}}) is not None
        assert validate_json_value_for_vars({1: "x"}) is not None
        assert validate_json_value_for_vars([{"$var": 3}]) is not None
        assert validate_json_value_for_vars("plain") is None
        with pytest.raises(ValueError, match="单键"):
            extract_var_reference_path({"$var": "a", 1: 2})

    async def test_type_matching_and_variable_path(self) -> None:
        """六类值类型匹配与变量路径逐段解析。"""
        assert matches_type("x", "string") is True
        assert matches_type(1, "string") is False
        assert matches_type(1, "number") is True
        assert matches_type(1.5, "number") is True
        assert matches_type(True, "number") is False
        assert matches_type(float("nan"), "number") is False
        assert matches_type(True, "boolean") is True
        assert matches_type(1, "boolean") is False
        assert matches_type([1], "list") is True
        assert matches_type((1,), "list") is True
        assert matches_type("x", "list") is False
        assert matches_type({"a": 1}, "object") is True
        assert matches_type([], "object") is False
        assert matches_type(None, "any") is True
        assert matches_type(1, "unknown") is False
        variables = cast(
            "ConcurrentStableFrozenDict[str, object]",
            ConcurrentStableFrozenDict({"a": {"b": {"c": 7}}, "nil": None}),
        )
        found, value = resolve_variable_path(variables, "a.b.c")
        assert found is True and value == 7
        assert resolve_variable_path(variables, "a.missing") == (False, None)
        assert resolve_variable_path(variables, "nil.x") == (False, None)

    async def test_input_mapping_validation_and_resolution(self) -> None:
        """入参映射静态校验与执行期解析（字面量 / 变量引用 / 嵌套 / 失败分支）。"""
        descriptor = _descriptor()
        valid: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        valid.set("count", 2)
        valid.set("value", {"$var": "data.value"})
        assert validate_input_mapping_object(descriptor, valid).to_list() == []

        invalid: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        invalid.set("unknown", 1)
        invalid.set("count", "not-number")
        assert validate_input_mapping_object(descriptor, invalid).to_list() == [
            "未声明的入参字段：unknown",
            "入参 count 类型不符（期望 number）",
        ]
        bad_var: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        bad_var.set("count", 1)
        bad_var.set("value", {"$var": "bad-path"})
        assert validate_input_mapping_object(descriptor, bad_var).to_list() == [
            "入参 value 映射非法：变量引用路径形态非法：bad-path"
        ]

        empty: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        assert validate_input_mapping_object(descriptor, empty).to_list() == ["缺少必填入参：count"]

        variables = cast(
            "ConcurrentStableFrozenDict[str, object]",
            ConcurrentStableFrozenDict({"data": {"value": "hello"}, "n": 3, "items": [1, 2]}),
        )
        resolved = resolve_input_mapping(descriptor, '{"count": 2, "value": {"$var": "data.value"}}', variables)
        assert resolved.to_dict() == {"count": 2, "value": "hello"}
        nested = resolve_input_mapping(
            _descriptor(input_fields=_fields(ServiceTaskFieldSchema(name="obj", type="object", required=True))),
            '{"obj": {"n": {"$var": "n"}, "arr": [{"$var": "items"}, "x"]}}',
            variables,
        )
        assert nested.get("obj") == {"n": 3, "arr": [[1, 2], "x"]}

        optional_missing = resolve_input_mapping(
            descriptor,
            '{"count": 1, "value": {"$var": "missing"}}',
            variables,
        )
        assert optional_missing.to_dict() == {"count": 1}

        failure_cases = [
            ("{bad", "service_task_input_invalid"),
            ('{"count": "x"}', "service_task_input_invalid"),
            ('{"value": "v"}', "service_task_input_invalid"),
            ('{"count": {"$var": "missing"}}', "service_task_input_invalid"),
            ('{"count": {"$var": "data.value"}}', "service_task_input_invalid"),
        ]
        for raw, expected in failure_cases:
            with pytest.raises(ServiceTaskExecutionFailure) as caught:
                resolve_input_mapping(descriptor, raw, variables)
            assert caught.value.reason == expected
        nested_missing = _descriptor(
            input_fields=_fields(ServiceTaskFieldSchema(name="obj", type="object", required=True)),
        )
        with pytest.raises(ServiceTaskExecutionFailure) as caught:
            resolve_input_mapping(nested_missing, '{"obj": {"m": {"$var": "missing"}}}', variables)
        assert caught.value.reason == "service_task_input_invalid"

    async def test_output_mapping_and_validation(self) -> None:
        """出参映射解析 / 出参契约校验 / 默认同名与重命名写回。"""
        descriptor = _descriptor()
        valid_mapping: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        valid_mapping.set("echo", "result")
        assert validate_output_mapping_object(descriptor, valid_mapping).to_list() == []
        bad_mapping: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        bad_mapping.set("missing", "x")
        bad_mapping.set("echo", "bad name")
        bad_mapping.set("1bad", "y")
        assert validate_output_mapping_object(descriptor, bad_mapping).to_list() == [
            "未声明的出参映射字段：missing",
            "输出映射目标变量名非法：echo",
            "输出映射键非法：'1bad'",
        ]
        assert validate_output_mapping_object(None, valid_mapping).to_list() == []
        parsed = parse_output_mapping(descriptor, '{"echo": "renamed"}')
        assert parsed.to_dict() == {"echo": "renamed"}
        for raw in ("{bad", "[]", '{"missing": "x"}', '{"echo": "bad name"}', '{"echo": 1}'):
            with pytest.raises(ServiceTaskExecutionFailure) as caught:
                parse_output_mapping(descriptor, raw)
            assert caught.value.reason == "service_task_output_invalid"

        outputs: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        outputs.set("echo", "hi")
        validated = validate_outputs(descriptor, outputs)
        assert validated.to_dict() == {"echo": "hi"}
        assert apply_output_mapping(descriptor, validated, ConcurrentStableDict()).to_dict() == {"echo": "hi"}
        assert apply_output_mapping(descriptor, validated, parsed).to_dict() == {"renamed": "hi"}
        for raw in (None, "text", {"unknown": 1}, {"echo": 1}, {}):
            with pytest.raises(ServiceTaskExecutionFailure) as caught:
                validate_outputs(descriptor, raw)
            assert caught.value.reason == "service_task_output_invalid"


class TestBpmnServiceTaskValidation(ServiceUnitCase):
    """BPMN 服务任务属性与映射契约校验（默认注册表 / 空目录）。"""

    async def test_valid_registered_service_tasks_pass(self) -> None:
        """已登记处理器的合法入参 / 出参映射 XML 通过结构校验；空目录仍全拒。"""
        validator = _validator()
        assert _codes(_service_xml(_attr("handlerKey", "platform.echo")), validator=validator).to_list() == []
        assert (
            _codes(
                _service_xml(
                    _attr("handlerKey", "platform.echo")
                    + _attr("inputMapping", '{"value":{"$var":"amount"}}')
                    + _attr("outputMapping", '{"echo":"echo_out"}')
                ),
                validator=validator,
            ).to_list()
            == []
        )
        assert (
            _codes(
                _service_xml(
                    _attr("handlerKey", "platform.user.lookup")
                    + _attr("inputMapping", '{"user_id": 1001}')
                    + _attr("outputMapping", '{"found":"ok"}')
                ),
                validator=validator,
            ).to_list()
            == []
        )
        assert _codes(
            _service_xml(_attr("handlerKey", "platform.echo")),
            validator=BpmnDefinitionValidator(),
        ).to_list() == ["SERVICE_HANDLER_UNREGISTERED"]

    async def test_service_task_attribute_errors(self) -> None:
        """handlerKey 缺失 / 超长 / 未登记 / 标准 implementation / 未知 bms 属性拒绝。"""
        validator = _validator()
        assert "MISSING_REQUIRED_ATTRIBUTE" in _codes(_service_xml(""), validator=validator)
        assert "INVALID_ATTRIBUTE_VALUE" in _codes(_service_xml(_attr("handlerKey", "a" * 129)), validator=validator)
        assert "SERVICE_HANDLER_UNREGISTERED" in _codes(
            _service_xml(_attr("handlerKey", "unknown_handler")), validator=validator
        )
        assert "SERVICE_HANDLER_UNREGISTERED" in _codes(
            _service_xml(_attr("handlerKey", "https://evil.example")), validator=validator
        )
        assert "UNSUPPORTED_ATTRIBUTE" in _codes(
            _service_xml(' implementation="evil" ' + _attr("handlerKey", "platform.echo")),
            validator=validator,
        )
        assert "UNSUPPORTED_ATTRIBUTE" in _codes(
            _service_xml(_attr("handlerKey", "platform.echo") + _attr("unknownAttr", "x")),
            validator=validator,
        )

    async def test_input_mapping_contract_errors(self) -> None:
        """入参映射 JSON / 键名 / 描述符契约 / 必填 / 类型 / `$var` 引用错误定位。"""
        validator = _validator()
        echo_base = _attr("handlerKey", "platform.echo")
        lookup_base = _attr("handlerKey", "platform.user.lookup")
        error_cases = [
            (echo_base + _attr("inputMapping", "{bad"), "bms:inputMapping"),
            (echo_base + _attr("inputMapping", "[]"), "bms:inputMapping"),
            (echo_base + _attr("inputMapping", '{"bad key": 1}'), "bms:inputMapping"),
            (echo_base + _attr("inputMapping", '{"unknown": 1}'), "bms:inputMapping"),
            (lookup_base, "bms:inputMapping"),
            (lookup_base + _attr("inputMapping", '{"user_id": "x"}'), "bms:inputMapping"),
            (lookup_base + _attr("inputMapping", '{"user_id": {"$var": "a", "x": 1}}'), "bms:inputMapping"),
            (lookup_base + _attr("inputMapping", '{"user_id": {"$var": 1}}'), "bms:inputMapping"),
            (lookup_base + _attr("inputMapping", '{"user_id": {"$var": "bad-path"}}'), "bms:inputMapping"),
            (
                echo_base + _attr("inputMapping", '{"value": [{"$var": "a"}, {"$var": 2}]}'),
                "bms:inputMapping",
            ),
            (
                echo_base + _attr("inputMapping", '{"value":"' + "x" * 2001 + '"}'),
                "bms:inputMapping",
            ),
        ]
        for attrs, prop in error_cases:
            report = validator.validate(_service_xml(attrs))
            issues = [item for item in report.issues.to_list() if item.code == "SERVICE_HANDLER_INVALID"]
            assert issues, [(item.code, item.property, item.message) for item in report.issues.to_list()]
            assert issues[0].element_id == "svc"
            assert issues[0].element_type == "serviceTask"
            assert issues[0].property == prop

        unregistered = _service_xml(_attr("handlerKey", "unknown_handler") + _attr("inputMapping", '{"bad key": 1}'))
        codes = _codes(unregistered, validator=validator)
        assert "SERVICE_HANDLER_UNREGISTERED" in codes
        assert "SERVICE_HANDLER_INVALID" in codes
        valid_unregistered = _service_xml(
            _attr("handlerKey", "unknown_handler") + _attr("inputMapping", '{"amount": 1}')
        )
        assert _codes(valid_unregistered, validator=validator).to_list() == ["SERVICE_HANDLER_UNREGISTERED"]

    async def test_output_mapping_contract_errors(self) -> None:
        """出参映射 JSON / 未知出参键 / 目标变量名 / 超长错误定位。"""
        validator = _validator()
        echo_base = _attr("handlerKey", "platform.echo")
        error_cases = [
            echo_base + _attr("outputMapping", "{bad"),
            echo_base + _attr("outputMapping", "[]"),
            echo_base + _attr("outputMapping", '{"unknown": "x"}'),
            echo_base + _attr("outputMapping", '{"echo": "bad name"}'),
            echo_base + _attr("outputMapping", '{"echo": 1}'),
            echo_base + _attr("outputMapping", '{"bad key": "x"}'),
            _attr("handlerKey", "unknown_handler") + _attr("outputMapping", '{"echo": "bad name"}'),
            echo_base + _attr("outputMapping", '{"echo":"' + "a" * 2001 + '"}'),
        ]
        for attrs in error_cases:
            report = validator.validate(_service_xml(attrs))
            issues = [item for item in report.issues.to_list() if item.code == "SERVICE_HANDLER_INVALID"]
            assert issues, [(item.code, item.property, item.message) for item in report.issues.to_list()]
            assert issues[0].element_id == "svc"
            assert issues[0].property == "bms:outputMapping"


class _DenyChecker(BasePermissionChecker):
    """权限拒绝检查器替身。"""

    auto_register = False

    def check(self, code: str) -> bool:
        """恒拒绝。"""
        del code
        return False


def _deny_checker(_request: object) -> BasePermissionChecker:
    """恒返回拒绝检查器的提供者替身。"""
    return _DenyChecker()


class TestServiceTaskCatalogApi(WorkflowCase):
    """处理器清单接口 HTTP 契约与权限绑定。"""

    async def test_catalog_endpoint_returns_full_descriptors(self) -> None:
        """登录态 + wf:query 返回 `{handlers,total}` 完整描述符，按处理器键升序。"""
        response = await self.http.get("/api/v1/wf/service-task-handlers")
        self.assert_no_error(response)
        data = response.json()["data"]
        assert set(data.keys()) == {"handlers", "total"}
        assert data["total"] == 2
        handlers = data["handlers"]
        assert [item["handler_key"] for item in handlers] == [
            PLATFORM_ECHO_HANDLER_KEY,
            PLATFORM_USER_LOOKUP_HANDLER_KEY,
        ]
        echo = handlers[0]
        assert echo["name"] == "回显处理器"
        assert echo["implementation"] == IMPLEMENTATION_IN_PROCESS
        assert echo["capability_name"] is None
        assert echo["input_fields"] == [{"name": "value", "type": "any", "required": False, "description": "回显值"}]
        assert echo["output_fields"] == [{"name": "echo", "type": "any", "required": True, "description": "回显结果"}]
        assert echo["error_policy"] == ERROR_POLICY_FAIL
        assert echo["max_retries"] == 0
        assert echo["rate_limit_per_minute"] == 0
        assert echo["required_permission"] is None
        assert echo["sensitive_input_fields"] == []
        lookup = handlers[1]
        assert lookup["capability_name"] == "platform.user.query"
        assert lookup["input_fields"][0]["name"] == "user_id"
        assert [item["name"] for item in lookup["output_fields"]] == ["found", "name", "status"]

    async def test_catalog_requires_auth(self) -> None:
        """无认证凭证访问清单接口返回 401。"""
        response = await self.http.get("/api/v1/wf/service-task-handlers", headers={"Authorization": ""})
        assert response.status_code == 401

    async def test_catalog_service_function_empty_registry(self) -> None:
        """直接调用清单服务函数：空注册表返回空清单与总数 0（默认依赖注入可替换）。"""
        result = await list_service_task_handlers(registry=ServiceTaskHandlerRegistry())
        assert result.code == 0
        assert result.data is not None
        assert isinstance(result.data, ServiceTaskHandlerListResult)
        assert result.data.model_dump() == {"handlers": [], "total": 0}
        empty_list = ServiceTaskHandlerListResult()
        assert empty_list.model_dump() == {"handlers": [], "total": 0}
        default_item = ServiceTaskHandlerItem(
            handler_key="k",
            name="名称",
            implementation=IMPLEMENTATION_IN_PROCESS,
            timeout_seconds=5.0,
            error_policy=ERROR_POLICY_FAIL,
            max_retries=0,
            retry_backoff_seconds=0.0,
            rate_limit_per_minute=0,
        )
        dumped_item = default_item.model_dump()
        assert dumped_item["input_fields"] == []
        assert dumped_item["output_fields"] == []
        assert dumped_item["sensitive_input_fields"] == []
        assert ServiceTaskFieldItem(name="a", type="any").model_dump()["required"] is False

        custom = ServiceTaskHandlerRegistry()
        custom.register(_descriptor(sensitive_input_fields=ConcurrentStableFrozenSet({"value"})), _EchoHandler())
        custom_result = await list_service_task_handlers(registry=custom)
        assert custom_result.data is not None
        assert custom_result.data.handlers.to_list()[0].sensitive_input_fields.to_list() == ["value"]

    async def test_route_permission_wiring_denied(self) -> None:
        """清单路由绑定 `wf:query`，权限拒绝抛 30001 / 403。"""
        import bms_core.permission.base as permission_base

        route_codes: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        dependency = None
        for route in service_task_router.routes:
            assert isinstance(route, APIRoute)
            assert route.methods is not None
            codes = _route_permission_codes(route)
            for method in route.methods:
                route_codes.set(f"{method} {route.path}", next(iter(codes)) if codes else "")
                for dep in route.dependencies:
                    fn = getattr(dep, "dependency", None)
                    closure = getattr(fn, "__closure__", None)
                    if closure is not None and any(
                        isinstance(cell.cell_contents, str) and cell.cell_contents == "wf:query" for cell in closure
                    ):
                        dependency = fn
        assert route_codes.to_dict() == {"GET /wf/service-task-handlers": "wf:query"}
        assert dependency is not None
        self.monkeypatch.setattr(permission_base, "get_permission_checker", _deny_checker)
        request = cast("Any", SimpleNamespace(scope={"state": {}}))
        with pytest.raises(BizPermissionError) as caught:
            await dependency(request)
        assert caught.value.code == 30001 and caught.value.http_status == 403


def _route_permission_codes(route: APIRoute) -> ConcurrentStableSet[str]:
    """递归取路由依赖中的 `wf:*` 权限码。"""
    codes: ConcurrentStableSet[str] = ConcurrentStableSet()
    stack: ConcurrentStableList[Any] = ConcurrentStableList((route.dependant,))
    while len(stack) > 0:
        dependant = stack.pop()
        closure = getattr(dependant.call, "__closure__", None)
        if closure is not None:
            for cell in closure:
                try:
                    value = cell.cell_contents
                except ValueError:  # pragma: no cover - 空闭包单元
                    continue
                if isinstance(value, str) and value.startswith("wf:"):
                    codes.add(value)
        for item in dependant.dependencies:
            stack.add(item)
    return codes

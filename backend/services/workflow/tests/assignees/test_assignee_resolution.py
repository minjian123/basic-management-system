"""审批人五类来源解析与跨服务契约语义测试（Kiwi 3577）。

覆盖：节点配置提取与快照映射；五类取值语法与表单字段变量取值校验；平台占位兼容；
`user` / `form-field` / `subject-chain`（岗位、部门、角色含平台直接角色并集）/ `dept` /
`initiator-manager` 解析与启用过滤、去重升序、上限保护；配置非法 / 缺失 / 来源不可用异常；
跨服务能力网关（mdm 解析 + 平台用户查询）请求构造与响应契约校验。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

from typing import cast

import pytest

from bms_core.collaboration.resolver import resolve_capability
from bms_core.collaboration.topology import (
    DEFAULT_TOPOLOGY_TENANT,
    TopologyEntry,
    TopologySnapshot,
    register_topology_snapshot,
)
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.context import reset_current_user_id, set_current_user_id
from bms_core.core.roots import BaseFrameworkObject
from bms_core.servicecall.base import ServiceRequest
from bms_core.services.module_registry import (
    CollaborationRecord,
    register_collaboration_records,
    register_domain_services,
)
from bms_workflow.capabilities import (
    CAPABILITY_MDM_APPROVER_RESOLVE,
    CAPABILITY_PLATFORM_USER_QUERY,
)
from bms_workflow.domains.workflow.services.assignee.clients import (
    AssigneeCapabilityGateway,
    PlatformUser,
    PlatformUserPage,
)
from bms_workflow.domains.workflow.services.assignee.config import (
    NodeConfig,
    extract_node_configs,
    node_config_from_mapping,
    node_config_to_mapping,
)
from bms_workflow.domains.workflow.services.assignee.errors import (
    ASSIGNEE_REASON_INVALID_CONFIG,
    ASSIGNEE_REASON_LIMIT_EXCEEDED,
    ASSIGNEE_REASON_MISSING,
    ASSIGNEE_REASON_SOURCE_UNAVAILABLE,
    AssigneeResolutionError,
)
from bms_workflow.domains.workflow.services.assignee.parser import (
    extract_form_field_candidate_ids,
    parse_dept_value,
    parse_form_field_path,
    parse_initiator_mode,
    parse_subject_chain,
    parse_user_ids,
)
from bms_workflow.domains.workflow.services.assignee.resolver import WorkflowAssigneeResolver
from bms_workflow.domains.workflow.services.engine.assignee import (
    AssignmentContext,
    CurrentUserAssigneeResolver,
    TaskAssignee,
)
from tests_support.collaboration import isolated_collaboration_catalogs
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3577)

_BMS_NS = "http://bms.local/schema/bpmn"
_BPMN_NS = "http://www.omg.org/spec/BPMN/20100524/MODEL"


def _bpmn(body: str) -> str:
    """包装 BPMN 定义文档（带 bms 扩展命名空间）。"""
    return (
        f'<bpmn:definitions xmlns:bpmn="{_BPMN_NS}" xmlns:bms="{_BMS_NS}" '
        'id="D1" targetNamespace="http://bms.local/bpmn">'
        f'<bpmn:process id="p" name="解析测试" isExecutable="true">{body}</bpmn:process>'
        "</bpmn:definitions>"
    )


def _task_xml(node_id: str, *, attrs: str = "") -> str:
    """用户任务元素（可按需附 bms 属性）。"""
    return f'<bpmn:userTask id="{node_id}" name="节点{node_id}"{attrs}/>'


class TestNodeConfig(ServiceUnitCase):
    """节点配置缺省 / 提取 / 映射转换。"""

    async def test_defaults_and_mapping_roundtrip(self) -> None:
        """缺省配置与映射往返；非法映射 / 非法字段类型回落缺省值。"""
        default = NodeConfig()
        assert (default.assignee_source, default.assignee_value) == ("", "")
        assert (default.multi_rule, default.timeout_value, default.timeout_unit) == ("any", "", "")
        assert default.notify is True

        config = NodeConfig(
            assignee_source="subject-chain",
            assignee_value="post:dev",
            multi_rule="all",
            timeout_value="3",
            timeout_unit="day",
            notify=False,
        )
        payload = node_config_to_mapping(config)
        restored = node_config_from_mapping(payload)
        assert restored == config

        bare = node_config_from_mapping("not-a-mapping")
        assert bare == NodeConfig()
        partial = node_config_from_mapping(
            ConcurrentStableDict({"assignee_source": 1, "assignee_value": "user:1", "multi_rule": "", "notify": "no"})
        )
        assert partial.assignee_source == ""
        assert partial.assignee_value == "user:1"
        assert partial.multi_rule == "any"
        assert partial.notify is True

    async def test_extract_user_tasks_with_defaults_and_subprocess(self) -> None:
        """提取所有用户任务（含子流程内）属性；缺省值按设计回落；空 id 跳过。"""
        body = (
            _task_xml(
                "first",
                attrs=(
                    ' bms:assigneeSource="user" bms:assigneeValue="1001,1002" '
                    'bms:multiRule="all" bms:timeoutValue="2" bms:timeoutUnit="hour" bms:notify="false"'
                ),
            )
            + '<bpmn:subProcess id="sub">'
            + _task_xml("inner")
            + '</bpmn:subProcess><bpmn:userTask name="无 id"/>'
            + _task_xml("badNotify", attrs=' bms:notify="TRUE"')
        )
        configs = extract_node_configs(_bpmn(body))
        assert set(configs) == {"first", "inner", "badNotify"}
        first = configs["first"]
        assert (first.assignee_source, first.assignee_value, first.multi_rule) == ("user", "1001,1002", "all")
        assert (first.timeout_value, first.timeout_unit, first.notify) == ("2", "hour", False)
        inner = configs["inner"]
        assert inner == NodeConfig()
        assert configs["badNotify"].notify is True

    async def test_extract_rejects_unsafe_or_invalid_xml(self) -> None:
        """DOCTYPE / ENTITY 与畸形 XML 均归配置非法。"""
        with pytest.raises(AssigneeResolutionError) as unsafe:
            extract_node_configs("<!DOCTYPE x><definitions/>")
        assert unsafe.value.reason == ASSIGNEE_REASON_INVALID_CONFIG
        with pytest.raises(AssigneeResolutionError) as broken:
            extract_node_configs("<definitions><bad></definitions>")
        assert broken.value.reason == ASSIGNEE_REASON_INVALID_CONFIG


class TestParser(ServiceUnitCase):
    """五类取值语法与表单字段变量解析。"""

    async def test_user_ids_parse(self) -> None:
        """user 清单去空白、去重升序；空项 / 非数字 / 非正数拒绝。"""
        assert list(parse_user_ids(" 1002 , 1001,1002 ")) == [1001, 1002]
        for bad in ("", "1001,", ",1001", "1001,,1002", "abc", "0", "-1", "1001,abc"):
            with pytest.raises(AssigneeResolutionError) as caught:
                parse_user_ids(bad)
            assert caught.value.reason == ASSIGNEE_REASON_INVALID_CONFIG

    async def test_subject_chain_parse(self) -> None:
        """主体链前缀与键校验（role 键须正整数）。"""
        assert parse_subject_chain("post:dev") == ("post", "dev")
        assert parse_subject_chain(" dept-manager : 1001 ") == ("dept-manager", "1001")
        assert parse_subject_chain("role:9001") == ("role", "9001")
        for bad in (
            "post",
            "unknown:1",
            ":1",
            "post:",
            "post:" + "x" * 256,
            "post:a\x01b",
            "role:abc",
            "role:0",
        ):
            with pytest.raises(AssigneeResolutionError) as caught:
                parse_subject_chain(bad)
            assert caught.value.reason == ASSIGNEE_REASON_INVALID_CONFIG

    async def test_dept_mode_and_path_parse(self) -> None:
        """部门取值 / 发起人主管策略 / 表单字段路径语法。"""
        assert parse_dept_value("rd") == ("rd", False)
        assert parse_dept_value(" 1001:subtree ") == ("1001", True)
        for bad in ("", "a:b", ":subtree", "rd:sub", "rd:subtree:x", "x" * 256, "a\x7fb"):
            with pytest.raises(AssigneeResolutionError) as caught:
                parse_dept_value(bad)
            assert caught.value.reason == ASSIGNEE_REASON_INVALID_CONFIG

        assert parse_initiator_mode(" primary ") == "primary"
        assert parse_initiator_mode("all") == "all"
        with pytest.raises(AssigneeResolutionError):
            parse_initiator_mode("none")

        assert list(parse_form_field_path(" form.approver ")) == ["form", "approver"]
        assert list(parse_form_field_path("approver")) == ["approver"]
        for bad in ("", "form..approver", ".approver", "form.", "a\x01b"):
            with pytest.raises(AssigneeResolutionError) as caught:
                parse_form_field_path(bad)
            assert caught.value.reason == ASSIGNEE_REASON_INVALID_CONFIG

    async def test_form_field_value_extraction(self) -> None:
        """表单字段变量值：标量 / 逗号字符串 / 列表；空值返回空；非法类型与项拒绝。"""
        variables: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        nested: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        nested.set("approver", 1002)
        variables.set("form", nested)
        variables.set("single", "1001")
        variables.set("multi", "1002, 1001 ,1002")
        variables.set("numbers", ConcurrentStableList((1003, "1004")))
        variables.set("blank", "   ")
        variables.set("none", None)
        variables.set("bool", True)
        variables.set("bad_type", object())
        variables.set("bad_text", "1001,abc")
        variables.set("bad_empty_item", "1001,,1002")
        variables.set("bad_number", 0)
        variables.set("bad_list", ConcurrentStableList((1001, True)))
        variables.set("bad_item_type", ConcurrentStableList((1001, 1.5)))
        variables.set("tuple_value", (1005, "1006"))
        variables.set("stable_set", ConcurrentStableSet((1007,)))

        assert list(extract_form_field_candidate_ids(variables, parse_form_field_path("form.approver"))) == [1002]
        assert list(extract_form_field_candidate_ids(variables, parse_form_field_path("single"))) == [1001]
        assert list(extract_form_field_candidate_ids(variables, parse_form_field_path("multi"))) == [1001, 1002]
        assert list(extract_form_field_candidate_ids(variables, parse_form_field_path("numbers"))) == [1003, 1004]
        assert list(extract_form_field_candidate_ids(variables, parse_form_field_path("tuple_value"))) == [1005, 1006]
        assert list(extract_form_field_candidate_ids(variables, parse_form_field_path("stable_set"))) == [1007]
        assert list(extract_form_field_candidate_ids(variables, parse_form_field_path("blank"))) == []
        assert list(extract_form_field_candidate_ids(variables, parse_form_field_path("none"))) == []
        assert list(extract_form_field_candidate_ids(variables, parse_form_field_path("missing.path"))) == []

        for key in (
            "bool",
            "bad_type",
            "bad_text",
            "bad_empty_item",
            "bad_number",
            "bad_list",
            "bad_item_type",
        ):
            with pytest.raises(AssigneeResolutionError) as caught:
                extract_form_field_candidate_ids(variables, parse_form_field_path(key))
            assert caught.value.reason == ASSIGNEE_REASON_INVALID_CONFIG

        non_mapping_mid: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        non_mapping_mid.set("form", 3)
        with pytest.raises(AssigneeResolutionError) as mid_error:
            extract_form_field_candidate_ids(non_mapping_mid, parse_form_field_path("form.approver"))
        assert mid_error.value.reason == ASSIGNEE_REASON_INVALID_CONFIG


class _FakeGateway(BaseFrameworkObject):
    """解析调试用网关替身：记录调用并返回预置组织 / 平台用户结果。"""

    def __init__(
        self,
        *,
        org_results: ConcurrentStableDict[tuple[str, str], ConcurrentStableList[int]] | None = None,
        users: ConcurrentStableList[PlatformUser] | None = None,
        role_users: ConcurrentStableList[PlatformUser] | None = None,
        org_error: Exception | None = None,
        user_error: Exception | None = None,
        role_total: int | None = None,
        users_total: int | None = None,
        page_override: PlatformUserPage | None = None,
    ) -> None:
        self.org_results = org_results if org_results is not None else ConcurrentStableDict()
        self.page_override = page_override
        self.users = users if users is not None else ConcurrentStableList()
        self.role_users = role_users if role_users is not None else ConcurrentStableList()
        self.org_error = org_error
        self.user_error = user_error
        self.role_total = role_total
        self.users_total = users_total
        self.org_calls: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()
        self.query_calls: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()

    async def resolve_organization(
        self,
        *,
        kind: str,
        key: str,
        include_children: bool = False,
        mode: str = "primary",
    ) -> ConcurrentStableList[int]:
        """记录组织解析调用并返回预置候选。"""
        call: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        call.set("kind", kind)
        call.set("key", key)
        call.set("include_children", include_children)
        call.set("mode", mode)
        self.org_calls.add(call)
        if self.org_error is not None:
            raise self.org_error
        found = self.org_results.get((kind, key))
        return ConcurrentStableList(found) if found is not None else ConcurrentStableList()

    async def query_users(
        self,
        *,
        ids: ConcurrentStableList[int] | None = None,
        status: str | None = None,
        role_id: int | None = None,
        page: int = 1,
        size: int = 200,
    ) -> PlatformUserPage:
        """记录平台查询调用并返回按预置用户过滤后的结果。"""
        del page, size
        call: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        call.set("ids", list(ids) if ids is not None else None)
        call.set("status", status)
        call.set("role_id", role_id)
        self.query_calls.add(call)
        if self.user_error is not None:
            raise self.user_error
        if role_id is not None:
            users = ConcurrentStableList(self.role_users)
            total = self.role_total if self.role_total is not None else len(users)
            return PlatformUserPage(users=users, total=total)
        if self.page_override is not None:
            return self.page_override
        candidates = ConcurrentStableSet(ids) if ids is not None else None
        selected: ConcurrentStableList[PlatformUser] = ConcurrentStableList()
        for user in self.users:
            if candidates is not None and user.user_id not in candidates:
                continue
            if status is not None and user.status != status:
                continue
            selected.add(user)
        total = self.users_total if self.users_total is not None else len(selected)
        return PlatformUserPage(users=selected, total=total)


def _users(*rows: tuple[int, str, str]) -> ConcurrentStableList[PlatformUser]:
    """构造平台用户替身清单。"""
    result: ConcurrentStableList[PlatformUser] = ConcurrentStableList()
    for user_id, name, status in rows:
        result.add(PlatformUser(user_id=user_id, name=name, status=status))
    return result


def _gateway(fake: _FakeGateway) -> AssigneeCapabilityGateway:
    """按鸭子类型强转为解析器依赖的网关。"""
    return fake  # type: ignore[return-value]


class TestResolver(ServiceUnitCase):
    """五类来源解析编排与边界。"""

    async def test_compatible_placeholder_when_config_missing(self) -> None:
        """两属性均缺失走兼容占位：当前用户优先，无当前用户回落发起人，都没有为空。"""
        resolver = WorkflowAssigneeResolver()
        context = AssignmentContext(node_id="only", node_name="唯一", initiator_id=2002)
        assert list(await resolver.resolve(context)) == [TaskAssignee(user_id=2002)]

        token = set_current_user_id(1001)
        try:
            resolved = await resolver.resolve(context)
        finally:
            reset_current_user_id(token)
        assert list(resolved) == [TaskAssignee(user_id=1001)]

        no_user = AssignmentContext(node_id="only", node_name="唯一")
        assert list(await resolver.resolve(no_user)) == []

    async def test_user_source_filters_enabled_and_rejects_invalid(self) -> None:
        """user 来源解析启用用户并回带展示名；停用 / 不存在被过滤；非法配置与全过滤缺失。"""
        fake = _FakeGateway(users=_users((1001, "甲", "enabled"), (1002, "乙", "disabled"), (1003, "丙", "enabled")))
        resolver = WorkflowAssigneeResolver(gateway=_gateway(fake))
        context = AssignmentContext(
            node_id="only",
            node_name="唯一",
            config=NodeConfig(assignee_source="user", assignee_value="1002, 1003,1001,9999"),
        )
        result = await resolver.resolve(context)
        assert list(result) == [TaskAssignee(user_id=1001, name="甲"), TaskAssignee(user_id=1003, name="丙")]
        assert fake.query_calls[0].get("status") == "enabled"
        assert list(cast("ConcurrentStableList[int]", fake.query_calls[0].get("ids"))) == [1001, 1002, 1003, 9999]

        missing = AssignmentContext(
            node_id="only",
            node_name="唯一",
            config=NodeConfig(assignee_source="user", assignee_value="1002"),
        )
        with pytest.raises(AssigneeResolutionError) as caught_missing:
            await resolver.resolve(missing)
        assert caught_missing.value.reason == ASSIGNEE_REASON_MISSING

        invalid = AssignmentContext(
            node_id="only",
            node_name="唯一",
            config=NodeConfig(assignee_source="user", assignee_value="abc"),
        )
        with pytest.raises(AssigneeResolutionError) as caught_invalid:
            await resolver.resolve(invalid)
        assert caught_invalid.value.reason == ASSIGNEE_REASON_INVALID_CONFIG

    async def test_form_field_source_and_limits(self) -> None:
        """form-field 取值解析启用用户；空值 / 缺失缺失；超限拒绝。"""
        fake = _FakeGateway(users=_users((1001, "甲", "enabled"), (1002, "乙", "enabled")))
        resolver = WorkflowAssigneeResolver(gateway=_gateway(fake), max_approvers=2)
        variables: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        variables.set("form", ConcurrentStableList((1002, "1001")))
        context = AssignmentContext(
            node_id="only",
            node_name="唯一",
            variables=variables,
            config=NodeConfig(assignee_source="form-field", assignee_value="form.approver"),
        )
        # 路径中间值非对象（form 不是映射）
        with pytest.raises(AssigneeResolutionError) as caught_mid:
            await resolver.resolve(context)
        assert caught_mid.value.reason == ASSIGNEE_REASON_INVALID_CONFIG

        nested: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        nested.set("approver", ConcurrentStableList((1002, "1001")))
        variables.set("form", nested)
        assert list(await resolver.resolve(context)) == [
            TaskAssignee(user_id=1001, name="甲"),
            TaskAssignee(user_id=1002, name="乙"),
        ]

        nested.set("approver", "1001,1002,1003")
        with pytest.raises(AssigneeResolutionError) as caught_limit:
            await resolver.resolve(context)
        assert caught_limit.value.reason == ASSIGNEE_REASON_LIMIT_EXCEEDED

        nested.set("approver", "")
        with pytest.raises(AssigneeResolutionError) as caught_missing:
            await resolver.resolve(context)
        assert caught_missing.value.reason == ASSIGNEE_REASON_MISSING

        empty_path_context = AssignmentContext(
            node_id="only",
            node_name="唯一",
            variables=variables,
            config=NodeConfig(assignee_source="form-field", assignee_value="missing.path"),
        )
        with pytest.raises(AssigneeResolutionError) as caught_absent:
            await resolver.resolve(empty_path_context)
        assert caught_absent.value.reason == ASSIGNEE_REASON_MISSING

        with pytest.raises(AssigneeResolutionError) as caught_user_limit:
            await WorkflowAssigneeResolver(gateway=_gateway(fake), max_approvers=2).resolve(
                AssignmentContext(
                    node_id="only",
                    node_name="唯一",
                    config=NodeConfig(assignee_source="user", assignee_value="1,2,3"),
                )
            )
        assert caught_user_limit.value.reason == ASSIGNEE_REASON_LIMIT_EXCEEDED

    async def test_subject_chain_post_and_dept_manager(self) -> None:
        """主体链 post / dept-manager：调用 mdm 能力并启用过滤；空结果缺失。"""
        org: ConcurrentStableDict[tuple[str, str], ConcurrentStableList[int]] = ConcurrentStableDict()
        org.set(("post", "dev"), ConcurrentStableList((1001, 1002)))
        org.set(("dept-manager", "rd"), ConcurrentStableList((1003,)))
        fake = _FakeGateway(
            org_results=org,
            users=_users((1001, "甲", "enabled"), (1002, "乙", "disabled"), (1003, "丙", "enabled")),
        )
        resolver = WorkflowAssigneeResolver(gateway=_gateway(fake))
        post_result = await resolver.resolve(
            AssignmentContext(
                node_id="only",
                node_name="唯一",
                config=NodeConfig(assignee_source="subject-chain", assignee_value="post:dev"),
            )
        )
        assert list(post_result) == [TaskAssignee(user_id=1001, name="甲")]
        assert fake.org_calls[0].get("kind") == "post"
        assert fake.org_calls[0].get("key") == "dev"

        manager_result = await resolver.resolve(
            AssignmentContext(
                node_id="only",
                node_name="唯一",
                config=NodeConfig(assignee_source="subject-chain", assignee_value="dept-manager:rd"),
            )
        )
        assert list(manager_result) == [TaskAssignee(user_id=1003, name="丙")]

        for bad_config in (
            NodeConfig(assignee_source="subject-chain", assignee_value="post"),
            NodeConfig(assignee_source="subject-chain", assignee_value="unknown:1"),
            NodeConfig(assignee_source="subject-chain", assignee_value="role:abc"),
            NodeConfig(assignee_source="dept", assignee_value="rd:bad"),
            NodeConfig(assignee_source="initiator-manager", assignee_value="bad"),
            NodeConfig(assignee_source="unknown", assignee_value="x"),
            NodeConfig(assignee_source="user", assignee_value=""),
            NodeConfig(assignee_source="", assignee_value="1001"),
            NodeConfig(assignee_source="user", assignee_value="1001", multi_rule="bad"),
        ):
            with pytest.raises(AssigneeResolutionError) as caught:
                await resolver.resolve(AssignmentContext(node_id="only", node_name="唯一", config=bad_config))
            assert caught.value.reason == ASSIGNEE_REASON_INVALID_CONFIG

    async def test_subject_chain_role_merges_direct_role_users(self) -> None:
        """主体链 role：mdm 组织链并集平台直接角色用户，再启用过滤与去重升序。"""
        org: ConcurrentStableDict[tuple[str, str], ConcurrentStableList[int]] = ConcurrentStableDict()
        org.set(("role", "9001"), ConcurrentStableList((1003, 1001)))
        fake = _FakeGateway(
            org_results=org,
            role_users=_users((1002, "乙", "disabled"), (1001, "甲", "enabled"), (1002, "乙", "disabled")),
            users=_users(
                (1001, "甲", "enabled"),
                (1002, "乙", "disabled"),
                (1003, "丙", "enabled"),
            ),
        )
        resolver = WorkflowAssigneeResolver(gateway=_gateway(fake))
        result = await resolver.resolve(
            AssignmentContext(
                node_id="only",
                node_name="唯一",
                config=NodeConfig(assignee_source="subject-chain", assignee_value="role:9001"),
            )
        )
        assert list(result) == [TaskAssignee(user_id=1001, name="甲"), TaskAssignee(user_id=1003, name="丙")]
        assert fake.query_calls[0].get("role_id") == 9001
        assert fake.query_calls[0].get("status") is None
        assert fake.query_calls[1].get("role_id") is None
        assert fake.query_calls[1].get("status") == "enabled"

        empty_org: ConcurrentStableDict[tuple[str, str], ConcurrentStableList[int]] = ConcurrentStableDict()
        empty_org.set(("role", "9001"), ConcurrentStableList())
        empty_fake = _FakeGateway(org_results=empty_org)
        with pytest.raises(AssigneeResolutionError) as caught_missing:
            await WorkflowAssigneeResolver(gateway=_gateway(empty_fake)).resolve(
                AssignmentContext(
                    node_id="only",
                    node_name="唯一",
                    config=NodeConfig(assignee_source="subject-chain", assignee_value="role:9001"),
                )
            )
        assert caught_missing.value.reason == ASSIGNEE_REASON_MISSING

        limit_fake = _FakeGateway(org_results=empty_org, role_total=201)
        with pytest.raises(AssigneeResolutionError) as caught_limit:
            await WorkflowAssigneeResolver(gateway=_gateway(limit_fake)).resolve(
                AssignmentContext(
                    node_id="only",
                    node_name="唯一",
                    config=NodeConfig(assignee_source="subject-chain", assignee_value="role:9001"),
                )
            )
        assert caught_limit.value.reason == ASSIGNEE_REASON_LIMIT_EXCEEDED

        too_many_org: ConcurrentStableDict[tuple[str, str], ConcurrentStableList[int]] = ConcurrentStableDict()
        too_many_org.set(("role", "9001"), ConcurrentStableList((1, 2, 3)))
        with pytest.raises(AssigneeResolutionError) as caught_union_limit:
            await WorkflowAssigneeResolver(
                gateway=_gateway(_FakeGateway(org_results=too_many_org)),
                max_approvers=2,
            ).resolve(
                AssignmentContext(
                    node_id="only",
                    node_name="唯一",
                    config=NodeConfig(assignee_source="subject-chain", assignee_value="role:9001", multi_rule="any"),
                )
            )
        assert caught_union_limit.value.reason == ASSIGNEE_REASON_LIMIT_EXCEEDED

    async def test_dept_and_initiator_manager(self) -> None:
        """部门（含子树）与发起人主管（primary / all）来源解析。"""
        org: ConcurrentStableDict[tuple[str, str], ConcurrentStableList[int]] = ConcurrentStableDict()
        org.set(("dept", "rd"), ConcurrentStableList((1001,)))
        org.set(("initiator-manager", "4001"), ConcurrentStableList((1002,)))
        fake = _FakeGateway(
            org_results=org,
            users=_users((1001, "甲", "enabled"), (1002, "乙", "enabled")),
        )
        resolver = WorkflowAssigneeResolver(gateway=_gateway(fake))
        dept_result = await resolver.resolve(
            AssignmentContext(
                node_id="only",
                node_name="唯一",
                config=NodeConfig(assignee_source="dept", assignee_value="rd:subtree"),
            )
        )
        assert list(dept_result) == [TaskAssignee(user_id=1001, name="甲")]
        assert fake.org_calls[0].get("include_children") is True

        manager_result = await resolver.resolve(
            AssignmentContext(
                node_id="only",
                node_name="唯一",
                initiator_id=4001,
                config=NodeConfig(assignee_source="initiator-manager", assignee_value="all"),
            )
        )
        assert list(manager_result) == [TaskAssignee(user_id=1002, name="乙")]
        assert fake.org_calls[1].get("mode") == "all"

        with pytest.raises(AssigneeResolutionError) as caught_no_initiator:
            await resolver.resolve(
                AssignmentContext(
                    node_id="only",
                    node_name="唯一",
                    config=NodeConfig(assignee_source="initiator-manager", assignee_value="primary"),
                )
            )
        assert caught_no_initiator.value.reason == ASSIGNEE_REASON_INVALID_CONFIG

        empty_org: ConcurrentStableDict[tuple[str, str], ConcurrentStableList[int]] = ConcurrentStableDict()
        with pytest.raises(AssigneeResolutionError) as caught_dept_missing:
            await WorkflowAssigneeResolver(gateway=_gateway(_FakeGateway(org_results=empty_org))).resolve(
                AssignmentContext(
                    node_id="only",
                    node_name="唯一",
                    config=NodeConfig(assignee_source="dept", assignee_value="rd"),
                )
            )
        assert caught_dept_missing.value.reason == ASSIGNEE_REASON_MISSING

        with pytest.raises(AssigneeResolutionError) as caught_manager_missing:
            await WorkflowAssigneeResolver(gateway=_gateway(_FakeGateway(org_results=empty_org))).resolve(
                AssignmentContext(
                    node_id="only",
                    node_name="唯一",
                    initiator_id=4001,
                    config=NodeConfig(assignee_source="initiator-manager", assignee_value="primary"),
                )
            )
        assert caught_manager_missing.value.reason == ASSIGNEE_REASON_MISSING

    async def test_enabled_filter_drops_unexpected_and_dedupes(self) -> None:
        """平台返回越权 / 停用 / 重复行时解析器只保留候选启用用户且不重复。"""
        page = PlatformUserPage(
            users=_users(
                (1001, "停用", "disabled"),
                (9999, "外部", "enabled"),
                (1001, "甲", "enabled"),
                (1001, "甲重复", "enabled"),
                (1002, "乙", "enabled"),
            ),
            total=5,
        )
        fake = _FakeGateway(page_override=page)
        resolver = WorkflowAssigneeResolver(gateway=_gateway(fake))
        result = await resolver.resolve(
            AssignmentContext(
                node_id="only",
                node_name="唯一",
                config=NodeConfig(assignee_source="user", assignee_value="1001,1002"),
            )
        )
        assert list(result) == [TaskAssignee(user_id=1001, name="甲"), TaskAssignee(user_id=1002, name="乙")]

    async def test_source_unavailable_and_query_total_limit(self) -> None:
        """网关不可用 / 未装配 / 平台查询总数超限均按对应原因失败。"""
        no_gateway = WorkflowAssigneeResolver()
        for config in (
            NodeConfig(assignee_source="user", assignee_value="1001"),
            NodeConfig(assignee_source="dept", assignee_value="rd"),
            NodeConfig(assignee_source="subject-chain", assignee_value="post:dev"),
            NodeConfig(assignee_source="initiator-manager", assignee_value="all"),
        ):
            with pytest.raises(AssigneeResolutionError) as caught:
                await no_gateway.resolve(
                    AssignmentContext(node_id="only", node_name="唯一", initiator_id=1, config=config)
                )
            assert caught.value.reason == ASSIGNEE_REASON_SOURCE_UNAVAILABLE

        gateway_error = AssigneeResolutionError(ASSIGNEE_REASON_SOURCE_UNAVAILABLE, "down")
        error_fake = _FakeGateway(org_error=gateway_error, user_error=gateway_error)
        gateway_resolver = WorkflowAssigneeResolver(gateway=_gateway(error_fake))
        with pytest.raises(AssigneeResolutionError) as caught_org:
            await gateway_resolver.resolve(
                AssignmentContext(
                    node_id="only",
                    node_name="唯一",
                    config=NodeConfig(assignee_source="dept", assignee_value="rd"),
                )
            )
        assert caught_org.value.reason == ASSIGNEE_REASON_SOURCE_UNAVAILABLE

        fake_total = _FakeGateway(users=_users((1001, "甲", "enabled")), users_total=999)
        with pytest.raises(AssigneeResolutionError) as caught_total:
            await WorkflowAssigneeResolver(gateway=_gateway(fake_total)).resolve(
                AssignmentContext(
                    node_id="only",
                    node_name="唯一",
                    config=NodeConfig(assignee_source="user", assignee_value="1001"),
                )
            )
        assert caught_total.value.reason == ASSIGNEE_REASON_LIMIT_EXCEEDED

    async def test_current_user_resolver_and_missing_error_shape(self) -> None:
        """默认占位解析与异常描述缺省值。"""
        error = AssigneeResolutionError(ASSIGNEE_REASON_MISSING)
        assert error.message == ASSIGNEE_REASON_MISSING
        assert str(error) == ASSIGNEE_REASON_MISSING

        context = AssignmentContext(node_id="only", node_name="唯一", initiator_id=5)
        resolved = await CurrentUserAssigneeResolver().resolve(context)
        assert list(resolved) == [TaskAssignee(user_id=5)]

        default_page = PlatformUserPage()
        assert list(default_page.users) == [] and default_page.total == 0


class _Response:
    """服务间调用响应替身。"""

    auto_register = False

    def __init__(self, *, status_code: int = 200, payload: object = None) -> None:
        self.status_code = status_code
        self._payload = payload

    def payload(self) -> object:
        return self._payload


class _ClientProbe(BaseFrameworkObject):
    """服务间客户端替身：记录请求并回带响应或抛错。"""

    auto_register = False

    def __init__(self, *, response: _Response | None = None, error: Exception | None = None) -> None:
        self.response = response if response is not None else _Response(payload={"code": 0, "data": {}})
        self.error = error
        self.requests: ConcurrentStableList[ServiceRequest] = ConcurrentStableList()

    async def call(self, request: ServiceRequest) -> _Response:
        self.requests.add(request)
        if self.error is not None:
            raise self.error
        return self.response


def _collaboration_records() -> ConcurrentStableList[CollaborationRecord]:
    """注册测试用 mdm / 平台能力记录。"""
    return ConcurrentStableList(
        (
            CollaborationRecord(
                name=CAPABILITY_MDM_APPROVER_RESOLVE,
                domain="mdm",
                kind="read",
                path="/api/v1/mdm/approver-resolve",
                contract_version="0.1.0",
            ),
            CollaborationRecord(
                name=CAPABILITY_PLATFORM_USER_QUERY,
                domain="user",
                kind="read",
                path="/api/v1/platform/internal/users/query",
                contract_version="0.3.0",
            ),
        )
    )


class TestGateway(ServiceUnitCase):
    """跨服务能力网关：能力取用 / 请求构造 / 响应契约校验。"""

    async def setup_layer(self) -> None:
        await super().setup_layer()
        self._stack.enter_context(isolated_collaboration_catalogs())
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

    async def test_capability_records_resolve_paths(self) -> None:
        """能力名可解析到声明的访问面路径。"""
        assert resolve_capability(CAPABILITY_MDM_APPROVER_RESOLVE).path == "/api/v1/mdm/approver-resolve"
        assert resolve_capability(CAPABILITY_PLATFORM_USER_QUERY).path == "/api/v1/platform/internal/users/query"

    async def test_organization_request_and_response(self) -> None:
        """组织解析请求：GET 查询参数含 kind/key/include_children/mode；响应 user_ids 解析。"""
        probe = _ClientProbe(response=_Response(payload={"code": 0, "data": {"user_ids": [2002, 2001, 2002]}}))
        gateway = AssigneeCapabilityGateway(client=probe)  # type: ignore[arg-type]
        user_ids = await gateway.resolve_organization(kind="dept", key="rd", include_children=True, mode="primary")
        assert list(user_ids) == [2002, 2001, 2002]
        request = probe.requests[0]
        assert (request.method, request.path) == ("GET", "/api/v1/mdm/approver-resolve")
        assert request.query is not None
        assert dict(request.query) == {
            "kind": "dept",
            "key": "rd",
            "include_children": "true",
            "mode": "primary",
        }

        default_probe = _ClientProbe(response=_Response(payload={"code": 0, "data": {"user_ids": []}}))
        default_gateway = AssigneeCapabilityGateway(client=default_probe)  # type: ignore[arg-type]
        assert list(await default_gateway.resolve_organization(kind="post", key="dev")) == []
        assert dict(default_probe.requests[0].query or {})["include_children"] == "false"

    async def test_organization_response_contract_errors(self) -> None:
        """组织解析响应非法 / 非 200 / code != 0 / data 非法 / 调用异常均归来源不可用。"""
        for response in (
            _Response(payload={"code": 0, "data": {}}),
            _Response(payload={"code": 0, "data": {"user_ids": "bad"}}),
            _Response(payload={"code": 0, "data": {"user_ids": [True]}}),
            _Response(payload={"code": 0, "data": {"user_ids": ["2001"]}}),
            _Response(status_code=503, payload={"code": 0, "data": {"user_ids": []}}),
            _Response(payload="not-mapping"),
            _Response(payload={"code": 10001, "data": None}),
            _Response(payload={"code": 0, "data": []}),
        ):
            gateway = AssigneeCapabilityGateway(client=_ClientProbe(response=response))  # type: ignore[arg-type]
            with pytest.raises(AssigneeResolutionError) as caught:
                await gateway.resolve_organization(kind="post", key="dev")
            assert caught.value.reason == ASSIGNEE_REASON_SOURCE_UNAVAILABLE

        failing = AssigneeCapabilityGateway(client=_ClientProbe(error=RuntimeError("boom")))  # type: ignore[arg-type]
        with pytest.raises(AssigneeResolutionError) as caught:
            await failing.resolve_organization(kind="post", key="dev")
        assert caught.value.reason == ASSIGNEE_REASON_SOURCE_UNAVAILABLE

    async def test_platform_query_request_and_response(self) -> None:
        """平台查询请求：POST 请求体含 ids/status/role_id/page/size；响应行解析（字符串主键）。"""
        probe = _ClientProbe(
            response=_Response(
                payload={
                    "code": 0,
                    "data": {
                        "list": [
                            {"id": "1001", "name": "甲", "status": "enabled"},
                            {"id": 1002, "name": "乙", "status": "disabled"},
                        ],
                        "total": 2,
                    },
                }
            )
        )
        gateway = AssigneeCapabilityGateway(client=probe)  # type: ignore[arg-type]
        page = await gateway.query_users(
            ids=ConcurrentStableList((1001, 1002)),
            status="enabled",
            role_id=9001,
            page=2,
            size=10,
        )
        assert [(user.user_id, user.name, user.status) for user in page.users] == [
            (1001, "甲", "enabled"),
            (1002, "乙", "disabled"),
        ]
        assert page.total == 2
        request = probe.requests[0]
        assert (request.method, request.path) == ("POST", "/api/v1/platform/internal/users/query")
        assert request.json_body is not None
        body = {str(key): value for key, value in request.json_body.items()}
        assert body["page"] == 2 and body["size"] == 10
        assert body["status"] == "enabled" and body["role_id"] == 9001
        assert list(cast("ConcurrentStableList[int]", body["ids"])) == [1001, 1002]

        minimal_probe = _ClientProbe(response=_Response(payload={"code": 0, "data": {"list": [], "total": 0}}))
        minimal_gateway = AssigneeCapabilityGateway(client=minimal_probe)  # type: ignore[arg-type]
        empty = await minimal_gateway.query_users()
        assert empty.total == 0 and list(empty.users) == []
        minimal_body = {str(key): value for key, value in (minimal_probe.requests[0].json_body or {}).items()}
        assert "ids" not in minimal_body and "status" not in minimal_body and "role_id" not in minimal_body

    async def test_platform_response_contract_errors(self) -> None:
        """平台查询响应非法（列表 / 总数 / 行 / 字段 / 标识）均归来源不可用。"""
        for response in (
            _Response(payload={"code": 0, "data": {}}),
            _Response(payload={"code": 0, "data": {"list": [], "total": -1}}),
            _Response(payload={"code": 0, "data": {"list": [], "total": True}}),
            _Response(payload={"code": 0, "data": {"list": ["bad"], "total": 1}}),
            _Response(payload={"code": 0, "data": {"list": [{"id": 1, "name": 1, "status": "enabled"}], "total": 1}}),
            _Response(payload={"code": 0, "data": {"list": [{"id": 1, "name": "n", "status": 1}], "total": 1}}),
            _Response(
                payload={"code": 0, "data": {"list": [{"id": True, "name": "n", "status": "enabled"}], "total": 1}}
            ),
            _Response(
                payload={"code": 0, "data": {"list": [{"id": -1, "name": "n", "status": "enabled"}], "total": 1}}
            ),
            _Response(
                payload={"code": 0, "data": {"list": [{"id": "bad", "name": "n", "status": "enabled"}], "total": 1}}
            ),
            _Response(
                payload={"code": 0, "data": {"list": [{"id": "0", "name": "n", "status": "enabled"}], "total": 1}}
            ),
            _Response(
                payload={"code": 0, "data": {"list": [{"id": 1.5, "name": "n", "status": "enabled"}], "total": 1}}
            ),
        ):
            gateway = AssigneeCapabilityGateway(client=_ClientProbe(response=response))  # type: ignore[arg-type]
            with pytest.raises(AssigneeResolutionError) as caught:
                await gateway.query_users(ids=ConcurrentStableList((1,)))
            assert caught.value.reason == ASSIGNEE_REASON_SOURCE_UNAVAILABLE

        failing = AssigneeCapabilityGateway(client=_ClientProbe(error=RuntimeError("boom")))  # type: ignore[arg-type]
        with pytest.raises(AssigneeResolutionError) as caught:
            await failing.query_users(ids=ConcurrentStableList((1,)))
        assert caught.value.reason == ASSIGNEE_REASON_SOURCE_UNAVAILABLE

    async def test_resolve_capability_failure_maps_source_unavailable(self) -> None:
        """能力取用失败（未声明 / 禁用）也映射来源不可用而非参数异常。"""
        probe = _ClientProbe()
        gateway = AssigneeCapabilityGateway(client=probe)  # type: ignore[arg-type]
        with pytest.raises(AssigneeResolutionError) as caught:
            await gateway._call_capability("mdm.mdm.absent", method="GET")
        assert caught.value.reason == ASSIGNEE_REASON_SOURCE_UNAVAILABLE

    async def test_capability_resolver_assignee_error_is_preserved(self) -> None:
        """能力取用阶段若抛解析域异常则原样上抛（不重复包装）。"""
        from bms_workflow.domains.workflow.services.assignee import clients as clients_module

        expected = AssigneeResolutionError(ASSIGNEE_REASON_SOURCE_UNAVAILABLE, "直接失败")

        def fail_resolve(_name: str) -> object:
            raise expected

        self.monkeypatch.setattr(clients_module, "resolve_capability", fail_resolve)
        gateway = AssigneeCapabilityGateway(client=_ClientProbe())  # type: ignore[arg-type]
        with pytest.raises(AssigneeResolutionError) as caught:
            await gateway.resolve_organization(kind="post", key="dev")
        assert caught.value is expected

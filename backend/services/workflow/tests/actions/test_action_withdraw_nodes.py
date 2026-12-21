"""实例撤回与结构化节点序列语义测试（Kiwi 3582）。

覆盖：审批动作参数校验（意见 / 附件 / 驳回去向归一与 10001 原因）；BPMN 人工节点图解析（定义顺序、
子流程 / 调用活动边表、上一节点反向 BFS 与兜底、XML 异常）；节点序列合并（运行态行、未进入 pending、
同节点归并、快照会签配置、运行态独有节点、非人工过滤）；`SpiffRuntime.reset_to_user_task` 回退与
变量保留；实例撤回成功 / 权限 / 状态 / 迁移 / 并发 / 幂等 / 记录字段与不写事件；任务级兼容撤回。
"""

# pyright: reportMissingTypeStubs=false, reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator, Mapping
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.core.context import reset_current_user_id, set_current_user_id
from bms_core.core.exceptions import ParamError
from bms_core.db.session import DbSession
from bms_core.models.outbox import SysOutbox
from bms_core.outbox.store import SqlOutboxStore
from bms_core.workflow.base import ProcessDefinition, WorkflowAction
from bms_core.workflow.errors import (
    WorkflowDefinitionNotFoundError,
    WorkflowDuplicateSubmissionError,
    WorkflowTaskActionError,
    WorkflowTaskNotFoundError,
)
from bms_workflow.domains.workflow.models.instance import WfInstanceNode
from bms_workflow.domains.workflow.models.record import WfRecord
from bms_workflow.domains.workflow.repositories.instance import (
    WfInstanceNodeRepository,
    WfInstanceRepository,
)
from bms_workflow.domains.workflow.repositories.record import WfRecordRepository
from bms_workflow.domains.workflow.repositories.task import WfTaskRepository
from bms_workflow.domains.workflow.schemas.record import ApprovalAttachment
from bms_workflow.domains.workflow.services.action.rules import (
    validate_action_parameters,
    validate_attachments,
    validate_comment,
)
from bms_workflow.domains.workflow.services.engine import engine_service as engine_service_module
from bms_workflow.domains.workflow.services.engine.engine_service import (
    WorkflowEngineService,
    _fallback_previous_node,
)
from bms_workflow.domains.workflow.services.engine.executor import AsyncThreadRunner
from bms_workflow.domains.workflow.services.engine.snapshot import SnapshotCodec
from bms_workflow.domains.workflow.services.engine.spiff_runtime import SpiffRuntime
from bms_workflow.domains.workflow.services.sequence.graph import parse_sequence_graph
from bms_workflow.domains.workflow.services.sequence.nodes import build_instance_nodes
from tests_support.service_cases import ServiceUnitCase, WorkflowDbCase
from tests_support.shared_access import shared_session, shared_tenant_url

pytestmark = pytest.mark.kiwi_id(3582)

_BPMN_HEAD = (
    '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:bms="http://bms.local/schema/bpmn" '
    'id="D1" targetNamespace="http://bms.local/bpmn">'
)
_BPMN_TAIL = "</bpmn:definitions>"


def _seq_xml() -> str:
    """顺序两用户任务流程：first → second → end。"""
    return (
        _BPMN_HEAD + '<bpmn:process id="p_seq" name="两步审批" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        '<bpmn:userTask id="first" name="第一步"/>'
        '<bpmn:userTask id="second" name="第二步"/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="first"/>'
        '<bpmn:sequenceFlow id="f2" sourceRef="first" targetRef="second"/>'
        '<bpmn:sequenceFlow id="f3" sourceRef="second" targetRef="end"/>'
        "</bpmn:process>" + _BPMN_TAIL
    )


def _seq3_xml() -> str:
    """顺序三用户任务流程：n1 → n2 → n3 → end。"""
    return (
        _BPMN_HEAD + '<bpmn:process id="p_seq3" name="三步审批" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        '<bpmn:userTask id="n1" name="第一步"/>'
        '<bpmn:userTask id="n2" name="第二步"/>'
        '<bpmn:userTask id="n3" name="第三步"/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="n1"/>'
        '<bpmn:sequenceFlow id="f2" sourceRef="n1" targetRef="n2"/>'
        '<bpmn:sequenceFlow id="f3" sourceRef="n2" targetRef="n3"/>'
        '<bpmn:sequenceFlow id="f4" sourceRef="n3" targetRef="end"/>'
        "</bpmn:process>" + _BPMN_TAIL
    )


def _rich_graph_xml() -> str:
    """含子流程、调用活动、未到达人工节点、缺失名称与缺失 id 顺序流的流程定义。"""
    return (
        _BPMN_HEAD + '<bpmn:process id="main" name="主流程" isExecutable="true">'
        '<bpmn:startEvent id="s1"/>'
        '<bpmn:userTask id="t1" name=" 首审 "/>'
        '<bpmn:subProcess id="sp1" name="子流程">'
        '<bpmn:startEvent id="ss"/>'
        '<bpmn:userTask id="inner" name=" "/>'
        '<bpmn:endEvent id="se"/>'
        '<bpmn:sequenceFlow id="sf1" sourceRef="ss" targetRef="inner"/>'
        '<bpmn:sequenceFlow id="sf2" sourceRef="inner" targetRef="se"/>'
        "</bpmn:subProcess>"
        '<bpmn:callActivity id="call1" calledElement="sub"/>'
        '<bpmn:callActivity id="callMissing" calledElement="missing"/>'
        '<bpmn:callActivity id="callNoRef"/>'
        '<bpmn:endEvent id="e1"/>'
        '<bpmn:sequenceFlow id="f1" sourceRef="s1" targetRef="t1"/>'
        '<bpmn:sequenceFlow sourceRef="t1" targetRef="sp1"/>'
        '<bpmn:sequenceFlow id="f3" sourceRef="sp1" targetRef="call1"/>'
        '<bpmn:sequenceFlow id="f4" sourceRef="call1" targetRef="e1"/>'
        '<bpmn:sequenceFlow id="f5" sourceRef="call1" targetRef="missing"/>'
        '<bpmn:subProcess id="spEmpty"/>'
        '<bpmn:subProcess id="spNoEnd">'
        '<bpmn:startEvent id="nse"/><bpmn:userTask id="nue" name="无结束"/>'
        "</bpmn:subProcess>"
        '<bpmn:subProcess id="evtsp" triggeredByEvent="true">'
        '<bpmn:startEvent id="evs"/>'
        '<bpmn:userTask id="unreached" name="未到达"/>'
        '<bpmn:sequenceFlow id="ef" sourceRef="evs" targetRef="unreached"/>'
        "</bpmn:subProcess>"
        "</bpmn:process>"
        '<bpmn:process id="sub" name="被调流程" isExecutable="true">'
        '<bpmn:startEvent id="subStart"/>'
        '<bpmn:userTask id="subTask" name="子审批"/>'
        '<bpmn:endEvent id="subEnd"/>'
        '<bpmn:sequenceFlow id="subf1" sourceRef="subStart" targetRef="subTask"/>'
        '<bpmn:sequenceFlow id="subf2" sourceRef="subTask" targetRef="subEnd"/>'
        "</bpmn:process>"
        '<bpmn:process id="orphan" name="孤立流程" isExecutable="false">'
        '<bpmn:startEvent id="os"/>'
        '<bpmn:userTask id="orphanTask" name="孤立节点"/>'
        '<bpmn:sequenceFlow id="of" sourceRef="os" targetRef="orphanTask"/>'
        "</bpmn:process>" + _BPMN_TAIL
    )


@contextlib.asynccontextmanager
async def _open_session() -> AsyncGenerator[DbSession]:
    """测试用服务会话开启器：按共享租户库开新连接。"""
    async with shared_session(shared_tenant_url(), read_only=False) as session:
        yield cast("DbSession", session)


def _param_reason(exc: BaseException) -> object:
    data = getattr(exc, "data", None)
    if isinstance(data, Mapping):
        return cast("Mapping[str, object]", data).get("reason")
    return None


class TestActionRules(ServiceUnitCase):
    """审批动作纯函数参数校验分支。"""

    def test_validate_comment_branches(self) -> None:
        """意见可选 / 必填 / 空白 / 超长 / 原文保留。"""
        assert validate_comment(None, required=False) is None
        assert validate_comment("原文  ", required=False) == "原文  "
        assert validate_comment("", required=False) == ""
        assert validate_comment("字" * 4000, required=True) == "字" * 4000
        with pytest.raises(ParamError) as none_required:
            validate_comment(None, required=True)
        assert _param_reason(none_required.value) == "comment_required"
        with pytest.raises(ParamError) as blank:
            validate_comment("   ", required=True)
        assert _param_reason(blank.value) == "comment_required"
        with pytest.raises(ParamError) as too_long:
            validate_comment("字" * 4001, required=False)
        assert _param_reason(too_long.value) == "comment_too_long"

    def test_validate_attachments_branches(self) -> None:
        """附件空 / 类型非法 / 超量 / 合法模型与映射 / 各字段非法原因。"""
        assert list(validate_attachments(None)) == []
        with pytest.raises(ParamError) as not_list:
            validate_attachments("bad")
        assert _param_reason(not_list.value) == "attachment_invalid"
        too_many = ConcurrentStableList[object](ConcurrentStableDict({"file_id": "f", "name": "n"}) for _ in range(21))
        with pytest.raises(ParamError) as too_many_error:
            validate_attachments(too_many)
        assert _param_reason(too_many_error.value) == "attachment_too_many"
        model = ApprovalAttachment(file_id="f1", name="附件", url="https://u", size=3)
        normalized = validate_attachments(ConcurrentStableList((model,)))
        assert [dict(item) for item in normalized] == [{"file_id": "f1", "name": "附件", "url": "https://u", "size": 3}]
        bad_items: ConcurrentStableList[object] = ConcurrentStableList(
            (
                "not-mapping",
                {"file_id": "", "name": "n"},
                {"file_id": 1, "name": "n"},
                {"file_id": "f" * 129, "name": "n"},
                {"file_id": "f", "name": ""},
                {"file_id": "f", "name": 2},
                {"file_id": "f", "name": "n" * 256},
                {"file_id": "f", "name": "n", "url": 3},
                {"file_id": "f", "name": "n", "url": "u" * 513},
                {"file_id": "f", "name": "n", "size": True},
                {"file_id": "f", "name": "n", "size": -1},
                {"file_id": "f", "name": "n", "size": "3"},
            )
        )
        for item in bad_items:
            with pytest.raises(ParamError) as invalid:
                validate_attachments(ConcurrentStableList((item,)))
            assert _param_reason(invalid.value) == "attachment_invalid"

    def test_validate_action_parameters_branches(self) -> None:
        """驳回三去向参数归一 / 冲突 / 非驳回参数拒绝 / 评论必填。"""
        approve = validate_action_parameters("approve", comment=None, reject_mode=None, target_node_id=None)
        assert (approve.comment, approve.reject_mode, approve.target_node_id) == (None, None, None)
        comment = validate_action_parameters("comment", comment="说明", reject_mode=None, target_node_id=None)
        assert (comment.comment, comment.reject_mode) == ("说明", None)
        with pytest.raises(ParamError) as comment_missing:
            validate_action_parameters("comment", comment=None, reject_mode=None, target_node_id=None)
        assert _param_reason(comment_missing.value) == "comment_required"
        previous = validate_action_parameters("reject", comment="退回", reject_mode=None, target_node_id=None)
        assert (previous.reject_mode, previous.target_node_id) == ("previous", None)
        node_mode = validate_action_parameters("reject", comment="退回", reject_mode="node", target_node_id="  n1  ")
        assert (node_mode.reject_mode, node_mode.target_node_id) == ("node", "n1")
        terminate = validate_action_parameters("reject", comment="终止", reject_mode="terminate", target_node_id=None)
        assert (terminate.reject_mode, terminate.target_node_id) == ("terminate", None)
        with pytest.raises(ParamError) as target_required:
            validate_action_parameters("reject", comment="退回", reject_mode="node", target_node_id="  ")
        assert _param_reason(target_required.value) == "target_required"
        with pytest.raises(ParamError) as target_required_non_str:
            validate_action_parameters("reject", comment="退回", reject_mode="node", target_node_id=cast("Any", 1))
        assert _param_reason(target_required_non_str.value) == "target_required"
        with pytest.raises(ParamError) as previous_target:
            validate_action_parameters("reject", comment="退回", reject_mode="previous", target_node_id="n1")
        assert _param_reason(previous_target.value) == "target_unexpected"
        with pytest.raises(ParamError) as bad_mode:
            validate_action_parameters("reject", comment="退回", reject_mode="bad", target_node_id=None)
        assert _param_reason(bad_mode.value) == "reject_mode_invalid"
        with pytest.raises(ParamError) as non_reject_mode:
            validate_action_parameters("approve", comment=None, reject_mode="previous", target_node_id=None)
        assert _param_reason(non_reject_mode.value) == "reject_mode_invalid"
        with pytest.raises(ParamError) as non_reject_target:
            validate_action_parameters("withdraw", comment=None, reject_mode=None, target_node_id="n1")
        assert _param_reason(non_reject_target.value) == "target_unexpected"


class TestSequenceGraph(ServiceUnitCase):
    """BPMN 人工节点图解析与上一节点回溯。"""

    def test_parse_rich_graph_order_and_backtracking(self) -> None:
        """子流程 / 调用活动 / 未到达节点顺序、缺名回落、边表与反向 BFS 回溯。"""
        graph = parse_sequence_graph(_rich_graph_xml())
        assert [(item.node_id, item.name, item.node_type) for item in graph.human_tasks] == [
            ("t1", "首审", "userTask"),
            ("inner", "inner", "userTask"),
            ("subTask", "子审批", "userTask"),
            ("nue", "无结束", "userTask"),
            ("unreached", "未到达", "userTask"),
        ]
        assert graph.human_ids == {"t1", "inner", "subTask", "nue", "unreached"}
        assert graph.resolve_previous_human_node("inner", ConcurrentStableSet({"t1"})) == "t1"
        assert graph.resolve_previous_human_node("subTask", ConcurrentStableSet({"t1"})) == "t1"
        assert graph.resolve_previous_human_node("t1", ConcurrentStableSet({"subTask"})) is None
        assert graph.resolve_previous_human_node("t1", ConcurrentStableSet()) is None
        assert graph.resolve_previous_human_node("nonexistent", ConcurrentStableSet({"t1"})) is None

    def test_parse_entry_fallbacks_and_errors(self) -> None:
        """入口流程回落分支、无命名空间、无效 XML 与空定义。"""
        called_only = (
            '<definitions><process id="p1" isExecutable="false">'
            '<startEvent id="s1"/><callActivity id="c1" calledElement="p2"/>'
            '<sequenceFlow id="f1" sourceRef="s1" targetRef="c1"/></process>'
            '<process id="p2" isExecutable="true"><startEvent/><endEvent/>'
            '<userTask id="u2" name="被调"/>'
            '<sequenceFlow sourceRef="u2"/></process></definitions>'
        )
        graph = parse_sequence_graph(called_only)
        assert [item.node_id for item in graph.human_tasks] == ["u2"]
        no_exec = (
            '<definitions><process id="p1">'
            '<userTask id="u1"/><sequenceFlow id="f1" sourceRef="u1" targetRef="missing"/>'
            '<sequenceFlow id="f2" sourceRef="u1"/></process></definitions>'
        )
        graph_no_exec = parse_sequence_graph(no_exec)
        assert [item.node_id for item in graph_no_exec.human_tasks] == ["u1"]
        graph_empty = parse_sequence_graph("<definitions/>")
        assert list(graph_empty.human_tasks) == []
        with pytest.raises(ValueError, match="BPMN XML 解析失败"):
            parse_sequence_graph("<definitions>")

    def test_parse_diamond_backtracking_visits(self) -> None:
        """菱形与重复前驱：BFS 去重、人工未走过与环路返回。"""
        xml = (
            _BPMN_HEAD + '<bpmn:process id="p_dia" name="菱形" isExecutable="true">'
            '<bpmn:startEvent id="s"/>'
            '<bpmn:userTask id="n1" name="一"/>'
            '<bpmn:userTask id="n2" name="二"/>'
            '<bpmn:endEvent id="e"/>'
            '<bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="n1"/>'
            '<bpmn:sequenceFlow id="f4" sourceRef="n1" targetRef="e"/>'
            '<bpmn:sequenceFlow id="f2" sourceRef="n1" targetRef="n2"/>'
            '<bpmn:sequenceFlow id="f3" sourceRef="n2" targetRef="e"/>'
            "</bpmn:process>" + _BPMN_TAIL
        )
        graph = parse_sequence_graph(xml)
        assert graph.resolve_previous_human_node("n2", ConcurrentStableSet({"n1"})) == "n1"
        assert graph.resolve_previous_human_node("e", ConcurrentStableSet()) is None
        assert graph.resolve_previous_human_node("e", ConcurrentStableSet({"n1"})) == "n1"
        dup_xml = (
            _BPMN_HEAD + '<bpmn:process id="p_dup" name="重复前驱" isExecutable="true">'
            '<bpmn:startEvent id="ds"/>'
            '<bpmn:userTask id="dn1" name="一"/>'
            '<bpmn:userTask id="dn2" name="二"/>'
            '<bpmn:endEvent id="de"/>'
            '<bpmn:sequenceFlow id="df1" sourceRef="ds" targetRef="dn1"/>'
            '<bpmn:sequenceFlow id="df2" sourceRef="dn1" targetRef="dn2"/>'
            '<bpmn:sequenceFlow id="df3" sourceRef="dn2" targetRef="de"/>'
            '<bpmn:sequenceFlow id="df4" sourceRef="dn1" targetRef="de"/>'
            "</bpmn:process>" + _BPMN_TAIL
        )
        dup_graph = parse_sequence_graph(dup_xml)
        assert dup_graph.resolve_previous_human_node("de", ConcurrentStableSet()) is None


def _node(
    node_id: str,
    *,
    status: str = "active",
    node_type: str = "userTask",
    sequence_no: int = 1,
    occurrence: int = 1,
    sign_type: str = "any",
    signed_total: int = 1,
    signed_done: int = 0,
    assignees: object = None,
    rejected_target: str | None = None,
    completed: bool = False,
) -> WfInstanceNode:
    """构造运行态节点行（纯内存，不落库）。"""
    entered = datetime(2026, 12, 20, tzinfo=UTC)
    assignee_list = assignees if assignees is not None else ConcurrentStableList()
    return WfInstanceNode(
        instance_id=1,
        node_id=node_id,
        node_name=f"{node_id}-名",
        node_type=node_type,
        occurrence=occurrence,
        sequence_no=sequence_no,
        status=status,
        sign_type=sign_type,
        signed_total=signed_total,
        signed_done=signed_done,
        assignees=assignee_list,
        rejected_target_node_id=rejected_target,
        entered_at=entered,
        completed_at=entered if completed else None,
    )


class TestInstanceNodesBuilder(ServiceUnitCase):
    """节点序列合并口径：定义顺序、未进入 pending、归并、快照会签配置与非法数据容错。"""

    def test_build_nodes_merge_pending_and_leftovers(self) -> None:
        """运行态最新进入覆盖、未进入 pending 与会签配置、同节点归并、追加独有节点、非人工忽略。"""
        xml = _seq3_xml()
        graph = parse_sequence_graph(xml)
        rows = ConcurrentStableList(
            (
                _node(
                    "n1",
                    status="done",
                    sequence_no=1,
                    occurrence=1,
                    assignees=ConcurrentStableList(
                        (
                            ConcurrentStableDict({"user_id": 1001, "name": "甲"}),
                            ConcurrentStableDict({"user_id": "bad", "name": 1}),
                            "not-mapping",
                        )
                    ),
                    completed=True,
                    rejected_target="n1",
                ),
                _node("n2", status="active", sequence_no=2, occurrence=1, sign_type="all", signed_total=2),
                _node("n2", status="rejected", sequence_no=3, occurrence=2, rejected_target="n1", completed=True),
                _node("extra", status="done", sequence_no=4, assignees=ConcurrentStableList(), completed=True),
                _node("gateway", status="done", node_type="gateway", sequence_no=5, completed=True),
            )
        )
        snapshot = ConcurrentStableDict(
            {
                "node_configs": ConcurrentStableDict(
                    {
                        "n1": ConcurrentStableDict({"multi_rule": "any"}),
                        "n2": ConcurrentStableDict({"multi_rule": "all"}),
                        "n3": ConcurrentStableDict({"multi_rule": "all"}),
                    }
                )
            }
        )
        items = build_instance_nodes(graph, rows, snapshot)
        assert [(item.node_id, item.status) for item in items] == [
            ("n1", "done"),
            ("n2", "rejected"),
            ("n3", "pending"),
            ("extra", "done"),
        ]
        n1, n2, n3, extra = items[0], items[1], items[2], items[3]
        assert [dict(assignee.model_dump()) for assignee in n1.assignees] == [{"user_id": "1001", "name": "甲"}]
        assert (n1.signed, n1.rejected_target) == (False, "n1")
        assert n1.time is not None
        assert n2.rejected_target == "n1" and n2.time is not None
        assert (n3.status, n3.signed, n3.signed_done, n3.signed_total, n3.time, n3.rejected_target) == (
            "pending",
            True,
            0,
            0,
            None,
            None,
        )
        assert extra.node_type == "userTask"
        assert all(item.node_id != "gateway" for item in items)

    def test_build_nodes_tolerates_missing_or_bad_snapshot(self) -> None:
        """快照 / 节点配置缺失或类型非法时回落非会签；空行与 assignees 非列表容错。"""
        graph = parse_sequence_graph(_seq_xml())
        empty_rows: ConcurrentStableList[WfInstanceNode] = ConcurrentStableList()
        for snapshot in (
            "not-mapping",
            ConcurrentStableDict({"node_configs": "bad"}),
            ConcurrentStableDict({"node_configs": ConcurrentStableDict({"first": "bad"})}),
            ConcurrentStableDict({"node_configs": ConcurrentStableDict({"first": ConcurrentStableDict()})}),
        ):
            items = build_instance_nodes(graph, empty_rows, snapshot)
            assert [(item.node_id, item.status, item.signed) for item in items] == [
                ("first", "pending", False),
                ("second", "pending", False),
            ]
        row = _node("first", assignees="not-list")
        items = build_instance_nodes(graph, ConcurrentStableList((row,)), ConcurrentStableDict())
        assert list(items[0].assignees) == []

    def test_fallback_previous_node_helpers(self) -> None:
        """实例序列兜底分支：无当前行 / 非法条件 / 命中最近已完成。"""
        rows = ConcurrentStableList(
            (
                SimpleNamespace(id=1, sequence_no=1, status="done", node_id="n1"),
                SimpleNamespace(id=2, sequence_no=2, status="skipped", node_id="n2"),
                SimpleNamespace(id=3, sequence_no=3, status="done", node_id="n3"),
                SimpleNamespace(id=4, sequence_no=4, status="active", node_id="n4"),
            )
        )
        cast_rows = cast("ConcurrentStableList[WfInstanceNode]", rows)
        walked = ConcurrentStableSet({"n1", "n2", "n3", "n4"})
        assert (
            _fallback_previous_node(cast_rows, current_node_id="n4", current_node_instance_id=4, walked=walked) == "n3"
        )
        assert (
            _fallback_previous_node(cast_rows, current_node_id="n1", current_node_instance_id=999, walked=walked)
            is None
        )


class TestRuntimeReset(ServiceUnitCase):
    """`SpiffRuntime.reset_to_user_task` 回退语义与变量保留。"""

    def test_reset_to_target_preserves_variables_and_missing_target(self) -> None:
        """完成首节点后回退到首节点：保留当前数据与动作变量；目标不存在映射 60004。"""
        runtime = SpiffRuntime()
        workflow = runtime.create_workflow(_seq3_xml())
        first_ready = runtime.ready_user_tasks(workflow)
        runtime.complete_user_task(workflow, first_ready[0].spiff_task_id)
        assert [item.node_id for item in runtime.ready_user_tasks(workflow)] == ["n2"]
        runtime.reset_to_user_task(workflow, "n1", None)
        assert [item.node_id for item in runtime.ready_user_tasks(workflow)] == ["n1"]
        first_again = runtime.ready_user_tasks(workflow)
        runtime.complete_user_task(workflow, first_again[0].spiff_task_id)
        assert [item.node_id for item in runtime.ready_user_tasks(workflow)] == ["n2"]
        second_ready = runtime.ready_user_tasks(workflow)
        runtime.complete_user_task(workflow, second_ready[0].spiff_task_id)
        assert [item.node_id for item in runtime.ready_user_tasks(workflow)] == ["n3"]
        runtime.reset_to_user_task(workflow, "n2", ConcurrentStableDict({"extra": 7}))
        assert workflow.data["extra"] == 7
        assert [item.node_id for item in runtime.ready_user_tasks(workflow)] == ["n2"]
        with pytest.raises(WorkflowTaskActionError) as missing:
            runtime.reset_to_user_task(workflow, "never", None)
        assert missing.value.code == 60004
        assert _param_reason(missing.value) == "reject_target_invalid"


class _WithdrawCase(WorkflowDbCase):
    """实例撤回用例基类：独立会话、线程池清理、当前用户上下文与可选发件箱。"""

    async def setup_layer(self) -> None:
        await super().setup_layer()
        self._runners: ConcurrentStableList[AsyncThreadRunner] = ConcurrentStableList()
        self._token = set_current_user_id(self.user_id())

    async def cleanup_layer(self) -> None:
        reset_current_user_id(self._token)
        for runner in self._runners.to_list():
            await runner.aclose()
        await super().cleanup_layer()

    def _service(self) -> WorkflowEngineService:
        runner = AsyncThreadRunner(max_workers=2)
        self._runners.add(runner)
        return WorkflowEngineService(
            sessions=_open_session,
            runtime=SpiffRuntime(),
            codec=SnapshotCodec(),
            runner=runner,
            timeout_seconds=10.0,
            outbox=cast("Any", SqlOutboxStore()),
        )

    async def _deploy_start(
        self,
        service: WorkflowEngineService,
        suffix: str,
        xml: str,
        *,
        initiator_name: str | None = "发起人甲",
    ) -> int:
        key = self.slug(suffix)
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=xml))
        started = await service.start(
            key,
            business_type="test_bill",
            business_id=self.slug(f"biz-{suffix}"),
            initiator_name=initiator_name,
        )
        return int(started.process_id)

    async def _pending(self, instance_id: int) -> ConcurrentStableList[Any]:
        async with _open_session() as session:
            return await WfTaskRepository(session).list_pending_for_instance(instance_id)

    async def _records(self, instance_id: int) -> ConcurrentStableList[WfRecord]:
        async with _open_session() as session:
            rows = (await session.execute(select(WfRecord).where(WfRecord.instance_id == instance_id))).scalars().all()
            return ConcurrentStableList(rows)

    async def _events(self, instance_id: int) -> ConcurrentStableList[SysOutbox]:
        async with _open_session() as session:
            rows = (
                (await session.execute(select(SysOutbox).where(SysOutbox.aggregate_key == str(instance_id))))
                .scalars()
                .all()
            )
            return ConcurrentStableList(rows)


class TestWithdrawInstance(_WithdrawCase):
    """实例级撤回（发起人 / 状态 / 迁移 / 并发 / 幂等 / 记录）。"""

    async def test_withdraw_success_fields_and_withdrawn_event(self) -> None:
        """发起人撤回：任务取消、节点跳过、当前节点清空、记录字段与附件、写 withdrawn 事件。"""
        service = self._service()
        instance_id = await self._deploy_start(service, "wd-ok", _seq_xml())
        async with _open_session() as session:
            before = await WfInstanceRepository(session).get(instance_id)
            assert before is not None
            snapshot = ConcurrentStableDict(before.engine_snapshot)
        attachments: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList(
            (ConcurrentStableDict({"file_id": "f1", "name": "撤回说明", "size": 8}),)
        )
        withdrawn = await service.withdraw_instance(
            str(instance_id),
            operator_id=self.user_id(),
            comment="  发起人撤回  ",
            attachments=attachments,
            idempotency_key=self.slug("wd_key_1"),
        )
        assert withdrawn.status == "rejected" and withdrawn.current_node == ""
        async with _open_session() as session:
            instance = await WfInstanceRepository(session).get(instance_id)
            assert instance is not None
            assert (instance.status, instance.current_node_id, instance.current_node_name) == ("rejected", "", "")
            assert instance.ended_at is not None and instance.engine_snapshot == snapshot
            assert await WfTaskRepository(session).list_pending_for_instance(instance_id) == []
            nodes = await WfInstanceNodeRepository(session).list_for_instance(instance_id)
            assert [node.status for node in nodes] == ["skipped"]
            assert nodes[0].completed_at is not None
        records = await self._records(instance_id)
        assert len(records) == 1
        record = records[0]
        assert (record.action, record.task_id, record.node_instance_id) == ("withdraw", None, None)
        assert (record.node_id, record.node_name) == ("first", "第一步")
        assert (int(record.assignee_id), str(record.assignee_name)) == (self.user_id(), "发起人甲")
        assert record.comment == "  发起人撤回  "
        assert [dict(item) for item in record.attachments] == [{"file_id": "f1", "name": "撤回说明", "size": 8}]
        assert record.idempotency_key == self.slug("wd_key_1")
        events = await self._events(instance_id)
        assert [event.event_type for event in events] == [
            "wf.instance.started",
            "wf.task.created",
            "wf.instance.withdrawn",
        ]
        payload = dict(events[2].payload)
        assert payload["instance_id"] == str(instance_id)
        assert payload["operator"] == str(self.user_id())
        assert payload["node_id"] == "first" and payload["node_name"] == "第一步"
        assert payload["comment"] == "  发起人撤回  "

    async def test_withdraw_skips_done_nodes_and_cancels_pending(self) -> None:
        """撤回时已完成节点保持不变（跳过非 active 节点），其余 active 节点置 skipped。"""
        service = self._service()
        instance_id = await self._deploy_start(service, "wd-done", _seq_xml())
        first_task = int((await self._pending(instance_id))[0].id)
        await service.complete_task(str(first_task), action=WorkflowAction.APPROVE)
        withdrawn = await service.withdraw_instance(str(instance_id), operator_id=self.user_id())
        assert withdrawn.status == "rejected"
        async with _open_session() as session:
            nodes = await WfInstanceNodeRepository(session).list_for_instance(instance_id)
            assert [(str(node.node_id), str(node.status)) for node in nodes] == [
                ("first", "done"),
                ("second", "skipped"),
            ]
            assert await WfTaskRepository(session).list_pending_for_instance(instance_id) == []

    async def test_withdraw_idempotency_and_empty_current_node(self) -> None:
        """同幂等键重复撤回回放首次结果；跨实例复用同键报冲突；当前节点为空时记录节点字段为空。"""
        service = self._service()
        instance_id = await self._deploy_start(service, "wd-idem", _seq_xml())
        first = await service.withdraw_instance(
            str(instance_id), operator_id=self.user_id(), idempotency_key=self.slug("wd_key_dup")
        )
        replayed = await service.withdraw_instance(
            str(instance_id), operator_id=self.user_id(), idempotency_key=self.slug("wd_key_dup")
        )
        assert replayed.process_id == first.process_id and replayed.status == first.status
        assert len(await self._records(instance_id)) == 1
        other_id = await self._deploy_start(service, "wd-idem-other", _seq_xml())
        with pytest.raises(WorkflowDuplicateSubmissionError) as duplicate:
            await service.withdraw_instance(
                str(other_id), operator_id=self.user_id(), idempotency_key=self.slug("wd_key_dup")
            )
        assert duplicate.value.code == 60005
        assert cast("ConcurrentStableDict[str, object]", duplicate.value.data).get("reason") == "idempotency_conflict"

        empty_id = await self._deploy_start(service, "wd-empty", _seq_xml())
        async with _open_session() as session, session.begin():
            await WfInstanceRepository(session).update(empty_id, current_node_id="", current_node_name="")
        await service.withdraw_instance(str(empty_id), operator_id=self.user_id())
        record = (await self._records(empty_id))[0]
        assert (record.node_id, record.node_name, record.comment) == (None, None, None)

    async def test_withdraw_error_branches(self) -> None:
        """非法 ID / 实例不存在 / 非发起人 / 非 running / 状态迁移拒绝 / 并发冲突 / 参数非法。"""
        service = self._service()
        for bad_id in ("abc", "-1"):
            with pytest.raises(WorkflowDefinitionNotFoundError) as invalid_id:
                await service.withdraw_instance(bad_id, operator_id=self.user_id())
            assert invalid_id.value.code == 60001
        with pytest.raises(WorkflowDefinitionNotFoundError) as missing:
            await service.withdraw_instance("999999999000000001", operator_id=self.user_id())
        assert missing.value.code == 60001
        instance_id = await self._deploy_start(service, "wd-err", _seq_xml())
        with pytest.raises(WorkflowTaskNotFoundError) as missing_operator:
            await service.withdraw_instance(str(instance_id), operator_id=None)
        assert missing_operator.value.code == 60003
        assert _param_reason(missing_operator.value) == "not_initiator"
        with pytest.raises(WorkflowTaskNotFoundError) as not_initiator:
            await service.withdraw_instance(str(instance_id), operator_id=999999)
        assert not_initiator.value.code == 60003
        with pytest.raises(ParamError) as comment_long:
            await service.withdraw_instance(str(instance_id), operator_id=self.user_id(), comment="长" * 4001)
        assert _param_reason(comment_long.value) == "comment_too_long"
        with pytest.raises(ParamError) as attachment_bad:
            await service.withdraw_instance(
                str(instance_id), operator_id=self.user_id(), attachments=cast("Any", "bad")
            )
        assert _param_reason(attachment_bad.value) == "attachment_invalid"

        async with _open_session() as session, session.begin():
            await WfInstanceRepository(session).update(instance_id, status="rejected")
        with pytest.raises(WorkflowTaskActionError) as not_running:
            await service.withdraw_instance(str(instance_id), operator_id=self.user_id())
        assert not_running.value.code == 60004
        assert _param_reason(not_running.value) == "state_not_allowed"

        guard_id = await self._deploy_start(service, "wd-guard", _seq_xml())

        def deny_transition(_current: str, _target: str) -> bool:
            return False

        self.monkeypatch.setattr(engine_service_module, "is_valid_workflow_transition", deny_transition)
        with pytest.raises(WorkflowTaskActionError) as guard:
            await service.withdraw_instance(str(guard_id), operator_id=self.user_id())
        assert guard.value.code == 60004
        self.monkeypatch.undo()

        conflict_id = await self._deploy_start(service, "wd-conflict", _seq_xml())
        before_task_id = int((await self._pending(conflict_id))[0].id)

        async def cas_false(*_args: object, **_kwargs: object) -> bool:
            return False

        self.monkeypatch.setattr(WfInstanceRepository, "cas_update", cas_false)
        with pytest.raises(WorkflowTaskActionError) as conflict:
            await service.withdraw_instance(str(conflict_id), operator_id=self.user_id())
        assert conflict.value.code == 60004
        assert _param_reason(conflict.value) == "concurrent_conflict"
        self.monkeypatch.undo()
        async with _open_session() as session:
            row = await WfInstanceRepository(session).get(conflict_id)
            task = await WfTaskRepository(session).get(before_task_id)
            node = (await WfInstanceNodeRepository(session).list_for_instance(conflict_id))[0]
            assert row is not None and row.status == "running"
            assert task is not None and task.status == "pending"
            assert node.status == "active"
        assert await self._records(conflict_id) == []

    async def test_withdraw_by_task_guard_conflict_and_integrity(self) -> None:
        """任务级兼容撤回：迁移拒绝 / 冲突回滚 / 唯一约束冲突。"""
        service = self._service()
        guard_id = await self._deploy_start(service, "wd-task-guard", _seq_xml())
        guard_task = int((await self._pending(guard_id))[0].id)

        def deny_transition(_current: str, _target: str) -> bool:
            return False

        self.monkeypatch.setattr(engine_service_module, "is_valid_workflow_transition", deny_transition)
        with pytest.raises(WorkflowTaskActionError) as guard:
            await service.complete_task(str(guard_task), action=WorkflowAction.WITHDRAW)
        assert guard.value.code == 60004
        self.monkeypatch.undo()

        conflict_id = await self._deploy_start(service, "wd-task-conflict", _seq_xml())
        conflict_task = int((await self._pending(conflict_id))[0].id)

        async def cas_false(*_args: object, **_kwargs: object) -> bool:
            return False

        self.monkeypatch.setattr(WfInstanceRepository, "cas_update", cas_false)
        with pytest.raises(WorkflowTaskActionError) as conflict:
            await service.complete_task(str(conflict_task), action=WorkflowAction.WITHDRAW)
        assert conflict.value.code == 60004
        assert _param_reason(conflict.value) == "concurrent_conflict"
        self.monkeypatch.undo()

        integrity_id = await self._deploy_start(service, "wd-task-integrity", _seq_xml())
        integrity_task = int((await self._pending(integrity_id))[0].id)

        async def raise_integrity(_self: object, **_kwargs: object) -> object:
            raise IntegrityError("insert wf_record", {}, Exception("duplicate key"))

        self.monkeypatch.setattr(WfRecordRepository, "record_action", raise_integrity)
        with pytest.raises(WorkflowDuplicateSubmissionError) as integrity:
            await service.complete_task(
                str(integrity_task), action=WorkflowAction.WITHDRAW, idempotency_key=self.slug("wd_int_1")
            )
        assert integrity.value.code == 60005
        self.monkeypatch.undo()
        async with _open_session() as session:
            row = await WfInstanceRepository(session).get(integrity_id)
            task = await WfTaskRepository(session).get(integrity_task)
            assert row is not None and row.status == "running"
            assert task is not None and task.status == "pending"

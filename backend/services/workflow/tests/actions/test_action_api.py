"""审批动作记录与详情节点序列接口契约测试（Kiwi 3583）。

覆盖：`POST /api/v1/wf/tasks/{task_id}/approve`（三类动作 / 参数校验 / 权限与归属 / 可选幂等头 /
操作日志 / 错误码）；`POST /api/v1/wf/instances/{instance_id}/withdraw`（发起人 / 状态 / 记录 /
幂等）；`GET /api/v1/wf/instances/{instance_id}/records`（分页 / 排序白名单 / 字段与雪花 ID 字符串 /
附件对象 / 空节点归一）；`GET /api/v1/wf/instances/{instance_id}`（`nodes` / `withdrawable` /
`approvable` 分支）；动作支持单元函数与缺失实例分支。
"""

# pyright: reportMissingTypeStubs=false, reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import select

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.context import reset_current_user_id, set_current_user_id
from bms_core.db.session import DbSession
from bms_core.models.outbox import SysOutbox
from bms_core.workflow.base import ProcessInstance
from bms_core.workflow.errors import WorkflowDefinitionNotFoundError, WorkflowTaskNotFoundError
from bms_workflow.domains.workflow.api import instance as instance_api
from bms_workflow.domains.workflow.api import task as task_api
from bms_workflow.domains.workflow.api.action_support import (
    attachment_payload,
    error_payload,
    require_operator,
)
from bms_workflow.domains.workflow.api.instance import _is_approvable, _is_withdrawable
from bms_workflow.domains.workflow.models.record import WfRecord
from bms_workflow.domains.workflow.repositories.instance import WfInstanceRepository
from bms_workflow.domains.workflow.repositories.task import WfTaskRepository
from bms_workflow.domains.workflow.schemas.instance import ProcessInstanceWithdrawRequest
from bms_workflow.domains.workflow.schemas.record import ApprovalAttachment
from tests_support.identity import create_user_row
from tests_support.service_cases import ServiceUnitCase, WorkflowCase
from tests_support.shared_access import shared_platform_url, shared_session, shared_tenant_url
from tests_support.system_init import database_url

pytestmark = pytest.mark.kiwi_id(3583)

_API = "/api/v1/wf"
_PROCESSES = _API + "/processes"
_BPMN_HEAD = (
    '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:bms="http://bms.local/schema/bpmn" '
    'id="D1" targetNamespace="http://bms.local/bpmn">'
)
_TASK_ATTRS = ' bms:assigneeSource="user" bms:assigneeValue="1001" bms:multiRule="any"'


def _user_seq_xml() -> str:
    """两用户任务顺序流程（当前登录用户 1001 为审批人）。"""
    return (
        _BPMN_HEAD + '<bpmn:process id="p_api_seq" name="接口审批" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        f'<bpmn:userTask id="first" name="第一步"{_TASK_ATTRS}/>'
        f'<bpmn:userTask id="second" name="第二步"{_TASK_ATTRS}/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="first"/>'
        '<bpmn:sequenceFlow id="f2" sourceRef="first" targetRef="second"/>'
        '<bpmn:sequenceFlow id="f3" sourceRef="second" targetRef="end"/>'
        "</bpmn:process></bpmn:definitions>"
    )


def _user_seq3_xml() -> str:
    """三用户任务顺序流程。"""
    return (
        _BPMN_HEAD + '<bpmn:process id="p_api_seq3" name="接口三步" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        f'<bpmn:userTask id="n1" name="第一步"{_TASK_ATTRS}/>'
        f'<bpmn:userTask id="n2" name="第二步"{_TASK_ATTRS}/>'
        f'<bpmn:userTask id="n3" name="第三步"{_TASK_ATTRS}/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="n1"/>'
        '<bpmn:sequenceFlow id="f2" sourceRef="n1" targetRef="n2"/>'
        '<bpmn:sequenceFlow id="f3" sourceRef="n2" targetRef="n3"/>'
        '<bpmn:sequenceFlow id="f4" sourceRef="n3" targetRef="end"/>'
        "</bpmn:process></bpmn:definitions>"
    )


@contextlib.asynccontextmanager
async def _open_tenant() -> AsyncGenerator[DbSession]:
    """测试用租户库会话。"""
    async with shared_session(shared_tenant_url(), read_only=False) as session:
        yield cast("DbSession", session)


class _FakeUow:
    """工作单元替身：提供 session 与空事务上下文。"""

    session = SimpleNamespace()

    @contextlib.asynccontextmanager
    async def begin(self) -> AsyncGenerator[None]:
        yield


class TestActionApi(WorkflowCase):
    """审批动作与查询接口 HTTP 用例（系统宿主真实服务）。"""

    _auto_post_seq: int = 0

    async def _post(self, path: str, **kwargs: Any) -> Any:
        """自动补必填幂等头（已显式携带者原样保留，覆盖缺头 / 冲突场景）。"""
        headers = kwargs.pop("headers", None)
        merged: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        if headers is not None:
            for key, value in dict(headers).items():
                merged.set(str(key), str(value))
        if "Idempotency-Key" not in merged:
            self._auto_post_seq += 1
            merged.set("Idempotency-Key", self.slug(f"auto_{self._auto_post_seq}"))
        kwargs["headers"] = dict(merged)
        return await self.http.post(path, **kwargs)

    async def _publish(self, key: str, xml: str) -> None:
        saved = await self._post(_PROCESSES, json={"definition_key": key, "bpmn_xml": xml})
        self.assert_no_error(saved)
        deployed = await self._post(f"{_PROCESSES}/{key}/deploy")
        self.assert_no_error(deployed)

    async def _start_instance(self, key: str, biz: str, xml: str | None = None) -> int:
        if xml is not None:
            await self._publish(key, xml)
        started = await self._post(
            _API + "/instances",
            json={"definition_key": key, "business_type": "test_bill", "business_id": biz},
            headers={"Idempotency-Key": self.slug(f"idem_{biz}")},
        )
        self.assert_no_error(started)
        return int(started.json()["data"]["id"])

    async def _tasks(self, instance_id: int) -> ConcurrentStableList[Any]:
        async with _open_tenant() as session:
            return await WfTaskRepository(session).list_pending_for_instance(instance_id)

    async def _records(self, instance_id: int) -> ConcurrentStableList[WfRecord]:
        async with _open_tenant() as session:
            rows = (await session.execute(select(WfRecord).where(WfRecord.instance_id == instance_id))).scalars().all()
            return ConcurrentStableList(rows)

    async def _target_user_id(self) -> int:
        async with shared_session(database_url("tenant", "demo"), read_only=False) as session:
            user = await create_user_row(
                cast("DbSession", session),
                username=self.slug("approval_target"),
                name="目标审批人",
                status="enabled",
            )
        return int(user.id)

    async def test_approve_endpoint_actions_validation_and_logs(self) -> None:
        """approve 端点：三类动作、参数 / 归属 / 状态错误码、可选幂等头、权限与操作日志。"""
        key = self.slug("act_api")
        instance_id = await self._start_instance(key, self.slug("biz_act_api"), _user_seq_xml())
        task_id = int((await self._tasks(instance_id))[0].id)

        unauth = await self._post(
            f"{_API}/tasks/{task_id}/approve", json={"action": "approve"}, headers={"Authorization": ""}
        )
        assert unauth.status_code == 401
        bad_path = await self._post(f"{_API}/tasks/0/approve", json={"action": "approve"})
        assert bad_path.json()["code"] == 10001
        bad_action = await self._post(f"{_API}/tasks/{task_id}/approve", json={"action": "transfer"})
        assert bad_action.json()["code"] == 10001
        bad_mode = await self._post(
            f"{_API}/tasks/{task_id}/approve", json={"action": "reject", "reject_mode": "bad", "comment": "驳回"}
        )
        assert bad_mode.json()["code"] == 10001
        missing_comment = await self._post(f"{_API}/tasks/{task_id}/approve", json={"action": "reject"})
        assert missing_comment.json()["code"] == 10001
        assert missing_comment.json()["data"]["reason"] == "comment_required"
        comment_missing = await self._post(f"{_API}/tasks/{task_id}/approve", json={"action": "comment"})
        assert comment_missing.json()["code"] == 10001
        too_long = await self._post(
            f"{_API}/tasks/{task_id}/approve", json={"action": "comment", "comment": "长" * 4001}
        )
        assert too_long.json()["code"] == 10001
        mode_extra = await self._post(
            f"{_API}/tasks/{task_id}/approve", json={"action": "approve", "reject_mode": "previous"}
        )
        assert mode_extra.json()["code"] == 10001
        assert mode_extra.json()["data"]["reason"] == "reject_mode_invalid"
        target_extra = await self._post(
            f"{_API}/tasks/{task_id}/approve", json={"action": "approve", "target_node_id": "first"}
        )
        assert target_extra.json()["code"] == 10001
        assert target_extra.json()["data"]["reason"] == "target_unexpected"
        target_missing = await self._post(
            f"{_API}/tasks/{task_id}/approve",
            json={"action": "reject", "reject_mode": "node", "comment": "缺目标"},
        )
        assert target_missing.json()["code"] == 10001
        assert target_missing.json()["data"]["reason"] == "target_required"
        many_attachments = [{"file_id": f"f{index}", "name": "附件"} for index in range(21)]
        too_many = await self._post(
            f"{_API}/tasks/{task_id}/approve",
            json={"action": "comment", "comment": "x", "attachments": many_attachments},
        )
        assert too_many.json()["code"] == 10001
        missing_task = await self._post(f"{_API}/tasks/999999999/approve", json={"action": "approve"})
        assert missing_task.json()["code"] == 60003
        assert missing_task.json()["data"]["reason"] == "task_not_found"
        long_header = await self._post(
            f"{_API}/tasks/{task_id}/approve",
            json={"action": "approve"},
            headers={"Idempotency-Key": "k" * 129},
        )
        assert long_header.json()["code"] == 10001

        async with _open_tenant() as session, session.begin():
            await WfTaskRepository(session).update(task_id, assignee_id=2002)
        not_owner = await self._post(f"{_API}/tasks/{task_id}/approve", json={"action": "approve"})
        assert not_owner.json()["code"] == 60003
        assert not_owner.json()["data"]["reason"] == "task_not_owner"
        async with _open_tenant() as session, session.begin():
            await WfTaskRepository(session).update(task_id, assignee_id=1001)

        approved = await self._post(
            f"{_API}/tasks/{task_id}/approve",
            json={
                "action": "approve",
                "comment": "同意接口",
                "variables": {"x": 1},
                "attachments": [{"file_id": "f1", "name": "附件", "url": "https://files.local/f1", "size": 2}],
            },
            headers={"Idempotency-Key": self.slug("http_approve_1")},
        )
        self.assert_no_error(approved)
        data = approved.json()["data"]
        assert int(data["id"]) == instance_id and data["status"] == "running"
        assert data["current_node_id"] == "second" and data["current_node_name"] == "第二步"
        duplicate = await self._post(
            f"{_API}/tasks/{task_id}/approve",
            json={
                "action": "approve",
                "comment": "同意接口",
                "variables": {"x": 1},
                "attachments": [{"file_id": "f1", "name": "附件", "url": "https://files.local/f1", "size": 2}],
            },
            headers={"Idempotency-Key": self.slug("http_approve_1")},
        )
        self.assert_no_error(duplicate)
        assert duplicate.json()["data"] == data
        conflict = await self._post(
            f"{_API}/tasks/{task_id}/approve",
            json={"action": "approve", "comment": "不同参数同行同键"},
            headers={"Idempotency-Key": self.slug("http_approve_1")},
        )
        assert conflict.json()["code"] == 60005
        assert conflict.json()["data"]["reason"] == "idempotency_conflict"
        after_done = await self._post(f"{_API}/tasks/{task_id}/approve", json={"action": "approve"})
        assert after_done.json()["code"] == 60004
        assert after_done.json()["data"]["reason"] == "state_not_allowed"

        second_task = int((await self._tasks(instance_id))[0].id)
        commented = await self._post(
            f"{_API}/tasks/{second_task}/approve",
            json={"action": "comment", "comment": "接口评论"},
        )
        self.assert_no_error(commented)
        assert commented.json()["data"]["status"] == "running"
        records = await self._records(instance_id)
        assert [(record.action, record.comment) for record in records] == [
            ("approve", "同意接口"),
            ("comment", "接口评论"),
        ]
        finished = await self._post(f"{_API}/tasks/{second_task}/approve", json={"action": "approve"})
        self.assert_no_error(finished)
        assert finished.json()["data"]["status"] == "finished"

        async with shared_session(shared_platform_url(), read_only=False) as session:
            events = (await session.execute(select(SysOutbox))).scalars().all()
            logs = [
                event
                for event in events
                if dict(event.payload).get("action") == "wf:approve"
                and "/tasks/" in str(dict(event.payload).get("path", ""))
                and "approve" in str(dict(event.payload).get("path", ""))
            ]
        assert logs

    async def test_reject_endpoint_three_destinations(self) -> None:
        """reject 端点：默认上一节点（记录目标与详情节点）、指定节点、终止与非法目标。"""
        key = self.slug("rej_api")
        instance_id = await self._start_instance(key, self.slug("biz_rej_api"), _user_seq_xml())
        first_id = int((await self._tasks(instance_id))[0].id)
        self.assert_no_error(await self._post(f"{_API}/tasks/{first_id}/approve", json={"action": "approve"}))
        second_task = int((await self._tasks(instance_id))[0].id)
        invalid_target = await self._post(
            f"{_API}/tasks/{second_task}/approve",
            json={"action": "reject", "reject_mode": "node", "target_node_id": "second", "comment": "目标非法"},
        )
        assert invalid_target.json()["code"] == 60004
        assert invalid_target.json()["data"]["reason"] == "reject_target_invalid"
        returned = await self._post(
            f"{_API}/tasks/{second_task}/approve",
            json={"action": "reject", "comment": "退回补充"},
        )
        self.assert_no_error(returned)
        detail = returned.json()["data"]
        assert detail["status"] == "running"
        assert detail["current_node_id"] == "first" and detail["current_node_name"] == "第一步"
        records_response = await self.http.get(f"{_API}/instances/{instance_id}/records")
        self.assert_no_error(records_response)
        record_list = records_response.json()["data"]["list"]
        assert record_list[-1]["action"] == "reject"
        assert record_list[-1]["target_node_id"] == "first"
        assert record_list[-1]["comment"] == "退回补充"
        detail_full = await self.http.get(f"{_API}/instances/{instance_id}")
        self.assert_no_error(detail_full)
        nodes = detail_full.json()["data"]["nodes"]
        by_id = {item["node_id"]: item for item in nodes}
        assert by_id["first"]["status"] == "active"
        assert by_id["second"]["status"] == "rejected"
        assert by_id["second"]["rejected_target"] == "first"
        assert isinstance(by_id["first"]["assignees"][0]["user_id"], str)

        key3 = self.slug("rej_api3")
        instance3 = await self._start_instance(key3, self.slug("biz_rej_api3"), _user_seq3_xml())
        for _step in range(2):
            task_id = int((await self._tasks(instance3))[0].id)
            self.assert_no_error(await self._post(f"{_API}/tasks/{task_id}/approve", json={"action": "approve"}))
        third_task = int((await self._tasks(instance3))[0].id)
        returned3 = await self._post(
            f"{_API}/tasks/{third_task}/approve",
            json={"action": "reject", "reject_mode": "node", "target_node_id": "n1", "comment": "退回第一步"},
        )
        self.assert_no_error(returned3)
        assert returned3.json()["data"]["current_node_id"] == "n1"
        assert returned3.json()["data"]["status"] == "running"

        key_term = self.slug("rej_api_term")
        instance_term = await self._start_instance(key_term, self.slug("biz_rej_api_term"), _user_seq_xml())
        first_term = int((await self._tasks(instance_term))[0].id)
        self.assert_no_error(await self._post(f"{_API}/tasks/{first_term}/approve", json={"action": "approve"}))
        second_term = int((await self._tasks(instance_term))[0].id)
        terminated = await self._post(
            f"{_API}/tasks/{second_term}/approve",
            json={"action": "reject", "reject_mode": "terminate", "comment": "终止"},
        )
        self.assert_no_error(terminated)
        assert terminated.json()["data"]["status"] == "rejected"
        term_records = await self._records(instance_term)
        assert term_records[-1].action == "reject" and term_records[-1].target_node_id is None

    async def test_withdraw_endpoint_success_and_errors(self) -> None:
        """withdraw 端点：发起人成功、重复幂等头 60005、非发起人 / 非运行 / 不存在 / 参数非法 / 空当前节点。"""
        key = self.slug("wd_api")
        instance_id = await self._start_instance(key, self.slug("biz_wd_api"), _user_seq_xml())
        unauth = await self._post(f"{_API}/instances/{instance_id}/withdraw", json={}, headers={"Authorization": ""})
        assert unauth.status_code == 401
        withdrawn = await self._post(
            f"{_API}/instances/{instance_id}/withdraw",
            json={"comment": "发起人撤回", "attachments": [{"file_id": "f1", "name": "撤回说明"}]},
            headers={"Idempotency-Key": self.slug("http_withdraw_1")},
        )
        self.assert_no_error(withdrawn)
        data = withdrawn.json()["data"]
        assert data["status"] == "rejected" and data["current_node_id"] == ""
        records = await self._records(instance_id)
        record = records[0]
        assert (record.action, record.task_id, record.node_instance_id, record.node_id) == (
            "withdraw",
            None,
            None,
            "first",
        )
        assert record.comment == "发起人撤回"
        duplicate = await self._post(
            f"{_API}/instances/{instance_id}/withdraw",
            json={"comment": "发起人撤回", "attachments": [{"file_id": "f1", "name": "撤回说明"}]},
            headers={"Idempotency-Key": self.slug("http_withdraw_1")},
        )
        self.assert_no_error(duplicate)
        assert duplicate.json()["data"] == data
        conflict = await self._post(
            f"{_API}/instances/{instance_id}/withdraw",
            json={"comment": "不同参数同行同键"},
            headers={"Idempotency-Key": self.slug("http_withdraw_1")},
        )
        assert conflict.json()["code"] == 60005
        assert conflict.json()["data"]["reason"] == "idempotency_conflict"

        key_non = self.slug("wd_api_non")
        non_initiator_id = await self._start_instance(key_non, self.slug("biz_wd_api_non"), _user_seq_xml())
        async with _open_tenant() as session, session.begin():
            await WfInstanceRepository(session).update(non_initiator_id, initiator_id=2002)
        not_initiator = await self._post(f"{_API}/instances/{non_initiator_id}/withdraw", json={})
        assert not_initiator.json()["code"] == 60003
        assert not_initiator.json()["data"]["reason"] == "not_initiator"

        key_end = self.slug("wd_api_end")
        ended_id = await self._start_instance(key_end, self.slug("biz_wd_api_end"), _user_seq_xml())
        async with _open_tenant() as session, session.begin():
            await WfInstanceRepository(session).update(ended_id, status="rejected")
        not_running = await self._post(f"{_API}/instances/{ended_id}/withdraw", json={})
        assert not_running.json()["code"] == 60004
        assert not_running.json()["data"]["reason"] == "state_not_allowed"

        missing = await self._post(f"{_API}/instances/999999999000000001/withdraw", json={})
        assert missing.json()["code"] == 60001
        assert missing.json()["data"]["reason"] == "instance_not_found"
        bad_path = await self._post(f"{_API}/instances/0/withdraw", json={})
        assert bad_path.json()["code"] == 10001
        long_comment = await self._post(f"{_API}/instances/{non_initiator_id}/withdraw", json={"comment": "长" * 4001})
        assert long_comment.json()["code"] == 10001
        many_attachments = [{"file_id": f"f{index}", "name": "附件"} for index in range(21)]
        too_many = await self._post(
            f"{_API}/instances/{non_initiator_id}/withdraw", json={"attachments": many_attachments}
        )
        assert too_many.json()["code"] == 10001

        key_empty = self.slug("wd_api_empty")
        empty_id = await self._start_instance(key_empty, self.slug("biz_wd_api_empty"), _user_seq_xml())
        async with _open_tenant() as session, session.begin():
            await WfInstanceRepository(session).update(empty_id, current_node_id="", current_node_name="")
        empty_withdrawn = await self._post(f"{_API}/instances/{empty_id}/withdraw", json={})
        self.assert_no_error(empty_withdrawn)
        empty_records = await self.http.get(f"{_API}/instances/{empty_id}/records")
        self.assert_no_error(empty_records)
        item = empty_records.json()["data"]["list"][0]
        assert (item["node_id"], item["node_name"], item["comment"]) == ("", "", None)
        assert item["attachments"] == []

    async def test_records_endpoint_pagination_sort_fields(self) -> None:
        """records 端点：分页 / 排序白名单 / 缺省正序 / 记录字段与转办字段 / 不存在与权限。"""
        target = await self._target_user_id()
        key = self.slug("rec_api")
        instance_id = await self._start_instance(key, self.slug("biz_rec_api"), _user_seq_xml())
        first_id = int((await self._tasks(instance_id))[0].id)
        self.assert_no_error(
            await self._post(
                f"{_API}/tasks/{first_id}/approve",
                json={
                    "action": "approve",
                    "comment": "同意记录",
                    "attachments": [{"file_id": "f1", "name": "附件", "url": "https://files.local/f1", "size": 5}],
                },
            )
        )
        second_task = int((await self._tasks(instance_id))[0].id)
        self.assert_no_error(
            await self._post(f"{_API}/tasks/{second_task}/approve", json={"action": "comment", "comment": "评论记录"})
        )
        self.assert_no_error(
            await self._post(
                f"{_API}/tasks/{second_task}/transfer",
                json={"target_user_id": str(target), "comment": "转办记录"},
            )
        )
        default = await self.http.get(f"{_API}/instances/{instance_id}/records")
        self.assert_no_error(default)
        page = default.json()["data"]
        assert (page["total"], page["page"], page["size"]) == (3, 1, 20)
        items = page["list"]
        assert [item["action"] for item in items] == ["approve", "comment", "transfer"]
        assert all(isinstance(item["id"], str) and isinstance(item["instance_id"], str) for item in items)
        assert all("variables" not in item for item in items)
        approve_item = items[0]
        assert approve_item["node_id"] == "first" and approve_item["node_name"] == "第一步"
        assert approve_item["comment"] == "同意记录"
        assert approve_item["attachments"][0]["file_id"] == "f1"
        assert approve_item["attachments"][0]["name"] == "附件"
        assert approve_item["attachments"][0]["url"] == "https://files.local/f1"
        assert approve_item["attachments"][0]["size"] == 5
        assert approve_item["target_node_id"] is None and approve_item["transfer_to_id"] is None
        transfer_item = items[2]
        assert isinstance(transfer_item["transfer_to_id"], str)
        assert transfer_item["transfer_to_name"] == "目标审批人"
        assert isinstance(transfer_item["target_task_id"], str)

        page_one = await self.http.get(f"{_API}/instances/{instance_id}/records", params={"page": 1, "size": 2})
        self.assert_no_error(page_one)
        assert len(page_one.json()["data"]["list"]) == 2
        page_two = await self.http.get(f"{_API}/instances/{instance_id}/records", params={"page": 2, "size": 2})
        self.assert_no_error(page_two)
        assert len(page_two.json()["data"]["list"]) == 1
        desc = await self.http.get(
            f"{_API}/instances/{instance_id}/records",
            params={"order_by": "created_at", "order": "desc"},
        )
        self.assert_no_error(desc)
        assert [item["action"] for item in desc.json()["data"]["list"]] == ["transfer", "comment", "approve"]
        unknown_sort = await self.http.get(f"{_API}/instances/{instance_id}/records", params={"order_by": "variables"})
        self.assert_no_error(unknown_sort)
        assert [item["action"] for item in unknown_sort.json()["data"]["list"]] == [
            "approve",
            "comment",
            "transfer",
        ]

        key2 = self.slug("rec_api2")
        instance2 = await self._start_instance(key2, self.slug("biz_rec_api2"), _user_seq_xml())
        task2 = int((await self._tasks(instance2))[0].id)
        self.assert_no_error(await self._post(f"{_API}/tasks/{task2}/approve", json={"action": "approve"}))
        task2_next = int((await self._tasks(instance2))[0].id)
        self.assert_no_error(
            await self._post(
                f"{_API}/tasks/{task2_next}/approve",
                json={"action": "reject", "reject_mode": "terminate", "comment": "终止"},
            )
        )
        records2 = await self.http.get(
            f"{_API}/instances/{instance2}/records", params={"order_by": "action", "order": "asc"}
        )
        self.assert_no_error(records2)
        actions2 = [item["action"] for item in records2.json()["data"]["list"]]
        reject_item = records2.json()["data"]["list"][actions2.index("reject")]
        assert reject_item["comment"] == "终止" and reject_item["target_node_id"] is None
        approve2 = records2.json()["data"]["list"][actions2.index("approve")]
        assert approve2["comment"] is None and approve2["attachments"] == []

        missing = await self.http.get(f"{_API}/instances/999999999000000001/records")
        assert missing.json()["code"] == 60001
        bad_path = await self.http.get(f"{_API}/instances/0/records")
        assert bad_path.json()["code"] == 10001
        unauth = await self.http.get(f"{_API}/instances/{instance_id}/records", headers={"Authorization": ""})
        assert unauth.status_code == 401

    async def test_detail_nodes_and_action_flags(self) -> None:
        """详情 nodes 与 withdrawable / approvable 随审批人、发起人与状态变化。"""
        key = self.slug("det_api")
        instance_id = await self._start_instance(key, self.slug("biz_det_api"), _user_seq_xml())
        detail = await self.http.get(f"{_API}/instances/{instance_id}")
        self.assert_no_error(detail)
        body = detail.json()["data"]
        assert set(body.keys()) >= {"nodes", "withdrawable", "approvable"}
        assert body["withdrawable"] is True and body["approvable"] is True
        nodes = body["nodes"]
        assert [(item["node_id"], item["name"], item["status"], item["signed"]) for item in nodes] == [
            ("first", "第一步", "active", False),
            ("second", "第二步", "pending", False),
        ]
        assert nodes[0]["assignees"][0]["user_id"] == "1001"
        assert nodes[1]["assignees"] == []
        assert all(
            field in nodes[0]
            for field in (
                "node_id",
                "name",
                "node_type",
                "status",
                "assignees",
                "signed",
                "signed_done",
                "signed_total",
                "time",
                "rejected_target",
            )
        )

        task_id = int((await self._tasks(instance_id))[0].id)
        self.assert_no_error(await self._post(f"{_API}/tasks/{task_id}/approve", json={"action": "approve"}))
        progressed = (await self.http.get(f"{_API}/instances/{instance_id}")).json()["data"]
        assert [(item["node_id"], item["status"]) for item in progressed["nodes"]] == [
            ("first", "done"),
            ("second", "active"),
        ]
        assert progressed["withdrawable"] is True and progressed["approvable"] is True

        second_task = int((await self._tasks(instance_id))[0].id)
        async with _open_tenant() as session, session.begin():
            await WfTaskRepository(session).update(second_task, assignee_id=2002)
        not_mine = (await self.http.get(f"{_API}/instances/{instance_id}")).json()["data"]
        assert not_mine["approvable"] is False and not_mine["withdrawable"] is True
        async with _open_tenant() as session, session.begin():
            await WfInstanceRepository(session).update(instance_id, initiator_id=2002)
        not_initiator = (await self.http.get(f"{_API}/instances/{instance_id}")).json()["data"]
        assert not_initiator["withdrawable"] is False and not_initiator["approvable"] is False
        async with _open_tenant() as session, session.begin():
            await WfInstanceRepository(session).update(instance_id, status="finished")
        finished = (await self.http.get(f"{_API}/instances/{instance_id}")).json()["data"]
        assert finished["withdrawable"] is False and finished["approvable"] is False


class TestActionSupportUnit(ServiceUnitCase):
    """动作接口辅助函数与缺失实例分支。"""

    async def test_action_support_helpers(self) -> None:
        """异常数据 / 操作人 / 附件转换 / 可操作标记判定分支。"""
        data = error_payload("demo", extra=1)
        assert isinstance(data, dict | ConcurrentStableDict)
        assert cast("dict[str, object]", data)["reason"] == "demo"
        assert cast("dict[str, object]", data)["extra"] == 1
        token = set_current_user_id(1001)
        try:
            assert require_operator("task_not_found") == 1001
        finally:
            reset_current_user_id(token)
        with pytest.raises(WorkflowTaskNotFoundError) as missing_user:
            require_operator("not_initiator")
        assert missing_user.value.code == 60003
        assert attachment_payload(None) is None
        payload = attachment_payload(
            ConcurrentStableList((ApprovalAttachment(file_id="f1", name="附件", url="https://x", size=2),))
        )
        assert payload is not None
        assert payload[0].get("file_id") == "f1" and payload[0].get("size") == 2

        running = SimpleNamespace(status="running", initiator_id=1001, id=1)
        finished = SimpleNamespace(status="finished", initiator_id=1001, id=1)
        assert _is_withdrawable(cast("Any", running), 1001) is True
        assert _is_withdrawable(cast("Any", running), 2002) is False
        assert _is_withdrawable(cast("Any", running), None) is False
        assert _is_withdrawable(cast("Any", finished), 1001) is False
        assert await _is_approvable(cast("Any", None), cast("Any", finished), 1001) is False
        assert await _is_approvable(cast("Any", None), cast("Any", running), None) is False

    async def test_missing_instance_summary_branches(self) -> None:
        """动作 / 撤回后摘要缺失分支：转办 60003、撤回 60001。"""

        async def missing_get(_repo: object, _instance_id: int) -> object:
            return None

        self.monkeypatch.setattr(WfInstanceRepository, "get", missing_get)
        with pytest.raises(WorkflowTaskNotFoundError) as read_missing:
            await task_api._read_summary(cast("Any", _FakeUow()), 1)
        assert read_missing.value.code == 60003

        class _Engine:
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
                return ProcessInstance(process_id="1", status="rejected")

        token = set_current_user_id(1001)
        try:
            with pytest.raises(WorkflowDefinitionNotFoundError) as withdraw_missing:
                await instance_api.withdraw_process_instance(
                    engine=cast("Any", _Engine()),
                    uow=cast("Any", _FakeUow()),
                    instance_id=1,
                    req=ProcessInstanceWithdrawRequest(),
                    idempotency_key="idem-withdraw-missing",
                )
        finally:
            reset_current_user_id(token)
        assert withdraw_missing.value.code == 60001

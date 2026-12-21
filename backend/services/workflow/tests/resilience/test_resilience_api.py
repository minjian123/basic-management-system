"""写接口幂等头与异常管理契约测试（Kiwi 3586）。

覆盖：启动 / 同意 / 驳回 / 评论 / 转办 / 撤回 / 中止 / 恢复全部写接口缺失 / 空白 / 超长
`Idempotency-Key` 统一 10001 且无业务副作用；HTTP 同键重复提交回放首次完整摘要（后续状态已
推进仍回放首次响应）与同键异参数冲突 60005；中止 / 恢复端点登录态、`wf:manage` 权限码绑定与
无权限拒绝 30001/403、请求体缺省与意见、响应摘要、操作日志自动留痕（action=wf:manage 与路径）、
实例不存在 60001、非异常状态 60004、恢复损坏快照 60009 保持 abnormal；摘要回放路径与无摘要
回落读库分支。
"""

# pyright: reportMissingTypeStubs=false, reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi.routing import APIRoute
from sqlalchemy import select

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.core.context import reset_current_user_id, set_current_user_id
from bms_core.core.exceptions import PermissionError as BizPermissionError
from bms_core.db.session import DbSession
from bms_core.models.base import utc_now
from bms_core.models.outbox import SysOutbox
from bms_core.permission.base import BasePermissionChecker
from bms_core.workflow.base import ProcessInstance
from bms_core.workflow.errors import WorkflowDefinitionNotFoundError, WorkflowTaskNotFoundError
from bms_workflow.domains.workflow.api import instance as instance_api
from bms_workflow.domains.workflow.api import task as task_api
from bms_workflow.domains.workflow.api.instance import router as instance_router
from bms_workflow.domains.workflow.api.task import router as task_router
from bms_workflow.domains.workflow.models.record import WfRecord
from bms_workflow.domains.workflow.repositories.instance import (
    WfInstanceNodeRepository,
    WfInstanceRepository,
)
from bms_workflow.domains.workflow.repositories.task import WfTaskRepository
from bms_workflow.domains.workflow.schemas.instance import ProcessInstanceManageRequest
from tests_support.service_cases import ServiceUnitCase, WorkflowCase
from tests_support.shared_access import shared_platform_url, shared_session, shared_tenant_url

pytestmark = pytest.mark.kiwi_id(3586)

_API = "/api/v1/wf"
_PROCESSES = _API + "/processes"
_BPMN_HEAD = (
    '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:bms="http://bms.local/schema/bpmn" '
    'id="D1" targetNamespace="http://bms.local/bpmn">'
)
_TASK_ATTRS = ' bms:assigneeSource="user" bms:assigneeValue="1001" bms:multiRule="any"'


def _single_xml() -> str:
    """单用户任务流程。"""
    return (
        _BPMN_HEAD + '<bpmn:process id="p_api_single" name="接口单步" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        f'<bpmn:userTask id="only" name="唯一审批"{_TASK_ATTRS}/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="only"/>'
        '<bpmn:sequenceFlow id="f2" sourceRef="only" targetRef="end"/>'
        "</bpmn:process></bpmn:definitions>"
    )


def _seq_xml() -> str:
    """两用户任务顺序流程。"""
    return (
        _BPMN_HEAD + '<bpmn:process id="p_api_seq" name="接口两步" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        f'<bpmn:userTask id="first" name="第一步"{_TASK_ATTRS}/>'
        f'<bpmn:userTask id="second" name="第二步"{_TASK_ATTRS}/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="first"/>'
        '<bpmn:sequenceFlow id="f2" sourceRef="first" targetRef="second"/>'
        '<bpmn:sequenceFlow id="f3" sourceRef="second" targetRef="end"/>'
        "</bpmn:process></bpmn:definitions>"
    )


@contextlib.asynccontextmanager
async def _open_tenant() -> AsyncGenerator[DbSession]:
    """测试用租户库会话。"""
    async with shared_session(shared_tenant_url(), read_only=False) as session:
        yield cast("DbSession", session)


class TestResilienceApi(WorkflowCase):
    """写接口幂等头与异常管理 HTTP 契约（系统宿主真实服务）。"""

    async def _publish(self, key: str, xml: str) -> None:
        saved = await self.http.post(_PROCESSES, json={"definition_key": key, "bpmn_xml": xml})
        self.assert_no_error(saved)
        deployed = await self.http.post(f"{_PROCESSES}/{key}/deploy")
        self.assert_no_error(deployed)

    async def _start_instance(self, key: str, biz: str, xml: str) -> int:
        await self._publish(key, xml)
        started = await self.http.post(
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

    async def _force_abnormal(self, instance_id: int) -> None:
        async with _open_tenant() as session, session.begin():
            await WfInstanceRepository(session).update(
                instance_id,
                status="abnormal",
                abnormal_reason="engine_error: 模拟异常",
                ended_at=utc_now(),
            )

    async def test_all_write_endpoints_require_idempotency_header_and_no_side_effects(self) -> None:
        """全部写接口缺失 / 空白 / 超长幂等头统一 10001 且无业务副作用。"""
        key = self.slug("hdr_api")
        instance_id = await self._start_instance(key, self.slug("biz_hdr_api"), _single_xml())
        task_id = int((await self._tasks(instance_id))[0].id)

        # 管理端启动与任务审批/转办缺失 / 空白 / 超长头。
        start_missing = await self.http.post(
            _API + "/instances",
            json={"definition_key": key, "business_type": "test_bill", "business_id": self.slug("biz_hdr_missing")},
        )
        assert start_missing.json()["code"] == 10001
        approve_missing = await self.http.post(f"{_API}/tasks/{task_id}/approve", json={"action": "approve"})
        assert approve_missing.json()["code"] == 10001
        approve_blank = await self.http.post(
            f"{_API}/tasks/{task_id}/approve",
            json={"action": "approve"},
            headers={"Idempotency-Key": ""},
        )
        assert approve_blank.json()["code"] == 10001
        approve_long = await self.http.post(
            f"{_API}/tasks/{task_id}/approve",
            json={"action": "approve"},
            headers={"Idempotency-Key": "k" * 129},
        )
        assert approve_long.json()["code"] == 10001
        transfer_missing = await self.http.post(f"{_API}/tasks/{task_id}/transfer", json={"target_user_id": "1002"})
        assert transfer_missing.json()["code"] == 10001
        assert len(await self._records(instance_id)) == 0
        assert len(await self._tasks(instance_id)) == 1

        # 撤回缺失 / 空白 / 超长头。
        withdraw_missing = await self.http.post(f"{_API}/instances/{instance_id}/withdraw", json={})
        assert withdraw_missing.json()["code"] == 10001
        withdraw_blank = await self.http.post(
            f"{_API}/instances/{instance_id}/withdraw",
            json={},
            headers={"Idempotency-Key": ""},
        )
        assert withdraw_blank.json()["code"] == 10001
        withdraw_long = await self.http.post(
            f"{_API}/instances/{instance_id}/withdraw",
            json={},
            headers={"Idempotency-Key": "k" * 129},
        )
        assert withdraw_long.json()["code"] == 10001
        async with _open_tenant() as session:
            running = await WfInstanceRepository(session).get(instance_id)
            assert running is not None and running.status == "running"

        # 中止 / 恢复缺失 / 空白 / 超长头（异常态实例保持异常）。
        await self._force_abnormal(instance_id)
        for suffix in ("abort", "resume"):
            missing = await self.http.post(f"{_API}/instances/{instance_id}/{suffix}", json={})
            assert missing.json()["code"] == 10001
            blank = await self.http.post(
                f"{_API}/instances/{instance_id}/{suffix}",
                json={},
                headers={"Idempotency-Key": ""},
            )
            assert blank.json()["code"] == 10001
            long_header = await self.http.post(
                f"{_API}/instances/{instance_id}/{suffix}",
                json={},
                headers={"Idempotency-Key": "k" * 129},
            )
            assert long_header.json()["code"] == 10001
        async with _open_tenant() as session:
            abnormal = await WfInstanceRepository(session).get(instance_id)
            assert abnormal is not None and abnormal.status == "abnormal"
            assert abnormal.abnormal_reason == "engine_error: 模拟异常"

    async def test_approve_replay_returns_first_summary_and_conflict(self) -> None:
        """同键重复审批返回首次完整摘要（后续状态已推进仍回放首次响应）；异参数冲突 60005。"""
        key = self.slug("replay_api")
        instance_id = await self._start_instance(key, self.slug("biz_replay_api"), _seq_xml())
        first_task = int((await self._tasks(instance_id))[0].id)
        replay_key = self.slug("replay_http_key")
        body = {"action": "approve", "comment": "同意"}
        first = await self.http.post(
            f"{_API}/tasks/{first_task}/approve",
            json=body,
            headers={"Idempotency-Key": replay_key},
        )
        self.assert_no_error(first)
        first_data = first.json()["data"]
        assert first_data["status"] == "running" and first_data["current_node_id"] == "second"

        second_task = int((await self._tasks(instance_id))[0].id)
        finished = await self.http.post(
            f"{_API}/tasks/{second_task}/approve",
            json={"action": "approve"},
            headers={"Idempotency-Key": self.slug("replay_finish_key")},
        )
        self.assert_no_error(finished)
        assert finished.json()["data"]["status"] == "finished"

        replay = await self.http.post(
            f"{_API}/tasks/{first_task}/approve",
            json=body,
            headers={"Idempotency-Key": replay_key},
        )
        self.assert_no_error(replay)
        assert replay.json()["data"] == first_data
        conflict = await self.http.post(
            f"{_API}/tasks/{first_task}/approve",
            json={"action": "approve", "comment": "不同意见"},
            headers={"Idempotency-Key": replay_key},
        )
        assert conflict.json()["code"] == 60005
        assert conflict.json()["data"]["reason"] == "idempotency_conflict"

    async def test_abort_resume_endpoints_audit_and_errors(self) -> None:
        """中止 / 恢复：成功、幂等回放/冲突、操作日志 wf:manage、异常态与失败保持 abnormal。"""
        key = self.slug("manage_api")
        instance_id = await self._start_instance(key, self.slug("biz_manage_api"), _single_xml())
        await self._force_abnormal(instance_id)
        abort_key = self.slug("http_abort_key")
        abort_body = {"comment": "人工中止"}
        aborted = await self.http.post(
            f"{_API}/instances/{instance_id}/abort",
            json=abort_body,
            headers={"Idempotency-Key": abort_key},
        )
        self.assert_no_error(aborted)
        abort_data = aborted.json()["data"]
        assert abort_data["status"] == "rejected"
        assert abort_data["current_node_id"] == "only"
        replay = await self.http.post(
            f"{_API}/instances/{instance_id}/abort",
            json=abort_body,
            headers={"Idempotency-Key": abort_key},
        )
        self.assert_no_error(replay)
        assert replay.json()["data"] == abort_data
        conflict = await self.http.post(
            f"{_API}/instances/{instance_id}/abort",
            json={"comment": "不同意见"},
            headers={"Idempotency-Key": abort_key},
        )
        assert conflict.json()["code"] == 60005
        assert conflict.json()["data"]["reason"] == "idempotency_conflict"
        async with _open_tenant() as session:
            row = await WfInstanceRepository(session).get(instance_id)
            tasks = await WfTaskRepository(session).list_pending_for_instance(instance_id)
            nodes = await WfInstanceNodeRepository(session).list_for_instance(instance_id)
            assert row is not None and row.status == "rejected"
            assert row.abnormal_reason == "engine_error: 模拟异常"
            assert tasks == ConcurrentStableList()
            assert all(node.status == "skipped" for node in nodes)

        # 恢复成功（无请求体）并写操作日志。
        key_resume = self.slug("manage_resume_api")
        resume_instance = await self._start_instance(key_resume, self.slug("biz_manage_resume"), _single_xml())
        pending_before = await self._tasks(resume_instance)
        assert len(pending_before) == 1
        await self._force_abnormal(resume_instance)
        resume_headers = {"Idempotency-Key": self.slug("http_resume_key")}
        resumed = await self.http.post(f"{_API}/instances/{resume_instance}/resume", headers=resume_headers)
        self.assert_no_error(resumed)
        resume_data = resumed.json()["data"]
        assert resume_data["status"] == "running"
        resumed_replay = await self.http.post(
            f"{_API}/instances/{resume_instance}/resume",
            headers=resume_headers,
        )
        self.assert_no_error(resumed_replay)
        assert resumed_replay.json()["data"] == resume_data
        resumed_conflict = await self.http.post(
            f"{_API}/instances/{resume_instance}/resume",
            json={"comment": "不同参数"},
            headers=resume_headers,
        )
        assert resumed_conflict.json()["code"] == 60005
        assert resumed_conflict.json()["data"]["reason"] == "idempotency_conflict"
        async with _open_tenant() as session:
            row_resumed = await WfInstanceRepository(session).get(resume_instance)
            tasks_after = await WfTaskRepository(session).list_pending_for_instance(resume_instance)
            assert row_resumed is not None and row_resumed.status == "running"
            assert row_resumed.abnormal_reason is None
            assert [int(task.id) for task in tasks_after] == [int(pending_before[0].id)]

        # 操作日志：中止 / 恢复均落 action=wf:manage。
        async with shared_session(shared_platform_url(), read_only=False) as session:
            logs = (await session.execute(select(SysOutbox))).scalars().all()
        payloads = [dict(event.payload) for event in logs]
        abort_logs = [
            payload
            for payload in payloads
            if payload.get("action") == "wf:manage" and str(payload.get("path", "")).endswith("/abort")
        ]
        resume_logs = [
            payload
            for payload in payloads
            if payload.get("action") == "wf:manage" and str(payload.get("path", "")).endswith("/resume")
        ]
        assert abort_logs and resume_logs

        # 错误分支：非异常态 60004、实例不存在 60001、损坏快照恢复 60009 且保持 abnormal。
        key_running = self.slug("manage_running_api")
        running_id = await self._start_instance(key_running, self.slug("biz_manage_running"), _single_xml())
        not_abnormal_abort = await self.http.post(
            f"{_API}/instances/{running_id}/abort",
            headers={"Idempotency-Key": self.slug("http_abort_running")},
        )
        assert not_abnormal_abort.json()["code"] == 60004
        assert not_abnormal_abort.json()["data"]["reason"] == "state_not_allowed"
        not_abnormal_resume = await self.http.post(
            f"{_API}/instances/{running_id}/resume",
            headers={"Idempotency-Key": self.slug("http_resume_running")},
        )
        assert not_abnormal_resume.json()["code"] == 60004
        missing = await self.http.post(
            f"{_API}/instances/999999999000000001/abort",
            headers={"Idempotency-Key": self.slug("http_abort_missing")},
        )
        assert missing.json()["code"] == 60001
        long_comment = await self.http.post(
            f"{_API}/instances/{running_id}/abort",
            json={"comment": "长" * 4001},
            headers={"Idempotency-Key": self.slug("http_abort_long")},
        )
        assert long_comment.json()["code"] == 10001

        key_corrupt = self.slug("manage_corrupt_api")
        corrupt_id = await self._start_instance(key_corrupt, self.slug("biz_manage_corrupt"), _single_xml())
        await self._force_abnormal(corrupt_id)
        async with _open_tenant() as session, session.begin():
            instance_repo = WfInstanceRepository(session)
            row_corrupt = await instance_repo.get(corrupt_id)
            assert row_corrupt is not None
            broken = ConcurrentStableDict(row_corrupt.engine_snapshot)
            broken.set("workflow", "bad")
            await instance_repo.update(corrupt_id, engine_snapshot=broken)
        failed_resume = await self.http.post(
            f"{_API}/instances/{corrupt_id}/resume",
            json={"comment": "尝试恢复"},
            headers={"Idempotency-Key": self.slug("http_resume_corrupt")},
        )
        assert failed_resume.json()["code"] == 60009
        async with _open_tenant() as session:
            still_abnormal = await WfInstanceRepository(session).get(corrupt_id)
            assert still_abnormal is not None and still_abnormal.status == "abnormal"
            assert still_abnormal.abnormal_reason is not None


class _DenyChecker(BasePermissionChecker):
    """权限拒绝检查器替身。"""

    auto_register = False

    def check(self, code: str) -> bool:
        del code
        return False


def _deny_checker(_request: object) -> BasePermissionChecker:
    return _DenyChecker()


def _route_permission_codes(route: APIRoute) -> ConcurrentStableSet[str]:
    """收集路由依赖闭包中的 `wf:*` 权限码。"""
    codes: ConcurrentStableSet[str] = ConcurrentStableSet()
    stack = [route.dependant]
    while stack:
        dependant = stack.pop()
        closure = getattr(dependant.call, "__closure__", None)
        if closure is not None:
            for cell in closure:
                try:
                    value = cell.cell_contents
                except ValueError:  # pragma: no cover - 空闭包单元不携带权限码
                    continue
                if isinstance(value, str) and value.startswith("wf:"):
                    codes.add(value)
        stack.extend(dependant.dependencies)
    return codes


class _FakeUow:
    """工作单元替身：提供 session 与空事务上下文。"""

    session = SimpleNamespace()

    @contextlib.asynccontextmanager
    async def begin(self) -> AsyncGenerator[None]:
        yield


class TestResilienceSupport(ServiceUnitCase):
    """权限码绑定 / 拒绝、无摘要回落读库与操作人缺失路由分支。"""

    async def test_route_permissions_and_denied_dependency(self) -> None:
        """写接口路由权限绑定：审批 / 转办 wf:approve，中止 / 恢复 wf:manage；拒绝 30001/403。"""
        expected: ConcurrentStableDict[tuple[str, str], str] = ConcurrentStableDict()
        for router in (task_router, instance_router):
            for route in router.routes:
                if not isinstance(route, APIRoute) or route.methods is None:
                    continue
                if route.path.endswith("/approve") or route.path.endswith("/transfer"):
                    expected.set(("POST", route.path), "wf:approve")
                if route.path.endswith("/abort") or route.path.endswith("/resume"):
                    expected.set(("POST", route.path), "wf:manage")
        assert expected.get(("POST", "/wf/instances/{instance_id}/abort")) == "wf:manage"
        assert expected.get(("POST", "/wf/instances/{instance_id}/resume")) == "wf:manage"
        for route in instance_router.routes:
            if not isinstance(route, APIRoute) or route.path not in (
                "/wf/instances/{instance_id}/abort",
                "/wf/instances/{instance_id}/resume",
            ):
                continue
            assert _route_permission_codes(route) == ConcurrentStableSet({"wf:manage"})

        import bms_core.permission.base as permission_base

        dependency = None
        for route in instance_router.routes:
            if not isinstance(route, APIRoute) or route.path != "/wf/instances/{instance_id}/abort":
                continue
            for dep in route.dependencies:
                fn = getattr(dep, "dependency", None)
                closure = getattr(fn, "__closure__", None)
                if closure is None:
                    continue
                if any(isinstance(cell.cell_contents, str) and cell.cell_contents == "wf:manage" for cell in closure):
                    dependency = fn
                    break
            if dependency is not None:
                break
        assert dependency is not None
        self.monkeypatch.setattr(permission_base, "get_permission_checker", _deny_checker)
        request = cast("Any", SimpleNamespace(scope={"state": {}}))
        with pytest.raises(BizPermissionError) as caught:
            await dependency(request)
        assert caught.value.code == 30001
        assert caught.value.http_status == 403

    async def test_missing_summary_fallback_and_operator_missing_branches(self) -> None:
        """无摘要回落读库分支与中止 / 恢复缺少操作人分支。"""

        async def missing_get(_repo: object, _instance_id: int) -> object:
            return None

        class _Engine:
            async def abort_instance(
                self,
                instance_id: str,
                *,
                operator_id: int | None = None,
                comment: str | None = None,
                idempotency_key: str | None = None,
            ) -> ProcessInstance:
                del instance_id, operator_id, comment, idempotency_key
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
                return ProcessInstance(process_id="1", status="running")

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
                return ProcessInstance(process_id="1", status="running")

        self.monkeypatch.setattr(WfInstanceRepository, "get", missing_get)
        token = set_current_user_id(1001)
        try:
            with pytest.raises(WorkflowDefinitionNotFoundError) as abort_missing:
                await instance_api.abort_process_instance(
                    engine=cast("Any", _Engine()),
                    uow=cast("Any", _FakeUow()),
                    instance_id=1,
                    idempotency_key="idem-abort-unit",
                    req=ProcessInstanceManageRequest(comment="单元"),
                )
            assert abort_missing.value.code == 60001
            with pytest.raises(WorkflowDefinitionNotFoundError) as resume_missing:
                await instance_api.resume_process_instance(
                    engine=cast("Any", _Engine()),
                    uow=cast("Any", _FakeUow()),
                    instance_id=1,
                    idempotency_key="idem-resume-unit",
                    req=None,
                )
            assert resume_missing.value.code == 60001
            with pytest.raises(WorkflowTaskNotFoundError) as task_missing:
                await task_api._summary_from_result(
                    ProcessInstance(process_id="1", status="running"), cast("Any", _FakeUow())
                )
            assert task_missing.value.code == 60003

            async def existing_get(_repo: object, _instance_id: int) -> object:
                return SimpleNamespace(
                    id=1,
                    definition_key="def",
                    definition_version=1,
                    business_type="test_bill",
                    business_id="biz",
                    initiator_id=1001,
                    initiator_name="",
                    status="running",
                    current_node_id="only",
                    current_node_name="唯一",
                    started_at=utc_now(),
                    ended_at=None,
                )

            self.monkeypatch.setattr(WfInstanceRepository, "get", existing_get)
            instance_summary = await instance_api._summary_from_result(
                cast("Any", _FakeUow()), ProcessInstance(process_id="1", status="running")
            )
            assert instance_summary.id == 1 and instance_summary.current_node_id == "only"
            task_summary = await task_api._summary_from_result(
                ProcessInstance(process_id="1", status="running"), cast("Any", _FakeUow())
            )
            assert task_summary.id == 1 and task_summary.current_node_id == "only"
        finally:
            reset_current_user_id(token)

        token_none = set_current_user_id(None)
        try:
            with pytest.raises(WorkflowTaskNotFoundError) as no_operator_abort:
                await instance_api.abort_process_instance(
                    engine=cast("Any", _Engine()),
                    uow=cast("Any", _FakeUow()),
                    instance_id=1,
                    idempotency_key="idem-abort-no-operator",
                    req=None,
                )
            assert cast("dict[str, object]", no_operator_abort.value.data).get("reason") == "operator_missing"
            with pytest.raises(WorkflowTaskNotFoundError) as no_operator_resume:
                await instance_api.resume_process_instance(
                    engine=cast("Any", _Engine()),
                    uow=cast("Any", _FakeUow()),
                    instance_id=1,
                    idempotency_key="idem-resume-no-operator",
                    req=None,
                )
            assert cast("dict[str, object]", no_operator_resume.value.data).get("reason") == "operator_missing"
        finally:
            reset_current_user_id(token_none)

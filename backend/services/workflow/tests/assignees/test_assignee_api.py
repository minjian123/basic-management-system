"""转办与审批人配置接口契约测试（Kiwi 3579）。

覆盖：转办端点权限码绑定 / 登录态 / 参数校验 / 错误码（60003 / 60004）/ 成功响应与数据库副作用
（旧任务取消、新任务、节点审批人快照、`wf_record`）/ 操作日志；带节点配置的真实解析器启动 → 推进
端到端（`subject-chain` 会签 + `form-field` 或签，平台 / 组织能力替身）；端点辅助函数与异常分支。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi.routing import APIRoute
from sqlalchemy import select

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.core.exceptions import PermissionError as BizPermissionError
from bms_core.db.session import DbSession
from bms_core.models.outbox import SysOutbox
from bms_core.permission.base import BasePermissionChecker
from bms_core.workflow.base import ProcessDefinition, ProcessInstance, WorkflowAction
from bms_core.workflow.errors import WorkflowTaskNotFoundError
from bms_workflow.domains.workflow.api import task as task_api
from bms_workflow.domains.workflow.models.record import WfRecord
from bms_workflow.domains.workflow.repositories.instance import (
    WfInstanceNodeRepository,
    WfInstanceRepository,
)
from bms_workflow.domains.workflow.repositories.task import WfTaskRepository
from bms_workflow.domains.workflow.schemas.task import TaskTransferRequest
from bms_workflow.domains.workflow.services.assignee.clients import PlatformUser, PlatformUserPage
from bms_workflow.domains.workflow.services.assignee.resolver import WorkflowAssigneeResolver
from bms_workflow.domains.workflow.services.engine.engine_service import WorkflowEngineService
from bms_workflow.domains.workflow.services.engine.executor import AsyncThreadRunner
from bms_workflow.domains.workflow.services.engine.snapshot import SnapshotCodec
from bms_workflow.domains.workflow.services.engine.spiff_runtime import SpiffRuntime
from tests_support.service_cases import ServiceUnitCase, WorkflowCase, WorkflowDbCase
from tests_support.shared_access import (
    shared_platform_url,
    shared_session,
    shared_tenant_url,
)
from tests_support.system_init import database_url

pytestmark = pytest.mark.kiwi_id(3579)

_API = "/api/v1/wf"
_PROCESSES = "/api/v1/wf/processes"

_BPMN_HEAD = (
    '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:bms="http://bms.local/schema/bpmn" '
    'id="D1" targetNamespace="http://bms.local/bpmn">'
)
_BPMN_TAIL = "</bpmn:definitions>"


def _configured_xml(
    *,
    first_source: str = "subject-chain",
    first_value: str = "post:dev",
    first_rule: str = "any",
    second_source: str = "form-field",
    second_value: str = "approver",
    second_rule: str = "any",
) -> str:
    """带 bms 配置的两步审批流程（first → second）。"""
    return (
        _BPMN_HEAD + '<bpmn:process id="p_cfg" name="配置审批" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        f'<bpmn:userTask id="first" name="第一步" bms:assigneeSource="{first_source}" '
        f'bms:assigneeValue="{first_value}" bms:multiRule="{first_rule}"/>'
        f'<bpmn:userTask id="second" name="第二步" bms:assigneeSource="{second_source}" '
        f'bms:assigneeValue="{second_value}" bms:multiRule="{second_rule}"/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="a" sourceRef="start" targetRef="first"/>'
        '<bpmn:sequenceFlow id="b" sourceRef="first" targetRef="second"/>'
        '<bpmn:sequenceFlow id="c" sourceRef="second" targetRef="end"/>'
        "</bpmn:process>" + _BPMN_TAIL
    )


def _user_xml(assignee_value: str, multi_rule: str = "any") -> str:
    """单节点配置用户来源的流程（转办 HTTP 用例用）。"""
    return (
        _BPMN_HEAD + '<bpmn:process id="p_user" name="用户审批" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        f'<bpmn:userTask id="only" name="唯一审批" bms:assigneeSource="user" '
        f'bms:assigneeValue="{assignee_value}" bms:multiRule="{multi_rule}"/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="a" sourceRef="start" targetRef="only"/>'
        '<bpmn:sequenceFlow id="b" sourceRef="only" targetRef="end"/>'
        "</bpmn:process>" + _BPMN_TAIL
    )


@contextlib.asynccontextmanager
async def _open_session() -> AsyncGenerator[DbSession]:
    """测试用服务会话开启器：按共享租户库开新连接。"""
    async with shared_session(shared_tenant_url(), read_only=False) as session:
        yield cast("DbSession", session)


class _StubGateway:
    """组织 / 平台能力替身（解析器端到端用例用）。"""

    def __init__(self) -> None:
        self.org_calls: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()
        self.user_calls: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()
        self.users: ConcurrentStableList[PlatformUser] = ConcurrentStableList(
            (
                PlatformUser(2001, "审批甲", "enabled"),
                PlatformUser(2002, "审批乙", "disabled"),
                PlatformUser(2003, "丙", "enabled"),
            )
        )

    async def resolve_organization(
        self,
        *,
        kind: str,
        key: str,
        include_children: bool = False,
        mode: str = "primary",
    ) -> ConcurrentStableList[int]:
        del include_children, mode
        call: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        call.set("kind", kind)
        call.set("key", key)
        self.org_calls.add(call)
        if (kind, key) == ("post", "dev"):
            return ConcurrentStableList((2001, 2002))
        return ConcurrentStableList()

    async def query_users(
        self,
        *,
        ids: ConcurrentStableList[int] | None = None,
        status: str | None = None,
        role_id: int | None = None,
        page: int = 1,
        size: int = 200,
    ) -> PlatformUserPage:
        del page, size
        call: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        call.set("ids", list(ids) if ids is not None else None)
        call.set("status", status)
        call.set("role_id", role_id)
        self.user_calls.add(call)
        selected: ConcurrentStableList[PlatformUser] = ConcurrentStableList()
        candidates = ConcurrentStableSet(ids) if ids is not None else None
        for user in self.users:
            if candidates is not None and user.user_id not in candidates:
                continue
            if status is not None and user.status != status:
                continue
            selected.add(user)
        return PlatformUserPage(users=selected, total=len(selected))


class TestConfiguredEndToEnd(WorkflowDbCase):
    """带节点配置的真实解析器启动 → 会签 / 推进端到端。"""

    async def test_configured_start_and_advance_to_finished(self) -> None:
        """主体链岗位会签（启用过滤）→ 表单字段或签推进至完成；解析走跨服务替身契约。"""
        gateway = _StubGateway()
        resolver = WorkflowAssigneeResolver(gateway=cast("Any", gateway))
        runner = AsyncThreadRunner(max_workers=2)
        self._stack.push_async_callback(runner.aclose)
        service = WorkflowEngineService(
            sessions=_open_session,
            runtime=SpiffRuntime(),
            codec=SnapshotCodec(),
            runner=runner,
            timeout_seconds=10.0,
            assignee_resolver=resolver,
        )
        key = self.slug("cfgflow")
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=_configured_xml(first_rule="all")))
        started = await service.start(
            key,
            business_type="test_bill",
            business_id=self.slug("biz_cfg"),
            variables=ConcurrentStableDict({"approver": 2003}),
            initiator_id=2001,
        )
        instance_id = int(started.process_id)
        async with _open_session() as session:
            node = (await WfInstanceNodeRepository(session).list_for_instance(instance_id))[0]
            assert (node.node_id, node.sign_type, int(node.signed_total)) == ("first", "all", 1)
            task = (await WfTaskRepository(session).list_pending_for_instance(instance_id))[0]
            assert (int(task.assignee_id), str(task.assignee_name)) == (2001, "审批甲")
            first_task_id = int(task.id)
        assert gateway.org_calls[0].get("kind") == "post"
        assert gateway.org_calls[0].get("key") == "dev"

        advanced = await service.complete_task(str(first_task_id), action=WorkflowAction.APPROVE)
        assert advanced.status == "running" and advanced.current_node == "second"
        async with _open_session() as session:
            nodes = await WfInstanceNodeRepository(session).list_for_instance(instance_id)
            assert [(node.node_id, node.sign_type) for node in nodes] == [("first", "all"), ("second", "any")]
            second_task = (await WfTaskRepository(session).list_pending_for_instance(instance_id))[0]
            assert (int(second_task.assignee_id), str(second_task.assignee_name)) == (2003, "丙")
            second_task_id = int(second_task.id)
        assert gateway.user_calls[0].get("status") == "enabled"

        finished = await service.complete_task(str(second_task_id), action=WorkflowAction.APPROVE)
        assert finished.status == "finished"


class TestTransferApi(WorkflowCase):
    """转办端点 HTTP 契约（系统宿主真实服务）。"""

    _auto_post_seq: int = 0

    async def _post(self, path: str, **kwargs: Any) -> Any:
        """自动补必填幂等头（已显式携带者原样保留）。"""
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

    async def _target_user_id(self) -> int:
        """在演示租户库造一个启用目标审批人并返回主键。"""
        from tests_support.identity import create_user_row

        async with shared_session(database_url("tenant", "demo"), read_only=False) as session:
            user = await create_user_row(
                cast("DbSession", session),
                username=self.slug("target"),
                name="目标审批人",
                status="enabled",
            )
        return int(user.id)

    async def _start_instance(self, key: str, biz: str, xml: str) -> int:
        await self._publish(key, xml)
        started = await self._post(
            _API + "/instances",
            json={"definition_key": key, "business_type": "test_bill", "business_id": biz},
            headers={"Idempotency-Key": self.slug(f"idem_{biz}")},
        )
        self.assert_no_error(started)
        return int(started.json()["data"]["id"])

    async def test_transfer_endpoint_success_and_operation_log(self) -> None:
        """转办成功：响应摘要、旧任务取消、新任务 / 节点快照 / 记录；操作日志自动留痕。"""
        target = await self._target_user_id()
        key = self.slug("tr_api")
        instance_id = await self._start_instance(key, self.slug("biz_tr_api"), _user_xml("1001"))
        async with shared_session(database_url("tenant", "demo"), read_only=False) as session, session.begin():
            pending = await WfTaskRepository(cast("DbSession", session)).list_pending_for_instance(instance_id)
            assert len(pending) == 1
            task_id = int(pending[0].id)
            old_task = pending[0]
            old_deadline = old_task.deadline
            node_id = int(old_task.node_instance_id)

        response = await self._post(
            f"{_API}/tasks/{task_id}/transfer",
            json={"target_user_id": str(target), "comment": "转办给您"},
        )
        self.assert_no_error(response)
        data = response.json()["data"]
        assert int(data["id"]) == instance_id
        assert data["status"] == "running"
        assert data["current_node_id"] == "only" and data["current_node_name"] == "唯一审批"

        async with shared_session(database_url("tenant", "demo"), read_only=False) as session, session.begin():
            old = await WfTaskRepository(cast("DbSession", session)).get(task_id)
            assert old is not None and old.status == "canceled"
            new_tasks = await WfTaskRepository(cast("DbSession", session)).list_pending_for_node(node_id)
            assert len(new_tasks) == 1
            new_task = new_tasks[0]
            assert int(new_task.assignee_id) == target
            assert int(new_task.node_instance_id) == node_id
            assert new_task.deadline == old_deadline
            node = await WfInstanceNodeRepository(cast("DbSession", session)).get(node_id)
            assert node is not None
            snapshot = [cast("ConcurrentStableDict[str, object]", item) for item in node.assignees]
            assert [int(cast("int", item.get("user_id"))) for item in snapshot] == [target]
            records = (
                (await session.execute(select(WfRecord).where(WfRecord.instance_id == instance_id))).scalars().all()
            )
            assert len(records) == 1
            assert records[0].action == "transfer"
            assert int(records[0].task_id or 0) == task_id
            assert int(records[0].target_task_id or 0) == int(new_task.id)
            assert records[0].comment == "转办给您"

        async with shared_session(shared_platform_url(), read_only=False) as session, session.begin():
            events = (await session.execute(select(SysOutbox))).scalars().all()
            match = [
                event
                for event in events
                if dict(event.payload).get("action") == "wf:approve"
                and "/tasks/" in str(dict(event.payload).get("path", ""))
                and "transfer" in str(dict(event.payload).get("path", ""))
            ]
        assert match

    async def test_transfer_endpoint_errors(self) -> None:
        """无凭证 401、路径非法 10001、无权限不适用、任务不存在 / 非审批人 / 状态 / 目标错误码。"""
        unauth = await self._post(
            f"{_API}/tasks/1/transfer",
            json={"target_user_id": "2"},
            headers={"Authorization": ""},
        )
        assert unauth.status_code == 401

        bad_path = await self._post(f"{_API}/tasks/0/transfer", json={"target_user_id": "2"})
        assert bad_path.json()["code"] == 10001

        missing = await self._post(f"{_API}/tasks/999999999/transfer", json={"target_user_id": "2"})
        assert missing.json()["code"] == 60003
        assert missing.json()["data"]["reason"] == "task_not_found"

        key = self.slug("tr_err")
        instance_id = await self._start_instance(key, self.slug("biz_tr_err"), _user_xml("1001"))
        async with shared_session(database_url("tenant", "demo"), read_only=False) as session, session.begin():
            tasks = await WfTaskRepository(cast("DbSession", session)).list_pending_for_instance(instance_id)
            task_id = int(tasks[0].id)

        target = await self._target_user_id()
        same = await self._post(f"{_API}/tasks/{task_id}/transfer", json={"target_user_id": "1001"})
        assert same.json()["code"] == 60004
        assert same.json()["data"]["reason"] == "transfer_target_invalid"

        missing_target = await self._post(f"{_API}/tasks/{task_id}/transfer", json={"target_user_id": "999999999"})
        assert missing_target.json()["code"] == 60004
        assert missing_target.json()["data"]["reason"] == "transfer_target_invalid"

        # 非当前审批人
        async with shared_session(database_url("tenant", "demo"), read_only=False) as session, session.begin():
            await WfTaskRepository(cast("DbSession", session)).update(task_id, assignee_id=int(target))
        not_owner = await self._post(f"{_API}/tasks/{task_id}/transfer", json={"target_user_id": str(target)})
        assert not_owner.json()["code"] == 60003
        assert not_owner.json()["data"]["reason"] == "task_not_owner"

        # 还回 1001 后成功转办，再对旧任务转办 → 状态不允许
        async with shared_session(database_url("tenant", "demo"), read_only=False) as session, session.begin():
            await WfTaskRepository(cast("DbSession", session)).update(task_id, assignee_id=1001)
        ok = await self._post(f"{_API}/tasks/{task_id}/transfer", json={"target_user_id": str(target)})
        self.assert_no_error(ok)
        again = await self._post(f"{_API}/tasks/{task_id}/transfer", json={"target_user_id": str(target)})
        assert again.json()["code"] == 60004
        assert again.json()["data"]["reason"] == "state_not_allowed"

    async def test_transfer_target_already_assigned(self) -> None:
        """目标用户在该节点已有待办：60004 transfer_target_already_assigned。"""
        target = await self._target_user_id()
        key = self.slug("tr_already")
        instance_id = await self._start_instance(
            key,
            self.slug("biz_tr_already"),
            _user_xml(f"1001,{target}"),
        )
        async with shared_session(database_url("tenant", "demo"), read_only=False) as session, session.begin():
            tasks = await WfTaskRepository(cast("DbSession", session)).list_pending_for_instance(instance_id)
            operator_task = next(task for task in tasks if int(task.assignee_id) == 1001)
            task_id = int(operator_task.id)
        response = await self._post(f"{_API}/tasks/{task_id}/transfer", json={"target_user_id": str(target)})
        assert response.json()["code"] == 60004
        assert response.json()["data"]["reason"] == "transfer_target_already_assigned"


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


class TestTaskApiUnit(ServiceUnitCase):
    """转办路由权限码绑定、拒绝响应与缺失实例分支。"""

    async def test_route_permission_codes(self) -> None:
        """任务路由绑定审批与转办两条路径且携带 `wf:approve` 权限码。"""
        routes = [route for route in task_api.router.routes if isinstance(route, APIRoute)]
        assert [(route.path, sorted(route.methods or ())) for route in routes] == [
            ("/wf/tasks/{task_id}/approve", ["POST"]),
            ("/wf/tasks/{task_id}/transfer", ["POST"]),
        ]
        assert _route_permission_codes(routes[0]) == ConcurrentStableSet({"wf:approve"})
        assert _route_permission_codes(routes[1]) == ConcurrentStableSet({"wf:approve"})

    async def test_denied_permission_raises_30001(self) -> None:
        """权限拒绝时抛业务异常 30001 / 403。"""
        import bms_core.permission.base as permission_base

        dependency = None
        for route in task_api.router.routes:
            if not isinstance(route, APIRoute):
                continue
            for dep in route.dependencies:
                fn = getattr(dep, "dependency", None)
                closure = getattr(fn, "__closure__", None)
                if closure is not None and any(
                    isinstance(cell.cell_contents, str) and cell.cell_contents == "wf:approve" for cell in closure
                ):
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

    async def test_transfer_api_missing_instance_raises_60003(self) -> None:
        """转办成功但摘要读取不到实例时映射 60003（instance_not_found）。"""

        class _Engine:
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

        async def missing_get(_repo: object, _instance_id: int) -> object:
            return None

        self.monkeypatch.setattr(WfInstanceRepository, "get", missing_get)
        from bms_core.core.context import reset_current_user_id, set_current_user_id

        token = set_current_user_id(self.user_id())
        try:
            with pytest.raises(WorkflowTaskNotFoundError) as caught:
                await task_api.transfer_task(
                    engine=cast("Any", _Engine()),
                    uow=cast("Any", _FakeUow()),
                    task_id=1,
                    req=TaskTransferRequest(target_user_id=2, comment="x"),
                    idempotency_key="idem-transfer-missing",
                )
        finally:
            reset_current_user_id(token)
        assert caught.value.code == 60003
        assert cast("dict[str, object]", caught.value.data).get("reason") == "instance_not_found"

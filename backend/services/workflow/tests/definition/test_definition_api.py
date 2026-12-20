"""流程定义管理接口契约、权限与响应（Kiwi 3570）。

覆盖：
- 端点生命周期：列表 / 保存草稿 / 发布 / 详情（缺省最大版本与指定历史版本）/ 历史版本只读 /
  下架 / 删除（含删除保护 60007）与统一响应结构；
- 契约校验：统一 `{code, message, data}`、分页结构、雪花 ID 字符串、业务码 60001 / 60006 / 60010、
  参数错误 10001；
- 认证与权限：未登录 401；路由权限码绑定 `wf:query` / `wf:define` 及权限拒绝 403 + 30001。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi.routing import APIRoute
from sqlalchemy import select

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableSet
from bms_core.core.exceptions import PermissionError as BizPermissionError
from bms_core.db.session import DbSession
from bms_core.models.base import utc_now
from bms_core.models.outbox import SysOutbox
from bms_core.permission.base import BasePermissionChecker
from bms_workflow.domains.workflow.api.process import router as process_router
from bms_workflow.domains.workflow.repositories.instance import WfInstanceRepository
from tests_support.service_cases import ServiceUnitCase, WorkflowCase
from tests_support.shared_access import shared_platform_url, shared_session, shared_tenant_url

pytestmark = pytest.mark.kiwi_id(3570)

_API = "/api/v1/wf/processes"
_BPMN_HEAD = (
    '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:bms="http://bms.local/schema/bpmn" '
    'id="D1" targetNamespace="http://bms.local/bpmn">'
)
_BMS_USER_TASK_ATTRS = ' bms:assigneeSource="subject-chain" bms:assigneeValue="dept-manager" bms:multiRule="any"'


def _seq_xml(name: str = "接口审批流程") -> str:
    """顺序两用户任务流程 XML。"""
    return (
        _BPMN_HEAD + f'<bpmn:process id="p_api_seq" name="{name}" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        f'<bpmn:userTask id="first" name="第一步"{_BMS_USER_TASK_ATTRS}/>'
        f'<bpmn:userTask id="second" name="第二步"{_BMS_USER_TASK_ATTRS}/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="first"/>'
        '<bpmn:sequenceFlow id="f2" sourceRef="first" targetRef="second"/>'
        '<bpmn:sequenceFlow id="f3" sourceRef="second" targetRef="end"/>'
        "</bpmn:process></bpmn:definitions>"
    )


def _other_xml(name: str = "接口审批二版") -> str:
    """另一份顺序流程 XML。"""
    return (
        _BPMN_HEAD + f'<bpmn:process id="p_api_other" name="{name}" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        f'<bpmn:userTask id="only" name="财务审批"{_BMS_USER_TASK_ATTRS}/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="g1" sourceRef="start" targetRef="only"/>'
        '<bpmn:sequenceFlow id="g2" sourceRef="only" targetRef="end"/>'
        "</bpmn:process></bpmn:definitions>"
    )


class TestProcessDefinitionApi(WorkflowCase):
    """流程定义管理 HTTP 用例（系统宿主真实服务）。"""

    async def test_lifecycle_endpoints(self) -> None:
        """保存 → 发布 → 查询 → 下架 → 删除 → 删除幂等全链路响应契约。"""
        key = self.slug("life")
        saved_response = await self.http.post(
            _API,
            json={"definition_key": key, "bpmn_xml": _seq_xml("接口流程")},
        )
        self.assert_no_error(saved_response)
        saved = saved_response.json()["data"]
        assert isinstance(saved["id"], str)
        assert saved["definition_key"] == key
        assert saved["definition_version"] == 1
        assert saved["status"] == "draft"
        assert saved["name"] == "接口流程"
        assert saved["remark"] is None
        assert saved["published_at"] is None
        assert saved["offline_at"] is None
        assert "bpmn_xml" in saved

        listed = await self.http.get(_API, params={"definition_key": key})
        self.assert_no_error(listed)
        page = listed.json()["data"]
        assert page["total"] == 1
        assert page["page"] == 1 and page["size"] == 20
        item = page["list"][0]
        assert item["id"] == saved["id"]
        assert "bpmn_xml" not in item

        detail = await self.http.get(f"{_API}/{key}")
        self.assert_no_error(detail)
        assert detail.json()["data"]["bpmn_xml"] == _seq_xml("接口流程")

        history_detail = await self.http.get(f"{_API}/{key}", params={"definition_version": 1})
        self.assert_no_error(history_detail)
        assert history_detail.json()["data"]["id"] == saved["id"]

        versions = await self.http.get(f"{_API}/{key}/versions")
        self.assert_no_error(versions)
        assert [entry["definition_version"] for entry in versions.json()["data"]] == [1]

        deployed = await self.http.post(f"{_API}/{key}/deploy")
        self.assert_no_error(deployed)
        published = deployed.json()["data"]
        assert published["id"] == saved["id"]
        assert published["status"] == "published"
        assert published["published_at"] is not None

        published_list = await self.http.get(_API, params={"definition_key": key, "status": "published"})
        self.assert_no_error(published_list)
        assert published_list.json()["data"]["total"] == 1

        offline = await self.http.post(f"{_API}/{key}/versions/1/offline")
        self.assert_no_error(offline)
        offlined = offline.json()["data"]
        assert offlined["status"] == "offline"
        assert offlined["offline_at"] is not None
        offlined_at = offlined["offline_at"]

        offline_again = await self.http.post(f"{_API}/{key}/versions/1/offline")
        self.assert_no_error(offline_again)
        assert offline_again.json()["data"]["offline_at"] == offlined_at

        deleted = await self.http.delete(f"{_API}/{key}/versions/1")
        self.assert_no_error(deleted)
        assert deleted.json()["data"] is None

        deleted_again = await self.http.delete(f"{_API}/{key}/versions/1")
        self.assert_no_error(deleted_again)
        assert deleted_again.json()["data"] is None

        gone = await self.http.get(f"{_API}/{key}")
        self._assert_error(gone, 60001)
        gone_versions = await self.http.get(f"{_API}/{key}/versions")
        self._assert_error(gone_versions, 60001)
        missing_delete = await self.http.delete(f"{_API}/{self.slug('missing')}/versions/1")
        self._assert_error(missing_delete, 60001)
        missing_deploy = await self.http.post(f"{_API}/{self.slug('missing2')}/deploy")
        self._assert_error(missing_deploy, 60001)

    async def test_new_version_history_and_list_sorting(self) -> None:
        """保存新草稿产生 version+1；历史按版本倒序只读；列表筛选与排序可用。"""
        key = self.slug("vers")
        await self.http.post(_API, json={"definition_key": key, "bpmn_xml": _seq_xml("第一版")})
        await self.http.post(f"{_API}/{key}/deploy")
        second_response = await self.http.post(
            _API,
            json={"definition_key": key, "bpmn_xml": _other_xml("第二版"), "name": "二版流程", "remark": "说明"},
        )
        self.assert_no_error(second_response)
        second = second_response.json()["data"]
        assert second["definition_version"] == 2
        assert second["status"] == "draft"
        assert second["name"] == "二版流程"

        default_detail = await self.http.get(f"{_API}/{key}")
        self.assert_no_error(default_detail)
        assert default_detail.json()["data"]["definition_version"] == 2
        old_detail = await self.http.get(f"{_API}/{key}", params={"definition_version": 1})
        self.assert_no_error(old_detail)
        assert old_detail.json()["data"]["name"] == "第一版"
        assert old_detail.json()["data"]["status"] == "published"

        history = await self.http.get(f"{_API}/{key}/versions")
        self.assert_no_error(history)
        assert [entry["definition_version"] for entry in history.json()["data"]] == [2, 1]

        drafts = await self.http.get(_API, params={"definition_key": key, "status": "draft"})
        self.assert_no_error(drafts)
        assert drafts.json()["data"]["total"] == 1
        sorted_asc = await self.http.get(
            _API,
            params={
                "definition_key": key,
                "order_by": "definition_version",
                "order": "asc",
                "page": 1,
                "size": 1,
            },
        )
        self.assert_no_error(sorted_asc)
        assert sorted_asc.json()["data"]["list"][0]["definition_version"] == 1

    async def test_validation_and_state_errors(self) -> None:
        """非法参数 10001；非法 XML 60006；下架草稿 / 无草稿发布 60010。"""
        bad_key_response = await self.http.post(
            _API,
            json={"definition_key": "Bad-Key", "bpmn_xml": _seq_xml()},
        )
        self._assert_error(bad_key_response, 10001)

        key = self.slug("invalid")
        bad_xml = await self.http.post(_API, json={"definition_key": key, "bpmn_xml": "<not-bpmn"})
        self._assert_error(bad_xml, 60006)
        empty_xml = await self.http.post(_API, json={"definition_key": key, "bpmn_xml": "   "})
        self._assert_error(empty_xml, 60006)

        bad_status = await self.http.get(_API, params={"status": "unknown"})
        self._assert_error(bad_status, 10001)
        bad_version = await self.http.get(f"{_API}/{key}", params={"definition_version": 0})
        self._assert_error(bad_version, 10001)

        saved = await self.http.post(_API, json={"definition_key": key, "bpmn_xml": _seq_xml("状态流程")})
        self.assert_no_error(saved)
        offline_draft = await self.http.post(f"{_API}/{key}/versions/1/offline")
        self._assert_error(offline_draft, 60010)

        await self.http.post(f"{_API}/{key}/deploy")
        await self.http.post(f"{_API}/{key}/versions/1/offline")
        no_draft_deploy = await self.http.post(f"{_API}/{key}/deploy")
        self._assert_error(no_draft_deploy, 60010)

    async def test_delete_referenced_and_outbox_event(self) -> None:
        """发布写发件箱事件；被实例引用的定义删除返回 60007。"""
        key = self.slug("ref")
        saved_response = await self.http.post(
            _API,
            json={"definition_key": key, "bpmn_xml": _seq_xml("引用保护流程")},
        )
        self.assert_no_error(saved_response)
        saved_id = int(saved_response.json()["data"]["id"])
        deployed = await self.http.post(f"{_API}/{key}/deploy")
        self.assert_no_error(deployed)

        async with shared_session(shared_tenant_url(), read_only=False) as session, session.begin():
            events = (await session.execute(select(SysOutbox).where(SysOutbox.aggregate_key == key))).scalars().all()
            assert len(events) == 1
            assert events[0].event_type == "wf.process.deployed"
            assert dict(events[0].payload) == {"definition_key": key, "version": "1"}

            now = utc_now()
            await WfInstanceRepository(cast("DbSession", session)).create(
                process_id=saved_id,
                definition_key=key,
                definition_version=1,
                business_type="test_bill",
                business_id=self.slug("biz"),
                initiator_id=self.user_id(),
                initiator_name="",
                current_node_id="",
                current_node_name="",
                status="running",
                snapshot_version=1,
                engine_snapshot=ConcurrentStableDict[str, object](),
                abnormal_reason=None,
                idempotency_key=self.slug("idem"),
                started_at=now,
                ended_at=None,
            )

        blocked = await self.http.delete(f"{_API}/{key}/versions/1")
        body = self._assert_error(blocked, 60007)
        assert body["data"]["reason"] == "referenced"
        assert body["data"]["process_id"] == str(saved_id)

    async def test_operation_and_field_audit_hooks(self) -> None:
        """写接口自动落操作日志事件（wf:define），ORM 字段变更落字段级审计事件。"""
        key = self.slug("audit")
        saved_response = await self.http.post(
            _API,
            json={"definition_key": key, "bpmn_xml": _seq_xml("审计流程")},
        )
        self.assert_no_error(saved_response)
        saved_id = saved_response.json()["data"]["id"]
        deployed = await self.http.post(f"{_API}/{key}/deploy")
        self.assert_no_error(deployed)

        async with shared_session(shared_tenant_url(), read_only=False) as session, session.begin():
            field_events = (
                (
                    await session.execute(
                        select(SysOutbox)
                        .where(SysOutbox.event_type == "sys.data.changed")
                        .order_by(SysOutbox.id.desc())
                        .limit(500)
                    )
                )
                .scalars()
                .all()
            )
            field_match = [
                event
                for event in field_events
                if dict(event.payload).get("table") == "wf_process" and dict(event.payload).get("model_id") == saved_id
            ]
            assert field_match
            assert {dict(event.payload).get("field") for event in field_match} >= {
                "status",
                "published_at",
            }

        async with shared_session(shared_platform_url(), read_only=False) as session, session.begin():
            operation_events = (
                (
                    await session.execute(
                        select(SysOutbox)
                        .where(SysOutbox.event_type == "sys.operation.logged")
                        .order_by(SysOutbox.id.desc())
                        .limit(100)
                    )
                )
                .scalars()
                .all()
            )
            operation_match = [
                event
                for event in operation_events
                if dict(event.payload).get("path") == "/wf/processes"
                and dict(event.payload).get("action") == "wf:define"
                and dict(event.payload).get("method") == "POST"
                and key in str(dict(event.payload).get("params", ""))
            ]
            assert operation_match

    async def test_authentication_required(self) -> None:
        """无凭证访问列表 / 保存 / 删除接口返回 401。"""
        key = self.slug("auth")
        headers = {"Authorization": ""}
        list_response = await self.http.get(_API, headers=headers)
        save_response = await self.http.post(
            _API,
            json={"definition_key": key, "bpmn_xml": _seq_xml()},
            headers=headers,
        )
        delete_response = await self.http.delete(f"{_API}/{key}/versions/1", headers=headers)

        assert list_response.status_code == 401
        assert save_response.status_code == 401
        assert delete_response.status_code == 401

    def _assert_error(self, response: Any, code: int) -> Any:
        """断言业务失败 HTTP 200 + 错误码。"""
        assert response.status_code == 200
        body = response.json()
        assert body["code"] == code
        assert body["message"] != "ok"
        return body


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


def _route_permission_codes(route: APIRoute) -> ConcurrentStableSet[str]:
    """递归取路由依赖中 `require_permission` 闭包的权限码（wf:*）。"""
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


class TestPermissionWiring(ServiceUnitCase):
    """权限码绑定与拒绝响应（依赖基座 `require_permission`）。"""

    async def test_routes_carry_expected_permission_codes(self) -> None:
        """读接口挂 wf:query、写接口挂 wf:define。"""
        expected = {
            ("GET", "/wf/processes"): "wf:query",
            ("POST", "/wf/processes"): "wf:define",
            ("POST", "/wf/processes/{definition_key}/deploy"): "wf:define",
            ("GET", "/wf/processes/{definition_key}"): "wf:query",
            ("GET", "/wf/processes/{definition_key}/versions"): "wf:query",
            ("POST", "/wf/processes/{definition_key}/versions/{definition_version}/offline"): "wf:define",
            ("DELETE", "/wf/processes/{definition_key}/versions/{definition_version}"): "wf:define",
        }
        actual: ConcurrentStableDict[tuple[str, str], str] = ConcurrentStableDict()
        for route in process_router.routes:
            assert isinstance(route, APIRoute)
            assert route.methods is not None
            codes = _route_permission_codes(route)
            for method in route.methods:
                actual.set((method, route.path), next(iter(codes)) if codes else "")

        assert dict(actual) == expected

    async def test_denied_permission_raises_30001(self) -> None:
        """权限校验拒绝时抛业务异常 30001 / 403。"""
        import bms_core.permission.base as permission_base

        dependency = None
        for route in process_router.routes:
            if not isinstance(route, APIRoute):
                continue
            if route.path != "/wf/processes":
                continue
            for dep in route.dependencies:
                fn = getattr(dep, "dependency", None)
                closure = getattr(fn, "__closure__", None)
                if closure is None:
                    continue
                found = False
                for cell in closure:
                    value = cell.cell_contents
                    if isinstance(value, str) and value == "wf:query":
                        found = True
                        break
                if found:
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

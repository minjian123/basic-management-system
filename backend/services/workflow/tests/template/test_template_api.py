"""业务流程模板登记与导入接口契约测试（Kiwi 3573）。

覆盖：内部导入服务身份鉴权（无令牌 / 用户令牌 / 网关票据 / 空主体 / 正常服务身份）、
导入成功 / 幂等跳过 / 非法 XML 60006、管理端列表 / 详情查询与权限码绑定、
参数非法 10001、详情不存在 60001。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi.routing import APIRoute

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableSet
from bms_core.core.exceptions import PermissionError as BizPermissionError
from bms_core.permission.base import BasePermissionChecker
from bms_workflow.domains.workflow.api.template import router as template_router
from tests_support.service_cases import ServiceUnitCase, WorkflowCase
from tests_support.service_token import service_http

pytestmark = pytest.mark.kiwi_id(3573)

_IMPORT = "/api/v1/wf/internal/process-templates/import"
_LIST = "/api/v1/wf/process-templates"
_HEAD = (
    '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:bms="http://bms.local/schema/bpmn" '
    'id="D1" targetNamespace="http://bms.local/bpmn">'
)
_TASK_ATTRS = ' bms:assigneeSource="subject-chain" bms:assigneeValue="dept-manager" bms:multiRule="any"'


def _valid_xml(name: str = "通用样例流程") -> str:
    """通用无业务含义样例流程 XML（合法顺序流四段）。"""
    return (
        _HEAD + f'<bpmn:process id="p_api_sample" name="{name}" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        f'<bpmn:userTask id="first" name="步骤一"{_TASK_ATTRS}/>'
        f'<bpmn:userTask id="second" name="步骤二"{_TASK_ATTRS}/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="first"/>'
        '<bpmn:sequenceFlow id="f2" sourceRef="first" targetRef="second"/>'
        '<bpmn:sequenceFlow id="f3" sourceRef="second" targetRef="end"/>'
        "</bpmn:process></bpmn:definitions>"
    )


class TestTemplateApi(WorkflowCase):
    """模板导入与查询 HTTP 用例（系统宿主真实服务）。"""

    async def test_import_query_skip_failure_and_errors(self) -> None:
        """服务身份导入发布 → 幂等跳过 → 查询筛选 / 详情 → 失败 60006 / 参数 10001。"""
        provider = "biz"
        key = self.slug("tpl")
        payload = {
            "template_key": key,
            "template_version": "1.0.0",
            "bpmn_xml": _valid_xml("接口样例"),
        }
        async with service_http("workflow", provider, domains=("workflow",)) as client:
            first = await client.post(_IMPORT, json=payload)
            self.assert_no_error(first)
            data = first.json()["data"]
            assert data["outcome"] == "imported"
            assert isinstance(data["id"], str)
            assert data["product_key"] == provider
            assert data["template_key"] == key
            assert data["template_version"] == "1.0.0"
            assert data["definition_key"] == key
            assert data["name"] == "接口样例"
            assert data["import_status"] == "imported"
            assert data["imported_version"] == 1
            assert isinstance(data["process_id"], str)
            assert len(data["content_hash"]) == 64
            record_id = data["id"]

            again = await client.post(_IMPORT, json=payload)
            self.assert_no_error(again)
            assert again.json()["data"]["outcome"] == "skipped"
            assert again.json()["data"]["id"] == record_id

            bad_version = await client.post(
                _IMPORT,
                json={"template_key": key, "template_version": "_bad", "bpmn_xml": _valid_xml()},
            )
            assert bad_version.json()["code"] == 10001
            missing_field = await client.post(_IMPORT, json={"template_key": key})
            assert missing_field.json()["code"] == 10001

            bad_xml_key = self.slug("badxml")
            failed = await client.post(
                _IMPORT,
                json={"template_key": bad_xml_key, "template_version": "1.0.0", "bpmn_xml": "<not-bpmn"},
            )
            failed_body = failed.json()
            assert failed_body["code"] == 60006
            assert failed_body["data"]["import_status"] == "failed"
            assert failed_body["data"]["template_key"] == bad_xml_key
            assert failed_body["data"]["errors"]
            conflict = await client.post(
                _IMPORT,
                json={
                    "template_key": key,
                    "template_version": "1.0.0",
                    "bpmn_xml": _valid_xml("接口改版"),
                },
            )
            assert conflict.json()["code"] == 60010
            assert conflict.json()["data"]["reason"] == "template_hash_conflict"

        listed = await self.http.get(
            _LIST,
            params={
                "product_key": provider,
                "template_key": key,
                "definition_key": key,
                "template_version": "1.0.0",
                "import_status": "imported",
                "page": 1,
                "size": 10,
                "order_by": "id",
                "order": "asc",
            },
        )
        self.assert_no_error(listed)
        page = listed.json()["data"]
        assert page["total"] == 1
        assert page["list"][0]["id"] == record_id
        assert page["list"][0]["content_hash"] == data["content_hash"]

        detail = await self.http.get(f"{_LIST}/{record_id}")
        self.assert_no_error(detail)
        assert detail.json()["data"]["id"] == record_id
        assert detail.json()["data"]["definition_key"] == key

        failed_list = await self.http.get(
            _LIST, params={"product_key": provider, "template_key": bad_xml_key, "import_status": "failed"}
        )
        self.assert_no_error(failed_list)
        assert failed_list.json()["data"]["total"] == 1
        assert failed_list.json()["data"]["list"][0]["error_message"]

        missing_detail = await self.http.get(f"{_LIST}/999999999")
        body = missing_detail.json()
        assert body["code"] == 60001
        assert body["data"]["reason"] == "template_not_found"

        bad_status = await self.http.get(_LIST, params={"import_status": "unknown"})
        assert bad_status.json()["code"] == 10001
        bad_id = await self.http.get(f"{_LIST}/0")
        assert bad_id.json()["code"] == 10001
        bad_query = await self.http.get(_LIST, params={"template_version": "_bad"})
        assert bad_query.json()["code"] == 10001

    async def test_service_identity_rejections(self) -> None:
        """内部导入拒绝无令牌 / 用户令牌 / 网关代发票据 / 空服务主体。"""
        key = self.slug("auth")
        payload = {"template_key": key, "template_version": "1.0.0", "bpmn_xml": _valid_xml()}
        no_token = await self.http.post(_IMPORT, json=payload, headers={"Authorization": ""})
        assert no_token.status_code == 401

        user_token = await self.http.post(_IMPORT, json=payload)
        assert user_token.status_code == 401

        async with service_http("workflow", "gateway") as gateway_client:
            gateway_resp = await gateway_client.post(_IMPORT, json=payload)
        assert gateway_resp.status_code == 403
        assert gateway_resp.json()["code"] == 30001

        async with service_http("workflow", "") as empty_client:
            empty_resp = await empty_client.post(_IMPORT, json=payload)
        assert empty_resp.status_code == 401
        assert empty_resp.json()["code"] == 20001

    async def test_management_endpoints_require_auth(self) -> None:
        """管理端列表 / 详情接口无凭证返回 401。"""
        headers = {"Authorization": ""}
        listed = await self.http.get(_LIST, headers=headers)
        detail = await self.http.get(f"{_LIST}/1", headers=headers)
        assert listed.status_code == 401
        assert detail.status_code == 401


class _DenyChecker(BasePermissionChecker):
    """权限拒绝检查器替身。"""

    auto_register = False

    def check(self, code: str) -> bool:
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


class TestTemplatePermissionWiring(ServiceUnitCase):
    """权限码绑定与拒绝响应（基座 `require_permission`）。"""

    async def test_routes_carry_expected_permission_codes(self) -> None:
        """管理端读接口挂 wf:query；内部导入路由不挂权限码（走服务身份）。"""
        expected = {
            ("GET", "/wf/process-templates"): "wf:query",
            ("GET", "/wf/process-templates/{template_id}"): "wf:query",
        }
        actual: ConcurrentStableDict[tuple[str, str], str] = ConcurrentStableDict()
        for route in template_router.routes:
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
        for route in template_router.routes:
            if not isinstance(route, APIRoute) or route.path != "/wf/process-templates":
                continue
            for dep in route.dependencies:
                fn = getattr(dep, "dependency", None)
                closure = getattr(fn, "__closure__", None)
                if closure is None:
                    continue
                if any(isinstance(cell.cell_contents, str) and cell.cell_contents == "wf:query" for cell in closure):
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

"""表达式校验接口契约、权限与同源上下文（Kiwi 3572）。

覆盖：
- `POST /api/v1/wf/expressions/validate`：condition / numeric / script 正反例、问题定位字段、`bpmn_xml`
  优先、`definition_key` / 版本回退、缺省仅内置变量；XML / 变量声明非法 60006、定义不存在 60001；
- `POST /api/v1/wf/expressions/context`：内置 / 声明（含嵌套字段）/ 表单字段变量提示、白名单函数、
  上限摘要与后端同源；
- 认证 401、权限 `wf:define` 路由绑定与拒绝 30001，统一响应结构。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi.routing import APIRoute

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.core.exceptions import PermissionError as BizPermissionError
from bms_core.permission.base import BasePermissionChecker
from bms_workflow.domains.workflow.api.expression import router as expression_router
from tests_support.service_cases import ServiceUnitCase, WorkflowCase

pytestmark = pytest.mark.kiwi_id(3572)

_VALIDATE = "/api/v1/wf/expressions/validate"
_CONTEXT = "/api/v1/wf/expressions/context"
_PROCESSES = "/api/v1/wf/processes"
_VARS = '{"amount":"number","vip":"boolean","x":"number","order":{"type":"object","fields":{"dept":"string"}}}'
_XML = (
    '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:bms="http://bms.local/schema/bpmn" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
    'id="D1" targetNamespace="http://bms.local/bpmn">'
    f'<bpmn:process id="p_api" name="表达式接口流程" isExecutable="true" bms:variables=\'{_VARS}\'>'
    '<bpmn:startEvent id="s"/>'
    '<bpmn:userTask id="u" name="审批" bms:assigneeSource="user" bms:assigneeValue="1" bms:multiRule="any" '
    'bms:formFields=\'{"amount":"readonly","amount-total":"visible"}\'/>'
    '<bpmn:endEvent id="e"/>'
    '<bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="u"/>'
    '<bpmn:sequenceFlow id="f2" sourceRef="u" targetRef="e"/>'
    "</bpmn:process></bpmn:definitions>"
)


class TestExpressionApi(WorkflowCase):
    """表达式校验 / 上下文接口（系统宿主真实服务）。"""

    async def test_validate_with_bpmn_xml(self) -> None:
        """三种 kind 正反例、问题定位、表单字段与缺省仅内置变量。"""
        ok = await self.http.post(
            _VALIDATE,
            json={
                "expression": "amount > 100 and vip and form.amount > 1",
                "kind": "condition",
                "bpmn_xml": _XML,
            },
        )
        self.assert_no_error(ok)
        data = ok.json()["data"]
        assert data == {"valid": True, "kind": "condition", "errors": []}

        bad = await self.http.post(
            _VALIDATE,
            json={"expression": "missing > 1", "kind": "condition", "bpmn_xml": _XML},
        )
        self.assert_no_error(bad)
        payload = bad.json()["data"]
        assert payload["valid"] is False and payload["kind"] == "condition"
        issue = payload["errors"][0]
        assert issue["code"] == "EXPRESSION_UNKNOWN_VARIABLE"
        assert issue["variable"] == "missing"
        assert issue["line"] == 1 and issue["column"] == 1 and issue["offset"] == 0
        assert issue["length"] == 7 and "未声明" in issue["message"]

        numeric_ok = await self.http.post(
            _VALIDATE,
            json={"expression": "amount + 1", "kind": "numeric", "bpmn_xml": _XML},
        )
        self.assert_no_error(numeric_ok)
        assert numeric_ok.json()["data"]["valid"] is True
        numeric_bad = await self.http.post(
            _VALIDATE,
            json={"expression": "vip", "kind": "numeric", "bpmn_xml": _XML},
        )
        self.assert_no_error(numeric_bad)
        assert numeric_bad.json()["data"]["errors"][0]["code"] == "EXPRESSION_TYPE_MISMATCH"

        script_ok = await self.http.post(
            _VALIDATE,
            json={"expression": "x = amount + 1", "kind": "script", "bpmn_xml": _XML},
        )
        self.assert_no_error(script_ok)
        assert script_ok.json()["data"]["valid"] is True
        script_bad = await self.http.post(
            _VALIDATE,
            json={"expression": "import os", "kind": "script", "bpmn_xml": _XML},
        )
        self.assert_no_error(script_bad)
        assert script_bad.json()["data"]["errors"][0]["code"] == "EXPRESSION_UNSAFE"

        syntax_bad = await self.http.post(
            _VALIDATE,
            json={"expression": "amount >", "kind": "condition", "bpmn_xml": _XML},
        )
        self.assert_no_error(syntax_bad)
        assert syntax_bad.json()["data"]["errors"][0]["code"] == "EXPRESSION_SYNTAX_ERROR"

        default_ok = await self.http.post(
            _VALIDATE,
            json={"expression": "business_type == 'order'", "kind": "condition"},
        )
        self.assert_no_error(default_ok)
        assert default_ok.json()["data"]["valid"] is True
        default_bad = await self.http.post(
            _VALIDATE,
            json={"expression": "amount > 1", "kind": "condition"},
        )
        self.assert_no_error(default_bad)
        assert default_bad.json()["data"]["errors"][0]["code"] == "EXPRESSION_UNKNOWN_VARIABLE"

    async def test_validate_source_errors(self) -> None:
        """XML 畸形 / DOCTYPE / 变量声明非法 / 根错误 / 无可执行流程 / 定义不存在。"""
        malformed = await self.http.post(
            _VALIDATE,
            json={"expression": "1", "kind": "numeric", "bpmn_xml": "<bad"},
        )
        body = self._assert_error(malformed, 60006)
        assert body["data"]["reason"] == "parse_error" and body["data"]["errors"][0]["code"] == "XML_INVALID"
        unsafe = await self.http.post(
            _VALIDATE,
            json={"expression": "1", "kind": "numeric", "bpmn_xml": "<!DOCTYPE x><bpmn:definitions/>"},
        )
        assert self._assert_error(unsafe, 60006)["data"]["reason"] == "parse_error"
        bad_decl = await self.http.post(
            _VALIDATE,
            json={
                "expression": "1",
                "kind": "numeric",
                "bpmn_xml": _XML.replace(
                    f"bms:variables='{_VARS}'",
                    'bms:variables=\'{"business_type":"string"}\'',
                ),
                "definition_key": self.slug("decl_key"),
                "definition_version": 1,
            },
        )
        decl_body = self._assert_error(bad_decl, 60006)
        assert decl_body["data"]["reason"] == "validation_failed"
        assert decl_body["data"]["definition_key"] == self.slug("decl_key")
        assert decl_body["data"]["definition_version"] == 1
        assert decl_body["data"]["errors"][0]["code"] == "INVALID_ATTRIBUTE_VALUE"
        assert decl_body["data"]["errors_truncated"] is False
        wrong_root = await self.http.post(
            _VALIDATE,
            json={"expression": "1", "kind": "numeric", "bpmn_xml": "<foo/>"},
        )
        assert self._assert_error(wrong_root, 60006)["data"]["reason"] == "validation_failed"
        no_exec = await self.http.post(
            _VALIDATE,
            json={
                "expression": "1",
                "kind": "numeric",
                "bpmn_xml": '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"/>',
            },
        )
        assert self._assert_error(no_exec, 60006)["data"]["errors"][0]["code"] == "NO_EXECUTABLE_PROCESS"
        missing = await self.http.post(
            _VALIDATE,
            json={"expression": "1", "kind": "numeric", "definition_key": self.slug("missing_key")},
        )
        missing_body = self._assert_error(missing, 60001)
        assert missing_body["data"]["reason"] == "definition_not_found"
        missing_version = await self.http.post(
            _VALIDATE,
            json={
                "expression": "1",
                "kind": "numeric",
                "definition_key": self.slug("missing_ver"),
                "definition_version": 2,
            },
        )
        assert self._assert_error(missing_version, 60001)["data"]["definition_version"] == 2

    async def test_context_and_definition_key_sources(self) -> None:
        """上下文目录同源输出；保存草稿后按 definition_key / 版本校验与提示。"""
        ctx = await self.http.post(_CONTEXT, json={"bpmn_xml": _XML})
        self.assert_no_error(ctx)
        data = ctx.json()["data"]
        variables = {item["name"]: item for item in data["variables"]}
        assert variables["business_type"] == {
            "name": "business_type",
            "type": "string",
            "source": "context",
            "readonly": True,
        }
        assert variables["amount"] == {"name": "amount", "type": "number", "source": "declared", "readonly": False}
        assert variables["order.dept"]["type"] == "string"
        assert variables["form.amount"]["source"] == "form" and variables["form.amount"]["readonly"] is True
        assert 'form["amount-total"]' in variables
        function_names = [item["name"] for item in data["functions"]]
        assert len(function_names) == 14 and function_names[0] == "len" and "endswith" in function_names
        assert data["functions"][0]["description"] == "返回字符 / 元素 / 键数量"
        limits = data["limits"]
        assert limits["max_expression_length"] == 2000
        assert limits["max_script_length"] == 8000
        assert limits["max_script_statements"] == 50
        assert limits["max_ast_nodes"] == 200
        assert limits["max_nesting_depth"] == 16
        assert limits["max_evaluation_steps"] == 1000
        assert limits["max_evaluation_timeout_seconds"] == 0.5
        assert limits["max_variables_json_length"] == 4000

        only_builtin = await self.http.post(_CONTEXT, json={})
        self.assert_no_error(only_builtin)
        assert len(only_builtin.json()["data"]["variables"]) == 9

        key = self.slug("expr_ctx")
        saved = await self.http.post(_PROCESSES, json={"definition_key": key, "bpmn_xml": _XML})
        self.assert_no_error(saved)
        by_key = await self.http.post(
            _VALIDATE, json={"expression": "amount > 1", "kind": "condition", "definition_key": key}
        )
        self.assert_no_error(by_key)
        assert by_key.json()["data"]["valid"] is True
        xml_first = await self.http.post(
            _VALIDATE,
            json={
                "expression": "missing > 1",
                "kind": "condition",
                "definition_key": key,
                "bpmn_xml": _XML,
            },
        )
        self.assert_no_error(xml_first)
        assert xml_first.json()["data"]["errors"][0]["code"] == "EXPRESSION_UNKNOWN_VARIABLE"
        ctx_key = await self.http.post(_CONTEXT, json={"definition_key": key, "definition_version": 1})
        self.assert_no_error(ctx_key)
        assert "amount" in {item["name"] for item in ctx_key.json()["data"]["variables"]}
        bad_version = await self.http.post(
            _VALIDATE, json={"expression": "1", "kind": "numeric", "definition_key": key, "definition_version": 9}
        )
        self._assert_error(bad_version, 60001)
        ctx_bad = await self.http.post(_CONTEXT, json={"bpmn_xml": "<bad"})
        self._assert_error(ctx_bad, 60006)

    async def test_auth_required(self) -> None:
        """未认证访问两个表达式接口返回 401。"""
        headers = {"Authorization": ""}
        for path in (_VALIDATE, _CONTEXT):
            response = await self.http.post(path, json={"expression": "1", "kind": "numeric"}, headers=headers)
            assert response.status_code == 401

    def _assert_error(self, response: Any, code: int) -> Any:
        assert response.status_code == 200
        body = response.json()
        assert body["code"] == code and body["message"] != "ok"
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


class TestExpressionPermissionWiring(ServiceUnitCase):
    """表达式路由权限码 `wf:define` 绑定与拒绝响应。"""

    async def test_routes_carry_define_permission(self) -> None:
        """两只表达式接口均绑定 wf:define。"""
        expected = {
            ("POST", "/wf/expressions/validate"): "wf:define",
            ("POST", "/wf/expressions/context"): "wf:define",
        }
        actual: ConcurrentStableDict[tuple[str, str], str] = ConcurrentStableDict()
        for route in expression_router.routes:
            assert isinstance(route, APIRoute)
            assert route.methods is not None
            codes = _route_permission_codes(route)
            for method in route.methods:
                actual.set((method, route.path), next(iter(codes)) if codes else "")
        assert dict(actual.items()) == expected

    async def test_denied_permission_raises_30001(self) -> None:
        """权限校验拒绝时抛业务异常 30001 / 403。"""
        import bms_core.permission.base as permission_base

        dependency = None
        for route in expression_router.routes:
            if not isinstance(route, APIRoute) or route.path != "/wf/expressions/validate":
                continue
            for dep in route.dependencies:
                fn = getattr(dep, "dependency", None)
                closure = getattr(fn, "__closure__", None)
                if closure is None:
                    continue
                for cell in closure:
                    value = cell.cell_contents
                    if isinstance(value, str) and value == "wf:define":
                        dependency = fn
                        break
                if dependency is not None:
                    break
        assert dependency is not None
        self.monkeypatch.setattr(permission_base, "get_permission_checker", _deny_checker)
        request = cast("Any", SimpleNamespace(scope={"state": {}}))
        with pytest.raises(BizPermissionError) as caught:
            await dependency(request)
        assert caught.value.code == 30001 and caught.value.http_status == 403


def _route_permission_codes(route: APIRoute) -> ConcurrentStableSet[str]:
    """递归取路由依赖中的 wf:* 权限码。"""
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

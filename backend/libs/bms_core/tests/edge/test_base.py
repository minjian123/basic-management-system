"""边缘信任契约与可信身份解析（Kiwi 2871）。

为什么钉住：边缘身份是「网关说什么就是什么」的唯一入口——身份头解析若把非法用户 id 当成 0、把空 scope
当成一项，越权判定就会拿到错的主体；`require_edge_identity` 是授权下沉的闸，缺身份必须 401 而不是「暂无
身份继续走下去」（那等于未认证明文放行）。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from starlette.requests import Request

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.exceptions import AuthError
from bms_core.core.plugin import DEFAULT_CONTRACT_VERSION
from bms_core.edge import base as base_module
from bms_core.edge.base import (
    BaseEdgeTrust,
    EdgeIdentity,
    EdgeTrustDecision,
    get_edge_trust,
    require_edge_identity,
)
from bms_core.edge.null import NullEdgeTrust
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2871)


def _request(*, state: ConcurrentStableDict[str, object] | None = None, settings: Settings | None = None) -> Request:
    """构造请求对象（可带请求态与配置）。

    Args:
        state: 请求态（中间件写入的 `edge_identity` 落这里）。
        settings: 应用配置（缺省取平台默认）。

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
        "state": state if state is not None else ConcurrentStableDict(),
        "app": SimpleNamespace(state=SimpleNamespace(settings=settings or Settings())),
    }
    return Request(scope)


class TestContractShape(UnitCase):
    """契约形状：能力域键与判定结果缺省。"""

    def test_capability_key(self) -> None:
        """能力域键为 `edge`，缺省实现名为 null。"""
        assert (BaseEdgeTrust.key, BaseEdgeTrust.plugin_key) == ("edge", "edge")
        assert BaseEdgeTrust.plugin_name == "null"
        assert BaseEdgeTrust.contract_version == DEFAULT_CONTRACT_VERSION

    def test_decision_defaults(self) -> None:
        """判定结果缺省不带身份与原因。"""
        decision = EdgeTrustDecision(allowed=False)

        assert (decision.allowed, decision.identity, decision.reason) == (False, None, None)


class TestIdentityFromHeaders(UnitCase):
    """身份头解析：大小写不敏感、非法值不误判。"""

    def test_full_headers_are_parsed(self) -> None:
        """六个身份头齐全时逐项落地，scope 按逗号切分并去空。"""
        identity = EdgeIdentity.from_headers(
            ConcurrentStableDict(
                {
                    "X-User-Id": "42",
                    "X-User-Subject": "sub-1",
                    "X-Tenant-Id": "1001",
                    "X-User-Scopes": "user:read, dept:write ,,",
                    "X-Service-Identity": "platform",
                    "X-Session-Id": "jti-1",
                }
            )
        )

        assert identity.user_id == 42
        assert (identity.subject, identity.tenant_code, identity.tenant_id) == ("sub-1", "1001", None)
        assert list(identity.scopes) == ["user:read", "dept:write"]
        assert (identity.service_identity, identity.session_id) == ("platform", "jti-1")

    def test_header_names_are_case_insensitive(self) -> None:
        """头名大小写不敏感（网关与代理写法不一）。"""
        identity = EdgeIdentity.from_headers(ConcurrentStableDict({"x-user-id": "7", "X-TENANT-ID": "1002"}))

        assert (identity.user_id, identity.tenant_code) == (7, "1002")

    def test_invalid_user_id_becomes_none(self) -> None:
        """非法用户 id 记空（不落成 0 或异常）。"""
        identity = EdgeIdentity.from_headers(ConcurrentStableDict({"X-User-Id": "not-a-number"}))

        assert identity.user_id is None

    def test_missing_headers_are_empty(self) -> None:
        """头全缺时各字段为空（不产生假身份）。"""
        identity = EdgeIdentity.from_headers(ConcurrentStableDict())

        assert (identity.user_id, identity.subject, identity.tenant_code) == (None, None, None)
        assert list(identity.scopes) == []
        assert (identity.service_identity, identity.session_id) == (None, None)

    def test_blank_header_values_become_none(self) -> None:
        """空串头视同缺失（避免空主体被当成一个身份）。"""
        identity = EdgeIdentity.from_headers(ConcurrentStableDict({"X-User-Subject": "", "X-Tenant-Id": ""}))

        assert (identity.subject, identity.tenant_code) == (None, None)


class TestRequireEdgeIdentity(UnitCase):
    """授权下沉：请求态有身份即返回，缺失即 401。"""

    def test_returns_identity_from_request_state(self) -> None:
        """中间件写入的身份原样取出。"""
        identity = EdgeIdentity(user_id=1, subject="sub-1")
        request = _request(state=ConcurrentStableDict({"edge_identity": identity}))

        assert require_edge_identity(request) is identity

    def test_missing_identity_raises(self) -> None:
        """请求态无身份即抛认证错误（未认证 / 网关旁路）。"""
        with pytest.raises(AuthError) as exc:
            require_edge_identity(_request())

        self.assert_error(exc.value, code=20001, message="缺少可信边缘身份")


class TestProvider(UnitCase):
    """提供者：取 `[edge].provider` 并解析。"""

    def test_reads_its_own_section(self) -> None:
        """提供者读的是边缘信任段。"""
        settings = Settings.model_validate({"edge": {"provider": "marker"}})
        recorded: ConcurrentStableList[tuple[str, str, str]] = ConcurrentStableList()
        sentinel = NullEdgeTrust()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            recorded.add((plugin_key, provider or "", expected_version or ""))
            return sentinel

        self.monkeypatch.setattr(base_module, "resolve_plugin", _resolve)

        assert get_edge_trust(_request(settings=settings)) is sentinel
        assert list(recorded) == [("edge", "marker", BaseEdgeTrust.contract_version)]

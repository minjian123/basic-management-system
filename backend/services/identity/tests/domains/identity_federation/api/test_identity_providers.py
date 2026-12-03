"""外部 IdP 配置端点（`/api/v1/idp/providers`）：CRUD / 启停 / 连通性测试。

连通性测试的两条路径都经 `ProviderRegistry` 实例化 IdP 客户端出站——端点内自己构造桥接，
装配态没有注入口，故本文件用「替换模块内 `ProviderRegistry` 符号」注入 MockTransport（零真实网络），
其余断言口径与其它管理面端点一致：脱敏、错误码分档、鉴权。
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from bms_identity.domains.identity_federation.api import identity_providers as idp_api
from tests_support.identity import (
    CAS_TEST_SERVER,
    DINGTALK_TEST_BASE,
    OIDC_TEST_ISSUER,
    WECOM_TEST_BASE,
    default_idp_config,
    install_mock_transport,
)
from tests_support.service_cases import IdentitySessionCase

# 用例直调端点私有助手（`_require_tenant_id`：缺主键判定只在端点内部）。
# pyright: reportPrivateUsage=false

pytestmark = pytest.mark.kiwi_id(3471)

_BASE = "/api/v1/idp/providers"

_ROUTES = {
    f"{OIDC_TEST_ISSUER}/.well-known/openid-configuration": (
        200,
        {
            "issuer": OIDC_TEST_ISSUER,
            "authorization_endpoint": f"{OIDC_TEST_ISSUER}/authorize",
            "token_endpoint": f"{OIDC_TEST_ISSUER}/token",
        },
    ),
    f"{CAS_TEST_SERVER}/p3/serviceValidate": (200, "<cas:serviceResponse/>"),
    f"{WECOM_TEST_BASE}/cgi-bin/gettoken": (200, {"errcode": 0, "access_token": "token", "expires_in": 7200}),
    f"{DINGTALK_TEST_BASE}/v1.0/oauth2/userAccessToken": (200, {"accessToken": "token"}),
}


class _Case(IdentitySessionCase):
    """本文件共用：请求体构造与无登录态客户端。"""

    def body(self, *, protocol: str = "oidc", suffix: str = "new", **overrides: Any) -> Any:
        """构造合法新建请求体。

        Args:
            protocol: 协议类型。
            suffix: 命名空间内后缀（成为 `idp_key`）。
            **overrides: 顶层字段覆盖。

        Returns:
            dict[str, Any]: 请求体。
        """
        values = {
            "name": f"身份源-{suffix}",
            "idp_key": self.key(suffix),
            "type": protocol,
            "icon": "icon-oidc",
            "config": dict(default_idp_config(protocol)),
            "status": "enabled",
            "sort": 1,
        }
        values.update(overrides)
        return values

    def anonymous(self) -> httpx.AsyncClient:
        """无认证头的客户端（验证 401）。

        Returns:
            httpx.AsyncClient: 不带 Authorization 的客户端。
        """
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://test", headers={"Accept-Language": "zh-CN"}
        )


class TestWrite(_Case):
    """新建 / 修改 / 启停 / 软删。"""

    async def test_create_masks_secret(self) -> None:
        """新建回显脱敏配置与「凭据已配置」标记。"""
        response = await self.http.post(_BASE, json=self.body())

        self.assert_no_error(response)
        data = response.json()["data"]
        assert data["idp_key"] == self.key("new")
        assert data["config"]["client_secret_ref"] == "env:***"
        assert data["secret_configured"] is True
        assert data["sort"] == 1

    async def test_create_duplicate_key(self) -> None:
        """标识重复 → 20065 / 409。"""
        await self.create_identity_provider(suffix="dup")

        response = await self.http.post(_BASE, json=self.body(suffix="dup"))

        self.assert_error(response, code=20065, status=409)

    async def test_create_invalid_status(self) -> None:
        """状态非法 → 20064 / 400。"""
        response = await self.http.post(_BASE, json=self.body(status="paused"))

        self.assert_error(response, code=20064, status=400)

    async def test_create_invalid_config(self) -> None:
        """配置缺必填 → 20064 / 400。"""
        response = await self.http.post(_BASE, json=self.body(config={"client_id": "c"}))

        self.assert_error(response, code=20064, status=400)

    async def test_create_invalid_idp_key_format(self) -> None:
        """标识形态非法由契约拦（10001 参数错误）。"""
        response = await self.http.post(_BASE, json=self.body(idp_key="Bad Key"))

        self.assert_error(response, code=10001)

    async def test_update_partial(self) -> None:
        """只改给出的字段（名称 + 排序）。"""
        created = await self.create_identity_provider(suffix="upd")

        response = await self.http.put(f"{_BASE}/{created.id}", json={"name": "改名后", "sort": 9})

        self.assert_no_error(response)
        data = response.json()["data"]
        assert data["name"] == "改名后"
        assert data["sort"] == 9

    async def test_update_invalid_config(self) -> None:
        """替换配置非法 → 20064 / 400。"""
        created = await self.create_identity_provider(suffix="upd-bad")

        response = await self.http.put(f"{_BASE}/{created.id}", json={"config": {"issuer": "https://idp.test"}})

        self.assert_error(response, code=20064, status=400)

    async def test_update_missing(self) -> None:
        """改不存在的行 → 20063 / 404。"""
        response = await self.http.put(f"{_BASE}/{10**12}", json={"name": "x"})

        self.assert_error(response, code=20063, status=404)

    async def test_status_toggle(self) -> None:
        """启停生效。"""
        created = await self.create_identity_provider(suffix="st")

        response = await self.http.post(f"{_BASE}/{created.id}/status", json={"status": "disabled"})

        self.assert_no_error(response)
        assert response.json()["data"]["status"] == "disabled"

    async def test_status_invalid(self) -> None:
        """状态非法 → 20064 / 400。"""
        created = await self.create_identity_provider(suffix="st-bad")

        response = await self.http.post(f"{_BASE}/{created.id}/status", json={"status": "paused"})

        self.assert_error(response, code=20064, status=400)

    async def test_delete_soft(self) -> None:
        """软删后详情 20063。"""
        created = await self.create_identity_provider(suffix="del")

        deleted = await self.http.delete(f"{_BASE}/{created.id}")
        detail = await self.http.get(f"{_BASE}/{created.id}")

        self.assert_no_error(deleted)
        assert deleted.json()["data"] == {}
        self.assert_error(detail, code=20063, status=404)

    async def test_delete_missing(self) -> None:
        """删不存在的行 → 20063。"""
        response = await self.http.delete(f"{_BASE}/{10**12}")

        self.assert_error(response, code=20063, status=404)


class TestRead(_Case):
    """列表与详情。"""

    async def test_list_filters(self) -> None:
        """状态 / 协议 / 名称三筛选组合（按命名空间收敛后计数精确）。"""
        await self.create_identity_provider(suffix="l1", protocol="oidc")
        await self.create_identity_provider(suffix="l2", protocol="cas")
        await self.create_identity_provider(suffix="l3", protocol="oidc", status="disabled")

        response = await self.http.get(
            _BASE, params={"name": self.ns.prefix, "type": "oidc", "status": "enabled", "size": 50}
        )

        self.assert_no_error(response)
        data = response.json()["data"]
        assert data["total"] == 1
        assert data["list"][0]["idp_key"] == self.key("l1")

    async def test_detail_masks_and_tolerates(self) -> None:
        """详情脱敏（密钥引用只留前缀）。"""
        created = await self.create_identity_provider(suffix="detail")

        response = await self.http.get(f"{_BASE}/{created.id}")

        self.assert_no_error(response)
        data = response.json()["data"]
        assert data["config"]["client_secret_ref"] == "env:***"
        assert data["secret_configured"] is True

    async def test_detail_missing(self) -> None:
        """不存在 → 20063 / 404。"""
        response = await self.http.get(f"{_BASE}/{10**12}")

        self.assert_error(response, code=20063, status=404)


class TestProbe(_Case):
    """连通性测试（替换模块内桥接注入 MockTransport）。"""

    async def test_draft_reachable(self) -> None:
        """草稿探测可达（不落库）。"""
        install_mock_transport(self.monkeypatch, idp_api, routes=_ROUTES)

        response = await self.http.post(
            f"{_BASE}/test",
            json={"type": "oidc", "config": dict(default_idp_config("oidc")), "idp_key": self.key("draft")},
        )

        self.assert_no_error(response)
        data = response.json()["data"]
        assert data["reachable"] is True
        assert data["protocol"] == "oidc"

    async def test_draft_probe_failure(self) -> None:
        """探测不可达 → 20066 / 502（`data` 带结果）。"""
        install_mock_transport(
            self.monkeypatch,
            idp_api,
            routes={f"{DINGTALK_TEST_BASE}/v1.0/oauth2/userAccessToken": (503, {"message": "down"})},
        )

        response = await self.http.post(
            f"{_BASE}/test",
            json={"type": "dingtalk", "config": dict(default_idp_config("dingtalk")), "idp_key": self.key("draft")},
        )

        self.assert_error(response, code=20066, status=502)
        assert response.json()["data"]["status"] == 503

    async def test_draft_invalid_config(self) -> None:
        """草稿配置非法 → 20064 / 400（不外呼）。"""
        install_mock_transport(self.monkeypatch, idp_api, routes=_ROUTES)

        response = await self.http.post(
            f"{_BASE}/test", json={"type": "oidc", "config": {"issuer": "https://idp.test"}}
        )

        self.assert_error(response, code=20064, status=400)

    async def test_saved_reachable(self) -> None:
        """已存行探测可达。"""
        install_mock_transport(self.monkeypatch, idp_api, routes=_ROUTES)
        created = await self.create_identity_provider(suffix="saved")

        response = await self.http.get(f"{_BASE}/{created.id}/test")

        self.assert_no_error(response)
        assert response.json()["data"]["reachable"] is True

    async def test_saved_missing(self) -> None:
        """已存行不存在 → 20063 / 404。"""
        install_mock_transport(self.monkeypatch, idp_api, routes=_ROUTES)

        response = await self.http.get(f"{_BASE}/{10**12}/test")

        self.assert_error(response, code=20063, status=404)

    async def test_saved_probe_failure(self) -> None:
        """已存行探测失败 → 20066 / 502。"""
        install_mock_transport(
            self.monkeypatch,
            idp_api,
            routes={f"{WECOM_TEST_BASE}/cgi-bin/gettoken": (200, {"errcode": 40001})},
        )
        created = await self.create_identity_provider(suffix="bad-creds", protocol="wecom")

        response = await self.http.get(f"{_BASE}/{created.id}/test")

        self.assert_error(response, code=20066, status=502)


class TestAuth(_Case):
    """鉴权。"""

    async def test_unauthorized_without_token(self) -> None:
        """无登录态 → 401。"""
        async with self.anonymous() as client:
            response = await client.get(_BASE)

        assert response.status_code == 401


class TestDefensive(_Case):
    """缺租户主键的防御分支。"""

    async def test_tenant_without_id_is_unauthorized(self) -> None:
        """租户缺主键 → 20001（限流键租户位拿不到）。"""
        from bms_core.db.keys import build_tenant_db_key
        from bms_core.db.tenant import TenantContext
        from bms_identity.domains.identity_federation.api import identity_providers as idp_api

        context = TenantContext(code="demo", db_key=build_tenant_db_key("demo"), name="演示租户")

        with pytest.raises(Exception) as exc:
            idp_api._require_tenant_id(context)

        self.assert_error(exc.value, code=20001)

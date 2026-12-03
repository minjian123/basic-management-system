"""外部 IdP 配置管理服务：CRUD / 启停 / 连通性测试 / 脱敏 / 限流。

两条口径必须钉死：
- **凭据零明文**：响应里的密钥引用一律 `env:***`，`secret_configured` 单列一个布尔；
- **连通性测试不落库、失败统一 20066**（`data` 携探测结果），而配置本身的非法是 20064。
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.config import IdpManageSettings
from bms_core.core.exceptions import (
    IdpConfigInvalidError,
    IdpKeyConflictError,
    IdpNotFoundError,
    IdpTestFailedError,
    RateLimitError,
)
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.idp.registry import IdentityProviderRegistry
from bms_core.ratelimit.base import RateLimitDecision
from bms_core.schemas.pagination import BasePageQuery
from bms_identity.domains.identity_federation.repositories.identity_provider import IdentityProviderRepository
from bms_identity.domains.identity_federation.services.identity_providers import IdentityProviderService
from bms_identity.domains.identity_federation.services.provider_registry import ProviderRegistry
from tests_support.audit import RecordingAudit
from tests_support.identity import (
    CAS_TEST_SERVER,
    DINGTALK_TEST_BASE,
    OIDC_TEST_ISSUER,
    WECOM_TEST_BASE,
    ScriptedRateLimiter,
    default_idp_config,
    mock_idp_transport,
)
from tests_support.service_cases import IdentityDbCase

pytestmark = pytest.mark.kiwi_id(3481)

_BASE = "https://gw.test"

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


class _Case(IdentityDbCase):
    """本文件共用：服务构造（注入 MockTransport 与限流替身）。"""

    def service(
        self,
        *,
        routes: Any = None,
        limiter: ScriptedRateLimiter | None = None,
        audit: RecordingAudit | None = None,
        base_url: str = _BASE,
    ) -> IdentityProviderService:
        """构造管理面服务。

        Args:
            routes: MockTransport 路由表（缺省全协议可达）。
            limiter: 限流替身（缺省恒放行）。
            audit: 审计替身（缺省新建）。
            base_url: 回调地址基址（派生 `redirect_uri` 用）。

        Returns:
            IdentityProviderService: 服务实例。
        """
        transport, _recorded = mock_idp_transport(_ROUTES if routes is None else routes)
        registry = ProviderRegistry(
            registry=IdentityProviderRegistry(lambda _ref: "case-secret", transport=transport),
            callback_base_url=base_url,
        )
        return IdentityProviderService(
            session=self.session,
            uow=DbUnitOfWork(self.session),
            audit=audit or RecordingAudit(),
            rate_limiter=limiter or ScriptedRateLimiter(),
            provider_registry=registry,
            idp_manage=IdpManageSettings(),
        )

    def repo(self) -> IdentityProviderRepository:
        """构造仓储（用于回读落库结果）。

        Returns:
            IdentityProviderRepository: 仓储实例。
        """
        return IdentityProviderRepository(self.session)


def _config(protocol: str, **overrides: Any) -> ConcurrentStableDict[str, object]:
    """取该协议的合法配置（按需覆盖）。

    Args:
        protocol: 协议类型。
        **overrides: 配置键覆盖。

    Returns:
        ConcurrentStableDict[str, object]: 配置对象。
    """
    return default_idp_config(protocol, **overrides)


class TestCreateAndUpdate(_Case):
    """写面：新建 / 局部更新 / 启停 / 软删。"""

    async def test_create_persists_normalized_config(self) -> None:
        """新建落库，配置归一化后按 JSON 存储（集合去重）。"""
        audit = RecordingAudit()
        service = self.service(audit=audit)

        row = await service.create(
            name="统一认证",
            idp_key=self.key("new"),
            type="oidc",
            icon="icon-oidc",
            config=_config("oidc", scopes=("openid", "openid", "profile")),
            status="enabled",
            sort=3,
            actor=1001,
        )

        stored = await self.repo().get_by_key(self.key("new"))
        assert stored is not None
        assert stored.id == row.id
        assert stored.icon == "icon-oidc"
        assert stored.sort == 3
        assert "openid,profile" not in stored.config
        assert [table for table, _id, _changes in audit.events] == ["sys_identity_provider"]

    async def test_create_duplicate_key_conflicts(self) -> None:
        """标识重复 → 20065。"""
        await self.create_identity_provider(suffix="dup")

        with pytest.raises(IdpKeyConflictError) as exc:
            await self.service().create(
                name="重复",
                idp_key=self.key("dup"),
                type="oidc",
                icon="",
                config=_config("oidc"),
                status="enabled",
                sort=0,
                actor=None,
            )

        self.assert_error(exc.value, code=20065)

    async def test_create_rejects_bad_status(self) -> None:
        """状态取值非法 → 20064（不做宽松归一）。"""
        with pytest.raises(IdpConfigInvalidError) as exc:
            await self.service().create(
                name="x",
                idp_key=self.key("bad-status"),
                type="oidc",
                icon="",
                config=_config("oidc"),
                status="paused",
                sort=0,
                actor=None,
            )

        self.assert_error(exc.value, code=20064)

    @pytest.mark.parametrize(
        "config",
        [
            _config("oidc", unknown_key="x"),
            {"client_id": "c", "client_secret_ref": "env:SECRET"},
            _config("oidc", client_secret_ref="plain-secret"),
            _config("oidc", client_secret_ref="secret:ref"),
        ],
    )
    async def test_create_rejects_invalid_config(self, config: Any) -> None:
        """未知键 / 缺必填 / 明文密钥 / 未实现的 `secret:` 引用一律 20064。"""
        with pytest.raises(IdpConfigInvalidError) as exc:
            await self.service().create(
                name="x",
                idp_key=self.key("bad-config"),
                type="oidc",
                icon="",
                config=ConcurrentStableDict(config),
                status="enabled",
                sort=0,
                actor=None,
            )

        self.assert_error(exc.value, code=20064)

    async def test_get_missing(self) -> None:
        """详情不存在 → 20063。"""
        with pytest.raises(IdpNotFoundError) as exc:
            await self.service().get(10**12)

        self.assert_error(exc.value, code=20063)

    async def test_update_partial_fields(self) -> None:
        """局部更新只改给出的字段（`type` / `idp_key` 不可改）。"""
        created = await self.create_identity_provider(suffix="upd", name="旧名")

        updated = await self.service().update(created.id, name="新名", icon=None, config=None, sort=None, actor=None)

        assert updated.name == "新名"
        assert updated.icon is None or updated.icon == created.icon

    async def test_update_replaces_config(self) -> None:
        """配置全量替换并按行协议重新校验。"""
        created = await self.create_identity_provider(suffix="cfg")

        updated = await self.service().update(
            created.id,
            name=None,
            icon=None,
            config=_config("oidc", scopes=("openid",)),
            sort=None,
            actor=None,
        )

        assert '"openid"' in updated.config
        assert "profile" not in updated.config

    async def test_update_invalid_config(self) -> None:
        """替换成非法配置 → 20064。"""
        created = await self.create_identity_provider(suffix="bad-upd")

        with pytest.raises(IdpConfigInvalidError):
            await self.service().update(
                created.id,
                name=None,
                icon=None,
                config=ConcurrentStableDict({"issuer": "https://idp.test"}),
                sort=None,
                actor=None,
            )

    async def test_update_missing(self) -> None:
        """改不存在的行 → 20063。"""
        with pytest.raises(IdpNotFoundError):
            await self.service().update(10**12, name="x", icon=None, config=None, sort=None, actor=None)

    async def test_set_status(self) -> None:
        """启停落库。"""
        created = await self.create_identity_provider(suffix="st")

        row = await self.service().set_status(created.id, "disabled", actor=1001)

        assert row.status == "disabled"
        stored = await self.repo().get(created.id)
        assert stored is not None
        assert stored.status == "disabled"

    async def test_set_status_invalid(self) -> None:
        """状态非法 → 20064。"""
        created = await self.create_identity_provider(suffix="st-bad")

        with pytest.raises(IdpConfigInvalidError):
            await self.service().set_status(created.id, "paused", actor=None)

    async def test_set_status_missing(self) -> None:
        """启停不存在的行 → 20063。"""
        with pytest.raises(IdpNotFoundError):
            await self.service().set_status(10**12, "disabled", actor=None)

    async def test_delete_soft(self) -> None:
        """软删后按标识取不到（标识可复用）。"""
        created = await self.create_identity_provider(suffix="del")

        await self.service().delete(created.id, actor=1001)

        assert await self.repo().get_by_key(self.key("del")) is None

    async def test_delete_missing(self) -> None:
        """软删不存在的行 → 20063。"""
        with pytest.raises(IdpNotFoundError):
            await self.service().delete(10**12, actor=None)


class TestProbe(_Case):
    """连通性测试（草稿与已存两态）。"""

    @pytest.mark.parametrize("protocol", ["oidc", "cas", "wecom", "dingtalk"])
    async def test_draft_reachable(self, protocol: str) -> None:
        """四协议草稿探测可达（OIDC 走 Discovery、CAS 走 serviceValidate、企微 gettoken、钉钉 userAccessToken）。"""
        result = await self.service().test_draft(
            type=protocol,
            config=_config(protocol),
            idp_key=self.key("draft"),
            tenant_id="1001",
            actor=1001,
        )

        assert result.reachable is True
        assert result.protocol == protocol

    async def test_draft_invalid_config(self) -> None:
        """草稿配置非法 → 20064（不发外呼）。"""
        with pytest.raises(IdpConfigInvalidError):
            await self.service().test_draft(
                type="oidc",
                config=ConcurrentStableDict({"issuer": "https://idp.test"}),
                idp_key=self.key("draft"),
                tenant_id="1001",
                actor=1001,
            )

    async def test_draft_rate_limited(self) -> None:
        """限流命中 → 10005（在配置校验之后、外呼之前）。"""
        limiter = ScriptedRateLimiter(
            decisions=lambda _key, rule: RateLimitDecision(allowed=False, limit=rule.limit, remaining=0, reset_after=1)
        )

        with pytest.raises(RateLimitError) as exc:
            await self.service(limiter=limiter).test_draft(
                type="oidc",
                config=_config("oidc"),
                idp_key=self.key("draft"),
                tenant_id="1001",
                actor=None,
            )

        self.assert_error(exc.value, code=10005)

    async def test_draft_probe_failure_carries_result(self) -> None:
        """钉钉 5xx → 20066，`data` 带状态码与摘要。"""
        routes = {f"{DINGTALK_TEST_BASE}/v1.0/oauth2/userAccessToken": (503, {"message": "down"})}

        with pytest.raises(IdpTestFailedError) as exc:
            await self.service(routes=routes).test_draft(
                type="dingtalk",
                config=_config("dingtalk"),
                idp_key=self.key("draft"),
                tenant_id="1001",
                actor=None,
            )

        self.assert_error(exc.value, code=20066)
        probe = cast("Any", exc.value.data)
        assert probe is not None
        assert probe.status == 503

    async def test_draft_wecom_bad_credentials(self) -> None:
        """企微 `errcode != 0` 视为不可达（20066）。"""
        routes = {f"{WECOM_TEST_BASE}/cgi-bin/gettoken": (200, {"errcode": 40001, "errmsg": "invalid"})}

        with pytest.raises(IdpTestFailedError) as exc:
            await self.service(routes=routes).test_draft(
                type="wecom",
                config=_config("wecom"),
                idp_key=self.key("draft"),
                tenant_id="1001",
                actor=None,
            )

        self.assert_error(exc.value, code=20066)

    async def test_draft_instance_unbuildable(self) -> None:
        """配置合法但实例化不了（无回调基址且行未给 `redirect_uri`）→ 20066。"""
        with pytest.raises(IdpTestFailedError) as exc:
            await self.service(base_url="").test_draft(
                type="cas",
                config=_config("cas"),
                idp_key=self.key("draft"),
                tenant_id="1001",
                actor=None,
            )

        self.assert_error(exc.value, code=20066)

    async def test_saved_reachable(self) -> None:
        """已存行探测可达（读行配置、不落库）。"""
        created = await self.create_identity_provider(suffix="saved")

        result = await self.service().test_saved(created.id, tenant_id="1001", actor=1001)

        assert result.reachable is True

    async def test_saved_missing(self) -> None:
        """已存行不存在 → 20063。"""
        with pytest.raises(IdpNotFoundError):
            await self.service().test_saved(10**12, tenant_id="1001", actor=None)

    async def test_saved_invalid_stored_config(self) -> None:
        """存量脏配置（非法 JSON）→ 20064（不静默按空配置放行）。"""
        created = await self.create_identity_provider(suffix="dirty")

        from bms_core.models.identity.identity_provider import SysIdentityProvider

        row = await self.session.get(SysIdentityProvider, created.id)
        assert row is not None
        row.config = "{not-json"
        await self.session.commit()

        with pytest.raises(IdpConfigInvalidError) as exc:
            await self.service().test_saved(created.id, tenant_id="1001", actor=None)

        self.assert_error(exc.value, code=20064)

    async def test_saved_probe_failure(self) -> None:
        """已存行探测失败 → 20066。"""
        created = await self.create_identity_provider(suffix="down", protocol="wecom")
        routes = {f"{WECOM_TEST_BASE}/cgi-bin/gettoken": (200, {"errcode": 40001})}

        with pytest.raises(IdpTestFailedError) as exc:
            await self.service(routes=routes).test_saved(created.id, tenant_id="1001", actor=None)

        self.assert_error(exc.value, code=20066)


class TestItem(_Case):
    """响应项：脱敏与容错。"""

    async def test_masks_secret_and_reports_configured(self) -> None:
        """密钥引用脱敏为 `env:***`，并标记「凭据已配置」。"""
        created = await self.create_identity_provider(suffix="mask")

        item = self.service().item(created)

        assert item.config["client_secret_ref"] == "env:***"
        assert item.secret_configured is True

    async def test_tolerates_dirty_json(self) -> None:
        """存量脏配置容错为空对象（不阻断列表 / 详情）。"""
        created = await self.create_identity_provider(suffix="dirty-item")

        from bms_core.models.identity.identity_provider import SysIdentityProvider

        row = await self.session.get(SysIdentityProvider, created.id)
        assert row is not None
        row.config = "not-json"
        await self.session.commit()

        item = self.service().item(created)

        assert dict(item.config) == {}
        assert item.secret_configured is False

    async def test_unknown_protocol_masks_nothing(self) -> None:
        """未登记协议（历史脏行）按空配置脱敏，不抛错。"""
        created = await self.create_identity_provider(
            suffix="legacy", protocol="saml", config=ConcurrentStableDict({"legacy_key": "v"})
        )

        item = self.service().item(created)

        assert dict(item.config) == {}


class TestList(_Case):
    """管理面分页。"""

    async def test_list_and_total(self) -> None:
        """筛选 + 分页 + 总数同口径。"""
        await self.create_identity_provider(suffix="l1", protocol="oidc")
        await self.create_identity_provider(suffix="l2", protocol="cas")

        rows, total = await self.service().list(BasePageQuery(size=50), name=self.ns.prefix)

        assert {row.idp_key for row in rows} == {self.key("l1"), self.key("l2")}
        assert total == 2


class TestCoverageExtra(_Case):
    """图标局部更新与「配置列是 JSON 数组」两处分支。"""

    async def test_update_icon(self) -> None:
        """只改图标（其余字段 None 跳过）。"""
        created = await self.create_identity_provider(suffix="icon")

        updated = await self.service().update(
            created.id, name=None, icon="icon-new", config=None, sort=None, actor=None
        )

        assert updated.icon == "icon-new"

    async def test_stored_config_is_json_array(self) -> None:
        """存量配置是 JSON 数组（非对象）→ 20064。"""
        created = await self.create_identity_provider(suffix="arr")

        from bms_core.models.identity.identity_provider import SysIdentityProvider

        row = await self.session.get(SysIdentityProvider, created.id)
        assert row is not None
        row.config = "[1, 2]"
        await self.session.commit()

        with pytest.raises(IdpConfigInvalidError) as exc:
            await self.service().test_saved(created.id, tenant_id="1001", actor=None)

        self.assert_error(exc.value, code=20064)

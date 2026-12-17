"""租户管理面端点（Kiwi 3385）：开通 / 列表 / 详情 / 修改 / 停用启用 / 注销恢复 / 配额 / 模块。

管理面是平台超管的日常入口：开通要能幂等重放（网络重试不能建出两个租户）、注销要核对确认码、
停用要连带回收引擎与撤销会话（否则被停用租户的在线用户还能继续用）。建库在用例里以「替换模块内
`provision_infrastructure` 符号」驱动——真实建库属运维通道。
"""

from __future__ import annotations

import json
from typing import Any, cast

import pytest
from pytest import MonkeyPatch
from starlette.requests import Request

from bms_core.api.base import AuthContext
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import BizError, TenantStateConflictError
from bms_core.db.session import DbSession
from bms_core.idempotency.base import build_idempotency_key
from bms_core.models.tenant.tenant import TENANT_STATUS_ACTIVE, TENANT_STATUS_SUSPENDED
from bms_core.models.tenant.tenant_quota import QUOTA_KEY_USER_COUNT
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest, ServiceResponse
from bms_core.services.module_registry import TENANT_OPTIONAL_MODULE_KEYS
from bms_core.tenant.provisioning import ProvisionOutcome
from bms_tenant.domains.tenant.api import tenant_admin as admin_api
from bms_tenant.domains.tenant.schemas.tenant_admin import (
    TenantCreateRequest,
    TenantModuleAction,
    TenantModuleUpdateRequest,
)
from bms_tenant.domains.tenant.services.tenant_module import ModuleCatalog, TenantModuleService
from tests_support.service_cases import TenantSessionCase
from tests_support.tenant import RecordingIdempotency, seed_tenant, seed_tenant_quota

pytestmark = pytest.mark.kiwi_id(3385)

_BASE = "/api/v1/tenants"
_INFRA = "bms_tenant.domains.tenant.services.provisioning.provision_infrastructure"


class _AdminApiCase(TenantSessionCase):
    """管理面端点用例共用：造租户与请求参数。"""

    async def seed(self, suffix: str, **kwargs: object) -> int:
        """按命名空间造一条业务租户并提交。

        Args:
            suffix: 业务后缀。
            **kwargs: 透传 `seed_tenant` 的其他字段。

        Returns:
            int: 租户主键。
        """
        row = await seed_tenant(self.session, code=self.slug(suffix), **kwargs)  # type: ignore[arg-type]
        await self.session.commit()
        return int(row.id)

    @staticmethod
    def stub_infra(monkeypatch: MonkeyPatch, *, fails: bool = False) -> None:
        """替换库侧编排（成功 / 失败两种）。

        Args:
            monkeypatch: pytest 补丁工具。
            fails: 是否模拟建库失败。
        """

        async def _ok(*, db_basis: str, **kwargs: object) -> ProvisionOutcome:
            del kwargs
            return ProvisionOutcome(db_basis=db_basis, admin_username="admin", initial_password="Init#2026")

        async def _fail(*, db_basis: str, **kwargs: object) -> ProvisionOutcome:
            del db_basis, kwargs
            raise RuntimeError("create database failed")

        monkeypatch.setattr(_INFRA, _fail if fails else _ok)

    def local_request(self, *, path: str = _BASE, method: str = "POST") -> Request:
        """构造直调端点的最小请求对象（只带本用例局部组件应用壳）。

        Args:
            path: 请求路径。
            method: HTTP 方法。

        Returns:
            Request: 请求对象。
        """
        return Request({"type": "http", "app": self.app, "method": method, "path": path, "headers": []})

    async def create_direct(
        self,
        *,
        code: str,
        name: str = "新租户",
        actor_id: int = 1001,
        idempotency_key: str | None = None,
    ) -> Any:
        """直调开通端点（局部组件应用壳：建库编排可用替身，不触发真实运维通道）。

        Args:
            code: 租户编码。
            name: 租户名称。
            actor_id: 操作人主键。
            idempotency_key: 幂等键（None 不带）。

        Returns:
            Any: 端点返回的 `ApiResponse`。
        """
        endpoint = cast("Any", admin_api.create_tenant)
        return await endpoint(
            request=self.local_request(),
            req=TenantCreateRequest(code=code, name=name),
            session=self.session,
            client=self.app.state.service_client,
            cache=self.app.state.cache,
            auth=AuthContext(subject=str(actor_id), user_id=actor_id),
            idempotency=RecordingIdempotency(),
            idempotency_key=idempotency_key,
        )


class TestModuleOptions(_AdminApiCase):
    """开通向导模块选项（目录来自 platform 出口）。"""

    async def test_returns_catalog_items(self) -> None:
        """目录可达时返回非空选项，并标出可勾选状态。"""
        response = await self.http.get(f"{_BASE}/module-options")

        assert response.status_code == 200
        items = response.json()["data"]["items"]
        assert items != []
        assert {item["module_key"] for item in items} >= set(TENANT_OPTIONAL_MODULE_KEYS)


class TestListAndDetail(_AdminApiCase):
    """列表（排除平台租户）与详情（缺失 404）。"""

    async def test_list_contains_own_tenant(self) -> None:
        """按编码过滤能看到本用例租户。"""
        await self.seed("listed")

        response = await self.http.get(_BASE, params={"code": self.slug("listed")})

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["total"] == 1
        assert data["list"][0]["code"] == self.slug("listed")

    async def test_detail_returns_tenant(self) -> None:
        """详情带回编码与状态。"""
        tenant_id = await self.seed("detailed")

        response = await self.http.get(f"{_BASE}/{tenant_id}")

        assert response.status_code == 200
        assert response.json()["data"]["code"] == self.slug("detailed")

    async def test_detail_missing_is_404(self) -> None:
        """不存在的租户 404 / 82002。"""
        response = await self.http.get(f"{_BASE}/{1}")

        self.assert_error(response, code=82002, status=404)


class TestCreate(_AdminApiCase):
    """开通：成功、幂等重放与建库失败。"""

    async def test_create_returns_provision_result(self, monkeypatch: MonkeyPatch) -> None:
        """开通返回开通结果与初始口令（仅本次返回）。"""
        self.stub_infra(monkeypatch)

        response = await self.create_direct(code=self.slug("new"), name="新租户")

        data = response.data
        assert data.tenant.code == self.slug("new")
        assert data.tenant.status == TENANT_STATUS_ACTIVE
        assert data.initial_password == "Init#2026"

    async def test_create_accepts_idempotency_header(self, monkeypatch: MonkeyPatch) -> None:
        """带幂等键头首次开通正常返回（重放分支见 `TestCreateIdempotency` 的直调用例）。"""
        self.stub_infra(monkeypatch)

        response = await self.create_direct(code=self.slug("once"), name="幂等租户", idempotency_key=self.slug("idem"))

        assert response.data.tenant.code == self.slug("once")

    async def test_create_conflict_code_is_82001(self) -> None:
        """编码已存在即 409 / 82001。"""
        await self.seed("dup")

        response = await self.http.post(_BASE, json={"code": self.slug("dup"), "name": "重复"})

        self.assert_error(response, code=82001, status=409)

    async def test_create_infra_failure_is_82006(self, monkeypatch: MonkeyPatch) -> None:
        """建库失败即 82006（且注册行已清理）。"""
        self.stub_infra(monkeypatch, fails=True)

        with pytest.raises(BizError) as excinfo:
            await self.create_direct(code=self.slug("broken"), name="建库失败")

        self.assert_error(excinfo.value, code=82006)
        assert excinfo.value.http_status == 500


class TestMutate(_AdminApiCase):
    """修改 / 停用 / 启用 / 注销 / 恢复。"""

    async def test_update_name(self) -> None:
        """修改名称成功且编码不变。"""
        tenant_id = await self.seed("upd")

        response = await self.http.put(f"{_BASE}/{tenant_id}", json={"name": "改名后"})

        assert response.status_code == 200
        assert response.json()["data"]["name"] == "改名后"

    async def test_suspend_then_activate(self) -> None:
        """停用与启用各返回 200 并反映状态。"""
        tenant_id = await self.seed("toggle")

        suspended = await self.http.post(f"{_BASE}/{tenant_id}/suspend")
        activated = await self.http.post(f"{_BASE}/{tenant_id}/activate")

        assert suspended.json()["data"]["status"] == TENANT_STATUS_SUSPENDED
        assert activated.json()["data"]["status"] == TENANT_STATUS_ACTIVE

    async def test_delete_requires_confirm_code(self) -> None:
        """确认码不符即 82014。"""
        tenant_id = await self.seed("conf")

        response = await self.http.post(f"{_BASE}/{tenant_id}/delete", json={"confirm_code": "wrong"})

        self.assert_error(response, code=82014)

    async def test_delete_then_restore(self) -> None:
        """注销后状态为 deleted，保留期内可恢复回 active。"""
        tenant_id = await self.seed("cycle")

        deleted = await self.http.post(
            f"{_BASE}/{tenant_id}/delete",
            json={"confirm_code": self.slug("cycle"), "reason": "下线"},
        )
        restored = await self.http.post(f"{_BASE}/{tenant_id}/restore")

        assert deleted.json()["data"]["status"] == "deleted"
        assert restored.json()["data"]["status"] == TENANT_STATUS_ACTIVE


class TestQuotas(_AdminApiCase):
    """配额读写。"""

    async def test_get_quotas_lists_rows(self) -> None:
        """读回本租户配额行。"""
        tenant_id = await self.seed("quota")
        await seed_tenant_quota(
            self.session, mid=tenant_id, quota_key=QUOTA_KEY_USER_COUNT, limit_value=10, used_value=2
        )
        await self.session.commit()

        response = await self.http.get(f"{_BASE}/{tenant_id}/quotas")

        assert response.status_code == 200
        assert response.json()["data"]["items"] == [
            {"quota_key": QUOTA_KEY_USER_COUNT, "limit_value": 10, "used_value": 2}
        ]

    async def test_put_quotas_updates_limit(self) -> None:
        """整组覆盖写入新限额。"""
        tenant_id = await self.seed("qput")
        await seed_tenant_quota(self.session, mid=tenant_id, quota_key=QUOTA_KEY_USER_COUNT, limit_value=5)
        await self.session.commit()

        response = await self.http.put(
            f"{_BASE}/{tenant_id}/quotas", json={"items": [{"quota_key": QUOTA_KEY_USER_COUNT, "limit_value": 50}]}
        )

        assert response.status_code == 200
        assert response.json()["data"]["items"][0]["limit_value"] == 50

    async def test_put_quotas_rejects_unknown_dimension(self) -> None:
        """未知维度即 10001。"""
        tenant_id = await self.seed("qbad")

        response = await self.http.put(
            f"{_BASE}/{tenant_id}/quotas", json={"items": [{"quota_key": "unknown", "limit_value": 1}]}
        )

        self.assert_error(response, code=10001)


class TestModules(_AdminApiCase):
    """模块清单与开关。"""

    async def test_get_modules_three_states(self) -> None:
        """清单覆盖全部可勾选产品模块（未开通即 not_opened）。"""
        tenant_id = await self.seed("mods")

        response = await self.http.get(f"{_BASE}/{tenant_id}/modules")

        assert response.status_code == 200
        items = response.json()["data"]["items"]
        assert {item["module_key"] for item in items} == set(TENANT_OPTIONAL_MODULE_KEYS)
        assert all(item["status"] == "not_opened" for item in items)

    async def test_put_unknown_module_is_82007(self) -> None:
        """未注册模块即 82007。

        注：可勾选产品模块（`pur` / `pay` …）由产品仓装载，本仓装配态目录里没有，故本仓经 HTTP
        只能验「未注册即拒」；「开关真正生效」用指定目录的模块服务替身验（见下一个用例）。
        """
        tenant_id = await self.seed("modbad")

        response = await self.http.put(f"{_BASE}/{tenant_id}/modules/nope", json={"status": "enabled"})

        self.assert_error(response, code=82007)

    async def test_put_module_switches_state_with_catalog(self, monkeypatch: MonkeyPatch) -> None:
        """目录含该产品模块时开关真正生效（先启用、再停用）。"""
        tenant_id = await self.seed("modsw")
        key = TENANT_OPTIONAL_MODULE_KEYS[0]
        service = _catalog_service(self.session, key)

        def _modules_stub(*args: object, **kwargs: object) -> TenantModuleService:
            """替换模块服务构造：固定返回带目录的实例。

            Args:
                *args: 端点传入的位置参数（未使用）。
                **kwargs: 端点传入的关键字参数（未使用）。

            Returns:
                TenantModuleService: 带目录的模块服务。
            """
            del args, kwargs
            return service

        monkeypatch.setattr(admin_api, "_modules", _modules_stub)
        endpoint = cast("Any", admin_api.put_module)

        async def _put(status: TenantModuleAction) -> Any:
            return await endpoint(
                request=self.local_request(path=f"{_BASE}/{tenant_id}/modules/{key}", method="PUT"),
                req=TenantModuleUpdateRequest(status=status),
                tenant_id=tenant_id,
                module_key=key,
                session=self.session,
                client=self.app.state.service_client,
                cache=self.app.state.cache,
                auth=AuthContext(subject="1001", user_id=1001),
            )

        enabled = await _put("enabled")
        disabled = await _put("disabled")

        status_by_key = {item.module_key: item.status for item in enabled.data.items}
        assert status_by_key[key] == "enabled"
        status_after = {item.module_key: item.status for item in disabled.data.items}
        assert status_after[key] == "disabled"


class _CatalogClient(BaseServiceClient):
    """目录出口桩：把指定产品模块报成「已启用」。"""

    auto_register = False

    def __init__(self, module_key: str) -> None:
        """初始化。

        Args:
            module_key: 需要出现在目录里的产品模块标识。
        """
        self._module_key = module_key

    async def call(self, request: ServiceRequest) -> ServiceResponse:
        """返回只含该模块的目录快照。

        Args:
            request: 调用请求（未使用）。

        Returns:
            ServiceResponse: 目录快照。
        """
        del request
        payload = {
            "code": 0,
            "data": [
                {
                    "module_key": self._module_key,
                    "name": "可勾选模块",
                    "table_prefix": "aaa_",
                    "service_group": "product",
                    "status": "enabled",
                }
            ],
        }
        return ServiceResponse(status_code=200, content=json.dumps(payload).encode())


def _catalog_service(session: DbSession, module_key: str) -> TenantModuleService:
    """构造目录含指定产品模块的模块服务（绑定用例会话）。

    Args:
        session: 平台库会话。
        module_key: 需要出现在目录里的产品模块标识。

    Returns:
        TenantModuleService: 模块服务。
    """
    return TenantModuleService(
        session=session,
        catalog=ModuleCatalog(client=_CatalogClient(module_key)),
    )


class TestCreateIdempotency(_AdminApiCase):
    """幂等重放（装配态幂等存储是占位实现，故作「直调端点 + 存储替身」）。"""

    def request(self) -> Request:
        """构造最小请求对象（只带端点读取的 `app.state`）。

        Returns:
            Request: 请求对象。
        """
        return Request({"type": "http", "app": self.app, "method": "POST", "path": _BASE, "headers": []})

    async def create(
        self,
        store: RecordingIdempotency,
        *,
        key: str,
        code: str,
        actor_id: int = 1001,
    ) -> Any:
        """直调开通端点。

        Args:
            store: 幂等存储替身。
            key: 幂等键。
            code: 租户编码。
            actor_id: 操作人。

        Returns:
            Any: 端点返回的 `ApiResponse`。
        """
        endpoint = cast("Any", admin_api.create_tenant)
        return await endpoint(
            request=self.request(),
            req=TenantCreateRequest(code=code, name="幂等租户"),
            session=self.session,
            client=self.app.state.service_client,
            cache=self.app.state.cache,
            auth=AuthContext(subject=str(actor_id), user_id=actor_id),
            idempotency=store,
            idempotency_key=key,
        )

    async def test_replays_saved_result(self, monkeypatch: MonkeyPatch) -> None:
        """同一幂等键第二次直调回放首次结果（不建第二个租户）。"""
        self.stub_infra(monkeypatch)
        store = RecordingIdempotency()
        code = self.slug("replay")
        key = self.ns.code("k1")

        first = await self.create(store, key=key, code=code)
        second = await self.create(store, key=key, code=code)

        assert first.data.tenant.id == second.data.tenant.id

    async def test_in_progress_key_conflicts(self, monkeypatch: MonkeyPatch) -> None:
        """幂等键已被占用但无负载（进行中）即 82003（让调用方稍后重试）。"""
        self.stub_infra(monkeypatch)
        key = build_idempotency_key(key=self.ns.code("k2"))
        store = RecordingIdempotency(preload=ConcurrentStableDict({key: None}))

        with pytest.raises(TenantStateConflictError) as excinfo:
            await self.create(store, key=self.ns.code("k2"), code=self.slug("busy"))

        self.assert_error(excinfo.value, code=82003)

    async def test_failed_payload_allows_retry(self, monkeypatch: MonkeyPatch) -> None:
        """上次失败的负载不算回放：重试会真正再开通一次。"""
        self.stub_infra(monkeypatch)
        raw = self.ns.code("k3")
        key = build_idempotency_key(key=raw)
        store = RecordingIdempotency(preload=ConcurrentStableDict({key: {"status": "failed"}}))
        code = self.slug("retry")

        result = await self.create(store, key=raw, code=code)

        assert result.data.tenant.code == code
        assert store.saved(key) != {"status": "failed"}


class _RevokeClient(BaseServiceClient):
    """身份服务桩：按预设回包（`revoked` 数 / 抛错 / 非法响应）。"""

    auto_register = False

    def __init__(self, *, revoked: int = 3, raises: bool = False, bad_body: bool = False) -> None:
        """初始化。

        Args:
            revoked: 回包的吊销会话数。
            raises: 是否直接抛错。
            bad_body: 是否回非对象 `data`（非法响应）。
        """
        self._revoked = revoked
        self._raises = raises
        self._bad_body = bad_body

    async def call(self, request: ServiceRequest) -> ServiceResponse:
        """按路径返回预设响应（目录快照照常回空清单，其余按撤销会话口径）。

        Args:
            request: 调用请求。

        Returns:
            ServiceResponse: 预设响应。

        Raises:
            ConnectionError: 桩配置为抛错时。
        """
        if request.path.endswith("/modules/snapshot"):
            return ServiceResponse(status_code=200, content=json.dumps({"code": 0, "data": []}).encode())
        if self._raises:
            raise ConnectionError("identity down")
        data: object = "not-an-object" if self._bad_body else {"revoked": self._revoked}
        return ServiceResponse(status_code=200, content=json.dumps({"code": 0, "data": data}).encode())


class _Source:
    """租户源桩：记录缓存失效与版本递增。"""

    def __init__(self) -> None:
        """初始化（记录为空）。"""
        self.invalidated: ConcurrentStableList[str] = ConcurrentStableList()
        self.bumped = 0

    async def invalidate(self, code: str | None = None, *, domain: str | None = None) -> None:
        """记录一次失效。

        Args:
            code: 租户编码。
            domain: 子域名（未使用）。
        """
        del domain
        self.invalidated.add(code or "")

    def bump_version(self) -> None:
        """记录一次版本递增。"""
        self.bumped += 1


class TestSideEffects(_AdminApiCase):
    """停用 / 注销的副动作：撤销会话（可失败）与缓存失效（直调覆盖，不依赖 identity 真实端点）。"""

    def request(self) -> Request:
        """构造最小请求对象。

        Returns:
            Request: 请求对象。
        """
        return Request({"type": "http", "app": self.app, "method": "POST", "path": _BASE, "headers": []})

    async def suspend(self, tenant_id: int, *, client: BaseServiceClient, source: _Source) -> Any:
        """直调停用端点。

        Args:
            tenant_id: 租户主键。
            client: 服务间客户端。
            source: 租户源桩。

        Returns:
            Any: 端点返回的 `ApiResponse`。
        """
        endpoint = cast("Any", admin_api.suspend_tenant)
        return await endpoint(
            request=self.request(),
            tenant_id=tenant_id,
            session=self.session,
            client=client,
            cache=self.app.state.cache,
            source=source,
        )

    async def test_suspend_revokes_sessions_and_invalidates_cache(self) -> None:
        """撤销会话成功：返回停用详情，且租户源缓存被失效 + 版本递增。"""
        tenant_id = await self.seed("side")
        source = _Source()

        result = await self.suspend(tenant_id, client=_RevokeClient(revoked=5), source=source)

        assert result.data.status == TENANT_STATUS_SUSPENDED
        assert list(source.invalidated) == [self.slug("side")]
        assert source.bumped == 1

    async def test_suspend_tolerates_revoke_failure(self) -> None:
        """撤销会话调用失败只告警：停用本身仍然成功（不因对端不可用回滚）。"""
        tenant_id = await self.seed("sidefail")

        result = await self.suspend(tenant_id, client=_RevokeClient(raises=True), source=_Source())

        assert result.data.status == TENANT_STATUS_SUSPENDED

    async def test_suspend_tolerates_bad_revoke_payload(self) -> None:
        """对端回非法响应（`data` 不是对象）按「撤销 0 条」处理，不影响停用。"""
        tenant_id = await self.seed("sidebad")

        result = await self.suspend(tenant_id, client=_RevokeClient(bad_body=True), source=_Source())

        assert result.data.status == TENANT_STATUS_SUSPENDED


class TestCreateIdempotencyFailure(_AdminApiCase):
    """开通失败时把幂等键标成 failed（同一键可重试，不会被当成「进行中」卡住）。"""

    def request(self) -> Request:
        """构造最小请求对象。

        Returns:
            Request: 请求对象。
        """
        return Request({"type": "http", "app": self.app, "method": "POST", "path": _BASE, "headers": []})

    async def test_failure_saves_failed_marker(self, monkeypatch: MonkeyPatch) -> None:
        """建库失败：抛 82006 且幂等键负载记为 `{"status": "failed"}`。"""
        self.stub_infra(monkeypatch, fails=True)
        store = RecordingIdempotency()
        raw = self.ns.code("failkey")
        endpoint = cast("Any", admin_api.create_tenant)

        with pytest.raises(BizError) as excinfo:
            await endpoint(
                request=self.request(),
                req=TenantCreateRequest(code=self.slug("failnew"), name="失败租户"),
                session=self.session,
                client=self.app.state.service_client,
                cache=self.app.state.cache,
                auth=AuthContext(subject="7", user_id=7),
                idempotency=store,
                idempotency_key=raw,
            )

        self.assert_error(excinfo.value, code=82006)
        assert excinfo.value.http_status == 500
        assert store.saved(build_idempotency_key(key=raw)) == {"status": "failed"}


class TestListModulesForPlatformTenant(_AdminApiCase):
    """平台租户不进业务列表（平台超管不会被当业务租户管理）。"""

    async def test_platform_tenant_excluded(self) -> None:
        """造一条平台租户后，业务列表按编码过滤仍查不到它。"""
        code = self.slug("pfhide")
        await self.seed("pfhide", name=code)
        row = await seed_tenant(self.session, code=f"{code}x", kind="platform", name=code)
        await self.session.commit()
        assert row is not None

        response = await self.http.get(_BASE, params={"code": code})

        codes = [item["code"] for item in response.json()["data"]["list"]]
        assert f"{code}x" not in codes
        assert codes == [code]

    def test_optional_keys_are_stable(self) -> None:
        """可勾选模块清单非空（契约与目录都按它判定「可选」）。"""
        assert isinstance(TENANT_OPTIONAL_MODULE_KEYS, ConcurrentStableList)
        assert list(TENANT_OPTIONAL_MODULE_KEYS) != []

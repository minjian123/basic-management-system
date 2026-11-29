"""关系数据源装配与远端实现（Kiwi 2626）：选源、契约调用、响应逐层校验、租户引用读取。

为什么这层要测：用户↔租户可达关系决定「登录后能看到哪些租户」，选源错了会把跨服务查询发给
自己的平台库；远端实现的响应校验若宽松，契约漂移会变成静默空集合（用户看不到自己的租户）。
租户引用读取则是拓扑迁移与建库脚本的输入，库名基回落规则错会导致迁移到错误的库名。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import delete, select

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.exceptions import ConfigError, ServiceUnavailableError
from bms_core.db.tenant_source import TENANT_SERVICE_KEY
from bms_core.models.tenant.tenant import SysTenant
from bms_core.models.tenant.tenant_database import SysTenantDatabase
from bms_core.servicecall.base import ServiceResponse
from bms_core.tenant import membership as membership_module
from bms_core.tenant import registry as registry_module
from bms_core.tenant.membership import (
    DEFAULT_TENANT_MEMBERSHIP_STORE,
    LOCAL_TENANT_MEMBERSHIP_STORE,
    REMOTE_TENANT_MEMBERSHIP_STORE,
    TENANT_MEMBERSHIP_INTERNAL_PATH,
    TenantMembershipGrantRequest,
    TenantMembershipListResponse,
    TenantMembershipReport,
    build_tenant_membership_store,
    register_tenant_membership_store,
    registered_tenant_membership_stores,
)
from bms_core.tenant.membership_remote import (
    RemoteTenantMembershipStore,
    _parse_targets,
    register_remote_tenant_membership_store,
)
from bms_core.tenant.registry import TenantRef, tenant_refs, tenant_refs_sync
from bms_core.testing.case import DbCase, UnitCase, get_case_providers

pytestmark = pytest.mark.kiwi_id(2626)


def _response(status: int, payload: object | None) -> ServiceResponse:
    """构造服务调用响应（payload 为 None 表示空体）。

    Args:
        status: 状态码。
        payload: 响应 JSON 载荷。

    Returns:
        ServiceResponse: 响应。
    """
    content = b"" if payload is None else json.dumps(payload).encode("utf-8")
    return ServiceResponse(status_code=status, content=content)


class _StubClient:
    """服务客户端替身（记录请求，按队列返回响应）。"""

    def __init__(self, *responses: ServiceResponse) -> None:
        """初始化。

        Args:
            *responses: 依次返回的响应。
        """
        self._responses = ConcurrentStableList(responses)
        self.index = 0
        self.requests = ConcurrentStableList[Any]()

    async def call(self, request: Any) -> ServiceResponse:
        """记录请求并返回下一个响应。

        Args:
            request: 服务调用请求。

        Returns:
            ServiceResponse: 预置响应。
        """
        self.requests.add(request)
        response = self._responses[self.index]
        self.index += 1
        return response


def _targets_payload(*codes: str) -> object:
    """构造内部端点的目标集合载荷。

    Args:
        *codes: 目标租户编码。

    Returns:
        object: 响应 JSON 载荷。
    """
    targets = [
        {"tenant_id": index, "code": code, "name": f"{code}-租户", "source": "admin_create"}
        for index, code in enumerate(codes, start=1)
    ]
    return {"data": {"targets": targets}}


def _cfg(service: str) -> Settings:
    """构造配置（只设置运行服务标识）。

    Args:
        service: 运行服务键。

    Returns:
        Settings: 配置对象。
    """
    cfg = Settings()
    cfg.app.service = service
    return cfg


class TestMembershipContracts(UnitCase):
    """关系数据源常量、契约默认值与实现登记表。"""

    async def test_constants(self) -> None:
        """三个实现名与内部端点路径对齐设计。"""
        assert (LOCAL_TENANT_MEMBERSHIP_STORE, REMOTE_TENANT_MEMBERSHIP_STORE) == ("local", "remote")
        assert DEFAULT_TENANT_MEMBERSHIP_STORE == "remote"
        assert TENANT_MEMBERSHIP_INTERNAL_PATH == "/api/v1/tenant/internal/memberships"

    async def test_contract_defaults(self) -> None:
        """列表与巡检默认空列表；建关系入参必填来源。"""
        assert len(TenantMembershipListResponse().targets) == 0
        report = TenantMembershipReport()
        assert (len(report.missing), len(report.dangling)) == (0, 0)
        with pytest.raises(ValueError):
            TenantMembershipGrantRequest(owner_tenant_id=1, user_id=2, target_tenant_id=3, source="")

    async def test_register_rejects_empty_name(self) -> None:
        """实现名为空即拒（不允许匿名登记）。"""
        with pytest.raises(ConfigError, match="实现名不得为空"):
            register_tenant_membership_store("", cast("Any", object()))

    async def test_register_overwrites_same_name_and_keeps_order(self) -> None:
        """同名重复登记以后者为准，登记名保序不重复。"""
        original = dict(membership_module._STORE_FACTORIES)
        try:
            first = SimpleNamespace(tag="first")
            second = SimpleNamespace(tag="second")
            register_tenant_membership_store("demo_store", cast("Any", first))
            register_tenant_membership_store("demo_store", cast("Any", second))
            names = list(registered_tenant_membership_stores())
            assert names.count("demo_store") == 1
            assert membership_module._STORE_FACTORIES.get("demo_store") is second
        finally:
            membership_module._STORE_FACTORIES.clear()
            membership_module._STORE_FACTORIES.update(original)


class TestMembershipBuild(UnitCase):
    """装配入口：空名自动选源、未登记快速失败、入参透传。"""

    def _capture(self) -> tuple[ConcurrentStableList[Any], Any]:
        """登记一个记录入参的工厂。

        Returns:
            tuple[ConcurrentStableList[Any], Any]: 调用记录与工厂本身。
        """
        calls = ConcurrentStableList[Any]()

        def _factory(**kwargs: Any) -> Any:
            """记录装配入参并返回哨兵。

            Args:
                **kwargs: 装配入参。

            Returns:
                Any: 哨兵对象。
            """
            calls.add(kwargs)
            return SimpleNamespace(built=True)

        return calls, cast("Any", _factory)

    def _build(self, name: str, service: str) -> Any:
        """调用装配入口（依赖项用占位对象）。

        Args:
            name: 实现名（空串表示自动）。
            service: 运行服务键。

        Returns:
            Any: 工厂返回值。
        """
        return build_tenant_membership_store(
            name,
            settings=_cfg(service),
            registry=cast("Any", SimpleNamespace()),
            session_factory=None,
            service_client=cast("Any", SimpleNamespace()),
        )

    async def test_empty_name_prefers_local_for_tenant_service(self) -> None:
        """租户服务自身空名解析为本地实现。"""
        calls, factory = self._capture()
        original = dict(membership_module._STORE_FACTORIES)
        try:
            register_tenant_membership_store(LOCAL_TENANT_MEMBERSHIP_STORE, factory)
            assert self._build("", TENANT_SERVICE_KEY).built is True
            assert calls[0]["session_factory"] is None
        finally:
            membership_module._STORE_FACTORIES.clear()
            membership_module._STORE_FACTORIES.update(original)

    async def test_empty_name_prefers_remote_for_other_services(self) -> None:
        """其他服务空名解析为远端实现。"""
        calls, factory = self._capture()
        original = dict(membership_module._STORE_FACTORIES)
        try:
            register_tenant_membership_store(REMOTE_TENANT_MEMBERSHIP_STORE, factory)
            assert self._build("", "platform").built is True
            assert len(calls) == 1
        finally:
            membership_module._STORE_FACTORIES.clear()
            membership_module._STORE_FACTORIES.update(original)

    async def test_unregistered_name_fails_fast(self) -> None:
        """未登记的实现名立刻报错，并列出已登记名。"""
        with pytest.raises(ConfigError, match="关系数据源实现未登记"):
            self._build("nope", "platform")

    async def test_factory_receives_all_dependencies(self) -> None:
        """显式实现名把四项依赖原样交给工厂。"""
        calls, factory = self._capture()
        original = dict(membership_module._STORE_FACTORIES)
        try:
            register_tenant_membership_store("demo", factory)
            self._build("demo", "platform")
            payload = calls[0]
            assert set(payload) == {"settings", "registry", "session_factory", "service_client"}
        finally:
            membership_module._STORE_FACTORIES.clear()
            membership_module._STORE_FACTORIES.update(original)


class TestRemoteStore(UnitCase):
    """远端关系数据源：调用形态与失败映射。"""

    async def test_list_targets_builds_query(self) -> None:
        """按归属租户与用户取数，含停用行时带 include_disabled。"""
        client = _StubClient(
            _response(200, _targets_payload("alpha")),
            _response(200, _targets_payload("alpha", "beta")),
        )
        store = RemoteTenantMembershipStore(client=cast("Any", client))
        first = await store.list_targets(tenant_id=11, user_id=22)
        assert [item.code for item in first] == ["alpha"]
        request = client.requests[0]
        assert (request.method, request.path) == ("GET", TENANT_MEMBERSHIP_INTERNAL_PATH)
        assert (request.service, request.tenant_id) == ("tenant", "11")
        assert dict(request.query) == {"owner_tenant_id": "11", "user_id": "22"}
        await store.list_targets(tenant_id=11, user_id=22, include_disabled=True)
        assert dict(client.requests[1].query)["include_disabled"] == "true"

    async def test_ensure_posts_body_and_returns_target(self) -> None:
        """建关系走 POST，命中目标主键即返回条目。"""
        client = _StubClient(_response(200, _targets_payload("alpha", "beta")))
        store = RemoteTenantMembershipStore(client=cast("Any", client))
        target = await store.ensure(tenant_id=1, user_id=2, target_tenant_id=2, source="admin_create")
        assert (target.tenant_id, target.code) == (2, "beta")
        request = client.requests[0]
        assert request.method == "POST"
        assert dict(request.json_body) == {
            "owner_tenant_id": 1,
            "user_id": 2,
            "target_tenant_id": 2,
            "source": "admin_create",
        }

    async def test_ensure_rejects_response_without_target(self) -> None:
        """响应里没有目标条目即判契约异常（不能当成功）。"""
        client = _StubClient(_response(200, _targets_payload("alpha")))
        store = RemoteTenantMembershipStore(client=cast("Any", client))
        with pytest.raises(ServiceUnavailableError, match="缺少目标租户条目"):
            await store.ensure(tenant_id=1, user_id=2, target_tenant_id=9, source="import")

    async def test_revoke_and_revoke_all_build_delete_queries(self) -> None:
        """回收走 DELETE，单个带目标主键、全量只带归属与用户。"""
        client = _StubClient(_response(204, None), _response(204, None))
        store = RemoteTenantMembershipStore(client=cast("Any", client))
        await store.revoke(tenant_id=1, user_id=2, target_tenant_id=3)
        await store.revoke_all(tenant_id=1, user_id=2)
        single, all_targets = client.requests[0], client.requests[1]
        assert (single.method, all_targets.method) == ("DELETE", "DELETE")
        assert dict(single.query) == {
            "owner_tenant_id": "1",
            "user_id": "2",
            "target_tenant_id": "3",
        }
        assert dict(all_targets.query) == {"owner_tenant_id": "1", "user_id": "2"}

    async def test_non_2xx_raises_service_unavailable(self) -> None:
        """非 2xx 归一为服务不可用（由调用方决定是否阻断）。"""
        client = _StubClient(_response(500, {"error": "boom"}))
        store = RemoteTenantMembershipStore(client=cast("Any", client))
        with pytest.raises(ServiceUnavailableError, match="契约调用失败"):
            await store.list_targets(tenant_id=1, user_id=2)

    async def test_parse_targets_rejects_malformed_bodies(self) -> None:
        """响应体逐层校验：空体 / 缺 data / data 非对象 / 缺 targets / targets 非列表。"""
        cases = (
            (_response(200, None), "缺少 data"),
            (_response(200, {"data": []}), "缺少 data"),
            (_response(200, {"data": {}}), "缺少 targets"),
            (_response(200, {"data": {"targets": {}}}), "缺少 targets"),
        )
        for response, message in cases:
            with pytest.raises(ServiceUnavailableError, match=message):
                _parse_targets(response)

    async def test_parse_targets_rejects_bad_items(self) -> None:
        """条目非对象或字段非法即判契约漂移。"""
        with pytest.raises(ServiceUnavailableError, match=r"目标条目非法$"):
            _parse_targets(_response(200, {"data": {"targets": [1]}}))
        with pytest.raises(ServiceUnavailableError, match=r"目标条目非法：.*"):
            _parse_targets(_response(200, {"data": {"targets": [{"tenant_id": "not-a-number", "code": "x"}]}}))

    async def test_factory_requires_service_client(self) -> None:
        """远端工厂缺 service_client 即拒（装配期暴露，不等到首次调用）。"""
        with pytest.raises(ConfigError, match="缺少 service_client 装配"):
            register_remote_tenant_membership_store()
            build_tenant_membership_store(
                REMOTE_TENANT_MEMBERSHIP_STORE,
                settings=_cfg("platform"),
                registry=cast("Any", SimpleNamespace()),
                session_factory=None,
                service_client=None,
            )

    async def test_factory_builds_store_with_client(self) -> None:
        """工厂有客户端时构造远端实现。"""
        client = _StubClient()
        store = build_tenant_membership_store(
            REMOTE_TENANT_MEMBERSHIP_STORE,
            settings=_cfg("platform"),
            registry=cast("Any", SimpleNamespace()),
            session_factory=None,
            service_client=cast("Any", client),
        )
        assert isinstance(store, RemoteTenantMembershipStore)


class TestTenantRefValue(UnitCase):
    """租户引用行值转换：库名基回落与主键兜底。"""

    async def test_ref_falls_back_to_code(self) -> None:
        """库名基为空 / 非字符串时回落编码。"""
        assert registry_module._ref(7, "alpha", "alpha_base") == TenantRef(
            code="alpha", db_basis="alpha_base", tenant_id=7
        )
        assert registry_module._ref(7, "alpha", None).db_basis == "alpha"
        assert registry_module._ref(7, "alpha", "").db_basis == "alpha"
        assert registry_module._ref(7, "alpha", 123).db_basis == "alpha"

    async def test_ref_defaults_tenant_id(self) -> None:
        """主键非整数时记 0（未取到）。"""
        assert registry_module._ref("7", "alpha", "b").tenant_id == 0


class TestTenantRefs(DbCase):
    """租户引用读取：软删过滤、缺对照行回落、同步实现同口径。

    为什么连共享平台库：`tenant_refs` 直接读 `sys_tenant` / `sys_tenant_database` 两张表，
    表由初始化阶段建好；用例按命名空间自造行、只断言自己的行，收尾删自己造的行。
    """

    db_kind = "platform"

    async def cleanup_layer(self) -> None:
        """删除本用例自造的租户与对照行（不清理他人数据）。"""
        own = select(SysTenant.id).where(SysTenant.code.like(self.ns.like()))
        await self.db.execute(delete(SysTenantDatabase).where(SysTenantDatabase.tenant_id.in_(own)))
        await self.db.execute(delete(SysTenant).where(SysTenant.code.like(self.ns.like())))
        await self.db.commit()
        await super().cleanup_layer()

    async def _seed(self) -> ConcurrentStableDict[str, int]:
        """灌入三类租户（有对照 / 无对照 / 软删）。

        Returns:
            ConcurrentStableDict[str, int]: 场景名 → 租户主键。
        """
        alive = SysTenant(code=self.ns.code("alpha"), name="甲")
        no_basis = SysTenant(code=self.ns.code("beta"), name="乙")
        removed = SysTenant(code=self.ns.code("gone"), name="丙")
        dropped = SysTenant(code=self.ns.code("gamma"), name="丁")
        self.db.add_all([alive, no_basis, removed, dropped])
        await self.db.flush()
        self.db.add_all(
            [
                SysTenantDatabase(tenant_id=int(alive.id), db_basis=self.ns.code("alpha_base")),
                SysTenantDatabase(
                    tenant_id=int(dropped.id), db_basis=self.ns.code("gamma_base"), deleted_at=removed.created_at
                ),
                SysTenantDatabase(tenant_id=int(removed.id), db_basis=self.ns.code("gone_base")),
            ]
        )
        removed.soft_delete()
        await self.db.commit()
        return ConcurrentStableDict(
            {
                "alive": int(alive.id),
                "no_basis": int(no_basis.id),
                "removed": int(removed.id),
                "dropped": int(dropped.id),
            }
        )

    def _url(self) -> str:
        """共享平台库连接串（与被测模块读的是同一套库）。

        Returns:
            str: 连接串。
        """
        providers = get_case_providers()
        assert providers is not None
        return providers.db_url("platform")

    async def test_reads_live_refs_with_basis_fallback(self) -> None:
        """软删租户被过滤；对照行缺失或已软删时回落编码。"""
        ids = await self._seed()

        refs = await tenant_refs(self._url())

        mine = {item.code: (item.db_basis, item.tenant_id) for item in refs if self.ns.owns(item.code)}
        assert mine == {
            self.ns.code("alpha"): (self.ns.code("alpha_base"), ids["alive"]),
            self.ns.code("beta"): (self.ns.code("beta"), ids["no_basis"]),
            self.ns.code("gamma"): (self.ns.code("gamma"), ids["dropped"]),
        }

    async def test_sync_reader_matches_async(self) -> None:
        """同步实现（达梦直连路径）给出相同结果（同步驱动由异步连接串去前缀取得）。"""
        await self._seed()

        refs = tenant_refs_sync(self._url().replace("+aiosqlite", ""))

        mine = sorted(item.code for item in refs if self.ns.owns(item.code))
        assert mine == sorted(self.ns.code(name) for name in ("alpha", "beta", "gamma"))

    @pytest.mark.dialect_literal("达梦连接串只做分支判定（同步实现被替身接管），不建库不建连")
    async def test_dialect_branch_delegates_to_thread(self) -> None:
        """达梦方言走线程池复用同步实现（不建异步引擎）。"""
        expected = ConcurrentStableList([TenantRef(code="alpha", db_basis="alpha_base", tenant_id=1)])
        calls = ConcurrentStableList[str]()
        self.monkeypatch.setattr(registry_module, "tenant_refs_sync", lambda url: calls.add(url) or expected)
        refs = await tenant_refs("dm+pydm://user:secret@127.0.0.1:5236/db")
        assert refs is expected
        assert calls[0].startswith("dm+pydm://")

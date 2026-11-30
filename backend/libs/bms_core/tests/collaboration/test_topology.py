"""部署拓扑快照登记与第二段解析（Kiwi 3042）。

为什么钉住：第二段解析决定「调用发到哪个部署单元 / 哪个库」——解析错了就是错址调用（调到别的
租户库、或跨组走了本该同进程的调用）。快照是进程级常驻数据，容量淘汰与状态留存恢复也必须成立，
否则长驻进程会无限增长、用例之间互相串味。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.collaboration.base import CapabilityMode
from bms_core.collaboration.topology import (
    DEFAULT_TOPOLOGY_TENANT,
    TOPOLOGY_SNAPSHOT_LIMIT,
    DomainLayoutTopologyResolver,
    TenantTopologyResolver,
    TopologyEntry,
    TopologyResolverResource,
    TopologySnapshot,
    instance_units,
    register_instance_context,
    register_topology_resolver,
    register_topology_snapshot,
    reset_instance_context,
    reset_topology_resolver,
    resolve_for,
    resolve_topology,
    restore_topology_state,
    snapshots_from_payload,
    topology_snapshot,
    topology_state,
)
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableList,
)
from bms_core.core.context import current_tenant_id
from bms_core.core.exceptions import CatalogError
from bms_core.db.keys import build_platform_db_key
from bms_core.servicecall.base import service_base_url
from bms_core.services.module_registry import register_domain_services
from bms_core.testing.case import UnitCase
from tests_support.collaboration import isolated_collaboration_catalogs

pytestmark = pytest.mark.kiwi_id(3042)


def _snapshot(
    tenant_id: int = DEFAULT_TOPOLOGY_TENANT,
    version: int = 1,
    *,
    entries: ConcurrentStableDict[str, TopologyEntry] | None = None,
) -> TopologySnapshot:
    """构造拓扑快照（缺省 core 承载 identity / user）。

    Args:
        tenant_id: 租户主键。
        version: 版本。
        entries: 条目；None 表示缺省两条。

    Returns:
        TopologySnapshot: 快照。
    """
    resolved = entries or ConcurrentStableDict(
        {"identity": TopologyEntry(unit_key="core"), "user": TopologyEntry(unit_key="core")}
    )
    return TopologySnapshot(
        tenant_id=tenant_id,
        version=version,
        entries=ConcurrentStableFrozenDict(resolved.to_list()),
    )


def _payload(*rows: object, tenant_id: object = 0, version: object = 1) -> object:
    """构造拓扑出口响应（行用 JSON 形态的内置字典——出口响应来自 JSON 解析）。

    Args:
        *rows: 快照行。
        tenant_id: 租户主键字段。
        version: 版本字段。

    Returns:
        object: 响应体。
    """
    return {
        "code": 0,
        "data": {"snapshots": [{"tenant_id": tenant_id, "version": version, "rows": list(rows)}]},
    }


class _TopologyCase(UnitCase):
    """协作域进程级登记隔离（拓扑快照 / 解析器 / 实例上下文）。"""

    async def setup_layer(self) -> None:
        """用例前保存并清空协作域登记。"""
        await super().setup_layer()
        self._stack.enter_context(isolated_collaboration_catalogs())

    def install_domains(self) -> None:
        """登记域承载服务映射。"""
        register_domain_services(
            ConcurrentStableFrozenDict({"identity": "identity", "user": "platform", "legacy": "platform"})
        )


class TestDomainLayoutResolver(_TopologyCase):
    """过渡默认实现：域布局登记的承载服务。"""

    def test_resolves_registered_domain(self) -> None:
        """域已登记：目标取承载服务，单元取域标识，库键留空。"""
        self.install_domains()

        target = DomainLayoutTopologyResolver().resolve("identity")

        assert target.mode == CapabilityMode.REMOTE
        assert target.unit_key == "identity"
        assert target.service_key == "identity"
        assert target.base_url.startswith("http://")
        assert not target.db_keys

    def test_custom_base_url_template_is_used(self) -> None:
        """自定义基址模板按服务键填充。"""
        self.install_domains()

        target = DomainLayoutTopologyResolver("http://{service}:9000").resolve("identity")

        assert target.base_url == "http://identity:9000"

    def test_unregistered_domain_is_rejected(self) -> None:
        """域未登记承载服务：目录错误（配置缺失，拒启级）。"""
        with pytest.raises(CatalogError) as exc:
            DomainLayoutTopologyResolver().resolve("identity")

        assert "未在部署拓扑登记" in str(exc.value)


class TestResolverRegistration(_TopologyCase):
    """第二段解析实现替换与复位。"""

    def test_default_resolver_is_domain_layout(self) -> None:
        """未登记替换实现：用过渡默认实现。"""
        assert isinstance(resolve_topology(), DomainLayoutTopologyResolver)

    def test_registered_resolver_wins(self) -> None:
        """登记后以后者为准。"""
        resolver = TenantTopologyResolver()

        register_topology_resolver(resolver)

        assert resolve_topology() is resolver

    def test_reset_returns_to_default(self) -> None:
        """复位回到过渡默认实现。"""
        register_topology_resolver(TenantTopologyResolver())
        reset_topology_resolver()

        assert isinstance(resolve_topology(), DomainLayoutTopologyResolver)


class TestSnapshotRegistry(_TopologyCase):
    """快照登记、回退与容量淘汰。"""

    def test_registered_snapshot_is_readable(self) -> None:
        """登记后按租户取当前版本快照。"""
        register_topology_snapshot(_snapshot())

        snapshot = topology_snapshot(DEFAULT_TOPOLOGY_TENANT)

        assert snapshot is not None
        assert list(snapshot.entries) == ["identity", "user"]

    def test_missing_tenant_falls_back_to_default(self) -> None:
        """租户未单独配置：沿用默认拓扑。"""
        register_topology_snapshot(_snapshot())

        snapshot = topology_snapshot(42)

        assert snapshot is not None
        assert snapshot.tenant_id == DEFAULT_TOPOLOGY_TENANT

    def test_tenant_specific_snapshot_wins(self) -> None:
        """租户单独配置：取自己的快照（不回退）。"""
        register_topology_snapshot(_snapshot())
        register_topology_snapshot(
            _snapshot(tenant_id=42, entries=ConcurrentStableDict({"identity": TopologyEntry("dom-a")}))
        )

        snapshot = topology_snapshot(42)

        assert snapshot is not None
        assert snapshot.tenant_id == 42
        assert snapshot.entries["identity"].unit_key == "dom-a"

    def test_missing_everything_returns_none(self) -> None:
        """租户与默认拓扑都没有：None。"""
        assert topology_snapshot(DEFAULT_TOPOLOGY_TENANT) is None
        assert topology_snapshot(42) is None

    def test_capacity_evicts_oldest_and_tenant_falls_back(self) -> None:
        """超容量淘汰最早登记；被淘汰租户的版本指针仍在时回退默认拓扑。"""
        for tenant_id in range(1, TOPOLOGY_SNAPSHOT_LIMIT + 1):
            register_topology_snapshot(_snapshot(tenant_id=tenant_id, version=1))
        register_topology_snapshot(_snapshot())

        evicted = topology_snapshot(1)

        assert evicted is not None
        assert evicted.tenant_id == DEFAULT_TOPOLOGY_TENANT
        latest = topology_snapshot(TOPOLOGY_SNAPSHOT_LIMIT)
        assert latest is not None
        assert latest.tenant_id == TOPOLOGY_SNAPSHOT_LIMIT

    def test_evicted_default_topology_yields_none(self) -> None:
        """默认拓扑自己也被淘汰时：租户回退不到任何快照 → None。"""
        register_topology_snapshot(_snapshot())
        for tenant_id in range(100, 100 + TOPOLOGY_SNAPSHOT_LIMIT):
            register_topology_snapshot(_snapshot(tenant_id=tenant_id, version=1))

        assert topology_snapshot(1) is None


class TestInstanceContext(_TopologyCase):
    """本实例解析身份登记。"""

    def test_units_default_to_all_default_units(self) -> None:
        """未声明承载单元：取默认拓扑全部单元（去重保序）。"""
        register_topology_snapshot(_snapshot())

        units = register_instance_context("identity")

        assert list(units) == ["core"]
        assert list(instance_units()) == ["core"]

    def test_unregistered_unit_is_rejected(self) -> None:
        """声明了默认拓扑未登记的单元：拒启（含原因标记）。"""
        register_topology_snapshot(_snapshot())

        with pytest.raises(CatalogError) as exc:
            register_instance_context("identity", ConcurrentStableList(("dom-unknown",)))

        assert "未在默认拓扑登记" in str(exc.value)
        assert exc.value.data is not None
        assert cast("dict[str, object]", exc.value.data)["reason"] == "unit_not_registered"

    def test_units_without_topology_are_accepted(self) -> None:
        """默认拓扑未装载：不校验单元（无依据可校验），原样登记。"""
        units = register_instance_context("identity", ConcurrentStableList(("anything",)))

        assert list(units) == ["anything"]
        assert list(instance_units()) == ["anything"]

    def test_reset_clears_instance_context(self) -> None:
        """复位后回到「未声明」状态（单元取默认拓扑）。"""
        register_instance_context("identity", ConcurrentStableList(("core",)))
        reset_instance_context()

        assert not instance_units()


class TestResolveFor(_TopologyCase):
    """按租户解析业务域部署目标。"""

    def test_not_loaded(self) -> None:
        """拓扑未装载：`not_loaded`。"""
        with pytest.raises(CatalogError) as exc:
            resolve_for(DEFAULT_TOPOLOGY_TENANT, "identity")

        data = cast("dict[str, object]", exc.value.data)
        assert data["reason"] == "not_loaded"

    def test_not_registered(self) -> None:
        """域未在快照登记：`not_registered`。"""
        register_topology_snapshot(_snapshot())

        with pytest.raises(CatalogError) as exc:
            resolve_for(DEFAULT_TOPOLOGY_TENANT, "report")

        data = cast("dict[str, object]", exc.value.data)
        assert data["reason"] == "not_registered"

    def test_not_enabled(self) -> None:
        """域已停用：`not_enabled`。"""
        register_topology_snapshot(
            _snapshot(entries=ConcurrentStableDict({"identity": TopologyEntry("core", status="disabled")}))
        )

        with pytest.raises(CatalogError) as exc:
            resolve_for(DEFAULT_TOPOLOGY_TENANT, "identity")

        data = cast("dict[str, object]", exc.value.data)
        assert data["reason"] == "not_enabled"

    def test_domain_without_carrier_service(self) -> None:
        """快照有域但域布局未登记承载服务：`not_registered`。"""
        register_topology_snapshot(_snapshot())

        with pytest.raises(CatalogError) as exc:
            resolve_for(DEFAULT_TOPOLOGY_TENANT, "identity")

        data = cast("dict[str, object]", exc.value.data)
        assert data["reason"] == "not_registered"

    def test_remote_mode_and_platform_db_key(self) -> None:
        """跨组：远端模式，库键只含平台库。"""
        self.install_domains()
        register_topology_snapshot(
            _snapshot(
                entries=ConcurrentStableDict(
                    {
                        "identity": TopologyEntry("core"),
                        "other": TopologyEntry("dom-other"),
                    }
                )
            )
        )
        register_instance_context("platform", ConcurrentStableList(("dom-other",)))

        target = resolve_for(DEFAULT_TOPOLOGY_TENANT, "identity", base_url_template="http://{service}:8080")

        assert target.mode == CapabilityMode.REMOTE
        assert target.unit_key == "core"
        assert target.service_key == "identity"
        assert target.base_url == service_base_url("core", "http://{service}:8080")
        assert list(target.db_keys) == [build_platform_db_key("core")]

    def test_local_mode_when_carrier_is_this_instance(self) -> None:
        """该域承载服务就是本实例：同进程直调。"""
        self.install_domains()
        register_topology_snapshot(_snapshot())
        register_instance_context("identity", ConcurrentStableList(("core",)))

        assert resolve_for(DEFAULT_TOPOLOGY_TENANT, "identity").mode == CapabilityMode.LOCAL

    def test_colocated_mode_when_unit_is_ours(self) -> None:
        """单元在本实例承载集合内（承载服务不是本实例）：同组不同进程。"""
        self.install_domains()
        register_topology_snapshot(_snapshot())
        register_instance_context("platform", ConcurrentStableList(("core",)))

        assert resolve_for(DEFAULT_TOPOLOGY_TENANT, "identity").mode == CapabilityMode.COLOCATED

    def test_empty_instance_service_never_yields_local(self) -> None:
        """本实例服务标识未登记：不产生 local 判定。"""
        self.install_domains()
        register_topology_snapshot(_snapshot(entries=ConcurrentStableDict({"identity": TopologyEntry("dom-x")})))
        register_instance_context("", ConcurrentStableList(("dom-x",)))

        assert resolve_for(DEFAULT_TOPOLOGY_TENANT, "identity").mode == CapabilityMode.COLOCATED


class TestTenantTopologyResolver(_TopologyCase):
    """按当前请求上下文取租户的解析实现。"""

    def test_missing_context_uses_default_topology(self) -> None:
        """上下文缺失：按默认拓扑解析。"""
        self.install_domains()
        register_topology_snapshot(_snapshot())

        assert TenantTopologyResolver.tenant_id() == DEFAULT_TOPOLOGY_TENANT
        assert TenantTopologyResolver().resolve("identity").service_key == "identity"

    def test_context_tenant_is_used(self) -> None:
        """上下文给出合法租户主键：按该租户解析。"""
        self.install_domains()
        register_topology_snapshot(_snapshot())
        register_topology_snapshot(
            _snapshot(tenant_id=7, entries=ConcurrentStableDict({"identity": TopologyEntry("core")}))
        )
        token = current_tenant_id.set("7")
        try:
            assert TenantTopologyResolver.tenant_id() == 7
            assert TenantTopologyResolver().resolve("identity").unit_key == "core"
        finally:
            current_tenant_id.reset(token)

    def test_invalid_context_falls_back_to_default(self) -> None:
        """上下文非法（非数字 / 不可转）：按默认拓扑。"""
        token = current_tenant_id.set("not-a-number")
        try:
            assert TenantTopologyResolver.tenant_id() == DEFAULT_TOPOLOGY_TENANT
        finally:
            current_tenant_id.reset(token)

        token = current_tenant_id.set(cast("Any", object()))
        try:
            assert TenantTopologyResolver.tenant_id() == DEFAULT_TOPOLOGY_TENANT
        finally:
            current_tenant_id.reset(token)


class TestSnapshotsFromPayload(_TopologyCase):
    """出口响应解析。"""

    def test_parses_rows_and_defaults(self) -> None:
        """行缺 status 按启用、缺租户与版本按默认。"""
        snapshots = snapshots_from_payload(
            _payload(
                {"domain_key": "identity", "unit_key": "core"},
                {"domain_key": "user", "unit_key": "core", "status": "disabled"},
                tenant_id="",
                version=None,
            )
        )

        assert len(snapshots) == 1
        snapshot = snapshots[0]
        assert snapshot.tenant_id == DEFAULT_TOPOLOGY_TENANT
        assert snapshot.version == 0
        assert snapshot.entries["identity"].enabled is True
        assert snapshot.entries["user"].enabled is False

    def test_invalid_integer_fields_fall_back(self) -> None:
        """租户 / 版本字段非法（不可转整数）回落缺省。"""
        snapshots = snapshots_from_payload(
            _payload({"domain_key": "identity", "unit_key": "core"}, tenant_id="abc", version="x")
        )

        assert snapshots[0].tenant_id == DEFAULT_TOPOLOGY_TENANT
        assert snapshots[0].version == 0

    @pytest.mark.parametrize(
        "payload",
        (
            ["not-a-dict"],
            {"code": 0},
            {"code": 0, "data": {"snapshots": {}}},
            {"code": 0, "data": {"snapshots": ["row"]}},
            {"code": 0, "data": {"snapshots": [{"tenant_id": 0, "version": 1}]}},
            {"code": 0, "data": {"snapshots": [{"rows": ["row"]}]}},
            {"code": 0, "data": {"snapshots": [{"rows": [{"domain_key": "", "unit_key": "core"}]}]}},
        ),
    )
    def test_invalid_payloads_are_rejected(self, payload: object) -> None:
        """非对象 / 缺 data / 缺 snapshots / 元素非对象 / 缺 rows / 行非对象 / 行缺键：目录错误。"""
        with pytest.raises(CatalogError):
            snapshots_from_payload(payload)


class TestTopologyState(_TopologyCase):
    """状态留存恢复与资源释放。"""

    def test_state_captures_and_restores(self) -> None:
        """留存后改写、恢复后回到留存态（含实例身份）。"""
        register_topology_snapshot(_snapshot())
        register_instance_context("identity", ConcurrentStableList(("core",)))
        state = topology_state()

        reset_topology_resolver()
        register_topology_snapshot(_snapshot(tenant_id=99))
        reset_instance_context()

        restore_topology_state(state)

        assert topology_snapshot(DEFAULT_TOPOLOGY_TENANT) is not None
        restored = topology_snapshot(99)
        assert restored is not None
        assert restored.tenant_id == DEFAULT_TOPOLOGY_TENANT
        assert list(instance_units()) == ["core"]

    async def test_resource_release_resets_everything(self) -> None:
        """资源释放：解析器 / 快照 / 实例身份一并复位（幂等）。"""
        register_topology_snapshot(_snapshot())
        register_instance_context("identity", ConcurrentStableList(("core",)))
        register_topology_resolver(TenantTopologyResolver())
        resource = TopologyResolverResource()

        await resource.aclose()
        await resource.aclose()

        assert isinstance(resolve_topology(), DomainLayoutTopologyResolver)
        assert topology_snapshot(DEFAULT_TOPOLOGY_TENANT) is None
        assert not instance_units()

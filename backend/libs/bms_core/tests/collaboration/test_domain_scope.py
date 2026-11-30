"""业务域归属内核与入站域声明判定（Kiwi 3037）。

为什么钉住：域标签（日志 / 指标 / 审计）与入站第一道归属判定都取本模块——域解析错会让审计
记错域，归属判定错会造成「本实例不承载该域却放行」或反之。判据只有两个来源：域登记面与默认
拓扑快照，本模块不得另建第三份域清单。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false

from __future__ import annotations

import pytest

from bms_core.collaboration.domain_scope import (
    DOMAIN_CLAIM,
    DOMAIN_SEPARATOR,
    UNKNOWN_DOMAIN,
    check_domain_attribution,
    claimed_domains,
    domain_of_path,
    domain_of_table,
    domains_of_units,
    enabled_domains,
    instance_domains,
)
from bms_core.collaboration.topology import (
    DEFAULT_TOPOLOGY_TENANT,
    TOPOLOGY_ENTRY_DISABLED,
    TopologyEntry,
    TopologySnapshot,
    register_instance_context,
    register_topology_snapshot,
)
from bms_core.core.concurrent import (
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.exceptions import CatalogError, PermissionError
from bms_core.services.module_registry import (
    CollaborationRecord,
    register_collaboration_records,
    register_domain_services,
)
from bms_core.testing.case import UnitCase
from tests_support.collaboration import isolated_collaboration_catalogs

pytestmark = pytest.mark.kiwi_id(3037)


def _snapshot() -> TopologySnapshot:
    """默认拓扑快照：identity / user 由 core 承载，legacy 停用。

    Returns:
        TopologySnapshot: 默认拓扑（版本 1）。
    """
    return TopologySnapshot(
        tenant_id=DEFAULT_TOPOLOGY_TENANT,
        version=1,
        entries=ConcurrentStableFrozenDict(
            {
                "identity": TopologyEntry(unit_key="core"),
                "user": TopologyEntry(unit_key="core"),
                "legacy": TopologyEntry(unit_key="dom-legacy", status=TOPOLOGY_ENTRY_DISABLED),
            }
        ),
    )


def _capability(*, name: str, domain: str) -> CollaborationRecord:
    """构造一条读能力记录。

    Args:
        name: 能力名。
        domain: 提供方业务域。

    Returns:
        CollaborationRecord: 能力记录。
    """
    return CollaborationRecord(
        name=name,
        domain=domain,
        kind="read",
        contract_version="1.0.0",
        path="/api/v1/x/y",
    )


class _DomainScopeCase(UnitCase):
    """协作域进程级登记隔离。"""

    async def setup_layer(self) -> None:
        """用例前保存并清空协作域登记。"""
        await super().setup_layer()
        self._stack.enter_context(isolated_collaboration_catalogs())

    def install(self) -> None:
        """登记域承载映射与默认拓扑（identity / user 在 core，legacy 停用）。"""
        register_domain_services(
            ConcurrentStableFrozenDict({"identity": "identity", "user": "platform", "legacy": "platform"})
        )
        register_topology_snapshot(_snapshot())


class TestDomainOfPath(_DomainScopeCase):
    """请求路径 → 业务域标签。"""

    def test_registered_domain_segment_is_returned(self) -> None:
        """已登记域段取域标识。"""
        self.install()

        assert domain_of_path("/api/v1/identity/users") == "identity"

    def test_path_without_trailing_segments_is_matched(self) -> None:
        """域段后直接结束（`/api/v1/identity`）也算命中。"""
        self.install()

        assert domain_of_path("/api/v1/identity") == "identity"

    def test_unregistered_domain_segment_falls_back_to_unknown(self) -> None:
        """路径域段未在域登记面：回落未知域。"""
        self.install()

        assert domain_of_path("/api/v1/report/summary") == UNKNOWN_DOMAIN

    def test_non_internal_path_falls_back_to_unknown(self) -> None:
        """外部命名空间路径 / 空路径都不是内部域段形态。"""
        self.install()

        assert domain_of_path("/api/biz/v1/identity/users") == UNKNOWN_DOMAIN
        assert domain_of_path("") == UNKNOWN_DOMAIN


class TestDomainsOfUnits(_DomainScopeCase):
    """部署单元集合 → 已启用业务域。"""

    def test_returns_enabled_domains_of_units(self) -> None:
        """只取启用且由给定单元承载的域（停用域排除）。"""
        self.install()

        domains = domains_of_units(ConcurrentStableFrozenList(("core",)))

        assert list(domains) == ["identity", "user"]

    def test_empty_units_or_missing_snapshot_returns_empty(self) -> None:
        """单元集合为空、或拓扑未装载：返回空集（表示无法判定）。"""
        assert not domains_of_units(ConcurrentStableFrozenList(("core",)))

        self.install()

        assert not domains_of_units(ConcurrentStableFrozenList[str]())

    def test_disabled_domain_is_excluded(self) -> None:
        """停用域即便单元匹配也不出现。"""
        self.install()

        domains = domains_of_units(ConcurrentStableFrozenList(("core", "dom-legacy")))

        assert "legacy" not in domains


class TestInstanceAndEnabledDomains(_DomainScopeCase):
    """本实例承载域与平台启用域。"""

    def test_instance_domains_follow_instance_units(self) -> None:
        """本实例承载域 = 本实例单元 ∩ 拓扑启用域。"""
        self.install()
        register_instance_context("identity", ConcurrentStableList(("core",)))

        assert list(instance_domains()) == ["identity", "user"]

    def test_instance_domains_empty_when_topology_missing(self) -> None:
        """拓扑未装载：本实例承载域为空（入站判定按全启用处理）。"""
        assert not instance_domains()

    def test_enabled_domains_fall_back_to_domain_registry(self) -> None:
        """拓扑未装载时启用域回退域登记面。"""
        register_domain_services(ConcurrentStableFrozenDict({"identity": "identity", "user": "platform"}))

        assert list(enabled_domains()) == ["identity", "user"]

    def test_enabled_domains_prefer_topology(self) -> None:
        """拓扑装载后以拓扑启用域为准（停用域不出现）。"""
        self.install()

        assert list(enabled_domains()) == ["identity", "user"]


class TestClaimedDomains(UnitCase):
    """服务令牌域声明解析。"""

    def test_space_separated_claim_is_split_and_deduplicated(self) -> None:
        """空格分隔字符串：拆分、去空、去重保序。"""
        claimed = claimed_domains(f"identity  user{DOMAIN_SEPARATOR}identity")

        assert list(claimed) == ["identity", "user"]

    def test_sequence_claim_is_normalized(self) -> None:
        """序列形态：逐项去空白后去重保序。"""
        claimed = claimed_domains((" identity ", "user", "identity"))

        assert list(claimed) == ["identity", "user"]

    def test_missing_or_invalid_claim_is_empty(self) -> None:
        """缺失 / 非法形态（数字、None）解析为空集。"""
        assert not claimed_domains(None)
        assert not claimed_domains(123)
        assert DOMAIN_CLAIM == "domains"


class TestCheckDomainAttribution(_DomainScopeCase):
    """入站域归属判定（第一道）。"""

    def test_pass_returns_capability_domain(self) -> None:
        """本实例启用该域且调用方声明该域：判定通过并回显域。"""
        self.install()
        register_instance_context("identity", ConcurrentStableList(("core",)))
        register_collaboration_records((_capability(name="biz.identity.user.read", domain="identity"),))

        domain = check_domain_attribution(
            "biz.identity.user.read",
            ConcurrentStableFrozenList(("identity",)),
            consumer="platform",
        )

        assert domain == "identity"

    def test_domain_not_enabled_in_this_instance_is_rejected(self) -> None:
        """本实例不承载该域：拒绝（403）。"""
        register_domain_services(ConcurrentStableFrozenDict({"identity": "identity", "user": "platform"}))
        register_topology_snapshot(
            TopologySnapshot(
                tenant_id=DEFAULT_TOPOLOGY_TENANT,
                version=1,
                entries=ConcurrentStableFrozenDict({"identity": TopologyEntry(unit_key="core")}),
            )
        )
        register_instance_context("identity", ConcurrentStableList(("core",)))
        register_collaboration_records((_capability(name="biz.user.profile.read", domain="user"),))

        with pytest.raises(PermissionError) as exc:
            check_domain_attribution(
                "biz.user.profile.read",
                ConcurrentStableFrozenList(("user",)),
                consumer="platform",
            )

        self.assert_error(exc.value, code=30001)
        assert exc.value.http_status == 403
        assert "未在本实例启用" in str(exc.value)

    def test_missing_claim_is_rejected(self) -> None:
        """调用方未声明任何域：拒绝并提示升级令牌签发版本。"""
        self.install()
        register_instance_context("identity", ConcurrentStableList(("core",)))
        register_collaboration_records((_capability(name="biz.identity.user.read", domain="identity"),))

        with pytest.raises(PermissionError) as exc:
            check_domain_attribution(
                "biz.identity.user.read",
                ConcurrentStableFrozenList[str](),
                consumer="platform",
            )

        self.assert_error(exc.value, code=30001)
        assert "缺少业务域声明" in str(exc.value)

    def test_claim_mismatch_is_rejected(self) -> None:
        """调用方声明的域不含能力所属域：拒绝并回显已声明集合。"""
        self.install()
        register_instance_context("identity", ConcurrentStableList(("core",)))
        register_collaboration_records((_capability(name="biz.identity.user.read", domain="identity"),))

        with pytest.raises(PermissionError) as exc:
            check_domain_attribution(
                "biz.identity.user.read",
                ConcurrentStableFrozenList(("user",)),
                consumer="platform",
            )

        self.assert_error(exc.value, code=30001)
        assert "未声明业务域" in str(exc.value)
        assert "user" in str(exc.value)

    def test_unregistered_capability_raises_catalog_error(self) -> None:
        """能力未在目录登记：配置漂移，抛目录错误（拒启级）。"""
        self.install()

        with pytest.raises(CatalogError) as exc:
            check_domain_attribution(
                "biz.identity.user.read",
                ConcurrentStableFrozenList(("identity",)),
                consumer="platform",
            )

        assert "能力未登记" in str(exc.value)


class TestDomainOfTable(UnitCase):
    """表 → 业务域（审计域标注）。"""

    def test_registered_table_returns_its_domain(self) -> None:
        """已登记归属的表取其域（`sys_user` 归 user）。"""
        assert domain_of_table("sys_user") == "user"

    def test_unregistered_table_returns_unknown(self) -> None:
        """未登记表回落未知域。"""
        assert domain_of_table("no_such_table_for_kiwi_3037") == UNKNOWN_DOMAIN

    def test_table_without_domain_returns_unknown(self) -> None:
        """登记了归属但不归域（基础设施表）：回落未知域。"""
        assert domain_of_table("sys_outbox") == UNKNOWN_DOMAIN

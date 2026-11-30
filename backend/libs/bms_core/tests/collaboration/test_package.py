"""跨产品协同域包出口与符号一致性（Kiwi 3034）。

为什么钉住：产品仓只经本包取用能力寻址 / 能力分配 / 拓扑引导入口——包出口漏导出会让产品
改按子模块路径硬连，寻址口径就从「一处解析」退化成各产品自拼服务键与地址。
"""

from __future__ import annotations

import importlib

import pytest

from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3034)

_EXPECTED_EXPORTS = (
    "CALL_RESULT_ALLOWED",
    "CALL_RESULT_DENIED",
    "CALL_RESULT_EXPIRED",
    "DEFAULT_TOPOLOGY_TENANT",
    "DEFAULT_UNIT_KEY",
    "DEGRADE_EMPTY",
    "DEGRADE_MODES",
    "DEGRADE_NONE",
    "DEGRADE_STALE",
    "GRANT_VIEW_PATH",
    "GRANT_VIEW_TTL_SECONDS",
    "GROUPED_UNIT_PREFIX",
    "METRIC_CAPABILITY_CALL",
    "METRIC_CAPABILITY_DEGRADE",
    "METRIC_CAPABILITY_DENIED",
    "METRIC_CAPABILITY_GRANT_ACTIVE",
    "METRIC_CAPABILITY_RESOLVE_ERROR",
    "SCOPE_PREFIX",
    "TEMPLATES",
    "TEMPLATE_GROUPED",
    "TEMPLATE_ISOLATED",
    "TEMPLATE_SINGLE",
    "TEMPLATE_UNIT_PREFIX",
    "TOPOLOGY_ENTRY_DISABLED",
    "TOPOLOGY_ENTRY_ENABLED",
    "TOPOLOGY_SNAPSHOT_LIMIT",
    "TOPOLOGY_SNAPSHOT_PATH",
    "WRITE_KINDS",
    "CapabilityEndpoint",
    "CapabilityGrant",
    "CapabilityGrantSource",
    "CapabilityMode",
    "CapabilityTarget",
    "CapabilityUsage",
    "DomainLayoutTopologyResolver",
    "GrantSyncPlan",
    "GrantViewSnapshot",
    "RemoteCapabilityGrantSource",
    "TemplateRow",
    "TenantTopologyResolver",
    "TopologyEntry",
    "TopologyResolver",
    "TopologyResolverResource",
    "TopologySnapshot",
    "TopologyState",
    "bootstrap_remote_capability_grants",
    "bootstrap_remote_topologies",
    "build_capability_request",
    "call_capability",
    "capability_grant_pairs",
    "capability_usage_view",
    "capability_usages",
    "check_capability_access",
    "declare_capability_grants",
    "ensure_grant_view",
    "expand_template",
    "find_capability_usage",
    "find_undeclared_degradations",
    "granted_consumers",
    "granted_scopes",
    "inspect_capability_usages",
    "instance_units",
    "invalidate_capability_grants",
    "is_grant_effective",
    "plan_grant_sync",
    "record_capability_call",
    "register_capability_grant_source",
    "register_capability_usages",
    "register_instance_context",
    "register_topology_resolver",
    "register_topology_snapshot",
    "reset_capability_grants",
    "reset_capability_usages",
    "reset_instance_context",
    "reset_topology_resolver",
    "reset_topology_snapshots",
    "resolve_capability",
    "resolve_for",
    "resolve_topology",
    "restore_topology_state",
    "scope_action_of",
    "snapshots_from_payload",
    "topology_snapshot",
    "topology_state",
    "validate_capability_usages",
    "warm_capability_grant_views",
)

_SUBMODULES = (
    "base",
    "bootstrap",
    "grant",
    "guard",
    "request",
    "resolver",
    "topology",
    "topology_templates",
    "usage",
)


class TestCollaborationPackage(UnitCase):
    """包级出口：导出符号 / 子模块可导入 / 关键取用入口唯一。"""

    def test_all_matches_exported_symbols(self) -> None:
        """`__all__` 与导出集合一致，且每个符号都能取到。"""
        package = importlib.import_module("bms_core.collaboration")

        assert tuple(package.__all__) == _EXPECTED_EXPORTS
        assert len(set(_EXPECTED_EXPORTS)) == len(_EXPECTED_EXPORTS)
        for name in _EXPECTED_EXPORTS:
            assert getattr(package, name) is not None

    def test_submodules_are_importable(self) -> None:
        """九个子模块按包路径可导入。"""
        for name in _SUBMODULES:
            module = importlib.import_module(f"bms_core.collaboration.{name}")

            assert module.__name__ == f"bms_core.collaboration.{name}"

    def test_package_docstring_declares_single_entrypoint(self) -> None:
        """包说明点明「单点入口 + 两段解析 + 三档失败语义」。"""
        package = importlib.import_module("bms_core.collaboration")

        assert package.__doc__ is not None
        assert "唯一" in package.__doc__
        assert "两段解析" in package.__doc__

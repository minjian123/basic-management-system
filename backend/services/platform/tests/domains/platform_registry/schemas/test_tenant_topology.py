"""租户拓扑契约（Kiwi 3335）：行 / 整批写入 / 导出与内部快照。

口径：
- 写入请求**不接收库名**（库由部署单元派生）；`rows` 与 `template` 二选一属服务层校验，
  契约层只约束形态与长度；
- `version` 留空表示「当前版本 + 1」，显式给值须 ≥ 1（回退由服务层判 10003）；
- 内部快照的一行只含解析所需三列（不含 `note` / 审计等运营字段）。
"""

# pyright: reportArgumentType=false, reportCallIssue=false
# 理由：契约用例刻意用字符串化雪花主键、越界长度与未声明字段构造入参，静态类型拒绝这些形态，
# 而它们正是运行期校验要接受 / 拒绝的边界（口径同第 71 批契约用例）。

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableList
from bms_platform.domains.platform_registry.schemas.tenant_topology import (
    TenantTopologyExportResponse,
    TenantTopologyRowRequest,
    TenantTopologyRowResponse,
    TenantTopologyWriteRequest,
    TopologySnapshotItem,
    TopologySnapshotResponse,
    TopologySnapshotRow,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3335)

_NOW = datetime(2026, 12, 2, 3, 4, 5, tzinfo=UTC)


class TestTopologyRowContract(PlatformUnitCase):
    """行响应与行请求。"""

    def test_row_response_serializes_snowflake_as_str(self) -> None:
        """租户主键与记录主键都字符串化。"""
        model = TenantTopologyRowResponse(
            id="1800000000000000001",
            tenant_id="1800000000000000002",
            domain_key="user",
            unit_key="platform-a",
            topology_version=3,
            status="enabled",
            note=None,
            updated_at=_NOW,
        )

        payload = model.model_dump(mode="json")
        assert payload["id"] == "1800000000000000001"
        assert payload["tenant_id"] == "1800000000000000002"
        assert model.tenant_id == 1800000000000000002

    def test_row_request_bounds_and_defaults(self) -> None:
        """域 / 单元 1~64、状态缺省 enabled、说明缺省空串且 ≤255。"""
        request = TenantTopologyRowRequest(domain_key="user", unit_key="platform-a")
        assert request.status == "enabled"
        assert request.note == ""

        with pytest.raises(ValidationError):
            TenantTopologyRowRequest(domain_key="", unit_key="platform-a")
        with pytest.raises(ValidationError):
            TenantTopologyRowRequest(domain_key="user", unit_key="u" * 65)
        with pytest.raises(ValidationError):
            TenantTopologyRowRequest(domain_key="user", unit_key="platform-a", note="n" * 256)


class TestTopologyWriteContract(PlatformUnitCase):
    """整批写入请求。"""

    def test_defaults(self) -> None:
        """缺省：无行、无模板、版本为空（当前版本 + 1）、说明空串。"""
        request = TenantTopologyWriteRequest()

        assert request.rows is None
        assert request.template is None
        assert request.version is None
        assert request.note == ""

    def test_rows_are_insertion_ordered(self) -> None:
        """整批行落插入序集合。"""
        request = TenantTopologyWriteRequest(
            rows=[{"domain_key": "user", "unit_key": "platform-a"}, {"domain_key": "role", "unit_key": "platform-a"}]
        )

        assert isinstance(request.rows, ConcurrentStableList)
        assert [row.domain_key for row in request.rows or ConcurrentStableList()] == ["user", "role"]

    def test_version_lower_bound(self) -> None:
        """显式版本须 ≥ 1。"""
        with pytest.raises(ValidationError):
            TenantTopologyWriteRequest(version=0)

    def test_extra_forbidden(self) -> None:
        """写入请求不接收库名等未声明字段。"""
        with pytest.raises(ValidationError):
            TenantTopologyWriteRequest(rows=[], db_key="tenant_db")


class TestTopologyExportAndSnapshotContract(PlatformUnitCase):
    """导出与内部快照。"""

    def test_export_wraps_rows(self) -> None:
        """导出结构：租户 + 版本 + 行集合。"""
        model = TenantTopologyExportResponse(
            tenant_id="1800000000000000002",
            version=2,
            rows=[
                TenantTopologyRowResponse(
                    id=1,
                    tenant_id=1800000000000000002,
                    domain_key="user",
                    unit_key="platform-a",
                    topology_version=2,
                    status="enabled",
                    note="",
                    updated_at=_NOW,
                )
            ],
        )

        assert isinstance(model.rows, ConcurrentStableList)
        assert model.version == 2

    def test_snapshot_only_keeps_three_columns(self) -> None:
        """内部快照行只有解析三列（运营字段不外发）。"""
        row = TopologySnapshotRow(domain_key="user", unit_key="platform-a", status="enabled")

        assert set(row.model_dump()) == {"domain_key", "unit_key", "status"}
        with pytest.raises(ValidationError):
            TopologySnapshotRow(domain_key="user", unit_key="platform-a", status="enabled", note="x")

    def test_snapshot_default_version_zero(self) -> None:
        """默认版本 0 表示尚未自举。"""
        model = TopologySnapshotResponse(
            default_version=0,
            snapshots=[TopologySnapshotItem(tenant_id="0", version=1, rows=[])],
        )

        payload = model.model_dump(mode="json")
        assert payload["default_version"] == 0
        assert payload["snapshots"][0]["tenant_id"] == "0"
        assert isinstance(model.snapshots, ConcurrentStableList)

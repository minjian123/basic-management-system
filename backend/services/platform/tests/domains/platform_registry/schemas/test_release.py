"""发布清单契约（Kiwi 3333）：雪花两态、集合形态与预检 / 回滚产物。

口径：
- 清单主键 `id` 入参接受字符串、模型内整型、JSON 导出字符串；
- `domains` / `items` / `steps` / `blocked_reasons` 一律插入序并发集合；
- 预检与回滚计划是**计算产物**（不落库），字段只为运维直接读数。
"""

# pyright: reportArgumentType=false, reportCallIssue=false
# 理由：契约用例刻意用字符串化雪花主键、字面量集合与未声明字段构造入参，静态类型拒绝这些形态，
# 而它们正是运行期校验要接受 / 拒绝的边界（口径同第 71 批契约用例）。

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableList
from bms_platform.domains.platform_registry.schemas.release import (
    ReleaseCheckItemResponse,
    ReleaseDomainEntryResponse,
    ReleaseManifestListResponse,
    ReleaseManifestResponse,
    ReleasePrecheckResponse,
    RollbackPlanResponse,
    RollbackStepResponse,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3333)

_NOW = datetime(2026, 12, 2, 3, 4, 5, tzinfo=UTC)

_ENTRY = {
    "domain_key": "user",
    "service_key": "platform",
    "service_version": "0.1.0",
    "contract_version": "0.1.0",
    "schema_revision": None,
    "note": "首次发布",
}


class TestReleaseManifestContract(PlatformUnitCase):
    """清单快照与明细。"""

    def test_manifest_serializes_snowflake_as_str(self) -> None:
        """主键字符串化，明细落插入序集合。"""
        model = ReleaseManifestResponse(
            id="1800000000000000001",
            unit_key="platform-a",
            tenant_scope=0,
            manifest_version=3,
            topology_version=2,
            status="released",
            released_at=_NOW,
            rolled_back_from=None,
            note="",
            domains=[ReleaseDomainEntryResponse(**_ENTRY)],
        )

        payload = model.model_dump(mode="json")
        assert payload["id"] == "1800000000000000001"
        assert model.id == 1800000000000000001
        assert isinstance(model.domains, ConcurrentStableList)
        assert payload["domains"][0]["domain_key"] == "user"

    def test_nullable_revision_allowed(self) -> None:
        """无表结构的域 `schema_revision` 为空。"""
        entry = ReleaseDomainEntryResponse(**_ENTRY)

        assert entry.schema_revision is None

    def test_list_wraps_collection(self) -> None:
        """数组形态用插入序集合包装。"""
        model = ReleaseManifestListResponse(
            items=[
                ReleaseManifestResponse(
                    id=1,
                    unit_key="platform-a",
                    tenant_scope=0,
                    manifest_version=1,
                    topology_version=1,
                    status="released",
                    released_at=_NOW,
                    rolled_back_from=None,
                    note="",
                    domains=[],
                )
            ]
        )

        assert isinstance(model.items, ConcurrentStableList)
        assert model.model_dump(mode="json")["items"][0]["manifest_version"] == 1

    def test_extra_forbidden(self) -> None:
        """未声明字段拒收。"""
        with pytest.raises(ValidationError):
            ReleaseDomainEntryResponse(**_ENTRY, extra_field=1)


class TestReleasePrecheckContract(PlatformUnitCase):
    """预检结论。"""

    def test_precheck_carries_entries_and_items(self) -> None:
        """预检同时带「将写入的明细」与「逐项结论」。"""
        model = ReleasePrecheckResponse(
            unit_key="platform-a",
            tenant_scope=0,
            manifest_version=2,
            topology_version=1,
            passed=False,
            entries=[ReleaseDomainEntryResponse(**_ENTRY)],
            items=[ReleaseCheckItemResponse(key="unit_complete", title="单元完整", passed=False, detail="缺域")],
        )

        payload = model.model_dump(mode="json")
        assert payload["passed"] is False
        assert payload["items"][0]["key"] == "unit_complete"
        assert isinstance(model.entries, ConcurrentStableList)


class TestRollbackPlanContract(PlatformUnitCase):
    """回滚计划。"""

    def test_plan_collections_and_flags(self) -> None:
        """步骤与阻断原因都是集合；`executable` 与阻断原因互为反义（业务语义）。"""
        model = RollbackPlanResponse(
            unit_key="platform-a",
            tenant_scope=0,
            from_version=3,
            to_version=2,
            requires_confirmation=True,
            executable=False,
            steps=[RollbackStepResponse(domain_key="user", from_revision="rev-3", to_revision="rev-2")],
            blocked_reasons=["结构回退需人工确认"],
        )

        payload = model.model_dump(mode="json")
        assert payload["requires_confirmation"] is True
        assert payload["blocked_reasons"] == ["结构回退需人工确认"]
        assert isinstance(model.steps, ConcurrentStableList)

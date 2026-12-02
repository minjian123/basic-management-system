"""发布清单数据形态（Kiwi 3338）：条目 / 快照的字段拷贝与预检 / 回滚判定。

`dto.py` 是域内不可变数据形态：只做「行 → 快照」字段拷贝与纯计算判定，不查询、不写库。故本文件的
用例**不连库**（内存里构造 ORM 行即可），要锁住的是三件事：

- 字段保真：行的可空列（`note` / `schema_revision` / `rolled_back_from`）按契约归一；
- 判定口径：预检「全部通过才算通过」、回滚「revision 不同即需回退」「有阻断即不可执行」；
- 明细归属：明细行没有 `service_key` 列，条目该字段恒为空串（不臆造）。
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.models.platform.release_manifest import SysReleaseManifest, SysReleaseManifestDomain
from bms_platform.domains.platform_registry.dto import (
    ReleaseCheckItem,
    ReleaseDomainEntry,
    ReleaseManifestSnapshot,
    ReleasePrecheckResult,
    RollbackPlan,
    RollbackStep,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3338)

_MOMENT = datetime(2026, 12, 2, 3, 4, 5, tzinfo=UTC)


def _manifest_row(**overrides: object) -> SysReleaseManifest:
    """构造发布主表行（内存对象，不落库）。

    Args:
        **overrides: 覆盖字段。

    Returns:
        SysReleaseManifest: 主表行。
    """
    return SysReleaseManifest(
        id=overrides.get("id", 11),
        unit_key=overrides.get("unit_key", "unit-a"),
        tenant_scope=overrides.get("tenant_scope", 0),
        manifest_version=overrides.get("manifest_version", 3),
        topology_version=overrides.get("topology_version", 2),
        status=overrides.get("status", "released"),
        released_at=overrides.get("released_at", _MOMENT),
        rolled_back_from=overrides.get("rolled_back_from"),
        note=overrides.get("note"),
    )


def _domain_row(**overrides: object) -> SysReleaseManifestDomain:
    """构造发布明细行（内存对象，不落库）。

    Args:
        **overrides: 覆盖字段。

    Returns:
        SysReleaseManifestDomain: 明细行。
    """
    return SysReleaseManifestDomain(
        mid=overrides.get("mid", 11),
        domain_key=overrides.get("domain_key", "notification"),
        service_version=overrides.get("service_version", "0.1.0"),
        contract_version=overrides.get("contract_version", "0.2.0"),
        schema_revision=overrides.get("schema_revision", "rev-1"),
        status=overrides.get("status", "released"),
        note=overrides.get("note"),
    )


class TestReleaseDomainEntry(PlatformUnitCase):
    """域明细条目。"""

    def test_from_model_copies_fields(self) -> None:
        """字段逐个拷贝；明细表无服务列，`service_key` 恒为空串。"""
        entry = ReleaseDomainEntry.from_model(_domain_row())

        assert entry.domain_key == "notification"
        assert entry.service_key == ""
        assert entry.service_version == "0.1.0"
        assert entry.contract_version == "0.2.0"
        assert entry.schema_revision == "rev-1"
        assert entry.note == ""

    def test_from_model_keeps_null_revision_and_note(self) -> None:
        """可空列 `schema_revision` 保空、`note` 归一为空串。"""
        entry = ReleaseDomainEntry.from_model(_domain_row(schema_revision=None))

        assert entry.schema_revision is None
        assert entry.note == ""


class TestReleaseManifestSnapshot(PlatformUnitCase):
    """发布快照。"""

    def test_from_models_copies_header_and_domains(self) -> None:
        """主表字段 + 明细清单一起拷贝，`note` 的 NULL 归一为空串。"""
        domains = ConcurrentStableList(
            (
                ReleaseDomainEntry.from_model(_domain_row()),
                ReleaseDomainEntry.from_model(_domain_row(domain_key="user")),
            )
        )

        snapshot = ReleaseManifestSnapshot.from_models(_manifest_row(), domains)

        assert snapshot.id == 11
        assert snapshot.unit_key == "unit-a"
        assert snapshot.tenant_scope == 0
        assert snapshot.manifest_version == 3
        assert snapshot.topology_version == 2
        assert snapshot.status == "released"
        assert snapshot.released_at == _MOMENT
        assert snapshot.rolled_back_from is None
        assert snapshot.note == ""
        assert [entry.domain_key for entry in snapshot.domains] == ["notification", "user"]

    def test_from_models_keeps_rollback_source(self) -> None:
        """回滚行保留来源主键与说明（历史可追溯）。"""
        snapshot = ReleaseManifestSnapshot.from_models(
            _manifest_row(status="rolled_back", rolled_back_from=7, note="回滚到批次 2"),
            ConcurrentStableList(),
        )

        assert snapshot.rolled_back_from == 7
        assert snapshot.note == "回滚到批次 2"
        assert list(snapshot.domains) == []


class TestReleasePrecheckResult(PlatformUnitCase):
    """预检结论。"""

    def _result(self, *passed: bool) -> ReleasePrecheckResult:
        """按逐项通过标记构造预检结论。

        Args:
            *passed: 每项的通过标记。

        Returns:
            ReleasePrecheckResult: 预检结论。
        """
        items = ConcurrentStableList(
            ReleaseCheckItem(key=f"check-{index}", title=f"校验 {index}", passed=flag, detail="")
            for index, flag in enumerate(passed)
        )
        return ReleasePrecheckResult(
            unit_key="unit-a",
            tenant_scope=0,
            manifest_version=3,
            topology_version=2,
            entries=ConcurrentStableList(),
            items=items,
        )

    def test_passed_requires_all_items(self) -> None:
        """全部项通过才算整体通过。"""
        assert self._result(True, True).passed is True
        assert self._result(True, False).passed is False

    def test_failures_returns_only_failed(self) -> None:
        """失败项清单只含未通过项，顺序保持。"""
        failures = self._result(True, False, False).failures()

        assert [item.key for item in failures] == ["check-1", "check-2"]

    def test_failures_empty_when_all_passed(self) -> None:
        """全部通过时失败项为空清单。"""
        assert list(self._result(True).failures()) == []


class TestRollbackPlan(PlatformUnitCase):
    """回滚步骤与计划。"""

    def _plan(self, steps: ConcurrentStableList[RollbackStep], blocked: ConcurrentStableList[str]) -> RollbackPlan:
        """构造回滚计划（快照字段对本文件断言不参与）。

        Args:
            steps: 逐域步骤。
            blocked: 阻断原因。

        Returns:
            RollbackPlan: 回滚计划。
        """
        snapshot = ReleaseManifestSnapshot.from_models(_manifest_row(), ConcurrentStableList())
        return RollbackPlan(
            unit_key="unit-a", tenant_scope=0, source=snapshot, target=snapshot, steps=steps, blocked_reasons=blocked
        )

    def test_step_changes_only_when_revision_differs(self) -> None:
        """结构 revision 相同即无需回退；不同（含一侧为空）即需回退。"""
        assert RollbackStep(domain_key="user", from_revision="r1", to_revision="r1").changes is False
        assert RollbackStep(domain_key="user", from_revision="r1", to_revision="r2").changes is True
        assert RollbackStep(domain_key="user", from_revision=None, to_revision="r2").changes is True

    def test_requires_confirmation_when_any_step_changes(self) -> None:
        """任一域需要结构回退即需人工确认。"""
        same = ConcurrentStableList((RollbackStep(domain_key="user", from_revision="r1", to_revision="r1"),))
        changed = ConcurrentStableList(
            (
                RollbackStep(domain_key="user", from_revision="r1", to_revision="r1"),
                RollbackStep(domain_key="role", from_revision="r2", to_revision="r1"),
            )
        )

        assert self._plan(same, ConcurrentStableList()).requires_confirmation is False
        assert self._plan(changed, ConcurrentStableList()).requires_confirmation is True

    def test_executable_depends_on_blocked_reasons(self) -> None:
        """无阻断原因即可执行，有阻断即不可执行。"""
        steps = ConcurrentStableList((RollbackStep(domain_key="user", from_revision="r1", to_revision="r2"),))

        assert self._plan(steps, ConcurrentStableList()).executable is True
        assert self._plan(steps, ConcurrentStableList(("目标发布缺域",))).executable is False

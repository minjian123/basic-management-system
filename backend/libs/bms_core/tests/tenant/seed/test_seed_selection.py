"""选种与强制前置判定（Kiwi 3534）：退 3 的可兑现性校验。

`--require` 不在集合 / 依赖不在集合 / 筛不到任何种子 → `SeedPrecheckError`（CLI 退 3）；
参数名写错仍由 `ParamError` 归退 64。
"""

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.exceptions import ParamError
from bms_core.services.module_registry import SeedRecord
from bms_core.tenant.seed.orchestrator import SeedPrecheckError, select_seeds
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3534)


def _record(
    name: str,
    *,
    after: ConcurrentStableList[str] | None = None,
    environments: ConcurrentStableList[str] | None = None,
    owner_level: str = "platform",
    source: str = "",
) -> SeedRecord:
    """构造最小种子声明。"""
    return SeedRecord(
        name=name,
        module="m",
        entry="e",
        service="platform",
        db_key="platform_platform",
        owner_level=owner_level,
        source=source,
        environments=ConcurrentStableFrozenList(environments or ConcurrentStableList(("dev",))),
        after=ConcurrentStableFrozenList(after or ConcurrentStableList()),
    )


class TestSeedSelection(UnitCase):
    """选种与强制前置的失败分支。"""

    def test_empty_selection_is_precheck_error(self) -> None:
        """环境筛不到种子 → `SeedPrecheckError`（退 3）。"""
        with pytest.raises(SeedPrecheckError, match="选种结果为空"):
            select_seeds(
                ConcurrentStableList((_record("seed-a"),)),
                only=ConcurrentStableList(),
                skip=ConcurrentStableList(),
                require=ConcurrentStableList(),
                environment="prod",
            )

    def test_unknown_seed_name_is_param_error(self) -> None:
        """`--only` 写错名字仍是参数错误（退 64）。"""
        with pytest.raises(ParamError, match="引用了不存在的种子") as exc:
            select_seeds(
                ConcurrentStableList((_record("seed-a"),)),
                only=ConcurrentStableList(("missing",)),
                skip=ConcurrentStableList(),
                require=ConcurrentStableList(),
            )
        assert not isinstance(exc.value, SeedPrecheckError)

    def test_require_not_selected_is_precheck_error(self) -> None:
        """`--require` 的目标不在本批 → `SeedPrecheckError`。"""
        with pytest.raises(SeedPrecheckError, match="不在执行集合内"):
            select_seeds(
                ConcurrentStableList((_record("seed-a"),)),
                only=ConcurrentStableList(),
                skip=ConcurrentStableList(("seed-a",)),
                require=ConcurrentStableList(("seed-a",)),
            )

    def test_require_dependency_not_selected_is_precheck_error(self) -> None:
        """`--require` 的依赖不在本批 → `SeedPrecheckError`（强制前置须可兑现）。"""
        records = ConcurrentStableList(
            (
                _record("seed-a", after=ConcurrentStableList(("seed-b",))),
                _record("seed-b"),
            )
        )
        with pytest.raises(SeedPrecheckError, match="依赖的种子不在执行集合内"):
            select_seeds(
                records,
                only=ConcurrentStableList(("seed-a",)),
                skip=ConcurrentStableList(),
                require=ConcurrentStableList(("seed-a",)),
            )

    def test_with_demo_selects_demo_source_in_prod(self) -> None:
        """`with_demo` 只放行来源 `demo` 的种子（非演示的 dev-only 种子仍被环境过滤）。"""
        records = ConcurrentStableList(
            (
                _record("demo-tenant", source="demo"),
                _record("seed-dev-only", environments=ConcurrentStableList(("dev",))),
            )
        )
        selected = select_seeds(
            records,
            only=ConcurrentStableList(),
            skip=ConcurrentStableList(),
            require=ConcurrentStableList(),
            environment="prod",
            with_demo=True,
        )
        assert [record.name for record in selected] == ["demo-tenant"]

    def test_owner_level_and_db_kind_filters(self) -> None:
        """库类别 / 归属层级筛选按声明生效。"""
        records = ConcurrentStableList(
            (
                _record("seed-a", owner_level="platform"),
                _record("seed-b", owner_level="service"),
            )
        )
        selected = select_seeds(
            records,
            only=ConcurrentStableList(),
            skip=ConcurrentStableList(),
            require=ConcurrentStableList(),
            owner_levels=ConcurrentStableList(("service",)),
            db_kinds=ConcurrentStableList(("platform",)),
        )
        assert [record.name for record in selected] == ["seed-b"]

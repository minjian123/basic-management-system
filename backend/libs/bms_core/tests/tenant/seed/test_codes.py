"""平台通用码种子（07B `02_07`）：按注册表 `kind = codes` 声明落地业务码与权限码。

为什么这层要测：产品权限码的数据归**平台库**，只由平台执行；派生规则（权限码 → 业务码 + 动作码）、
幂等（同值跳过）与冲突（异名即拒）都在这里，写偏了要么产品码落不进去，要么静默覆盖运维数据。

口径：落库用例走**共享测试库 + 唯一命名空间**（业务码取 `ns.prefix`），不建库、不删表、
不清理他人数据；动作码复用共享库已播种的全局动作字典。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
)
from bms_core.core.exceptions import ParamError
from bms_core.models.platform.permission_meta import SysAction, SysBusiness, SysPermission
from bms_core.services.module_registry import (
    CollaborationKind,
    CollaborationRecord,
    ProductRecord,
    register_collaboration_records,
    register_product_records,
    reset_collaboration_records,
    reset_product_records,
)
from bms_core.tenant.seed import codes
from bms_core.tenant.seed import menu as menu_seed
from bms_core.tenant.seed.contract import ExpectedRow
from bms_core.testing.case import DbCase, UnitCase

pytestmark = pytest.mark.kiwi_id(3516)

_DEFAULT_ACTIONS: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(("query", "create"))
"""默认动作码（共享库全局动作字典的既有值，不新建动作）。"""


def _reset_views() -> None:
    """复位进程级能力与产品档案视图（用例自清理，不污染同进程其他用例）。"""
    reset_collaboration_records()
    reset_product_records()


def _code_record(
    *,
    product_key: str,
    business_code: str = "",
    actions: ConcurrentStableFrozenList[str] | None = None,
) -> CollaborationRecord:
    """造一条 `kind = codes` 的能力声明。

    Args:
        product_key: 声明方产品键（同时作为能力名唯一段）。
        business_code: 业务码（空表示取 `product_key`）。
        actions: 动作码清单（空取默认动作码）。

    Returns:
        CollaborationRecord: 能力记录。
    """
    business = business_code or product_key
    effective = _DEFAULT_ACTIONS if actions is None else actions
    return CollaborationRecord(
        name=f"{product_key}.codes",
        domain=product_key,
        kind=CollaborationKind.CODES,
        contract_version="0.1.0",
        product_key=product_key,
        permission_codes=ConcurrentStableFrozenList(f"{business}:{action}" for action in effective),
    )


def _register_codes(
    *,
    product_key: str,
    name: str,
    business_code: str = "",
    actions: ConcurrentStableFrozenList[str] | None = None,
) -> None:
    """登记产品档案与码声明（进程级视图）。

    Args:
        product_key: 产品键。
        name: 产品显示名。
        business_code: 业务码（空取产品键）。
        actions: 动作码清单（空取默认）。
    """
    register_product_records((ProductRecord(product_key=product_key, name=name),))
    register_collaboration_records(
        (_code_record(product_key=product_key, business_code=business_code, actions=actions),)
    )


class TestDerivation(UnitCase):
    """派生规则：权限码 → （业务码, 动作码），显示名取产品档案。"""

    def setup_method(self) -> None:
        """清空能力与产品档案视图。"""
        _reset_views()

    def teardown_method(self) -> None:
        """用例结束复位视图。"""
        _reset_views()

    def test_platform_action_dictionary_covers_message_verbs(self) -> None:
        """平台全局动作字典含消息域通用动词（`publish` / `consume` / `rpc`）。

        产品只声明权限码，动作码必须已在平台字典里；缺一个就会让通用码种子整体回滚。
        """
        actions = {code for code, _zh, _en in menu_seed.action_seeds()}

        assert {"publish", "consume", "rpc"} <= actions

    def test_derive_business_and_actions(self) -> None:
        """`{前缀}:query|create` 派生出业务码与两个动作码，显示名取产品档案。"""
        _register_codes(product_key=self.ns.prefix, name=f"{self.ns.prefix} 产品")

        derived = codes.code_businesses()

        assert [(item.code, item.name) for item in derived] == [(self.ns.prefix, f"{self.ns.prefix} 产品")]
        assert list(derived[0].actions) == ["query", "create"]

    def test_malformed_permission_code_rejected(self) -> None:
        """权限码缺分隔符 → `ParamError`（声明形态非法，不猜）。"""
        record = _code_record(product_key=self.ns.prefix)
        register_collaboration_records(
            (
                CollaborationRecord(
                    name=record.name,
                    domain=record.domain,
                    kind=record.kind,
                    contract_version=record.contract_version,
                    product_key=record.product_key,
                    permission_codes=ConcurrentStableFrozenList(("bad",)),
                ),
            )
        )

        with pytest.raises(ParamError, match="权限码形态非法"):
            codes.code_businesses()

    def test_duplicate_action_code_is_deduped(self) -> None:
        """同一业务码下重复声明同一动作码 → 动作集合只保留一份（幂等派生）。"""
        _register_codes(
            product_key=self.ns.prefix,
            name=f"{self.ns.prefix} 产品",
            actions=ConcurrentStableFrozenList(("query", "query")),
        )

        derived = codes.code_businesses()

        assert list(derived[0].actions) == ["query"]

    def test_conflicting_display_name_rejected(self) -> None:
        """同一业务码被两个产品以不同显示名声明 → `ParamError`（目录拒绝择一）。"""
        shared = f"{self.ns.prefix}shared"
        _register_codes(product_key=f"{self.ns.prefix}a", name="甲产品", business_code=shared)
        _register_codes(product_key=f"{self.ns.prefix}b", name="乙产品", business_code=shared)

        with pytest.raises(ParamError, match="不同显示名"):
            codes.code_businesses()

    def test_expected_rows_follow_declaration(self) -> None:
        """`expected_rows()` 与派生结果一致（业务码一行，供冲突预检）。"""
        _register_codes(product_key=self.ns.prefix, name=f"{self.ns.prefix} 产品")

        rows = codes.expected_rows()

        assert len(rows) == 1
        row: ExpectedRow = rows[0]
        assert row.table == "sys_business"
        assert row.key == ConcurrentStableFrozenDict({"code": self.ns.prefix})
        assert row.values == ConcurrentStableFrozenDict({"name": f"{self.ns.prefix} 产品"})

    def test_disabled_capability_is_ignored(self) -> None:
        """停用的码声明不落库（status 非 enabled 即跳过）。"""
        record = _code_record(product_key=self.ns.prefix)
        register_collaboration_records(
            (
                CollaborationRecord(
                    name=record.name,
                    domain=record.domain,
                    kind=record.kind,
                    contract_version=record.contract_version,
                    product_key=record.product_key,
                    permission_codes=record.permission_codes,
                    status="disabled",
                ),
            )
        )

        assert not len(codes.code_businesses())


class TestSeedEntry(DbCase):
    """入口写入：业务码 + 权限码（幂等 / 冲突 / 动作码缺失），走共享库命名空间隔离。"""

    def setup_method(self) -> None:
        """清空能力与产品档案视图。"""
        _reset_views()

    def teardown_method(self) -> None:
        """用例结束复位视图。"""
        _reset_views()

    async def _add_action(self) -> str:
        """造本用例命名空间的全局动作码（唯一命名空间，不清理他人数据）。

        Returns:
            str: 动作码。
        """
        code = f"{self.ns.prefix}act"
        self.db.add(SysAction(code=code, name=code, status="enabled"))
        await self.db.flush()
        return code

    async def _count_business(self) -> int:
        """统计本用例命名空间的业务码行数。

        Returns:
            int: 行数。
        """
        count = (
            await self.db.execute(
                select(func.count()).select_from(SysBusiness).where(SysBusiness.code == self.ns.prefix)
            )
        ).scalar_one()
        return int(count)

    async def _count_permissions(self, business_id: int) -> int:
        """统计该业务码下的权限码行数。

        Args:
            business_id: 业务码主键。

        Returns:
            int: 行数。
        """
        count = (
            await self.db.execute(
                select(func.count()).select_from(SysPermission).where(SysPermission.business_id == business_id)
            )
        ).scalar_one()
        return int(count)

    async def test_writes_business_and_permissions(self) -> None:
        """首次写入：业务码一行 + 声明的权限码一行。"""
        action = await self._add_action()
        _register_codes(
            product_key=self.ns.prefix,
            name=f"{self.ns.prefix} 产品",
            actions=ConcurrentStableFrozenList((action,)),
        )

        await codes.seed_product_codes_entry(self.db, ConcurrentStableDict())
        await self.db.flush()

        business = (await self.db.execute(select(SysBusiness).where(SysBusiness.code == self.ns.prefix))).scalar_one()
        assert business.name == f"{self.ns.prefix} 产品"
        assert await self._count_permissions(int(business.id)) == 1

    async def test_is_idempotent(self) -> None:
        """重复执行幂等：不再新增业务码与权限码。"""
        action = await self._add_action()
        _register_codes(
            product_key=self.ns.prefix,
            name=f"{self.ns.prefix} 产品",
            actions=ConcurrentStableFrozenList((action,)),
        )
        await codes.seed_product_codes_entry(self.db, ConcurrentStableDict())
        await self.db.flush()
        business = (await self.db.execute(select(SysBusiness).where(SysBusiness.code == self.ns.prefix))).scalar_one()
        before = await self._count_permissions(int(business.id))

        await codes.seed_product_codes_entry(self.db, ConcurrentStableDict())
        await self.db.flush()

        assert await self._count_business() == 1
        assert await self._count_permissions(int(business.id)) == before

    async def test_rejects_conflicting_business_name(self) -> None:
        """业务码已存在且名称不同 → `ParamError`（不覆盖运维数据）。"""
        _register_codes(product_key=self.ns.prefix, name=f"{self.ns.prefix} 产品")
        self.db.add(SysBusiness(code=self.ns.prefix, name="被改过的名字", status="enabled"))
        await self.db.flush()

        with pytest.raises(ParamError, match="已存在且名称不同"):
            await codes.seed_product_codes_entry(self.db, ConcurrentStableDict())

    async def test_missing_action_is_created(self) -> None:
        """产品声明的动词不在平台字典时：由本种子补建动作码（幂等自愈，不整体回滚）。"""
        action = f"{self.ns.prefix}act"
        _register_codes(
            product_key=self.ns.prefix,
            name=f"{self.ns.prefix} 产品",
            actions=ConcurrentStableFrozenList((action,)),
        )

        await codes.seed_product_codes_entry(self.db, ConcurrentStableDict())
        await self.db.flush()

        created = (await self.db.execute(select(SysAction).where(SysAction.code == action))).scalar_one()
        assert created.name == action
        business = (await self.db.execute(select(SysBusiness).where(SysBusiness.code == self.ns.prefix))).scalar_one()
        assert await self._count_permissions(int(business.id)) == 1

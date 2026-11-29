"""可直用字典表数据源（Kiwi 2775）：标准列映射、启用与软删过滤、排序、多语言三级回退。

为什么钉住：这是「配置数据出口标识 + 物理表」即可直接用的实现类，各项目靠继承改列名映射复用它。
三条口径必须成立：① 只取启用且未软删行并按 `sort` / `id` 排序（否则下拉框乱序或出现停用项）；
② 列缺失时降级而不是炸（`label` / `code` 回落 `value`，`value` 缺失返回空）；
③ 多语言按「请求语言 → 系统默认语言 → 主表列」三级回退（缺一层就退回原文，不能显示空）。
"""
# pyright: reportArgumentType=false, reportAssignmentType=false, reportAttributeAccessIssue=false, reportCallIssue=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

import pytest
from sqlalchemy import Column, MetaData, String, Table, select

from bms_core.config.models import SysConfig
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.db.engine import EngineFactory
from bms_core.db.registry import EngineRegistry
from bms_core.dict.table import DictColumnMapping, DictI18nSpec, DictTableDataSource, DictTableScope
from bms_core.i18n.base import DEFAULT_LOCALE
from bms_core.models.base import SnowflakeId
from bms_core.models.platform.menu_form import SysMenu, SysMenuI18n
from bms_core.testing.case import DbCase

pytestmark = pytest.mark.kiwi_id(2775)


def _settings() -> Settings:
    """构造指向测试租户库的配置（真引擎、真会话；地址取测试基座提供者）。

    Returns:
        Settings: 应用配置。
    """
    from bms_core.testing.case import _providers  # pyright: ignore[reportPrivateUsage]

    platform_url = _providers().db_url("platform")
    return Settings.model_validate(
        {
            "database": {
                "platform": {"url": platform_url},
                "tenants": {"url": _providers().db_url("tenant")},
                "archive": {"url": platform_url},
            }
        }
    )


_MAPPING = DictColumnMapping(value="path", label="name", code="path")


class _TableCase(DbCase):
    """公共前置：真引擎注册表 + 命名空间化的菜单行（菜单表属平台库）。"""

    db_kind = "platform"

    async def setup_layer(self) -> None:
        """建注册表并记录本用例的落点。"""
        await super().setup_layer()
        self.registry = EngineRegistry(EngineFactory(_settings()))
        self.paths: ConcurrentStableList[str] = ConcurrentStableList()

    async def cleanup_layer(self) -> None:
        """软删本用例造的菜单与附表行。"""
        menu_ids = [row.id for row in (await self.db.execute(self._menus())).scalars().all()]
        if menu_ids:
            i18n_statement = select(SysMenuI18n).where(
                SysMenuI18n.menu_id.in_(menu_ids), SysMenuI18n.deleted_at.is_(None)
            )
            for row in (await self.db.execute(i18n_statement)).scalars().all():
                row.soft_delete()
            for row in (await self.db.execute(self._menus())).scalars().all():
                row.soft_delete()
            await self.db.commit()
        await self.registry.aclose()
        await super().cleanup_layer()

    def _menus(self) -> object:
        """本用例菜单行的查询语句。

        Returns:
            object: 查询语句。
        """
        return select(SysMenu).where(SysMenu.path.in_(tuple(self.paths) or ("/none",)), SysMenu.deleted_at.is_(None))

    async def seed_menu(self, suffix: str, *, name: str, sort: int, status: str = "enabled") -> SysMenu:
        """写入一行菜单。

        Args:
            suffix: 路径后缀。
            name: 菜单名（主表文案）。
            sort: 排序值。
            status: 状态。

        Returns:
            SysMenu: 行。
        """
        path = f"/{self.ns.prefix}/{suffix}"
        self.paths.add(path)
        row = SysMenu(name=name, path=path, parent_id=0, sort=sort, status=status)
        self.db.add(row)
        await self.db.commit()
        return row

    async def seed_i18n(self, row: SysMenu, locale: str, name: str) -> SysMenuI18n:
        """写入一行菜单名附表。

        Args:
            row: 菜单行。
            locale: 语言标识。
            name: 该语言文案。

        Returns:
            SysMenuI18n: 附表行。
        """
        i18n_row = SysMenuI18n(menu_id=row.id, locale=locale, name=name)
        self.db.add(i18n_row)
        await self.db.commit()
        return i18n_row

    def source(self, **overrides: object) -> DictTableDataSource:
        """构造字典表数据源。

        Args:
            **overrides: 构造参数覆盖。

        Returns:
            DictTableDataSource: 数据源。
        """
        options: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {
                "engines": self.registry,
                "data_source": f"{self.ns.prefix}.menu",
                "table": SysMenu.__table__,
                "mapping": _MAPPING,
                "db_scope": DictTableScope.PLATFORM.value,
            }
        )
        options.update(overrides)
        return DictTableDataSource(**dict(options))


class TestLoad(_TableCase):
    """取数：列映射、启用与软删过滤、排序、缺列降级。"""

    async def test_loads_enabled_rows_sorted_by_sort_then_id(self) -> None:
        """只取启用未软删行，按 `sort` 升序（同值按主键）。"""
        late = await self.seed_menu("b", name="后", sort=20)
        await self.seed_menu("a", name="前", sort=10)
        await self.seed_menu("disabled", name="停用", sort=1, status="disabled")
        await self.seed_menu("deleted", name="已删", sort=2)
        deleted = (await self.db.execute(select(SysMenu).where(SysMenu.path == self.paths[-1]))).scalar_one()
        deleted.soft_delete()
        await self.db.commit()

        items = await self.source().load("role", DEFAULT_LOCALE)

        mine = [item for item in items if item.value in self.paths]
        assert [item.label for item in mine] == ["前", "后"]
        assert [item.value for item in mine] == [self.paths[1], late.path]
        assert all(item.status == "enabled" for item in mine)

    async def test_missing_value_column_returns_empty(self) -> None:
        """缺 `value` 列（缺省映射指向不存在的 `code`）时直接返回空，不查库。"""
        items = await self.source(mapping=DictColumnMapping()).load("role", DEFAULT_LOCALE)

        assert list(items) == []

    async def test_label_and_code_fall_back_to_value_column(self) -> None:
        """`label` / `code` 列缺失时回落 `value` 列。"""
        await self.seed_menu("a", name="前", sort=1)

        items = await self.source(mapping=DictColumnMapping(value="path", label="nope", code="nope")).load(
            "role", DEFAULT_LOCALE
        )

        mine = [item for item in items if item.value == self.paths[0]]
        assert [(item.value, item.label, item.code) for item in mine] == [(self.paths[0], self.paths[0], self.paths[0])]

    async def test_platform_scope_reads_platform_database(self) -> None:
        """`db_scope=platform` 走本服务平台库（菜单表属平台库，读得到同一批行）。"""
        await self.seed_menu("a", name="前", sort=1)

        items = await self.source().load("role", DEFAULT_LOCALE)

        assert [item.label for item in items if item.value == self.paths[0]] == ["前"]
        assert DictTableScope.TENANT.value == "tenant"

    async def test_mapping_override_through_subclass(self) -> None:
        """继承覆写 `mapping()` 即改变列映射（可直用 / 可继承的落点）。"""

        class _Custom(DictTableDataSource):
            def mapping(self) -> DictColumnMapping:
                """改用路径作标签。"""
                return DictColumnMapping(value="path", label="path", code="path")

        await self.seed_menu("a", name="前", sort=1)
        source = _Custom(
            engines=self.registry,
            data_source=f"{self.ns.prefix}.custom",
            table=SysMenu.__table__,
            db_scope=DictTableScope.PLATFORM.value,
        )

        items = await source.load("role", DEFAULT_LOCALE)

        assert [item.label for item in items if item.value == self.paths[0]] == [self.paths[0]]

    async def test_row_to_item_normalises_values(self) -> None:
        """行归一：空值转空串、上级非正转顶层、状态缺省启用。"""
        row = ConcurrentStableDict({"id": "abc", "value": None, "label": None, "code": 5, "parent_id": 0})
        item = self.source().row_to_item(row)

        assert (item.id, item.value, item.label, item.code) == (0, "", "", "5")
        assert (item.parent_id, item.status, item.color) == (None, "enabled", None)

    async def test_row_to_item_handles_boolean_id_and_absent_parent(self) -> None:
        """布尔主键归 0；上级缺键按顶层（不抛 `TypeError`）。"""
        row = ConcurrentStableDict({"id": True, "value": "v", "label": "甲"})

        item = self.source().row_to_item(row)

        assert (item.id, item.parent_id) == (0, None)

    async def test_row_to_item_keeps_positive_parent_and_id(self) -> None:
        """正数上级与可解析主键原样保留。"""
        row = ConcurrentStableDict({"id": "12", "value": "v", "label": "甲", "parent_id": "3", "sort": "7"})

        item = self.source().row_to_item(row)

        assert (item.id, item.parent_id, item.sort) == (12, 3, 7)


class TestTenantScope(DbCase):
    """租户库作用域：`db_scope` 缺省按当前租户上下文取库。"""

    db_kind = "tenant"

    async def setup_layer(self) -> None:
        """建注册表并生成本用例参数键。"""
        await super().setup_layer()
        self.registry = EngineRegistry(EngineFactory(_settings()))
        self.code = f"{self.ns.prefix}.dict.row".lower()

    async def cleanup_layer(self) -> None:
        """软删本用例造的参数行并释放引擎。"""
        statement = select(SysConfig).where(SysConfig.config_key == self.code, SysConfig.deleted_at.is_(None))
        for row in (await self.db.execute(statement)).scalars().all():
            row.soft_delete()
        await self.db.commit()
        await self.registry.aclose()
        await super().cleanup_layer()

    async def test_tenant_scope_reads_current_tenant_database(self) -> None:
        """`db_scope=tenant` 走当前租户库（用租户库参数表验证取数链路）。"""
        self.db.add(SysConfig(config_key=self.code, value="v1", name="甲"))
        await self.db.commit()
        source = DictTableDataSource(
            engines=self.registry,
            data_source=f"{self.ns.prefix}.cfg",
            table=SysConfig.__table__,
            mapping=DictColumnMapping(value="code", label="name", code="code"),
        )

        items = await source.load("cfg", DEFAULT_LOCALE)

        mine = [item for item in items if item.value == self.code]
        assert [(item.value, item.label) for item in mine] == [(self.code, "甲")]

    async def test_table_without_optional_columns_still_loads(self) -> None:
        """物理表缺主键 / 上级 / 状态 / 排序列时按剩余列查询（不生成多余条件与排序）。"""
        partial = Table(
            "sys_config",
            MetaData(),
            Column("code", String(128)),
            Column("name", String(128)),
        )
        source = DictTableDataSource(
            engines=self.registry,
            data_source=f"{self.ns.prefix}.partial",
            table=partial,
            mapping=DictColumnMapping(value="code", label="name", code="code"),
        )

        items = await source.load("cfg", DEFAULT_LOCALE)

        assert all(item.status == "enabled" for item in items)
        assert all(item.parent_id is None for item in items)


class TestI18n(_TableCase):
    """多语言附表：请求语言 → 系统默认语言 → 主表列三级回退。"""

    async def _since(self, locale: str, row: SysMenu) -> str:
        """取指定语言下该行的标签。

        Args:
            locale: 请求语言。
            row: 菜单行。

        Returns:
            str: 标签。
        """
        spec = DictI18nSpec(table=SysMenuI18n.__table__, relation_column="menu_id")
        items = await self.source(i18n=spec).load("role", locale)
        matched = [item for item in items if item.value == row.path]
        assert len(matched) == 1
        return matched[0].label

    async def test_primary_locale_hits_attached_table(self) -> None:
        """请求语言有附表行时取附表文案。"""
        row = await self.seed_menu("a", name="主表名", sort=1)
        await self.seed_i18n(row, "en-US", "English")

        assert await self._since("en-US", row) == "English"

    async def test_falls_back_to_default_locale(self) -> None:
        """请求语言缺附表行时回退系统默认语言。"""
        row = await self.seed_menu("a", name="主表名", sort=1)
        await self.seed_i18n(row, DEFAULT_LOCALE, "默认语言名")

        assert await self._since("en-US", row) == "默认语言名"

    async def test_falls_back_to_main_table(self) -> None:
        """两级语言都缺时回退主表列。"""
        row = await self.seed_menu("a", name="主表名", sort=1)

        assert await self._since("en-US", row) == "主表名"

    async def test_request_locale_equals_default_uses_single_join(self) -> None:
        """请求语言即默认语言时只连一次附表。"""
        row = await self.seed_menu("a", name="主表名", sort=1)
        await self.seed_i18n(row, DEFAULT_LOCALE, "默认语言名")

        assert await self._since(DEFAULT_LOCALE, row) == "默认语言名"

    async def test_i18n_table_without_relation_column_is_ignored(self) -> None:
        """附表规格缺关联列时忽略多语言（退回主表，不报错）。"""
        row = await self.seed_menu("a", name="主表名", sort=1)
        partial = Table("sys_menu_absent", MetaData(), Column("locale", String(16)), Column("name", String(128)))
        spec = DictI18nSpec(table=partial, relation_column="menu_id")

        items = await self.source(i18n=spec).load("role", DEFAULT_LOCALE)

        assert [item.label for item in items if item.value == row.path] == ["主表名"]

    async def test_i18n_table_without_soft_delete_column(self) -> None:
        """附表无软删列时仍按关联与语言匹配（条件里不加软删过滤）。"""
        row = await self.seed_menu("a", name="主表名", sort=1)
        await self.seed_i18n(row, "en-US", "English")
        partial = Table(
            "sys_menu_i18n",
            MetaData(),
            Column("menu_id", SnowflakeId),
            Column("locale", String(16)),
            Column("name", String(128)),
        )
        spec = DictI18nSpec(table=partial, relation_column="menu_id")

        items = await self.source(i18n=spec).load("role", "en-US")

        assert [item.label for item in items if item.value == row.path] == ["English"]

    async def test_i18n_data_source_name_exposed(self) -> None:
        """出口标识按构造参数暴露（与登记项对齐用）。"""
        source = self.source()

        assert source.data_source == f"{self.ns.prefix}.menu"
        assert source.mapping().value == "path"
        assert DictTableScope.TENANT.value == "tenant"

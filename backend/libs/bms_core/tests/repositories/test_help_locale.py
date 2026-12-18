"""帮助域语言清单一读面（Kiwi 2755）：默认语言与启用清单的回落口径。

为什么钉住：帮助文章的多语言快照与回退目标都取自这两条查询。两处口径写歪就出「内容语言错」问题：
① **默认语言**只认 `is_default` 标记（全清单恰一条，完整性由维护入口校验），读侧不猜、不按 sort 猜；
② **启用清单**只取 `status=enabled` 且未软删，按「默认语言在前、再按 sort / 主键」排序；
③ 清单为空时必须回落出厂默认语言，否则「语言还没播种」会把帮助维护整块卡死。

库别口径：语言清单是**租户数据**（每个租户一套，由初始化通道播种），平台库不承载该表；
因此「空清单回落」在租户库的**未提交事务**内临时软删全部清单行后验证并回滚（他人不可见、不留痕），
「有数据时的顺序与取值」在租户库验证，两侧都不假设「库为空之外的巧合」。
"""

from __future__ import annotations

import pytest
from sqlalchemy import delete, select

from bms_core.i18n.base import DEFAULT_LOCALE
from bms_core.i18n.rules import normalize_locale
from bms_core.models.base import utc_now
from bms_core.models.platform.i18n import SysI18nLocale
from bms_core.repositories.help_locale import load_help_default_locale, load_help_locales
from bms_core.testing.case import DbCase

pytestmark = pytest.mark.kiwi_id(2755)


class TestEmptyTenantCatalogFallback(DbCase):
    """租户库语言清单临时置空（未提交事务，收尾回滚）：两个入口都回退出厂默认语言。"""

    db_kind = "tenant"

    async def test_default_locale_falls_back(self) -> None:
        """无默认语言行即回退出厂默认语言（不返回空串）。"""
        await self.db.execute(delete(SysI18nLocale).where(SysI18nLocale.code.is_not(None)))
        await self.db.flush()
        try:
            assert await load_help_default_locale(self.db) == DEFAULT_LOCALE
        finally:
            await self.db.rollback()

    async def test_enabled_locales_fall_back(self) -> None:
        """启用清单为空时同样回落，且形态是集合类、默认语言在首位。"""
        await self.db.execute(delete(SysI18nLocale).where(SysI18nLocale.code.is_not(None)))
        await self.db.flush()
        try:
            locales = await load_help_locales(self.db)

            assert list(locales) == [DEFAULT_LOCALE]
        finally:
            await self.db.rollback()


class TestTenantCatalog(DbCase):
    """租户库有语言清单：取默认语言与启用清单。"""

    db_kind = "tenant"

    async def test_default_locale_is_normalized(self) -> None:
        """默认语言取 `is_default` 标记行，并按标准形态归一（大小写 / 分隔符）。"""
        default = await load_help_default_locale(self.db)

        assert default == normalize_locale(default)
        assert default != ""

    async def test_enabled_locales_put_default_first(self) -> None:
        """启用清单非空、默认语言排在首位（`is_default desc` 优先）。"""
        default = await load_help_default_locale(self.db)
        locales = await load_help_locales(self.db)

        assert len(locales) >= 1
        assert locales[0] == default

    async def test_enabled_locales_are_unique_and_normalized(self) -> None:
        """清单内语言标识去重且已归一（同语言多行不重复出现）。"""
        locales = await load_help_locales(self.db)

        assert len(set(locales)) == len(locales)
        assert all(item == normalize_locale(item) for item in locales)

    async def test_rows_differing_only_in_case_collapse(self) -> None:
        """大小写不同的两行归一后视为同一语言，只输出一次（自建行，收尾软删）。"""
        suffix = self.ns.prefix[-6:].lower()
        codes = (f"zz-{suffix}", f"ZZ-{suffix}")
        for code in codes:
            self.db.add(SysI18nLocale(code=code, name=code, status="enabled", is_default=False, sort=99))
        await self.db.flush()
        try:
            locales = await load_help_locales(self.db)
            hits = [item for item in locales if item == normalize_locale(codes[0])]
            assert len(hits) == 1
        finally:
            for code in codes:
                row = (
                    await self.db.execute(select(SysI18nLocale).where(SysI18nLocale.code == code))
                ).scalar_one_or_none()
                if row is not None:
                    row.deleted_at = utc_now()
            await self.db.flush()

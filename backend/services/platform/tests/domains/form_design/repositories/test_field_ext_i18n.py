"""自建字段名多语言附表仓储（Kiwi 3171）：按语言优先级批量装载与整份覆盖写入。

表在租户库（`sys_field_ext_i18n`，归属列 `mid`）；三级回退由基座统一助手实现，本仓储只做薄壳，
故用例验证「优先级取首个非空」「整份覆盖清旧语言」「软删行不再返回」三条外部可见行为。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict, ConcurrentStableList
from bms_platform.domains.form_design.repositories.field_ext_i18n import FieldExtI18nRepository
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3171)

_FIELD_SUFFIX = "i18n"
"""字段键后缀（同一用例内唯一）。"""


class TestLoadNames(PlatformTenantDbCase):
    """批量装载字段名。"""

    async def _seed(self, *, names: ConcurrentStableFrozenDict[str, str]) -> int:
        """造一个自建字段并写入多语言名，返回字段主键。

        Args:
            names: 语言 → 文案。

        Returns:
            int: 自建字段主键。
        """
        form_code = self.slug("i18n")
        row = await self.create_ext_field(form_code=form_code, suffix=_FIELD_SUFFIX, name="主表名")
        await self.create_ext_field_i18n(field_id=int(row.id), names=names)
        return int(row.id)

    async def test_language_priority_wins(self) -> None:
        """按语言优先级取首个非空：英文在前则回英文。"""
        field_id = await self._seed(names=ConcurrentStableFrozenDict({"zh-CN": "中文名", "en-US": "英文名"}))
        repository = FieldExtI18nRepository(self.session)

        names = await repository.load_names(
            ConcurrentStableList((field_id,)), locales=ConcurrentStableList(("en-US", "zh-CN"))
        )

        assert dict(names) == {field_id: "英文名"}

    async def test_fallback_to_second_language(self) -> None:
        """首选语言无行时回退次选语言。"""
        field_id = await self._seed(names=ConcurrentStableFrozenDict({"zh-CN": "只有中文"}))
        repository = FieldExtI18nRepository(self.session)

        names = await repository.load_names(
            ConcurrentStableList((field_id,)), locales=ConcurrentStableList(("en-US", "zh-CN"))
        )

        assert dict(names) == {field_id: "只有中文"}

    async def test_missing_rows_return_empty(self) -> None:
        """无多语言行 / 空主键清单都不报错，回空映射。"""
        form_code = self.slug("i18n2")
        row = await self.create_ext_field(form_code=form_code, suffix=_FIELD_SUFFIX)
        repository = FieldExtI18nRepository(self.session)

        assert not await repository.load_names(
            ConcurrentStableList((int(row.id),)), locales=ConcurrentStableList(("zh-CN",))
        )
        assert not await repository.load_names(ConcurrentStableList(), locales=ConcurrentStableList(("zh-CN",)))


class TestReplaceNames(PlatformTenantDbCase):
    """整份覆盖写入。"""

    async def test_replace_overwrites_all_languages(self) -> None:
        """再次写入时旧语言行被清掉（整份覆盖，不是逐条追加）。"""
        form_code = self.slug("i18n3")
        row = await self.create_ext_field(form_code=form_code, suffix=_FIELD_SUFFIX)
        field_id = int(row.id)
        repository = FieldExtI18nRepository(self.session)
        await self.create_ext_field_i18n(
            field_id=field_id, names=ConcurrentStableFrozenDict({"zh-CN": "旧中文", "en-US": "旧英文"})
        )

        await repository.replace_names(field_id, ConcurrentStableDict({"zh-CN": "新中文"}))

        names = await repository.load_names(
            ConcurrentStableList((field_id,)), locales=ConcurrentStableList(("en-US", "zh-CN"))
        )
        assert dict(names) == {field_id: "新中文"}

    async def test_empty_names_clears_rows(self) -> None:
        """写入空映射即清空该字段的多语言名。"""
        form_code = self.slug("i18n4")
        row = await self.create_ext_field(form_code=form_code, suffix=_FIELD_SUFFIX)
        field_id = int(row.id)
        await self.create_ext_field_i18n(field_id=field_id, names=ConcurrentStableFrozenDict({"zh-CN": "待清"}))
        repository = FieldExtI18nRepository(self.session)

        await repository.replace_names(field_id, ConcurrentStableDict())

        assert not await repository.load_names(
            ConcurrentStableList((field_id,)), locales=ConcurrentStableList(("zh-CN",))
        )

    async def test_soft_deleted_rows_not_loaded(self) -> None:
        """软删行不参与装载（软删后自然回退主表文案）。"""
        form_code = self.slug("i18n5")
        row = await self.create_ext_field(form_code=form_code, suffix=_FIELD_SUFFIX)
        field_id = int(row.id)
        rows = await self.create_ext_field_i18n(
            field_id=field_id, names=ConcurrentStableFrozenDict({"zh-CN": "将被软删"})
        )
        rows[0].soft_delete()
        await self.session.commit()
        repository = FieldExtI18nRepository(self.session)

        assert not await repository.load_names(
            ConcurrentStableList((field_id,)), locales=ConcurrentStableList(("zh-CN",))
        )

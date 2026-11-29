"""多语言附表通用读写助手（Kiwi 2758）：优先级回退、空白视为缺失、整体替换与连带软删。

为什么钉住：所有「主表 + `*_i18n` 附表」都走这一套助手，口径错一处就全线错：
① **回退顺序**由调用方给定的语言序列决定（通常是 `[请求语言, 系统默认语言]`），比较大小写不敏感；
② **去空白后为空**视为缺失（不能让「只有一个空格」的旧值挡住回退）；
③ 维护视图要能看到**全部语言**（含未启用语言的存量值），读路径却只取优先级最高的非空值；
④ 整体替换必须先软删旧行再插新行（`(主表 ID, locale, deleted_at)` 唯一，硬改会撞唯一键）。

数据按命名空间自造（`module_id` 由用例命名空间派生），收尾一律软删自己的行，不删他人数据。
"""

from __future__ import annotations

import hashlib

import pytest
from sqlalchemy import select

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.models.platform.catalog import SysModuleI18n
from bms_core.repositories.i18n import (
    DEFAULT_TEXT_COLUMNS,
    load_i18n,
    load_i18n_all,
    load_i18n_all_texts,
    load_i18n_texts,
    replace_i18n,
    replace_i18n_texts,
    soft_delete_i18n,
)
from bms_core.testing.case import DbCase

pytestmark = pytest.mark.kiwi_id(2758)


class _I18nCase(DbCase):
    """公共前置：命名空间化的主表 ID 与自建行清理。"""

    db_kind = "platform"

    async def setup_layer(self) -> None:
        """按命名空间派生主表 ID。"""
        await super().setup_layer()
        digest = hashlib.sha1(self.ns.prefix.encode("utf-8")).hexdigest()
        self.owner_id = int(digest[:12], 16) % 10**15 + 10**15
        self.other_id = self.owner_id + 1

    async def cleanup_layer(self) -> None:
        """软删本用例写入的附表行（不动他人数据）。"""
        statement = select(SysModuleI18n).where(
            SysModuleI18n.module_id.in_([self.owner_id, self.other_id]),
            SysModuleI18n.deleted_at.is_(None),
        )
        for row in (await self.db.execute(statement)).scalars().all():
            row.soft_delete()
        await self.db.flush()
        await super().cleanup_layer()

    async def seed(self, locale: str, name: str, *, owner_id: int | None = None) -> None:
        """写入一条附表行。

        Args:
            locale: 语言标识。
            name: 文案。
            owner_id: 主表 ID（缺省用本用例的）。
        """
        self.db.add(SysModuleI18n(module_id=owner_id or self.owner_id, locale=locale, name=name))
        await self.db.flush()


class TestLoadTexts(_I18nCase):
    """读路径：优先级回退与空白处理。"""

    async def test_empty_inputs_return_empty(self) -> None:
        """无主表 ID 或无语言序列即空结果（不查库）。"""
        assert (
            len(
                await load_i18n_texts(
                    self.db, SysModuleI18n, "module_id", ConcurrentStableList(), locales=ConcurrentStableList(["zh-CN"])
                )
            )
            == 0
        )
        assert (
            len(
                await load_i18n_texts(
                    self.db,
                    SysModuleI18n,
                    "module_id",
                    ConcurrentStableList([self.owner_id]),
                    locales=ConcurrentStableList(),
                )
            )
            == 0
        )

    async def test_higher_priority_locale_wins(self) -> None:
        """同列按语言优先级取第一个非空值（两种优先级序各验一次）。"""
        await self.seed("zh-CN", "模块名")
        await self.seed("en-US", "module name")
        owners = ConcurrentStableList([self.owner_id])

        first = await load_i18n_texts(
            self.db, SysModuleI18n, "module_id", owners, locales=ConcurrentStableList(["zh-CN", "en-US"])
        )
        second = await load_i18n_texts(
            self.db, SysModuleI18n, "module_id", owners, locales=ConcurrentStableList(["en-US", "zh-CN"])
        )

        assert first[self.owner_id]["name"] == "模块名"
        assert second[self.owner_id]["name"] == "module name"

    async def test_blank_text_is_treated_as_missing(self) -> None:
        """去空白后为空的文案视为缺失，回退到下一种语言。"""
        await self.seed("zh-CN", "   ")
        await self.seed("en-US", "fallback")

        texts = await load_i18n_texts(
            self.db,
            SysModuleI18n,
            "module_id",
            ConcurrentStableList([self.owner_id]),
            locales=ConcurrentStableList(["zh-CN", "en-US"]),
        )

        assert texts[self.owner_id]["name"] == "fallback"

    async def test_missing_everywhere_is_not_returned(self) -> None:
        """所有语言都缺文案时不返回该主表（由调用方回退主表默认列）。"""
        texts = await load_i18n_texts(
            self.db,
            SysModuleI18n,
            "module_id",
            ConcurrentStableList([self.other_id]),
            locales=ConcurrentStableList(["zh-CN"]),
        )

        assert self.other_id not in texts

    async def test_locale_comparison_is_case_insensitive(self) -> None:
        """库里存大写形态也按小写匹配（比较大小写不敏感）。"""
        await self.seed("ZH-CN", "大写")

        texts = await load_i18n_texts(
            self.db,
            SysModuleI18n,
            "module_id",
            ConcurrentStableList([self.owner_id]),
            locales=ConcurrentStableList(["zh-cn"]),
        )

        assert texts[self.owner_id]["name"] == "大写"

    async def test_blank_locale_entries_are_dropped(self) -> None:
        """语言序列里的空白项被丢弃并去重（保持首现顺序）。"""
        await self.seed("zh-CN", "名称")

        texts = await load_i18n_texts(
            self.db,
            SysModuleI18n,
            "module_id",
            ConcurrentStableList([self.owner_id]),
            locales=ConcurrentStableList(["  ", "zh-CN", "ZH-CN"]),
        )

        assert texts[self.owner_id]["name"] == "名称"


class TestLoadSingle(_I18nCase):
    """单列投影。"""

    async def test_projects_single_column(self) -> None:
        """单列读只返回文案字符串（不是映射）。"""
        await self.seed("zh-CN", "名称")

        texts = await load_i18n(
            self.db,
            SysModuleI18n,
            "module_id",
            ConcurrentStableList([self.owner_id]),
            locales=ConcurrentStableList(["zh-CN"]),
        )

        assert texts[self.owner_id] == "名称"

    async def test_default_columns_constant(self) -> None:
        """缺省文案列只有名称列（其余场景显式传多列）。"""
        assert list(DEFAULT_TEXT_COLUMNS) == ["name"]


class TestLoadAll(_I18nCase):
    """维护视图：全部语言。"""

    async def test_all_texts_groups_by_locale(self) -> None:
        """按主表 ID → 语言 → 列归集（含未启用语言的存量值）。"""
        await self.seed("zh-CN", "名称")
        await self.seed("en-US", "name")

        texts = await load_i18n_all_texts(self.db, SysModuleI18n, "module_id", ConcurrentStableList([self.owner_id]))

        assert texts[self.owner_id]["zh-CN"]["name"] == "名称"
        assert texts[self.owner_id]["en-US"]["name"] == "name"

    async def test_all_texts_empty_owner_ids(self) -> None:
        """无主表 ID 即空结果。"""
        assert len(await load_i18n_all_texts(self.db, SysModuleI18n, "module_id", ConcurrentStableList())) == 0

    async def test_all_single_column_projection(self) -> None:
        """单列维护视图：主表 ID → 语言 → 文案。"""
        await self.seed("zh-CN", "名称")

        texts = await load_i18n_all(self.db, SysModuleI18n, "module_id", ConcurrentStableList([self.owner_id]))

        assert texts[self.owner_id]["zh-CN"] == "名称"


class TestMultiColumn(_I18nCase):
    """多列场景：同一主表 / 同一语言的多列归入同一映射，空白列跳过。"""

    async def test_columns_share_one_bucket(self) -> None:
        """第二列命中已建的映射（不重建桶），列值统一转文本。"""
        self.db.add(SysModuleI18n(module_id=self.owner_id, locale="zh-CN", name="名称", parent_id=self.other_id))
        await self.db.flush()
        columns = ConcurrentStableList(["name", "parent_id"])
        owners = ConcurrentStableList([self.owner_id])

        texts = await load_i18n_texts(
            self.db, SysModuleI18n, "module_id", owners, locales=ConcurrentStableList(["zh-CN"]), text_columns=columns
        )
        all_texts = await load_i18n_all_texts(self.db, SysModuleI18n, "module_id", owners, text_columns=columns)

        assert set(texts[self.owner_id]) == {"name", "parent_id"}
        assert all_texts[self.owner_id]["zh-CN"]["parent_id"] == str(self.other_id)

    async def test_blank_column_is_skipped_in_all_texts(self) -> None:
        """维护视图同样把空白列当缺失（不写入空串）。"""
        self.db.add(SysModuleI18n(module_id=self.owner_id, locale="zh-CN", name="   "))
        await self.db.flush()

        all_texts = await load_i18n_all_texts(
            self.db, SysModuleI18n, "module_id", ConcurrentStableList([self.owner_id])
        )

        assert self.owner_id not in all_texts

    async def test_blank_check_treats_none_as_missing(self) -> None:
        """`None` 与纯空白都算缺失（助手内部判据）。"""
        from bms_core.repositories import i18n as i18n_module

        assert i18n_module._is_blank(None) is True  # pyright: ignore[reportPrivateUsage]
        assert i18n_module._is_blank("x") is False  # pyright: ignore[reportPrivateUsage]


class TestReplace(_I18nCase):
    """整体替换：先软删旧行再插新行。"""

    async def test_replace_texts_replaces_old_rows(self) -> None:
        """旧行被软删、新行可读（唯一键不被撞）。"""
        await self.seed("zh-CN", "旧名")
        texts = ConcurrentStableDict(
            {"zh-CN": ConcurrentStableDict({"name": "新名"}), "en-US": ConcurrentStableDict({"name": "new"})}
        )

        await replace_i18n_texts(self.db, SysModuleI18n, "module_id", self.owner_id, texts)

        loaded = await load_i18n_all(self.db, SysModuleI18n, "module_id", ConcurrentStableList([self.owner_id]))
        assert loaded[self.owner_id]["zh-CN"] == "新名"
        assert loaded[self.owner_id]["en-US"] == "new"

    async def test_replace_texts_skips_blank_locale(self) -> None:
        """某语言各列去空白后全为空即跳过该语言（不插空行）。"""
        texts = ConcurrentStableDict(
            {"zh-CN": ConcurrentStableDict({"name": "   "}), "en-US": ConcurrentStableDict({"name": "kept"})}
        )

        await replace_i18n_texts(self.db, SysModuleI18n, "module_id", self.owner_id, texts)

        loaded = await load_i18n_all(self.db, SysModuleI18n, "module_id", ConcurrentStableList([self.owner_id]))
        assert "zh-CN" not in loaded[self.owner_id]
        assert loaded[self.owner_id]["en-US"] == "kept"

    async def test_replace_single_column(self) -> None:
        """单列替换走同一实现（旧行软删）。"""
        await self.seed("zh-CN", "旧名")

        await replace_i18n(self.db, SysModuleI18n, "module_id", self.owner_id, ConcurrentStableDict({"zh-CN": "新名"}))

        texts = await load_i18n(
            self.db,
            SysModuleI18n,
            "module_id",
            ConcurrentStableList([self.owner_id]),
            locales=ConcurrentStableList(["zh-CN"]),
        )
        assert texts[self.owner_id] == "新名"


class TestSoftDelete(_I18nCase):
    """连带软删。"""

    async def test_soft_delete_removes_from_reads(self) -> None:
        """软删后读路径与维护视图都不再返回该主表。"""
        await self.seed("zh-CN", "名称")

        await soft_delete_i18n(self.db, SysModuleI18n, "module_id", self.owner_id)

        assert (
            len(
                await load_i18n(
                    self.db,
                    SysModuleI18n,
                    "module_id",
                    ConcurrentStableList([self.owner_id]),
                    locales=ConcurrentStableList(["zh-CN"]),
                )
            )
            == 0
        )
        assert len(await load_i18n_all(self.db, SysModuleI18n, "module_id", ConcurrentStableList([self.owner_id]))) == 0

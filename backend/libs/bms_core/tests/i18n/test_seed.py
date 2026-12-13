"""国际化种子写入（Kiwi 3541）：在空租户库上覆盖新建 / 已存在 / 客户覆盖 / 默认语言回退与冲突。

为什么要空库：共享租户库早已播种，`seed_i18n_in_session` 只会走「已存在」分支，而「插入新行」
与「默认语言回退」两条分支永远跑不到。16-7 的受控通道给出一次性临时库，建表后从零播种。
"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select, update

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.exceptions import LocaleDefaultConflictError
from bms_core.i18n.registry import SEED_DEFAULT_LOCALE, SEED_LOCALES
from bms_core.i18n.seed import (
    EN_LOCALE,
    MESSAGE_SEEDS,
    ZH_LOCALE,
    default_message,
    expected_rows,
    seed_i18n_entry,
    seed_i18n_in_session,
)
from bms_core.models.platform.i18n import SysI18nLocale, SysI18nMessage
from bms_core.testing.case import UnitCase
from bms_core.testing.shared_db import prepare_tenant_async
from bms_core.testing.transaction import write_session
from tests_support.init_channel import temporary_databases
from tests_support.shared_access import shared_engine

pytestmark = pytest.mark.kiwi_id(3541)


async def _seed(url: str) -> int:
    """在给定租户库跑一次种子（不提交由会话边界负责）。"""
    engine = shared_engine(url)
    try:
        async with write_session(engine) as session:
            return await seed_i18n_in_session(session)
    finally:
        await engine.dispose()


async def _counts(url: str) -> tuple[int, int]:
    """取语言清单与语言包行数。"""
    engine = shared_engine(url)
    try:
        async with write_session(engine) as session:
            locales = await session.execute(select(func.count()).select_from(SysI18nLocale))
            messages = await session.execute(select(func.count()).select_from(SysI18nMessage))
            return int(locales.scalar_one()), int(messages.scalar_one())
    finally:
        await engine.dispose()


class TestSeedFromEmptyTenant(UnitCase):
    """空租户库：首次插入、重复幂等。"""

    async def test_first_run_inserts_then_second_run_is_idempotent(self) -> None:
        """首次写入全部行（计数 > 0 且与种子清单一致），第二次新增为零。"""
        async with temporary_databases("i18n_seed") as urls:
            url = urls[0]
            await prepare_tenant_async(url)

            created = await _seed(url)
            assert created > 0
            locales, messages = await _counts(url)
            assert locales == len(SEED_LOCALES)
            assert messages == len(MESSAGE_SEEDS) * 2

            assert await _seed(url) == 0
            assert await _counts(url) == (locales, messages)


class TestSeedKeepsCustomerEdits(UnitCase):
    """客户改过的行不被种子覆盖。"""

    async def test_overridden_rows_are_skipped(self) -> None:
        """标记 `is_overridden` 的行保持客户值，重跑计数为 0。"""
        async with temporary_databases("i18n_override") as urls:
            url = urls[0]
            await prepare_tenant_async(url)
            await _seed(url)

            code = SEED_LOCALES[0][0]
            engine = shared_engine(url)
            try:
                async with write_session(engine) as session:
                    await session.execute(
                        update(SysI18nLocale)
                        .where(SysI18nLocale.code == code)
                        .values(name="客户名称", is_overridden=True)
                    )
            finally:
                await engine.dispose()

            assert await _seed(url) == 0
            engine = shared_engine(url)
            try:
                async with write_session(engine) as session:
                    row = (await session.execute(select(SysI18nLocale).where(SysI18nLocale.code == code))).scalar_one()
                    assert row.name == "客户名称"
            finally:
                await engine.dispose()


class TestDefaultLocaleGuard(UnitCase):
    """默认语言唯一性：多条即冲突，零条按种子回退。"""

    async def test_multiple_defaults_raise_conflict(self) -> None:
        """两条默认标记 → `LocaleDefaultConflictError`（44006）。"""
        async with temporary_databases("i18n_conflict") as urls:
            url = urls[0]
            await prepare_tenant_async(url)
            await _seed(url)

            engine = shared_engine(url)
            try:
                async with write_session(engine) as session:
                    # 同时标 overridden：否则 upsert 会把非种子默认语言改回去，冲突前提消失
                    await session.execute(update(SysI18nLocale).values(is_default=True, is_overridden=True))
            finally:
                await engine.dispose()

            with pytest.raises(LocaleDefaultConflictError, match="默认语言标记重复"):
                await _seed(url)

    async def test_missing_default_falls_back_to_seed_locale(self) -> None:
        """一条默认都没有：按 SEED_DEFAULT_LOCALE 回退置默认。"""
        async with temporary_databases("i18n_fallback") as urls:
            url = urls[0]
            await prepare_tenant_async(url)
            await _seed(url)

            engine = shared_engine(url)
            try:
                async with write_session(engine) as session:
                    await session.execute(update(SysI18nLocale).values(is_default=False, is_overridden=True))
            finally:
                await engine.dispose()

            await _seed(url)
            engine = shared_engine(url)
            try:
                async with write_session(engine) as session:
                    defaults = (
                        (await session.execute(select(SysI18nLocale.code).where(SysI18nLocale.is_default.is_(True))))
                        .scalars()
                        .all()
                    )
                    assert [str(item) for item in defaults] == [SEED_DEFAULT_LOCALE]
            finally:
                await engine.dispose()


class TestSeedDerivations(UnitCase):
    """派生纯函数：默认文案索引与预检期望行。"""

    def test_default_message_hits_seed_and_misses_unknown(self) -> None:
        """种子内的 key 返回中英文；未知 key 返回 None。"""
        assert MESSAGE_SEEDS
        msg_key, zh, en = MESSAGE_SEEDS[0]
        assert default_message(msg_key, ZH_LOCALE) == zh
        assert default_message(msg_key, EN_LOCALE) == en
        assert default_message("not.a.seed.key", ZH_LOCALE) is None

    def test_expected_rows_cover_locales_and_messages(self) -> None:
        """期望行包含语言清单与中文文案，供 `kind=code` 冲突预检。"""
        rows = expected_rows()
        tables = {row.table for row in rows}
        assert "sys_i18n_locale" in tables
        assert "sys_i18n_message" in tables
        assert len(rows) > len(MESSAGE_SEEDS)


class TestSeedEntryAndMessageRefresh(UnitCase):
    """编排入口与「种子值变更后刷新」两条路径。"""

    async def test_entry_wrapper_delegates_to_session_seed(self) -> None:
        """`seed_i18n_entry` 只转调会话种子（不建连接、不提交）。"""
        async with temporary_databases("i18n_entry") as urls:
            url = urls[0]
            await prepare_tenant_async(url)

            engine = shared_engine(url)
            try:
                async with write_session(engine) as session:
                    await seed_i18n_entry(session, ConcurrentStableDict())
            finally:
                await engine.dispose()

            locales, messages = await _counts(url)
            assert locales == len(SEED_LOCALES)
            assert messages == len(MESSAGE_SEEDS) * 2

    async def test_changed_value_without_override_is_refreshed(self) -> None:
        """未标 `is_overridden` 的行值漂移：重跑按种子刷新回默认值（计数仍为 0）。"""
        async with temporary_databases("i18n_refresh") as urls:
            url = urls[0]
            await prepare_tenant_async(url)
            await _seed(url)

            msg_key = MESSAGE_SEEDS[0][0]
            engine = shared_engine(url)
            try:
                async with write_session(engine) as session:
                    await session.execute(
                        update(SysI18nMessage)
                        .where(SysI18nMessage.msg_key == msg_key, SysI18nMessage.locale == ZH_LOCALE)
                        .values(value="旧值")
                    )
            finally:
                await engine.dispose()

            assert await _seed(url) == 0
            engine = shared_engine(url)
            try:
                async with write_session(engine) as session:
                    value = (
                        await session.execute(
                            select(SysI18nMessage.value).where(
                                SysI18nMessage.msg_key == msg_key, SysI18nMessage.locale == ZH_LOCALE
                            )
                        )
                    ).scalar_one()
                    assert value == MESSAGE_SEEDS[0][1]
            finally:
                await engine.dispose()


class TestSeedMessageEdgeCases(UnitCase):
    """文案行的客户覆盖与同键重复行（索引取首条）。"""

    async def test_overridden_message_keeps_customer_value(self) -> None:
        """标 `is_overridden` 的文案行：种子跳过、值保持客户版本。"""
        async with temporary_databases("i18n_msg_override") as urls:
            url = urls[0]
            await prepare_tenant_async(url)
            await _seed(url)

            msg_key = MESSAGE_SEEDS[0][0]
            engine = shared_engine(url)
            try:
                async with write_session(engine) as session:
                    await session.execute(
                        update(SysI18nMessage)
                        .where(SysI18nMessage.msg_key == msg_key, SysI18nMessage.locale == ZH_LOCALE)
                        .values(value="客户文案", is_overridden=True)
                    )
            finally:
                await engine.dispose()

            assert await _seed(url) == 0
            engine = shared_engine(url)
            try:
                async with write_session(engine) as session:
                    value = (
                        await session.execute(
                            select(SysI18nMessage.value).where(
                                SysI18nMessage.msg_key == msg_key, SysI18nMessage.locale == ZH_LOCALE
                            )
                        )
                    ).scalar_one()
                    assert value == "客户文案"
            finally:
                await engine.dispose()

    async def test_duplicate_rows_use_first_and_stay_writable(self) -> None:
        """同键同语言存在两条未删行：索引取首条，重跑不报错、行数不增。"""
        async with temporary_databases("i18n_msg_dup") as urls:
            url = urls[0]
            await prepare_tenant_async(url)
            await _seed(url)

            msg_key = MESSAGE_SEEDS[0][0]
            engine = shared_engine(url)
            try:
                async with write_session(engine) as session:
                    session.add(
                        SysI18nMessage(
                            msg_key=msg_key,
                            name=msg_key,
                            locale=ZH_LOCALE,
                            value="重复行",
                            status="enabled",
                            is_overridden=False,
                        )
                    )
                    await session.flush()
            finally:
                await engine.dispose()

            before = await _counts(url)
            assert await _seed(url) == 0
            assert await _counts(url) == before

"""国际化种子纯函数（Kiwi 3534）：默认文案索引与期望行。

写入路径（`seed_i18n_in_session`）由共享测试库准备集在会话启动时执行；
本用例只验不依赖数据库的派生结果，确保模块不再自带引擎。
"""

import pytest

from bms_core.i18n.seed import MESSAGE_SEEDS, default_message, expected_rows
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3534)


class TestI18nSeedDerivations(UnitCase):
    """默认文案索引与预检期望行。"""

    def test_default_message_hits_seed_and_misses_unknown(self) -> None:
        """种子内的 key 返回中英文；未知 key 返回 None。"""
        assert MESSAGE_SEEDS
        msg_key, zh, en = MESSAGE_SEEDS[0]
        assert default_message(msg_key, "zh-CN") == zh
        assert default_message(msg_key, "en-US") == en
        assert default_message("not.a.seed.key", "zh-CN") is None

    def test_expected_rows_cover_locales_and_messages(self) -> None:
        """期望行包含语言清单与中文文案，供 `kind=code` 冲突预检。"""
        rows = expected_rows()
        tables = {row.table for row in rows}
        assert "sys_i18n_locale" in tables
        assert "sys_i18n_message" in tables
        assert len(rows) > len(MESSAGE_SEEDS)

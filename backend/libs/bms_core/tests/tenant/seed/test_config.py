"""系统参数种子期望行的自然键（07B `02_07` 真机验证补正）。

为什么这层要测：`expected_rows()` 的 key 必须是**真实列名**，否则冲突预检在 `_fetch_row` 里
匹配不到列、退化成「不筛行取第一行」，把每一条期望都判成冲突（2026-12-09 mjbk 实测：63 条误报，
`sys_config` 实际值与声明一致）。本用例锁住「自然键 = `code`」这一事实。
"""

from __future__ import annotations

from typing import cast

import pytest
from sqlalchemy import Table

from bms_core.config import seed as config_seed
from bms_core.config.models import SysConfig
from bms_core.config.seed import PLATFORM_CONFIG_DEFAULTS
from bms_core.core.concurrent import ConcurrentStableFrozenDict, ConcurrentStableFrozenList
from bms_core.core.exceptions import ConfigError
from bms_core.seed.datafile import DataFileError, DataPackage, DataRow
from bms_core.tenant.seed import config as seed_config
from bms_core.tenant.seed.contract import ExpectedRow
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3519)


class TestConfigDefaultsSource(UnitCase):
    """参数默认值来自数据文件：非法数据包逐项拒。"""

    def _package(self, *rows: DataRow) -> DataPackage:
        return DataPackage(rows=ConcurrentStableFrozenList(rows))

    def test_load_defaults_rejects_bad_package(self) -> None:
        """文件非法 / 目标表非法 / 缺参数键统一转 ConfigError。"""

        def boom(path: object) -> DataPackage:
            raise DataFileError("坏文件")

        self.monkeypatch.setattr(config_seed, "load_data_file", boom)
        with pytest.raises(ConfigError, match="数据文件非法"):
            config_seed._load_config_defaults()  # pyright: ignore[reportPrivateUsage]

        def wrong_table(path: object) -> DataPackage:
            return self._package(DataRow(table="other", key=ConcurrentStableFrozenDict({"code": "x"})))

        self.monkeypatch.setattr(config_seed, "load_data_file", wrong_table)
        with pytest.raises(ConfigError, match="目标表非法"):
            config_seed._load_config_defaults()  # pyright: ignore[reportPrivateUsage]

        def missing_key(path: object) -> DataPackage:
            return self._package(DataRow(table="sys_config", key=ConcurrentStableFrozenDict()))

        self.monkeypatch.setattr(config_seed, "load_data_file", missing_key)
        with pytest.raises(ConfigError, match="缺少参数键"):
            config_seed._load_config_defaults()  # pyright: ignore[reportPrivateUsage]


class TestConfigExpectedRows(UnitCase):
    """期望行与表结构对齐。"""

    def test_expected_rows_use_real_column(self) -> None:
        """自然键取真实列名 `code`，值取声明默认值，条数与默认值清单一致。"""
        rows = seed_config.expected_rows()

        assert len(rows) == len(PLATFORM_CONFIG_DEFAULTS)
        row: ExpectedRow = rows[0]
        assert row.table == "sys_config"
        assert list(row.key.keys()) == ["code"]
        assert row.key["code"] == PLATFORM_CONFIG_DEFAULTS[0].config_key
        assert row.values["value"] == PLATFORM_CONFIG_DEFAULTS[0].value

    def test_key_column_exists_in_table(self) -> None:
        """自然键列必须真实存在于 `sys_config` 表（否则预检退化为不筛行）。"""
        table = cast("Table", SysConfig.__table__)

        for row in seed_config.expected_rows():
            for column in row.key:
                assert column in table.c, column

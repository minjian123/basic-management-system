"""导入运行期参数回落（Kiwi 2847）：一次批量取数 + 非法值回落代码默认。

为什么钉住：`max_uncompressed_bytes` / `max_zip_entries` 是 xlsx 解压炸弹的唯一闸门——若非法
配置抛错，导入入口整体不可用；若把 0 当生效值，所有文件都会被判「超限」。
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.testing.case import UnitCase
from bms_core.transfer.limits import (
    BATCH_SIZE_KEY,
    DEFAULT_BATCH_SIZE,
    DEFAULT_ERROR_REPORT_TTL,
    DEFAULT_MAX_ROWS,
    DEFAULT_MAX_SIZE,
    DEFAULT_MAX_UNCOMPRESSED_BYTES,
    DEFAULT_MAX_ZIP_ENTRIES,
    DEFAULT_RATE_LIMIT_LIMIT,
    DEFAULT_RATE_LIMIT_WINDOW,
    DEFAULT_SYNC_MAX_ROWS,
    ERROR_REPORT_TTL_KEY,
    MAX_ROWS_KEY,
    MAX_SIZE_KEY,
    MAX_UNCOMPRESSED_BYTES_KEY,
    MAX_ZIP_ENTRIES_KEY,
    PRECHECK_ERROR_LIMIT_KEY,
    RATE_LIMIT_KEY,
    RATE_LIMIT_WINDOW_KEY,
    SYNC_MAX_ROWS_KEY,
    ImportLimits,
)

pytestmark = pytest.mark.kiwi_id(2847)


class _Source:
    """业务端口替身：按批返回给定键值（未给键即缺失）。"""

    def __init__(self, values: ConcurrentStableDict[str, str]) -> None:
        """记录取值表。"""
        self._values = values
        self.requested: ConcurrentStableList[str] = ConcurrentStableList()

    async def get_many(self, keys: ConcurrentStableList[str]) -> ConcurrentStableDict[str, str]:
        """返回命中键，并记录本次请求的键集（验证一次批量取）。"""
        self.requested = ConcurrentStableList(keys)
        return ConcurrentStableDict[str, str]({key: self._values[key] for key in keys if key in self._values})


class TestImportLimitsLoad(UnitCase):
    """参数加载与回落。"""

    def test_defaults_without_source(self) -> None:
        """未接线时全部用代码默认。"""
        limits = ImportLimits()

        assert limits.max_size == DEFAULT_MAX_SIZE
        assert limits.max_rows == DEFAULT_MAX_ROWS
        assert limits.sync_max_rows == DEFAULT_SYNC_MAX_ROWS
        assert limits.batch_size == DEFAULT_BATCH_SIZE
        assert limits.error_report_ttl == DEFAULT_ERROR_REPORT_TTL
        assert limits.max_uncompressed_bytes == DEFAULT_MAX_UNCOMPRESSED_BYTES
        assert limits.max_zip_entries == DEFAULT_MAX_ZIP_ENTRIES
        assert limits.rate_limit == DEFAULT_RATE_LIMIT_LIMIT
        assert limits.rate_limit_window == DEFAULT_RATE_LIMIT_WINDOW

    async def test_none_source_returns_defaults(self) -> None:
        """源为 None 直接返回代码默认（不取数）。"""
        assert await ImportLimits.load(None) == ImportLimits()

    async def test_all_keys_parsed_in_one_batch(self) -> None:
        """十个键一次取回并逐项解析。"""
        source = _Source(
            ConcurrentStableDict[str, str](
                {
                    MAX_SIZE_KEY: "1024",
                    MAX_ROWS_KEY: "100",
                    SYNC_MAX_ROWS_KEY: "10",
                    BATCH_SIZE_KEY: "5",
                    ERROR_REPORT_TTL_KEY: "60",
                    MAX_UNCOMPRESSED_BYTES_KEY: "2048",
                    MAX_ZIP_ENTRIES_KEY: "20",
                    RATE_LIMIT_KEY: "3",
                    RATE_LIMIT_WINDOW_KEY: "30",
                    PRECHECK_ERROR_LIMIT_KEY: "77",
                }
            )
        )

        limits = await ImportLimits.load(cast("Any", source))

        assert len(source.requested) == 10
        assert (limits.max_size, limits.max_rows, limits.sync_max_rows, limits.batch_size) == (1024, 100, 10, 5)
        assert (limits.error_report_ttl, limits.max_uncompressed_bytes, limits.max_zip_entries) == (60, 2048, 20)
        assert (limits.rate_limit, limits.rate_limit_window) == (3, 30)
        assert limits.precheck_error_limit == 77

    async def test_missing_keys_fall_back(self) -> None:
        """缺失键回落代码默认。"""
        source = _Source(ConcurrentStableDict[str, str]({MAX_ROWS_KEY: "9"}))

        limits = await ImportLimits.load(cast("Any", source))

        assert limits.max_rows == 9
        assert limits.max_size == DEFAULT_MAX_SIZE

    async def test_illegal_and_non_positive_values_fall_back(self) -> None:
        """非数字文本与非正值回落默认（不让一条错配置打死导入入口）。"""
        source = _Source(
            ConcurrentStableDict[str, str](
                {
                    MAX_SIZE_KEY: "abc",
                    MAX_ROWS_KEY: "0",
                    MAX_ZIP_ENTRIES_KEY: "-1",
                }
            )
        )

        limits = await ImportLimits.load(cast("Any", source))

        assert limits.max_size == DEFAULT_MAX_SIZE
        assert limits.max_rows == DEFAULT_MAX_ROWS
        assert limits.max_zip_entries == DEFAULT_MAX_ZIP_ENTRIES

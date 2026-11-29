"""导出运行期参数回落（Kiwi 2846）：一次批量取数 + 非法值回落代码默认。

为什么钉住：导出上限是「别把库拖死」的唯一约束——若非法配置抛错，改错一个参数就会让导出入口
整体不可用；若非法值被采纳（如 0 行上限），导出永远产出空文件。
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.testing.case import UnitCase
from bms_core.transfer.export_limits import (
    ARTIFACT_TTL_KEY,
    DEFAULT_ARTIFACT_TTL,
    DEFAULT_FETCH_BATCH_SIZE,
    DEFAULT_MAX_ROWS,
    DEFAULT_PDF_SYNC_MAX_DOCS,
    DEFAULT_PRESIGN_TTL,
    DEFAULT_RATE_LIMIT_LIMIT,
    DEFAULT_RATE_LIMIT_WINDOW,
    DEFAULT_SYNC_MAX_ROWS,
    FETCH_BATCH_SIZE_KEY,
    MAX_ROWS_KEY,
    PDF_SYNC_MAX_DOCS_KEY,
    PRESIGN_TTL_KEY,
    RATE_LIMIT_KEY,
    RATE_LIMIT_WINDOW_KEY,
    SYNC_MAX_ROWS_KEY,
    ExportLimits,
)

pytestmark = pytest.mark.kiwi_id(2846)


class _Source:
    """业务端口替身：按批返回给定键值（未给键即缺失）。"""

    def __init__(self, values: ConcurrentStableDict[str, str]) -> None:
        """记录取值表。"""
        self._values = values
        self.requested: ConcurrentStableList[str] = ConcurrentStableList()

    async def get_many(self, keys: ConcurrentStableFrozenList[str]) -> ConcurrentStableDict[str, str]:
        """返回命中键，并记录本次请求的键集（验证一次批量取）。"""
        self.requested = ConcurrentStableList(keys)
        return ConcurrentStableDict[str, str]({key: self._values[key] for key in keys if key in self._values})


class TestExportLimitsLoad(UnitCase):
    """参数加载与回落。"""

    def test_defaults_without_source(self) -> None:
        """未接线时全部用代码默认。"""
        limits = ExportLimits()

        assert limits == ExportLimits()
        assert limits.sync_max_rows == DEFAULT_SYNC_MAX_ROWS
        assert limits.max_rows == DEFAULT_MAX_ROWS
        assert limits.fetch_batch_size == DEFAULT_FETCH_BATCH_SIZE
        assert limits.rate_limit == DEFAULT_RATE_LIMIT_LIMIT
        assert limits.rate_limit_window == DEFAULT_RATE_LIMIT_WINDOW
        assert limits.artifact_ttl == DEFAULT_ARTIFACT_TTL
        assert limits.presign_ttl == DEFAULT_PRESIGN_TTL
        assert limits.pdf_sync_max_docs == DEFAULT_PDF_SYNC_MAX_DOCS

    async def test_none_source_returns_defaults(self) -> None:
        """源为 None 直接返回代码默认（不取数）。"""
        assert await ExportLimits.load(None) == ExportLimits()

    async def test_all_keys_parsed_in_one_batch(self) -> None:
        """八个键一次取回并逐项解析。"""
        source = _Source(
            ConcurrentStableDict[str, str](
                {
                    SYNC_MAX_ROWS_KEY: "1000",
                    MAX_ROWS_KEY: "20000",
                    FETCH_BATCH_SIZE_KEY: "200",
                    RATE_LIMIT_KEY: "30",
                    RATE_LIMIT_WINDOW_KEY: "120",
                    ARTIFACT_TTL_KEY: "600",
                    PRESIGN_TTL_KEY: "900",
                    PDF_SYNC_MAX_DOCS_KEY: "20",
                }
            )
        )

        limits = await ExportLimits.load(cast("Any", source))

        assert len(source.requested) == 8
        assert (limits.sync_max_rows, limits.max_rows, limits.fetch_batch_size) == (1000, 20000, 200)
        assert (limits.rate_limit, limits.rate_limit_window) == (30, 120)
        assert (limits.artifact_ttl, limits.presign_ttl, limits.pdf_sync_max_docs) == (600, 900, 20)

    async def test_missing_keys_fall_back(self) -> None:
        """缺失键回落代码默认。"""
        source = _Source(ConcurrentStableDict[str, str]({MAX_ROWS_KEY: "123"}))

        limits = await ExportLimits.load(cast("Any", source))

        assert limits.max_rows == 123
        assert limits.sync_max_rows == DEFAULT_SYNC_MAX_ROWS

    async def test_illegal_and_non_positive_values_fall_back(self) -> None:
        """非数字文本与非正值回落默认（不让一条错配置打死导出入口）。"""
        source = _Source(
            ConcurrentStableDict[str, str](
                {
                    SYNC_MAX_ROWS_KEY: "abc",
                    MAX_ROWS_KEY: "0",
                    FETCH_BATCH_SIZE_KEY: "-5",
                }
            )
        )

        limits = await ExportLimits.load(cast("Any", source))

        assert limits.sync_max_rows == DEFAULT_SYNC_MAX_ROWS
        assert limits.max_rows == DEFAULT_MAX_ROWS
        assert limits.fetch_batch_size == DEFAULT_FETCH_BATCH_SIZE

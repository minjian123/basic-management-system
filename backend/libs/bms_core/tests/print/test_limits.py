"""打印运行期参数读取与代码默认回落（Kiwi 3022）。

为什么钉住：批量打印同步份数上限与产物保留期决定「多少份走同步、产物留多久」——解析失败若抛错，
打印接口整体失败；若静默取 0，则每份都转后台或产物立刻过期，两种都是线上事故。
"""

from __future__ import annotations

import pytest

from bms_core.config.base import BaseConfigSource
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.print.limits import (
    ARTIFACT_TTL_KEY,
    CLEANUP_BATCH_SIZE_KEY,
    DEFAULT_ARTIFACT_TTL,
    DEFAULT_CLEANUP_BATCH_SIZE,
    DEFAULT_PDF_SYNC_MAX_DOCS,
    LEGACY_PDF_SYNC_MAX_DOCS_KEY,
    PDF_SYNC_MAX_DOCS_KEY,
    PrintLimits,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3022)


class _MapConfigSource(BaseConfigSource):
    """按给定映射返回参数值（业务端口替身，不进默认注册表）。"""

    auto_register = False

    def __init__(self, values: ConcurrentStableDict[str, str]) -> None:
        """初始化。

        Args:
            values: 参数键 → 值。
        """
        self._values = values

    def describe(self) -> str:
        """元信息描述。

        Returns:
            str: 固定说明。
        """
        return "用例参数源"

    async def get_many(self, keys: ConcurrentStableList[str]) -> ConcurrentStableDict[str, str]:
        """按请求键返回已知取值（缺失键不出现）。

        Args:
            keys: 参数键序列。

        Returns:
            ConcurrentStableDict[str, str]: 命中键 → 值。
        """
        result: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        for key in keys:
            value = self._values.get(key)
            if value is not None:
                result.set(key, value)

        return result


def _source(pairs: ConcurrentStableList[tuple[str, str]]) -> _MapConfigSource:
    """按（键, 值）对构造参数源。"""
    mapping: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    for key, value in pairs:
        mapping.set(key, value)

    return _MapConfigSource(mapping)


class TestConstants(UnitCase):
    """参数键与代码默认值。"""

    def test_keys(self) -> None:
        """三个参数键与旧键口径固定。"""
        assert ARTIFACT_TTL_KEY == "print.artifact_ttl"
        assert PDF_SYNC_MAX_DOCS_KEY == "print.pdf.sync_max_docs"
        assert LEGACY_PDF_SYNC_MAX_DOCS_KEY == "export.pdf.sync_max_docs"
        assert CLEANUP_BATCH_SIZE_KEY == "print.cleanup_batch_size"

    def test_defaults(self) -> None:
        """代码默认：7 天 / 50 份 / 100 个作业。"""
        assert DEFAULT_ARTIFACT_TTL == 7 * 24 * 60 * 60
        assert DEFAULT_PDF_SYNC_MAX_DOCS == 50
        assert DEFAULT_CLEANUP_BATCH_SIZE == 100
        assert PrintLimits() == PrintLimits(
            artifact_ttl=DEFAULT_ARTIFACT_TTL,
            pdf_sync_max_docs=DEFAULT_PDF_SYNC_MAX_DOCS,
            cleanup_batch_size=DEFAULT_CLEANUP_BATCH_SIZE,
        )


class TestLoad(UnitCase):
    """参数加载：合法生效、缺失 / 非法回落默认。"""

    async def test_none_source_returns_defaults(self) -> None:
        """未接线参数源时全用代码默认。"""
        assert await PrintLimits.load(None) == PrintLimits()

    async def test_valid_values_are_applied(self) -> None:
        """三个键全部合法时按配置生效。"""
        limits = await PrintLimits.load(
            _source(
                ConcurrentStableList(
                    ((ARTIFACT_TTL_KEY, "60"), (PDF_SYNC_MAX_DOCS_KEY, "5"), (CLEANUP_BATCH_SIZE_KEY, "7"))
                )
            )
        )

        assert (limits.artifact_ttl, limits.pdf_sync_max_docs, limits.cleanup_batch_size) == (60, 5, 7)

    async def test_missing_keys_fall_back_to_defaults(self) -> None:
        """键缺失时逐项回落默认。"""
        limits = await PrintLimits.load(_MapConfigSource(ConcurrentStableDict()))

        assert limits == PrintLimits()

    async def test_legacy_key_is_used_when_new_key_absent(self) -> None:
        """新键缺失时回退读旧键（存量租户库只有旧键）。"""
        limits = await PrintLimits.load(_source(ConcurrentStableList(((LEGACY_PDF_SYNC_MAX_DOCS_KEY, "12"),))))

        assert limits.pdf_sync_max_docs == 12

    async def test_invalid_new_key_does_not_fall_back_to_legacy(self) -> None:
        """新键存在但值非法时直接用默认，不再回退旧键（避免旧值掩盖配置错误）。"""
        limits = await PrintLimits.load(
            _source(ConcurrentStableList(((PDF_SYNC_MAX_DOCS_KEY, "abc"), (LEGACY_PDF_SYNC_MAX_DOCS_KEY, "12"))))
        )

        assert limits.pdf_sync_max_docs == DEFAULT_PDF_SYNC_MAX_DOCS

    async def test_non_positive_values_fall_back(self) -> None:
        """非正值一律回落默认（0 会让产物立刻过期 / 每份都转后台）。"""
        limits = await PrintLimits.load(
            _source(ConcurrentStableList(((ARTIFACT_TTL_KEY, "0"), (CLEANUP_BATCH_SIZE_KEY, "-5"))))
        )

        assert limits.artifact_ttl == DEFAULT_ARTIFACT_TTL
        assert limits.cleanup_batch_size == DEFAULT_CLEANUP_BATCH_SIZE

    async def test_invalid_legacy_key_falls_back_to_default(self) -> None:
        """旧键存在但值非法时回落默认。"""
        limits = await PrintLimits.load(_source(ConcurrentStableList(((LEGACY_PDF_SYNC_MAX_DOCS_KEY, "many"),))))

        assert limits.pdf_sync_max_docs == DEFAULT_PDF_SYNC_MAX_DOCS

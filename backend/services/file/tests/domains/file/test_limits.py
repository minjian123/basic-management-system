"""文件域运行期参数（Kiwi 3375）：批量取数、缺失 / 非法 / 非正一律回落代码默认。

限额与白名单全部来自 `sys_config`（`file.upload.*` / `file.download.presign_ttl`）——上传能力
不得被配置面拖死，因此解析失败只告警、不抛业务错。本文件注入参数源替身，逐条驱动回落分支。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_file.domains.file.limits import (
    DEFAULT_MAX_FILE_SIZE,
    DEFAULT_MAX_UPLOAD_SIZE,
    DEFAULT_PRESIGN_TTL,
    MAX_FILE_SIZE_KEY,
    MAX_UPLOAD_SIZE_KEY,
    PRESIGN_TTL_KEY,
    WHITELIST_KEY,
    FileLimits,
)
from bms_file.domains.file.rules import DEFAULT_WHITELIST
from tests_support.file import StubConfigSource
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3375)


class TestDefaults(ServiceUnitCase):
    """代码默认与派生字段。"""

    def test_code_defaults(self) -> None:
        """不取数时用代码默认（整包 20MB / 单文件 2GB / 取址 1 小时）。"""
        limits = FileLimits()

        assert limits.max_upload_size == DEFAULT_MAX_UPLOAD_SIZE == 20 * 1024 * 1024
        assert limits.max_file_size == DEFAULT_MAX_FILE_SIZE == 2 * 1024 * 1024 * 1024
        assert limits.presign_ttl == DEFAULT_PRESIGN_TTL == 3600
        assert limits.whitelist_raw == DEFAULT_WHITELIST

    def test_whitelist_parsed_on_construction(self) -> None:
        """白名单在构造期解析成「扩展名 → 条目」（值对象不可变，派生字段不参与外部构造）。"""
        limits = FileLimits()

        assert limits.whitelist["pdf"].mime == "application/pdf"
        assert limits.whitelist["jpg"].mime == "image/jpeg"
        assert "exe" not in limits.whitelist

    async def test_load_without_source_uses_defaults(self) -> None:
        """参数源为 None 直接返回代码默认（不抛错）。"""
        limits = await FileLimits.load(None)

        assert limits.max_upload_size == DEFAULT_MAX_UPLOAD_SIZE
        assert limits.whitelist_raw == DEFAULT_WHITELIST


class TestLoadFromSource(ServiceUnitCase):
    """从参数源加载。"""

    async def test_parses_valid_values(self) -> None:
        """四键全部给出时按值生效，白名单原文替换后重新解析。"""
        source = StubConfigSource(
            ConcurrentStableDict(
                {
                    MAX_UPLOAD_SIZE_KEY: "1024",
                    MAX_FILE_SIZE_KEY: "2048",
                    PRESIGN_TTL_KEY: "60",
                    WHITELIST_KEY: "text/plain:txt",
                }
            )
        )

        limits = await FileLimits.load(source)

        assert limits.max_upload_size == 1024
        assert limits.max_file_size == 2048
        assert limits.presign_ttl == 60
        assert list(limits.whitelist) == ["txt"]

    async def test_invalid_values_fall_back(self) -> None:
        """非数字 / 非正数一律回落代码默认（配置写错不该让上传不可用）。"""
        source = StubConfigSource(
            ConcurrentStableDict(
                {
                    MAX_UPLOAD_SIZE_KEY: "abc",
                    MAX_FILE_SIZE_KEY: "0",
                    PRESIGN_TTL_KEY: "-5",
                }
            )
        )

        limits = await FileLimits.load(source)

        assert limits.max_upload_size == DEFAULT_MAX_UPLOAD_SIZE
        assert limits.max_file_size == DEFAULT_MAX_FILE_SIZE
        assert limits.presign_ttl == DEFAULT_PRESIGN_TTL

    async def test_empty_whitelist_value_falls_back(self) -> None:
        """白名单值为空串时回落缺省白名单（清空白名单等于关掉上传）。"""
        limits = await FileLimits.load(StubConfigSource(ConcurrentStableDict({WHITELIST_KEY: ""})))

        assert limits.whitelist_raw == DEFAULT_WHITELIST
        assert "txt" in limits.whitelist

    async def test_boundary_values(self) -> None:
        """边界：`1` 是合法最小正整数；超大值原样生效（不做上限夹取）。"""
        source = StubConfigSource(ConcurrentStableDict({MAX_UPLOAD_SIZE_KEY: "1", MAX_FILE_SIZE_KEY: "1099511627776"}))

        limits = await FileLimits.load(source)

        assert limits.max_upload_size == 1
        assert limits.max_file_size == 1099511627776

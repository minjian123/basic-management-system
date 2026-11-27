"""契约版本解析（Kiwi 2577）：`X.Y.Z` 主版本提取与非法的 fail-closed。

被测对象是插件机制与服务目录共用的唯一实现——口径分叉会让「同主版本兼容」判定漂移，
故重点覆盖「看起来像版本但不是」的输入（两段、四段、带尾随字符、非数字）。
"""

from __future__ import annotations

import pytest

from bms_core.core.version import CONTRACT_VERSION_RE, contract_major
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2577)


class TestContractMajor(UnitCase):
    """主版本提取：合法三段版取首段，其余一律 None。"""

    async def test_reads_major_of_three_segment_version(self) -> None:
        """标准三段版本：取首段为整数（段内按整数比较，不受前导零影响）。"""
        assert contract_major("1.2.3") == 1
        assert contract_major("10.0.0") == 10
        assert contract_major("01.2.3") == 1

    async def test_rejects_non_three_segment_forms(self) -> None:
        """两段 / 四段 / 空串 / 非数字一律 None（不做「尽量解析」）。"""
        for value in ("1.2", "1.2.3.4", "", "1..3", "a.b.c", "v1.2.3"):
            assert contract_major(value) is None, value

    async def test_rejects_trailing_characters(self) -> None:
        """尾随字符（换行 / 后缀）不算合法版本：`fullmatch` 口径，防 `1.2.3-beta` 被误判兼容。"""
        assert contract_major("1.2.3\n") is None
        assert contract_major("1.2.3-beta") is None

    async def test_pattern_is_fullmatch_based(self) -> None:
        """导出的正则是「格式定义」：`match` 能命中前缀，调用方必须用 `fullmatch`。"""
        assert CONTRACT_VERSION_RE.match("1.2.3-beta") is not None
        assert CONTRACT_VERSION_RE.fullmatch("1.2.3-beta") is None

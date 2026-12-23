"""审计链校验再导出（Kiwi 3238）：与基座同一把尺子。

链校验（断裂定位 / 跨月衔接 / 归档尾）上移基座后，`log` 域只留再导出——两域用同一个
`canonical_record` 与同一个 `BaseHashChain`，链口径才不会一边严一边松。
"""

from __future__ import annotations

import pytest

from bms_core.audit import verifier as base_verifier
from bms_platform.domains.log.services import verify as domain_verify
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3238)


class TestLogVerifyReexport(PlatformUnitCase):
    """再导出面与基座同一。"""

    async def test_all_lists_three_symbols(self) -> None:
        """`__all__` 恰为三项（类型清单 + 校验器 + 结果值对象）。"""
        assert sorted(domain_verify.__all__) == sorted(["LOG_TYPES", "AuditChainVerifier", "ChainVerifyOutcome"])

    async def test_symbols_are_same_objects(self) -> None:
        """三项与基座是同一对象。"""
        assert domain_verify.LOG_TYPES is base_verifier.LOG_TYPES
        assert domain_verify.AuditChainVerifier is base_verifier.AuditChainVerifier
        assert domain_verify.ChainVerifyOutcome is base_verifier.ChainVerifyOutcome

    async def test_log_types_cover_four_kinds(self) -> None:
        """端点缺省全量校验的四类（含字段级变更与开放接口日志）。"""
        assert list(domain_verify.LOG_TYPES) == ["operation", "login", "data_audit", "open"]

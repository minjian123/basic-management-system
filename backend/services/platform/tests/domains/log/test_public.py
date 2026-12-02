"""审计日志域公共出口（Kiwi 3233）：空占位，不导出域内实现。

日志查询 / 链校验的**读**由端点与内部服务调用方直接经本域服务取得，不提供跨域引用面——故出口保持
空占位。空出口也要有护栏：一旦有人把服务 / 仓储 / 路由塞进来，跨域就会绕过装配面直连域内实现。
"""

from __future__ import annotations

import importlib
from types import ModuleType

import pytest

from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3233)

_PUBLIC = "bms_platform.domains.log.public"


def _public() -> ModuleType:
    return importlib.import_module(_PUBLIC)


class TestLogPublic(PlatformUnitCase):
    """出口为空占位（只声明、不导出）。"""

    async def test_no_declared_exports(self) -> None:
        """不声明 `__all__`（出口没有可导出符号）。"""
        module = _public()

        assert not hasattr(module, "__all__")

    async def test_does_not_export_domain_implementations(self) -> None:
        """不导出域内实现类（跨域必须经能力域或装配面）。"""
        module = _public()
        leaked = (
            "AuditLogWriter",
            "OperationLogQueryService",
            "LoginLogQueryService",
            "LogShardRepository",
            "AuditChainVerifier",
            "router",
        )
        for name in leaked:
            assert not hasattr(module, name), f"公共出口不应导出 {name}"

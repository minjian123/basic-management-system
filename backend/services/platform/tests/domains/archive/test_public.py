"""归档域公共出口（Kiwi 3245）：空占位，不导出域内实现。

归档的读写全部经本域端点与内部服务走，跨域不引用归档实现——故出口保持空占位。空出口也要有护栏：
一旦有人把服务 / 仓储 / 路由塞进来，跨域就会绕过装配面直连域内实现（D2 唯一跨域引用面失效）。
"""

from __future__ import annotations

import importlib
from types import ModuleType

import pytest

from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3245)

_PUBLIC = "bms_platform.domains.archive.public"


def _public() -> ModuleType:
    return importlib.import_module(_PUBLIC)


class TestArchivePublic(PlatformUnitCase):
    """出口为空占位（只声明、不导出）。"""

    async def test_no_declared_exports(self) -> None:
        """不声明 `__all__`。"""
        module = _public()

        assert not hasattr(module, "__all__")

    async def test_does_not_export_domain_implementations(self) -> None:
        """不导出域内实现类（跨域必须经能力域或装配面）。"""
        module = _public()
        leaked = (
            "ArchivePolicyService",
            "ArchiveQueryService",
            "ArchiveExecutor",
            "ArchiveDisposeService",
            "ArchiveRecordRepository",
            "router",
        )
        for name in leaked:
            assert not hasattr(module, name), f"公共出口不应导出 {name}"

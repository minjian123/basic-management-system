"""四个入口零自建引擎（Kiwi 3534）：源码级护栏 + 单跑薄壳在位。

口径（16-2 详设 §5）：基座模块内不再出现 `create_async_engine`，也不自行构造
`EngineFactory` / `EngineRegistry`；一次性引擎只允许在 `ops/` 单跑薄壳里创建。
"""

from pathlib import Path

import pytest

from bms_core.core.paths import resolve_backend_root
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3534)

_BASE_MODULES = (
    "libs/bms_core/src/bms_core/i18n/seed.py",
    "libs/bms_core/src/bms_core/i18n/error_seed.py",
    "libs/bms_core/src/bms_core/help/coverage_cli.py",
    "services/platform/src/bms_platform/domains/help/cli.py",
)
"""四个入口（基座侧，不得自建引擎）。"""

_SHELLS = (
    "ops/seed_i18n.py",
    "ops/help_coverage.py",
    "ops/help_package.py",
)
"""单跑薄壳（允许创建一次性引擎 / 构造工厂）。"""


def _backend_root() -> Path:
    """后端工程根。"""
    return resolve_backend_root("alembic.ini")


class TestSeedEntryEngines(UnitCase):
    """入口引擎归属。"""

    def test_base_modules_do_not_create_engines(self) -> None:
        """四个基座模块零 `create_async_engine`、零工厂构造。"""
        for relative in _BASE_MODULES:
            text = (_backend_root() / relative).read_text(encoding="utf-8")
            assert "create_async_engine" not in text, relative
            assert "create_engine(" not in text, relative
            assert "EngineFactory(settings" not in text, relative
            assert "EngineRegistry(factory)" not in text, relative

    def test_single_run_shells_exist(self) -> None:
        """单跑薄壳仍在，且负责一次性引擎 / 工厂构造。"""
        for relative in _SHELLS:
            text = (_backend_root() / relative).read_text(encoding="utf-8")
            assert "main" in text, relative
        assert "create_async_engine" in (_backend_root() / "ops/seed_i18n.py").read_text(encoding="utf-8")
        assert "create_async_engine" in (_backend_root() / "ops/help_coverage.py").read_text(encoding="utf-8")
        assert "EngineFactory(" in (_backend_root() / "ops/help_package.py").read_text(encoding="utf-8")

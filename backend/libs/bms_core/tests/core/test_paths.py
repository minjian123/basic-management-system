"""后端工程根定位（Kiwi 2572）：环境变量优先、上溯找标记、两种异常都 fail-closed。

为什么不能静默回落：定位错的后果是「配置读到别处的文件」——比报错难查得多。
故两种失败（显式指定无效 / 向上找不到）都必须抛 `ConfigError`，且文案点明是哪种。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from bms_core.core.exceptions import ConfigError
from bms_core.core.paths import BACKEND_ROOT_ENV, resolve_backend_root
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2572)


class TestResolveBackendRoot(UnitCase):
    """四种输入形态：环境变量命中 / 环境变量无效 / 上溯命中 / 上溯失败。"""

    async def test_env_override_wins_when_marker_present(self) -> None:
        """环境变量指向含标记的目录：直接采用（不做链接解析、不再上溯）。"""
        root = self.workdir / "external-root"
        root.mkdir()
        (root / "config.toml").write_text("", encoding="utf-8")
        self.monkeypatch.setenv(BACKEND_ROOT_ENV, str(root))

        assert resolve_backend_root("config.toml", anchor=self.workdir / "nowhere" / "x.py") == root

    async def test_env_override_without_marker_fails_closed(self) -> None:
        """显式指定却无效：报错并点明变量与缺失标记，不回落去上溯。"""
        empty = self.workdir / "empty-root"
        empty.mkdir()
        self.monkeypatch.setenv(BACKEND_ROOT_ENV, str(empty))

        with pytest.raises(ConfigError, match=BACKEND_ROOT_ENV):
            resolve_backend_root("config.toml", anchor=empty / "x.py")

    async def test_walks_up_to_nearest_marker(self) -> None:
        """无环境变量：自 anchor 向上取**最近**的含标记目录（嵌套目录不会被更外层抢走）。"""
        self.monkeypatch.delenv(BACKEND_ROOT_ENV, raising=False)
        outer = self.workdir / "proj"
        inner = outer / "backend" / "libs" / "pkg"
        inner.mkdir(parents=True)
        (outer / "config.toml").write_text("", encoding="utf-8")
        (outer / "backend" / "config.toml").write_text("", encoding="utf-8")

        assert resolve_backend_root("config.toml", anchor=inner / "mod.py") == outer / "backend"

    async def test_missing_marker_everywhere_raises(self) -> None:
        """全链都没有标记：报错（工程布局异常），不返回当前目录糊弄过去。

        anchor 取盘符根：临时目录在工程内，若从临时目录上溯必然命中真实 `backend/config.toml`，
        测不到「找不到」分支。
        """
        self.monkeypatch.delenv(BACKEND_ROOT_ENV, raising=False)

        with pytest.raises(ConfigError, match="未找到后端工程根"):
            resolve_backend_root("never-exists.marker", anchor=Path(Path.cwd().anchor))

"""测试产物落点基址（Kiwi 2589）：钉定 / 未钉定两条路径。

重写口径：基址是**进程级路径状态**，属根系之外唯一的全局量——用例层用
`setup_layer` 保存、`cleanup_layer` 还原（不写夹具、不依赖用例执行顺序）。
"""

from __future__ import annotations

import pytest

from bms_core.testing import paths
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2589)


class TestProjectRoot(UnitCase):
    """基址解析：钉定值优先，空串取消钉定。"""

    async def setup_layer(self) -> None:
        """保存模块级钉定值（用例改的是全局变量，不是实例状态）。"""
        await super().setup_layer()
        self._saved_root = paths._project_root  # pyright: ignore[reportPrivateUsage]

    async def cleanup_layer(self) -> None:
        """还原钉定值（无论用例是否失败都执行）。"""
        paths._project_root = self._saved_root  # pyright: ignore[reportPrivateUsage]
        await super().cleanup_layer()

    async def test_falls_back_to_cwd(self) -> None:
        """未钉定（空串）时按当前工作目录解析：`chdir` 立即生效。"""
        paths.configure_project_root("")
        self.monkeypatch.chdir(self.workdir)

        assert paths.project_root() == self.workdir

    async def test_pinned_value_wins_over_cwd(self) -> None:
        """钉定后 `chdir` 不再影响解析：会话起始把基址固定住，用例改目录不会挪库。"""
        pinned = self.workdir / "pinned"
        pinned.mkdir()
        paths.configure_project_root(str(pinned))
        self.monkeypatch.chdir(self.workdir)

        assert paths.project_root() == pinned

    async def test_empty_string_undoes_previous_pin(self) -> None:
        """再钉一次空串即取消钉定，回落到当前工作目录。"""
        paths.configure_project_root(str(self.workdir / "first"))
        paths.configure_project_root("")
        self.monkeypatch.chdir(self.workdir)

        assert paths.project_root() == self.workdir

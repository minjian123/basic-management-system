"""帮助包命令行依赖注入（Kiwi 3534）：入口分发、缺依赖失败与错误映射。

口径（16-2 详设 §5）：`bms_platform.domains.help.cli` 不再自行构造引擎注册表 / 工厂；
本用例验注入缝、子命令分发与退出码，不连库、不写文件。
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import BizError
from bms_platform.domains.help import cli
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3534)


class TestHelpPackageInjection(PlatformUnitCase):
    """入口分发、依赖注入与错误映射。"""

    def test_lifecycle_requires_injected_dependencies(self) -> None:
        """未注入注册表 / 工厂时明确失败（退 2），不静默自建引擎。"""
        code = cli.main(ConcurrentStableList(("load", "--package", "pkg", "--tenant", "demo")))
        assert code == 2

    def test_lifecycle_dispatches_with_injected_dependencies(self) -> None:
        """注入后按子命令分发到 load / unload。"""
        calls: ConcurrentStableList[str] = ConcurrentStableList()

        async def _load(args: object, registry: object, factory: object) -> int:
            del args, registry, factory
            calls.add("load")
            return 0

        async def _unload(args: object, registry: object, factory: object) -> int:
            del args, registry, factory
            calls.add("unload")
            return 1

        self.monkeypatch.setattr(cli, "_run_load", _load)
        self.monkeypatch.setattr(cli, "_run_unload", _unload)
        registry = cast("Any", object())
        factory = cast("Any", object())
        assert (
            cli.main(
                ConcurrentStableList(("load", "--package", "pkg", "--tenant", "demo")),
                registry=registry,
                factory=factory,
            )
            == 0
        )
        assert (
            cli.main(
                ConcurrentStableList(("unload", "--product", "bms", "--all-tenants")),
                registry=registry,
                factory=factory,
            )
            == 1
        )
        assert list(calls) == ["load", "unload"]

    def test_checksum_does_not_require_dependencies(self) -> None:
        """`checksum` 是纯文件操作，未注入依赖也可执行。"""

        def _ok(_args: object) -> int:
            del _args
            return 0

        self.monkeypatch.setattr(cli, "_run_checksum", _ok)
        assert cli.main(ConcurrentStableList(("checksum", "--package", "pkg"))) == 0

    def test_business_error_maps_to_refused(self) -> None:
        """`BizError` → 1（校验 / 业务拒收）。"""

        def _fail(_args: object) -> int:
            raise BizError(10001, "拒绝")

        self.monkeypatch.setattr(cli, "_run_checksum", _fail)
        assert cli.main(ConcurrentStableList(("checksum", "--package", "pkg"))) == 1

    def test_execution_error_maps_to_failed(self) -> None:
        """执行期异常（`OSError`）→ 2。"""

        def _fail(_args: object) -> int:
            raise OSError("磁盘不可写")

        self.monkeypatch.setattr(cli, "_run_checksum", _fail)
        assert cli.main(ConcurrentStableList(("checksum", "--package", "pkg"))) == 2

    def test_usage_error_maps_to_64(self) -> None:
        """缺目标 → 64。"""
        with pytest.raises(SystemExit) as exc:
            cli.main(
                ConcurrentStableList(("load", "--package", "pkg")),
                registry=cast("Any", object()),
                factory=cast("Any", object()),
            )
        assert exc.value.code == 64

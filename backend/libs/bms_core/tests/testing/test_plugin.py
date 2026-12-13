"""测试基座插件（Kiwi 2590）：门名归一 / 会话入口 / 补丁与还原 / 唯一驱动。

重写口径：插件是全仓唯一的「会话入口 + 驱动」实现，用例直接调其函数验证契约——
会话级准备（删库重建、运行标识）、补丁与还原（会话工厂 / SQLite 连接）、
门名归一与门需求判定、驱动夹具对「非 Case 用例」的放行。
会改全局状态的用例一律在 `finally` 里复位（本会话仍要继续跑）。
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.testing import fixtures, paths, plugin
from bms_core.testing.case import UnitCase

pytestmark = [
    pytest.mark.kiwi_id(2590),
    pytest.mark.own_db("被测对象即建库 / 会话助手；探针库自造且用完即删", scope="create"),
]


class _PinnedRootCase(UnitCase):
    """本文件用例层公共段：测试库目录钉到 `tmp_path`，收尾还原。"""

    async def setup_layer(self) -> None:
        """钉住基址与方言（插件会话入口会改基址；本文件按串行档文件语义断言，故钉 `sqlite`）。"""
        await super().setup_layer()
        self._saved_root = paths._project_root  # pyright: ignore[reportPrivateUsage]
        paths.configure_project_root(str(self.workdir))
        self.monkeypatch.setenv(fixtures.TEST_DB_DIALECT_ENV, "sqlite")

    async def cleanup_layer(self) -> None:
        """还原基址。"""
        paths._project_root = self._saved_root  # pyright: ignore[reportPrivateUsage]
        await super().cleanup_layer()


class TestBusyTimeout(_PinnedRootCase):
    """忙等上限：环境变量解析，非法值回落缺省。"""

    async def test_reads_env_and_falls_back(self) -> None:
        """缺省 0.1s；合法值透传；非法值回落缺省（不抛错）。"""
        self.monkeypatch.delenv("BMS_TEST_SQLITE_BUSY_TIMEOUT", raising=False)
        assert plugin._busy_timeout_from_env() == 0.1  # pyright: ignore[reportPrivateUsage]

        self.monkeypatch.setenv("BMS_TEST_SQLITE_BUSY_TIMEOUT", "0.5")
        assert plugin._busy_timeout_from_env() == 0.5  # pyright: ignore[reportPrivateUsage]

        self.monkeypatch.setenv("BMS_TEST_SQLITE_BUSY_TIMEOUT", "abc")
        assert plugin._busy_timeout_from_env() == 0.1  # pyright: ignore[reportPrivateUsage]


class TestPrepareTestDir(_PinnedRootCase):
    """会话入口准备：只清残留初始化锁，**不删库、不清就绪标记**（测试进程永不删库）。"""

    async def test_stuck_lock_blocks(self) -> None:
        """残留 `.init.lock` 清不掉：直接失败（带锁开跑会拖成一堆假超时）。"""
        (fixtures.test_db_dir() / "stuck.init.lock").write_text("x", encoding="utf-8")
        real_unlink = Path.unlink

        def _unlink(self: Path, missing_ok: bool = False) -> None:
            if self.name == "stuck.init.lock":
                raise PermissionError("占用中")
            real_unlink(self, missing_ok=missing_ok)

        self.monkeypatch.setattr(Path, "unlink", _unlink)

        with pytest.raises(RuntimeError, match="残留初始化锁清理失败"):
            plugin._prepare_test_dir()  # pyright: ignore[reportPrivateUsage]


class TestCollectionEntry(_PinnedRootCase):
    """收集阶段收尾：控制器补建漏项，worker 只等不抢锁。"""

    async def test_skips_when_no_shared_database_needed(self) -> None:
        """不收共享库夹具的会话：本钩子不做事（三库底座由会话入口负责）。"""
        called: ConcurrentStableList[Any] = ConcurrentStableList()

        def _record(names: Any, **_kwargs: Any) -> None:
            called.append(names)

        self.monkeypatch.setattr(fixtures, "prepare_shared_databases", _record)

        plugin.pytest_collection_modifyitems(
            cast("Any", None), cast("Any", [SimpleNamespace(fixturenames={"tmp_path"})])
        )

        assert called == []

    async def test_collection_only_waits_never_builds(self) -> None:
        """收集完成只校验：一律 `wait_only`（建库在会话入口，worker 绝不抢锁重建）。"""
        calls: ConcurrentStableList[Any] = ConcurrentStableList()

        def _record(names: Any, **kwargs: Any) -> None:
            calls.append((list(names), kwargs.get("wait_only")))

        self.monkeypatch.setattr(fixtures, "prepare_shared_databases", _record)

        plugin.pytest_collection_modifyitems(
            cast("Any", None), cast("Any", [SimpleNamespace(fixturenames={"shared_platform_db_url"})])
        )

        assert calls == [(["platform"], True)]


class TestSessionStart(_PinnedRootCase):
    """会话入口 = 初始化阶段（控制器建三库，worker 不重复建）。"""

    async def test_controller_builds_core_databases(self) -> None:
        """控制器：会话一开就建三库底座（xdist 下控制器不收集用例，故不能放到收集钩子）。"""
        calls: ConcurrentStableList[Any] = ConcurrentStableList()

        def _record(names: Any, **_kwargs: Any) -> None:
            calls.append(tuple(names))

        self.monkeypatch.setattr(fixtures, "prepare_shared_databases", _record)
        self.monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
        session = cast("Any", SimpleNamespace(config=SimpleNamespace(option=SimpleNamespace(dist=None))))

        plugin.pytest_sessionstart(session)  # pyright: ignore[reportPrivateUsage]

        assert calls == [tuple(fixtures.ALL_SHARED_DB_NAMES)]
        assert session.config.option.dist == "loadgroup"

    async def test_worker_does_not_build(self) -> None:
        """worker：会话入口不建库（初始化由控制器一次性完成）。"""
        calls: ConcurrentStableList[Any] = ConcurrentStableList()

        def _record(names: Any, **_kwargs: Any) -> None:
            calls.append(tuple(names))

        self.monkeypatch.setattr(fixtures, "prepare_shared_databases", _record)
        self.monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw0")
        session = cast("Any", SimpleNamespace(config=SimpleNamespace(option=SimpleNamespace(dist=None))))

        plugin.pytest_sessionstart(session)  # pyright: ignore[reportPrivateUsage]

        assert calls == []


class TestConfigureBranches(_PinnedRootCase):
    """`pytest_configure` 的分支：无 basetemp、worker 进程、隔离提示。"""

    async def test_configure_without_basetemp_and_in_worker(self) -> None:
        """无 basetemp 不建父目录；worker 进程不重复准备测试目录；隔离模式打印提示。"""

        def _get_plugin(name: str) -> object:
            del name
            return object()

        config = SimpleNamespace(
            option=SimpleNamespace(basetemp=""),
            pluginmanager=SimpleNamespace(get_plugin=_get_plugin),
        )
        self.monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw0")
        self.monkeypatch.setenv(fixtures.ISOLATED_ENV, "1")
        prepared: ConcurrentStableList[str] = ConcurrentStableList()
        self.monkeypatch.setattr(plugin, "_prepare_test_dir", lambda: prepared.append("called"))

        try:
            plugin.pytest_configure(config)  # type: ignore[arg-type]
        finally:
            paths.configure_project_root(str(self.workdir))
            os.environ.pop("PYTEST_XDIST_WORKER", None)
            self.monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)

        assert prepared == []
        assert fixtures.ISOLATED_ENV in self.capsys.readouterr().out

    async def test_selector_loop_skipped_on_non_windows(self) -> None:
        """非 Windows 平台直接返回：不碰事件循环策略（Linux / CI 无此差异）。"""
        self.monkeypatch.setattr(plugin, "sys", SimpleNamespace(platform="linux"))

        plugin._ensure_selector_event_loop()  # pyright: ignore[reportPrivateUsage]


class TestRestoreAndDriverPassThrough(_PinnedRootCase):
    """补丁还原的收敛路径与驱动夹具对非 Case 用例的放行。

    还原会改进程级补丁，用例在 `finally` 里重新打上——本会话的其余用例仍按 autocommit 口径跑。
    """

    async def test_restore_twice_then_unconfigure_is_noop(self) -> None:
        """还原一次真正复位；再还原 / 会话结束钩子只走提前返回（不重复改全局）。"""
        try:
            plugin._restore_sqlite_connections()  # pyright: ignore[reportPrivateUsage]
            plugin._restore_session_factory()  # pyright: ignore[reportPrivateUsage]
            assert plugin._original_session_create is None  # pyright: ignore[reportPrivateUsage]
            assert plugin._original_sqlite_connect is None  # pyright: ignore[reportPrivateUsage]
            plugin.pytest_unconfigure(None)  # type: ignore[arg-type]
        finally:
            plugin._patch_session_factory_autocommit()  # pyright: ignore[reportPrivateUsage]
            plugin._patch_sqlite_connections()  # pyright: ignore[reportPrivateUsage]
        assert plugin._original_session_create is not None  # pyright: ignore[reportPrivateUsage]
        assert plugin._original_sqlite_connect is not None  # pyright: ignore[reportPrivateUsage]

    async def test_case_lifecycle_passes_through_non_case(self) -> None:
        """驱动夹具遇到非 Case 实例：直接放行（yield 后结束，不跑基类生命周期）。"""
        request = SimpleNamespace(instance=None)
        # pytest 禁止直接调夹具，取底层实现（`__wrapped__`）验证分支
        body: Any = plugin.case_lifecycle.__wrapped__  # type: ignore[attr-defined]
        generator = cast("AsyncIterator[None]", body(request, self.workdir, self.capsys, self.monkeypatch))
        assert await anext(generator) is None
        with pytest.raises(StopAsyncIteration):
            await anext(generator)

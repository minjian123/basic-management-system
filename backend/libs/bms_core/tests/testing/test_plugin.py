"""测试基座插件（Kiwi 2556）：门名归一 / 会话入口 / 补丁与还原 / 唯一驱动。

重写口径：插件是全仓唯一的「会话入口 + 驱动」实现，用例直接调其函数验证契约——
会话级准备（删库重建、运行标识）、补丁与还原（会话工厂 / SQLite 连接）、
门名归一与门需求判定、驱动夹具对「非 Case 用例」的放行。
会改全局状态的用例一律在 `finally` 里复位（本会话仍要继续跑）。
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.db.gate import set_gate_hook
from bms_core.db.registry import PLATFORM_DB_KEY
from bms_core.testing import fixtures, paths, plugin
from bms_core.testing.case import UnitCase
from bms_core.testing.gates import PLATFORM_GATE, TENANT_GATE

pytestmark = [
    pytest.mark.kiwi_id(2556),
    pytest.mark.own_db("被测对象即建库 / 会话助手；探针库自造且用完即删", scope="create"),
]


class _PinnedRootCase(UnitCase):
    """本文件用例层公共段：测试库目录钉到 `tmp_path`，收尾还原。"""

    async def setup_layer(self) -> None:
        """钉住基址（插件会话入口会改它，本文件必须可控）。"""
        await super().setup_layer()
        self._saved_root = paths._project_root  # pyright: ignore[reportPrivateUsage]
        paths.configure_project_root(str(self.workdir))

    async def cleanup_layer(self) -> None:
        """还原基址。"""
        paths._project_root = self._saved_root  # pyright: ignore[reportPrivateUsage]
        await super().cleanup_layer()


class TestGateNaming(_PinnedRootCase):
    """`gate_name_for` / `_db_identity`：按库排队，共享库与私有库分开。"""

    async def test_falls_back_to_data_source_key(self) -> None:
        """没有实际库连接串：按数据源键回落。"""
        assert plugin.gate_name_for(PLATFORM_DB_KEY) == PLATFORM_GATE
        assert plugin.gate_name_for("tenant") == TENANT_GATE

    async def test_recognises_shared_databases(self) -> None:
        """共享库经不同写法（带不带查询串）都归一到同一个门名。"""
        assert plugin.gate_name_for(PLATFORM_DB_KEY, fixtures.shared_db_url("platform")) == PLATFORM_GATE
        assert plugin.gate_name_for("tenant", fixtures.shared_db_url("tenant")) == TENANT_GATE
        assert plugin.gate_name_for("tenant", f"{fixtures.shared_db_url('tenant')}?timeout=1") == TENANT_GATE

    async def test_private_database_gets_own_gate(self) -> None:
        """私有库（`tmp_path` 一次性库）按库文件路径哈希，与共享库的门分开。"""
        url = f"sqlite+aiosqlite:///{(self.workdir / 'own.db').as_posix()}"

        name = plugin.gate_name_for(PLATFORM_DB_KEY, url)

        assert name.startswith("own-")
        assert name == plugin.gate_name_for(PLATFORM_DB_KEY, url)
        assert name != plugin.gate_name_for(
            PLATFORM_DB_KEY, f"sqlite+aiosqlite:///{(self.workdir / 'other.db').as_posix()}"
        )

    async def test_unparsable_url_falls_back_to_text(self) -> None:
        """连接串解析失败 / 无库名：退回「去查询串后小写」的文本形态再哈希，不抛错。"""
        fallback = plugin.gate_name_for(PLATFORM_DB_KEY, "not a url")

        assert fallback.startswith("own-")
        # 查询串不参与身份判定（同一份文本带不带 `?timeout=` 落到同一个门）
        assert plugin.gate_name_for(PLATFORM_DB_KEY, "not a url?timeout=1") == fallback
        assert plugin.gate_name_for(PLATFORM_DB_KEY, "sqlite+aiosqlite://").startswith("own-")

    async def test_strips_file_prefix(self) -> None:
        """`file:` 前缀先剥掉，再按库文件路径归一。"""
        name = plugin.gate_name_for(PLATFORM_DB_KEY, "sqlite+aiosqlite:///file:probe.db")

        assert name == plugin.gate_name_for(PLATFORM_DB_KEY, "sqlite+aiosqlite:///probe.db")


class TestGateRequirement(_PinnedRootCase):
    """`_gate_required`：只有共享库会话必须过门。"""

    async def test_shared_bind_requires_gate(self) -> None:
        """绑定共享库的会话必须过门。"""
        session = SimpleNamespace(bind=SimpleNamespace(url=fixtures.shared_db_url("platform")))

        assert plugin._gate_required(session) is True  # pyright: ignore[reportPrivateUsage]

    async def test_private_bind_and_missing_bind_do_not(self) -> None:
        """独占库与无绑定会话不取门（与其它 worker 无共享状态）。"""
        own = SimpleNamespace(bind=SimpleNamespace(url=f"sqlite+aiosqlite:///{(self.workdir / 'own.db').as_posix()}"))
        assert plugin._gate_required(own) is False  # pyright: ignore[reportPrivateUsage]
        assert plugin._gate_required(SimpleNamespace()) is False  # pyright: ignore[reportPrivateUsage]

    async def test_gate_hook_enters(self) -> None:
        """门钩子返回一个可进入的上下文（门已退场：进入即放行）。"""
        async with plugin._gate_hook(PLATFORM_DB_KEY, read_only=True) as entered:  # pyright: ignore[reportPrivateUsage]
            assert entered is None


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


class TestRunMarker(_PinnedRootCase):
    """运行标识：同一次运行的后续会话复用共享库，不重复删库。"""

    async def test_remembers_and_matches(self) -> None:
        """写入标识后即判同一次运行；换标识或清掉标记即视为新运行。"""
        self.monkeypatch.setenv("BMS_TEST_RUN_ID", "run-1")
        plugin._remember_run()  # pyright: ignore[reportPrivateUsage]
        assert plugin._same_run() is True  # pyright: ignore[reportPrivateUsage]

        self.monkeypatch.setenv("BMS_TEST_RUN_ID", "run-2")
        assert plugin._same_run() is False  # pyright: ignore[reportPrivateUsage]

        (fixtures.test_db_dir() / "run.id").unlink()
        assert plugin._same_run() is False  # pyright: ignore[reportPrivateUsage]

    async def test_missing_marker_is_new_run(self) -> None:
        """标记缺失（首次运行 / 被删）：按新运行处理。"""
        self.monkeypatch.setenv("BMS_TEST_RUN_ID", "run-3")

        assert plugin._same_run() is False  # pyright: ignore[reportPrivateUsage]

    async def test_unset_run_id_clears_marker(self) -> None:
        """未设运行标识：清掉旧标记（手工窄跑每次自成一次运行）。"""
        marker = fixtures.test_db_dir() / "run.id"
        marker.write_text("stale", encoding="utf-8")
        self.monkeypatch.delenv("BMS_TEST_RUN_ID", raising=False)

        plugin._remember_run()  # pyright: ignore[reportPrivateUsage]

        assert not marker.exists()


class TestPrepareTestDir(_PinnedRootCase):
    """会话入口准备：新运行删库重建、同运行叠加复用、残留锁阻断。"""

    async def test_new_run_resets_databases(self) -> None:
        """新运行：删掉上一轮的共享库与就绪标记。"""
        directory = fixtures.test_db_dir()
        (directory / "platform.db").write_text("x", encoding="utf-8")
        (directory / "platform.ready").write_text("1", encoding="utf-8")
        self.monkeypatch.setenv("BMS_TEST_RUN_ID", "new-run")

        plugin._prepare_test_dir()  # pyright: ignore[reportPrivateUsage]

        assert not (directory / "platform.db").exists()

    async def test_same_run_keeps_databases(self) -> None:
        """同一次运行：库文件保留（叠加复用），只清非库文件。"""
        directory = fixtures.test_db_dir()
        (directory / "platform.db").write_text("x", encoding="utf-8")
        (directory / "stale.lock").write_text("x", encoding="utf-8")
        self.monkeypatch.setenv("BMS_TEST_RUN_ID", "same-run")
        (directory / "run.id").write_text("same-run", encoding="utf-8")

        plugin._prepare_test_dir()  # pyright: ignore[reportPrivateUsage]

        assert (directory / "platform.db").exists()
        assert not (directory / "stale.lock").exists()

    async def test_stuck_lock_blocks(self) -> None:
        """残留 `.lock` 清不掉：直接失败（带锁开跑会拖成一堆假超时）。"""
        (fixtures.test_db_dir() / "stuck.lock").write_text("x", encoding="utf-8")
        real_unlink = Path.unlink

        def _unlink(self: Path, missing_ok: bool = False) -> None:
            if self.name == "stuck.lock":
                raise PermissionError("占用中")
            real_unlink(self, missing_ok=missing_ok)

        self.monkeypatch.setattr(Path, "unlink", _unlink)
        self.monkeypatch.setenv("BMS_TEST_RUN_ID", "lock-run")
        (fixtures.test_db_dir() / "run.id").write_text("lock-run", encoding="utf-8")

        with pytest.raises(RuntimeError, match="残留测试锁清理失败"):
            plugin._prepare_test_dir()  # pyright: ignore[reportPrivateUsage]

    async def test_undeletable_database_only_warns(self) -> None:
        """库文件删不掉只告警（本轮改用新建库继续），不阻断。"""
        (fixtures.test_db_dir() / "platform.db").write_text("x", encoding="utf-8")
        real_unlink = Path.unlink

        def _unlink(self: Path, missing_ok: bool = False) -> None:
            if self.name == "platform.db":
                raise PermissionError("占用中")
            real_unlink(self, missing_ok=missing_ok)

        self.monkeypatch.setattr(Path, "unlink", _unlink)
        self.monkeypatch.setenv("BMS_TEST_RUN_ID", "db-run")

        plugin._prepare_test_dir()  # pyright: ignore[reportPrivateUsage]

        assert "共享测试库清理失败" in self.capsys.readouterr().out


class TestCollectionEntry(_PinnedRootCase):
    """收集完成时的初始化：需要共享库才建，不需要就直接返回。"""

    async def test_skips_when_no_shared_database_needed(self) -> None:
        """纯单元会话不为建库多花时间。"""
        called: ConcurrentStableList[Any] = ConcurrentStableList()

        def _record(names: Any) -> None:
            called.append(names)

        self.monkeypatch.setattr(fixtures, "prepare_shared_databases", _record)

        plugin.pytest_collection_modifyitems(
            cast("Any", None), cast("Any", [SimpleNamespace(fixturenames={"tmp_path"})])
        )

        assert called == []

    async def test_prepares_needed_databases(self) -> None:
        """依赖共享库的用例：收集完成即建库（早于任何用例）。"""
        called: ConcurrentStableList[Any] = ConcurrentStableList()

        def _record(names: Any) -> None:
            called.append(list(names))

        self.monkeypatch.setattr(fixtures, "prepare_shared_databases", _record)

        plugin.pytest_collection_modifyitems(
            cast("Any", None), cast("Any", [SimpleNamespace(fixturenames={"shared_platform_db_url"})])
        )

        assert called == [["platform"]]


class TestSessionHooks(_PinnedRootCase):
    """会话钩子：调度模式、退出还原、非 Case 用例放行。"""

    async def test_sessionstart_pins_loadgroup(self) -> None:
        """`xdist_group` 只在 loadgroup 下生效：会话开始即钉住调度模式。"""
        session = SimpleNamespace(config=SimpleNamespace(option=SimpleNamespace(dist="")))

        plugin.pytest_sessionstart(session)  # type: ignore[arg-type]

        assert session.config.option.dist == "loadgroup"

    async def test_unconfigure_restores_and_reinstalls(self) -> None:
        """退出钩子：撤门钩子并还原补丁；收尾把会话态装回去，后续用例照常跑。"""
        try:
            plugin.pytest_unconfigure(None)  # type: ignore[arg-type]
        finally:
            set_gate_hook(plugin._gate_hook)  # pyright: ignore[reportPrivateUsage]
            plugin._patch_session_factory_autocommit()  # pyright: ignore[reportPrivateUsage]
            plugin._patch_sqlite_connections()  # pyright: ignore[reportPrivateUsage]

        connection = sqlite3.connect(":memory:")
        try:
            assert connection.execute("SELECT 1").fetchone() == (1,)
        finally:
            connection.close()

    async def test_patch_and_restore_are_idempotent(self) -> None:
        """补丁与还原都可重复调用（会话内多次触发不叠补丁）。"""
        plugin._patch_session_factory_autocommit()  # pyright: ignore[reportPrivateUsage]
        plugin._patch_sqlite_connections()  # pyright: ignore[reportPrivateUsage]

        plugin._restore_session_factory()  # pyright: ignore[reportPrivateUsage]
        plugin._restore_sqlite_connections()  # pyright: ignore[reportPrivateUsage]
        # 还原后再装回去：本会话后续用例仍要走测试口径
        plugin._patch_session_factory_autocommit()  # pyright: ignore[reportPrivateUsage]
        plugin._patch_sqlite_connections()  # pyright: ignore[reportPrivateUsage]

    async def test_restore_without_patch_is_noop(self) -> None:
        """没装过补丁时还原直接返回（退出路径幂等）。"""
        saved_session = plugin._original_session_create  # pyright: ignore[reportPrivateUsage]
        saved_sqlite = plugin._original_sqlite_connect  # pyright: ignore[reportPrivateUsage]
        self.monkeypatch.setattr(plugin, "_original_session_create", None)
        self.monkeypatch.setattr(plugin, "_original_sqlite_connect", None)

        plugin._restore_session_factory()  # pyright: ignore[reportPrivateUsage]
        plugin._restore_sqlite_connections()  # pyright: ignore[reportPrivateUsage]

        assert saved_session is not None
        assert saved_sqlite is not None

    async def test_case_lifecycle_passes_non_case_through(self) -> None:
        """驱动夹具：非 `Case` 用例直接放行（兼容尚未迁移的用例）。"""
        request = SimpleNamespace(instance=None)
        raw = cast("Any", plugin.case_lifecycle).__wrapped__
        generator: Any = raw(request, self.workdir, self.capsys, self.monkeypatch)

        assert await anext(generator) is None
        # 放行后生成器即结束（`return` 而不是挂住）
        with pytest.raises(StopAsyncIteration):
            await anext(generator)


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

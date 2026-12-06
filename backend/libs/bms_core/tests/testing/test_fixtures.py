"""测试公共夹具（Kiwi 2583）：基址 / 共享库准备 / 版本戳 / 隔离环境。

重写口径：夹具本身不「跑」，用例直接调其**裸函数**（`__wrapped__`）验证契约——
共享库建库走 `tmp_path` 下的临时库，绝不触碰会话共享库；准备回调与锁等待用替身驱动，
真实建库只做最小验证。

本文件被测对象就是「基址与隔离环境」，故用例层公共段 `_PinnedRootCase` 只做两件事：
把基址钉到 `tmp_path`、收尾还原（含雪花 WorkerId），不承载任何业务资源。
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.cache.memory import MemoryCacheRegion
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.core.config import Settings, get_settings
from bms_core.core.exceptions import ConfigError
from bms_core.testing import fixtures, paths
from bms_core.testing.case import UnitCase
from bms_core.testing.namespace import Namespace

pytestmark = [
    pytest.mark.kiwi_id(2583),
    pytest.mark.own_db("被测对象即建库 / 会话助手；探针库自造且用完即删", scope="create"),
    # 探测引擎的方言分流要按连接串断言（只构造引擎、不建连）：按窄标记放行连接串字面量。
    pytest.mark.dialect_literal("方言能力：探测引擎按连接串分流，不建库不建连"),
]


def _wrapped(fixture: object) -> Any:
    """取夹具的裸函数（`pytest.fixture` 包装层的 `__wrapped__`）。"""
    return cast("Any", fixture).__wrapped__


class _PinnedRootCase(UnitCase):
    """本文件用例层公共段：钉住测试产物基址，收尾还原。"""

    async def setup_layer(self) -> None:
        """把基址钉到 `tmp_path`，并记下雪花 WorkerId（隔离夹具会改它）。

        方言钉住 `postgres`：SQLite 档已废止（2026-11-30），本文件只按并行档判据断言。
        """
        from bms_core.core.id import id_generator

        await super().setup_layer()
        self.monkeypatch.setenv(fixtures.TEST_DB_DIALECT_ENV, "postgres")
        self._saved_root = paths._project_root  # pyright: ignore[reportPrivateUsage]
        self._saved_worker = int(getattr(id_generator, "_worker_id", 0))
        paths.configure_project_root(str(self.workdir))

    async def cleanup_layer(self) -> None:
        """还原基址与 WorkerId（无论用例是否失败）。"""
        from bms_core.core.id import id_generator

        paths._project_root = self._saved_root  # pyright: ignore[reportPrivateUsage]
        id_generator.reconfigure(self._saved_worker)
        await super().cleanup_layer()


class _Request:
    """`pytest.FixtureRequest` 的最小替身（只实现 `getfixturevalue` 与 `node`）。"""

    def __init__(
        self, values: ConcurrentStableDict[str, Any] | None = None, nodeid: str = "tests/test_x.py::test_y"
    ) -> None:
        """保存可用夹具值与 nodeid。"""
        self._values: ConcurrentStableDict[str, Any] = values if values is not None else ConcurrentStableDict()
        self.node = SimpleNamespace(nodeid=nodeid)

    def getfixturevalue(self, name: str) -> Any:
        """取值；缺失时按 pytest 语义抛 `FixtureLookupError`。"""
        if name in self._values:
            return self._values[name]
        raise pytest.FixtureLookupError(name, self)  # pyright: ignore[reportArgumentType]

    def _get_fixturestack(self) -> ConcurrentStableList[Any]:
        """`FixtureLookupError` 构造时要读的夹具栈（替身给空栈）。"""
        return ConcurrentStableList()


class TestEnvironmentIsolation(_PinnedRootCase):
    """环境隔离：清 `BMS_`、注入测试口径、复位副作用。"""

    async def test_worker_id_derives_from_xdist(self) -> None:
        """串行 0、`gwN` → N+1；非 xdist 命名（`gw` / 其它）回落 0。"""
        from bms_core.core.id import MAX_WORKER_ID

        self.monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
        assert fixtures.worker_id_for_snowflake() == 0

        self.monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw0")
        assert fixtures.worker_id_for_snowflake() == 1

        self.monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw3")
        assert fixtures.worker_id_for_snowflake() == 4

        self.monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw")
        assert fixtures.worker_id_for_snowflake() == 0

        self.monkeypatch.setenv("PYTEST_XDIST_WORKER", f"gw{MAX_WORKER_ID + 5}")
        assert fixtures.worker_id_for_snowflake() == 5

    async def test_isolate_settings_writes_env_and_resets(self) -> None:
        """函数级隔离：写入测试口径环境（模板关闭、真实 provider 关闭、WorkerId 注入），退出复位。"""
        generator = _wrapped(fixtures.isolate_settings)(self.monkeypatch)
        next(generator)

        assert os.environ["BMS_DATABASE__PLATFORM__URL_TEMPLATE"] == ""
        assert os.environ["BMS_REDIS__PROVIDER"] == ""
        assert os.environ["BMS_CACHE__PROVIDER"] == "memory"
        assert os.environ["BMS_EVENT_CONSUMER__ENABLED"] == "false"
        assert os.environ["BMS_APP__WORKER_ID"] == str(fixtures.worker_id_for_snowflake())
        assert Settings.model_config.get("env_file") is None

        with pytest.raises(StopIteration):
            next(generator)

    async def test_isolated_env_module_restores_environment(self) -> None:
        """模块级隔离：进入即写入同一套环境，退出时环境与配置模型整体还原。"""
        self.monkeypatch.setenv("BMS_PROBE_BEFORE", "1")
        self.monkeypatch.setenv("BMS_TEST_KEEP", "1")
        previous_env_file = Settings.model_config.get("env_file")

        generator = _wrapped(fixtures.isolated_env_module)()
        next(generator)
        assert "BMS_PROBE_BEFORE" not in os.environ
        assert os.environ["BMS_TEST_KEEP"] == "1"
        assert os.environ["BMS_CACHE__PROVIDER"] == "memory"

        # 退出时新增的 `BMS_` 键一并清掉（模块级隔离不向外泄漏）
        os.environ["BMS_PROBE_AFTER"] = "1"

        with pytest.raises(StopIteration):
            next(generator)
        assert os.environ["BMS_PROBE_BEFORE"] == "1"
        assert "BMS_PROBE_AFTER" not in os.environ
        assert Settings.model_config.get("env_file") == previous_env_file

    async def test_apply_module_loop_scope_marks_only_async_items_in_directory(self) -> None:
        """模块级循环作用域：只给目录内的 async 用例加标记，目录外与同步用例不动。"""

        async def _async_case() -> None:
            pass

        def _sync_case() -> None:
            pass

        class _Item:
            def __init__(self, path: Path, function: Any) -> None:
                self.path = path
                self.function = function
                self.markers: ConcurrentStableList[Any] = ConcurrentStableList()

            def add_marker(self, marker: Any) -> None:
                self.markers.append(marker)

        inside = _Item(self.workdir / "test_a.py", _async_case)
        outside = _Item(self.workdir.parent / "test_b.py", _async_case)
        sync = _Item(self.workdir / "test_c.py", _sync_case)

        fixtures.apply_module_loop_scope([inside, outside, sync], self.workdir)

        assert len(inside.markers) == 1
        assert outside.markers == []
        assert sync.markers == []

    async def test_apply_platform_db_skips_without_url(self) -> None:
        """无平台库 URL 的套件跳过注入（不报错、不改环境）。"""
        before = os.environ.get("BMS_DATABASE__PLATFORM__URL")

        assert fixtures.apply_platform_db(None, self.monkeypatch) is False
        assert os.environ.get("BMS_DATABASE__PLATFORM__URL") == before


class TestContextAndCaches(_PinnedRootCase):
    """请求上下文 / 插件注册表 / 拓扑 / 租户缓存的复位。"""

    async def test_reset_request_context_clears_context_vars(self) -> None:
        """用例结束复位请求上下文：链路 / 请求 / 来源 / 租户 / 用户全部置空。"""
        from bms_core.core import context

        context.current_trace_id.set("t")
        context.current_request_id.set("r")
        context.current_client_ip.set("1.2.3.4")
        context.current_tenant.set("demo")
        context.current_tenant_id.set("1")
        context.current_user_id.set(2)

        generator = _wrapped(fixtures.reset_request_context)()
        next(generator)
        with pytest.raises(StopIteration):
            next(generator)

        assert context.current_trace_id.get() is None
        assert context.current_request_id.get() is None
        assert context.current_client_ip.get() is None
        assert context.current_tenant.get() is None
        assert context.current_tenant_id.get() is None
        assert context.current_user_id.get() is None

    async def test_reset_plugin_registry_unfreezes_before_and_after(self) -> None:
        """插件注册表前后各复位一次（导入期可能已冻结，前后都要摘）。"""
        from bms_core.core.plugin import default_plugin_registry

        registry = default_plugin_registry()
        registry._plugins = {}  # pyright: ignore[reportPrivateUsage,reportAttributeAccessIssue]  # 伪造「已构建」态
        generator = _wrapped(fixtures.reset_plugin_registry)()
        next(generator)
        assert registry._plugins is None  # pyright: ignore[reportPrivateUsage,reportAttributeAccessIssue]

        registry._plugins = {}  # pyright: ignore[reportPrivateUsage,reportAttributeAccessIssue]
        with pytest.raises(StopIteration):
            next(generator)
        assert registry._plugins is None  # pyright: ignore[reportPrivateUsage,reportAttributeAccessIssue]

    async def test_isolated_topology_saves_and_restores_state(self) -> None:
        """拓扑状态是进程级全局：用例前留存、用例后恢复（不留脏域集合）。"""
        from bms_core.collaboration.topology import topology_state

        before = topology_state()
        generator = _wrapped(fixtures.isolated_topology)()
        next(generator)
        with pytest.raises(StopIteration):
            next(generator)

        assert topology_state() == before

    async def test_clear_tenant_cache_variants(self) -> None:
        """租户源缓存只清内存区：无 `state` / 非内存区都直接跳过。"""
        cache = MemoryCacheRegion()
        cache.set("tenant:demo", object(), ttl=0)
        app = SimpleNamespace(state=SimpleNamespace(tenant_source=SimpleNamespace(cache=cache)))

        fixtures.clear_tenant_cache(app)

        assert cache.get("tenant:demo") is None
        fixtures.clear_tenant_cache(object())
        fixtures.clear_tenant_cache(SimpleNamespace(state=SimpleNamespace(tenant_source=None)))
        foreign = SimpleNamespace(clear=lambda: pytest.fail("非内存区不该被清"))
        fixtures.clear_tenant_cache(
            SimpleNamespace(state=SimpleNamespace(tenant_source=SimpleNamespace(cache=foreign)))
        )

    async def test_service_settings_returns_service_slot(self) -> None:
        """服务配置取的是该服务槽里的实例（默认单例之外的那一份）。"""
        settings = fixtures.service_settings("platform")

        assert isinstance(settings, Settings)
        assert settings is not get_settings()


class TestPathsAndIsolationSwitch(_PinnedRootCase):
    """测试产物目录、共享库路径与隔离调试开关。"""

    async def test_isolation_switch_and_notice(self) -> None:
        """隔离调试开关：默认关；`1` 打开并给出醒目提示；假值（0/false/no/空）一律视为关。"""
        self.monkeypatch.delenv(fixtures.ISOLATED_ENV, raising=False)
        assert fixtures.isolation_enabled() is False
        assert fixtures.isolation_notice() == ""

        for value in ("0", "false", "no", ""):
            self.monkeypatch.setenv(fixtures.ISOLATED_ENV, value)
            assert fixtures.isolation_enabled() is False

        self.monkeypatch.setenv(fixtures.ISOLATED_ENV, "1")
        assert fixtures.isolation_enabled() is True
        notice = fixtures.isolation_notice()
        assert fixtures.ISOLATED_ENV in notice
        assert "test-db-isolated" in notice

    async def test_test_db_dir_follows_isolation_switch(self) -> None:
        """常规模式落 `.cache/test`；隔离调试模式落 `.cache/test-db-isolated`（目录自动创建）。"""
        self.monkeypatch.delenv(fixtures.ISOLATED_ENV, raising=False)
        normal = fixtures.test_db_dir()
        assert normal == self.workdir / ".cache" / "test"
        assert normal.is_dir()

        self.monkeypatch.setenv(fixtures.ISOLATED_ENV, "1")
        isolated = fixtures.test_db_dir()
        assert isolated == self.workdir / ".cache" / "test-db-isolated"
        assert isolated.is_dir()


class TestSharedDbFiles(_PinnedRootCase):
    """会话测试库目录：只清残留初始化锁，**不碰库数据**（测试进程永不删库）。"""

    async def test_init_lock_acquires_and_releases(self) -> None:
        """选主锁：进入即建锁文件、退出即删（无残留）。"""
        directory = fixtures.test_db_dir()

        with fixtures._init_lock("platform"):  # pyright: ignore[reportPrivateUsage]
            assert (directory / "platform.init.lock").exists()

        assert not (directory / "platform.init.lock").exists()

    async def test_init_lock_takes_over_stale_lock(self) -> None:
        """陈旧锁（mtime 超阈值）视为上次进程崩溃：直接接管。"""
        lock = fixtures.test_db_dir() / "platform.init.lock"
        lock.write_text("pid=1", encoding="utf-8")
        old = time.time() - 3600
        os.utime(lock, (old, old))
        self.monkeypatch.setattr(fixtures, "_LOCK_STALE", 0.0)

        with fixtures._init_lock("platform"):  # pyright: ignore[reportPrivateUsage]
            assert lock.exists()

    async def test_init_lock_times_out_when_deadline_passed(self) -> None:
        """有人持锁且已过等待上限：抛 `TimeoutError`，错误信息带锁路径与目录内容。"""
        (fixtures.test_db_dir() / "platform.init.lock").write_text("pid=999", encoding="utf-8")
        self.monkeypatch.setattr(fixtures, "_INIT_TIMEOUT", -1.0)

        with (
            pytest.raises(TimeoutError, match="初始化锁超时"),
            fixtures._init_lock("platform"),  # pyright: ignore[reportPrivateUsage]
        ):
            pytest.fail("不应拿到锁")

    async def test_init_lock_treats_stat_failure_as_not_stale(self) -> None:
        """锁文件 stat 失败（刚被删）按「不陈旧」处理，继续轮询而不是误接管。"""
        (fixtures.test_db_dir() / "platform.init.lock").write_text("pid=999", encoding="utf-8")
        real_stat = Path.stat

        def _stat(self: Path, **kwargs: Any) -> os.stat_result:
            if self.name == "platform.init.lock":
                raise OSError("gone")
            return real_stat(self, **kwargs)

        self.monkeypatch.setattr(Path, "stat", _stat)
        self.monkeypatch.setattr(fixtures, "_INIT_TIMEOUT", -1.0)

        with (
            pytest.raises(TimeoutError),
            fixtures._init_lock("platform"),  # pyright: ignore[reportPrivateUsage]
        ):
            pytest.fail("不应拿到锁")

    async def test_init_lock_waits_for_holder_then_acquires(self) -> None:
        """持锁者释放后下一轮即拿到（轮询间隔取 0，避免真等待）。"""
        lock = fixtures.test_db_dir() / "platform.init.lock"
        lock.write_text("pid=1", encoding="utf-8")
        self.monkeypatch.setattr(fixtures, "_READY_POLL", 0.0)
        self.monkeypatch.setattr(fixtures, "_LOCK_STALE", 3600.0)
        slept: ConcurrentStableList[float] = ConcurrentStableList()

        def _sleep(seconds: float) -> None:
            slept.append(seconds)
            lock.unlink(missing_ok=True)

        self.monkeypatch.setattr(fixtures.time, "sleep", _sleep)

        with fixtures._init_lock("platform"):  # pyright: ignore[reportPrivateUsage]
            assert lock.exists()

        assert slept == [0.0]


class TestEnsureSharedDb(_PinnedRootCase):
    """共享库建库：就绪短路、建库打戳、删不掉即失败、等待超时。"""


class TestVersionStamp(_PinnedRootCase):
    """版本戳：准备集源码 + 模型包源码摘要。"""

    async def test_digests_prepare_source_and_packages(self) -> None:
        """版本戳 = 准备回调源码 + 模型包源码摘要；两者都取不到时为 `1`。"""
        assert fixtures.version_for(None) == "1"
        assert fixtures.version_for(None, packages=("no.such.package",)) == "1"

        digest = fixtures.version_for(_prepare_probe)
        assert len(digest) == 12
        assert digest != "1"

        with_packages = fixtures.version_for(_prepare_probe, packages=("bms_core.models",))
        assert with_packages != digest

        # 取不到源码的回调（内建函数）靠模型包摘要仍能派生
        assert len(fixtures.version_for(cast("Any", len), packages=("bms_core.models",))) == 12

    async def test_returns_marker_when_source_unreadable(self) -> None:
        """准备集源码读不到：返回 `1`（明确「无法派生」，而不是给个假摘要）。"""
        real_read_bytes = Path.read_bytes

        def _read_bytes(self: Path) -> bytes:
            if self.name == "test_fixtures.py":
                raise OSError("不可读")
            return real_read_bytes(self)

        self.monkeypatch.setattr(Path, "read_bytes", _read_bytes)

        assert fixtures.version_for(_prepare_probe) == "1"

    async def test_source_file_returns_none_for_builtin(self) -> None:
        """取不到源码（内建函数）时返回 None，不抛错。"""
        assert fixtures._source_file(len) is None  # pyright: ignore[reportPrivateUsage]

    async def test_package_source_digest_variants(self) -> None:
        """包摘要：包不存在 / 无 `__file__` 返回空串；单个文件读失败不影响整体摘要。"""
        assert fixtures._package_source_digest("no.such.package") == ""  # pyright: ignore[reportPrivateUsage]
        assert fixtures._package_source_digest("sys") == ""  # pyright: ignore[reportPrivateUsage]

        digest = fixtures._package_source_digest("bms_core.models")  # pyright: ignore[reportPrivateUsage]
        assert digest

        def _read_bytes(self: Path) -> bytes:
            raise OSError("不可读")

        self.monkeypatch.setattr(Path, "read_bytes", _read_bytes)

        degraded = fixtures._package_source_digest("bms_core.models")  # pyright: ignore[reportPrivateUsage]
        assert degraded
        assert degraded != digest


class TestRequireSharedDb(_PinnedRootCase):
    """worker 侧只校验不重建：库缺失 / 标记缺失 / 版本不符 / 就绪。"""

    async def test_rejects_version_mismatch(self) -> None:
        """库已初始化但版本戳不符：拒绝在测试进程里清库，报错给出显式重建入口。"""
        # 写一个**版本不符**的标记：命中「库是按上一版代码建的」快路径（立刻报错）。
        # 注意别造成「无标记」——那是「初始化还没跑完」，worker 会等满 `_READY_WAIT_TIMEOUT`。
        marker = fixtures.test_db_dir() / "platform.ready"
        marker.write_text("v0", encoding="utf-8")
        try:
            with pytest.raises(RuntimeError, match="共享库"):
                fixtures.require_shared_db("platform", version="v1")
        finally:
            marker.unlink(missing_ok=True)


class TestPrepareWiring(_PinnedRootCase):
    """初始化阶段接线：需要哪些库、准备回调从哪来、什么时候建。"""

    async def test_needed_shared_databases_reads_fixture_closure(self) -> None:
        """按用例夹具闭包推断需要建哪些库（平台 / 租户 / 破坏性租户库）。"""

        def _items(*names: str) -> ConcurrentStableList[Any]:
            return ConcurrentStableList([SimpleNamespace(fixturenames=ConcurrentStableSet(names))])

        assert tuple(fixtures.needed_shared_databases(_items("tmp_path"))) == ()
        assert tuple(fixtures.needed_shared_databases(_items("platform_db"))) == ("platform",)
        assert tuple(fixtures.needed_shared_databases(_items("shared_tenant_engine"))) == ("tenant",)
        assert tuple(fixtures.needed_shared_databases(_items("shared_tenant_writable_db_url"))) == ("tenant_writable",)

    async def test_requires_prepare_callback(self) -> None:
        """需要建库但找不到准备回调：显式报错并给出落点提示。"""
        self.monkeypatch.setenv("BMS_TEST_SHARED_DB_MODULE", "no_such_module")

        with pytest.raises(RuntimeError, match="缺少共享库准备回调"):
            await asyncio.to_thread(fixtures.prepare_shared_databases, ["platform"])

        self.monkeypatch.setenv("BMS_TEST_SHARED_DB_MODULE", "json")
        with pytest.raises(RuntimeError, match="缺少共享库准备回调"):
            await asyncio.to_thread(fixtures.prepare_shared_databases, ["platform"])

    async def test_skips_database_without_url(self) -> None:
        """某库没配连接串：初始化跳过它并提示（不整场崩溃，用到它的用例另行明确报错）。"""

        def _no_url(name: str, version: str) -> bool:
            del name, version
            raise ConfigError("缺少 BMS_TEST_ARCHIVE_DB_URL")

        self.monkeypatch.setattr(fixtures, "_shared_db_ready", _no_url)

        built = await asyncio.to_thread(fixtures.prepare_shared_databases, ["archive"])

        assert tuple(built) == ()

    async def test_skips_database_when_build_reports_missing_url(self) -> None:
        """实建阶段才解析连接串：此时缺连接串同样只跳过该库（txn-2pc 无归档 / 租户库）。"""

        def _not_ready(name: str, version: str) -> bool:
            del name, version
            return False

        async def _build(name: str, prepare: Any, version: str) -> None:
            del name, prepare, version
            raise ConfigError("并行档缺少 BMS_TEST_TENANT_DB_URL")

        self.monkeypatch.setattr(fixtures, "_shared_db_ready", _not_ready)
        self.monkeypatch.setattr(fixtures, "_build_shared_db_under_gate", _build)

        built = await asyncio.to_thread(fixtures.prepare_shared_databases, ["tenant"])

        assert tuple(built) == ()

    async def test_wait_only_skips_database_without_url(self) -> None:
        """worker 侧：某库没配连接串时**不进入等待**（否则白等满超时，整场被判失败）。"""

        def _no_url(name: str) -> str:
            del name
            raise ConfigError("缺少 BMS_TEST_ARCHIVE_DB_URL")

        self.monkeypatch.setattr(fixtures, "shared_db_url", _no_url)

        built = await asyncio.to_thread(fixtures.prepare_shared_databases, ["archive"], wait_only=True)

        assert tuple(built) == ()

    async def test_build_order_puts_archive_first(self) -> None:
        """建库顺序 archive → platform → tenant（平台库准备会连带在归档库落表）。"""
        seen: ConcurrentStableList[str] = ConcurrentStableList()

        async def _build(name: str, prepare: Any, version: str) -> None:
            del prepare, version
            seen.add(name)

        def _not_ready(name: str, version: str) -> bool:
            del name, version
            return False

        self.monkeypatch.setattr(fixtures, "_shared_db_ready", _not_ready)
        self.monkeypatch.setattr(fixtures, "_build_shared_db_under_gate", _build)

        await asyncio.to_thread(fixtures.prepare_shared_databases, ["platform", "tenant", "archive"])

        assert tuple(seen) == ("archive", "platform", "tenant")

    async def test_wait_only_returns_when_ready(self) -> None:
        """worker 侧：库已就绪即直接返回（不建库、不留初始化锁）。"""
        lock = fixtures.test_db_dir() / "platform.init.lock"
        lock.unlink(missing_ok=True)

        def _ready(name: str, version: str) -> bool:
            del name, version
            return True

        self.monkeypatch.setattr(fixtures, "_shared_db_ready", _ready)

        built = fixtures.prepare_shared_databases(["platform"], wait_only=True)

        assert tuple(built) == ()
        assert not lock.exists()

    async def test_wait_only_sleeps_then_returns(self) -> None:
        """worker 侧：标记稍后才到位——按轮询间隔等一次再返回，同样不建库。"""
        pending: ConcurrentStableList[bool] = ConcurrentStableList([False, True])

        def _ready(name: str, version: str) -> bool:
            del name, version
            return False

        def _marker(name: str, version: str) -> bool:
            del name, version
            return pending.pop(0) if pending else True

        self.monkeypatch.setattr(fixtures, "_shared_db_ready", _ready)
        self.monkeypatch.setattr(fixtures, "_marker_ready", _marker)
        self.monkeypatch.setattr(fixtures, "_READY_POLL", 0.0)

        built = fixtures.prepare_shared_databases(["platform"], wait_only=True)

        assert tuple(built) == ()
        assert pending == []

    async def test_wait_only_times_out_without_ready(self) -> None:
        """worker 侧：一直不就绪即报错（只等不抢锁，绝不接管重建）。"""

        def _not_ready(name: str, version: str) -> bool:
            del name, version
            return False

        self.monkeypatch.setattr(fixtures, "_shared_db_ready", _not_ready)
        self.monkeypatch.setattr(fixtures, "_READY_WAIT_TIMEOUT", 0.0)

        with pytest.raises(RuntimeError, match="未就绪"):
            fixtures.prepare_shared_databases(["platform"], wait_only=True)

    async def test_module_prepare_and_load_prepare_module(self) -> None:
        """准备模块：默认取 `tests_support.shared_db`；环境变量可换；导入失败返回 None。"""
        assert callable(fixtures.module_prepare("platform"))

        self.monkeypatch.setenv("BMS_TEST_SHARED_DB_MODULE", "json")
        assert fixtures.module_prepare("platform") is None

        self.monkeypatch.setenv("BMS_TEST_SHARED_DB_MODULE", "no_such_module")
        assert fixtures._load_prepare_module() is None  # pyright: ignore[reportPrivateUsage]

    async def test_ns_fixture_builds_namespace_from_nodeid(self) -> None:
        """命名空间夹具：按 nodeid 派生前缀并登记（同一 nodeid 稳定同一前缀）。"""
        generator: Generator[Namespace] = _wrapped(fixtures.ns)(_Request())
        namespace = next(generator)
        generator.close()

        assert isinstance(namespace, Namespace)
        assert namespace.prefix.startswith("w")
        assert len(namespace.prefix) == 10

    async def test_resolve_fixture_returns_none_when_missing(self) -> None:
        """夹具缺失不报错（返回 None），由调用方决定缺省行为。"""
        assert fixtures.resolve_fixture(cast("Any", _Request()), "nope") is None
        assert (
            fixtures.resolve_fixture(
                cast("Any", _Request(ConcurrentStableDict({"platform_db_url": "u"}))), "platform_db_url"
            )
            == "u"
        )

    async def test_resolve_prepare_prefers_data_source_fixture(self) -> None:
        """准备回调解析顺序：`{name}_db_prepare` → `shared_db_prepare` → 无。"""

        def platform_prepare(url: str) -> None:
            del url

        def shared_prepare(url: str) -> None:
            del url

        assert (
            fixtures.resolve_prepare(
                cast("Any", _Request(ConcurrentStableDict({"platform_db_prepare": platform_prepare}))), "platform"
            )
            is platform_prepare
        )
        assert (
            fixtures.resolve_prepare(
                cast("Any", _Request(ConcurrentStableDict({"shared_db_prepare": shared_prepare}))), "platform"
            )
            is shared_prepare
        )
        assert (
            fixtures.resolve_prepare(
                cast("Any", _Request(ConcurrentStableDict({"platform_db_prepare": "not-callable"}))), "platform"
            )
            is None
        )
        assert fixtures.resolve_prepare(cast("Any", _Request()), "platform") is None


def _prepare_probe(url: str) -> None:
    """准备回调替身（有源码文件，可被摘要）。"""
    del url


class TestDialectSwitch(_PinnedRootCase):
    """方言开关与并行档判定：只验判定 / 派生 / 报错，**不连真库**。"""

    async def test_defaults_to_postgres_and_reads_env(self) -> None:
        """缺省即并行档（SQLite 档已废止）；取值大小写不敏感（`POSTGRES` 等同 `postgres`）。"""
        self.monkeypatch.delenv(fixtures.TEST_DB_DIALECT_ENV, raising=False)
        assert fixtures.test_db_dialect() == "postgres"

        self.monkeypatch.setenv(fixtures.TEST_DB_DIALECT_ENV, "POSTGRES")
        assert fixtures.test_db_dialect() == "postgres"

    async def test_rejects_sqlite_dialect(self) -> None:
        """SQLite 档废止：显式传入直接报错（2026-11-30 拍板）。"""
        self.monkeypatch.setenv(fixtures.TEST_DB_DIALECT_ENV, "sqlite")

        with pytest.raises(ConfigError, match="已废止"):
            fixtures.test_db_dialect()

    async def test_rejects_unknown_dialect(self) -> None:
        """非法方言直接报错：静默回落会把并行档悄悄跑成串行。"""
        self.monkeypatch.setenv(fixtures.TEST_DB_DIALECT_ENV, "mysql")

        with pytest.raises(ConfigError, match="不支持"):
            fixtures.test_db_dialect()

    async def test_postgres_url_reads_env(self) -> None:
        """并行档连接串来自环境变量（不猜、不拼默认主机）。"""
        self.monkeypatch.setenv("BMS_TEST_DB_URL", "postgresql+psycopg://u:p@h/db")

        assert fixtures.postgres_db_url("platform") == "postgresql+psycopg://u:p@h/db"

    async def test_postgres_url_derives_tenant_writable(self) -> None:
        """`tenant_writable` 未单独配置时按主租户库派生第三个库（库名追加 `_t2`）。"""
        self.monkeypatch.delenv("BMS_TEST_TENANT_WRITABLE_DB_URL", raising=False)
        self.monkeypatch.setenv("BMS_TEST_TENANT_DB_URL", "postgresql+psycopg://u:p@h/bms_test_pg_t1")

        assert fixtures.postgres_db_url("tenant_writable").endswith("/bms_test_pg_t1_t2")

    async def test_postgres_url_falls_back_to_dev_env(self) -> None:
        """缺环境变量时按 `deploy/.env` 兜底（本机）；都没有才报错并点名变量。"""
        self.monkeypatch.delenv("BMS_TEST_DB_URL", raising=False)
        try:
            url = fixtures.postgres_db_url("platform")
        except ConfigError as exc:
            assert "BMS_TEST_DB_URL" in str(exc)
        else:
            assert url.startswith("postgresql+psycopg://")
            assert url.rsplit("/", 1)[-1] == "bms_test_pg"

    async def test_dev_env_reads_parent_directory(self, tmp_path: Path) -> None:
        """工程根同级找不到时向上一级找 `deploy/.env`（本机兜底路径）。"""
        inner = tmp_path / "backend"
        inner.mkdir()
        (tmp_path / "deploy").mkdir()
        (tmp_path / "deploy" / ".env").write_text(
            "MJBK_IP=127.0.0.1\nPOSTGRES_TEST_PASSWORD=secret\n", encoding="utf-8"
        )
        self.monkeypatch.setattr(fixtures, "project_root", lambda: inner)

        values = fixtures._dev_env_values()  # pyright: ignore[reportPrivateUsage]

        assert values.get("MJBK_IP") == "127.0.0.1"
        assert values.get("POSTGRES_TEST_PASSWORD") == "secret"

    async def test_dev_env_url_degrades_to_empty(self, tmp_path: Path) -> None:
        """未知数据源、或缺 `MJBK_IP` / 密码：返回空串由调用方报错（不猜主机）。"""
        self.monkeypatch.setattr(fixtures, "project_root", lambda: tmp_path)
        self.monkeypatch.setattr(fixtures, "_INITIAL_CWD", tmp_path)

        assert fixtures._dev_env_postgres_url("unknown_source") == ""  # pyright: ignore[reportPrivateUsage]
        assert fixtures._dev_env_postgres_url("platform") == ""  # pyright: ignore[reportPrivateUsage]

    async def test_postgres_url_rejects_unknown_name(self) -> None:
        """未知数据源立即报错（只接受 platform / tenant / tenant_writable / archive）。"""
        with pytest.raises(ConfigError, match="未知测试数据源"):
            fixtures.postgres_db_url("unknown_source")

    async def test_postgres_identity_hides_password(self) -> None:
        """并行档身份串 = 去密码连接串：同库同串，且不泄密码。"""
        self.monkeypatch.setenv(fixtures.TEST_DB_DIALECT_ENV, "postgres")
        self.monkeypatch.setenv("BMS_TEST_DB_URL", "postgresql+psycopg://u:secret@h/db")

        identity = fixtures.shared_db_identity("platform")

        assert "secret" not in identity
        assert "h/db" in identity

    async def test_shared_db_exists_postgres_delegates_to_probe(self) -> None:
        """并行档「库已有结构」由 `public` 表探测决定。"""
        self.monkeypatch.setenv(fixtures.TEST_DB_DIALECT_ENV, "postgres")
        self.monkeypatch.setenv("BMS_TEST_DB_URL", "postgresql+psycopg://u:p@h/db")

        def _has_tables(url: str) -> bool:
            return url.endswith("/db")

        self.monkeypatch.setattr(fixtures, "_postgres_has_tables", _has_tables)

        assert fixtures._shared_db_exists("platform") is True  # pyright: ignore[reportPrivateUsage]

    async def test_rebuild_hint_postgres_points_to_ops(self) -> None:
        """并行档的重建提示给 `ops.test_db` 三步命令（测试进程不代劳）。"""
        self.monkeypatch.setenv(fixtures.TEST_DB_DIALECT_ENV, "postgres")
        self.monkeypatch.setenv("BMS_TEST_DB_URL", "postgresql+psycopg://u:p@h/db")

        hint = fixtures._rebuild_hint("platform")  # pyright: ignore[reportPrivateUsage]

        assert "ops.test_db" in hint
        assert "--execute" in hint

    async def test_probes_return_false_on_bad_targets(self) -> None:
        """探测函数对非法连接串 / 不可达目标一律返回 False，不抛错。"""
        assert fixtures._shared_db_reachable("not a url") is False  # pyright: ignore[reportPrivateUsage]
        assert fixtures._shared_db_reachable("postgresql+psycopg://u:p@127.0.0.1:1/db") is False  # pyright: ignore[reportPrivateUsage]
        assert fixtures._postgres_has_tables("not a url") is False  # pyright: ignore[reportPrivateUsage]
        assert fixtures._postgres_has_tables("postgresql+psycopg://u:p@127.0.0.1:1/db") is False  # pyright: ignore[reportPrivateUsage]

    async def test_probe_engine_dialects(self) -> None:
        """探测引擎按方言分流：PG / MySQL 带连接超时，达梦不带超时，其它方言即拒。"""
        seen: ConcurrentStableList[tuple[str, object]] = ConcurrentStableList()

        def _fake_create(url: str, **kwargs: object) -> Any:
            seen.add((url, kwargs.get("connect_args")))
            return SimpleNamespace(dispose=lambda: None)

        self.monkeypatch.setattr(fixtures, "create_sync_engine", _fake_create)

        fixtures._probe_engine("postgresql+psycopg://u:p@h/db")  # pyright: ignore[reportPrivateUsage]
        fixtures._probe_engine("mysql+aiomysql://u:p@h/db")  # pyright: ignore[reportPrivateUsage]
        fixtures._probe_engine("dm+dmPython://SYSDBA:p@h:5236/DB")  # pyright: ignore[reportPrivateUsage]

        assert seen[0][1] == {"connect_timeout": 3}
        assert seen[1][1] == {"connect_timeout": 3}
        assert seen[2][1] is None
        with pytest.raises(ValueError, match="不支持的方言"):
            fixtures._probe_engine("sqlite://")  # pyright: ignore[reportPrivateUsage]

    async def test_require_shared_db_reports_unreachable_postgres(self) -> None:
        """并行档连不上库：明确报「不可达」并要求先建库，不等用例超时。"""
        self.monkeypatch.setenv(fixtures.TEST_DB_DIALECT_ENV, "postgres")
        self.monkeypatch.setenv("BMS_TEST_DB_URL", "postgresql+psycopg://u:p@127.0.0.1:1/db")

        def _unreachable(url: str) -> bool:
            del url
            return False

        self.monkeypatch.setattr(fixtures, "_shared_db_reachable", _unreachable)
        # 就绪标记先在位（初始化已完成），才轮到连通性判据：报「不可达」而不是「未就绪」
        marker = fixtures.test_db_dir() / "platform.ready"
        marker.write_text("v1", encoding="utf-8")

        try:
            with pytest.raises(RuntimeError, match="共享库不可达"):
                fixtures.require_shared_db("platform", version="v1")
        finally:
            marker.unlink(missing_ok=True)

    async def test_init_lock_stale_unremovable_times_out(self) -> None:
        """陈旧锁删不掉（别的进程还开着）：到点失败，绝不在这里空转。"""
        lock = fixtures.test_db_dir() / "platform.init.lock"
        lock.write_text("pid=1", encoding="utf-8")
        old = time.time() - 3600
        os.utime(lock, (old, old))
        self.monkeypatch.setattr(fixtures, "_LOCK_STALE", 0.0)
        self.monkeypatch.setattr(fixtures, "_INIT_TIMEOUT", 0.0)
        real_unlink = Path.unlink

        def _unlink(self: Path, missing_ok: bool = False) -> None:
            if self.name == "platform.init.lock":
                raise PermissionError("占用中")
            real_unlink(self, missing_ok=missing_ok)

        self.monkeypatch.setattr(Path, "unlink", _unlink)

        with (
            pytest.raises(TimeoutError, match="陈旧但无法回收"),
            fixtures._init_lock("platform"),  # pyright: ignore[reportPrivateUsage]
        ):
            pytest.fail("不应拿到锁")

    async def test_postgres_url_resolves_writable_tenant(self) -> None:
        """`tenant_writable` 未单独配置时：按 .env 兜底取 `_t2` 库，或报错点名变量。"""
        self.monkeypatch.delenv("BMS_TEST_TENANT_WRITABLE_DB_URL", raising=False)
        self.monkeypatch.delenv("BMS_TEST_TENANT_DB_URL", raising=False)

        try:
            url = fixtures.postgres_db_url("tenant_writable")
        except ConfigError as exc:
            assert "BMS_TEST_TENANT_WRITABLE_DB_URL" in str(exc)
        else:
            assert url.rsplit("/", 1)[-1] == "bms_test_pg_t2"

    async def test_init_lock_recovers_after_stale_retry(self) -> None:
        """陈旧锁先删不掉、重试后删掉：睡一档后接管（不误判超时）。"""
        lock = fixtures.test_db_dir() / "platform.init.lock"
        lock.write_text("pid=1", encoding="utf-8")
        old = time.time() - 3600
        os.utime(lock, (old, old))
        self.monkeypatch.setattr(fixtures, "_LOCK_STALE", 0.0)
        self.monkeypatch.setattr(fixtures, "_READY_POLL", 0.0)
        self.monkeypatch.setattr(fixtures, "_INIT_TIMEOUT", 5.0)
        real_unlink = Path.unlink
        blocked: ConcurrentStableList[str] = ConcurrentStableList()

        def _unlink(self: Path, missing_ok: bool = False) -> None:
            if self.name == "platform.init.lock" and not blocked:
                blocked.append("first")
                raise PermissionError("占用中")
            real_unlink(self, missing_ok=missing_ok)

        self.monkeypatch.setattr(Path, "unlink", _unlink)

        with fixtures._init_lock("platform"):  # pyright: ignore[reportPrivateUsage]
            assert lock.exists()

        assert blocked == ["first"]

    async def test_shared_db_ready_postgres_uses_table_probe(self) -> None:
        """并行档就绪判据：标记一致后再看 `public` 是否有表（SQLite 判文件非空）。"""
        self.monkeypatch.setenv(fixtures.TEST_DB_DIALECT_ENV, "postgres")
        self.monkeypatch.setenv("BMS_TEST_DB_URL", "postgresql+psycopg://u:p@h/db")
        (fixtures.test_db_dir() / "platform.ready").write_text("v1", encoding="utf-8")

        def _has_tables(url: str) -> bool:
            return url.endswith("/db")

        self.monkeypatch.setattr(fixtures, "_postgres_has_tables", _has_tables)

        assert fixtures._shared_db_ready("platform", "v1") is True  # pyright: ignore[reportPrivateUsage]

    async def test_require_shared_db_postgres_missing_marker(self) -> None:
        """并行档可达但未初始化：报「未初始化」（不是「不可达」）。"""
        self.monkeypatch.setenv(fixtures.TEST_DB_DIALECT_ENV, "postgres")
        self.monkeypatch.setenv("BMS_TEST_DB_URL", "postgresql+psycopg://u:p@h/db")

        def _reachable(url: str) -> bool:
            del url
            return True

        self.monkeypatch.setattr(fixtures, "_shared_db_reachable", _reachable)
        # 未就绪时 worker 会先等初始化（等的是标记）；这里把等待上限压到 0，直接走报错分支
        self.monkeypatch.setattr(fixtures, "_READY_WAIT_TIMEOUT", 0.0)

        with pytest.raises(RuntimeError, match="未就绪"):
            fixtures.require_shared_db("platform", version="v1")

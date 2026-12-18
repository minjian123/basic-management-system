"""配置基座（Kiwi 2607）：分层加载、分区校验、SQLite 路径归一与单例缓存。

为什么用临时配置目录驱动加载链路：`_resolve_environment` / `Settings` 的优先级由「进程变量 →
`.env` → 基线 TOML → 环境覆盖」四层决定，任何一层都依赖磁盘与进程环境；把配置目录指到
`tmp_path` 后各层可独立构造，既能钉住「高优先级覆盖低优先级」，也不会读到真实部署配置。
分区校验直接构造模型（不经文件），失败分支按 pydantic 的两类语义分流：
`ValueError` 折成 `ValidationError`（可汇总键路径），`ConfigError` 直穿（带业务码与状态）。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest
from pydantic import ValidationError
from sqlalchemy.engine import make_url

from bms_core.cache.base import build_cache_key
from bms_core.captcha.base import build_captcha_key
from bms_core.consistency.base import build_consistency_key
from bms_core.core import config
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import (
    AppSettings,
    DatabaseSettings,
    DatabaseTargetSettings,
    DbPoolSettings,
    I18nSettings,
    JobSettings,
    LogSettings,
    PermissionSettings,
    ServerSettings,
    ServiceClientSettings,
    Settings,
    TopologySettings,
    WorkerIdLeaseSettings,
    get_settings,
    load_settings,
    resolve_sqlite_dir,
    validate_startup,
)
from bms_core.core.exceptions import ConfigError
from bms_core.core.keyspace import (
    configure_runtime_key_prefix,
    key_prefix_scope,
    reset_runtime_key_prefix,
    runtime_key_prefix,
)
from bms_core.db.tenant_registry import tenant_version_key
from bms_core.events.dedup import dedup_key
from bms_core.idempotency.base import build_idempotency_key
from bms_core.idp.state.base import build_idp_state_key
from bms_core.lock.base import build_lock_key
from bms_core.ratelimit.base import build_rate_limit_key
from bms_core.security.session import DefaultSessionSecurity
from bms_core.session.base import build_session_key
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2607)

_MINIMAL_CONFIG = """[app]
name = "cfg-test"
[server]
host = "127.0.0.1"
port = 8000
[log]
level = "INFO"
[database.platform]
url = "sqlite+aiosqlite:///./platform.db"
[database.tenants]
url = "sqlite+aiosqlite:///./tenants.db"
[database.archive]
url = "sqlite+aiosqlite:///./archive.db"
"""
"""最小可加载配置：只给必填分区，其余走模型默认。"""


def _prepare(directory: Path, *, base: str = _MINIMAL_CONFIG, overlay: str = "", dotenv: str = "") -> None:
    """按需落盘基线配置 / 环境覆盖 / `.env`。

    Args:
        directory: 配置目录（替代 `backend/`）。
        base: 基线 `config.toml` 内容。
        overlay: `config.prod.toml` 内容（空串表示不建）。
        dotenv: `.env` 内容（空串表示不建）。
    """
    (directory / "config.toml").write_text(base, encoding="utf-8")
    if overlay:
        (directory / "config.prod.toml").write_text(overlay, encoding="utf-8")
    if dotenv:
        (directory / ".env").write_text(dotenv, encoding="utf-8")


class TestEnvironmentResolution(UnitCase):
    """生效环境解析：进程变量 → `.env` → 基线 `[app].env` → dev，非法即拒启。"""

    def _use_dir(self) -> Path:
        """把配置目录指向本用例临时目录。

        Returns:
            Path: 临时配置目录。
        """
        self.monkeypatch.delenv("BMS_ENV", raising=False)
        self.monkeypatch.setattr(config, "_config_dir", lambda: self.workdir)
        return self.workdir

    async def test_reads_base_app_env_with_branches(self) -> None:
        """基线读取：文件缺失 / `app` 非表 / 缺 `env` 键均回落空串，有值则去空格返回。"""
        directory = self._use_dir()
        assert config._read_base_app_env() == ""

        _prepare(directory, base='app = "scalar"\n')
        assert config._read_base_app_env() == ""

        _prepare(directory, base='[app]\nname = "x"\n')
        assert config._read_base_app_env() == ""

        _prepare(directory, base='[app]\nenv = " test "\n')
        assert config._read_base_app_env() == "test"

    async def test_process_variable_wins(self) -> None:
        """进程变量最高优先（连 `.env` 与基线都不读）。"""
        directory = self._use_dir()
        _prepare(directory, base='[app]\nenv = "dev"\n', dotenv="BMS_ENV=test\n")
        self.monkeypatch.setenv("BMS_ENV", "prod")

        assert config._resolve_environment() == "prod"

    async def test_dotenv_second(self) -> None:
        """`.env` 次之：进程未给时读文件内 `BMS_ENV`。"""
        directory = self._use_dir()
        _prepare(directory, base='[app]\nenv = "dev"\n', dotenv="BMS_ENV=test\n")

        assert config._resolve_environment() == "test"

    async def test_base_toml_third_and_dev_default(self) -> None:
        """无进程变量 / 无 `.env` 时取基线 `[app].env`；两层都缺省 dev。"""
        directory = self._use_dir()
        _prepare(directory, base='[app]\nenv = "test"\n')
        assert config._resolve_environment() == "test"

        _prepare(directory, base='[app]\nname = "x"\n')
        assert config._resolve_environment() == "dev"

    async def test_rejects_unknown_environment(self) -> None:
        """非法环境 fail-closed，错误里点明允许取值。"""
        self._use_dir()
        self.monkeypatch.setenv("BMS_ENV", "staging")

        with pytest.raises(ConfigError, match="环境取值非法"):
            config._resolve_environment()


class TestSettingsLoad(UnitCase):
    """加载链：环境回写、两层 TOML 合并、源顺序与失败汇总。"""

    def _use_dir(self, env: str) -> Path:
        """建临时配置目录并固定生效环境。

        Args:
            env: 生效环境。

        Returns:
            Path: 临时配置目录。
        """
        self.monkeypatch.setattr(config, "_config_dir", lambda: self.workdir)
        self.monkeypatch.setenv("BMS_ENV", env)
        return self.workdir

    async def test_effective_env_written_back(self) -> None:
        """生效环境回写 `app.env`（基线写 dev，进程指定 test 时读到 test）。"""
        self._use_dir("test")
        _prepare(self.workdir)

        settings = Settings()

        assert settings.app.env == "test"
        assert settings.app.name == "cfg-test"

    async def test_overlay_merges_over_baseline(self) -> None:
        """环境覆盖文件叠加在基线上（只覆盖给出的键）。"""
        self._use_dir("prod")
        _prepare(self.workdir, overlay="[app]\ndebug = true\n")

        settings = Settings()

        assert (settings.app.env, settings.app.debug, settings.app.name) == ("prod", True, "cfg-test")

    async def test_source_order_puts_effective_env_first(self) -> None:
        """源顺序：环境回写源居首，其后入参 / 进程变量 / `.env` / 密钥目录 / TOML；覆盖文件缺省时不出错。"""
        self._use_dir("prod")
        _prepare(self.workdir)
        absent = cast("Any", None)

        with_overlay = Settings.settings_customise_sources(Settings, absent, absent, absent, absent)
        assert len(with_overlay) == 6
        assert with_overlay[0]() == {"app": {"env": "prod"}}

        _prepare(self.workdir, overlay="[app]\ndebug = true\n")
        with_overlay = Settings.settings_customise_sources(Settings, absent, absent, absent, absent)
        assert len(with_overlay) == 6

    async def test_load_settings_success(self) -> None:
        """`load_settings` 读临时目录（键值完整即可加载）。"""
        self._use_dir("test")
        _prepare(self.workdir)

        assert load_settings().app.name == "cfg-test"

    async def test_load_settings_reports_key_path(self) -> None:
        """缺必填键时折成 `ConfigError`，汇总文本带键路径（不打印值）。"""
        self._use_dir("test")
        _prepare(self.workdir, base=_MINIMAL_CONFIG.replace('name = "cfg-test"\n', ""))

        with pytest.raises(ConfigError) as caught:
            load_settings()
        assert "配置校验失败" in str(caught.value)
        assert "app.name" in str(caught.value)

    async def test_summarize_model_level_and_field_level(self) -> None:
        """汇总口径：模型级错误键路径落「(根)」，字段级错误落字段名。"""
        with pytest.raises(ValidationError) as model_level:
            WorkerIdLeaseSettings(lease_ttl_seconds=60, heartbeat_seconds=60)
        assert "(根)" in config._summarize(model_level.value)

        with pytest.raises(ValidationError) as field_level:
            AppSettings(name="x", package_prefix="Bms")
        summary = config._summarize(field_level.value)
        assert "package_prefix" in summary
        assert "配置校验失败" in summary


class TestSectionValidators(UnitCase):
    """分区校验：合法值放行、非法值按各自语义拒绝。"""

    async def test_package_prefix(self) -> None:
        """包名前缀：小写字母起、仅小写字母 / 数字 / 下划线。"""
        assert AppSettings(name="x", package_prefix="msg_2").package_prefix == "msg_2"
        with pytest.raises(ValidationError, match="package_prefix"):
            AppSettings(name="x", package_prefix="Bms")

    async def test_log_level_normalized(self) -> None:
        """日志级别去空格并归一为大写；不在白名单即拒。"""
        assert LogSettings(level=" info ").level == "INFO"
        with pytest.raises(ValidationError, match=r"log\.level"):
            LogSettings(level="verbose")

    async def test_tls_pair(self) -> None:
        """TLS 证书与私钥必须同给或同空（半配置无法建 TLS）。"""
        assert ServerSettings(host="h", port=1).certfile == ""
        assert ServerSettings(host="h", port=1, certfile="a.pem", keyfile="b.pem").keyfile == "b.pem"
        with pytest.raises(ConfigError, match="同时配置或同时留空"):
            ServerSettings(host="h", port=1, certfile="a.pem")

    async def test_timezone_values(self) -> None:
        """兜底时区与「语言 → 时区」映射都按 IANA 校验（映射逐项检查，错误带语言键）。"""
        assert I18nSettings().default_timezone == "Asia/Shanghai"
        assert (
            I18nSettings(timezone_by_locale=ConcurrentStableDict({"zh-CN": "Asia/Shanghai"})).timezone_by_locale[
                "zh-CN"
            ]
            == "Asia/Shanghai"
        )
        with pytest.raises(ValidationError, match="default_timezone"):
            I18nSettings(default_timezone="Mars/Base")
        with pytest.raises(ValidationError, match=r"timezone_by_locale\.zh-CN"):
            I18nSettings(timezone_by_locale=ConcurrentStableDict({"zh-CN": "Mars/Base"}))

    async def test_worker_id_lease_heartbeat(self) -> None:
        """租约心跳须小于 TTL（否则续租永远赶不上过期）。"""
        assert WorkerIdLeaseSettings().heartbeat_seconds == 20
        with pytest.raises(ValidationError, match="heartbeat_seconds"):
            WorkerIdLeaseSettings(lease_ttl_seconds=60, heartbeat_seconds=60)

    async def test_job_heartbeat_timeout(self) -> None:
        """作业心跳超时须大于轮询间隔（否则正常轮询被判超时）。"""
        assert JobSettings().heartbeat_timeout_seconds == 30.0
        with pytest.raises(ValidationError, match="heartbeat_timeout_seconds"):
            JobSettings(heartbeat_timeout_seconds=1.0, poll_interval_seconds=2.0)

    async def test_permission_profile(self) -> None:
        """权限档位须已实现：非法档位启动失败，不静默降级为 smb。"""
        assert PermissionSettings().profile == "smb"
        with pytest.raises(ConfigError, match="permission"):
            PermissionSettings(profile="bogus")

    async def test_service_endpoints(self) -> None:
        """服务端点覆盖须为 `http(s)` 绝对地址（非法即拒启，不静默回落模板）。"""
        settings = ServiceClientSettings(endpoints=ConcurrentStableDict({"platform": "http://127.0.0.1:8001"}))
        assert settings.endpoints["platform"] == "http://127.0.0.1:8001"
        with pytest.raises(ConfigError, match="服务端点覆盖"):
            ServiceClientSettings(endpoints=ConcurrentStableDict({"platform": "ftp://127.0.0.1"}))

    async def test_topology_rejects_domain_declaration(self) -> None:
        """`[topology].domains` 禁止声明：承载域由拓扑解析，两处声明必然漂移。"""
        assert TopologySettings().units is None
        with pytest.raises(ConfigError, match="domains 不得声明"):
            TopologySettings(domains=ConcurrentStableList(["platform"]))


class TestValueHelpers(UnitCase):
    """服务级覆盖与连接串合成。"""

    async def test_workers_for(self) -> None:
        """worker 数：服务覆盖优先，缺省回落全局。"""
        settings = ServerSettings(host="h", port=1, workers=3, workers_by_service=ConcurrentStableDict({"platform": 7}))

        assert settings.workers_for("platform") == 7
        assert settings.workers_for("file") == 3

    async def test_max_connections_for(self) -> None:
        """最大连接数：服务覆盖优先，缺省回落目标级（0 = 不校验）。"""
        target = DatabaseTargetSettings(url="postgresql+psycopg://u@h/db", max_connections=50)
        target = target.model_copy(update={"max_connections_by_service": ConcurrentStableDict({"platform": 20})})

        assert target.max_connections_for("platform") == 20
        assert target.max_connections_for("file") == 50

    async def test_effective_pool(self) -> None:
        """连接池：服务覆盖优先，缺省回落目标默认池。"""
        service_pool = DbPoolSettings(pool_size=9)
        target = DatabaseTargetSettings(
            url="postgresql+psycopg://u@h/db",
            pool=DbPoolSettings(pool_size=5),
            services=ConcurrentStableDict({"platform": service_pool}),
        )

        assert target.effective_pool("platform").pool_size == 9
        assert target.effective_pool("file").pool_size == 5

    async def test_resolved_url(self) -> None:
        """密码分字段注入：空密码原样返回，有密码合成到连接串（不丢其余部分）。"""
        pristine = DatabaseTargetSettings(url="postgresql+psycopg://u@h:5432/db")
        assert pristine.resolved_url() == pristine.url

        with_password = DatabaseTargetSettings(url="postgresql+psycopg://u@h:5432/db", password="p@ss")
        parsed = make_url(with_password.resolved_url())
        assert (parsed.username, parsed.password, parsed.host, parsed.database) == ("u", "p@ss", "h", "db")

    @pytest.mark.dialect_literal("只做连接串路径归一，不建库不建连")
    async def test_apply_sqlite_dir_delegates(self) -> None:
        """`DatabaseSettings.apply_sqlite_dir` 只是基址归一的转发（空基址原样返回）。"""
        target = DatabaseTargetSettings(url="sqlite+aiosqlite:///./x.db")
        settings = DatabaseSettings(platform=target, tenants=target, archive=target)

        assert settings.apply_sqlite_dir(target.url) == target.url


class TestSqliteDir(UnitCase):
    """SQLite 相对路径归一：只改文件路径、其余部分不动，基址不存在时自动建目录。"""

    # 纯字符串归一断言：不建引擎、不建连（窄标记只放行连接串字面量）

    @pytest.mark.dialect_literal("只做连接串路径归一，不建库不建连")
    async def test_returns_url_when_not_applicable(self) -> None:
        """五类不介入：空基址 / 非 SQLite / 内存库 / 无库名 / 绝对路径。"""
        unchanged = (
            ("postgresql+psycopg://u@h/db", ""),
            ("postgresql+psycopg://u@h/db", "database/bms"),
            ("sqlite+aiosqlite:///:memory:", "database/bms"),
            ("sqlite+aiosqlite://", "database/bms"),
        )
        for url, base in unchanged:
            assert resolve_sqlite_dir(url, base) == url

        absolute_url = f"sqlite+aiosqlite:///{self.workdir.as_posix()}/x.db"
        assert resolve_sqlite_dir(absolute_url, "database/bms") == absolute_url

    @pytest.mark.dialect_literal("只做连接串路径归一，不建库不建连")
    async def test_relative_base_anchored_at_config_dir(self) -> None:
        """相对基址以配置目录为锚（不随进程 CWD 漂移），并自动建目录。"""
        self.monkeypatch.setattr(config, "_CONFIG_DIR", self.workdir)

        url = "sqlite+aiosqlite:///./sub/probe"
        resolved = resolve_sqlite_dir(url, "database/bms")

        expected = (self.workdir / "database/bms/sub/probe").resolve()
        assert make_url(resolved).database == str(expected)
        assert (self.workdir / "database/bms").is_dir()

    @pytest.mark.dialect_literal("只做连接串路径归一，不建库不建连")
    async def test_absolute_base_used_as_is(self) -> None:
        """绝对基址直接用（不再拼配置目录）。"""
        base = self.workdir / "abs-base"

        url = "sqlite+aiosqlite:///probe"
        resolved = resolve_sqlite_dir(url, str(base))

        expected = (base / "probe").resolve()
        assert make_url(resolved).database == str(expected)
        assert base.is_dir()


class TestSettingsSingletons(UnitCase):
    """单例缓存：默认实例只建一次，清理后重建。"""

    async def test_default_singleton_is_cached(self) -> None:
        """两次调用同一对象，清理后重建。"""
        get_settings.cache_clear()

        first = config._cached_settings()
        second = get_settings()

        assert first is second
        get_settings.cache_clear()
        assert config._cached_settings() is not first

    async def test_provider_is_callable_and_named(self) -> None:
        """`get_settings` 保留依赖注入需要的 `__name__`，并暴露 `cache_clear`。"""
        assert callable(get_settings)
        assert get_settings.__name__ == "get_settings"
        get_settings.cache_clear()
        assert config._cached_settings.cache_info().currsize == 0


class TestRuntimeKeyPrefix(UnitCase):
    """运行级 Redis 键前缀：上下文覆盖 / 应用固化 / 环境 / 缺省回落。"""

    async def test_runtime_key_prefix_precedence(self) -> None:
        """上下文覆盖优先于固化值与环境变量，退出后恢复；固化值可复位。"""
        self.monkeypatch.delenv("BMS_REDIS__KEY_PREFIX", raising=False)
        assert runtime_key_prefix() == "bms"

        self.monkeypatch.setenv("BMS_REDIS__KEY_PREFIX", "env_fx")
        assert runtime_key_prefix() == "env_fx"

        token = configure_runtime_key_prefix("app_fx")
        try:
            assert runtime_key_prefix() == "app_fx"
            with key_prefix_scope("scope_fx"):
                assert runtime_key_prefix() == "scope_fx"
            assert runtime_key_prefix() == "app_fx"
        finally:
            reset_runtime_key_prefix(token)
        assert runtime_key_prefix() == "env_fx"

        with key_prefix_scope(""):
            assert runtime_key_prefix() == "bms"

        # 固化空串回落缺省（缺省固化值时再回落环境变量）
        self.monkeypatch.delenv("BMS_REDIS__KEY_PREFIX", raising=False)
        empty_token = configure_runtime_key_prefix("  ")
        try:
            assert runtime_key_prefix() == "bms"
        finally:
            reset_runtime_key_prefix(empty_token)

    async def test_builders_follow_scoped_prefix(self) -> None:
        """全部键构造器统一跟随上下文前缀（默认 `bms` 不变）。"""
        with key_prefix_scope("run_fx"):
            assert build_cache_key(tenant=None, domain="d", business_key="k") == "run_fx:global:d:k"
            assert build_lock_key(tenant=None, resource="r") == "run_fx:global:lock:r"
            assert build_rate_limit_key(dimension="ip", target="1") == "run_fx:global:rate:ip:1"
            assert build_idempotency_key(key="k") == "run_fx:global:idem:k"
            assert build_consistency_key(scope="s") == "run_fx:global:consistency:s"
            assert build_captcha_key("c") == "run_fx:global:captcha:c"
            assert build_session_key("sid") == "run_fx:global:sess:sid"
            assert build_idp_state_key("st") == "run_fx:global:idpstate:st"
            assert dedup_key(group="g", event_id="e") == "run_fx:global:event:consumed:g:e"
            assert DefaultSessionSecurity(secret_key="s").blacklist_key("j") == "run_fx:global:token:blacklist:j"
            assert tenant_version_key() == "run_fx:global:tenant:version"


class TestRedisKeyConfigAlignment(UnitCase):
    """配置键字段随 `[redis].key_prefix` 对齐（自定义前缀原样保留）。"""

    async def test_fields_follow_custom_prefix(self) -> None:
        """自定义前缀时四个默认 `bms:` 键字段改写为目标前缀，自定义值不改。"""
        self.monkeypatch.delenv("BMS_ENV", raising=False)
        self.monkeypatch.setattr(config, "_config_dir", lambda: self.workdir)
        _prepare(
            self.workdir,
            base=_MINIMAL_CONFIG + '[redis]\nkey_prefix = "bms_fx"\n' + '[task_scheduler]\nqueue_key = "custom:q"\n',
        )

        settings = load_settings()

        assert settings.task_scheduler.queue_key == "custom:q"
        assert settings.task_scheduler.change_channel == "bms_fx:global:task:changed"
        assert settings.jobs.change_channel == "bms_fx:global:job:changed"
        assert settings.transaction_manager.leader_lock_key == "bms_fx:global:lock:txn:leader"

    async def test_empty_prefix_falls_back_to_default(self) -> None:
        """空前缀回落缺省 `bms`（不再改写已有键字段）。"""
        self.monkeypatch.delenv("BMS_ENV", raising=False)
        self.monkeypatch.setattr(config, "_config_dir", lambda: self.workdir)
        _prepare(self.workdir, base=_MINIMAL_CONFIG + '[redis]\nkey_prefix = "  "\n')

        settings = load_settings()

        assert settings.redis.key_prefix == "bms"
        assert settings.task_scheduler.change_channel == "bms:global:task:changed"


class _GeneratorSpy:
    """ID 生成器替身：记录 `reconfigure` 入参（不动进程全局 WorkerId）。"""

    def __init__(self) -> None:
        self.calls = ConcurrentStableList[int]()

    def reconfigure(self, worker_id: int) -> None:
        """记录接线值。

        Args:
            worker_id: WorkerId。
        """
        self.calls.add(worker_id)


class TestStartupValidation(UnitCase):
    """启动校验：生产缺密钥 / 开发态覆盖拒启，正常路径把 WorkerId 接进 ID 生成器。"""

    def _settings(self, env: str, **app_updates: Any) -> Settings:
        """按最小配置构造 Settings 并改环境。

        Args:
            env: 环境。
            **app_updates: 覆盖 `[app]` 字段。

        Returns:
            Settings: 配置实例。
        """
        self.monkeypatch.setattr(config, "_config_dir", lambda: self.workdir)
        self.monkeypatch.setenv("BMS_ENV", env)
        _prepare(self.workdir)
        settings = load_settings()
        return settings.model_copy(update={"app": settings.app.model_copy(update={"env": env, **app_updates})})

    def _spy_generator(self) -> _GeneratorSpy:
        """替换 ID 生成器为记录替身。

        Returns:
            _GeneratorSpy: 替身。
        """
        spy = _GeneratorSpy()
        self.monkeypatch.setattr("bms_core.core.id.id_generator", spy)
        return spy

    async def test_rejects_prod_without_secret(self) -> None:
        """生产必须提供 `security.secret_key`（密钥只走环境变量 / Secret）。"""
        settings = self._settings("prod")

        with pytest.raises(ConfigError, match="secret_key"):
            validate_startup(settings)

    async def test_rejects_prod_with_dev_override_tenant(self) -> None:
        """生产不得带开发态显式租户覆盖（防本地便利开关流入生产）。"""
        settings = self._settings("prod", worker_id=3)
        settings = settings.model_copy(
            update={
                "security": settings.security.model_copy(update={"secret_key": "s"}),
                "tenant": settings.tenant.model_copy(update={"dev_override_tenant": "demo"}),
            }
        )

        with pytest.raises(ConfigError, match="dev_override_tenant"):
            validate_startup(settings)

    async def test_wires_worker_id(self) -> None:
        """正常路径：按 `[app].worker_id` 接线（生产带密钥时同样放行）。"""
        spy = self._spy_generator()
        dev = self._settings("dev", worker_id=5)
        validate_startup(dev)
        assert spy.calls == [5]

        prod = self._settings("prod", worker_id=2)
        prod = prod.model_copy(update={"security": prod.security.model_copy(update={"secret_key": "s"})})
        validate_startup(prod)
        assert spy.calls == [5, 2]

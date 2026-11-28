"""db 迁移清单体系（Kiwi 2615）：清单名解析、域到模型派生、连接串、Alembic 配置与版本读取。

为什么这层要测：清单名是「域 × 数据源」的唯一语法载体，解析放宽一点就会把服务标识当域用（旧
`{service}:` 形态）；域模型派生错一处，建表集就少一片（表现为运行期缺表）。版本读取则要覆盖
「未迁移（无版本记录表）」这条常态分支——它以异常类区分方言，漏一个就是启动即炸。
"""

# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

from types import ModuleType, SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import create_engine, text

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.exceptions import ConfigError
from bms_core.db import migration
from bms_core.db.migration import (
    ARCHIVE_SERIES_NAME,
    CONFIG_SECTION,
    DATASOURCE_PLATFORM,
    DATASOURCE_TENANT,
    DEFAULT_SERIES_NAME,
    MigrationSeries,
    alembic_config,
    all_model_modules,
    apply_session_schema,
    archive_series,
    build_series_name,
    config_section,
    current_revision,
    default_series,
    domain_model_modules,
    domain_series,
    domain_service,
    has_revisions,
    head_revision,
    import_models,
    import_service_models,
    known_domains,
    layout_domain_services,
    parse_series_name,
    require_service_model_modules,
    resolve_series,
    resolve_series_from_section,
    series_metadata,
    series_names,
    series_url,
    service_model_modules,
    service_package,
    unit_domains,
    unit_key,
    unit_series,
    upgrade_series,
    validate_series_registry,
    version_table_name,
)
from bms_core.services.table_registry import known_service_keys
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2615)


def _settings(**overrides: object) -> Settings:
    """构造配置（只覆盖用例关心字段）。

    Args:
        **overrides: `service` / `unit` / `package_prefix` / `env` 等。

    Returns:
        Settings: 配置实例。
    """
    cfg = Settings()
    cfg.app.service = str(overrides.pop("service", "platform"))
    cfg.app.unit = str(overrides.pop("unit", ""))
    cfg.app.package_prefix = str(overrides.pop("prefix", "bms"))
    return cfg


class TestSeriesNames(UnitCase):
    """清单名构造与反解：域 × 数据源、归档占位、旧服务标识形态拒绝。"""

    async def setup_layer(self) -> None:
        """快照域模型缓存（用例会写它，收尾还原）。"""
        await super().setup_layer()
        self._saved_domain_cache = ConcurrentStableDict(migration._DOMAIN_MODEL_CACHE)
        self._saved_layout_cache = ConcurrentStableDict(migration._LAYOUT_FILE_DOMAIN_CACHE)

    async def cleanup_layer(self) -> None:
        """还原域模型缓存。"""
        migration._DOMAIN_MODEL_CACHE.clear()
        for key, value in self._saved_domain_cache.items():
            migration._DOMAIN_MODEL_CACHE.set(key, value)
        migration._LAYOUT_FILE_DOMAIN_CACHE.clear()
        for key, value in self._saved_layout_cache.items():
            migration._LAYOUT_FILE_DOMAIN_CACHE.set(key, value)
        await super().cleanup_layer()

    async def test_version_table_and_layout_mapping(self) -> None:
        """版本记录表名按域派生；域布局给出「域 → 承载服务」映射。"""
        assert version_table_name("user") == "alembic_version_user"
        mapping = layout_domain_services()
        domains = known_domains()
        assert domains and set(domains) == set(mapping)
        first = domains[0]
        assert domain_service(first) == mapping[first]
        assert domain_service("no_such_domain") is None

    async def test_layout_falls_back_to_ownership_registry(self) -> None:
        """布局缺失时按表归属登记的 owner 兜底；无归属记录的域不进映射。"""
        self.monkeypatch.setattr(migration, "REPO_ROOT", self.workdir / "no_layout_root")
        mapping = layout_domain_services()
        assert mapping

        # 无任何归属记录：域仍在（registered_domains）但不进映射
        def _no_records() -> ConcurrentStableList[Any]:
            """无归属记录。

            Returns:
                ConcurrentStableList[Any]: 空集合。
            """
            return ConcurrentStableList()

        self.monkeypatch.setattr(migration, "table_ownership_view", _no_records)
        assert layout_domain_services() == ConcurrentStableDict()

    async def test_build_series_name_success(self) -> None:
        """已登记域 + 合法数据源即通过；归档域只配平台库。"""
        domain = known_domains()[0]
        assert build_series_name(domain, DATASOURCE_TENANT) == f"{domain}:tenant"
        assert build_series_name("archive", DATASOURCE_PLATFORM) == "archive:platform"

    async def test_build_series_name_rejections(self) -> None:
        """空域 / 形态非法 / 数据源非法 / 归档配租户 / 域未登记 五种拒绝。"""
        domain = known_domains()[0]
        with pytest.raises(ConfigError, match="需要业务域标识"):
            build_series_name("", DATASOURCE_TENANT)
        with pytest.raises(ConfigError, match="形态非法"):
            build_series_name("Bad-Domain", DATASOURCE_TENANT)
        with pytest.raises(ConfigError, match="数据源段非法"):
            build_series_name(domain, "shard")
        with pytest.raises(ConfigError, match="归档域占位只能配归档数据源"):
            build_series_name("archive", DATASOURCE_TENANT)
        with pytest.raises(ConfigError, match="业务域标识未登记"):
            build_series_name("no_such_domain", DATASOURCE_TENANT)

    async def test_parse_series_name(self) -> None:
        """反解成功；形态非法 / 数据源非法 / 旧服务标识 / 域未登记四种拒绝。"""
        domain = known_domains()[0]
        assert parse_series_name(f"{domain}:tenant") == (domain, DATASOURCE_TENANT)
        with pytest.raises(ConfigError, match="清单名形态非法"):
            parse_series_name("only-domain")
        with pytest.raises(ConfigError, match="清单名形态非法"):
            parse_series_name(f"{domain}:tenant:extra")
        with pytest.raises(ConfigError, match="数据源段非法"):
            parse_series_name(f"{domain}:shard")
        service = next(key for key in known_service_keys() if key not in known_domains())
        with pytest.raises(ConfigError, match="用的是服务标识"):
            parse_series_name(f"{service}:tenant")
        with pytest.raises(ConfigError, match="业务域标识未登记"):
            parse_series_name("no_such_domain:tenant")

    async def test_series_enumeration(self) -> None:
        """候选清单含各域平台 / 租户段与归档清单；缺省清单与归档清单可取。"""
        names = series_names()
        domain = known_domains()[0]
        assert f"{domain}:platform" in names
        assert f"{domain}:tenant" in names
        assert ARCHIVE_SERIES_NAME in names
        resolved = resolve_series(DEFAULT_SERIES_NAME)
        assert resolved.name == DEFAULT_SERIES_NAME
        assert resolved.branch == DEFAULT_SERIES_NAME
        assert resolved.version_table == "alembic_version_platform_registry"
        assert default_series().datasource == DATASOURCE_TENANT
        assert archive_series().domain == "archive"

    async def test_domain_series_and_archive_special_case(self) -> None:
        """某域三数据源清单；归档域只有平台库与归档库两张。"""
        domain = known_domains()[0]
        series = domain_series(domain)
        assert [item.datasource for item in series] == ["platform", "tenant", "archive"]
        archive = domain_series("archive")
        assert [item.name for item in archive] == ["archive:platform", ARCHIVE_SERIES_NAME]

    async def test_unit_helpers(self) -> None:
        """部署单元：`unit` 优先、回落 `service`；域集按承载服务反推，退化形态取域自身。"""
        assert unit_key(_settings(service="platform")) == "platform"
        assert unit_key(_settings(service="platform", unit="unit-x")) == "unit-x"
        assert unit_domains("") == ConcurrentStableList()
        carried = unit_domains("platform")
        assert carried == ConcurrentStableList(sorted(carried))
        assert domain_service(carried[0]) == "platform"
        assert unit_domains(carried[0]) == ConcurrentStableList([carried[0]])
        assert unit_domains("no_such_unit") == ConcurrentStableList()

    async def test_unit_series(self) -> None:
        """单元在某数据源的清单；数据源非法即拒；归档域在租户库下被跳过。"""
        unit = "platform"
        platform_series = unit_series(unit, DATASOURCE_PLATFORM)
        assert platform_series and all(item.datasource == DATASOURCE_PLATFORM for item in platform_series)
        with pytest.raises(ConfigError, match="数据源段非法"):
            unit_series(unit, "shard")
        pairs = {(item.domain, item.datasource) for item in unit_series("archive", DATASOURCE_TENANT)}
        assert ("archive", DATASOURCE_TENANT) not in pairs

    async def test_config_section_mapping(self) -> None:
        """缺省清单用 `[alembic]`，其余用 `[alembic:{清单名}]`；反解三态。"""
        assert config_section(default_series()) == CONFIG_SECTION
        domain = next(item for item in known_domains() if f"{item}:tenant" != DEFAULT_SERIES_NAME)
        other = resolve_series(f"{domain}:tenant")
        assert config_section(other) == f"{CONFIG_SECTION}:{other.name}"
        assert resolve_series_from_section(CONFIG_SECTION).name == DEFAULT_SERIES_NAME
        assert resolve_series_from_section(f"{CONFIG_SECTION}:{other.name}").name == other.name
        with pytest.raises(ConfigError, match="缺省清单"):
            resolve_series_from_section(f"{CONFIG_SECTION}:{DEFAULT_SERIES_NAME}")
        with pytest.raises(ConfigError, match="未知 Alembic 配置段"):
            resolve_series_from_section("wrong-section")


class TestModelDerivation(UnitCase):
    """服务包与模型模块派生：宽松 / 严格两个入口、布局派生与无布局回退。"""

    async def setup_layer(self) -> None:
        """快照域模型与布局索引缓存。"""
        await super().setup_layer()
        self._saved_domain_cache = ConcurrentStableDict(migration._DOMAIN_MODEL_CACHE)
        self._saved_layout_cache = ConcurrentStableDict(migration._LAYOUT_FILE_DOMAIN_CACHE)

    async def cleanup_layer(self) -> None:
        """还原缓存。"""
        migration._DOMAIN_MODEL_CACHE.clear()
        for key, value in self._saved_domain_cache.items():
            migration._DOMAIN_MODEL_CACHE.set(key, value)
        migration._LAYOUT_FILE_DOMAIN_CACHE.clear()
        for key, value in self._saved_layout_cache.items():
            migration._LAYOUT_FILE_DOMAIN_CACHE.set(key, value)
        await super().cleanup_layer()

    async def test_service_package_prefix(self) -> None:
        """服务包名 `{前缀}_{服务}`；前缀与服务同名时去重。"""
        assert service_package("platform", settings=_settings()) == "bms_platform"
        assert service_package("bms", settings=_settings(prefix="bms", service="bms")) == "bms"

    async def test_package_exists_swallows_errors(self) -> None:
        """点分包判定：存在为真，非法名（`find_spec` 抛错）为假。"""
        assert migration._package_exists("bms_core.db") is True
        assert migration._package_exists("bms_core.no_such_sub") is False
        assert migration._package_exists("no_such_root_pkg.sub") is False

    async def test_service_model_modules_branches(self) -> None:
        """服务包缺失 → 空清单；声明了 `MODEL_MODULES` → 清单；建了 models 却没声明 → 拒。"""
        assert service_model_modules("no_such_service", settings=_settings()) == ConcurrentStableList()
        declared = ModuleType("fake_service.models")
        declared.__dict__["MODEL_MODULES"] = ("pkg.one", "pkg.two")
        self.monkeypatch.setattr(migration, "_package_exists", lambda package: True)
        self.monkeypatch.setattr(migration.importlib, "import_module", lambda name: declared)
        assert service_model_modules("fake_service") == ConcurrentStableList(["pkg.one", "pkg.two"])
        undeclared = ModuleType("fake_service.models")

        def _import_undeclared(name: str) -> ModuleType:
            """恒返回未声明的假服务包。

            Args:
                name: 模块名（未使用）。

            Returns:
                ModuleType: 假模块。
            """
            del name
            return undeclared

        self.monkeypatch.setattr(migration.importlib, "import_module", _import_undeclared)
        with pytest.raises(ConfigError, match="未声明 MODEL_MODULES"):
            service_model_modules("fake_service")

    async def test_require_service_model_modules(self) -> None:
        """严格入口：服务包缺失即拒；存在则委托宽松入口。"""
        with pytest.raises(ConfigError, match="服务包不存在"):
            require_service_model_modules("no_such_service", settings=_settings())
        declared = ModuleType("fake_service.models")
        declared.__dict__["MODEL_MODULES"] = ()
        self.monkeypatch.setattr(migration, "_package_exists", lambda package: True)
        self.monkeypatch.setattr(migration.importlib, "import_module", lambda name: declared)
        assert require_service_model_modules("fake_service") == ConcurrentStableList()

    async def test_module_of_source_and_declares_table(self) -> None:
        """源路径反解模块名；`__tablename__` 判定（有 / 无 / 读不了）。"""
        assert migration._module_of_source("backend/libs/bms_core/src/bms_core/db/paths.py") == "bms_core.db.paths"
        assert migration._module_of_source("backend/libs/bms_core/src/bms_core/db/__init__.py") == "bms_core.db"
        assert migration._module_of_source("deploy/boundaries/domain_layout.json") is None
        assert migration._module_of_source("backend/libs/bms_core/src/") is None
        assert migration._module_of_source("backend/libs/bms_core/src/README") is None
        with_named = self.workdir / "with_table.py"
        with_named.write_text('__tablename__ = "t_demo"\n', encoding="utf-8")
        without = self.workdir / "plain.py"
        without.write_text("VALUE = 1\n", encoding="utf-8")
        dynamic = self.workdir / "dynamic.py"
        dynamic.write_text("NAME = 'x'\n__tablename__ = NAME\n", encoding="utf-8")
        self.monkeypatch.setattr(migration, "REPO_ROOT", self.workdir)
        assert migration._declares_table("dynamic.py") is False
        assert migration._declares_table("with_table.py") is True
        assert migration._declares_table("plain.py") is False
        assert migration._declares_table("missing.py") is False

    async def test_layout_index_and_derived_models(self) -> None:
        """布局索引：缺失即空；派生按域取「声明了表」的模块并缓存。"""
        self.monkeypatch.setattr(migration, "REPO_ROOT", self.workdir / "empty")
        migration._LAYOUT_FILE_DOMAIN_CACHE.clear()
        assert migration._layout_file_domains() == ConcurrentStableDict()
        assert migration._derived_domain_models("any") is None
        domain = known_domains()[0]
        layout = ConcurrentStableDict({"a/b.py": domain, "c/d.py": "other", "deploy/x.json": domain})

        def _layout() -> ConcurrentStableDict[str, str]:
            """返回预置布局索引。

            Returns:
                ConcurrentStableDict[str, str]: 布局索引。
            """
            return layout

        self.monkeypatch.setattr(migration, "_layout_file_domains", _layout)

        def _declares(rel: str) -> bool:
            """按文件名判定是否声明表。

            Args:
                rel: 相对路径。

            Returns:
                bool: 声明表 True。
            """
            return rel in {"a/b.py", "deploy/x.json"}

        self.monkeypatch.setattr(migration, "_declares_table", _declares)
        self.monkeypatch.setattr(migration, "_module_of_source", lambda rel: "demo.module" if rel == "a/b.py" else None)
        migration._DOMAIN_MODEL_CACHE.clear()
        assert migration._derived_domain_models(domain) == ConcurrentStableList(["demo.module"])
        # 第二次命中缓存（不再走文件判定）
        self.monkeypatch.setattr(migration, "_declares_table", lambda rel: False)
        assert migration._derived_domain_models(domain) == ConcurrentStableList(["demo.module"])

    async def test_domain_model_modules_fallback_without_layout(self) -> None:
        """无布局：回落「基座公共 + 承载服务自声明」；域无承载服务为空清单。"""
        domain = known_domains()[0]
        self.monkeypatch.setattr(migration, "_derived_domain_models", lambda name: None)
        self.monkeypatch.setattr(
            migration, "service_model_modules", lambda service, settings=None: ConcurrentStableList()
        )
        fallback = domain_model_modules(domain, settings=_settings())
        assert migration.COMMON_MODEL_MODULES[0] in fallback

        def _no_service(name: str) -> None:
            """域无承载服务。

            Args:
                name: 域标识（未使用）。

            Returns:
                None: 恒 None。
            """
            del name
            return None

        self.monkeypatch.setattr(migration, "domain_service", _no_service)
        assert domain_model_modules(domain) == ConcurrentStableList()

    async def test_all_model_modules_and_imports(self) -> None:
        """全量清单含基座公共模型；导入入口幂等（有布局 / 无布局两路）。"""
        modules = all_model_modules(settings=_settings())
        assert migration.BASE_MODEL_MODULES[0] in modules
        assert migration.COMMON_MODEL_MODULES[0] in modules
        domain = known_domains()[0]
        import_models(domain)
        import_service_models("platform")
        self.monkeypatch.setattr(migration, "_layout_file_domains", ConcurrentStableDict)
        import_service_models("platform")


class TestSeriesRuntime(UnitCase):
    """清单运行期：元数据、连接串、脚本判定、Alembic 配置与版本读取。"""

    async def test_series_metadata(self) -> None:
        """清单元数据只含「表集 ∩ 已有模型」的表（任一域命中即覆盖循环体）。"""
        totals: ConcurrentStableList[str] = ConcurrentStableList()
        for domain in known_domains():
            series = resolve_series(f"{domain}:platform")
            metadata = series_metadata(series)
            assert set(metadata.tables) <= set(series.tables)
            assert set(metadata.tables) <= set(migration.Base.metadata.tables)
            for name in metadata.tables:
                totals.add(name)
        assert totals, "至少一个域的表集应与已注册模型相交"

    @pytest.mark.own_db("迁移连接串与版本读取：目标为 tmp_path 的一次性 SQLite 文件或纯字符串", scope="create")
    async def test_series_url_by_datasource(self) -> None:
        """连接串按数据源解析：平台走全限定库键、租户与归档走目标 `url`。"""
        cfg = _settings()
        cfg.database.sqlite_dir = ""
        cfg.database.platform = cfg.database.platform.model_copy(
            update={"url": "sqlite+aiosqlite:///platform.db", "url_template": "sqlite+aiosqlite:///{database}.db"}
        )
        cfg.database.tenants = cfg.database.tenants.model_copy(update={"url": "sqlite+aiosqlite:///tenant.db"})
        cfg.database.archive = cfg.database.archive.model_copy(update={"url": "sqlite+aiosqlite:///archive.db"})
        platform_url = series_url(domain_series(known_domains()[0])[0], cfg)
        assert "platform.db" in platform_url
        tenant_url = series_url(domain_series(known_domains()[0])[1], cfg)
        assert tenant_url.endswith("tenant.db")
        archive_url = series_url(archive_series(), cfg)
        assert archive_url.endswith("archive.db")
        explicit = series_url(default_series(), cfg, db_key="platform", allow_cross_service=True)
        assert "platform.db" in explicit

    async def test_has_revisions_and_head(self) -> None:
        """脚本判定：目录不存在 / 有 py / 无 py；head 在空清单为 None。"""
        series = default_series()
        missing = self.workdir / "missing"
        self.monkeypatch.setattr(MigrationSeries, "version_location", property(lambda self: missing))
        assert has_revisions(series) is False
        assert head_revision(series) is None
        empty_dir = self.workdir / "empty"
        empty_dir.mkdir()
        self.monkeypatch.setattr(MigrationSeries, "version_location", property(lambda self: empty_dir))
        assert has_revisions(series) is False
        with_script = self.workdir / "with_script"
        with_script.mkdir()
        (with_script / "0001_init.py").write_text("revision = '1'\n", encoding="utf-8")
        self.monkeypatch.setattr(MigrationSeries, "version_location", property(lambda self: with_script))
        assert has_revisions(series) is True

    async def test_head_revision_delegates_to_script_directory(self) -> None:
        """有脚本时取 head 交给 Alembic（脚本目录替身返回固定值）。"""
        series = default_series()

        class _Directory:
            """脚本目录替身。"""

            @classmethod
            def from_config(cls, config: object) -> _Directory:
                """忽略配置返回自身。

                Args:
                    config: Alembic 配置。

                Returns:
                    _Directory: 自身。
                """
                del config
                return cls()

            def get_current_head(self) -> str:
                """返回固定 head。

                Returns:
                    str: 固定版本号。
                """
                return "head-1"

        self.monkeypatch.setattr(migration, "has_revisions", lambda item: True)
        self.monkeypatch.setattr(migration, "alembic_config", lambda item: SimpleNamespace())
        self.monkeypatch.setattr(migration, "ScriptDirectory", _Directory)
        assert head_revision(series) == "head-1"

    async def test_alembic_config(self) -> None:
        """缺省清单能取到配置；未登记配置段即拒（含读取异常分支）。"""
        config = alembic_config(default_series())
        assert config.get_main_option("version_locations")
        domain = next(item for item in known_domains() if f"{item}:tenant" != DEFAULT_SERIES_NAME)
        # 配置段不存在：读取即失败（快速失败，不静默回落）
        with pytest.raises(ConfigError, match=r"配置段 .* 不可读"):
            alembic_config(resolve_series(f"{domain}:tenant"))
        # 配置段存在但缺 version_locations：按「未登记」拒
        self.monkeypatch.setattr(
            migration, "Config", lambda path, ini_section: SimpleNamespace(get_main_option=lambda key: None)
        )
        with pytest.raises(ConfigError, match=r"未在 alembic\.ini 登记配置段"):
            alembic_config(default_series())
        self.monkeypatch.undo()
        self.monkeypatch.setattr(migration, "BACKEND_ROOT", self.workdir / "no_backend")
        with pytest.raises(ConfigError, match=r"配置段 .* 不可读"):
            alembic_config(default_series())

    async def test_validate_series_registry(self) -> None:
        """注册完整性校验：解析失败与缺配置段都进错误清单。"""
        errors = validate_series_registry()
        assert isinstance(errors, ConcurrentStableList)
        self.monkeypatch.setattr(migration, "series_names", lambda: ConcurrentStableList(["bad-name"]))
        broken = validate_series_registry()
        assert broken and "解析失败" in broken[0]
        # 有脚本但配置段缺失：把该错误收集进清单（不抛）
        self.monkeypatch.setattr(migration, "series_names", lambda: ConcurrentStableList(["platform_registry:tenant"]))
        self.monkeypatch.setattr(migration, "has_revisions", lambda item: True)

        def _reject(item: object) -> object:
            """拒绝任何清单配置。

            Args:
                item: 清单。

            Raises:
                ConfigError: 恒抛。
            """
            raise ConfigError(f"配置段缺失：{item}")

        self.monkeypatch.setattr(migration, "alembic_config", _reject)
        missing = validate_series_registry()
        assert missing and "配置段缺失" in missing[0]

    @pytest.mark.own_db("迁移执行只验证 -x 透传：连接串是字符串替身，不建库不建连", scope="memory")
    async def test_upgrade_series_passes_url_and_schema(self) -> None:
        """迁移执行把连接串与达梦模式经 `-x` 传给 Alembic。"""
        calls: ConcurrentStableList[tuple[str, ConcurrentStableList[str]]] = ConcurrentStableList()
        config = SimpleNamespace(cmd_opts=None)

        def _fake_upgrade(cfg: Any, revision: str) -> None:
            """记录升级调用。

            Args:
                cfg: Alembic 配置。
                revision: 目标版本。
            """
            calls.add((revision, ConcurrentStableList(cfg.cmd_opts.x)))

        self.monkeypatch.setattr(migration, "alembic_config", lambda item: config)
        import alembic.command as alembic_command

        self.monkeypatch.setattr(alembic_command, "upgrade", _fake_upgrade)
        upgrade_series(default_series(), "sqlite+aiosqlite:///demo.db", schema="DEMO")
        assert calls == ConcurrentStableList(
            [("head", ConcurrentStableList(["url=sqlite+aiosqlite:///demo.db", "schema=DEMO"]))]
        )
        upgrade_series(default_series(), "sqlite+aiosqlite:///demo.db")
        assert calls[1] == ("head", ConcurrentStableList(["url=sqlite+aiosqlite:///demo.db"]))

    async def test_apply_session_schema_noop_and_fallback(self) -> None:
        """模式切换：无模式 / 非达梦方言为空操作；达梦先试 `SET SCHEMA`，失败回落标准 SQL。"""
        calls: ConcurrentStableList[str] = ConcurrentStableList()

        class _Connection:
            """连接替身（记录语句与事务状态）。"""

            def __init__(self, *, reject_set_schema: bool, in_transaction: bool) -> None:
                """初始化。

                Args:
                    reject_set_schema: `SET SCHEMA` 是否抛出。
                    in_transaction: `in_transaction()` 的返回值。
                """
                self.dialect = SimpleNamespace(name="dm")
                self._reject = reject_set_schema
                self._in_transaction = in_transaction

            def exec_driver_sql(self, statement: str) -> None:
                """记录语句。

                Args:
                    statement: SQL 语句。

                Raises:
                    RuntimeError: 构造时要求拒绝 `SET SCHEMA`。
                """
                calls.add(statement)
                if self._reject and statement.startswith("SET SCHEMA"):
                    raise RuntimeError("不支持")

            def in_transaction(self) -> bool:
                """是否处于事务中。

                Returns:
                    bool: 构造时的取值。
                """
                return self._in_transaction

            def commit(self) -> None:
                """记录提交。"""
                calls.add("commit")

        apply_session_schema(cast("Any", _Connection(reject_set_schema=False, in_transaction=True)), "")
        assert calls == ConcurrentStableList()
        apply_session_schema(
            cast(
                "Any", SimpleNamespace(dialect=SimpleNamespace(name="sqlite"), exec_driver_sql=lambda s: calls.add(s))
            ),
            "DEMO",
        )
        assert calls == ConcurrentStableList()
        apply_session_schema(cast("Any", _Connection(reject_set_schema=False, in_transaction=True)), "DEMO")
        assert calls == ConcurrentStableList(["SET SCHEMA DEMO", "commit"])
        calls.clear()
        apply_session_schema(cast("Any", _Connection(reject_set_schema=True, in_transaction=False)), "DEMO")
        assert calls == ConcurrentStableList(["SET SCHEMA DEMO", "ALTER SESSION SET CURRENT_SCHEMA DEMO"])


@pytest.mark.own_db("版本读取用例：目标库是 tmp_path 的一次性 SQLite 文件", scope="create")
class TestRevisionReading(UnitCase):
    """版本读取：未迁移返回 None、已迁移返回值；达梦走同步线程。"""

    async def test_async_reading(self) -> None:
        """异步路径：无版本表返回 None；建表后读出当前版本。"""
        url = f"sqlite+aiosqlite:///{(self.workdir / 'rev.db').as_posix()}"
        assert await current_revision(url, version_table="alembic_version_demo") is None
        engine = create_engine(f"sqlite+pysqlite:///{(self.workdir / 'rev.db').as_posix()}")
        try:
            with engine.begin() as connection:
                connection.execute(text("CREATE TABLE alembic_version_demo (version_num VARCHAR(32))"))
                connection.execute(text("INSERT INTO alembic_version_demo VALUES ('0001')"))
        finally:
            engine.dispose()
        assert await current_revision(url, version_table="alembic_version_demo") == "0001"

    async def test_sync_reading_for_sync_dialect(self) -> None:
        """同步方言路径：经线程池读同一库。"""
        url = f"sqlite+pysqlite:///{(self.workdir / 'rev_sync.db').as_posix()}"
        engine = create_engine(url)
        try:
            with engine.begin() as connection:
                connection.execute(text("CREATE TABLE alembic_version_demo (version_num VARCHAR(32))"))
                connection.execute(text("INSERT INTO alembic_version_demo VALUES ('0002')"))
        finally:
            engine.dispose()
        assert migration._read_revision(url, "", "alembic_version_demo") == "0002"
        assert migration._read_revision(url, "", "alembic_version_missing") is None
        self.monkeypatch.setattr(migration, "_read_revision", lambda u, s, t: "patched-0002")
        assert (
            await current_revision("dmxa+dmPython://u:p@h/schema", version_table="alembic_version_demo")
            == "patched-0002"
        )

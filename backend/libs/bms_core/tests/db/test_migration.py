"""迁移清单体系（Kiwi 2615）：清单名与配置段、域 / 模型派生、连接串、版本记录。

口径（16-7）：迁移链与版本表属结构变更，用例只允许经 `tests_support.init_channel` 开一次性临时库；
本文件在临时库上真跑 `upgrade_series` 并读写版本记录表，绝不触碰共享库结构。

为什么钉这些：清单名是「配置段 / 分支标签 / 版本表 / 版本目录」四者的唯一来源，拼错即让迁移写到
别的库或别的版本表；域与模型派生决定「该清单建哪些表」，派生错了自动建表就少表 / 多表。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from sqlalchemy import Column, MetaData, String, Table

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenSet, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.exceptions import ConfigError
from bms_core.db import migration as migration_module
from bms_core.db.admin import run_statements
from bms_core.db.bootstrap import apply_metadata_schema
from bms_core.db.keys import PLATFORM_DB_KEY
from bms_core.db.migration import (
    ARCHIVE_SERIES_NAME,
    CONFIG_SECTION,
    DATASOURCE_ARCHIVE,
    DATASOURCE_PLATFORM,
    DATASOURCE_TENANT,
    DEFAULT_SERIES_NAME,
    VERSIONS_ROOT,
    MigrationSeries,
    _declares_table,
    _derived_domain_models,
    _layout_file_domains,
    _module_of_source,
    _read_revision,
    alembic_config,
    all_model_modules,
    archive_series,
    build_series_name,
    config_section,
    current_revision,
    default_series,
    domain_model_modules,
    domain_series,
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
from bms_core.models.base import Base
from bms_core.testing.case import UnitCase
from tests_support.init_channel import temporary_databases

pytestmark = pytest.mark.kiwi_id(2615)


def _ghost_series(domain: str = "ghost_domain", datasource: str = DATASOURCE_TENANT) -> MigrationSeries:
    """构造一个版本目录不存在的清单（只用于脚本存在性 / head 的空态）。"""
    return MigrationSeries(
        name=f"{domain}:{datasource}",
        domain=domain,
        datasource=datasource,
        tables=ConcurrentStableFrozenSet(),
        scope="探针",
    )


class TestSeriesNames(UnitCase):
    """清单名构造 / 反解 / 版本表与目录派生。"""

    async def test_valid_series_names_and_derivations(self) -> None:
        """三数据源清单名可构造；版本表 / 分支 / 目录都由清单名派生。"""
        assert build_series_name("platform_registry", DATASOURCE_TENANT) == DEFAULT_SERIES_NAME
        assert build_series_name("archive", DATASOURCE_ARCHIVE) == ARCHIVE_SERIES_NAME
        assert build_series_name("archive", DATASOURCE_PLATFORM) == "archive:platform"

        series = resolve_series(DEFAULT_SERIES_NAME)
        assert series.branch == series.name == DEFAULT_SERIES_NAME
        assert series.version_table == version_table_name("platform_registry") == "alembic_version_platform_registry"
        assert series.version_location == VERSIONS_ROOT / "platform_registry" / DATASOURCE_TENANT
        assert series.scope == "platform_registry 域的服务租户库"
        assert len(resolve_series("platform_registry:platform").tables) > 0

    async def test_build_series_name_rejects_illegal_forms(self) -> None:
        """空域 / 形态非法 / 数据源非法 / 归档占位配租户 / 未登记域一律拒收。"""
        cases = (
            ("", DATASOURCE_TENANT, "业务域标识"),
            ("Platform_Registry", DATASOURCE_TENANT, "形态非法"),
            ("platform_registry", "shard", "数据源段非法"),
            ("archive", DATASOURCE_TENANT, "归档域占位"),
            ("ghost_domain", DATASOURCE_TENANT, "未登记"),
        )
        for domain, datasource, hint in cases:
            with pytest.raises(ConfigError, match=hint):
                build_series_name(domain, datasource)

    async def test_parse_series_name_roundtrip(self) -> None:
        """正常清单名可反解；归档占位不查登记。"""
        assert parse_series_name(DEFAULT_SERIES_NAME) == ("platform_registry", DATASOURCE_TENANT)
        assert parse_series_name(ARCHIVE_SERIES_NAME) == ("archive", DATASOURCE_ARCHIVE)

    async def test_parse_series_name_rejects_illegal_forms(self) -> None:
        """段数 / 空段 / 数据源非法 / 旧服务标识形态 / 未登记域一律拒收。"""
        with pytest.raises(ConfigError, match="形态非法"):
            parse_series_name("platform_registry")
        with pytest.raises(ConfigError, match="形态非法"):
            parse_series_name("platform_registry:")
        with pytest.raises(ConfigError, match="数据源段非法"):
            parse_series_name("platform_registry:shard")
        with pytest.raises(ConfigError, match="服务标识"):
            parse_series_name("platform:tenant")
        with pytest.raises(ConfigError, match="未登记"):
            parse_series_name("ghost_domain:tenant")


class TestSeriesDerivations(UnitCase):
    """清单集合与域布局派生。"""

    async def test_domain_series_three_sources_and_archive_pair(self) -> None:
        """普通域给三数据源清单；归档域只给平台库 + 归档库两清单（不落租户库）。"""
        regular = domain_series("platform_registry")
        assert [series.datasource for series in regular] == [
            DATASOURCE_PLATFORM,
            DATASOURCE_TENANT,
            DATASOURCE_ARCHIVE,
        ]

        archive = domain_series("archive")
        assert [series.name for series in archive] == ["archive:platform", ARCHIVE_SERIES_NAME]
        assert "sys_archive_record" in archive_series().tables

    async def test_series_names_skip_archive_tenant(self) -> None:
        """候选清单含 `archive:platform` 与 `archive:archive`，不含 `archive:tenant`。"""
        names = series_names()

        assert "archive:platform" in names
        assert ARCHIVE_SERIES_NAME in names
        assert "archive:tenant" not in names
        assert DEFAULT_SERIES_NAME in names

    async def test_layout_services_cover_registered_domains(self) -> None:
        """域 → 承载服务映射非空，已知域即映射键集。"""
        mapping = layout_domain_services()

        assert len(mapping) > 0
        assert set(known_domains()) == set(mapping.keys())
        assert "platform_registry" in mapping


class TestUnitDerivations(UnitCase):
    """部署单元的域与清单反推。"""

    async def test_unit_key_prefers_unit_over_service(self) -> None:
        """`[app].unit` 优先，缺省回落 `[app].service`。"""
        base = Settings()
        with_unit = base.model_copy(update={"app": base.app.model_copy(update={"unit": "platform", "service": "x"})})
        without_unit = base.model_copy(update={"app": base.app.model_copy(update={"unit": "", "service": "platform"})})

        assert unit_key(with_unit) == "platform"
        assert unit_key(without_unit) == "platform"

    async def test_unit_domains_reverse_lookup_and_degenerate(self) -> None:
        """承载服务反推多域；单元本身是域时退化为该域；未登记 / 空串为空。"""
        by_service = unit_domains("platform")
        assert "platform_registry" in by_service

        assert list(unit_domains("platform_registry")) == ["platform_registry"]
        assert not unit_domains("")
        assert not unit_domains("ghost_unit")

    async def test_unit_series_rejects_bad_datasource_and_skips_archive_tenant(self) -> None:
        """数据源非法拒收；归档域不进租户清单。"""
        with pytest.raises(ConfigError, match="数据源段非法"):
            unit_series("platform", "shard")

        tenant_series = unit_series("platform", DATASOURCE_TENANT)
        assert all(series.domain != "archive" for series in tenant_series)
        assert len(unit_series("platform", DATASOURCE_PLATFORM)) >= len(tenant_series)


class TestConfigSections(UnitCase):
    """配置段与清单互转。"""

    async def test_config_section_roundtrip(self) -> None:
        """缺省清单用 `[alembic]`，其余用限定段；两者互转同源。"""
        assert config_section(default_series()) == CONFIG_SECTION

        limited = resolve_series("platform_registry:platform")
        section = config_section(limited)
        assert section == f"{CONFIG_SECTION}:platform_registry:platform"
        assert resolve_series_from_section(CONFIG_SECTION).name == DEFAULT_SERIES_NAME
        assert resolve_series_from_section(section).name == limited.name

    async def test_resolve_series_from_section_rejects(self) -> None:
        """缺省清单误用限定段、未知段一律拒收。"""
        with pytest.raises(ConfigError, match="缺省清单"):
            resolve_series_from_section(f"{CONFIG_SECTION}:{DEFAULT_SERIES_NAME}")
        with pytest.raises(ConfigError, match="未知 Alembic 配置段"):
            resolve_series_from_section("alembic_shard")


class TestModelDerivations(UnitCase):
    """服务包名与模型模块派生。"""

    async def test_service_package_dedup_and_model_modules(self) -> None:
        """前缀等于服务标识时去重；宽松入口对缺失包返回空，严格入口报错。"""
        base = Settings()
        dedup = base.model_copy(update={"app": base.app.model_copy(update={"package_prefix": "platform"})})

        assert service_package("platform", settings=dedup) == "platform"
        assert service_package("platform", settings=base) == f"{base.app.package_prefix}_platform"

        assert not service_model_modules("ghost_service")
        assert not service_model_modules("platform")
        with pytest.raises(ConfigError, match="服务包不存在"):
            require_service_model_modules("ghost_service")
        assert not require_service_model_modules("platform")
        assert len(service_model_modules("notification")) > 0

    async def test_source_module_and_table_declaration(self) -> None:
        """源码路径 → 模块名（含 `__init__` 归一与非源码空）；表声明按 `__tablename__` 常量判定。"""
        assert _module_of_source("backend/libs/bms_core/src/bms_core/models/outbox.py") == "bms_core.models.outbox"
        assert _module_of_source("backend/libs/bms_core/src/bms_core/models/__init__.py") == "bms_core.models"
        assert _module_of_source("docs/readme.py") is None
        assert _module_of_source("backend/libs/bms_core/src/bms_core/models/") is None

        assert _declares_table("backend/libs/bms_core/src/bms_core/models/outbox.py") is True
        assert _declares_table("backend/libs/bms_core/src/bms_core/db/migration.py") is False
        assert _declares_table("backend/libs/bms_core/src/bms_core/models/ghost.py") is False

    async def test_domain_and_all_model_modules(self) -> None:
        """域模型清单由布局派生；未登记域为空；全量清单含基座模型。"""
        modules = domain_model_modules("platform_registry")
        assert len(modules) > 0
        assert not domain_model_modules("ghost_domain")

        everything = all_model_modules()
        assert "bms_core.models.outbox" in everything

    async def test_imports_are_idempotent_and_metadata_is_subset(self) -> None:
        """域 / 服务模型导入幂等；清单元数据只含该清单表集 ∩ 已有模型。"""
        import_models("platform_registry")
        import_models("platform_registry")
        import_service_models("platform")

        metadata = series_metadata(resolve_series("platform_registry:platform"))
        assert len(metadata.tables) > 0
        assert set(metadata.tables) <= set(Base.metadata.tables)


class TestConnectionsAndRevisions(UnitCase):
    """连接串解析、脚本存在性与版本记录读写。"""

    async def test_series_url_three_datasources_and_explicit_key(self) -> None:
        """归档 / 租户走配置目标，平台走承载单元库键，显式库键优先。"""
        base = Settings()
        database = base.database.model_copy(
            update={
                "sqlite_dir": "",
                "platform": base.database.platform.model_copy(update={"url_template": ""}),
                "archive": base.database.archive.model_copy(
                    update={"url": "postgresql+psycopg://u:p@h:5432/bms_archive"}
                ),
                "tenants": base.database.tenants.model_copy(
                    update={"url": "postgresql+psycopg://u:p@h:5432/bms_tenant", "url_template": ""}
                ),
            }
        )
        settings = base.model_copy(update={"database": database})

        assert series_url(archive_series(), settings).endswith("bms_archive")
        assert series_url(default_series(), settings).endswith("bms_tenant")
        assert series_url(resolve_series("platform_registry:platform"), settings)
        assert series_url(default_series(), settings, db_key=PLATFORM_DB_KEY)

    async def test_has_revisions_and_head_on_empty_chain(self) -> None:
        """当前阶段迁移脚本已清空：真实清单无脚本、假目录不存在、head 为 None。"""
        series = default_series()

        assert has_revisions(series) is False
        assert has_revisions(_ghost_series()) is False
        assert head_revision(series) is None
        assert not validate_series_registry()

    async def test_alembic_config_missing_section(self) -> None:
        """非缺省清单未在 `alembic.ini` 登记配置段时快速失败。"""
        with pytest.raises(ConfigError, match="配置段"):
            alembic_config(resolve_series("platform_registry:platform"))

        assert alembic_config(default_series()) is not None

    async def test_upgrade_and_version_roundtrip_on_temporary_db(self) -> None:
        """临时库上真跑迁移（空链幂等），版本记录表未建返回 None、写入后读回。"""
        async with temporary_databases("migration_series", count=1) as urls:
            url = urls[0]
            series = default_series()

            await asyncio.to_thread(upgrade_series, series, url)
            assert await current_revision(url, version_table=series.version_table) is None

            metadata = MetaData()
            Table(series.version_table, metadata, Column("version_num", String(32), primary_key=True))
            await asyncio.to_thread(apply_metadata_schema, url, metadata, target="version-probe")
            await run_statements(url, f"INSERT INTO {series.version_table} (version_num) VALUES ('rev_0001')")

            assert await current_revision(url, version_table=series.version_table) == "rev_0001"
            assert _read_revision(url, "public", series.version_table) == "rev_0001"
            assert _read_revision(url, "", "alembic_version_ghost") is None


class TestLayoutFallback(UnitCase):
    """域布局 / Alembic 配置缺失时的回退与快速失败（容器内未携带 `deploy/` 的形态）。"""

    async def test_layout_missing_falls_back_to_registry_and_service_modules(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """布局缺失：域映射按表归属登记回填，模型按域承载服务的自声明回退。"""
        monkeypatch.setattr(migration_module, "REPO_ROOT", tmp_path)
        monkeypatch.setattr(migration_module, "_LAYOUT_FILE_DOMAIN_CACHE", ConcurrentStableDict[str, str]())
        monkeypatch.setattr(
            migration_module, "_DOMAIN_MODEL_CACHE", ConcurrentStableDict[str, ConcurrentStableList[str]]()
        )

        assert len(layout_domain_services()) > 0
        assert not _layout_file_domains()
        assert _derived_domain_models("platform_registry") is None

        modules = domain_model_modules("platform_registry")
        assert "bms_core.models.outbox" in modules
        assert not domain_model_modules("ghost_domain")
        import_service_models("platform")
        assert "bms_core.models.outbox" in all_model_modules()

    async def test_declares_table_tolerates_broken_file(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        """源码不可读 / 语法错误按「不声明表」处理；声明 `__tablename__` 常量为真。"""
        monkeypatch.setattr(migration_module, "REPO_ROOT", tmp_path)
        (tmp_path / "bad.py").write_text("def broken(:\n", encoding="utf-8")
        (tmp_path / "model.py").write_text("__tablename__ = 'probe'\n", encoding="utf-8")
        (tmp_path / "numeric.py").write_text("__tablename__ = 123\nother = 1\n", encoding="utf-8")

        assert _declares_table("bad.py") is False
        assert _declares_table("missing.py") is False
        assert _declares_table("numeric.py") is False
        assert _declares_table("model.py") is True

    async def test_derived_domain_models_collects_each_file(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """同一域登记两个声明表的文件时逐个收集（多模块回边）。"""
        monkeypatch.setattr(migration_module, "REPO_ROOT", tmp_path)
        monkeypatch.setattr(
            migration_module, "_DOMAIN_MODEL_CACHE", ConcurrentStableDict[str, ConcurrentStableList[str]]()
        )
        source = tmp_path / "backend" / "libs" / "probe" / "src"
        source.mkdir(parents=True)
        (source / "alpha.py").write_text("__tablename__ = 'alpha'\n", encoding="utf-8")
        (source / "beta.py").write_text("__tablename__ = 'beta'\n", encoding="utf-8")
        (tmp_path / "backend" / "libs" / "probe" / "notes.py").write_text("__tablename__ = 'notes'\n", encoding="utf-8")
        monkeypatch.setattr(
            migration_module,
            "_layout_file_domains",
            lambda: ConcurrentStableDict(
                {
                    "backend/libs/probe/src/alpha.py": "probe_domain",
                    "backend/libs/probe/notes.py": "probe_domain",
                    "backend/libs/probe/src/beta.py": "probe_domain",
                }
            ),
        )

        modules = _derived_domain_models("probe_domain")

        assert modules is not None
        assert list(modules) == ["alpha", "beta"]

    async def test_alembic_config_missing_version_locations(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """配置段存在但没有 `version_locations` 时快速失败（新增域首次迁移未补段）。"""
        (tmp_path / "alembic.ini").write_text("[alembic]\nscript_location = alembic\n", encoding="utf-8")
        monkeypatch.setattr(migration_module, "BACKEND_ROOT", tmp_path)

        with pytest.raises(ConfigError, match="登记配置段"):
            alembic_config(default_series())

    async def test_validate_registry_reports_parse_failure_and_missing_section(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """候选清单解析失败与「有脚本但缺配置段」都进错误清单。"""

        def ghost_names() -> ConcurrentStableList[str]:
            return ConcurrentStableList(("ghost_domain:tenant",))

        def platform_names() -> ConcurrentStableList[str]:
            return ConcurrentStableList(("platform_registry:platform",))

        def with_scripts(series: MigrationSeries) -> bool:
            return True

        monkeypatch.setattr(migration_module, "series_names", ghost_names)
        parse_errors = validate_series_registry()
        assert len(parse_errors) == 1
        assert "解析失败" in parse_errors[0]

        monkeypatch.setattr(migration_module, "series_names", platform_names)
        monkeypatch.setattr(migration_module, "has_revisions", with_scripts)
        section_errors = validate_series_registry()
        assert len(section_errors) == 1
        assert "配置段" in section_errors[0]

    async def test_head_revision_reads_script_directory(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """有脚本时经 ScriptDirectory 取 head（当前版本目录为空，取到 None）。"""

        def with_scripts(series: MigrationSeries) -> bool:
            return True

        monkeypatch.setattr(migration_module, "has_revisions", with_scripts)

        assert head_revision(default_series()) is None

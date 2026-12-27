"""备份范围枚举与请求组装（Kiwi 3650）。

覆盖：平台服务库 + 租户库（注册库优先 / 异常与本地无库回落 `dev_tenants` / 去重排序）+ 归档库；
SQLite 仅纳入实际存在文件、空范围拒绝；非 SQLite 目标解析主机 / 端口（缺省端口）/ 用户名 / 凭据槽位；
方言不支持 / 库名缺失 / 连接串非法明确失败；`target=minio` 对象清单排除备份自身前缀并升序；
`build_request` 组装不含凭据的请求；未注入存储时按 `[storage].provider` 解析。
"""

# pyright: reportPrivateUsage=false, reportUnknownLambdaType=false, reportUnknownArgumentType=false, reportUnknownMemberType=false, reportAttributeAccessIssue=false, reportArgumentType=false

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, patch

import pytest

from bms_core.backup import (
    BACKUP_OBJECT_KEY_PREFIX,
    BACKUP_SCOPE_DB,
    BACKUP_SCOPE_MINIO,
    BackupInvalidTargetError,
)
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.storage.local import LocalObjectStorage
from bms_core.tenant.registry import TenantRef
from bms_platform.domains.backup.services import scope as scope_module
from bms_platform.domains.backup.services.scope import BackupScopeBuilder
from tests_support.cases import PlatformUnitCase
from tests_support.init_channel import sqlite_file_url

pytestmark = pytest.mark.kiwi_id(3650)

_NOW = datetime(2026, 12, 25, 10, 0, 0)


def _identity_url(url: str) -> str:
    """连接串原样返回（测试替身 `apply_sqlite_dir`）。"""
    return url


def _fake_settings(
    *,
    platform_url: str = "",
    platform_template: str = "",
    tenants_url: str = "",
    tenants_template: str = "",
    archive_url: str = "",
    dev_tenants: ConcurrentStableList[str] | None = None,
    storage_provider: str = "local",
    storage_root: Path | None = None,
) -> Settings:
    """构造范围枚举所需的最小配置替身。"""
    database = SimpleNamespace(
        name_prefix="bms",
        apply_sqlite_dir=_identity_url,
        platform=SimpleNamespace(url=platform_url, url_template=platform_template, password="pw-platform"),
        tenants=SimpleNamespace(url=tenants_url, url_template=tenants_template, password="pw-tenants"),
        archive=SimpleNamespace(url=archive_url, url_template="", password="pw-archive"),
    )
    options: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    if storage_root is not None:
        options.set("root", str(storage_root))
    settings = SimpleNamespace(
        app=SimpleNamespace(service="platform"),
        database=database,
        log=SimpleNamespace(slow_sql_enabled=False, slow_sql_ms=1000),
        tenant=SimpleNamespace(
            dev_tenants=ConcurrentStableList(dev_tenants if dev_tenants is not None else ("demo", "acme"))
        ),
        storage=SimpleNamespace(provider=storage_provider, options=options),
    )
    return cast("Settings", settings)


class TestScopeTargets(PlatformUnitCase):
    """数据库目标枚举。"""

    async def test_sqlite_targets_filter_existing_and_dedupe_tenants(self) -> None:
        """SQLite：只纳入存在文件；租户清单去重升序；顺序平台 → 租户 → 归档；目标不带口令。"""
        base = cast("Path", self.tmp_path)
        platform = base / "bms_platform.sqlite"
        demo = base / "bms_platform_demo.sqlite"
        archive = base / "bms_archive.sqlite"
        for path in (platform, demo, archive):
            path.write_bytes(b"db")
        settings = _fake_settings(
            platform_url=sqlite_file_url(platform),
            tenants_template=sqlite_file_url(base / "bms_platform_{tenant}.sqlite"),
            archive_url=sqlite_file_url(archive),
            dev_tenants=("demo", "acme"),
        )
        builder = BackupScopeBuilder(
            settings,
            tenant_lister=lambda: _fixed_tenant_list(["acme", "demo", "demo"]),
        )

        targets = await builder.resolve_db_targets()

        assert [t.db_key for t in targets] == ["platform_platform", "tenant_platform_demo", "archive"]
        assert [t.kind for t in targets] == ["platform", "tenant", "archive"]
        assert [t.credential_slot for t in targets] == ["platform", "tenants", "archive"]
        assert all(t.engine == "sqlite" and t.host == "" and t.port is None for t in targets)
        assert Path(targets[0].database) == platform
        assert "pw-" not in str(list(targets))

    async def test_sqlite_no_existing_targets_raises(self) -> None:
        """SQLite 文件均不存在时抛「没有可备份的数据库目标」。"""
        base = cast("Path", self.tmp_path)
        settings = _fake_settings(
            platform_url=sqlite_file_url(base / "missing_platform.sqlite"),
            tenants_template=sqlite_file_url(base / "missing_{tenant}.sqlite"),
            archive_url=sqlite_file_url(base / "missing_archive.sqlite"),
            dev_tenants=("demo",),
        )
        builder = BackupScopeBuilder(settings, tenant_lister=lambda: _fixed_tenant_list(["demo"]))
        with pytest.raises(BackupInvalidTargetError, match="没有可备份的数据库目标"):
            await builder.resolve_db_targets()

    async def test_network_targets_and_default_ports(self) -> None:
        """非 SQLite：mysql / dm8 / postgres 归一与默认端口、主机回落、用户名、凭据槽位。"""
        settings = _fake_settings(
            platform_url="mysql+aiomysql://bmsuser@db.local:3307/bms_platform",
            tenants_template="dm://SYSDBA@dm.local/bms_platform_{tenant}",
            archive_url="postgresql+asyncpg://pguser@pg.local/bms_archive",
        )
        builder = BackupScopeBuilder(settings, tenant_lister=lambda: _fixed_tenant_list(["demo"]))
        targets = await builder.resolve_db_targets()
        assert [(t.db_key, t.engine, t.host, t.port, t.username, t.database, t.credential_slot) for t in targets] == [
            ("platform_platform", "mysql", "db.local", 3307, "bmsuser", "bms_platform", "platform"),
            ("tenant_platform_demo", "dm8", "dm.local", 5236, "SYSDBA", "BMS_PLATFORM_DEMO", "tenants"),
            ("archive", "postgres", "pg.local", 5432, "pguser", "bms_archive", "archive"),
        ]
        assert "pw-" not in str(list(targets))

    async def test_network_defaults_and_errors(self) -> None:
        """缺省主机 / 端口回落；方言不支持 / 库名缺失 / 连接串非法明确失败。"""
        settings = _fake_settings(
            platform_url="mysql+aiomysql://u@/",
            tenants_url="mysql+aiomysql://u@h",
            archive_url="mysql+aiomysql://u@h/bms_archive",
        )
        builder = BackupScopeBuilder(settings, tenant_lister=lambda: _fixed_tenant_list([]))
        with pytest.raises(BackupInvalidTargetError, match="数据库名缺失"):
            await builder.resolve_db_targets()

        ok_settings = _fake_settings(
            platform_url="mysql+aiomysql://u@/bms_platform",
            tenants_template="mysql+aiomysql://u@h/bms_platform_{tenant}",
            archive_url="mysql+aiomysql://u@h:3308/bms_archive",
        )
        targets = await BackupScopeBuilder(
            ok_settings, tenant_lister=lambda: _fixed_tenant_list(["demo"])
        ).resolve_db_targets()
        assert [(t.host, t.port) for t in targets] == [("localhost", 3306), ("h", 3306), ("h", 3308)]

        bad_dialect = _fake_settings(
            platform_url="oracle://u@h/db", archive_url=sqlite_file_url(cast("Path", self.tmp_path) / "none.sqlite")
        )
        with pytest.raises(BackupInvalidTargetError, match="不支持的数据库方言"):
            await BackupScopeBuilder(bad_dialect, tenant_lister=lambda: _fixed_tenant_list([])).resolve_db_targets()

        with pytest.raises(BackupInvalidTargetError, match="数据库连接信息非法"):
            BackupScopeBuilder(
                _fake_settings(platform_url="not a valid url"), tenant_lister=lambda: _fixed_tenant_list([])
            )._target_for("platform_platform", kind="platform", credential_slot="platform")

    @pytest.mark.dialect_literal("SQLite 注册库连接串只做可达性分支判定，不建库不建连")
    def test_registry_reachable_empty_or_memory_sqlite_url(self) -> None:
        """SQLite 注册库连接串缺库名 / 内存库视为不可达（回落 dev_tenants）。"""
        assert scope_module._registry_reachable("sqlite+aiosqlite://") is False
        assert scope_module._registry_reachable("sqlite+aiosqlite:///:memory:") is False

    async def test_tenant_registry_preferred_and_fallback(self) -> None:
        """租户注册库优先；异常回落 dev_tenants；本地 SQLite 无注册库直接回落。"""
        base = cast("Path", self.tmp_path)
        archive = base / "bms_archive.sqlite"
        archive.write_bytes(b"db")
        network = _fake_settings(
            platform_url="mysql+aiomysql://u@h/bms_platform",
            tenants_template="mysql+aiomysql://u@h/bms_platform_{tenant}",
            archive_url=sqlite_file_url(archive),
            dev_tenants=("fallback",),
        )
        with patch.object(
            scope_module,
            "tenant_refs",
            AsyncMock(
                return_value=ConcurrentStableList(
                    (TenantRef(code="x", db_basis="zeta"), TenantRef(code="y", db_basis="alpha"))
                )
            ),
        ):
            targets = await BackupScopeBuilder(network).resolve_db_targets()
        assert [t.db_key for t in targets] == [
            "platform_platform",
            "tenant_platform_alpha",
            "tenant_platform_zeta",
            "archive",
        ]
        with patch.object(scope_module, "tenant_refs", AsyncMock(side_effect=RuntimeError("registry down"))):
            fallback_targets = await BackupScopeBuilder(network).resolve_db_targets()
        assert [t.db_key for t in fallback_targets] == ["platform_platform", "tenant_platform_fallback", "archive"]

        # 本地 SQLite：注册库文件不存在不建空库，回落 dev_tenants
        platform = base / "bms_platform.sqlite"
        demo = base / "bms_platform_demo.sqlite"
        archive_sqlite = base / "archive.sqlite"
        for path in (platform, demo, archive_sqlite):
            path.write_bytes(b"db")
        local = _fake_settings(
            platform_template=sqlite_file_url(base / "bms_{service}.sqlite"),
            tenants_template=sqlite_file_url(base / "bms_platform_{tenant}.sqlite"),
            archive_url=sqlite_file_url(archive_sqlite),
            dev_tenants=("demo",),
        )
        local_targets = await BackupScopeBuilder(local).resolve_db_targets()
        assert [t.db_key for t in local_targets] == ["platform_platform", "tenant_platform_demo", "archive"]


class TestScopeObjectsAndRequest(PlatformUnitCase):
    """对象清单与请求组装。"""

    async def test_object_entries_exclude_backup_prefix_and_sorted(self) -> None:
        """对象清单排除 `bms:global:backups:` 自身前缀，按 key 升序返回条目与内容。"""
        storage = LocalObjectStorage(root=cast("Path", self.tmp_path) / "objects")
        await storage.put("b/2.txt", b"B")
        await storage.put("a/1.txt", b"A")
        await storage.put(f"{BACKUP_OBJECT_KEY_PREFIX}1/2.tar.gz", b"skip")
        settings = _fake_settings(storage_root=cast("Path", self.tmp_path) / "objects")
        builder = BackupScopeBuilder(settings, storage=storage)

        entries = await builder.resolve_object_entries()

        assert [entry.key for entry in entries] == ["a/1.txt", "b/2.txt"]
        assert [entry.data for entry in entries] == [b"A", b"B"]
        empty_builder = BackupScopeBuilder(
            settings, storage=LocalObjectStorage(root=cast("Path", self.tmp_path) / "empty")
        )
        assert list(await empty_builder.resolve_object_entries()) == []

    async def test_object_entries_resolve_storage_when_not_injected(self) -> None:
        """未注入存储时按 `[storage].provider` 经统一插件解析。"""
        storage = LocalObjectStorage(root=cast("Path", self.tmp_path) / "objects")
        await storage.put("x.txt", b"X")
        settings = _fake_settings(storage_provider="local", storage_root=cast("Path", self.tmp_path) / "objects")
        with patch.object(scope_module, "resolve_plugin", return_value=storage) as resolver:
            entries = await BackupScopeBuilder(settings).resolve_object_entries()
        assert [entry.key for entry in entries] == ["x.txt"]
        assert resolver.call_args.args[0] == "object_storage"

    async def test_build_request_db_minio_and_invalid_target(self) -> None:
        """`build_request` 按目标组装请求与 created_at；非法目标拒绝。"""
        base = cast("Path", self.tmp_path)
        platform = base / "bms_platform.sqlite"
        platform.write_bytes(b"db")
        archive = base / "archive.sqlite"
        archive.write_bytes(b"db")
        storage = LocalObjectStorage(root=base / "objects")
        await storage.put("a.txt", b"A")
        settings = _fake_settings(
            platform_url=sqlite_file_url(platform),
            archive_url=sqlite_file_url(archive),
            dev_tenants=("demo",),
        )
        builder = BackupScopeBuilder(settings, tenant_lister=lambda: _fixed_tenant_list([]), storage=storage)
        db_request = await builder.build_request(
            task_id=11, log_id=22, target=BACKUP_SCOPE_DB, trigger_source="manual", engine="local", now=_NOW
        )
        assert db_request.target == BACKUP_SCOPE_DB
        assert [t.db_key for t in db_request.db_targets] == ["platform_platform", "archive"]
        assert db_request.created_at == "2026-12-25T10:00:00Z"
        assert db_request.trigger_source == "manual" and db_request.engine == "local"
        minio_request = await builder.build_request(
            task_id=11, log_id=22, target=BACKUP_SCOPE_MINIO, trigger_source="schedule", engine="local", now=_NOW
        )
        assert [e.key for e in minio_request.object_entries] == ["a.txt"]
        assert minio_request.db_targets == []
        with pytest.raises(BackupInvalidTargetError, match="不支持的备份目标"):
            await builder.build_request(
                task_id=11, log_id=22, target="tape", trigger_source="manual", engine="local", now=_NOW
            )


async def _fixed_tenant_list(values: ConcurrentStableList[str]) -> ConcurrentStableFrozenList[str]:
    """异步租户清单回调替身。"""
    return ConcurrentStableFrozenList(values)

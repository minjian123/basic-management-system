"""备份执行器插件装配与契约（Kiwi 3650）。

覆盖：`PLUGIN_WIRINGS` 登记与 `[backup_executor]` 配置节；四工厂产出对应提供者与 options 解析
（工具路径 / 临时目录 / 超时非法值回落）；`ensure_job_plugins` 后按 provider 解析四提供者且契约版本一致；
缺省配置 provider 为 local。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from types import SimpleNamespace
from typing import cast

import pytest

from bms_core.backup import BACKUP_ENGINE_NAMES, BaseBackupExecutor
from bms_core.backup.dm8 import Dm8BackupExecutor
from bms_core.backup.dump import DEFAULT_DUMP_TIMEOUT_SECONDS
from bms_core.backup.local import LocalBackupExecutor
from bms_core.backup.mysql import MysqlBackupExecutor
from bms_core.backup.postgres import PostgresBackupExecutor
from bms_core.core.assembly import (
    PLUGIN_WIRINGS,
    Dm8BackupExecutorFactory,
    LocalBackupExecutorFactory,
    MysqlBackupExecutorFactory,
    PostgresBackupExecutorFactory,
)
from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.config import BackupExecutorSettings, Settings, get_settings
from bms_core.core.plugin import resolve_plugin
from bms_core.jobs.plugins import ensure_job_plugins
from bms_core.lock.base import BaseDistributedLock
from bms_platform.domains.backup.jobs import _resolve_lock
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3650)


def _fake_settings(**options: object) -> Settings:
    """构造含 `[backup_executor].options` 的最小配置替身。"""
    executor_settings = BackupExecutorSettings(provider="local", options=ConcurrentStableDict(options))
    return cast("Settings", SimpleNamespace(backup_executor=executor_settings))


class TestBackupExecutorPlugins(PlatformUnitCase):
    """插件接线、工厂与解析。"""

    def test_wiring_and_default_settings(self) -> None:
        """`PLUGIN_WIRINGS` 含 `backup_executor`，端口 / 配置分区 / state 槽位一致；缺省 provider=local。"""
        wiring = next(item for item in PLUGIN_WIRINGS if item.plugin_key == "backup_executor")
        assert wiring.port is BaseBackupExecutor
        assert wiring.settings_section == "backup_executor"
        assert wiring.state_attr == "backup_executor"
        assert get_settings().backup_executor.provider == "local"

    def test_factories_create_expected_providers(self) -> None:
        """四工厂产出对应提供者；options 覆盖工具路径 / 临时目录。"""
        local = LocalBackupExecutorFactory(_fake_settings()).create()
        assert isinstance(local, LocalBackupExecutor) and local.plugin_name == "local"

        mysql = MysqlBackupExecutorFactory(
            _fake_settings(mysqldump_bin=" /opt/mysql/bin/mysqldump ", dump_timeout_seconds="9")
        ).create()
        assert isinstance(mysql, MysqlBackupExecutor)
        assert mysql.binary == "/opt/mysql/bin/mysqldump"

        postgres = PostgresBackupExecutorFactory(_fake_settings(pg_dump_bin="", dump_timeout_seconds=True)).create()
        assert isinstance(postgres, PostgresBackupExecutor)
        assert postgres.binary == "pg_dump"

        dm8 = Dm8BackupExecutorFactory(
            _fake_settings(dexp_bin="/opt/dm/bin/dexp", workdir=" /tmp/dm-work ", dump_timeout_seconds="bad")
        ).create()
        assert isinstance(dm8, Dm8BackupExecutor)
        assert dm8.binary == "/opt/dm/bin/dexp"
        assert dm8.workdir == "/tmp/dm-work"

        invalid_int = MysqlBackupExecutorFactory(_fake_settings(dump_timeout_seconds=-5)).create()
        assert isinstance(invalid_int, MysqlBackupExecutor)
        default_dexp = Dm8BackupExecutorFactory(_fake_settings(workdir="   ")).create()
        assert isinstance(default_dexp, Dm8BackupExecutor) and default_dexp.workdir is None

    def test_ensure_job_plugins_resolves_all_providers(self) -> None:
        """`ensure_job_plugins` 后按 provider 解析四提供者（契约版本一致）。"""
        settings = get_settings()
        ensure_job_plugins(settings)
        for provider, expected_type in (
            ("local", LocalBackupExecutor),
            ("mysql", MysqlBackupExecutor),
            ("postgres", PostgresBackupExecutor),
            ("dm8", Dm8BackupExecutor),
        ):
            resolved = resolve_plugin("backup_executor", provider, expected_version=BaseBackupExecutor.contract_version)
            assert isinstance(resolved, expected_type)
            assert resolved.plugin_name == provider
        assert list(BACKUP_ENGINE_NAMES) == ["local", "mysql", "postgres", "dm8"]
        assert DEFAULT_DUMP_TIMEOUT_SECONDS == 1800

    def test_resolve_lock_real_dependency(self) -> None:
        """真实依赖装配的锁解析：按 `[distributed_lock].provider` 解析分布式锁。"""
        settings = get_settings()
        ensure_job_plugins(settings)
        assert isinstance(_resolve_lock(settings), BaseDistributedLock)

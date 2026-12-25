"""备份范围枚举与执行请求组装（05_02：平台服务链 + 归档库 / 对象存储）。

- 数据库范围：平台服务库 `platform_platform` + 平台服务租户库（租户注册库 `tenant_refs` 优先，
  不可用 / 本地 SQLite 开发无注册库时回落 `[tenant].dev_tenants`）+ 归档库 `archive`；
  连接串经 `[database]` 配置解析（**不含密码**），SQLite 目标只纳入实际存在的库文件；
- 对象范围（`target=minio`）：经统一对象存储能力域 `list_keys("")` 枚举并逐个 `get`，
  排除备份产物自身前缀 `bms:global:backups:` 防递归膨胀；
- 组装出的 `BackupRequest` 不携带口令 / 连接串，口令由执行器按 `credential_slot` 按需读取。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import cast

from sqlalchemy.engine import make_url

from bms_core.backup.base import (
    BACKUP_OBJECT_KEY_PREFIX,
    BACKUP_SCOPE_DB,
    BACKUP_SCOPE_MINIO,
    BackupDbTarget,
    BackupInvalidTargetError,
    BackupObjectEntry,
    BackupRequest,
)
from bms_core.core.concurrent import (
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.config import Settings
from bms_core.core.logging import get_logger
from bms_core.core.plugin import resolve_plugin
from bms_core.core.roots import BaseFrameworkObject
from bms_core.db.engine import EngineFactory
from bms_core.db.keys import ARCHIVE_DB_KEY, build_platform_db_key, build_tenant_db_key
from bms_core.db.tenant_source import TENANT_SERVICE_KEY
from bms_core.storage.base import BaseObjectStorage
from bms_core.tenant.registry import tenant_refs

__all__ = ["BackupScopeBuilder"]

_LOGGER = get_logger("bms")

_DIALECT_ENGINES: ConcurrentStableFrozenDict[str, str] = ConcurrentStableFrozenDict(
    {
        "sqlite": "sqlite",
        "mysql": "mysql",
        "postgresql": "postgres",
        "dm": "dm8",
        "dmxa": "dm8",
    }
)
"""数据库方言 → 执行器引擎归一。"""

_DEFAULT_PORTS: ConcurrentStableFrozenDict[str, int] = ConcurrentStableFrozenDict(
    {"mysql": 3306, "postgres": 5432, "dm8": 5236}
)
"""各引擎默认端口。"""

TenantLister = Callable[[], Awaitable[ConcurrentStableFrozenList[str]]]
"""租户库清单枚举回调（返回 `db_basis` 列表；测试可注入）。"""


class BackupScopeBuilder(BaseFrameworkObject):
    """备份范围枚举器（数据库平台服务链 + 归档库 / 对象存储清单）。"""

    def __init__(
        self,
        settings: Settings,
        *,
        service_key: str = "platform",
        tenant_lister: TenantLister | None = None,
        storage: BaseObjectStorage | None = None,
    ) -> None:
        """初始化。

        Args:
            settings: 应用配置（数据库 / 对象存储 / 租户开发回落清单）。
            service_key: 当前服务标识（决定平台服务库与租户库键的全限定服务段）。
            tenant_lister: 租户库清单枚举回调（None 用租户注册库 + dev 回落实现）。
            storage: 对象存储实现（None 按 `[storage].provider` 解析；测试可注入本地实现）。
        """
        self._settings = settings
        self._service_key = service_key
        self._tenant_lister = tenant_lister
        self._storage = storage
        self._engine_factory = EngineFactory(settings, allow_cross_service=True)

    async def build_request(
        self,
        *,
        task_id: int,
        log_id: int,
        target: str,
        trigger_source: str,
        engine: str,
        now: datetime,
    ) -> BackupRequest:
        """按目标类型组装不含凭据的备份请求。

        Args:
            task_id: 备份任务主键。
            log_id: 执行记录主键。
            target: 备份目标（`db` / `minio`）。
            trigger_source: 触发来源。
            engine: 当前执行器实现名。
            now: 当前时刻（UTC naive；写 manifest `created_at`）。

        Returns:
            BackupRequest: 备份执行请求。

        Raises:
            BackupInvalidTargetError: 目标非法 / 无可用数据库目标。
        """
        created_at = now.strftime("%Y-%m-%dT%H:%M:%SZ")
        if target == BACKUP_SCOPE_DB:
            db_targets = await self.resolve_db_targets()
            return BackupRequest(
                task_id=task_id,
                log_id=log_id,
                target=target,
                trigger_source=trigger_source,
                engine=engine,
                db_targets=db_targets,
                created_at=created_at,
            )
        if target == BACKUP_SCOPE_MINIO:
            object_entries = await self.resolve_object_entries()
            return BackupRequest(
                task_id=task_id,
                log_id=log_id,
                target=target,
                trigger_source=trigger_source,
                engine=engine,
                object_entries=object_entries,
                created_at=created_at,
            )
        raise BackupInvalidTargetError(f"不支持的备份目标：{target}")

    async def resolve_db_targets(self) -> ConcurrentStableFrozenList[BackupDbTarget]:
        """枚举数据库备份目标（平台库 → 租户库（库名基升序）→ 归档库；SQLite 仅纳入存在文件）。

        Returns:
            ConcurrentStableFrozenList[BackupDbTarget]: 数据库目标清单（不含口令）。

        Raises:
            BackupInvalidTargetError: 无可用目标 / 方言不支持 / 连接信息非法。
        """
        targets: ConcurrentStableList[BackupDbTarget] = ConcurrentStableList()
        platform_target = self._target_for(
            build_platform_db_key(self._service_key), kind="platform", credential_slot="platform"
        )
        if platform_target is not None:
            targets.add(platform_target)
        for tenant_code in await self._tenant_codes():
            tenant_target = self._target_for(
                build_tenant_db_key(tenant_code, service=self._service_key),
                kind="tenant",
                credential_slot="tenants",
            )
            if tenant_target is not None:
                targets.add(tenant_target)
        archive_target = self._target_for(ARCHIVE_DB_KEY, kind="archive", credential_slot="archive")
        if archive_target is not None:
            targets.add(archive_target)
        if not targets:
            raise BackupInvalidTargetError("没有可备份的数据库目标")
        return ConcurrentStableFrozenList(targets)

    async def resolve_object_entries(self) -> ConcurrentStableFrozenList[BackupObjectEntry]:
        """枚举对象存储对象并读取内容（排除备份产物自身前缀）。

        Returns:
            ConcurrentStableFrozenList[BackupObjectEntry]: 对象条目清单（按 key 升序）。
        """
        storage = self._storage
        if storage is None:
            storage = cast(
                "BaseObjectStorage",
                resolve_plugin(
                    "object_storage",
                    self._settings.storage.provider,
                    expected_version=BaseObjectStorage.contract_version,
                ),
            )
        keys = await storage.list_keys("")
        entries: ConcurrentStableList[BackupObjectEntry] = ConcurrentStableList()
        for key in keys:
            if key.startswith(BACKUP_OBJECT_KEY_PREFIX):
                continue
            data = await storage.get(key)
            entries.add(BackupObjectEntry(key=key, data=data))
        return ConcurrentStableFrozenList(entries)

    async def _tenant_codes(self) -> ConcurrentStableFrozenList[str]:
        """取租户库名基清单（租户注册库优先；不可用 / 本地 SQLite 无库时回落 `[tenant].dev_tenants`）。

        Returns:
            ConcurrentStableFrozenList[str]: 去重升序的库名基清单。
        """
        if self._tenant_lister is not None:
            return _sorted_unique(await self._tenant_lister())
        try:
            registry_url = self._engine_factory.resolved_url(build_platform_db_key(TENANT_SERVICE_KEY))
            if not _registry_reachable(registry_url):
                raise FileNotFoundError("租户注册库不存在")
            refs = await tenant_refs(registry_url)
            return _sorted_unique(ConcurrentStableList(ref.db_basis for ref in refs))
        except Exception as exc:
            _LOGGER.warning("backup_scope_tenant_fallback", error_type=type(exc).__name__)
            return _sorted_unique(ConcurrentStableList(self._settings.tenant.dev_tenants))

    def _target_for(self, db_key: str, *, kind: str, credential_slot: str) -> BackupDbTarget | None:
        """按数据源键组装单个数据库目标（SQLite 文件不存在返回 None）。

        Args:
            db_key: 数据源键（全限定平台 / 租户键或归档键）。
            kind: 库类别（`platform` / `tenant` / `archive`）。
            credential_slot: 口令槽位（`platform` / `tenants` / `archive`）。

        Returns:
            BackupDbTarget | None: 数据库目标；SQLite 不存在时 None。

        Raises:
            BackupInvalidTargetError: 连接信息非法 / 方言不支持 / 库名缺失。
        """
        try:
            url = self._engine_factory.resolve_url(db_key)
            parsed = make_url(url)
        except Exception as exc:
            raise BackupInvalidTargetError("数据库连接信息非法") from exc
        dialect = parsed.get_backend_name()
        engine = _DIALECT_ENGINES.get(dialect)
        if engine is None:
            raise BackupInvalidTargetError(f"不支持的数据库方言：{dialect}")
        if engine == "sqlite":
            path = parsed.database or ""
            if not path or path == ":memory:" or not Path(path).is_file():
                return None
            return BackupDbTarget(
                db_key=db_key,
                kind=kind,
                engine=engine,
                database=path,
                credential_slot=credential_slot,
            )
        database = parsed.database or ""
        if not database:
            raise BackupInvalidTargetError("数据库名缺失")
        return BackupDbTarget(
            db_key=db_key,
            kind=kind,
            engine=engine,
            database=database,
            host=parsed.host or "localhost",
            port=parsed.port or _DEFAULT_PORTS.get(engine, 0),
            username=parsed.username or "",
            credential_slot=credential_slot,
        )


def _sorted_unique(
    values: ConcurrentStableList[str] | ConcurrentStableFrozenList[str],
) -> ConcurrentStableFrozenList[str]:
    """去重并升序排列字符串序列。

    Args:
        values: 字符串序列。

    Returns:
        ConcurrentStableFrozenList[str]: 去重升序结果。
    """
    unique: ConcurrentStableSet[str] = ConcurrentStableSet()
    for item in values:
        unique.add(str(item))
    return ConcurrentStableFrozenList(sorted(unique))


def _registry_reachable(registry_url: str) -> bool:
    """判断租户注册库是否可尝试查询（SQLite 文件不存在时不建空库直接回落）。

    Args:
        registry_url: 租户注册库连接串。

    Returns:
        bool: 可尝试查询 True。
    """
    try:
        parsed = make_url(registry_url)
    except Exception:  # pragma: no cover - 连接串已由配置校验
        return False
    if parsed.get_backend_name() != "sqlite":
        return True
    database = parsed.database or ""
    if not database or database == ":memory:":
        return False
    return Path(database).is_file()

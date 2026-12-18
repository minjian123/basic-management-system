# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportIndexIssue=false, reportAssignmentType=false, reportAttributeAccessIssue=false, reportArgumentType=false
# 理由：测试支撑通道读取 / 归一化 JSON 与插入序集合、复用准备集私有播种助手；类型面不强约束动态 JSON。
"""全局测试初始化通道：生产同构测试库拓扑（15_07 详细设计 §3.5 / §4.1）。

入口：`prepare_system_databases(run_id, *, wait_only=False, force=False) -> SystemInitResult`。

- 按启用服务目录 × 固定测试租户（平台租户 + `demo` / `acme`）派生目标库并逐服务建表：
  全部服务共用单一平台库 `bms_test_platform`、每个租户一个所有服务共用的租户库
  `bms_test_tenant_{tenant}`、归档库 `bms_test_archive`；
- 库不存在则创建；建表复用 `apply_unit_schema`（与启动期 / ops 同源）；播种复用基座种子入口；
- 版本戳不一致时报错并给出显式重建命令（`ops.test_db drop/create --scope system`），不自动清库；
- pytest 进程与 worker 永不删库。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from sqlalchemy import inspect, select
from sqlalchemy.pool import NullPool

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.db.admin import create_database, resolve_target
from bms_core.db.bootstrap import apply_unit_schema, default_schema_of
from bms_core.db.sqlite import create_async_engine
from bms_core.db.sync import create_sync_engine, is_sync_only_url
from bms_core.models.ownership import SysTableOwnership
from bms_core.models.platform.user import SysUser
from bms_core.tenant.seed.module import seed_modules_entry
from bms_core.tenant.seed.tenant import seed_tenants_entry
from bms_core.testing.shared_db import (
    align_seed_tenant_ids,
    open_shared_session,
    seed_table_ownership,
)
from ops.test_db import (
    SYSTEM_DB_PREFIX,
    SYSTEM_PLATFORM_DATABASE,
    SYSTEM_TENANTS,
    system_database_names,
    system_tenant_database_name,
    system_url_for,
)
from tests_support.auth import TEST_SUBJECT
from tests_support.system_manifest import repo_root, runtime_dir

__all__ = (
    "SYSTEM_TENANT_CODES",
    "SystemInitError",
    "SystemInitResult",
    "database_url",
    "expected_databases",
    "init_marker_path",
    "prepare_system_databases",
    "prepare_system_databases_async",
    "system_version",
)

SYSTEM_TENANT_CODES: ConcurrentStableList[str] = ConcurrentStableList(SYSTEM_TENANTS)
"""固定测试租户集合（平台租户 + 业务测试租户）。"""

_INIT_VERSION_FILE = "init.json"
_REBUILD_HINT = (
    "python -m ops.test_db drop --engine postgres --scope system --execute && "
    "python -m ops.test_db create --engine postgres --scope system --execute"
)
_LOCK_NAME = ".system_init.lock"
_LOCK_STALE_SECONDS = 300.0
_WAIT_TIMEOUT_SECONDS = 600.0


class SystemInitError(RuntimeError):
    """初始化失败（数据库不可达 / 版本戳不符 / 建库建表播种失败）。"""


@dataclass(frozen=True)
class SystemInitResult:
    """初始化结果摘要（不含凭据）。"""

    run_id: str
    version: str
    services: ConcurrentStableList[str]
    tenants: ConcurrentStableList[str]
    databases: ConcurrentStableList[str]
    created_databases: ConcurrentStableList[str] = field(default_factory=ConcurrentStableList)
    initialized: bool = False

    def to_dict(self) -> ConcurrentStableDict[str, object]:
        return ConcurrentStableDict(
            {
                "run_id": self.run_id,
                "version": self.version,
                "services": self.services,
                "tenants": self.tenants,
                "databases": self.databases,
                "created_databases": self.created_databases,
                "initialized": self.initialized,
            }
        )


def init_marker_path() -> Path:
    """版本戳 / 初始化摘要文件路径。"""
    return runtime_dir() / _INIT_VERSION_FILE


def _base_test_url() -> str:
    """基础测试连接串（环境变量优先，本机 `deploy/.env` 兜底）。

    Raises:
        SystemInitError: 未配置测试连接串。
    """
    raw = os.environ.get("BMS_TEST_DB_URL", "").strip()
    if raw:
        return raw
    env = _deploy_env_values()
    host = env.get("MJBK_IP", "").strip() or os.environ.get("MJBK_IP", "").strip()
    password = env.get("POSTGRES_TEST_PASSWORD", "").strip()
    if host and password:
        from urllib.parse import quote

        port = env.get("POSTGRES_TEST_PORT", "").strip() or "5432"
        return f"postgresql+psycopg://bms_test:{quote(password, safe='')}@{host}:{port}/bms_test_platform"
    raise SystemInitError(
        "缺少测试 PostgreSQL 连接串：请设置 BMS_TEST_DB_URL（或在 deploy/.env 配 MJBK_IP / POSTGRES_TEST_PASSWORD）"
    )


def _deploy_env_values() -> dict[str, str]:
    """读取仓库根 `deploy/.env`（缺失返回空表；不输出值）。

    Returns:
        dict[str, str]: 键值映射。
    """
    path = repo_root() / "deploy" / ".env"
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def expected_databases() -> ConcurrentStableList[ConcurrentStableDict[str, str]]:
    """派生目标库清单（经 `ops.test_db.system_database_names` 单一来源）。"""
    return system_database_names()


def database_url(kind: str, tenant: str = "demo") -> str:
    """按生产拓扑取某类库连接串（测试 worker 造数 / 断言的唯一库定位入口）。

    生产库口径：全部服务共用一个平台库；每个租户一个租户库（该租户下全部服务共用）；
    归档库独立。库不按服务维度拆分，服务中间层无需声明库归属服务键。

    Args:
        kind: `platform` / `tenant` / `archive`。
        tenant: 租户编码（仅 tenant 库使用；缺省演示租户 demo）。

    Raises:
        SystemInitError: 未登记的库类别。
    """
    from bms_core.db.keys import archive_database_name
    from ops.test_db import SYSTEM_DB_PREFIX

    if kind == "platform":
        name = SYSTEM_PLATFORM_DATABASE
    elif kind == "tenant":
        name = system_tenant_database_name(tenant)
    elif kind == "archive":
        name = archive_database_name(prefix=SYSTEM_DB_PREFIX)
    else:
        raise SystemInitError(f"未登记的库类别：{kind!r}（可用：platform / tenant / archive）")
    return system_url_for(_base_test_url(), name)


def _hash_files(root: Path, files: list[Path]) -> str:
    """按「相对仓根 POSIX 路径 + 文件内容」计算摘要（跨挂载路径 / 容器 / OS 稳定）。"""
    digest = hashlib.sha256()
    for path in sorted(files):
        digest.update(path.relative_to(root).as_posix().encode("utf-8"))
        digest.update(path.read_bytes())
    return digest.hexdigest()


def system_version() -> str:
    """当前代码源摘要（结构 / 种子 / 模型变化即变，用于版本戳）。"""
    root = repo_root()
    files: list[Path] = []
    for rel in (
        "backend/tests_support/shared_db.py",
        "backend/tests_support/system_init.py",
        "backend/tests_support/form_design_changes.py",
        "backend/tests_support/widget_model.py",
        "backend/libs/bms_core/src/bms_core/testing/shared_db.py",
        "backend/libs/bms_core/src/bms_core/db/migration.py",
        "deploy/boundaries/domain_layout.json",
    ):
        candidate = root / rel
        if candidate.is_file():
            files.append(candidate)
    initdata = root / "deploy" / "initdata"
    if initdata.is_dir():
        files.extend(path for path in initdata.rglob("*") if path.is_file())
    for pattern in (
        "backend/libs/bms_core/src/bms_core/models/**/*.py",
        "backend/services/*/src/*/domains/**/models/**/*.py",
        "backend/services/*/src/*/models/**/*.py",
    ):
        files.extend(path for path in root.glob(pattern) if path.is_file() and "__pycache__" not in path.parts)
    return _hash_files(root, sorted(set(files)))


def _read_marker() -> ConcurrentStableDict[str, object] | None:
    marker = init_marker_path()
    if not marker.is_file():
        return None
    try:
        raw = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemInitError(f"初始化版本戳不可读或已损坏：{marker}（{exc}）；请显式重建：{_REBUILD_HINT}") from exc
    if not isinstance(raw, dict):
        raise SystemInitError(f"初始化版本戳格式非法：{marker}；请显式重建：{_REBUILD_HINT}")
    return ConcurrentStableDict(raw)


def _json_ready(value: object) -> object:
    """把插入序集合递归转为可 JSON 序列化结构（`ConcurrentStable*` 不继承内置 list/dict）。"""
    if hasattr(value, "items") and callable(value.items):
        return {str(key): _json_ready(item) for key, item in value.items()}  # type: ignore[union-attr]
    if isinstance(value, (str, bytes)):
        return value
    if hasattr(value, "__iter__"):
        return [_json_ready(item) for item in value]  # type: ignore[union-attr]
    return value


def _write_marker(result: SystemInitResult) -> None:
    marker = init_marker_path()
    marker.parent.mkdir(parents=True, exist_ok=True)
    temp = marker.with_name(f".{marker.name}.{os.getpid()}.tmp")
    payload = _json_ready(result.to_dict())
    payload["created_at"] = datetime.now(UTC).isoformat()
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, marker)


def _result_from_marker(raw: ConcurrentStableDict[str, object], *, run_id: str) -> SystemInitResult:
    return SystemInitResult(
        run_id=run_id,
        version=str(raw.get("version", "")),
        services=ConcurrentStableList(raw.get("services", [])),
        tenants=ConcurrentStableList(raw.get("tenants", [])),
        databases=ConcurrentStableList(raw.get("databases", [])),
        created_databases=ConcurrentStableList(),
        initialized=False,
    )


def _acquire_lock() -> Path:
    lock = runtime_dir() / _LOCK_NAME
    deadline = time.time() + _WAIT_TIMEOUT_SECONDS
    while True:
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            os.write(fd, str(os.getpid()).encode())
            os.close(fd)
            return lock
        except FileExistsError:
            try:
                age = time.time() - lock.stat().st_mtime
            except OSError:
                continue
            if age > _LOCK_STALE_SECONDS:
                lock.unlink(missing_ok=True)
                continue
            if time.time() > deadline:
                raise SystemInitError(f"等待初始化锁超时：{lock}；请结束占用进程或删除残留锁后重跑") from None
            time.sleep(0.2)


def _release_lock(lock: Path) -> None:
    lock.unlink(missing_ok=True)


async def _database_tables(url: str) -> ConcurrentStableList[str] | None:
    """探测库中已有表名；库不存在返回 None，服务器不可达抛 `SystemInitError`。"""
    if is_sync_only_url(url):
        schema = default_schema_of(url)

        def _probe() -> list[str]:
            engine = create_sync_engine(url, poolclass=NullPool)
            try:
                with engine.connect() as connection:
                    return inspect(connection).get_table_names(schema=schema or None)
            finally:
                engine.dispose()

        try:
            return ConcurrentStableList(await asyncio.to_thread(_probe))
        except Exception as exc:
            message = str(exc).lower()
            if any(token in message for token in ("does not exist", "不存在", "unknown database", "无效的模式名")):
                return None
            raise SystemInitError(f"测试库不可达或目标库无法访问：{type(exc).__name__}: {exc}") from exc
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as connection:
            names = await connection.run_sync(lambda conn: inspect(conn).get_table_names())
            return ConcurrentStableList(names)
    except Exception as exc:
        message = str(exc).lower()
        if "does not exist" in message or "不存在" in message or "unknown database" in message:
            return None
        raise SystemInitError(f"测试库不可达或目标库无法访问：{type(exc).__name__}: {exc}") from exc
    finally:
        await engine.dispose()


async def _seed_audit_shards_async(url: str) -> None:
    """初始化期预建审计分片物理表与台账行（当月 + 次月；与准备集同源，异步版）。"""
    from datetime import UTC, datetime

    from sqlalchemy import MetaData

    from bms_core.audit.shards import LOGIC_TABLES, build_shard_table, month_key, month_shift, shard_table_name
    from bms_core.db.bootstrap import apply_metadata_schema
    from bms_core.models.platform.log import SHARD_STATUS_ACTIVE, SysAuditShard

    current = month_key(datetime.now(UTC).replace(tzinfo=None))
    months = (current, month_shift(current, 1))
    metadata = MetaData()
    for log_type in LOGIC_TABLES:
        for month in months:
            build_shard_table(log_type, shard_table_name(log_type, month)).to_metadata(metadata)
    await asyncio.to_thread(apply_metadata_schema, url, metadata, target="test_audit_shards")
    async with open_shared_session(url) as session:
        statement = select(SysAuditShard).where(SysAuditShard.deleted_at.is_(None))
        existing = {(row.log_type, row.shard_month) for row in (await session.execute(statement)).scalars()}
        for log_type in LOGIC_TABLES:
            for month in months:
                if (log_type, month) in existing:
                    continue
                session.add(
                    SysAuditShard(
                        log_type=log_type,
                        shard_month=month,
                        physical_table=shard_table_name(log_type, month),
                        status=SHARD_STATUS_ACTIVE,
                    )
                )
        await session.commit()


async def _seed_local_declarations_async(url: str) -> None:
    """初始化期把本仓自持声明一次性注册进平台库（单进程执行，幂等）。"""
    from bms_platform.domains.platform_registry.services.declaration_bootstrap import (
        local_declaration_payloads,
    )
    from bms_platform.domains.platform_registry.services.declaration_registry import (
        DeclarationRegistryService,
    )

    async with open_shared_session(url) as session:
        service = DeclarationRegistryService(session)
        for payload in local_declaration_payloads("platform"):
            await service.register(payload)
        await session.commit()


async def _seed_platform_platform_db(url: str) -> None:
    """平台服务库播种：服务目录 / 表归属登记 / 声明 / 审计分片（复用准备集单源）。"""
    async with open_shared_session(url) as session:
        await seed_modules_entry(session, ConcurrentStableDict())
        await session.commit()
    await seed_table_ownership(url)
    await _seed_audit_shards_async(url)
    await _seed_local_declarations_async(url)


async def _seed_tenant_platform_db(url: str) -> None:
    """platform 服务租户库播种：系统参数 / 语言包 / 测试主体 / 结构变更补列（幂等）。"""
    from bms_core.config.seed import seed_configs
    from bms_core.i18n.seed import seed_i18n_in_session

    async with open_shared_session(url) as session:
        await seed_configs(session)
    async with open_shared_session(url) as session:
        await seed_i18n_in_session(session)
        await session.commit()
    async with open_shared_session(url) as session:
        existing = (
            await session.execute(select(SysUser.id).where(SysUser.id == int(TEST_SUBJECT)))
        ).scalar_one_or_none()
        if existing is None:
            session.add(
                SysUser(
                    id=int(TEST_SUBJECT),
                    username=TEST_SUBJECT,
                    name="测试主体",
                    password_hash="x",
                    status="enabled",
                )
            )
            await session.commit()
    from tests_support.form_design_changes import apply_changes
    from tests_support.shared_db import _ensure_ext_probe_table

    await asyncio.to_thread(_ensure_ext_probe_table, url)
    await apply_changes(url)


async def _seed_tenant_service_db(url: str) -> None:
    """tenant 服务平台库播种：演示租户注册行、固定主键对齐与平台租户受控引导。"""
    async with open_shared_session(url) as session:
        await seed_tenants_entry(session, ConcurrentStableDict())
        await session.commit()
    await align_seed_tenant_ids(url)
    await _bootstrap_platform_tenant(url)


async def _sync_provision_platform_tenant(
    *,
    db_basis: str,
    initial_password: str = "",
    admin_username: str = "admin",
    admin_name: str = "系统管理员",
    platform: bool = False,
) -> None:
    """仅同步方言（达梦）下库侧播种的测试初始化替代实现（绕过生产 URL 异步引擎入口）。

    达梦无异步驱动，生产 `provision_infrastructure` 内部经 `create_async_engine` 直连的种子入口
    无法运行；本通道在表结构已由 `_initialize_targets` 建好（且 configs 已由
    `_seed_tenant_platform_db` 播种）的基础上，用 `open_shared_session`（同步门面）+ 生产同源
    会话级种子助手幂等补种默认管理员 / 平台 RBAC / IdP 占位，并由 `ensure_platform_tenant_row`
    继续完成注册行与基础模块引导（PG / MySQL 仍走生产 `provision_infrastructure` 原路径）。
    """
    del initial_password, platform
    from bms_core.config.seed import seed_configs
    from bms_core.core.config import get_settings
    from bms_core.db.engine import EngineFactory
    from bms_core.db.keys import build_platform_db_key, build_tenant_db_key
    from bms_core.models.platform.menu_form import SysForm, SysMenu
    from bms_core.models.platform.permission_meta import SysAction, SysBusiness, SysPermission
    from bms_core.models.platform.role import PERM_TYPE_FORM, PERM_TYPE_MENU, PERM_TYPE_PERMISSION
    from bms_core.tenant.seed.platform import (
        PLATFORM_ADMIN_ROLE_CODE,
        PLATFORM_BUSINESS_CODES,
        PLATFORM_OPS_PERMISSION_CODES,
        PLATFORM_OPS_ROLE_CODE,
        PLATFORM_TENANT_MENU_PATH,
        ROLE_TYPE_CUSTOM,
        ROLE_TYPE_PLATFORM_ADMIN,
        PlatformSeedOutcome,
        _ensure_assignment,
        _ensure_grant,
        _ensure_role,
    )
    from bms_core.tenant.seed.sso import placeholder_idp_config, upsert_identity_provider
    from bms_core.tenant.seed.user import _generate_password, _hash_password

    factory = EngineFactory(get_settings(), allow_cross_service=True)
    tenant_url = factory.resolved_url(build_tenant_db_key(db_basis, service="platform"))
    platform_url = factory.resolved_url(build_platform_db_key("platform"))

    async with open_shared_session(tenant_url) as session:
        await seed_configs(session)
        await session.commit()
    async with open_shared_session(tenant_url) as session:
        existing_user = (
            (
                await session.execute(
                    select(SysUser).where(SysUser.username == admin_username, SysUser.deleted_at.is_(None))
                )
            )
            .scalars()
            .first()
        )
        if existing_user is None:
            now = datetime.now(UTC).replace(tzinfo=None)
            session.add(
                SysUser(
                    username=admin_username,
                    password_hash=_hash_password(_generate_password()),
                    name=admin_name,
                    status="enabled",
                    failed_count=0,
                    locked_until=None,
                    pwd_changed_at=now,
                    pwd_reset_required=False,
                )
            )
            await session.commit()

    async with open_shared_session(platform_url) as session:
        businesses = {
            row.code: row
            for row in (
                await session.execute(
                    select(SysBusiness).where(
                        SysBusiness.code.in_(PLATFORM_BUSINESS_CODES), SysBusiness.deleted_at.is_(None)
                    )
                )
            )
            .scalars()
            .all()
        }
        actions = {
            row.id: row.code
            for row in (await session.execute(select(SysAction).where(SysAction.deleted_at.is_(None)))).scalars().all()
        }
        permission_rows = await session.execute(
            select(SysPermission).where(
                SysPermission.business_id.in_([item.id for item in businesses.values()]),
                SysPermission.deleted_at.is_(None),
            )
        )
        permissions: dict[str, int] = {}
        for row in permission_rows.scalars().all():
            business = next((item for item in businesses.values() if item.id == row.business_id), None)
            action = actions.get(row.action_id)
            if business is not None and action is not None:
                permissions[f"{business.code}:{action}"] = int(row.id)
        menu_paths = ("/platform", PLATFORM_TENANT_MENU_PATH)
        menus = [
            int(row.id)
            for row in (
                await session.execute(select(SysMenu).where(SysMenu.path.in_(menu_paths), SysMenu.deleted_at.is_(None)))
            )
            .scalars()
            .all()
        ]
        business_tenant = (
            await session.execute(
                select(SysBusiness).where(SysBusiness.code == "tenant", SysBusiness.deleted_at.is_(None))
            )
        ).scalar_one_or_none()
        forms = (
            [
                int(row.id)
                for row in (
                    await session.execute(
                        select(SysForm).where(
                            SysForm.business_id == int(business_tenant.id), SysForm.deleted_at.is_(None)
                        )
                    )
                )
                .scalars()
                .all()
            ]
            if business_tenant is not None
            else []
        )

    outcome = PlatformSeedOutcome()
    async with open_shared_session(tenant_url) as session:
        admin_role = await _ensure_role(
            session,
            code=PLATFORM_ADMIN_ROLE_CODE,
            name="平台超级管理员",
            role_type=ROLE_TYPE_PLATFORM_ADMIN,
            outcome=outcome,
        )
        ops_role = await _ensure_role(
            session,
            code=PLATFORM_OPS_ROLE_CODE,
            name="平台运维员",
            role_type=ROLE_TYPE_CUSTOM,
            outcome=outcome,
        )
        for permission_id in permissions.values():
            await _ensure_grant(
                session, role_id=admin_role, perm_type=PERM_TYPE_PERMISSION, target_id=permission_id, outcome=outcome
            )
        for code in PLATFORM_OPS_PERMISSION_CODES:
            permission_id = permissions.get(code)
            if permission_id is None:
                continue
            await _ensure_grant(
                session, role_id=ops_role, perm_type=PERM_TYPE_PERMISSION, target_id=permission_id, outcome=outcome
            )
        for menu_id in menus:
            await _ensure_grant(session, role_id=ops_role, perm_type=PERM_TYPE_MENU, target_id=menu_id, outcome=outcome)
        for form_id in forms:
            await _ensure_grant(session, role_id=ops_role, perm_type=PERM_TYPE_FORM, target_id=form_id, outcome=outcome)
        if admin_username:
            user = (
                await session.execute(
                    select(SysUser).where(SysUser.username == admin_username, SysUser.deleted_at.is_(None))
                )
            ).scalar_one_or_none()
            if user is not None:
                await _ensure_assignment(session, role_id=admin_role, user_id=int(user.id), outcome=outcome)
        await session.commit()

    async with open_shared_session(tenant_url) as session:
        await upsert_identity_provider(
            session,
            idp_key="keycloak",
            name="Keycloak",
            idp_type="oidc",
            config=placeholder_idp_config(),
            status="disabled",
            sort=10,
        )
        await session.commit()


async def _bootstrap_platform_tenant(platform_url: str) -> None:
    """受控引导平台租户注册行与基础模块（与生产 `ops.bootstrap_platform` 同源）。

    说明：`ensure_platform_tenant_row` 内部经 `get_settings()` 解析库连接串，故本阶段临时注入
    测试库环境变量并清空配置缓存，确保引导落到测试拓扑（单一平台库 / 每租户库），结束后原样恢复；
    平台目录快照从本机平台库 `sys_module` 读取后经本地目录页客户端提供（初始化期服务尚未启动）。
    """
    from bms_core.core.config import get_settings
    from bms_core.models.platform.catalog import SysModule
    from bms_core.models.tenant.tenant import TENANT_STATUS_ACTIVE
    from bms_core.outbox.null import NullOutboxStore
    from bms_core.servicecall.base import BaseServiceClient, ServiceRequest, ServiceResponse
    from bms_core.services.module_registry import tenant_base_module_keys
    from bms_tenant.domains.tenant.repositories.tenant_registry import TenantRegistryRepository
    from bms_tenant.domains.tenant.services.platform_tenant import ensure_platform_tenant_row
    from bms_tenant.domains.tenant.services.tenant_admin import TenantAdminService
    from bms_tenant.domains.tenant.services.tenant_module import ModuleCatalog, TenantModuleService
    from bms_tenant.domains.tenant.services.tenant_quota import TenantQuotaService

    class _LocalCatalogClient(BaseServiceClient):
        """本地目录页客户端：初始化期无服务进程，直接返回本机平台库模块快照。"""

        plugin_name = "local_catalog"

        def __init__(self, rows: ConcurrentStableList[ConcurrentStableDict[str, object]]) -> None:
            self._rows = rows

        async def call(self, request: ServiceRequest) -> ServiceResponse:
            """返回模块目录快照响应（形态同平台 `/api/v1/modules/snapshot`）。"""
            del request
            rows = [dict(item) for item in self._rows]
            payload = {"code": 0, "message": "ok", "data": rows}
            return ServiceResponse(status_code=200, content=json.dumps(payload, ensure_ascii=False).encode("utf-8"))

    base = _base_test_url()
    overrides = ConcurrentStableDict(
        {
            "BMS_DATABASE__NAME_PREFIX": SYSTEM_DB_PREFIX,
            "BMS_DATABASE__PLATFORM__URL_TEMPLATE": system_url_for(base, SYSTEM_PLATFORM_DATABASE),
            "BMS_DATABASE__TENANTS__URL_TEMPLATE": system_url_for(base, f"{SYSTEM_DB_PREFIX}_tenant_{{tenant}}"),
            "BMS_DATABASE__ARCHIVE__URL": system_url_for(base, f"{SYSTEM_DB_PREFIX}_archive"),
        }
    )
    previous: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    for key in overrides:
        existing = os.environ.get(key)
        if existing is not None:
            previous.set(key, existing)
        os.environ[key] = overrides[key]
    get_settings.cache_clear()
    restore_provision: Any = None
    if is_sync_only_url(platform_url):
        from bms_tenant.domains.tenant.services import platform_tenant as platform_tenant_service

        restore_provision = (platform_tenant_service, platform_tenant_service.provision_infrastructure)
        platform_tenant_service.provision_infrastructure = cast("Any", _sync_provision_platform_tenant)
    try:
        settings = get_settings()
        async with open_shared_session(platform_url) as session:
            base_keys = set(tenant_base_module_keys())
            statement = select(SysModule).where(SysModule.deleted_at.is_(None))
            module_rows = (await session.execute(statement)).scalars().all()
            catalog_rows = ConcurrentStableList(
                ConcurrentStableDict(
                    {
                        "module_key": row.module_key,
                        "name": row.name,
                        "table_prefix": row.table_prefix,
                        "errcode_segment": row.errcode_segment,
                        "service_group": row.service_group,
                        "status": row.status,
                        "tenant_base": row.module_key in base_keys,
                    }
                )
                for row in module_rows
            )
            modules = TenantModuleService(
                session=session,
                catalog=ModuleCatalog(client=_LocalCatalogClient(catalog_rows), cache=None),
            )
            admin = TenantAdminService(
                session=session,
                modules=modules,
                quotas=TenantQuotaService(session, settings),
                outbox=NullOutboxStore(),
            )
            await ensure_platform_tenant_row(
                session=session,
                settings=settings,
                modules=modules,
                admin=admin,
                outbox=NullOutboxStore(),
            )
            row = await TenantRegistryRepository(session).by_code(settings.platform_tenant.code.strip().lower())
            if row is None or row.status != TENANT_STATUS_ACTIVE:
                raise SystemInitError("平台租户受控引导未完成：注册行缺失或未启用")
    finally:
        if restore_provision is not None:
            restore_module, restore_fn = cast("tuple[Any, Any]", restore_provision)
            restore_module.provision_infrastructure = restore_fn
        for key in overrides:
            previous_value = previous.get(key)
            if previous_value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = previous_value
        get_settings.cache_clear()


async def _seed_table_ownership_count(url: str) -> None:
    """表归属登记存在性校验（仅诊断用，不修改库）。"""
    async with open_shared_session(url) as session:
        row = (await session.execute(select(SysTableOwnership.table_name).limit(1))).scalar_one_or_none()
        if row is None:
            raise SystemInitError(f"平台服务库表归属登记缺失：{url}")


async def _initialize_targets(
    rows: ConcurrentStableList[ConcurrentStableDict[str, str]],
    base_url: str,
    *,
    force: bool,
) -> ConcurrentStableList[str]:
    created: ConcurrentStableList[str] = ConcurrentStableList()
    created_targets: ConcurrentStableSet[str] = ConcurrentStableSet()
    platform_platform_url = ""
    platform_tenant_urls: ConcurrentStableList[str] = ConcurrentStableList()
    tenant_service_platform_url = ""
    for row in rows:
        database = row["database"]
        url = system_url_for(base_url, database)
        service = row["service"]
        datasource = row["datasource"]
        try:
            if database not in created_targets:
                target = resolve_target(url)
                if await create_database(target):
                    created.add(database)
                created_targets.add(database)
            outcome = await apply_unit_schema(
                service if datasource != "archive" else "platform",
                datasource,
                url,
                target=f"{datasource}:{service}:{row['tenant'] or '-'}",
            )
            if outcome.total == 0 and datasource == "archive":
                from tests_support.shared_db import prepare_archive_async

                await prepare_archive_async(url)
        except SystemInitError:
            raise
        except Exception as exc:
            raise SystemInitError(f"初始化失败：目标库 {database}（{datasource}）{type(exc).__name__}: {exc}") from exc
        if datasource == "platform" and service == "platform":
            platform_platform_url = url
        if datasource == "tenant" and service == "platform" and url not in platform_tenant_urls:
            platform_tenant_urls.add(url)
        if datasource == "platform" and service == "tenant":
            tenant_service_platform_url = url

    try:
        if platform_platform_url:
            await _seed_platform_platform_db(platform_platform_url)
            await _seed_table_ownership_count(platform_platform_url)
        for url in platform_tenant_urls:
            await _seed_tenant_platform_db(url)
        if tenant_service_platform_url:
            await _seed_tenant_service_db(tenant_service_platform_url)
    except SystemInitError:
        raise
    except Exception as exc:
        raise SystemInitError(f"初始化播种失败：{type(exc).__name__}: {exc}") from exc
    return created


async def prepare_system_databases_async(
    run_id: str, *, wait_only: bool = False, force: bool = False
) -> SystemInitResult:
    """初始化通道的异步实现（测试 / 宿主按需调用）。"""
    version = system_version()
    rows = expected_databases()
    services = ConcurrentStableList(dict.fromkeys(row["service"] for row in rows))
    databases = ConcurrentStableList(dict.fromkeys(row["database"] for row in rows))
    base_url = _base_test_url()

    if wait_only:
        deadline = time.time() + _WAIT_TIMEOUT_SECONDS
        while True:
            marker = _read_marker()
            if marker is not None:
                actual = str(marker.get("version", ""))
                if actual != version:
                    raise SystemInitError(
                        f"初始化版本戳不符：期望 {version}，实际 {actual}；请显式重建：{_REBUILD_HINT}"
                    )
                return _result_from_marker(marker, run_id=run_id)
            if time.time() > deadline:
                raise SystemInitError("等待全局初始化超时：请先运行 tests_support.system_init 或宿主 start")
            await asyncio.sleep(0.2)

    async def _non_empty_databases() -> ConcurrentStableList[str]:
        existing: ConcurrentStableList[str] = ConcurrentStableList()
        seen: ConcurrentStableSet[str] = ConcurrentStableSet()
        for row in rows:
            database = row["database"]
            if database in seen:
                continue
            seen.add(database)
            tables = await _database_tables(system_url_for(base_url, database))
            if tables:
                existing.add(database)
        return existing

    marker = _read_marker()
    if marker is not None and not force:
        actual = str(marker.get("version", ""))
        if actual != version:
            # 版本不符：只有目标库均已空（显式 drop 后）才允许重新初始化；有结构则拒绝自动清库
            existing = await _non_empty_databases()
            if existing:
                raise SystemInitError(
                    f"初始化版本戳不符：期望 {version}，实际 {actual}（目标库仍有结构：{existing[0]} 等）；"
                    f"拒绝自动清库，请显式重建：{_REBUILD_HINT}"
                )
            marker = None
        else:
            return _result_from_marker(marker, run_id=run_id)

    lock = await asyncio.to_thread(_acquire_lock)
    try:
        # 锁内复核：并发等待方进入后直接读最新版本戳
        marker = _read_marker()
        if marker is not None and not force:
            actual = str(marker.get("version", ""))
            if actual != version:
                existing = await _non_empty_databases()
                if existing:
                    raise SystemInitError(
                        f"初始化版本戳不符：期望 {version}，实际 {actual}；拒绝自动清库，请显式重建：{_REBUILD_HINT}"
                    )
                marker = None
            else:
                return _result_from_marker(marker, run_id=run_id)

        # 版本戳缺失时探测目标库：已有结构但无版本戳 → 拒绝自动清库（同 pytest 永不删库口径）
        if marker is None:
            seen_unknown: ConcurrentStableSet[str] = ConcurrentStableSet()
            for row in rows:
                database = row["database"]
                if database in seen_unknown:
                    continue
                seen_unknown.add(database)
                url = system_url_for(base_url, database)
                try:
                    tables = await _database_tables(url)
                except SystemInitError:
                    raise
                if tables:
                    raise SystemInitError(
                        f"目标库已有结构但版本戳未知：{database}（表 {len(tables)} 张）；"
                        f"拒绝自动清库，请显式重建：{_REBUILD_HINT}"
                    )

        created = await _initialize_targets(rows, base_url, force=force)
        result = SystemInitResult(
            run_id=run_id,
            version=version,
            services=services,
            tenants=ConcurrentStableList(SYSTEM_TENANT_CODES),
            databases=databases,
            created_databases=created,
            initialized=True,
        )
        await asyncio.to_thread(_write_marker, result)
        return result
    finally:
        await asyncio.to_thread(_release_lock, lock)


def prepare_system_databases(run_id: str, *, wait_only: bool = False, force: bool = False) -> SystemInitResult:
    """全局初始化通道入口（同步；Windows 自动使用 Selector 事件循环）。"""

    async def _run() -> SystemInitResult:
        return await prepare_system_databases_async(run_id, wait_only=wait_only, force=force)

    import threading

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        if sys.platform == "win32":
            return asyncio.run(_run(), loop_factory=asyncio.SelectorEventLoop)
        return asyncio.run(_run())

    # 当前线程已在事件循环内（同步宿主入口被异步用例调用）：在独立线程的独立循环里执行
    result: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    error: ConcurrentStableList[BaseException] = ConcurrentStableList()

    def _worker() -> None:
        try:
            if sys.platform == "win32":
                value = asyncio.run(_run(), loop_factory=asyncio.SelectorEventLoop)
            else:
                value = asyncio.run(_run())
            result.set("value", value)
        except BaseException as exc:
            error.add(exc)

    thread = threading.Thread(target=_worker, name="system-init")
    thread.start()
    thread.join()
    if error:
        raise error[0]
    return cast("SystemInitResult", result.get("value"))

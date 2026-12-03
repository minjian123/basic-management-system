"""租户服务造数助手（第 79 批新建）：租户注册五表的按命名空间造数。

为什么单独一个文件：与 `file.py` / `report.py` / `job.py` 同构——每个服务的造数只服务本服务用例。
本服务的五张表（`sys_tenant` / `sys_tenant_database` / `sys_tenant_module` / `sys_tenant_quota` /
`sys_user_tenant`）**全在平台服务库 `bms_tenant`**（表文件逐张注明「平台库常驻」），所以这里只接
`DbSession`、不碰引擎与会话；用例侧经 `TenantDbCase.session` 传入。

口径：
- 每行都带用例命名空间派生的业务键（编码 / 模块键），查询与断言一律限定该键，不依赖「库里有几行」；
- 只 `flush` 不 `commit`：事务边界归用例（与「服务侧自己提交，用例侧自己提交」同口径）；
- 不清理他人数据（《测试规范》§4）：行叠加运行，后序用例看得见本用例的行，反之亦然。
"""

from __future__ import annotations

from datetime import datetime
from typing import cast

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.db.session import DbSession
from bms_core.events.base import EventEnvelope
from bms_core.models.tenant.tenant import (
    TENANT_KIND_BUSINESS,
    TENANT_STATUS_ACTIVE,
    SysTenant,
)
from bms_core.models.tenant.tenant_database import SysTenantDatabase
from bms_core.models.tenant.tenant_module import TENANT_MODULE_ENABLED, SysTenantModule
from bms_core.models.tenant.tenant_quota import SysTenantQuota
from bms_core.models.tenant.user_tenant import SysUserTenant

__all__ = [
    "RecordingIdempotency",
    "RecordingOutbox",
    "seed_membership",
    "seed_tenant",
    "seed_tenant_database",
    "seed_tenant_module",
    "seed_tenant_quota",
    "tenant_ids",
]


class RecordingIdempotency:
    """幂等存储替身：进程内键集 + 负载表（首次开始 True，其后回放已存负载）。

    为什么需要：装配态的幂等存储多为占位实现（不落不读），而「成功回放 / 进行中 82003 / 失败可重试」
    三条分支只在真存储上才走得到；这几条分支由直调端点 + 本替身覆盖（与第 78 批口径一致）。
    """

    def __init__(self, *, preload: ConcurrentStableDict[str, object] | None = None) -> None:
        """初始化。

        Args:
            preload: 预置键 → 负载（`None` 表示「进行中」）。
        """
        self._keys: ConcurrentStableSet[str] = ConcurrentStableSet()
        self._payloads: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        if preload is not None:
            for key, value in preload.items():
                self._keys.add(key)
                self._payloads.set(key, value)

    def saved(self, key: str) -> object:
        """取该键当前负载（断言用）。

        Args:
            key: 幂等键。

        Returns:
            object: 负载（None 表示进行中 / 未存）。
        """
        return self._payloads.get(key)

    async def begin(self, key: str) -> bool:
        """尝试占用幂等键。

        Args:
            key: 幂等键。

        Returns:
            bool: 首次占用 True。
        """
        if key in self._keys:
            return False
        self._keys.add(key)
        return True

    async def load(self, key: str) -> ConcurrentStableDict[str, object] | None:
        """取已存负载。

        Args:
            key: 幂等键。

        Returns:
            ConcurrentStableDict[str, object] | None: 负载；无 / 进行中为 None。
        """
        return cast("ConcurrentStableDict[str, object] | None", self._payloads.get(key))

    async def save(self, key: str, payload: ConcurrentStableDict[str, object]) -> None:
        """保存负载。

        Args:
            key: 幂等键。
            payload: 结果负载。
        """
        self._payloads.set(key, payload)


class RecordingOutbox:
    """记录型发件箱替身：只实现 `enqueue`（用例只关心「发了哪些事件」）。

    为什么不用 `SqlOutboxStore`：发件箱表在平台库，真写会与他人用例的行叠加，且可能被派发器
    取走投递；租户生命周期事件的断言口径是「事件类型 + 载荷」，收集信封即可（不是引擎 / 会话替身）。
    """

    def __init__(self) -> None:
        """初始化（事件清单为空）。"""
        self.events: ConcurrentStableList[EventEnvelope] = ConcurrentStableList()

    async def enqueue(self, session: DbSession, event: EventEnvelope) -> str:
        """记录一条事件信封。

        Args:
            session: 会话（本替身不落库）。
            event: 事件信封。

        Returns:
            str: 伪事件 id（按记录序）。
        """
        del session
        self.events.add(event)
        return f"rec-{len(self.events)}"

    def types(self) -> ConcurrentStableList[str]:
        """已记录事件的事件类型清单。

        Returns:
            ConcurrentStableList[str]: 事件类型（保持发送序）。
        """
        return ConcurrentStableList(item.event_type for item in self.events)


async def seed_tenant(
    session: DbSession,
    *,
    code: str,
    name: str | None = None,
    domain: str | None = None,
    kind: str = TENANT_KIND_BUSINESS,
    status: str = TENANT_STATUS_ACTIVE,
    expire_at: datetime | None = None,
    deletion_requested_at: datetime | None = None,
    purge_at: datetime | None = None,
    db_basis: str | None = None,
) -> SysTenant:
    """造一条租户注册行（并按需写库名对照行）。

    Args:
        session: 平台库会话。
        code: 租户编码（命名空间派生，全库唯一）。
        name: 名称（None 按编码派生）。
        domain: 子域名（None 不设）。
        kind: 租户类型（`business` / `platform`）。
        status: 状态（`active` / `suspended` / `deleted` / `provisioning`）。
        expire_at: 到期时间。
        deletion_requested_at: 注销申请时刻（`deleted` 行用）。
        purge_at: 保留期截止（`deleted` 行用；None 表示未进入倒计时）。
        db_basis: 库名基（None 不写对照行；写了才写 `sys_tenant_database`）。

    Returns:
        SysTenant: 新建注册行（已 `flush`，主键可用）。
    """
    row = SysTenant(
        code=code,
        name=name if name is not None else f"测试租户-{code}",
        domain=domain,
        kind=kind,
        status=status,
        expire_at=expire_at,
        deletion_requested_at=deletion_requested_at,
        purge_at=purge_at,
    )
    session.add(row)
    await session.flush()
    if db_basis is not None:
        await seed_tenant_database(session, mid=int(row.id), db_basis=db_basis)
    return row


async def seed_tenant_database(session: DbSession, *, mid: int, db_basis: str) -> SysTenantDatabase:
    """造一条库名对照行（`sys_tenant_database`）。

    Args:
        session: 平台库会话。
        mid: 明细归属（`sys_tenant.id`）。
        db_basis: 库名基（创建时冻结的租户编码）。

    Returns:
        SysTenantDatabase: 新建对照行。
    """
    row = SysTenantDatabase(mid=mid, db_basis=db_basis)
    session.add(row)
    await session.flush()
    return row


async def seed_tenant_module(
    session: DbSession,
    *,
    mid: int,
    module_key: str,
    status: str = TENANT_MODULE_ENABLED,
    opened_by: int | None = None,
    opened_at: datetime | None = None,
    closed_at: datetime | None = None,
) -> SysTenantModule:
    """造一条租户-模块关系行（`sys_tenant_module`）。

    Args:
        session: 平台库会话。
        mid: 明细归属（`sys_tenant.id`）。
        module_key: 模块标识。
        status: 状态（`enabled` / `disabled`）。
        opened_by: 开通操作人。
        opened_at: 最近开通时间。
        closed_at: 最近停用时间。

    Returns:
        SysTenantModule: 新建关系行。
    """
    row = SysTenantModule(
        mid=mid,
        module_key=module_key,
        status=status,
        opened_by=opened_by,
        opened_at=opened_at,
        closed_at=closed_at,
    )
    session.add(row)
    await session.flush()
    return row


async def seed_tenant_quota(
    session: DbSession,
    *,
    mid: int,
    quota_key: str,
    limit_value: int,
    used_value: int = 0,
) -> SysTenantQuota:
    """造一条租户配额行（`sys_tenant_quota`）。

    Args:
        session: 平台库会话。
        mid: 明细归属（`sys_tenant.id`）。
        quota_key: 配额维度（`user_count` / `storage_bytes` / `open_calls`）。
        limit_value: 限额。
        used_value: 已用量。

    Returns:
        SysTenantQuota: 新建配额行。
    """
    row = SysTenantQuota(mid=mid, quota_key=quota_key, limit_value=limit_value, used_value=used_value)
    session.add(row)
    await session.flush()
    return row


async def seed_membership(
    session: DbSession,
    *,
    tenant_id: int,
    user_id: int,
    target_tenant_id: int,
    source: str = "admin_create",
    status: str = "active",
) -> SysUserTenant:
    """造一条用户↔租户可达关系行（`sys_user_tenant`）。

    Args:
        session: 平台库会话。
        tenant_id: 归属租户主键。
        user_id: 用户主键。
        target_tenant_id: 目标租户主键。
        source: 写入来源（须在 `TENANT_MEMBERSHIP_SOURCES` 内）。
        status: 关系状态（`active` / `disabled`）。

    Returns:
        SysUserTenant: 新建关系行。
    """
    row = SysUserTenant(
        tenant_id=tenant_id,
        user_id=user_id,
        target_tenant_id=target_tenant_id,
        source=source,
        status=status,
    )
    session.add(row)
    await session.flush()
    return row


def tenant_ids(rows: ConcurrentStableList[SysTenant]) -> ConcurrentStableList[int]:
    """取注册行主键清单（断言「自己的行在不在结果里」用）。

    Args:
        rows: 注册行清单。

    Returns:
        ConcurrentStableList[int]: 主键清单（保持原序）。
    """
    return ConcurrentStableList(int(row.id) for row in rows)

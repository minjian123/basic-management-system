"""归档域造数助手（只造数、不建表、不自建会话）。

隔离口径（《测试规范》§4 / `tests_support/README.md` R2）：

- **不建表、不建库**：平台库四表（策略 / 执行记录 / 链尾）由初始化通道建好，归档库
  `bms_archive` 的 `sys_archive_record` 由 `tests_support/shared_db.py::prepare_archive` 建好；
  本模块只造用例自己的行；
- **只写自己的行**：策略 `table_name` 受 `uq_sys_archive_policy_table` 约束（同一张登记表同时
  只能有一条策略），故真实写入类用例按 `POLICY_TABLES` **逐个分配不同的已登记平台表**，收尾
  `delete_row()` 删掉自造行；归档行 `(source_table, source_id)` 与链尾 `(log_type, month,
  tenant_key)` 一律按命名空间派生；
- **写入即提交**：服务与端点另开会话读取，未提交的行它们看不到。
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from uuid import uuid4

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
)
from bms_core.db.session import DbSession
from bms_core.models.platform.archive import (
    ARCHIVE_LOG_STATUS_SUCCESS,
    ARCHIVE_POLICY_STATUS_ENABLED,
    ARCHIVE_TARGET_ARCHIVE_DB,
    SysArchiveChainTail,
    SysArchiveLog,
    SysArchivePolicy,
    SysArchiveRecord,
)

__all__ = [
    "POLICY_TABLES",
    "current_month",
    "delete_row",
    "derived_month",
    "policy_table",
    "seed_chain_tail",
    "seed_log",
    "seed_policy",
    "seed_record",
    "utc_now",
]

POLICY_TABLES: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(
    (
        "sys_release_manifest_domain",
        "sys_scope_resource_type",
        "sys_tenant_topology",
        "sys_capability_grant",
        "sys_seed",
        "sys_domain",
        "sys_errcode",
        "sys_data_source",
        "sys_collaboration",
        "sys_collaboration_usage",
        "sys_release_manifest",
        "sys_action",
    )
)
"""真实写入类用例分配用的已登记平台表（`owner=platform` / `status=enabled` / 带 `created_at`）。

为什么固定十二张：`sys_archive_policy` 的服务层按 `(table_name, deleted_at IS NULL)` 判重
（`by_table` 取单行），并行档里若两个**经服务**建策略的用例都用同一张表，第二个要么被 `93001` 拒、
要么让 `by_table` 撞上多行。这些表在归档策略里只会被「登记校验」读取（用例不执行热表归档），
因此既满足校验又不影响任何业务数据。
"""


def utc_now() -> datetime:
    """当前 UTC naive 时间（与库内存储口径一致）。

    Returns:
        datetime: 当前时刻（无时区信息，按 UTC 解释）。
    """
    return datetime.now(UTC).replace(tzinfo=None)


def current_month() -> str:
    """当前分片月份（`yyyyMM`）。

    Returns:
        str: 月份键。
    """
    return utc_now().strftime("%Y%m")


def derived_month(seed: str) -> str:
    """按种子派生一个「永不与真实月份相撞」的形似月份键（6 位数字，年份段固定 9）。

    Args:
        seed: 派生种子（用用例命名空间前缀 + 业务后缀）。

    Returns:
        str: 6 位数字月份键（如 `9a1234` → 只含数字）。
    """
    digest = int(hashlib.sha1(seed.encode("utf-8")).hexdigest()[:6], 16)
    return f"9{digest:05d}"[:6]


def policy_table(index: int) -> str:
    """取第 N 张可归档的已登记平台表（同一用例集合内按索引互不重复）。

    Args:
        index: `POLICY_TABLES` 下标（0 起）。

    Returns:
        str: 逻辑表名。

    Raises:
        IndexError: 下标越界（分配表数量超出口径）。
    """
    return POLICY_TABLES[index]


async def seed_policy(
    session: DbSession,
    *,
    table_name: str,
    time_field: str = "created_at",
    threshold_days: int = 90,
    retention_days: int = 180,
    target: str = ARCHIVE_TARGET_ARCHIVE_DB,
    batch_size: int = 100,
    status: str = ARCHIVE_POLICY_STATUS_ENABLED,
    require_chain: bool = False,
    remark: str | None = None,
) -> SysArchivePolicy:
    """造一条归档策略（平台库）并提交。

    Args:
        session: 平台库会话。
        table_name: 逻辑表名（真实写入类用例取 `policy_table(i)`）。
        time_field: 归档判定时间字段。
        threshold_days: 阈值天数。
        retention_days: 归档库保留天数。
        target: 归档目标（`archive_db` / `minio`）。
        batch_size: 单批迁移条数。
        status: 状态（`enabled` / `disabled`）。
        require_chain: 是否强制哈希链校验。
        remark: 备注。

    Returns:
        SysArchivePolicy: 已落库的策略行。
    """
    row = SysArchivePolicy(
        table_name=table_name,
        time_field=time_field,
        threshold_days=threshold_days,
        retention_days=retention_days,
        target=target,
        batch_size=batch_size,
        status=status,
        require_chain=require_chain,
        remark=remark,
    )
    session.add(row)
    await session.commit()
    return row


async def seed_log(
    session: DbSession,
    *,
    table_name: str,
    policy_id: int | None = None,
    target: str = ARCHIVE_TARGET_ARCHIVE_DB,
    status: str = ARCHIVE_LOG_STATUS_SUCCESS,
    tenant_id: int | None = None,
    archived_count: int = 0,
    file_key: str | None = None,
    started_at: datetime | None = None,
    finished_at: datetime | None = None,
    retention_until: datetime | None = None,
    disposed_at: datetime | None = None,
    dispose_type: str | None = None,
    error_msg: str | None = None,
    detail: str | None = None,
    cost_time: int | None = None,
) -> SysArchiveLog:
    """造一条归档执行记录（平台库）并提交。

    `batch_key` 带 uuid 后缀，与唯一约束 `(batch_key, deleted_at)` 天然不撞。

    Args:
        session: 平台库会话。
        table_name: 源逻辑表名。
        policy_id: 策略主键（None = 无策略的手工 / 销毁记录）。
        target: 动作 / 目标（`archive_db` / `minio` / `cleanup` / `destroy`）。
        status: 状态（`running` / `success` / `failed` / `skipped`）。
        tenant_id: 租户主键（平台级批次为空）。
        archived_count: 本次处理条数。
        file_key: 冷化数据对象 key。
        started_at: 开始时间（缺省当前）。
        finished_at: 结束时间。
        retention_until: 冷化文件保留到期时刻。
        disposed_at: 文件处置时刻。
        dispose_type: 处置类型（`cleanup` / `destroy`）。
        error_msg: 失败摘要。
        detail: 明细 JSON。
        cost_time: 耗时（毫秒）。

    Returns:
        SysArchiveLog: 已落库的执行记录。
    """
    row = SysArchiveLog(
        policy_id=policy_id,
        table_name=table_name,
        batch_key=f"{table_name}:{target}:{uuid4().hex}",
        target=target,
        tenant_id=tenant_id,
        archived_count=archived_count,
        file_key=file_key,
        status=status,
        cost_time=cost_time,
        started_at=started_at if started_at is not None else utc_now(),
        finished_at=finished_at,
        error_msg=error_msg,
        detail=detail,
        retention_until=retention_until,
        disposed_at=disposed_at,
        dispose_type=dispose_type,
    )
    session.add(row)
    await session.commit()
    return row


async def seed_chain_tail(
    session: DbSession,
    *,
    log_type: str,
    month: str,
    tenant_key: str,
    first_prev_hash: str = "0" * 64,
    last_record_hash: str = "f" * 64,
    record_count: int = 1,
    archive_log_id: int | None = None,
) -> SysArchiveChainTail:
    """造一条归档链尾（平台库）并提交。

    Args:
        session: 平台库会话。
        log_type: 日志类型（`operation` / `login` / `data_audit`）。
        month: 分片月份（用例取 `derived_month(...)`）。
        tenant_key: 链所属租户键（`global` 或雪花 id 字符串）。
        first_prev_hash: 该月该租户首条 `prev_hash`。
        last_record_hash: 该月该租户末条 `record_hash`。
        record_count: 记录条数。
        archive_log_id: 对应归档批次主键。

    Returns:
        SysArchiveChainTail: 已落库的链尾行。
    """
    row = SysArchiveChainTail(
        log_type=log_type,
        shard_month=month,
        tenant_key=tenant_key,
        first_prev_hash=first_prev_hash,
        last_record_hash=last_record_hash,
        record_count=record_count,
        archive_log_id=archive_log_id,
    )
    session.add(row)
    await session.commit()
    return row


async def seed_record(
    session: DbSession,
    *,
    source_table: str,
    source_id: str,
    policy_id: int,
    batch_id: int,
    tenant_id: int | None = None,
    source_month: str | None = None,
    payload: ConcurrentStableDict[str, object] | None = None,
    archived_at: datetime | None = None,
) -> SysArchiveRecord:
    """造一条归档数据行（**归档库**）并提交。

    `(source_table, source_id)` 按命名空间派生，与其他用例天然不撞。

    Args:
        session: 归档库会话。
        source_table: 源逻辑表名。
        source_id: 源行主键（十进制字符串）。
        policy_id: 策略主键。
        batch_id: 归档批次主键。
        tenant_id: 租户主键。
        source_month: 源分片月份。
        payload: 源行载荷（None = 空对象）。
        archived_at: 归档时刻（缺省当前）。

    Returns:
        SysArchiveRecord: 已落库的归档行。
    """
    values: ConcurrentStableDict[str, object] = payload if payload is not None else ConcurrentStableDict[str, object]()
    row = SysArchiveRecord(
        tenant_id=tenant_id,
        source_table=source_table,
        source_id=source_id,
        source_month=source_month,
        policy_id=policy_id,
        batch_id=batch_id,
        payload=json.dumps(dict(values), ensure_ascii=False, default=str),
        archived_at=archived_at if archived_at is not None else utc_now(),
    )
    session.add(row)
    await session.commit()
    return row


async def delete_row(session: DbSession, row: object) -> None:
    """硬删本用例自造的行（仅用于策略 / 执行记录这类真实写入用例的收尾）。

    Args:
        session: 行所属库的会话。
        row: 待删除的 ORM 行。
    """
    await session.delete(row)
    await session.commit()

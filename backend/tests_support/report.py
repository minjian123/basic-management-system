"""报表打印域测试支撑：造 `sys_job` 打印作业行（含产物结算 JSON）。

口径（《测试规范》§4 / `tests_support/README.md`）：

- **不建表、不建库**：`sys_job` 由初始化通道建在共享库，本模块只造用例自己的行；
- **只写自己的行**：作业主键用本模块派生的雪花量级整数（`job_id_of`），产物 key 由命名空间派生，
  用例的查询与断言只认这些 key（并行档下别的用例也在写同表）；
- **写入即提交**：仓储 / 作业处理器另开会话读取，未提交的行它们看不到。
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import cast

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.db.session import DbSession
from bms_core.models.job import JOB_STATUS_SUCCEEDED, SysJob

__all__ = [
    "PRINT_BATCH_JOB_TYPE",
    "is_job_expired",
    "job_id_of",
    "job_result",
    "seed_print_job",
    "utc_now",
]

PRINT_BATCH_JOB_TYPE = "print.batch.execute"
"""批量打印作业类型（产物来源；清理作业按它读取）。"""


def utc_now() -> datetime:
    """当前 UTC naive 时间（与库列口径一致）。

    Returns:
        datetime: 当前时刻（无时区信息，按 UTC 解释）。
    """
    return datetime.now(UTC).replace(tzinfo=None)


def job_id_of(prefix: str, suffix: str = "job") -> int:
    """按命名空间派生作业主键（雪花量级的十进制整数）。

    为什么不用自增：并行档下多条用例同表写入，靠自增无法限定「自己的行」；本函数把命名空间
    前缀（含 worker 与随机盐）直接转成整数，跨用例必然不同。

    Args:
        prefix: 命名空间前缀。
        suffix: 业务后缀（同一用例内多行时区分）。

    Returns:
        int: 作业主键。
    """
    digest = hashlib.sha256(f"{prefix}:{suffix}".encode()).digest()
    return int.from_bytes(digest[:8], "big") % (2**62)


def job_result(keys: ConcurrentStableList[str], *, total: int | None = None) -> str:
    """构造打印作业结果 JSON（`{total, succeeded, failed, items[].object_key}`）。

    Args:
        keys: 产物对象 key 集合（按序写入 `items`）。
        total: 单据总数（None 取 key 数）。

    Returns:
        str: 结果 JSON 文本。
    """
    items: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList(
        ConcurrentStableDict({"object_key": key, "file_name": f"{index}.pdf", "size": 1})
        for index, key in enumerate(keys, 1)
    )
    payload: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "total": len(keys) if total is None else total,
            "succeeded": len(keys),
            "failed": 0,
            "items": [dict(item) for item in items],
        }
    )
    return json.dumps(dict(payload), ensure_ascii=False)


async def is_job_expired(session: DbSession, job_id: int) -> bool:
    """判定作业结果里是否已标记 `expired_at`（产物已清理）。

    Args:
        session: 库会话。
        job_id: 作业主键。

    Returns:
        bool: 已标记为 True；作业不存在 / 结果非法为 False。
    """
    row = await session.get(SysJob, job_id)
    if row is None or not row.result:
        return False
    try:
        loaded = json.loads(row.result)
    except json.JSONDecodeError:
        return False
    if not isinstance(loaded, dict):
        return False
    parsed = ConcurrentStableDict(cast("dict[str, object]", loaded))
    return bool(parsed.get("expired_at"))


async def seed_print_job(
    session: DbSession,
    *,
    job_id: int,
    result_keys: ConcurrentStableList[str] | None = None,
    result: str | None = None,
    status: str = JOB_STATUS_SUCCEEDED,
    finished_at: datetime | None = None,
    tenant_id: int | None = None,
    attempts: int = 1,
    job_type: str = PRINT_BATCH_JOB_TYPE,
    service_key: str = "report",
    domain_key: str = "report",
) -> SysJob:
    """造一条打印作业记录并提交。

    Args:
        session: 库会话（`sys_job` 所在库，打印作业在租户库）。
        job_id: 作业主键（由 `job_id_of` 派生）。
        result_keys: 结果里的产物 key（None 且未给 `result` 时结果为空对象）。
        result: 结果 JSON 原文（优先于 `result_keys`）。
        status: 作业状态（缺省成功终态，清理作业只认成功行）。
        finished_at: 完成时刻（None 取「当前时间往前一小时」，即已过期）。
        tenant_id: 租户主键（平台链作业为空）。
        attempts: 已执行次数。
        job_type: 作业类型。
        service_key: 提供方服务键。
        domain_key: 提供方业务域。

    Returns:
        SysJob: 已落库的作业行。
    """
    payload_result = result
    if payload_result is None:
        payload_result = job_result(result_keys) if result_keys is not None else "{}"
    row = SysJob(
        id=job_id,
        job_type=job_type,
        service_key=service_key,
        domain_key=domain_key,
        tenant_id=tenant_id,
        status=status,
        payload="{}",
        result=payload_result,
        attempts=attempts,
        max_attempts=1,
        finished_at=finished_at if finished_at is not None else utc_now() - timedelta(hours=1),
        started_at=utc_now() - timedelta(hours=2),
    )
    session.add(row)
    await session.commit()
    return row

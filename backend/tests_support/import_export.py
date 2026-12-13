"""导入导出域造数与替身助手（只造数、不建表、不自建会话）。

隔离口径（《测试规范》§4 / `tests_support/README.md` R2）：

- **不建表、不建库**：`sys_job` / `sys_job_error` 由初始化通道建在租户库，本模块只造用例自己的行；
- **只写自己的行**：作业 `idempotency_key` 按命名空间派生，错误明细挂在自造作业下；
- **对象存储不落仓内**：xlsx 字节在内存里生成，用例需要落盘时用 `LocalObjectStorage(root=workdir)`。

`RecordingImportDefinition` 是**业务端口替身**（`auto_register = False`）：真实 `users` / `roles` 导入
定义已在第 67 / 69 批由各自域用例覆盖，本域只验证编排（解析 → 预检 → 原子写入 → 错误明细）。
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import datetime
from io import BytesIO

from openpyxl import load_workbook  # pyright: ignore[reportUnknownVariableType]

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.db.session import DbSession
from bms_core.models.job import JOB_STATUS_QUEUED, SysJob, SysJobError
from bms_core.transfer.base import ColumnSpec
from bms_core.transfer.definition import BaseImportDefinition, ImportRowContext
from bms_core.transfer.importer import ParsedRow, RowError
from bms_core.transfer.openpyxl_io import DATA_SHEET_NAME, build_template

__all__ = [
    "IMPORT_COLUMNS",
    "RecordingImportDefinition",
    "build_import_file",
    "build_import_rows_file",
    "seed_job",
    "seed_job_error",
]

IMPORT_COLUMNS: ConcurrentStableFrozenList[ColumnSpec] = ConcurrentStableFrozenList(
    (
        ColumnSpec(key="account", title="登录账号", required=True, max_length=64),
        ColumnSpec(key="nickname", title="昵称", max_length=64),
    )
)
"""替身导入定义的列集（两列：一列必填、一列可选）。"""

_EMPTY_ROWS: ConcurrentStableFrozenList[int] = ConcurrentStableFrozenList()
"""空失败行集合（签名默认值用模块常量，避免 B008）。"""


def build_import_file(
    rows: Iterable[tuple[object, object]],
    *,
    columns: ConcurrentStableFrozenList[ColumnSpec] = IMPORT_COLUMNS,
) -> bytes:
    """按模板生成可被真实导入器解析的 xlsx 字节。

    为什么经 `build_template`：模板的 sheet 名、表头文本与列序由基座生成，用例只负责填数据行，
    避免手写表头与列集漂移（表头不一致会直接 `50301`）。

    Args:
        rows: 数据行（每行两个值，顺序与列集一致）。
        columns: 列集（缺省两列）。

    Returns:
        bytes: xlsx 字节。
    """
    template = build_template(ConcurrentStableList(columns))
    workbook = load_workbook(BytesIO(template))
    sheet = workbook[DATA_SHEET_NAME]
    for row in rows:
        sheet.append([row[0], row[1]])
    output = BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


def build_import_rows_file(
    rows: Iterable[Iterable[object]],
    *,
    columns: ConcurrentStableFrozenList[ColumnSpec],
) -> bytes:
    """按任意列集生成 xlsx（多列业务定义用；每行按列序填值）。

    Args:
        rows: 数据行（每行值顺序与列集一致）。
        columns: 列集。

    Returns:
        bytes: xlsx 字节。
    """
    template = build_template(ConcurrentStableList(columns))
    workbook = load_workbook(BytesIO(template))
    sheet = workbook[DATA_SHEET_NAME]
    for row in rows:
        sheet.append(list(row))
    output = BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()


async def seed_job(
    session: DbSession,
    *,
    job_type: str = "platform.import.execute",
    service_key: str = "platform",
    domain_key: str = "import_export",
    tenant_id: int | None = None,
    status: str = JOB_STATUS_QUEUED,
    payload: ConcurrentStableDict[str, object] | None = None,
    payload_version: str = "1.0.0",
    result: str | None = None,
    progress_done: int = 0,
    progress_total: int | None = None,
    attempts: int = 0,
    max_attempts: int = 1,
    idempotency_key: str | None = None,
    error: str | None = None,
    started_at: datetime | None = None,
    finished_at: datetime | None = None,
) -> SysJob:
    """造一条作业记录（租户库）并提交。

    Args:
        session: 租户库会话。
        job_type: 作业类型。
        service_key: 提供方服务键。
        domain_key: 提供方业务域。
        tenant_id: 租户主键（平台链为空）。
        status: 作业状态（六态）。
        payload: 负载（None = 空对象）。
        payload_version: 负载版本。
        result: 结果 JSON 文本。
        progress_done: 已完成量。
        progress_total: 总量。
        attempts: 已执行次数。
        max_attempts: 最大执行次数。
        idempotency_key: 提交幂等键（同类型内唯一，按命名空间派生）。
        error: 失败摘要。
        started_at: 首次开始时刻。
        finished_at: 终态时刻。

    Returns:
        SysJob: 已落库的作业记录。
    """
    body = payload if payload is not None else ConcurrentStableDict[str, object]()
    row = SysJob(
        job_type=job_type,
        service_key=service_key,
        domain_key=domain_key,
        tenant_id=tenant_id,
        status=status,
        payload=json.dumps(dict(body), ensure_ascii=False),
        payload_version=payload_version,
        result=result,
        progress_done=progress_done,
        progress_total=progress_total,
        attempts=attempts,
        max_attempts=max_attempts,
        idempotency_key=idempotency_key,
        error=error,
        started_at=started_at,
        finished_at=finished_at,
    )
    session.add(row)
    await session.commit()
    return row


async def seed_job_error(
    session: DbSession,
    *,
    job_id: int,
    row_no: int | None = 2,
    column_key: str | None = "account",
    message: str = "行非法",
    item_ref: str | None = None,
) -> SysJobError:
    """造一条行级错误明细（租户库）并提交。

    Args:
        session: 租户库会话。
        job_id: 所属作业主键。
        row_no: Excel 行号（自 2 起）。
        column_key: 出错字段键。
        message: 错误原因。
        item_ref: 业务条目标识。

    Returns:
        SysJobError: 已落库的错误明细。
    """
    row = SysJobError(job_id=job_id, row_no=row_no, column_key=column_key, message=message, item_ref=item_ref)
    session.add(row)
    await session.commit()
    return row


class RecordingImportDefinition(BaseImportDefinition):
    """记录型导入定义：校验与写行只记账，不碰任何业务表。

    可配置三类行为：哪些行校验失败、写第几行时抛错（驱动「整批回滚」分支）、预取返回值。
    """

    auto_register = False
    """非插件实现（仅用例内注入），不参与插件自动登记。"""

    def __init__(
        self,
        *,
        biz: str = "recorded",
        title: str = "测试导入",
        columns: ConcurrentStableFrozenList[ColumnSpec] = IMPORT_COLUMNS,
        fail_rows: ConcurrentStableFrozenList[int] = _EMPTY_ROWS,
        fail_at_row: int | None = None,
        write_permission: str | None = None,
        quota_key: str | None = None,
    ) -> None:
        """初始化。

        Args:
            biz: 业务标识。
            title: 业务中文名。
            columns: 列集。
            fail_rows: 校验失败的行号集合（`ParsedRow.row_no`）。
            fail_at_row: 写到该行号时抛异常（None = 不抛）。
            write_permission: 业务写权限码（None = 不校验）。
            quota_key: 配额维度（None = 不占配额）。
        """
        self.biz = biz
        self.title = title
        self.write_permission = write_permission
        self.quota_key = quota_key
        self._columns = columns
        self._fail_rows = fail_rows
        self._fail_at_row = fail_at_row
        self.validated = ConcurrentStableList[int]()
        """已校验行号（插入序）。"""
        self.written = ConcurrentStableList[int]()
        """已写入行号（插入序）。"""
        self.preload_calls = 0
        """`preload` 调用次数。"""

    @property
    def columns(self) -> ConcurrentStableFrozenList[ColumnSpec]:
        """导入列集。

        Returns:
            ConcurrentStableFrozenList[ColumnSpec]: 列定义。
        """
        return self._columns

    async def preload(self, session: DbSession, rows: ConcurrentStableList[ParsedRow]) -> object:
        """记录一次预取调用。

        Args:
            session: 当前会话。
            rows: 全部数据行。

        Returns:
            object: 固定返回 `"预取"`（供断言传入下游）。
        """
        del session, rows
        self.preload_calls += 1
        return "预取"

    async def validate_row(
        self,
        row: ParsedRow,
        preloaded: object,
        *,
        config: object = None,
    ) -> ConcurrentStableFrozenList[RowError]:
        """按配置返回行错误。

        Args:
            row: 待校验行。
            preloaded: `preload` 的返回值。
            config: 系统参数取数（本替身不读）。

        Returns:
            ConcurrentStableFrozenList[RowError]: 行错误（空 = 通过）。
        """
        del preloaded, config
        self.validated.add(row.row_no)
        if row.row_no in self._fail_rows:
            return ConcurrentStableFrozenList((RowError(row=row.row_no, message="账号已被占用", field="account"),))
        return ConcurrentStableFrozenList()

    async def write_row(self, row: ParsedRow, ctx: ImportRowContext) -> None:
        """记录写入行号；命中 `fail_at_row` 时抛异常。

        Args:
            row: 已通过校验的行。
            ctx: 执行上下文。

        Raises:
            RuntimeError: 命中配置的失败行（驱动整批回滚）。
        """
        del ctx
        if self._fail_at_row is not None and row.row_no == self._fail_at_row:
            raise RuntimeError("模拟写入失败")
        self.written.add(row.row_no)

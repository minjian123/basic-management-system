"""ORM 基座（Kiwi 2624）：雪花 ID 列、稳定 JSON、审计事件与模型声明。

为什么这层要测：`BaseModel` 是每张表的地基，四件事一旦错了全库受害——① 雪花 ID 的方言分流
（SQLite 落 38 位补零文本，字典序才等于数值序；其余落 `DECIMAL(38,0)`，超 64 位不丢精度）；
② 取值规整（超范围 / 非整数必须拒，不能静默截断成错误的 ID）；③ 审计四字段由 ORM 事件填，
业务代码不许手写；④ 乐观锁 `version` 冲突要能让上层捕获 `StaleDataError`。

审计与乐观锁必须跑真 ORM（事件挂在 mapper 上），用一次性 SQLite 文件库建 `sys_table_ownership`
这一张表；类型与声明部分纯对象断言。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, cast

import pytest
from sqlalchemy import Text
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.context import reset_current_user_id, set_current_user_id
from bms_core.core.id_bits import MAX_ID
from bms_core.models import base as models_base
from bms_core.models.base import (
    SNOWFLAKE_DECIMAL_PRECISION,
    SQLITE_PADDED_WIDTH,
    Base,
    SnowflakeId,
    StableJson,
    _coerce_snowflake,
    to_stable_value,
    utc_now,
)
from bms_core.models.job import (
    DEFAULT_PAYLOAD_VERSION,
    JOB_TERMINAL_STATUSES,
    SysJob,
    SysJobError,
)
from bms_core.models.outbox import SysEventConsumed, SysEventDeadLetter, SysOutbox
from bms_core.models.ownership import SysTableOwnership
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2624)


@pytest.mark.own_db("连接串构造：只拼 workdir 下的一次性 SQLite 路径，不建库不建连", scope="memory")
def _async_url(path: Any) -> str:
    """一次性 SQLite 文件库连接串。

    Args:
        path: 库文件路径。

    Returns:
        str: 连接串。
    """
    return f"sqlite+aiosqlite:///{path.as_posix()}"


class TestStableValue(UnitCase):
    """稳定值递归转换与 JSON 列的双向读写。"""

    async def test_converts_builtin_containers_recursively(self) -> None:
        """内置容器递归转插入序集合类，标量与字符串原样。"""
        value = {
            "list": [1, {"nested": (2, 3)}],
            "tuple": (4,),
            "set": {"a"},
            "frozen": frozenset({"b"}),
            "text": "x",
            "bytes": b"y",
            "number": 7,
        }
        converted = cast("Any", to_stable_value(value))
        assert isinstance(converted, ConcurrentStableDict)
        assert isinstance(converted["list"], ConcurrentStableList)
        assert isinstance(converted["list"][1], ConcurrentStableDict)
        assert isinstance(converted["list"][1]["nested"], ConcurrentStableList)
        assert isinstance(converted["tuple"], ConcurrentStableList)
        assert isinstance(converted["set"], ConcurrentStableSet)
        assert isinstance(converted["frozen"], ConcurrentStableSet)
        assert (converted["text"], converted["bytes"], converted["number"]) == ("x", b"y", 7)

    async def test_json_bind_regularizes_collections(self) -> None:
        """写入侧：集合类前置规整为内置容器；None 原样。"""
        payload = StableJson()
        dialect = sqlite.dialect()
        assert payload.process_bind_param(None, dialect) is None
        bound = cast("Any", payload.process_bind_param(ConcurrentStableDict({"a": ConcurrentStableList([1])}), dialect))
        assert bound == {"a": [1]}
        assert type(bound) is dict
        assert type(bound["a"]) is list

    async def test_json_result_converts_back_to_collections(self) -> None:
        """读回侧：内置容器递归转集合类；None 原样。"""
        payload = StableJson()
        dialect = sqlite.dialect()
        assert payload.process_result_value(None, dialect) is None
        restored = cast("Any", payload.process_result_value({"a": [1, {"b": 2}]}, dialect))
        assert isinstance(restored, ConcurrentStableDict)
        assert isinstance(restored["a"], ConcurrentStableList)
        assert isinstance(restored["a"][1], ConcurrentStableDict)


class TestSnowflakeCoercion(UnitCase):
    """雪花 ID 取值规整：类型、整数性、范围三道关。"""

    async def test_accepts_int_decimal_and_digits(self) -> None:
        """整数 / 整数 Decimal / 十进制字符串都规整为 int。"""
        assert _coerce_snowflake(None) is None
        assert _coerce_snowflake(42) == 42
        assert _coerce_snowflake(Decimal("42")) == 42
        assert _coerce_snowflake("42") == 42
        assert _coerce_snowflake(MAX_ID) == MAX_ID

    async def test_rejects_boolean_and_foreign_types(self) -> None:
        """布尔与浮点等非整型载体一律拒（布尔是 int 子类，必须显式排除）。"""
        with pytest.raises(ValueError, match="类型非法"):
            _coerce_snowflake(True)
        with pytest.raises(ValueError, match="类型非法"):
            _coerce_snowflake(1.5)

    async def test_rejects_fractional_decimal(self) -> None:
        """带小数的 Decimal 拒（不四舍五入）。"""
        with pytest.raises(ValueError, match="必须为整数"):
            _coerce_snowflake(Decimal("1.5"))

    async def test_rejects_out_of_range(self) -> None:
        """负数与超过 126 位的取值都拒。"""
        with pytest.raises(ValueError, match="必须在 0 ~"):
            _coerce_snowflake(-1)
        with pytest.raises(ValueError, match="必须在 0 ~"):
            _coerce_snowflake(MAX_ID + 1)


class TestSnowflakeType(UnitCase):
    """雪花 ID 列类型的方言分流与读写。"""

    async def test_dialect_impl_branches(self) -> None:
        """SQLite 落 TEXT（定长补零），其余走 DECIMAL(38,0)。"""
        column_type = SnowflakeId()
        assert isinstance(column_type.load_dialect_impl(sqlite.dialect()), Text)
        decimal_type = column_type.load_dialect_impl(postgresql.dialect())
        assert (decimal_type.precision, decimal_type.scale) == (SNOWFLAKE_DECIMAL_PRECISION, 0)

    async def test_bind_pads_only_for_sqlite(self) -> None:
        """SQLite 补零到 38 位（字典序 = 数值序），其余方言保持整数。"""
        column_type = SnowflakeId()
        assert column_type.process_bind_param(None, sqlite.dialect()) is None
        padded = cast("str", column_type.process_bind_param(7, sqlite.dialect()))
        assert (len(padded), padded.endswith("7")) == (SQLITE_PADDED_WIDTH, True)
        assert column_type.process_bind_param("7", postgresql.dialect()) == 7

    async def test_result_value_normalizes_to_int(self) -> None:
        """读回统一转 int（int / Decimal / 补零文本）。"""
        column_type = SnowflakeId()
        dialect = sqlite.dialect()
        assert column_type.process_result_value(None, dialect) is None
        assert column_type.process_result_value(7, dialect) == 7
        assert column_type.process_result_value(Decimal("7"), dialect) == 7
        assert column_type.process_result_value("0007", dialect) == 7
        assert column_type.python_type is int


class TestBaseMetadata(UnitCase):
    """基类元数据：时间口径与索引命名约定。"""

    async def test_utc_now_is_naive_utc(self) -> None:
        """`utc_now` 返回不带时区的 UTC 时间（当前时刻附近）。"""
        value = utc_now()
        assert value.tzinfo is None
        assert abs(value - datetime.now(UTC).replace(tzinfo=None)) < timedelta(seconds=60)

    async def test_index_naming_convention(self) -> None:
        """`index=True` 生成的索引名为 `idx_{表}_{列}`。"""
        convention = cast("Any", Base.metadata.naming_convention)
        assert convention.get("ix") == "idx_%(table_name)s_%(column_0_name)s"
        names = {index.name for index in SysTableOwnership.__table__.indexes}
        assert "idx_sys_table_ownership_deleted_at" in names


@pytest.mark.own_db(
    "被测物即 ORM 审计与乐观锁：只在本用例 workdir 下的一次性 SQLite 文件建 sys_table_ownership 一张表", scope="create"
)
class TestBaseModelAudit(UnitCase):
    """模型基类的审计自动填充、乐观锁与软删除（真 ORM 事件）。"""

    async def _session(self) -> AsyncSession:
        """建表并返回会话（调用方负责关闭引擎）。

        Returns:
            AsyncSession: 绑定一次性 SQLite 文件库的会话。
        """
        engine = create_async_engine(_async_url(self.workdir / "orm.db"), poolclass=NullPool)
        self._engine = engine
        async with engine.begin() as connection:
            await connection.run_sync(SysTableOwnership.__table__.create)
        return AsyncSession(engine, expire_on_commit=False)

    async def test_insert_fills_audit_fields(self) -> None:
        """插入自动填四个审计字段，创建人与更新人取当前用户。"""
        token = set_current_user_id(2026)
        try:
            session = await self._session()
            async with session:
                row = SysTableOwnership(table_name="demo_a", owner="platform", domain="sys", datasource="platform")
                session.add(row)
                await session.commit()
                assert row.created_at.tzinfo is None
                assert row.created_at == row.updated_at
                assert (row.created_by, row.updated_by) == (2026, 2026)
                assert (row.version, row.deleted_at) == (1, None)
        finally:
            reset_current_user_id(token)
            await cast("Any", self._engine).dispose()

    async def test_update_bumps_version_and_refreshes_audit(self) -> None:
        """更新刷新更新时间与更新人，乐观锁版本自增。"""
        session = await self._session()
        try:
            async with session:
                row = SysTableOwnership(table_name="demo_b", owner="platform")
                session.add(row)
                await session.commit()
                created_at = row.created_at
                assert row.version == 1
                token = set_current_user_id(3030)
                try:
                    row.owner = "demo-service"
                    await session.commit()
                finally:
                    reset_current_user_id(token)
                assert row.version == 2
                assert row.updated_by == 3030
                assert row.updated_at >= created_at
        finally:
            await cast("Any", self._engine).dispose()

    async def test_soft_delete_and_restore(self) -> None:
        """软删只置 `deleted_at`，恢复清空；两者都经 ORM 事件刷新审计。"""
        session = await self._session()
        try:
            async with session:
                row = SysTableOwnership(table_name="demo_c", owner="platform")
                session.add(row)
                await session.commit()
                row.soft_delete()
                assert row.deleted_at is not None
                await session.commit()
                assert row.deleted_at is not None
                row.restore()
                await session.commit()
                assert row.deleted_at is None
        finally:
            await cast("Any", self._engine).dispose()

    async def test_audit_user_is_null_without_context(self) -> None:
        """没有用户上下文时审计人留空（系统任务写入的常态）。"""
        session = await self._session()
        try:
            async with session:
                row = SysTableOwnership(table_name="demo_d", owner="platform")
                session.add(row)
                await session.commit()
                assert (row.created_by, row.updated_by) == (None, None)
        finally:
            await cast("Any", self._engine).dispose()


class TestModelDeclarations(UnitCase):
    """模型声明口径：表名、关键列类型、约束与状态常量。"""

    async def test_base_model_columns_use_snowflake_type(self) -> None:
        """主键与逻辑外键一律 `SnowflakeId`（禁裸 BigInteger 承载雪花 ID）。"""
        columns = SysJob.__table__.c
        assert isinstance(columns.id.type, SnowflakeId)
        assert isinstance(columns.tenant_id.type, SnowflakeId)
        assert isinstance(columns.created_by.type, SnowflakeId)
        assert isinstance(SysJobError.__table__.c.job_id.type, SnowflakeId)

    async def test_json_columns_use_stable_json(self) -> None:
        """多值字段用 `StableJson`（写入内置容器、读回集合类）。"""
        assert isinstance(SysOutbox.__table__.c.payload.type, StableJson)
        assert isinstance(SysEventDeadLetter.__table__.c.payload.type, StableJson)

    async def test_table_names_and_constraints(self) -> None:
        """表名与唯一约束名逐项对齐命名规范。"""
        assert SysJob.__tablename__ == "sys_job"
        assert SysJobError.__tablename__ == "sys_job_error"
        assert SysOutbox.__tablename__ == "sys_outbox"
        assert SysEventConsumed.__tablename__ == "sys_event_consumed"
        assert SysEventDeadLetter.__tablename__ == "sys_event_dead_letter"
        assert SysTableOwnership.__tablename__ == "sys_table_ownership"
        job_constraints = {item.name for item in SysJob.__table__.constraints}
        assert "uq_sys_job_idempotency" in job_constraints
        consumed = {item.name for item in SysEventConsumed.__table__.constraints}
        assert "uq_sys_event_consumed" in consumed
        outbox = {item.name for item in SysOutbox.__table__.constraints}
        assert "uq_sys_outbox_event_id" in outbox

    async def test_indexes_are_declared(self) -> None:
        """作业与发件箱的扫描索引都在（少了就退化成全表扫）。"""
        job_indexes = {index.name for index in SysJob.__table__.indexes}
        assert {
            "idx_sys_job_claim",
            "idx_sys_job_lease",
            "idx_sys_job_type_created",
            "idx_sys_job_creator",
            "idx_sys_job_tenant_status",
        } <= job_indexes
        outbox_indexes = {index.name for index in SysOutbox.__table__.indexes}
        assert {"idx_sys_outbox_dispatch", "idx_sys_outbox_aggregate"} <= outbox_indexes
        dead_letter = {index.name for index in SysEventDeadLetter.__table__.indexes}
        assert "idx_sys_event_dead_letter_status" in dead_letter

    async def test_job_status_constants(self) -> None:
        """六态里四个终态；负载版本与状态默认值对齐。"""
        assert JOB_TERMINAL_STATUSES == ("succeeded", "failed", "canceled", "dead")
        assert DEFAULT_PAYLOAD_VERSION == "1.0.0"
        status_column = SysJob.__table__.c.status
        assert cast("Any", status_column).default.arg == "queued"
        assert cast("Any", SysJob.__table__.c.max_attempts).default.arg == 3


class TestModelsModuleSurface(UnitCase):
    """模块级常量与公开面（宽度 / 精度 / 默认值）。"""

    async def test_constants(self) -> None:
        """补零宽度与十进制精度是四库口径的硬约定。"""
        assert (SQLITE_PADDED_WIDTH, SNOWFLAKE_DECIMAL_PRECISION) == (38, 38)
        assert MAX_ID == (1 << 126) - 1

    async def test_ownership_defaults(self) -> None:
        """归属登记表的默认值（空域 / 租户库 / 启用）。"""
        columns = SysTableOwnership.__table__.c
        assert cast("Any", columns.domain).default.arg == ""
        assert cast("Any", columns.datasource).default.arg == "tenant"
        assert cast("Any", columns.status).default.arg == "enabled"
        assert models_base.BaseDataContract is not None

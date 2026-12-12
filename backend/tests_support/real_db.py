"""三库真库用例的真库断言集（三库方言档共用）。

口径：
- **不自建库、不自建引擎**：三库由 CI 的 `ops.test_db` 建空库、由**初始化阶段**建表播种，
  本模块只经 `tests_support.shared_access.shared_dialect_session`（按方言开会话）读写；
- **只读或「事务内写入后回滚」**：分页 / 主键映射 / 大小写读初始化产物与纯参数求值；
  日期 / 字符串 / 布尔在租户库 `sys_config` 上插一行探针、同事务内读回、随即 `rollback`，
  **库内不留痕**（与基础套「写入后回滚不留痕」同款路径），不建表、不改结构、不提交；
- 三档（MySQL / PostgreSQL / 达梦）跑**同一套断言**：差异由调用方的**期望表**声明
  （大小写命中数 / 微秒是否保留 / 空串是否落 NULL / 尾部空格是否判等），这里不按方言分支；
- 两套断言：**基础套**（建表播种后真连真读写，`test_real_db_dialect.py`）与**方言差异套**
  （`test_real_db_dialect_variance.py`：第一批分页 / 主键映射 / 大小写，第二批日期 / 字符串 / 布尔）。
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from typing import Any

import pytest
from sqlalchemy import Integer, Numeric, cast, false, func, literal, select
from sqlalchemy.engine import make_url

from bms_core.config.models import SysConfig
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import ConfigError
from bms_core.db.sync import DbSession
from bms_core.models.base import utc_now
from bms_core.models.ownership import SysTableOwnership
from bms_core.models.platform.archive import SysArchiveRecord
from bms_core.models.platform.catalog import SysModule
from bms_core.models.tenant.tenant import SysTenant
from tests_support.shared_access import (
    shared_archive_url,
    shared_column_names,
    shared_dialect_session,
    shared_platform_url,
    shared_table_names,
    shared_tenant_url,
)

__all__ = [
    "BIG_INTEGER_PROBE",
    "PAGINATION_PAGE_SIZE",
    "PROBE_CHAR_COUNT",
    "PROBE_KEY_PREFIX",
    "PROBE_TEXT",
    "SEED_CODE_AND_ID",
    "TRAILING_SPACE_QUERY",
    "TRAILING_SPACE_REMARK",
    "UPPERCASE_SEED_CODE",
    "assert_archive_table_ready",
    "assert_big_integer_precision_roundtrip",
    "assert_boolean_roundtrip_and_literal",
    "assert_catalog_seeded",
    "assert_code_lookup_case_semantics",
    "assert_datetime_readback_in_utc",
    "assert_datetime_window_filter",
    "assert_identifiers_reflect_lowercase",
    "assert_ordered_pagination",
    "assert_pagination_out_of_range_is_empty",
    "assert_pagination_page_edges",
    "assert_pagination_pages_join_in_stable_order",
    "assert_primary_key_reads_as_integer",
    "assert_seed_tenants",
    "assert_string_char_length_semantics",
    "assert_string_space_and_empty",
    "assert_table_ownership_seeded",
    "assert_write_rollback_leaves_no_row",
    "ensure_dialect",
]

SEED_CODE_AND_ID = (("demo", 1001), ("acme", 2002))
"""初始化阶段播下的固定种子租户（编码 → 固定主键）。"""

PAGINATION_PAGE_SIZE = 5
"""分页维度的页大小（与基础套升序分页的 5 行口径一致）。"""

BIG_INTEGER_PROBE = 2**125
"""大数精度探针：38 位十进制，恰在雪花宽列 `DECIMAL(38,0)` 的精度上限内。"""

UPPERCASE_SEED_CODE = "DEMO"
"""种子租户 `demo` 的大写写法（大小写比较语义探针）。"""

PROBE_KEY_PREFIX = "test.real_db.variance."
"""方言差异套探针行的键前缀（用例命名空间；行在事务内回滚、不落库）。"""

PROBE_CHAR_COUNT = 255
"""`VARCHAR(255)` 按字符计长的探针长度：255 个汉字（765 字节）+ 1 个 4 字节 emoji 仍在限内。"""

PROBE_TEXT = "汉" * (PROBE_CHAR_COUNT - 1) + "😀"
"""按字符计长探针：255 个字符（含 1 个 4 字节 emoji），按字节限长的列会装不下。"""

TRAILING_SPACE_REMARK = "probe"
"""尾部空格探针的落库值（比较时补两个尾部空格）。"""

TRAILING_SPACE_QUERY = "probe  "
"""尾部空格探针的查询值（PAD SPACE 排序规则下与落库值判等）。"""


async def _platform_count(model: Any) -> int:
    """在共享平台库上数某表行数（经按方言会话）。

    Args:
        model: ORM 模型（取其 `__table__`）。

    Returns:
        int: 行数。
    """
    async with shared_dialect_session(shared_platform_url()) as session:
        statement = select(func.count()).select_from(model)
        return int((await session.execute(statement)).scalar() or 0)


async def assert_seed_tenants() -> None:
    """种子租户已落真库，且主键对齐到测试租户源口径（1001 / 2002）。"""
    async with shared_dialect_session(shared_platform_url()) as session:
        for code, tenant_id in SEED_CODE_AND_ID:
            statement = select(SysTenant.id).where(SysTenant.code == code)
            assert (await session.execute(statement)).scalar() == tenant_id


async def assert_table_ownership_seeded() -> None:
    """表归属登记（启动期接库对账的输入）已在真库播种。"""
    assert await _platform_count(SysTableOwnership) > 0


async def assert_catalog_seeded() -> None:
    """服务目录已在真库播种（平台库准备集 `seed_catalog=True`）。"""
    assert await _platform_count(SysModule) > 0


async def assert_ordered_pagination() -> None:
    """按表名升序分页：首页行数与排序在方言侧一致（`LIMIT/OFFSET` 语法差异由方言承担）。"""
    async with shared_dialect_session(shared_platform_url()) as session:
        statement = select(SysTableOwnership.table_name).order_by(SysTableOwnership.table_name.asc()).limit(5).offset(0)
        names = ConcurrentStableList((await session.execute(statement)).scalars())
    assert 0 < len(names) <= 5
    assert list(names) == sorted(names)


async def assert_archive_table_ready() -> None:
    """归档库独立存在且建出了归档数据行表（三库拓扑的第三库）。

    不假设库为空：共享库长期累积，归档用例写入的行会留在库里，断言「计数 == 0」
    在累积库上必然红（13_10 禁止的空库前提）。这里改为结构与拓扑口径——归档库与平台库
    不是同一库，且归档数据行表已按结构建出（跨方言按反射取表名）。
    """
    archive_url = shared_archive_url()
    assert make_url(archive_url).database != make_url(shared_platform_url()).database
    async with shared_dialect_session(archive_url) as session:
        tables = await shared_table_names(session)
        assert SysArchiveRecord.__tablename__ in tables


async def assert_write_rollback_leaves_no_row() -> None:
    """租户库写入后回滚：方言侧事务语义与异步会话一致（库里不留痕）。"""
    async with shared_dialect_session(shared_tenant_url()) as session:
        session.add(SysConfig(config_key="test.real_db.rollback_probe", value="1", remark="真库回滚探针"))
        await session.flush()
        await session.rollback()
    async with shared_dialect_session(shared_tenant_url()) as session:
        statement = (
            select(func.count()).select_from(SysConfig).where(SysConfig.config_key == "test.real_db.rollback_probe")
        )
        assert int((await session.execute(statement)).scalar() or 0) == 0


def ensure_dialect(dialect: str) -> None:
    """真库档前置：未配置连接串或注入方言与本档不符即跳过（与基础套同口径）。

    为什么跳过而不是失败：并行档只连 PostgreSQL，MySQL / 达梦连接串只由 CI 的三档 job 注入；
    在别档库上跑本档断言会得出「假绿」结论。

    Args:
        dialect: 本档期望的方言（SQLAlchemy 后端名，如 `mysql` / `postgresql` / `dm`）。
    """
    try:
        url = shared_platform_url()
    except ConfigError:
        pytest.skip("未配置真库连接串（BMS_TEST_DB_URL）：真库方言档由 CI 注入")
    backend = make_url(url).get_backend_name()
    if backend != dialect:
        pytest.skip(f"本档只跑 {dialect} 真库：当前注入的是 {backend}")


async def _ownership_total(session: DbSession) -> int:
    """数表归属登记行数（初始化阶段播下，分页维度的总量基准）。

    Args:
        session: 共享平台库会话。

    Returns:
        int: 行数。
    """
    statement = select(func.count()).select_from(SysTableOwnership)
    return int((await session.execute(statement)).scalar() or 0)


async def _ownership_name_page(session: DbSession, *, offset: int) -> ConcurrentStableList[str]:
    """取表归属登记的一页表名（按表名 + 主键稳定序）。

    Args:
        session: 共享平台库会话。
        offset: 起始偏移。

    Returns:
        ConcurrentStableList[str]: 本页表名。
    """
    statement = (
        select(SysTableOwnership.table_name)
        .order_by(SysTableOwnership.table_name.asc(), SysTableOwnership.id.asc())
        .limit(PAGINATION_PAGE_SIZE)
        .offset(offset)
    )
    return ConcurrentStableList((await session.execute(statement)).scalars())


async def _ownership_key_page(session: DbSession, *, offset: int) -> ConcurrentStableList[tuple[str, int]]:
    """取表归属登记的一页排序键（库类别 → 主键），用于跨页衔接与并列稳定序。

    Args:
        session: 共享平台库会话。
        offset: 起始偏移。

    Returns:
        ConcurrentStableList[tuple[str, int]]: 本页排序键。
    """
    statement = (
        select(SysTableOwnership.datasource, SysTableOwnership.id)
        .order_by(SysTableOwnership.datasource.asc(), SysTableOwnership.id.asc())
        .limit(PAGINATION_PAGE_SIZE)
        .offset(offset)
    )
    return ConcurrentStableList(tuple(row) for row in (await session.execute(statement)).all())


async def assert_pagination_page_edges() -> None:
    """分页边界：首页恰取满一页、末页取残余行数（`LIMIT/OFFSET` 边界由方言承担）。"""
    async with shared_dialect_session(shared_platform_url()) as session:
        total = await _ownership_total(session)
        assert total > PAGINATION_PAGE_SIZE
        first = await _ownership_name_page(session, offset=0)
        last_offset = ((total - 1) // PAGINATION_PAGE_SIZE) * PAGINATION_PAGE_SIZE
        last = await _ownership_name_page(session, offset=last_offset)
    assert len(first) == PAGINATION_PAGE_SIZE
    assert len(last) == total - last_offset


async def assert_pagination_out_of_range_is_empty() -> None:
    """`offset` 越过总行数时返回空页（三库对越界偏移都不得报错、不得回落到首页）。"""
    async with shared_dialect_session(shared_platform_url()) as session:
        total = await _ownership_total(session)
        assert total > 0
        rows = await _ownership_name_page(session, offset=total + PAGINATION_PAGE_SIZE)
    assert not rows


async def assert_pagination_pages_join_in_stable_order() -> None:
    """跨页衔接不重不漏，且并列值按主键稳定序（同库类别内主键递增）。"""
    async with shared_dialect_session(shared_platform_url()) as session:
        window = await _window_keys(session)
        first = await _ownership_key_page(session, offset=0)
        second = await _ownership_key_page(session, offset=PAGINATION_PAGE_SIZE)
    keys = list(window)
    assert len(keys) == PAGINATION_PAGE_SIZE * 2
    assert list(first) == keys[:PAGINATION_PAGE_SIZE]
    assert list(second) == keys[PAGINATION_PAGE_SIZE:]
    assert not set(first) & set(second)
    assert len({key[0] for key in keys}) < len(keys), "库类别不足以形成并列值，稳定序无从验证"
    for left, right in pairwise(keys):
        if left[0] == right[0]:
            assert left[1] < right[1]


async def _window_keys(session: DbSession) -> ConcurrentStableList[tuple[str, int]]:
    """取两页宽的排序键窗口（一次查询、同一事务快照，用于与分页结果逐项对齐）。

    Args:
        session: 共享平台库会话。

    Returns:
        ConcurrentStableList[tuple[str, int]]: 排序键窗口。
    """
    statement = (
        select(SysTableOwnership.datasource, SysTableOwnership.id)
        .order_by(SysTableOwnership.datasource.asc(), SysTableOwnership.id.asc())
        .limit(PAGINATION_PAGE_SIZE * 2)
    )
    return ConcurrentStableList(tuple(row) for row in (await session.execute(statement)).all())


async def assert_primary_key_reads_as_integer() -> None:
    """主键映射：种子主键经方言读回为 Python 整数（雪花宽列 `DECIMAL(38,0)` 统一转 `int`）。"""
    primary_key = ConcurrentStableList(column.name for column in SysTenant.__mapper__.primary_key)
    assert list(primary_key) == ["id"]
    async with shared_dialect_session(shared_platform_url()) as session:
        for code, tenant_id in SEED_CODE_AND_ID:
            statement = select(SysTenant.id).where(SysTenant.code == code)
            value = (await session.execute(statement)).scalar()
            assert isinstance(value, int) and not isinstance(value, bool), (
                f"主键读回类型应为整数，实际 {type(value).__name__}"
            )
            assert value == tenant_id


async def assert_big_integer_precision_roundtrip() -> None:
    """大数精度：`DECIMAL(38,0)` 的 2^125 经参数化求值往返，不丢精度、不退化字符串。"""
    probe = Decimal(BIG_INTEGER_PROBE)
    statement = select(cast(literal(probe, Numeric(38, 0)), Numeric(38, 0)))
    async with shared_dialect_session(shared_platform_url()) as session:
        value = (await session.execute(statement)).scalar()
    assert value is not None, "大数求值不得返回空"
    assert not isinstance(value, str), "大数读回不得退化为字符串"
    assert value == probe
    assert int(value) == BIG_INTEGER_PROBE


async def assert_code_lookup_case_semantics(expected_hits: int) -> None:
    """大小写比较语义：大写写法查小写编码，命中数按方言期望表断言。

    Args:
        expected_hits: 本方言的期望命中数（期望表声明，断言内不判方言）。
    """
    statement = select(func.count()).select_from(SysTenant).where(SysTenant.code == UPPERCASE_SEED_CODE)
    async with shared_dialect_session(shared_platform_url()) as session:
        hits = int((await session.execute(statement)).scalar() or 0)
    assert hits == expected_hits


async def assert_identifiers_reflect_lowercase() -> None:
    """标识符小写：表名与列名经方言反射为小写（库内目录大写折叠由方言层还原）。"""
    table_name = SysTenant.__tablename__
    async with shared_dialect_session(shared_platform_url()) as session:
        tables = await shared_table_names(session)
        columns = await shared_column_names(session, table_name)
    assert table_name in tables
    assert [name for name in tables if name.lower() == table_name] == [table_name], "表名出现大写变体"
    assert "id" in columns
    assert "code" in columns


async def _insert_probe(
    session: DbSession,
    *,
    suffix: str,
    value: str,
    remark: str,
    overridden: bool = False,
) -> str:
    """在租户库 `sys_config` 上插一行探针（调用方负责 `rollback`，库内不留痕）。

    为什么落在 `sys_config`：它同时具备布尔（`is_overridden`）、文本（`value` / `remark`）、
    审计时间（`created_at`）三类列，且基础套已在该表上验证过「写入后回滚不留痕」；
    键与 `form_key` 都按用例命名空间派生，不与他人行相撞。

    Args:
        session: 共享租户库会话。
        suffix: 探针键后缀（与 `PROBE_KEY_PREFIX` 组成命名空间内的唯一键）。
        value: `value` 列取值（TEXT）。
        remark: `remark` 列取值（`VARCHAR(255)`）。
        overridden: `is_overridden` 列取值（布尔）。

    Returns:
        str: 探针键（供同事务内按键回读）。
    """
    key = f"{PROBE_KEY_PREFIX}{suffix}"
    session.add(SysConfig(config_key=key, form_key=key, value=value, remark=remark, is_overridden=overridden))
    await session.flush()
    session.expire_all()
    return key


async def assert_datetime_readback_in_utc(*, keeps_microseconds: bool) -> None:
    """日期维度：审计时间读回 naive UTC，秒以下精度按方言期望（保留 / 截断）。

    Args:
        keeps_microseconds: 本方言是否保留微秒（期望表声明，断言内不判方言）。
    """
    async with shared_dialect_session(shared_tenant_url()) as session:
        key = await _insert_probe(session, suffix="datetime", value="1", remark="日期探针")
        statement = select(SysConfig.created_at).where(SysConfig.config_key == key)
        stored = (await session.execute(statement)).scalar_one()
        await session.rollback()
    assert isinstance(stored, datetime), f"时间列读回类型应为 datetime，实际 {type(stored).__name__}"
    assert stored.tzinfo is None, "时间列应按 UTC naive 存储（不带时区）"
    assert abs((utc_now() - stored).total_seconds()) < 600, "落库时间偏离 UTC 当前时间过远（疑按本地时区写入）"
    if keeps_microseconds:
        assert stored.microsecond > 0, "本方言应保留微秒"
    else:
        assert stored.microsecond == 0, "本方言默认 DATETIME 无小数秒，微秒应被丢弃"


async def assert_datetime_window_filter() -> None:
    """日期维度：参数化时间窗（绑定 datetime 上下界）命中自己造的行。"""
    started = utc_now()
    async with shared_dialect_session(shared_tenant_url()) as session:
        key = await _insert_probe(session, suffix="datetime_window", value="1", remark="时间窗探针")
        statement = (
            select(func.count())
            .select_from(SysConfig)
            .where(
                SysConfig.config_key == key,
                SysConfig.created_at >= started - timedelta(minutes=5),
                SysConfig.created_at <= started + timedelta(minutes=5),
            )
        )
        hits = int((await session.execute(statement)).scalar() or 0)
        await session.rollback()
    assert hits == 1


async def assert_string_char_length_semantics() -> None:
    """字符串维度：`VARCHAR(255)` 按**字符**计长（255 字符含 4 字节 emoji，读回等值）。"""
    async with shared_dialect_session(shared_tenant_url()) as session:
        key = await _insert_probe(session, suffix="char_length", value="1", remark=PROBE_TEXT)
        statement = select(SysConfig.remark).where(SysConfig.config_key == key)
        stored = (await session.execute(statement)).scalar_one()
        await session.rollback()
    assert isinstance(stored, str), f"长文本读回类型应为 str，实际 {type(stored).__name__}"
    assert stored == PROBE_TEXT, "长文本读回与写入不一致（截断或字符集不支 4 字节字符）"
    assert len(stored) == PROBE_CHAR_COUNT


async def assert_string_space_and_empty(*, trailing_space_hits: int, empty_stored_as_null: bool) -> None:
    """字符串维度：尾部空格比较语义与空串 / NULL 区分（两者均按方言期望表）。

    Args:
        trailing_space_hits: `'probe'` 与 `'probe  '` 判等时的命中数（PAD SPACE 排序规则下为 1）。
        empty_stored_as_null: 空串是否落为 NULL（Oracle 兼容口径为 True）。
    """
    async with shared_dialect_session(shared_tenant_url()) as session:
        key = await _insert_probe(session, suffix="space", value="", remark=TRAILING_SPACE_REMARK)
        padded = (
            select(func.count())
            .select_from(SysConfig)
            .where(SysConfig.config_key == key, SysConfig.remark == TRAILING_SPACE_QUERY)
        )
        hits = int((await session.execute(padded)).scalar() or 0)
        stored = (await session.execute(select(SysConfig.value).where(SysConfig.config_key == key))).scalar_one()
        await session.rollback()
    assert hits == trailing_space_hits
    if empty_stored_as_null:
        assert stored is None, "本方言把空串按 NULL 存储"
    else:
        assert stored == "", "本方言把空串与 NULL 区分存储"


async def assert_boolean_roundtrip_and_literal() -> None:
    """布尔维度：列往返读回 `bool`，字面量读回 `True`，真值转整数为 `1`（小整数等价表达）。"""
    async with shared_dialect_session(shared_tenant_url()) as session:
        key = await _insert_probe(session, suffix="boolean", value="1", remark="布尔探针", overridden=True)
        stored = (
            await session.execute(select(SysConfig.is_overridden).where(SysConfig.config_key == key))
        ).scalar_one()
        false_hits = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(SysConfig)
                    .where(SysConfig.config_key == key, SysConfig.is_overridden == false())
                )
            ).scalar()
            or 0
        )
        integer_value = (
            await session.execute(select(cast(SysConfig.is_overridden, Integer)).where(SysConfig.config_key == key))
        ).scalar_one()
        literal_value = (await session.execute(select(literal(True)))).scalar()
        await session.rollback()
    assert stored is True, f"布尔列读回应为 True，实际 {stored!r}"
    assert false_hits == 0
    assert integer_value == 1, "布尔真值应等价于整数 1"
    assert literal_value is True, "布尔字面量读回应由 ORM 层归一为 True"

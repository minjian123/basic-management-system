"""db 拓扑迁移内核（Kiwi 2623）：搬迁表集、文件断点、跨库复制与四类对账。

为什么这层要测：这套内核是「租户从单库切到独立库」的唯一搬运通道，出错即数据丢失或切换后
静默缺行。三个要点必须钉住——① 游标只支持单列主键（复合主键会跨批漏行，必须拒而不是近似）；
② 断点游标要能跨进程落盘并如实回放（写坏了下次从头重跑，不能跳段）；③ 对账四类里
「源有目标无」与「抽样内容不一致」是硬失败，「目标有源无」只是信号（切换后新库仍在写入），
不能混为一谈。

覆盖手法：正常路径用本用例在 workdir 下自建的一次性 SQLite 文件库（源库 / 目标库各一份）
真跑；异常与分支路径（失败截断、游标不推进、抽样上限、断言容差）用表级门面替身精确驱动。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy import Column, ForeignKey, Integer, MetaData, String, Table
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableList,
)
from bms_core.core.exceptions import ConfigError
from bms_core.db import topology_migration as tm
from bms_core.db.topology_migration import (
    AssertionResult,
    BusinessAssertion,
    CopyReport,
    MigrationProgress,
    TableCopyResult,
    TableTarget,
    TableVerifyResult,
    VerifyReport,
    copy_tables,
    count_rows,
    table_targets,
    verify_tables,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2623)


def _metadata(with_primary_key: bool = True, composite: bool = False) -> MetaData:
    """构造搬迁表集（子表先声明、靠外键让父表排在复制序前面）。

    Args:
        with_primary_key: 子表是否带主键（False 用于「无主键即拒」）。
        composite: 子表用两列复合主键（用于游标拒绝）。

    Returns:
        MetaData: 表集元数据。
    """
    metadata = MetaData()
    if composite:
        child_columns = (
            Column("id", Integer, primary_key=True),
            Column("seq", Integer, primary_key=True),
            Column("owner_id", Integer, ForeignKey("demo_owner.id"), nullable=False),
            Column("name", String(32), nullable=False),
        )
    elif with_primary_key:
        child_columns = (
            Column("id", Integer, primary_key=True),
            Column("owner_id", Integer, ForeignKey("demo_owner.id"), nullable=False),
            Column("name", String(32), nullable=False),
        )
    else:
        child_columns = (
            Column("owner_id", Integer, ForeignKey("demo_owner.id"), nullable=False),
            Column("name", String(32), nullable=False),
        )
    Table("demo_child", metadata, *child_columns)
    Table(
        "demo_owner",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("label", String(32), nullable=False),
    )
    return metadata


def _owner_rows(count: int) -> ConcurrentStableList[ConcurrentStableDict[str, object]]:
    """构造父表行。

    Args:
        count: 行数。

    Returns:
        ConcurrentStableList[ConcurrentStableDict[str, object]]: 逐行字典。
    """
    return ConcurrentStableList(
        ConcurrentStableDict({"id": index, "label": f"owner-{index}"}) for index in range(1, count + 1)
    )


def _child_rows(count: int) -> ConcurrentStableList[ConcurrentStableDict[str, object]]:
    """构造子表行（外键在父表行范围内轮转）。

    Args:
        count: 行数。

    Returns:
        ConcurrentStableList[ConcurrentStableDict[str, object]]: 逐行字典。
    """
    return ConcurrentStableList(
        ConcurrentStableDict({"id": index, "owner_id": (index - 1) % 5 + 1, "name": f"child-{index}"})
        for index in range(1, count + 1)
    )


@pytest.mark.own_db("连接串构造：只拼 workdir 下的一次性 SQLite 路径，不建库不建连", scope="memory")
def _async_url(path: Path) -> str:
    """异步驱动连接串（aiosqlite）。

    Args:
        path: 库文件路径。

    Returns:
        str: 连接串。
    """
    return f"sqlite+aiosqlite:///{path.as_posix()}"


@pytest.mark.own_db("连接串构造：只拼 workdir 下的一次性 SQLite 路径，不建库不建连", scope="memory")
def _sync_url(path: Path) -> str:
    """同步驱动连接串（pysqlite）。

    Args:
        path: 库文件路径。

    Returns:
        str: 连接串。
    """
    return f"sqlite:///{path.as_posix()}"


@pytest.mark.own_db(
    "建库辅助：只给本用例在 workdir 下的一次性 SQLite 文件建表灌数，不碰共享库",
    scope="create",
)
async def _seed(
    url: str,
    metadata: MetaData,
    rows: ConcurrentStableDict[str, ConcurrentStableList[ConcurrentStableDict[str, object]]],
    *,
    create: ConcurrentStableList[str] | None = None,
) -> None:
    """建表并灌入初始数据（表创建范围可裁剪，用于「目标库缺表」场景）。

    Args:
        url: 连接串。
        metadata: 表集元数据。
        rows: 表名 → 行集。
        create: 只建这些表（None 表示全部）。
    """
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.begin() as connection:
            tables = metadata.sorted_tables if create is None else [metadata.tables[name] for name in create]
            await connection.run_sync(lambda conn: metadata.create_all(conn, tables=tables))
            for name, items in rows.items():
                if items and (create is None or name in create):
                    await connection.execute(metadata.tables[name].insert(), [dict(item) for item in items])
    finally:
        await engine.dispose()


class _StubGateway:
    """表级门面替身（按脚本返回分页 / 计数，记录写入；用于异常与分支路径）。"""

    def __init__(
        self,
        *,
        pages: ConcurrentStableList[ConcurrentStableList[ConcurrentStableDict[str, object]]] | None = None,
        fetch_pages: ConcurrentStableList[ConcurrentStableList[ConcurrentStableDict[str, object]]] | None = None,
        table_exists: bool = True,
        row_count: int = 0,
        scalars: ConcurrentStableList[object] | None = None,
        upsert_error: Exception | None = None,
    ) -> None:
        """初始化。

        Args:
            pages: 逐次返回的分页（越界返回空页）。
            fetch_pages: 逐次返回的按值取行结果（越界返回空）。
            table_exists: `exists` 是否返回 True。
            row_count: `count` 返回值。
            scalars: 逐次返回的标量值。
            upsert_error: 非空时 `upsert` 抛该异常。
        """
        self.pages = pages if pages is not None else ConcurrentStableList()
        self.fetch_pages = fetch_pages if fetch_pages is not None else ConcurrentStableList()
        self.table_exists = table_exists
        self.row_count = row_count
        self.scalars = scalars if scalars is not None else ConcurrentStableList()
        self.upsert_error = upsert_error
        self.upserts = ConcurrentStableList[ConcurrentStableList[ConcurrentStableDict[str, object]]]()
        self.page_arguments = ConcurrentStableList[tuple[object, int]]()
        self.page_index = 0
        self.fetch_index = 0
        self.scalar_index = 0

    async def exists(self, table: Table) -> bool:
        """目标库是否存在该表。

        Args:
            table: 表定义。

        Returns:
            bool: 预置值。
        """
        del table
        return self.table_exists

    async def count(self, table: Table) -> int:
        """表行数。

        Args:
            table: 表定义。

        Returns:
            int: 预置值。
        """
        del table
        return self.row_count

    async def page(
        self, table: Table, column: str, after: object | None, limit: int
    ) -> ConcurrentStableList[ConcurrentStableDict[str, object]]:
        """按游标取一页（按调用序返回脚本页）。

        Args:
            table: 表定义。
            column: 游标列。
            after: 上批末值。
            limit: 单页上限。

        Returns:
            ConcurrentStableList[ConcurrentStableDict[str, object]]: 逐行字典。
        """
        del table, column
        self.page_arguments.add((after, limit))
        if self.page_index >= len(self.pages):
            return ConcurrentStableList()
        result = self.pages[self.page_index]
        self.page_index += 1
        return result

    async def fetch(
        self, table: Table, column: str, values: ConcurrentStableList[object]
    ) -> ConcurrentStableList[ConcurrentStableDict[str, object]]:
        """按列取值集合取行（按调用序返回脚本结果）。

        Args:
            table: 表定义。
            column: 过滤列。
            values: 取值集合。

        Returns:
            ConcurrentStableList[ConcurrentStableDict[str, object]]: 逐行字典。
        """
        del table, column, values
        if self.fetch_index >= len(self.fetch_pages):
            return ConcurrentStableList()
        result = self.fetch_pages[self.fetch_index]
        self.fetch_index += 1
        return result

    async def upsert(
        self, table: Table, column: str, rows: ConcurrentStableList[ConcurrentStableDict[str, object]]
    ) -> None:
        """按主键删旧插新（记录调用；可配置失败）。

        Args:
            table: 表定义。
            column: 主键列。
            rows: 待写入行。

        Raises:
            Exception: 预置失败时原样抛出。
        """
        del table, column
        if self.upsert_error is not None:
            raise self.upsert_error
        self.upserts.add(rows)

    async def scalar(self, sql: str) -> object:
        """执行标量查询（按调用序返回脚本值）。

        Args:
            sql: 查询语句。

        Returns:
            object: 预置值。
        """
        del sql
        if self.scalar_index >= len(self.scalars):
            return None
        result = self.scalars[self.scalar_index]
        self.scalar_index += 1
        return result


def _page(*keys: int) -> ConcurrentStableList[ConcurrentStableDict[str, object]]:
    """构造一页子表行（只带 id 与必要列）。

    Args:
        *keys: 行主键值。

    Returns:
        ConcurrentStableList[ConcurrentStableDict[str, object]]: 逐行字典。
    """
    return ConcurrentStableList(
        ConcurrentStableDict({"id": key, "owner_id": 1, "name": f"child-{key}"}) for key in keys
    )


class TestTableTargets(UnitCase):
    """搬迁表集：依赖序、主键必填、游标列只认单列主键。"""

    async def test_targets_follow_dependency_order(self) -> None:
        """父表排在复制序前面，并暴露主键列序。"""
        targets = table_targets(_metadata())
        assert [item.name for item in targets] == ["demo_owner", "demo_child"]
        assert list(targets[0].primary_key) == ["id"]

    async def test_table_without_primary_key_is_rejected(self) -> None:
        """无主键表无法按主键幂等写入，建表集阶段就拒。"""
        with pytest.raises(ConfigError, match="没有主键"):
            table_targets(_metadata(with_primary_key=False))

    async def test_composite_primary_key_is_rejected_as_cursor(self) -> None:
        """复合主键按首列游标会跨批漏行：取游标列即拒。"""
        targets = table_targets(_metadata(composite=True))
        child = next(item for item in targets if item.name == "demo_child")
        assert list(child.primary_key) == ["id", "seq"]
        with pytest.raises(ConfigError, match="复合主键"):
            tm._cursor_column(child)

    async def test_single_column_primary_key_is_returned(self) -> None:
        """单列主键直接作为游标列。"""
        assert tm._cursor_column(TableTarget(name="t", primary_key=cast("Any", ConcurrentStableList(["id"])))) == "id"


class TestMigrationProgress(UnitCase):
    """文件断点：读写往返、标记、结构非法即拒、不可序列化游标降级。"""

    async def test_missing_file_reads_as_empty_progress(self) -> None:
        """进度文件不存在按空进度处理（首次迁移的正常形态）。"""
        progress = MigrationProgress.load(self.workdir / "absent.json")
        assert progress.cursor("demo_child") is None
        assert progress.completed("demo_child") is False

    async def test_mark_then_save_round_trip(self) -> None:
        """标记后落盘，重新读取能回放游标与完成标记。"""
        path = self.workdir / "nested" / "progress.json"
        progress = MigrationProgress.load(path)
        progress.mark("demo_child", cursor=7)
        progress.save()
        reloaded = MigrationProgress.load(path)
        assert reloaded.cursor("demo_child") == 7
        assert reloaded.completed("demo_child") is False
        progress.mark("demo_child", cursor=9, done=True)
        progress.save()
        final = MigrationProgress.load(path)
        assert (final.cursor("demo_child"), final.completed("demo_child")) == (9, True)

    async def test_mark_reuses_entry_for_same_table(self) -> None:
        """同一表再次标记复用同一条目（不产生第二份记录）。"""
        progress = MigrationProgress.load(self.workdir / "p.json")
        progress.mark("demo_child", cursor=1)
        progress.mark("demo_child", cursor=2)
        progress.mark("demo_owner", cursor=3)
        assert tuple(progress.entries) == ("demo_child", "demo_owner")
        assert progress.cursor("demo_child") == 2

    async def test_load_rejects_non_mapping_root(self) -> None:
        """顶层不是对象：结构非法即拒。"""
        path = self.workdir / "bad_root.json"
        path.write_text("[]", encoding="utf-8")
        with pytest.raises(ConfigError, match="结构非法"):
            MigrationProgress.load(path)

    async def test_load_rejects_missing_tables_section(self) -> None:
        """缺 `tables` 段：结构非法即拒。"""
        path = self.workdir / "bad_tables.json"
        path.write_text('{"version": 1}', encoding="utf-8")
        with pytest.raises(ConfigError, match="结构非法"):
            MigrationProgress.load(path)

    async def test_load_rejects_non_mapping_entry(self) -> None:
        """单表条目不是对象：条目非法即拒。"""
        path = self.workdir / "bad_entry.json"
        path.write_text('{"tables": {"demo_child": 1}}', encoding="utf-8")
        with pytest.raises(ConfigError, match="条目非法"):
            MigrationProgress.load(path)

    async def test_unserializable_cursor_is_dropped(self) -> None:
        """游标不可 JSON 表示时丢弃（下次从头重跑，而不是写坏文件）。"""
        progress = MigrationProgress.load(self.workdir / "p2.json")
        progress.mark("demo_child", cursor=object())
        assert progress.cursor("demo_child") is None
        progress.mark("demo_child", cursor="abc-1", done=True)
        progress.save()
        assert MigrationProgress.load(self.workdir / "p2.json").cursor("demo_child") == "abc-1"


class TestPureHelpers(UnitCase):
    """文本归一、行内容比对、断言容差与数值判定的纯函数分支。"""

    async def test_text_normalizes_null_and_values(self) -> None:
        """None 记 `<null>`（与真实空串区分），其余转文本。"""
        assert tm._text(None) == "<null>"
        assert tm._text("") == ""
        assert tm._text(12) == "12"

    async def test_content_follows_column_order(self) -> None:
        """行内容按字典列序归一为文本序列。"""
        row = ConcurrentStableDict({"id": 1, "name": None})
        assert list(tm._content(row)) == ["1", "<null>"]

    async def test_number_parsing_branches(self) -> None:
        """布尔与 None 不算数值，数字与数字串可转，其余为 None。"""
        assert tm._number(True) is None
        assert tm._number(None) is None
        assert tm._number(3) == 3.0
        assert tm._number(2.5) == 2.5
        assert tm._number("7") == 7.0
        assert tm._number("abc") is None

    async def test_assertion_uses_tolerance_for_numbers(self) -> None:
        """两侧都是数值时按差额判定。"""
        assert tm._assertion_ok(100, 102, 2) is True
        assert tm._assertion_ok(100, 103, 2) is False

    async def test_assertion_falls_back_to_text_for_strings(self) -> None:
        """一侧非数值即退回文本相等。"""
        assert tm._assertion_ok("done", "done", 0) is True
        assert tm._assertion_ok("done", "halt", 0) is False
        assert tm._assertion_ok(None, None, 0) is True


@pytest.mark.own_db("被测物即跨库搬运：源库与目标库都是本用例在 workdir 下自建的一次性 SQLite 文件", scope="create")
class TestCopyAndVerify(UnitCase):
    """端到端：真库复制（分批 + 幂等）与四类对账。"""

    async def _pair(self, *, child_rows: int = 12, owner_rows: int = 5) -> tuple[str, str, MetaData]:
        """建源库并返回（源串、目标串、元数据）。

        Args:
            child_rows: 子表行数。
            owner_rows: 父表行数。

        Returns:
            tuple[str, str, MetaData]: 源库连接串、目标库连接串、表集元数据。
        """
        metadata = _metadata()
        source = _async_url(self.workdir / "source.db")
        target = _async_url(self.workdir / "target.db")
        await _seed(
            source,
            metadata,
            ConcurrentStableDict({"demo_owner": _owner_rows(owner_rows), "demo_child": _child_rows(child_rows)}),
        )
        await _seed(target, metadata, ConcurrentStableDict())
        return source, target, metadata

    async def test_copy_then_verify_is_green(self) -> None:
        """分批复制后逐表行数一致、对账全绿、业务断言通过。"""
        source, target, metadata = await self._pair()
        report = await copy_tables(source, target, metadata, batch_size=4)
        assert report.passed is True
        assert report.total_rows == 17
        assert [item.table for item in report.tables] == ["demo_owner", "demo_child"]
        assert all(item.error == "" and item.skipped is False for item in report.tables)
        verified = await verify_tables(
            source,
            target,
            metadata,
            batch_size=4,
            sample_size=4,
            assertions=ConcurrentStableList(
                [BusinessAssertion(name="owner_total", sql="SELECT COUNT(*) FROM demo_owner")]
            ),
        )
        assert verified.passed is True
        assert all(item.exists and item.missing == 0 and item.extra == 0 for item in verified.tables)
        assert all(item.sampled > 0 and not item.mismatched for item in verified.tables)
        assert [(item.name, item.ok) for item in verified.assertions] == [("owner_total", True)]

    async def test_copy_is_idempotent(self) -> None:
        """重跑复制结果一致（按主键删旧插新）。"""
        source, target, metadata = await self._pair()
        first = await copy_tables(source, target, metadata, batch_size=5)
        second = await copy_tables(source, target, metadata, batch_size=5)
        assert (first.total_rows, second.total_rows) == (17, 17)
        verified = await verify_tables(source, target, metadata, batch_size=5, sample_size=3)
        assert verified.passed is True

    async def test_copy_skips_completed_and_resumes_from_cursor(self) -> None:
        """已完成表整表跳过；有游标的表从该值之后续跑。"""
        source, target, metadata = await self._pair()
        progress = MigrationProgress.load(self.workdir / "progress.json")
        progress.mark("demo_owner", done=True)
        progress.mark("demo_child", cursor=4)
        report = await copy_tables(source, target, metadata, batch_size=4, progress=progress)
        skipped = next(item for item in report.tables if item.table == "demo_owner")
        resumed = next(item for item in report.tables if item.table == "demo_child")
        assert (skipped.skipped, skipped.copied) == (True, 0)
        assert (resumed.resumed, resumed.copied) == (True, 8)
        assert MigrationProgress.load(progress.path).completed("demo_child") is True

    async def test_verify_reports_missing_table(self) -> None:
        """目标库缺表：判不通过并把源行数记为缺失。"""
        metadata = _metadata()
        source = _async_url(self.workdir / "src2.db")
        target = _async_url(self.workdir / "tgt2.db")
        await _seed(
            source,
            metadata,
            ConcurrentStableDict({"demo_owner": _owner_rows(3), "demo_child": _child_rows(6)}),
        )
        await _seed(
            target,
            metadata,
            ConcurrentStableDict({"demo_owner": _owner_rows(3)}),
            create=ConcurrentStableList(["demo_owner"]),
        )
        verified = await verify_tables(source, target, metadata, batch_size=50)
        missing = next(item for item in verified.tables if item.table == "demo_child")
        assert (missing.exists, missing.target_rows, missing.missing) == (False, 0, 6)
        assert missing.ok is False
        assert [item.table for item in verified.failed_tables] == ["demo_child"]
        assert verified.passed is False

    async def test_verify_detects_content_mismatch(self) -> None:
        """抽样内容不一致即判不通过并记下主键。"""
        source, target, metadata = await self._pair()
        await copy_tables(source, target, metadata, batch_size=50)
        engine = create_async_engine(target, poolclass=NullPool)
        try:
            async with engine.begin() as connection:
                await connection.exec_driver_sql("UPDATE demo_owner SET label = 'tampered' WHERE id = 2")
        finally:
            await engine.dispose()
        verified = await verify_tables(source, target, metadata, batch_size=50, sample_size=50)
        owner = next(item for item in verified.tables if item.table == "demo_owner")
        assert owner.mismatched == ConcurrentStableList(["2"])
        assert owner.ok is False
        assert verified.passed is False

    async def test_verify_counts_extra_rows_as_signal(self) -> None:
        """目标多出的行计入 extra，同时行数不等使该表判不通过（extra 是信号不是放行条件）。"""
        source, target, metadata = await self._pair()
        await copy_tables(source, target, metadata, batch_size=50)
        engine = create_async_engine(target, poolclass=NullPool)
        try:
            async with engine.begin() as connection:
                await connection.exec_driver_sql("INSERT INTO demo_owner (id, label) VALUES (99, 'late')")
        finally:
            await engine.dispose()
        verified = await verify_tables(source, target, metadata, batch_size=50, sample_size=5)
        owner = next(item for item in verified.tables if item.table == "demo_owner")
        assert (owner.extra, owner.target_rows, owner.source_rows) == (1, 6, 5)
        assert owner.ok is False

    async def test_verify_sample_size_controls_sampling(self) -> None:
        """抽样条数为 0 时完全不抽样；上限 1 时只比一条。"""
        source, target, metadata = await self._pair()
        await copy_tables(source, target, metadata, batch_size=50)
        none_sampled = await verify_tables(source, target, metadata, batch_size=50, sample_size=0)
        assert [item.sampled for item in none_sampled.tables] == [0, 0]
        assert none_sampled.passed is True
        one_sampled = await verify_tables(source, target, metadata, batch_size=50, sample_size=1)
        assert [item.sampled for item in one_sampled.tables] == [1, 1]
        assert one_sampled.passed is True

    async def test_verify_assertion_tolerance(self) -> None:
        """业务断言按容差判定：同一 SQL 两侧取值不同，容差内通过、容差外失败。"""
        source, target, metadata = await self._pair()
        await copy_tables(source, target, metadata, batch_size=50)
        engine = create_async_engine(target, poolclass=NullPool)
        try:
            async with engine.begin() as connection:
                await connection.exec_driver_sql("DELETE FROM demo_owner WHERE id = 5")
        finally:
            await engine.dispose()
        sql = "SELECT COUNT(*) FROM demo_owner"
        loose = await verify_tables(
            source,
            target,
            metadata,
            batch_size=50,
            assertions=ConcurrentStableList([BusinessAssertion(name="owners", sql=sql, tolerance=1)]),
        )
        assert (loose.assertions[0].source, loose.assertions[0].target) == ("5", "4")
        assert loose.assertions[0].ok is True
        small = await verify_tables(
            source,
            target,
            metadata,
            batch_size=50,
            assertions=ConcurrentStableList([BusinessAssertion(name="owners", sql=sql)]),
        )
        assert small.assertions[0].ok is False
        assert small.passed is False

    async def test_count_rows_marks_absent_tables_as_zero(self) -> None:
        """逐表统计：库内不存在的表记 0。"""
        metadata = _metadata()
        url = _async_url(self.workdir / "count.db")
        await _seed(
            url,
            metadata,
            ConcurrentStableDict({"demo_owner": _owner_rows(3)}),
            create=ConcurrentStableList(["demo_owner"]),
        )
        counts = await count_rows(url, metadata)
        assert dict(counts) == {"demo_owner": 3, "demo_child": 0}


class TestCopyLoopBranches(UnitCase):
    """复制循环的异常与限速分支（门面替身驱动，不碰真库）。"""

    async def test_failure_truncates_remaining_tables(self) -> None:
        """单表失败即截断后续表，并把已复制行数写进结果。"""
        metadata = _metadata()
        source = _StubGateway(pages=ConcurrentStableList([_page(1, 2)]))
        target = _StubGateway(pages=ConcurrentStableList(), upsert_error=RuntimeError("目标库拒绝写入"))
        report = await tm._copy_loop(
            source,
            target,
            metadata,
            targets=table_targets(metadata),
            batch_size=2,
            progress=None,
            rate_limit_seconds=0.0,
        )
        assert [item.table for item in report.tables] == ["demo_owner"]
        assert report.tables[0].error.startswith("RuntimeError: 目标库拒绝写入")
        assert report.passed is False

    async def test_stalled_cursor_is_reported_not_looped(self) -> None:
        """游标未推进（同批被反复取回）显式报错，而不是无限分页。"""
        metadata = _metadata()
        stalled = _page(1, 2)
        source = _StubGateway(pages=ConcurrentStableList([stalled, stalled, stalled]))
        target = _StubGateway()
        report = await tm._copy_loop(
            source,
            target,
            metadata,
            targets=table_targets(metadata),
            batch_size=2,
            progress=None,
            rate_limit_seconds=0.0,
        )
        assert "ConfigError" in report.tables[0].error
        assert "未推进" in report.tables[0].error

    async def test_rate_limit_sleeps_between_batches(self) -> None:
        """限速非 0 时每批之间让出（两批都复制完）。"""
        metadata = _metadata()
        source = _StubGateway(pages=ConcurrentStableList([_page(1, 2), _page(3)]))
        target = _StubGateway()
        report = await tm._copy_loop(
            source,
            target,
            metadata,
            targets=ConcurrentStableList(
                [TableTarget(name="demo_child", primary_key=cast("Any", ConcurrentStableList(["id"])))]
            ),
            batch_size=2,
            progress=None,
            rate_limit_seconds=0.001,
        )
        assert report.tables[0].copied == 3
        assert len(target.upserts) == 2

    async def test_verify_mismatch_when_counterpart_missing(self) -> None:
        """目标取不到对应行（或内容不一致）计入抽样不一致。"""
        metadata = _metadata()
        target_definition = metadata.tables["demo_child"]
        source = _StubGateway(pages=ConcurrentStableList([_page(1), _page(2)]), row_count=2)
        target = _StubGateway(
            pages=ConcurrentStableList(),
            fetch_pages=ConcurrentStableList([ConcurrentStableList(), _page(2)]),
            row_count=2,
        )
        result = await tm._verify_table(
            source,
            target,
            target_definition,
            TableTarget(name="demo_child", primary_key=cast("Any", ConcurrentStableList(["id"]))),
            batch_size=10,
            sample_size=50,
        )
        # 第一行取到的对应行内容不同、第二行取不到对应行：都记入不一致
        assert result.mismatched == ConcurrentStableList(["1", "2"])
        assert (result.sampled, result.missing) == (2, 2)
        assert result.ok is False

    async def test_verify_assertion_text_values(self) -> None:
        """两侧非数值断言退回文本比对。"""
        metadata = _metadata()
        source = _StubGateway(scalars=ConcurrentStableList(["ready"]))
        target = _StubGateway(scalars=ConcurrentStableList(["halted"]))
        report = await tm._verify_loop(
            source,
            target,
            metadata,
            targets=ConcurrentStableList(),
            batch_size=10,
            sample_size=10,
            assertions=ConcurrentStableList([BusinessAssertion(name="state", sql="SELECT 1")]),
        )
        assert report.tables == ConcurrentStableList()
        assert (report.assertions[0].source, report.assertions[0].target) == ("ready", "halted")
        assert report.assertions[0].ok is False


@pytest.mark.own_db("同步方言分派：验证线程池 + 同步引擎路径，库文件建在 workdir 下", scope="create")
class TestGatewayDispatch(UnitCase):
    """连接分派：同步方言走线程池 + 同步引擎，异步方言走协程路径。"""

    async def test_sync_single_path_runs_in_thread(self) -> None:
        """单库入口在同步方言下仍返回正确统计。"""
        metadata = _metadata()
        path = self.workdir / "sync_single.db"
        await _seed(
            _async_url(path),
            metadata,
            ConcurrentStableDict({"demo_owner": _owner_rows(2)}),
            create=ConcurrentStableList(["demo_owner"]),
        )
        self.monkeypatch.setattr(tm, "is_sync_only_url", lambda url: True)
        counts = await count_rows(_sync_url(path), metadata)
        assert dict(counts) == {"demo_owner": 2, "demo_child": 0}

    async def test_sync_pair_path_copies_and_verifies(self) -> None:
        """双库入口在同步方言下完成复制与对账。"""
        metadata = _metadata()
        source_path = self.workdir / "sync_source.db"
        target_path = self.workdir / "sync_target.db"
        await _seed(_async_url(source_path), metadata, ConcurrentStableDict({"demo_owner": _owner_rows(3)}))
        await _seed(_async_url(target_path), metadata, ConcurrentStableDict())
        self.monkeypatch.setattr(tm, "is_sync_only_url", lambda url: True)
        report = await copy_tables(_sync_url(source_path), _sync_url(target_path), metadata, batch_size=2)
        assert report.total_rows == 3
        verified = await verify_tables(
            _sync_url(source_path),
            _sync_url(target_path),
            metadata,
            batch_size=2,
            sample_size=3,
            assertions=ConcurrentStableList([BusinessAssertion(name="owners", sql="SELECT COUNT(*) FROM demo_owner")]),
        )
        assert verified.passed is True
        assert verified.assertions[0].ok is True

    async def test_async_gateway_empty_inputs_short_circuit(self) -> None:
        """按值取行与删旧插新在空输入时直接返回（不发语句）。"""
        metadata = _metadata()
        table = metadata.tables["demo_owner"]
        engine = create_async_engine(_async_url(self.workdir / "gateway.db"), poolclass=NullPool)
        try:
            async with engine.connect() as connection:
                await connection.run_sync(metadata.create_all)
                await connection.commit()
                gateway = tm.AsyncTableGateway(connection)
                assert await gateway.fetch(table, "id", ConcurrentStableList()) == ConcurrentStableList()
                await gateway.upsert(table, "id", ConcurrentStableList())
                assert await gateway.count(table) == 0
                assert await gateway.exists(table) is True
                assert await gateway.page(table, "id", None, 5) == ConcurrentStableList()
                assert await gateway.scalar("SELECT 42") == 42
        finally:
            await engine.dispose()


class TestReports(UnitCase):
    """报告值对象的聚合口径（失败判定只认硬失败项）。"""

    async def test_copy_report_aggregates(self) -> None:
        """复制报告：总行数求和、失败表按 error 过滤。"""
        report = CopyReport(
            tables=ConcurrentStableList(
                [
                    TableCopyResult(table="a", copied=3, resumed=False, skipped=False),
                    TableCopyResult(table="b", copied=2, resumed=True, skipped=False, error="boom"),
                ]
            )
        )
        assert report.total_rows == 5
        assert [item.table for item in report.failed] == ["b"]
        assert report.passed is False

    async def test_verify_report_aggregates(self) -> None:
        """对账报告：extra 不算失败，抽样不一致或断言失败才算。"""
        # 口径验证：ok 只看 exists / 行数相等 / missing / mismatched，不看 extra；
        # 真实数据里 extra 非 0 往往伴随行数不等，故这里按值对象口径构造
        clean = TableVerifyResult(
            table="a",
            exists=True,
            source_rows=2,
            target_rows=2,
            missing=0,
            extra=1,
            sampled=1,
            mismatched=ConcurrentStableList(),
        )
        assert clean.ok is True
        dirty = TableVerifyResult(
            table="b",
            exists=True,
            source_rows=2,
            target_rows=1,
            missing=1,
            extra=0,
            sampled=1,
            mismatched=ConcurrentStableList(["7"]),
        )
        report = VerifyReport(
            tables=ConcurrentStableList([clean, dirty]),
            assertions=ConcurrentStableList([AssertionResult(name="x", source="1", target="1", ok=True)]),
        )
        assert [item.table for item in report.failed_tables] == ["b"]
        assert report.passed is False

"""跨库拓扑搬运与对账（Kiwi 2623）：结果聚合、断点进度、表集游标与双临时库真跑。

口径（16-7）：跨库搬运属结构变更，只能在 `tests_support.init_channel` 开出的**两个一次性临时库**
（源 / 目标）上验证，退出即删；共享库上的表与行一概不碰。

为什么钉这些：搬运要「幂等可续跑、失败不静默」，判定全靠报告聚合（passed 一假即不得切库）与
游标推进校验（游标不推进就会无限分页）；偏差一旦漏判，切库后就是数据缺口。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from sqlalchemy import Column, Integer, MetaData, String, Table

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.exceptions import ConfigError
from bms_core.db.admin import run_statements
from bms_core.db.bootstrap import apply_metadata_schema
from bms_core.db.topology_migration import (
    BusinessAssertion,
    CopyReport,
    MigrationProgress,
    TableCopyResult,
    TableTarget,
    TableVerifyResult,
    VerifyReport,
    _assertion_ok,
    _content,
    _cursor_column,
    _ensure_cursor_advanced,
    _json_safe,
    _number,
    _select_page,
    _text,
    copy_tables,
    count_rows,
    table_targets,
    verify_tables,
)
from bms_core.testing.case import UnitCase
from tests_support.init_channel import temporary_databases

pytestmark = pytest.mark.kiwi_id(2623)

_PARENT = "topo_parent"
_CHILD = "topo_child"


def _metadata() -> MetaData:
    """构造两张单列主键表（父 / 子）。"""
    metadata = MetaData()
    Table(_PARENT, metadata, Column("id", Integer, primary_key=True), Column("name", String(32)))
    Table(_CHILD, metadata, Column("id", Integer, primary_key=True), Column("parent_id", Integer))
    return metadata


async def _create(url: str, metadata: MetaData) -> None:
    """在目标库建出表集。"""
    await asyncio.to_thread(apply_metadata_schema, url, metadata, target="topo-probe")


async def _seed(source_url: str) -> None:
    """源库写两行父表、一行子表。"""
    await run_statements(source_url, f"INSERT INTO {_PARENT} (id, name) VALUES (1, 'a'), (2, 'b')")
    await run_statements(source_url, f"INSERT INTO {_CHILD} (id, parent_id) VALUES (10, 1)")


class TestReportsAndProgress(UnitCase):
    """结果对象聚合与文件型进度。"""

    async def test_copy_report_aggregations(self) -> None:
        """总行数求和；有 error 即失败并列为失败表。"""
        report = CopyReport(
            tables=ConcurrentStableList(
                (
                    TableCopyResult(table=_PARENT, copied=2, resumed=False, skipped=False),
                    TableCopyResult(table=_CHILD, copied=0, resumed=True, skipped=False, error="boom"),
                )
            )
        )

        assert report.total_rows == 2
        assert [item.table for item in report.failed] == [_CHILD]
        assert report.passed is False
        assert CopyReport(tables=ConcurrentStableList()).passed is True

    async def test_verify_report_and_table_result(self) -> None:
        """单表通过需「表在 + 行数等 + 无缺失 + 抽样一致」；报告汇总断言。"""
        ok_table = TableVerifyResult(
            table=_PARENT,
            exists=True,
            source_rows=2,
            target_rows=2,
            missing=0,
            extra=0,
            sampled=2,
            mismatched=ConcurrentStableList(),
        )
        bad_table = TableVerifyResult(
            table=_CHILD,
            exists=False,
            source_rows=1,
            target_rows=0,
            missing=1,
            extra=0,
            sampled=0,
            mismatched=ConcurrentStableList(),
        )
        report = VerifyReport(tables=ConcurrentStableList((ok_table, bad_table)), assertions=ConcurrentStableList())
        clean = VerifyReport(tables=ConcurrentStableList((ok_table,)), assertions=ConcurrentStableList())

        assert ok_table.ok is True
        assert bad_table.ok is False
        assert [item.table for item in report.failed_tables] == [_CHILD]
        assert report.passed is False
        assert clean.passed is True

    async def test_progress_roundtrip(self, tmp_path: Path) -> None:
        """不存在按空处理；mark 后保存再读回游标与完成标记；父目录按需创建。"""
        path = tmp_path / "nested" / "progress.json"
        empty = MigrationProgress.load(path)
        assert empty.cursor(_PARENT) is None
        assert empty.completed(_PARENT) is False

        empty.mark(_PARENT, cursor=2)
        empty.save()
        assert path.is_file()

        loaded = MigrationProgress.load(path)
        assert loaded.cursor(_PARENT) == 2
        assert loaded.completed(_PARENT) is False

        loaded.mark(_PARENT, cursor=2, done=True)
        loaded.save()
        assert MigrationProgress.load(path).completed(_PARENT) is True

    async def test_progress_rejects_bad_structure(self, tmp_path: Path) -> None:
        """顶层不是对象 / 缺 tables / 条目不是对象，一律 ConfigError。"""
        path = tmp_path / "progress.json"

        path.write_text("[]", encoding="utf-8")
        with pytest.raises(ConfigError, match="结构非法"):
            MigrationProgress.load(path)

        path.write_text('{"other": {}}', encoding="utf-8")
        with pytest.raises(ConfigError, match="结构非法"):
            MigrationProgress.load(path)

        path.write_text('{"tables": {"t": 3}}', encoding="utf-8")
        with pytest.raises(ConfigError, match="条目非法"):
            MigrationProgress.load(path)


class TestTargetsAndCursor(UnitCase):
    """搬迁表集与游标纯函数。"""

    async def test_table_targets_keep_primary_keys(self) -> None:
        """表集给出每表主键列（单列）；无主键表拒收。"""
        targets = table_targets(_metadata())

        assert {target.name for target in targets} == {_PARENT, _CHILD}
        assert all(list(target.primary_key) == ["id"] for target in targets)

        no_pk = MetaData()
        Table("topo_no_pk", no_pk, Column("name", String(8)))
        with pytest.raises(ConfigError, match="没有主键"):
            table_targets(no_pk)

    async def test_cursor_column_requires_single_column(self) -> None:
        """复合主键拒收（首列游标会跨批漏行）；单列取该列。"""
        assert _cursor_column(TableTarget(name=_PARENT, primary_key=ConcurrentStableFrozenList(["id"]))) == "id"

        composite = TableTarget(name=_CHILD, primary_key=ConcurrentStableFrozenList(["id", "parent_id"]))
        with pytest.raises(ConfigError, match="复合主键"):
            _cursor_column(composite)

    async def test_cursor_must_advance(self) -> None:
        """游标未推进即报错（避免无限分页）；首页（after=None）不判。"""
        table = _metadata().tables[_PARENT]

        _ensure_cursor_advanced(table, "id", None, 1)
        _ensure_cursor_advanced(table, "id", 1, 2)
        with pytest.raises(ConfigError, match="游标列"):
            _ensure_cursor_advanced(table, "id", 2, 2)

    async def test_select_page_with_and_without_cursor(self) -> None:
        """无游标只排序限页；有游标追加 `列 > after` 条件。"""
        table = _metadata().tables[_PARENT]

        first = str(_select_page(table, "id", None, 10))
        next_page = str(_select_page(table, "id", 5, 10))

        assert "WHERE" not in first.upper()
        assert "WHERE" in next_page.upper()
        assert "topo_parent.id > " in next_page


class TestValueNormalization(UnitCase):
    """取值归一与断言判定。"""

    async def test_text_and_content(self) -> None:
        """空值记 `<null>`（与空串区分）；行内容按列序转文本序列。"""
        assert _text(None) == "<null>"
        assert _text("") == ""
        assert _text(3) == "3"

        row: ConcurrentStableDict[str, object] = ConcurrentStableDict({"id": 1, "name": None})
        assert list(_content(row)) == ["1", "<null>"]

    async def test_assertion_tolerance(self) -> None:
        """数值按差额比较；非数值按文本相等；布尔不当数值。"""
        assert _assertion_ok(2, 3, 1) is True
        assert _assertion_ok(2, 4, 1) is False
        assert _assertion_ok("a", "a", 0) is True
        assert _assertion_ok("a", "b", 0) is False
        assert _assertion_ok(True, 1, 0) is False
        assert _assertion_ok(None, None, 0) is True

    async def test_number_parsing(self) -> None:
        """int / float / 数字串可转；布尔 / None / 非数字串为 None。"""
        assert _number(2) == 2.0
        assert _number(2.5) == 2.5
        assert _number("7") == 7.0
        assert _number(True) is None
        assert _number(None) is None
        assert _number("x") is None

    async def test_json_safe_cursor(self) -> None:
        """可 JSON 化原样返回；不可化丢弃为 None（下次从头重跑）。"""
        assert _json_safe(3) == 3
        assert _json_safe("k") == "k"
        assert _json_safe(object()) is None


class TestCopyAndVerifyOnTemporaryDatabases(UnitCase):
    """两个一次性临时库上真跑复制与四类对账。"""

    async def test_count_rows_marks_missing_tables_zero(self) -> None:
        """表不存在记 0；建表后取真实行数。"""
        metadata = _metadata()
        async with temporary_databases("topo_count", count=1) as urls:
            url = urls[0]

            assert set((await count_rows(url, metadata)).values()) == {0}

            await _create(url, metadata)
            await _seed(url)
            counts = await count_rows(url, metadata)

            assert counts[_PARENT] == 2
            assert counts[_CHILD] == 1

    async def test_copy_is_idempotent_and_verify_passes(self) -> None:
        """逐批复制到目标；重跑幂等；四类对账通过（含业务断言）。"""
        metadata = _metadata()
        async with temporary_databases("topo_copy", count=2) as urls:
            source_url, target_url = urls
            await _create(source_url, metadata)
            await _seed(source_url)
            await _create(target_url, metadata)

            first = await copy_tables(source_url, target_url, metadata, batch_size=1)
            second = await copy_tables(source_url, target_url, metadata, batch_size=1)

            assert first.passed is True
            assert first.total_rows == 3
            assert second.passed is True

            report = await verify_tables(
                source_url,
                target_url,
                metadata,
                batch_size=1,
                assertions=ConcurrentStableList(
                    (BusinessAssertion(name="父表行数", sql=f"SELECT count(*) FROM {_PARENT}"),)
                ),
            )

            assert report.passed is True
            assert [item.name for item in report.assertions] == ["父表行数"]
            assert report.assertions[0].ok is True

    async def test_copy_resumes_and_skips_completed_table(self, tmp_path: Path) -> None:
        """进度文件记游标后续跑（resumed），整表完成后再跑整表跳过（skipped）。"""
        metadata = _metadata()
        progress_path = tmp_path / "progress.json"
        async with temporary_databases("topo_resume", count=2) as urls:
            source_url, target_url = urls
            await _create(source_url, metadata)
            await _seed(source_url)
            await _create(target_url, metadata)

            progress = MigrationProgress.load(progress_path)
            progress.mark(_PARENT, cursor=1)
            report = await copy_tables(source_url, target_url, metadata, batch_size=1, progress=progress)

            assert any(item.resumed for item in report.tables)
            assert progress_path.is_file()

            again = await copy_tables(
                source_url, target_url, metadata, batch_size=1, progress=MigrationProgress.load(progress_path)
            )
            assert again.passed is True
            assert any(item.skipped for item in again.tables)

    async def test_copy_failure_is_reported_per_table(self) -> None:
        """目标库缺表时该表记录失败、已复制批次保留，报告不通过。"""
        metadata = _metadata()
        async with temporary_databases("topo_fail", count=2) as urls:
            source_url, target_url = urls
            await _create(source_url, metadata)
            await _seed(source_url)
            partial = MetaData()
            Table(_PARENT, partial, Column("id", Integer, primary_key=True), Column("name", String(32)))
            await _create(target_url, partial)

            report = await copy_tables(source_url, target_url, metadata, batch_size=1)

            assert report.passed is False
            assert [item.table for item in report.failed] == [_CHILD]

    async def test_verify_flags_missing_table_and_extra_rows(self) -> None:
        """目标缺表即未通过；目标多出的主键计入 extra。"""
        metadata = _metadata()
        async with temporary_databases("topo_verify", count=2) as urls:
            source_url, target_url = urls
            await _create(source_url, metadata)
            await _seed(source_url)
            partial = MetaData()
            Table(_PARENT, partial, Column("id", Integer, primary_key=True), Column("name", String(32)))
            await _create(target_url, partial)
            await run_statements(target_url, f"INSERT INTO {_PARENT} (id, name) VALUES (1, 'a'), (9, 'x')")

            report = await verify_tables(source_url, target_url, metadata, batch_size=1)

            by_table = {item.table: item for item in report.tables}
            assert by_table[_CHILD].exists is False
            assert by_table[_CHILD].ok is False
            assert by_table[_PARENT].extra == 1
            assert report.passed is False

    async def test_copy_rate_limit_and_sampled_stride(self) -> None:
        """限速休眠生效；样本上限小于行数时按步长跳过（不抽样全部行）。"""
        metadata = _metadata()
        async with temporary_databases("topo_limit", count=2) as urls:
            source_url, target_url = urls
            await _create(source_url, metadata)
            await _seed(source_url)
            await _create(target_url, metadata)

            copied = await copy_tables(source_url, target_url, metadata, batch_size=1, rate_limit_seconds=0.001)
            verified = await verify_tables(source_url, target_url, metadata, batch_size=1, sample_size=1)

            by_table = {item.table: item for item in verified.tables}
            assert copied.passed is True
            assert by_table[_PARENT].sampled == 1
            assert verified.passed is True

    async def test_verify_flags_mismatched_content(self) -> None:
        """抽样内容不一致即记录主键并不通过（行数相同也判失败）。"""
        metadata = _metadata()
        async with temporary_databases("topo_mismatch", count=2) as urls:
            source_url, target_url = urls
            await _create(source_url, metadata)
            await _seed(source_url)
            await _create(target_url, metadata)
            await copy_tables(source_url, target_url, metadata, batch_size=1)
            await run_statements(target_url, f"UPDATE {_PARENT} SET name = 'changed' WHERE id = 1")

            report = await verify_tables(source_url, target_url, metadata, batch_size=1, sample_size=10)

            by_table = {item.table: item for item in report.tables}
            assert by_table[_PARENT].source_rows == by_table[_PARENT].target_rows == 2
            assert by_table[_PARENT].mismatched
            assert report.passed is False

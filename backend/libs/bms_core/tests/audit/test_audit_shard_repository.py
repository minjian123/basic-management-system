"""审计分片仓储（台账与幂等建表、判重与链尾、写入与跨分片分页）。"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from typing import Any

import pytest

from bms_core.audit import shard_repository as repo_module
from bms_core.audit.shard_repository import LogShardRepository
from bms_core.audit.shards import LOG_TYPE_LOGIN, LOG_TYPE_OPERATION
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.sharding.query import ShardQuerySpec
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2691)


class _Result:
    """脚本化查询结果（按方法名取预设值）。"""

    def __init__(self, *, rows: Any = None, first: Any = None, scalar: int = 0, mappings: Any = None) -> None:
        self._rows = list(rows or [])
        self._first = first
        self._scalar = scalar
        self._mappings = list(mappings or [])

    def scalars(self) -> Any:
        return SimpleNamespace(all=lambda: list(self._rows))

    def scalar_one_or_none(self) -> Any:
        return self._first

    def scalar_one(self) -> int:
        return self._scalar

    def first(self) -> Any:
        return self._first

    def mappings(self) -> Any:
        return SimpleNamespace(
            all=lambda: list(self._mappings),
            first=lambda: self._mappings[0] if self._mappings else None,
        )

    def __iter__(self) -> Any:
        return iter(self._rows)


class _Savepoint:
    """保存点替身：记录进入次数与失败回滚（不连库）。"""

    def __init__(self, session: Any) -> None:
        self._session = session

    async def __aenter__(self) -> object:
        self._session.savepoints += 1
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        del exc, tb
        if exc_type is not None:
            self._session.savepoint_rolled_back += 1
        return False


class _Session:
    """会话替身：按脚本回结果、记录语句与副作用（不建库、不连库）。"""

    def __init__(self, *results: _Result) -> None:
        self.queue: ConcurrentStableList[_Result] = ConcurrentStableList(results)
        self.statements: ConcurrentStableList[Any] = ConcurrentStableList()
        self.added: ConcurrentStableList[object] = ConcurrentStableList()
        self.flushed = 0
        self.rolled_back = 0
        self.savepoints = 0
        self.savepoint_rolled_back = 0
        self.flush_error: Exception | None = None

    async def execute(self, statement: Any, *args: Any, **kwargs: Any) -> _Result:
        del args, kwargs
        self.statements.append(statement)
        return self.queue.pop(0)

    def add(self, row: object) -> None:
        self.added.append(row)

    async def flush(self) -> None:
        self.flushed += 1
        if self.flush_error is not None:
            raise self.flush_error

    async def rollback(self) -> None:
        self.rolled_back += 1

    def begin_nested(self) -> _Savepoint:
        return _Savepoint(self)


class _FakeMetaData:
    def __init__(self) -> None:
        self.calls: ConcurrentStableList[Any] = ConcurrentStableList()

    def create_all(self, bind: Any, *, tables: Any, checkfirst: bool) -> None:
        self.calls.append((bind, list(tables), checkfirst))


class _FakeTable:
    def __init__(self, name: str) -> None:
        self.name = name
        self.metadata = _FakeMetaData()


class _SyncDouble:
    """同步档会话替身（把模块里的 `SyncSession` 换成本类后 `isinstance` 即为真）。"""

    def __init__(self, *results: _Result) -> None:
        self.queue: ConcurrentStableList[_Result] = ConcurrentStableList(results)
        self.statements: ConcurrentStableList[Any] = ConcurrentStableList()
        self.added: ConcurrentStableList[object] = ConcurrentStableList()
        self.flushed = 0
        self.rolled_back = 0
        self.savepoints = 0
        self.savepoint_rolled_back = 0

    async def execute(self, statement: Any) -> _Result:
        self.statements.append(statement)
        return self.queue.pop(0)

    def add(self, row: object) -> None:
        self.added.append(row)

    async def flush(self) -> None:
        self.flushed += 1

    async def rollback(self) -> None:
        self.rolled_back += 1

    def begin_nested(self) -> _Savepoint:
        return _Savepoint(self)

    @property
    def raw(self) -> Any:
        return SimpleNamespace(get_bind=lambda: "bind-sentinel")


class _AsyncDouble(_Session):
    """异步档会话替身：提供 `run_sync` 以便经同一连接建表。"""

    async def run_sync(self, fn: Any) -> Any:
        fn(SimpleNamespace(connection=lambda: "async-conn"))
        return None


def _fake_shard_table(*args: Any) -> _FakeTable:
    """假分片表（只记录建表调用，不真建）。"""
    del args
    return _FakeTable("sys_operation_log_202611")


def _repo(session: Any) -> LogShardRepository:
    return LogShardRepository(session)


def _ledger_row(status: str = "active", month: str = "202611") -> SimpleNamespace:
    return SimpleNamespace(shard_month=month, status=status)


class TestLedger(UnitCase):
    """台账读取、月份区间与归档。"""

    async def test_months_and_active_months(self) -> None:
        session = _Session(
            _Result(rows=[_ledger_row("active", "202610"), _ledger_row("archived", "202611")]),
            _Result(rows=[_ledger_row("active", "202610"), _ledger_row("archived", "202611")]),
        )

        assert list(await _repo(session).months(LOG_TYPE_OPERATION)) == ["202610", "202611"]
        assert list(await _repo(session).active_months(LOG_TYPE_OPERATION)) == ["202610"]

    async def test_archived_tails(self) -> None:
        session = _Session(_Result(rows=["tail-1", "tail-2"]))

        assert list(await _repo(session).archived_tails(LOG_TYPE_OPERATION, "202611")) == ["tail-1", "tail-2"]
        assert "sys_archive_chain_tail" in str(session.statements[0])

    async def test_mark_archived(self) -> None:
        row = _ledger_row()
        found = _Session(_Result(first=row))
        missing = _Session(_Result(first=None))

        await _repo(found).mark_archived(LOG_TYPE_OPERATION, "202611")
        await _repo(missing).mark_archived(LOG_TYPE_OPERATION, "202611")

        assert row.status == "archived"
        assert found.flushed == 1
        assert missing.flushed == 0

    async def test_months_between(self) -> None:
        rows = [_ledger_row(month="202601"), _ledger_row(month="202603"), _ledger_row(month="202605")]
        session = _Session(*[_Result(rows=rows) for _ in range(4)])
        repo = _repo(session)

        assert list(await repo.months_between(LOG_TYPE_OPERATION, "202603", "202605")) == ["202603", "202605"]
        assert list(await repo.months_between(LOG_TYPE_OPERATION, None, "202603")) == ["202601", "202603"]
        assert list(await repo.months_between(LOG_TYPE_OPERATION, "202603", None)) == ["202603", "202605"]
        assert len(await repo.months_between(LOG_TYPE_OPERATION, None, None)) == 3


class TestEnsureShard(UnitCase):
    """幂等建表：已登记短路、同步 / 异步两条建表路径、并发冲突。"""

    async def test_existing_shard_short_circuits(self) -> None:
        session = _Session(_Result(first=_ledger_row()))

        physical = await _repo(session).ensure_shard(LOG_TYPE_OPERATION, "202611")

        assert physical == "sys_operation_log_202611"
        assert len(session.statements) == 1
        assert session.added == []

    async def test_sync_path_creates_table(self) -> None:
        self.monkeypatch.setattr(repo_module, "SyncSession", _SyncDouble)
        session = _SyncDouble(_Result(first=None))
        table = _FakeTable("sys_operation_log_202611")

        def _table_for(*args: Any) -> _FakeTable:
            del args
            return table

        self.monkeypatch.setattr(repo_module, "build_shard_table", _table_for)

        physical = await _repo(session).ensure_shard(LOG_TYPE_OPERATION, "202611")

        assert physical == "sys_operation_log_202611"
        # 同步档：经 to_thread 在同一绑定上建表（此处只验「调了建表」，不真建）。
        assert table.metadata.calls
        assert len(session.added) == 1
        assert session.flushed == 1

    async def test_async_path_creates_table_through_run_sync(self) -> None:
        class _AsyncDouble(_Session):
            async def run_sync(self, fn: Any) -> None:
                fn(SimpleNamespace(connection=lambda: "async-conn"))

        session = _AsyncDouble(_Result(first=None))
        table = _FakeTable("sys_operation_log_202611")

        def _table_for(*args: Any) -> _FakeTable:
            del args
            return table

        self.monkeypatch.setattr(repo_module, "build_shard_table", _table_for)

        physical = await _repo(session).ensure_shard(LOG_TYPE_OPERATION, "202611")

        assert physical == "sys_operation_log_202611"
        assert table.metadata.calls[-1][0] == "async-conn"
        assert len(session.added) == 1

    async def test_integrity_conflict_is_swallowed(self) -> None:
        from sqlalchemy.exc import IntegrityError

        self.monkeypatch.setattr(repo_module, "SyncSession", _SyncDouble)
        session = _SyncDouble(_Result(first=None))
        session.flush = _raising_flush  # type: ignore[method-assign]
        self.monkeypatch.setattr(repo_module, "build_shard_table", _fake_shard_table)

        physical = await _repo(session).ensure_shard(LOG_TYPE_OPERATION, "202611")

        assert physical == "sys_operation_log_202611"
        assert session.rolled_back == 1
        del IntegrityError


class TestEnsureShardOutcome(UnitCase):
    """结果方法 `ensure_shard_outcome`：新建 / 已存在 / 并发冲突视为已存在（不整事务回滚）。"""

    async def test_existing_ledger_returns_existing(self) -> None:
        """台账已存在：返回 created=False，不建表、不写台账、不开保存点。"""
        session = _Session(_Result(first=_ledger_row()))

        outcome = await _repo(session).ensure_shard_outcome(LOG_TYPE_OPERATION, "202611")

        assert outcome.physical_table == "sys_operation_log_202611"
        assert outcome.created is False
        assert len(session.statements) == 1
        assert session.added == []
        assert session.savepoints == 0

    async def test_sync_path_creates_and_returns_created(self) -> None:
        """同步档无台账：建表 + 保存点内写台账 → created=True。"""
        self.monkeypatch.setattr(repo_module, "SyncSession", _SyncDouble)
        session = _SyncDouble(_Result(first=None))
        table = _FakeTable("sys_operation_log_202611")

        def _table_for(*args: Any) -> _FakeTable:
            del args
            return table

        self.monkeypatch.setattr(repo_module, "build_shard_table", _table_for)

        outcome = await _repo(session).ensure_shard_outcome(LOG_TYPE_OPERATION, "202611")

        assert outcome.physical_table == "sys_operation_log_202611"
        assert outcome.created is True
        assert table.metadata.calls
        assert len(session.added) == 1
        assert session.flushed == 1
        assert session.savepoints == 1
        assert session.savepoint_rolled_back == 0

    async def test_async_path_creates_and_returns_created(self) -> None:
        """异步档无台账：经同连接 `run_sync` 建表 + 保存点写台账 → created=True。"""
        session = _AsyncDouble(_Result(first=None))
        table = _FakeTable("sys_operation_log_202611")

        def _table_for(*args: Any) -> _FakeTable:
            del args
            return table

        self.monkeypatch.setattr(repo_module, "build_shard_table", _table_for)

        outcome = await _repo(session).ensure_shard_outcome(LOG_TYPE_OPERATION, "202611")

        assert outcome.physical_table == "sys_operation_log_202611"
        assert outcome.created is True
        assert table.metadata.calls[-1][0] == "async-conn"
        assert len(session.added) == 1
        assert session.savepoints == 1

    async def test_concurrent_ledger_conflict_returns_existing_without_full_rollback(self) -> None:
        """并发台账冲突：内层保存点回滚、created=False、外层会话不整事务回滚。"""
        from sqlalchemy.exc import IntegrityError

        session = _AsyncDouble(_Result(first=None))
        session.flush_error = IntegrityError("insert", {}, Exception("dup"))
        self.monkeypatch.setattr(repo_module, "build_shard_table", _fake_shard_table)

        outcome = await _repo(session).ensure_shard_outcome(LOG_TYPE_OPERATION, "202611")

        assert outcome.physical_table == "sys_operation_log_202611"
        assert outcome.created is False
        assert session.savepoints == 1
        assert session.savepoint_rolled_back == 1
        assert session.rolled_back == 0
        assert len(session.added) == 1


async def _raising_flush() -> None:
    from sqlalchemy.exc import IntegrityError

    raise IntegrityError("insert", {}, Exception("dup"))


class TestChainAndWrite(UnitCase):
    """判重、链尾、写入。"""

    async def test_event_exists(self) -> None:
        session = _Session(_Result(first=(1,)), _Result(first=None))
        repo = _repo(session)

        assert await repo.event_exists(LOG_TYPE_OPERATION, "202611", "e-1") is True
        assert await repo.event_exists(LOG_TYPE_OPERATION, "202611", "e-2") is False

    async def test_event_exists_many(self) -> None:
        empty = _Session()
        session = _Session(_Result(rows=[("e-1",), ("e-2",)]))

        assert list(await _repo(empty).event_exists_many(LOG_TYPE_OPERATION, "202611", ConcurrentStableList())) == []
        assert empty.statements == []
        assert list(
            await _repo(session).event_exists_many(LOG_TYPE_OPERATION, "202611", ConcurrentStableList(["e-1"]))
        ) == [
            "e-1",
            "e-2",
        ]

    async def test_last_hash_falls_back_and_stops(self) -> None:
        rows = [_ledger_row(month="202610"), _ledger_row(month="202611")]
        # 当月无记录 → 更早分片命中；另一条路径：全都没有 → 空串。
        found = _Session(_Result(rows=rows), _Result(first=None), _Result(first=("hash-old",)))
        empty = _Session(_Result(rows=rows), _Result(first=None), _Result(first=None))

        assert await _repo(found).last_hash(LOG_TYPE_OPERATION, "202611", 7) == "hash-old"
        assert await _repo(empty).last_hash(LOG_TYPE_OPERATION, "202611", None) == ""

    async def test_insert_and_insert_many(self) -> None:
        session = _Session(_Result(), _Result())
        repo = _repo(session)

        await repo.insert(LOG_TYPE_OPERATION, "202611", ConcurrentStableDict({"event_id": "e-1"}))
        await repo.insert_many(
            LOG_TYPE_OPERATION,
            "202611",
            ConcurrentStableList([ConcurrentStableDict({"event_id": "e-2"})]),
        )
        before = len(session.statements)
        await repo.insert_many(LOG_TYPE_OPERATION, "202611", ConcurrentStableList())

        assert before == 2
        assert len(session.statements) == 2
        assert "sys_operation_log_202611" in str(session.statements[0])


class TestQuery(UnitCase):
    """跨分片分页与按主键取单条。"""

    async def test_page_empty_months(self) -> None:
        session = _Session(_Result(rows=[]))
        spec = ShardQuerySpec(
            logical_table="sys_operation_log",
            occurred_from=datetime(2026, 11, 1),
            occurred_to=datetime(2026, 12, 1),
            page=1,
            size=10,
        )

        rows, total = await _repo(session).page(
            LOG_TYPE_OPERATION,
            spec,
            conditions=ConcurrentStableDict(),
            fuzzy=ConcurrentStableDict(),
        )

        assert (total, list(rows)) == (0, [])
        assert len(session.statements) == 1
        assert "sys_audit_shard" in str(session.statements[0])

    async def test_page_merges_months_with_filters(self) -> None:
        session = _Session(
            _Result(rows=[_ledger_row("active", "202610"), _ledger_row("active", "202611")]),
            _Result(scalar=2),
            _Result(mappings=[{"id": 2}, {"id": 1}]),
        )
        spec = ShardQuerySpec(
            logical_table="sys_operation_log",
            occurred_from=datetime(2026, 10, 1),
            occurred_to=datetime(2026, 12, 1),
            page=2,
            size=5,
        )

        rows, total = await _repo(session).page(
            LOG_TYPE_OPERATION,
            spec,
            conditions=ConcurrentStableDict({"module": "msg", "status": None}),
            fuzzy=ConcurrentStableDict({"username": "bo", "action": ""}),
        )

        union_sql = str(session.statements[1])
        assert total == 2
        assert [row["id"] for row in rows] == [2, 1]
        assert "UNION ALL" in union_sql
        assert "module" in union_sql
        assert "LIKE" in union_sql
        page_sql = str(session.statements[2])
        assert "ORDER BY" in page_sql
        assert "LIMIT" in page_sql
        assert "OFFSET" in page_sql

    async def test_page_single_month(self) -> None:
        session = _Session(
            _Result(rows=[_ledger_row("active", "202611")]),
            _Result(scalar=0),
            _Result(mappings=[]),
        )
        spec = ShardQuerySpec(
            logical_table="sys_login_log",
            occurred_from=datetime(2026, 11, 1),
            occurred_to=datetime(2026, 12, 1),
            page=1,
            size=10,
        )

        _, total = await _repo(session).page(
            LOG_TYPE_LOGIN,
            spec,
            conditions=ConcurrentStableDict(),
            fuzzy=ConcurrentStableDict(),
        )

        assert total == 0
        assert "UNION" not in str(session.statements[1])

    async def test_operation_and_login_wrappers(self) -> None:
        session = _Session(
            _Result(rows=[_ledger_row("active", "202611")]),
            _Result(scalar=0),
            _Result(mappings=[]),
            _Result(rows=[_ledger_row("active", "202611")]),
            _Result(scalar=0),
            _Result(mappings=[]),
        )
        repo = _repo(session)
        operation_spec = ShardQuerySpec(
            logical_table="sys_operation_log",
            occurred_from=datetime(2026, 11, 1),
            occurred_to=datetime(2026, 11, 30),
            page=1,
            size=10,
        )
        login_spec = ShardQuerySpec(
            logical_table="sys_login_log",
            occurred_from=datetime(2026, 11, 1),
            occurred_to=datetime(2026, 11, 30),
            page=1,
            size=10,
        )

        rows, total = await repo.page_operation(
            operation_spec,
            user_id=None,
            module="sys",
            action=None,
            status=None,
        )
        login_rows, login_total = await repo.page_login(
            login_spec,
            username="ali",
            status=None,
            ip=None,
        )

        assert (total, len(rows)) == (0, 0)
        assert (login_total, len(login_rows)) == (0, 0)
        assert "sys_operation_log_202611" in str(session.statements[1])
        assert "sys_login_log_202611" in str(session.statements[4])

    async def test_get_and_table_for(self) -> None:
        session = _Session(_Result(mappings=[{"id": 1}]), _Result(mappings=[]))
        repo = _repo(session)

        found = await repo.get(LOG_TYPE_OPERATION, 1, month="202611")
        missing = await repo.get(LOG_TYPE_OPERATION, 99, month="202611")

        assert found is not None
        assert found["id"] == 1
        assert missing is None
        assert repo.table_for(LOG_TYPE_OPERATION, "202611").name == "sys_operation_log_202611"

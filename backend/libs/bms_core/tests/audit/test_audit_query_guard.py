"""审计分片仓储查询守卫、active 月份、合并排序分页与拒绝可观测（Kiwi 3643；任务 13/02_02）。

为什么钉住：
- 缺分片键 / 非法键 / 非法范围 / 未启用表 / 非法排序 / 缺租户 / 非法结果 / 非法分页必须在任何台账与
  物理表 SQL 之前拒绝（假会话 `execute` 零调用、物理表构造零调用）；
- `active_months_between` 仅扫描 active 且前后各扩一月，已归档 / 已删除跳过；旧 `months_between` 原样；
- 合并分页复用 `UNION ALL` + 派生表计数 + NULL 恒末位 + 固定 `id DESC`，租户强制过滤；
- 拒绝路径结构化日志（`audit_shard_query_rejected`）与拒绝计数（有界标签）不改变异常类型。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.audit import shard_repository as repo_module
from bms_core.audit.observability import METRIC_SHARD_QUERY_REJECTED
from bms_core.audit.shard_repository import LogShardRepository
from bms_core.audit.shards import LOG_TYPE_OPEN, LOG_TYPE_OPERATION
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableList,
)
from bms_core.core.exceptions import ParamError
from bms_core.metrics.base import BaseMetrics, MetricLabels
from bms_core.sharding.query import (
    SHARD_QUERY_REASON_INVALID_PAGINATION,
    SHARD_QUERY_REASON_INVALID_RANGE,
    SHARD_QUERY_REASON_INVALID_RESULT,
    SHARD_QUERY_REASON_INVALID_SHARD_KEY,
    SHARD_QUERY_REASON_INVALID_SORT,
    SHARD_QUERY_REASON_INVALID_TENANT,
    SHARD_QUERY_REASON_MISSING_SHARD_KEY,
    SHARD_QUERY_REASON_TABLE_NOT_ENABLED,
    SHARD_QUERY_REASON_UNKNOWN_DECLARATION,
    ShardQuerySpec,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3643)

_FROM = datetime(2026, 11, 1)
_TO = datetime(2026, 12, 1)


class _Result:
    """脚本化查询结果。"""

    def __init__(
        self,
        *,
        rows: Any = None,
        scalar: int = 0,
        mappings: Any = None,
        one_row: Any = None,
    ) -> None:
        self._rows = list(rows or [])
        self._scalar = scalar
        self._mappings = list(mappings or [])
        self._one = one_row

    def scalars(self) -> Any:
        """标量行视图。"""
        return SimpleNamespace(all=lambda: list(self._rows))

    def scalar_one(self) -> int:
        """单标量计数。"""
        return self._scalar

    def mappings(self) -> Any:
        """行映射视图。"""
        return SimpleNamespace(
            all=lambda: list(self._mappings),
            first=lambda: self._mappings[0] if self._mappings else None,
        )

    def one(self) -> Any:
        """单行元组（聚合）。"""
        return self._one


class _Session:
    """假会话：记录语句、按队列返回结果。"""

    def __init__(self, *results: _Result) -> None:
        self.queue: ConcurrentStableList[_Result] = ConcurrentStableList(results)
        self.statements: ConcurrentStableList[Any] = ConcurrentStableList()

    async def execute(self, statement: Any, *args: Any, **kwargs: Any) -> _Result:
        """记录 SQL 并返回下一个脚本结果。"""
        del args, kwargs
        self.statements.add(statement)
        return self.queue.pop(0)


class _RecordingMetrics(BaseMetrics):
    """拒绝计数替身。"""

    auto_register = False
    plugin_name = "recording"

    def __init__(self) -> None:
        self.counters: ConcurrentStableList[tuple[str, ConcurrentStableFrozenDict[str, str]]] = ConcurrentStableList()

    async def counter(self, name: str, *, value: float = 1.0, labels: MetricLabels | None = None) -> None:
        """记录计数器。"""
        del value
        self.counters.add((name, ConcurrentStableFrozenDict(labels or {})))

    async def gauge(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """未使用。"""
        del name, value, labels

    async def histogram(self, name: str, *, value: float, labels: MetricLabels | None = None) -> None:
        """未使用。"""
        del name, value, labels


class _LoggerRecorder:
    """结构化日志替身。"""

    def __init__(self) -> None:
        self.calls: ConcurrentStableList[tuple[str, ConcurrentStableFrozenDict[str, object]]] = ConcurrentStableList()

    def warning(self, event: str, **fields: object) -> None:
        """记录 warning 事件。"""
        self.calls.add((event, ConcurrentStableFrozenDict(fields)))


def _row(month: str, status: str = "active") -> SimpleNamespace:
    """台账行替身。"""
    return SimpleNamespace(shard_month=month, status=status)


def _spec(
    logical_table: str = "sys_operation_log",
    *,
    occurred_from: datetime | None = _FROM,
    occurred_to: datetime | None = _TO,
    shard_key: str | datetime | None = None,
    tenant_id: int | None = None,
    sort_by: str | None = None,
    sort_order: str = "desc",
    page: int = 1,
    size: int = 20,
) -> ShardQuerySpec:
    """构造查询规格。"""
    return ShardQuerySpec(
        logical_table=logical_table,
        occurred_from=occurred_from,
        occurred_to=occurred_to,
        shard_key=shard_key,
        tenant_id=tenant_id,
        sort_by=sort_by,
        sort_order=sort_order,
        page=page,
        size=size,
    )


def _repo(session: Any, metrics: BaseMetrics | None = None) -> LogShardRepository:
    """构造仓储。"""
    return LogShardRepository(session, metrics=metrics)


def _forbid(*args: Any, **kwargs: Any) -> Any:
    """禁止调用（断言数据遮挡）。"""
    del args, kwargs
    raise AssertionError("不应构造物理表或查询台账")


def _params(statement: Any) -> Any:
    """取语句绑定参数值。"""
    return statement.compile().params.values()


class TestRejectionsZeroSql(UnitCase):
    """拒绝路径：ParamError 10001、execute 零调用、物理表构造零调用。"""

    async def test_all_rejections_before_sql(self) -> None:
        """缺键 / 非法键 / 非法范围 / 未启用 / 非法排序 / 缺租户 / 非法结果 / 非法分页 / 类型不匹配。"""
        self.monkeypatch.setattr(repo_module, "build_shard_table", _forbid)
        self.monkeypatch.setattr(repo_module, "shard_table_name", _forbid)
        session = _Session()
        repo = _repo(session)
        empty_conditions: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        empty_fuzzy: ConcurrentStableDict[str, str] = ConcurrentStableDict()

        page_specs = ConcurrentStableList(
            (
                _spec(occurred_from=None, occurred_to=None, shard_key=None),
                _spec(occurred_from=None, occurred_to=None, shard_key="bad"),
                _spec(occurred_to=None, shard_key="202611"),
                _spec("ai_chat_log"),
                _spec(sort_by="module"),
                _spec(page=0),
                _spec("sys_login_log"),
            )
        )
        for spec in page_specs:
            with pytest.raises(ParamError):
                await repo.page(LOG_TYPE_OPERATION, spec, conditions=empty_conditions, fuzzy=empty_fuzzy)
        with pytest.raises(ParamError):
            await repo.page("bogus", _spec(), conditions=empty_conditions, fuzzy=empty_fuzzy)
        with pytest.raises(ParamError):
            await repo.page_operation(
                _spec(occurred_from=None, occurred_to=None, shard_key=None),
                user_id=None,
                module=None,
                action=None,
                status=None,
            )
        with pytest.raises(ParamError):
            await repo.page_login(
                _spec(occurred_from=None, occurred_to=None, shard_key=None), username=None, status=None, ip=None
            )

        open_specs = ConcurrentStableList(
            (
                _spec("sys_open_log", tenant_id=None),
                _spec("sys_open_log", tenant_id=0),
                _spec("sys_open_log", tenant_id=7, sort_by="hack"),
            )
        )
        for spec in open_specs:
            with pytest.raises(ParamError):
                await repo.page_open(spec)
            with pytest.raises(ParamError):
                await repo.aggregate_open(spec)
        with pytest.raises(ParamError):
            await repo.page_open(_spec("sys_open_log", tenant_id=7), result="maybe")
        with pytest.raises(ParamError):
            await repo.aggregate_open(_spec("sys_open_log", tenant_id=7), result="maybe")
        with pytest.raises(ParamError):
            await repo.page_open(_spec("sys_open_log", tenant_id=7), result=cast("Any", 1))

        with pytest.raises(ParamError):
            await repo.get(LOG_TYPE_OPERATION, 1, month=cast("str", None))
        with pytest.raises(ParamError):
            await repo.get(LOG_TYPE_OPERATION, 1, month="bad")
        with pytest.raises(ParamError):
            await repo.get("bogus", 1, month="202611")

        assert session.statements == []

    async def test_rejection_observability(self) -> None:
        """拒绝时记结构化日志与有界指标；指标器为空也可空操作。"""
        logger = _LoggerRecorder()
        self.monkeypatch.setattr(repo_module, "_LOGGER", logger)
        metrics = _RecordingMetrics()
        session = _Session()
        repo = _repo(session, metrics)

        with pytest.raises(ParamError):
            await repo.page_operation(
                _spec(occurred_from=None, occurred_to=None, shard_key=None),
                user_id=None,
                module=None,
                action=None,
                status=None,
            )

        assert session.statements == []
        assert list(logger.calls) == [
            (
                "audit_shard_query_rejected",
                ConcurrentStableFrozenDict(
                    {
                        "logical_table": "sys_operation_log",
                        "log_type": "operation",
                        "reason": SHARD_QUERY_REASON_MISSING_SHARD_KEY,
                    }
                ),
            )
        ]
        assert list(metrics.counters) == [
            (
                METRIC_SHARD_QUERY_REJECTED,
                ConcurrentStableFrozenDict({"log_type": "operation", "reason": SHARD_QUERY_REASON_MISSING_SHARD_KEY}),
            )
        ]

        with pytest.raises(ParamError):
            await _repo(_Session()).page_open(_spec("sys_open_log", tenant_id=None))
        with pytest.raises(ParamError):
            await _repo(_Session()).page_open(_spec("sys_open_log", tenant_id=7), result="maybe")

    async def test_rejection_reason_details(self) -> None:
        """覆盖各拒绝原因分支（结果非法、范围非法 / 排序非法 / 租户非法 / 分页非法）。"""
        logger = _LoggerRecorder()
        self.monkeypatch.setattr(repo_module, "_LOGGER", logger)
        metrics = _RecordingMetrics()
        session = _Session()
        repo = _repo(session, metrics)
        empty_conditions: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        empty_fuzzy: ConcurrentStableDict[str, str] = ConcurrentStableDict()

        async def rejected(spec: ShardQuerySpec, log_type: str = LOG_TYPE_OPERATION) -> None:
            with pytest.raises(ParamError):
                await repo.page(log_type, spec, conditions=empty_conditions, fuzzy=empty_fuzzy)

        await rejected(_spec(occurred_from=None, occurred_to=None, shard_key="bad"))
        await rejected(_spec(shard_key="202613"))
        await rejected(_spec(occurred_to=None, shard_key="202611"))
        await rejected(_spec(sort_by="module"))
        await rejected(_spec(sort_order="up"))
        await rejected(_spec(page=0))
        await rejected(_spec(size=0))
        await rejected(_spec("sys_operation_log", tenant_id=0))
        with pytest.raises(ParamError):
            await repo.page_open(_spec("sys_open_log", tenant_id=None))
        with pytest.raises(ParamError):
            await repo.page_open(_spec("sys_open_log", tenant_id=7), result="maybe")
        with pytest.raises(ParamError):
            await repo.page(LOG_TYPE_OPERATION, _spec("ai_chat_log"), conditions=empty_conditions, fuzzy=empty_fuzzy)
        with pytest.raises(ParamError):
            await repo.page("bogus", _spec(), conditions=empty_conditions, fuzzy=empty_fuzzy)
        with pytest.raises(ParamError):
            await repo.page(LOG_TYPE_OPERATION, _spec("sys_login_log"), conditions=empty_conditions, fuzzy=empty_fuzzy)

        reasons = [fields["reason"] for _event, fields in logger.calls]
        assert reasons == [
            SHARD_QUERY_REASON_INVALID_SHARD_KEY,
            SHARD_QUERY_REASON_INVALID_SHARD_KEY,
            SHARD_QUERY_REASON_INVALID_RANGE,
            SHARD_QUERY_REASON_INVALID_SORT,
            SHARD_QUERY_REASON_INVALID_SORT,
            SHARD_QUERY_REASON_INVALID_PAGINATION,
            SHARD_QUERY_REASON_INVALID_PAGINATION,
            SHARD_QUERY_REASON_INVALID_TENANT,
            SHARD_QUERY_REASON_INVALID_TENANT,
            SHARD_QUERY_REASON_INVALID_RESULT,
            SHARD_QUERY_REASON_TABLE_NOT_ENABLED,
            SHARD_QUERY_REASON_UNKNOWN_DECLARATION,
            SHARD_QUERY_REASON_UNKNOWN_DECLARATION,
        ]
        assert len(metrics.counters) == 13
        assert all(name == METRIC_SHARD_QUERY_REJECTED for name, _labels in metrics.counters)
        assert session.statements == []


class TestActiveMonthsAndLedger(UnitCase):
    """active 月份过滤、窗口边界与旧 months_between 原样。"""

    async def test_active_months_between_and_preserved_months_between(self) -> None:
        """active 仅选 active 且在闭区间内；archived 跳过；旧 months_between 仍含 archived。"""
        rows = [
            _row("202609", "active"),
            _row("202610", "active"),
            _row("202611", "archived"),
            _row("202612", "active"),
            _row("202613", "active"),
        ]
        session = _Session(
            _Result(rows=rows),
            _Result(rows=rows),
            _Result(rows=rows),
        )
        repo = _repo(session)

        active = await repo.active_months_between(LOG_TYPE_OPERATION, "202610", "202612")
        archived_included = await repo.months_between(LOG_TYPE_OPERATION, "202610", "202612")
        all_active = await repo.active_months_between(LOG_TYPE_OPERATION, None, None)

        assert list(active) == ["202610", "202612"]
        assert list(archived_included) == ["202610", "202611", "202612"]
        assert list(all_active) == ["202609", "202610", "202612", "202613"]
        assert "sys_audit_shard" in str(session.statements[0])
        assert "deleted_at IS NULL" in str(session.statements[0])


class TestCrossShardPage(UnitCase):
    """跨分片合并、排序分页、台账范围与租户过滤。"""

    async def test_all_scope_operation_page(self) -> None:
        """旧三类声明 `ledger_scope=all` 走 months_between（含 archived），合并分页与 NULL 恒末位。"""
        session = _Session(
            _Result(rows=[_row("202610", "active"), _row("202611", "archived")]),
            _Result(scalar=3),
            _Result(mappings=[{"id": 9}, {"id": 8}]),
        )
        repo = _repo(session)
        spec = _spec(page=2, size=2)

        rows, total = await repo.page_operation(
            spec,
            user_id=5,
            module="m",
            action="a",
            status=200,
        )

        assert total == 3
        assert [row["id"] for row in rows] == [9, 8]
        count_sql = str(session.statements[1])
        page_sql = str(session.statements[2])
        assert "UNION ALL" in count_sql
        assert "sys_operation_log_202610" in count_sql
        assert "sys_operation_log_202611" in count_sql
        assert "module" in count_sql
        assert "ORDER BY" in page_sql
        assert "IS NULL" in page_sql
        assert "occurred_at DESC" in page_sql
        assert "id DESC" in page_sql
        assert "LIMIT" in page_sql
        assert "OFFSET" in page_sql

    async def test_single_month_and_fuzzy_login(self) -> None:
        """单月无 UNION ALL；用户名模糊 LIKE 与升序排序、固定 id DESC。"""
        session = _Session(
            _Result(rows=[_row("202611", "active")]),
            _Result(scalar=0),
            _Result(mappings=[]),
        )
        repo = _repo(session)
        spec = _spec("sys_login_log", occurred_from=_FROM, occurred_to=_TO, sort_by="occurred_at", sort_order="asc")

        rows, total = await repo.page_login(spec, username="ali", status="success", ip="1.1.1.1")

        assert (list(rows), total) == ([], 0)
        count_sql = str(session.statements[1])
        page_sql = str(session.statements[2])
        assert "UNION" not in count_sql
        assert "LIKE" in count_sql
        assert "occurred_at ASC" in page_sql
        assert "id DESC" in page_sql

    async def test_empty_months_returns_empty_without_table_access(self) -> None:
        """台账无候选月份返回空页 / 零统计且不构造物理表 SQL。"""
        self.monkeypatch.setattr(repo_module, "build_shard_table", _forbid)
        session = _Session(_Result(rows=[]), _Result(rows=[]))
        repo = _repo(session)

        rows, total = await repo.page_operation(_spec(), user_id=None, module=None, action=None, status=None)
        stats = await repo.aggregate_open(_spec("sys_open_log", tenant_id=7))

        assert (list(rows), total) == ([], 0)
        assert (stats.total_calls, stats.failed_calls, stats.cost_time_sum, stats.cost_time_count) == (0, 0, 0, 0)
        assert len(session.statements) == 2

    async def test_shard_key_only_str(self) -> None:
        """仅显式分片键（无时间范围）：窗口 ±1 月，SQL 不附加发生时间条件。"""
        session = _Session(
            _Result(rows=[_row("202610"), _row("202611"), _row("202612")]),
            _Result(scalar=0),
            _Result(mappings=[]),
        )
        repo = _repo(session)
        spec = _spec(occurred_from=None, occurred_to=None, shard_key="202611")

        await repo.page_operation(spec, user_id=None, module=None, action=None, status=None)

        count_sql = str(session.statements[1])
        assert "sys_operation_log_202610" in count_sql
        assert "sys_operation_log_202611" in count_sql
        assert "sys_operation_log_202612" in count_sql

    async def test_open_active_scope_tenant_and_null_last(self) -> None:
        """开放日志 active 台账：archived 跳过、租户强制过滤、NULL 恒末位、排序方向与分页。"""
        session = _Session(
            _Result(rows=[_row("202611", "active"), _row("202612", "archived")]),
            _Result(scalar=5),
            _Result(mappings=[{"id": 2, "tenant_id": 7}, {"id": 1, "tenant_id": 7}]),
        )
        repo = _repo(session)
        spec = _spec("sys_open_log", tenant_id=7, sort_by="cost_time", sort_order="asc", page=2, size=2)

        rows, total = await repo.page_open(
            spec,
            client_id="c1",
            path="/p",
            method="GET",
            result="success",
            status=200,
        )

        assert total == 5
        assert [row["id"] for row in rows] == [2, 1]
        count_sql = str(session.statements[1])
        page_sql = str(session.statements[2])
        assert "UNION" not in count_sql
        assert "tenant_id" in count_sql
        assert "sys_open_log_202611" in count_sql
        assert "sys_open_log_202612" not in count_sql
        assert 7 in _params(session.statements[1])
        assert "IS NULL" in page_sql
        assert "cost_time ASC" in page_sql
        assert "id DESC" in page_sql
        assert "OFFSET" in page_sql

    async def test_open_shard_key_only_datetime_and_failed_result(self) -> None:
        """开放日志分片键时间点 + failed 结果：±1 月合并 UNION ALL，无时间范围条件。"""
        session = _Session(
            _Result(rows=[_row("202610"), _row("202611"), _row("202612")]),
            _Result(scalar=1),
            _Result(mappings=[{"id": 3}]),
        )
        repo = _repo(session)
        spec = _spec(
            "sys_open_log",
            occurred_from=None,
            occurred_to=None,
            shard_key=datetime(2026, 11, 15, 8, 0),
            tenant_id=7,
        )

        rows, total = await repo.page_open(spec, result="failed")

        assert total == 1
        assert rows[0]["id"] == 3
        count_sql = str(session.statements[1])
        assert "UNION ALL" in count_sql
        assert "status >=" in count_sql

    async def test_open_aggregate_multi_month_and_no_range(self) -> None:
        """开放日志统计跨月累加；无时间范围时仅租户条件；空台账零值。"""
        session = _Session(
            _Result(rows=[_row("202610"), _row("202611")]),
            _Result(one_row=(4, 2, 100, 3)),
            _Result(one_row=(1, 0, 10, 1)),
        )
        repo = _repo(session)
        spec = _spec(
            "sys_open_log",
            occurred_from=None,
            occurred_to=None,
            shard_key="202610",
            tenant_id=7,
        )

        stats = await repo.aggregate_open(spec, client_id="c1", result="success")

        assert (stats.total_calls, stats.failed_calls, stats.cost_time_sum, stats.cost_time_count) == (5, 2, 110, 4)
        assert len(session.statements) == 3
        assert 7 in _params(session.statements[1])

        plain_session = _Session(
            _Result(rows=[_row("202610")]),
            _Result(one_row=(2, 1, 20, 2)),
        )
        plain_stats = await _repo(plain_session).aggregate_open(spec)
        assert (plain_stats.total_calls, plain_stats.failed_calls) == (2, 1)
        assert len(plain_session.statements) == 2


class TestGetExplicitMonth(UnitCase):
    """详情 `get` 显式月份与拒绝路径。"""

    async def test_get_valid_month(self) -> None:
        """合法月份定位单分片并返回行映射。"""
        session = _Session(_Result(mappings=[{"id": 1}]))
        repo = _repo(session)

        found = await repo.get(LOG_TYPE_OPEN, 1, month="202611")

        assert found is not None
        assert found["id"] == 1
        assert "sys_open_log_202611" in str(session.statements[0])

    async def test_get_rejections_zero_sql(self) -> None:
        """缺月份 / 非法月份 / 未登记日志类型拒绝且零 SQL。"""
        logger = _LoggerRecorder()
        self.monkeypatch.setattr(repo_module, "_LOGGER", logger)
        session = _Session()
        repo = _repo(session)

        with pytest.raises(ParamError):
            await repo.get(LOG_TYPE_OPERATION, 1, month=cast("str", None))
        with pytest.raises(ParamError):
            await repo.get(LOG_TYPE_OPERATION, 1, month="bad")
        with pytest.raises(ParamError):
            await repo.get("bogus", 1, month="202611")

        assert session.statements == []
        assert [fields["reason"] for _event, fields in logger.calls] == [
            SHARD_QUERY_REASON_MISSING_SHARD_KEY,
            SHARD_QUERY_REASON_INVALID_SHARD_KEY,
            SHARD_QUERY_REASON_TABLE_NOT_ENABLED,
        ]

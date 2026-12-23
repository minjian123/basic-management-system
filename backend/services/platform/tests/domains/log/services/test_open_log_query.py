"""开放调用日志查询服务与仓储聚合测试（阶段十 03_02；Kiwi 3626）。

覆盖（平台 `log` 域 + 基座分片仓储 open 查询）：
- `OpenLogQueryService.query`：租户强制过滤、精确筛选（client_id / path / method / result / status）、
  排序白名单与方向、分页、统计（调用量 / 失败率 / 平均耗时，含耗时空值与 0 值）、
  时间范围默认回看与跨度过限 90203 / 起止倒置 90203、无活跃分片空结果、已归档月份不参与查询不报错；
- `LogShardRepository.page_open` / `aggregate_open`：非法排序字段 / 方向 / 结果值抛出 `ParamError`。
"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from bms_core.audit.events import OPEN_CALL_EVENT
from bms_core.audit.sha256 import Sha256HashChain
from bms_core.audit.shard_repository import LogShardRepository
from bms_core.audit.shards import LOG_TYPE_OPEN
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import AuditLogSettings
from bms_core.core.exceptions import LogTimeRangeExceededError, ParamError
from bms_core.events.base import EventEnvelope
from bms_core.models.platform.log import SHARD_STATUS_ARCHIVED, SysAuditShard
from bms_platform.domains.log.schemas.open_log import OpenLogQueryRequest, OpenLogQueryResult
from bms_platform.domains.log.services.open_log_query import OpenLogQueryService, build_open_log_stats
from bms_platform.domains.log.services.writer import AuditLogWriter
from tests_support.cases import PlatformDbCase
from tests_support.log import current_month, utc_now

pytestmark = pytest.mark.kiwi_id(3626)


class _OpenQueryCase(PlatformDbCase):
    """查询用例公共构造：写入本租户 4 条开放调用记录并组装服务。"""

    base: datetime
    event_ids: ConcurrentStableList[str]

    async def setup_layer(self) -> None:
        """准备共享库会话后写入本用例数据（租户键为命名空间派生，互不干扰）。"""
        await super().setup_layer()
        self.base = utc_now().replace(microsecond=0)
        self.event_ids = ConcurrentStableList()
        await self._seed_rows()
        await self.session.commit()

    def tenant_id(self) -> int:
        """本用例日志租户主键。"""
        return self.user_id()

    def settings(self, *, default_days: int = 90, max_days: int = 3660) -> AuditLogSettings:
        """查询服务参数（宽跨度便于覆盖跨月与归档判定）。"""
        return AuditLogSettings(query_default_days=default_days, max_query_days=max_days)

    def request(self, **overrides: object) -> OpenLogQueryRequest:
        """构造查询请求（默认本租户 + 覆盖本用例时间窗）。"""
        values: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {
                "tenant_id": str(self.tenant_id()),
                "occurred_from": self.base - timedelta(hours=1),
                "occurred_to": self.base + timedelta(hours=1),
            }
        )
        for key, value in overrides.items():
            if value is None:
                values.pop(key, None)
            else:
                values.set(key, value)
        return OpenLogQueryRequest(**dict(values))  # type: ignore[arg-type]

    async def _seed_rows(self) -> None:
        """写入 4 条事件：GET 200 / POST 500 / POST 429 / GET 200 无耗时。"""
        tenant = self.tenant_id()
        writer = AuditLogWriter(self.session, Sha256HashChain(), clock=lambda: self.base)
        specs: ConcurrentStableList[tuple[str, str, str, str, str, int, object, str, str]] = ConcurrentStableList(
            (
                ("e1", "client-c1", "GET", "/api/open/v1/a", "10.0.0.1", 200, 10, "", ""),
                ("e2", "client-c1", "POST", "/api/open/v1/b", "10.0.0.2", 500, 30, "50001", "内部错误"),
                ("e3", "client-c2", "POST", "/api/open/v1/b", "10.0.0.3", 429, 20, "81109", "限流"),
            )
        )
        for index, (name, client_id, method, path, ip, status, cost, error_code, error_msg) in enumerate(specs):
            event_id = self.slug(name)
            self.event_ids.add(event_id)
            event: EventEnvelope = EventEnvelope(
                event_type=OPEN_CALL_EVENT,
                event_id=event_id,
                tenant_id=str(tenant),
                occurred_at=self.base - timedelta(seconds=10 - index),
                payload=ConcurrentStableDict(
                    {
                        "tenant_id": str(tenant),
                        "client_id": client_id,
                        "method": method,
                        "path": path,
                        "ip": ip,
                        "status": status,
                        "cost_time": cost,
                        "error_code": error_code,
                        "error_msg": error_msg,
                    }
                ),
            )
            await writer.write(event)
        missing_cost_id = self.slug("e4")
        self.event_ids.add(missing_cost_id)
        await writer.write(
            EventEnvelope(
                event_type=OPEN_CALL_EVENT,
                event_id=missing_cost_id,
                tenant_id=str(tenant),
                occurred_at=self.base - timedelta(seconds=7),
                payload=ConcurrentStableDict(
                    {
                        "tenant_id": str(tenant),
                        "client_id": "client-c2",
                        "method": "GET",
                        "path": "/api/open/v1/d",
                        "ip": "10.0.0.4",
                        "status": 200,
                    }
                ),
            )
        )


class TestQuerySemantics(_OpenQueryCase):
    """查询服务语义（租户 / 筛选 / 排序 / 分页 / 统计）。"""

    async def test_tenant_filter_and_stats(self) -> None:
        """强制按租户过滤；统计按同筛选集合全量汇总（失败 = status>=400、均值只计非空耗时）。"""
        service = OpenLogQueryService(self.session, self.settings(), clock=lambda: self.base)

        outcome = await service.query(self.request())

        assert isinstance(outcome, OpenLogQueryResult)
        assert outcome.total == 4
        assert {item.event_id for item in outcome.list} == set(self.event_ids)
        assert all(item.tenant_id == self.tenant_id() for item in outcome.list)
        assert outcome.stats.total_calls == 4
        assert outcome.stats.failed_calls == 2
        assert outcome.stats.failure_rate == 0.5
        assert outcome.stats.avg_cost_time_ms == 20.0
        assert outcome.stats.model_dump() == {
            "total_calls": 4,
            "failed_calls": 2,
            "failure_rate": 0.5,
            "avg_cost_time_ms": 20.0,
        }

    async def test_other_tenant_cannot_see_rows(self) -> None:
        """其他租户查询看不到本用例记录。"""
        service = OpenLogQueryService(self.session, self.settings(), clock=lambda: self.base)

        outcome = await service.query(self.request(tenant_id="1"))

        assert not ({item.event_id for item in outcome.list} & set(self.event_ids))
        assert all(item.tenant_id == 1 for item in outcome.list)

    async def test_exact_filters_and_result(self) -> None:
        """按 client_id / path / method / status / result 精确筛选。"""
        service = OpenLogQueryService(self.session, self.settings(), clock=lambda: self.base)

        by_client = await service.query(self.request(client_id="client-c1"))
        by_path = await service.query(self.request(path="/api/open/v1/b"))
        by_method = await service.query(self.request(method="GET"))
        by_status = await service.query(self.request(status=429))
        by_result = await service.query(self.request(result="failed"))
        by_success = await service.query(self.request(result="success"))

        assert {item.event_id for item in by_client.list} == set(self.event_ids[:2])
        assert {item.event_id for item in by_path.list} == set(self.event_ids[1:3])
        assert {item.event_id for item in by_method.list} == {self.event_ids[0], self.event_ids[3]}
        assert [item.event_id for item in by_status.list] == [self.event_ids[2]]
        assert {item.event_id for item in by_result.list} == set(self.event_ids[1:3])
        assert by_result.stats.failed_calls == 2
        assert {item.event_id for item in by_success.list} == {self.event_ids[0], self.event_ids[3]}
        assert by_success.stats.failed_calls == 0
        assert by_success.stats.failure_rate == 0.0

    async def test_sorting_whitelist_and_pagination(self) -> None:
        """按状态倒序、时间正序与分页切片（总数保持全量）。"""
        service = OpenLogQueryService(self.session, self.settings(), clock=lambda: self.base)

        by_status = await service.query(self.request(sort_by="status", sort_order="desc"))
        by_time = await service.query(self.request(sort_by="occurred_at", sort_order="asc"))
        page_two = await service.query(self.request(page=2, size=2))

        assert [item.status for item in by_status.list] == [500, 429, 200, 200]
        assert [item.event_id for item in by_time.list] == list(self.event_ids)
        assert page_two.total == 4
        assert len(page_two.list) == 2
        assert page_two.page == 2
        assert page_two.size == 2

    async def test_time_range_default_and_empty_window(self) -> None:
        """缺省时间范围按默认回看；无活跃分片窗口返回空结果与零统计。"""
        service = OpenLogQueryService(self.session, self.settings(), clock=lambda: self.base)

        default_range = await service.query(
            OpenLogQueryRequest(tenant_id=self.tenant_id()),
        )
        old_window = await service.query(
            OpenLogQueryRequest(
                tenant_id=self.tenant_id(),
                occurred_from=datetime(1990, 1, 1),
                occurred_to=datetime(1990, 1, 2),
            )
        )

        assert {item.event_id for item in default_range.list} == set(self.event_ids)
        assert old_window.total == 0
        assert list(old_window.list) == []
        assert old_window.stats.total_calls == 0
        assert old_window.stats.failure_rate == 0.0
        assert old_window.stats.avg_cost_time_ms == 0.0

    async def test_time_range_exceeded_and_reversed(self) -> None:
        """跨度超过上限与结束早于开始统一 `LogTimeRangeExceededError`（90203）。"""
        service = OpenLogQueryService(self.session, self.settings(default_days=1, max_days=2), clock=lambda: self.base)

        with pytest.raises(LogTimeRangeExceededError):
            await service.query(self.request(occurred_from=self.base - timedelta(days=10), occurred_to=self.base))
        with pytest.raises(LogTimeRangeExceededError):
            await service.query(self.request(occurred_from=self.base, occurred_to=self.base - timedelta(hours=1)))

    async def test_archived_month_is_skipped(self) -> None:
        """台账已归档月份不参与查询（不访问已删除物理表、不报错），返回空结果。"""
        archived = SysAuditShard(
            log_type=LOG_TYPE_OPEN,
            shard_month="209913",
            physical_table="sys_open_log_209913",
            status=SHARD_STATUS_ARCHIVED,
        )
        self.session.add(archived)
        await self.session.flush()
        try:
            service = OpenLogQueryService(self.session, self.settings(max_days=100000), clock=lambda: self.base)
            outcome = await service.query(
                self.request(
                    occurred_from=datetime(2099, 12, 1),
                    occurred_to=datetime(2099, 12, 31),
                )
            )
            assert outcome.total == 0
            assert list(outcome.list) == []
            assert outcome.stats.total_calls == 0
        finally:
            await self.session.rollback()

    def test_build_stats_rounding(self) -> None:
        """统计纯函数：失败率 6 位、平均耗时 2 位；无记录为 0。"""
        stats = build_open_log_stats(total_calls=3, failed_calls=1, cost_time_sum=100, cost_time_count=3)

        assert stats.failure_rate == 0.333333
        assert stats.avg_cost_time_ms == 33.33
        empty = build_open_log_stats(total_calls=0, failed_calls=0, cost_time_sum=0, cost_time_count=0)
        assert (empty.failure_rate, empty.avg_cost_time_ms) == (0.0, 0.0)


class TestRepositoryGuards(_OpenQueryCase):
    """仓储层非法参数与边界。"""

    async def test_invalid_sort_or_order_rejected(self) -> None:
        """排序字段 / 方向非法抛 `ParamError`（10001）。"""
        repo = LogShardRepository(self.session)
        months = ConcurrentStableList([current_month()])
        start = self.base - timedelta(hours=1)
        end = self.base + timedelta(hours=1)
        with pytest.raises(ParamError):
            await repo.page_open(
                months,
                tenant_id=self.tenant_id(),
                occurred_from=start,
                occurred_to=end,
                sort_by="bad",
                sort_order="desc",
                offset=0,
                limit=10,
            )
        with pytest.raises(ParamError):
            await repo.page_open(
                months,
                tenant_id=self.tenant_id(),
                occurred_from=start,
                occurred_to=end,
                sort_by="occurred_at",
                sort_order="up",
                offset=0,
                limit=10,
            )

    async def test_invalid_result_rejected(self) -> None:
        """结果筛选值非法抛 `ParamError`（page_open 与 aggregate_open 同一套条件）。"""
        repo = LogShardRepository(self.session)
        months = ConcurrentStableList([current_month()])
        with pytest.raises(ParamError):
            await repo.page_open(
                months,
                tenant_id=self.tenant_id(),
                result="maybe",
                occurred_from=self.base - timedelta(hours=1),
                occurred_to=self.base + timedelta(hours=1),
                offset=0,
                limit=10,
            )
        with pytest.raises(ParamError):
            await repo.aggregate_open(
                months,
                tenant_id=self.tenant_id(),
                result="maybe",
                occurred_from=self.base - timedelta(hours=1),
                occurred_to=self.base + timedelta(hours=1),
            )

    async def test_page_and_aggregate_with_no_months(self) -> None:
        """无候选分片：分页空集、聚合零值（不访问任何表）。"""
        repo = LogShardRepository(self.session)
        empty_months: ConcurrentStableList[str] = ConcurrentStableList()
        rows, total = await repo.page_open(
            empty_months,
            tenant_id=self.tenant_id(),
            occurred_from=self.base - timedelta(hours=1),
            occurred_to=self.base + timedelta(hours=1),
            offset=0,
            limit=10,
        )
        aggregate = await repo.aggregate_open(
            empty_months,
            tenant_id=self.tenant_id(),
            occurred_from=self.base - timedelta(hours=1),
            occurred_to=self.base + timedelta(hours=1),
        )

        assert (list(rows), total) == ([], 0)
        assert (aggregate.total_calls, aggregate.failed_calls) == (0, 0)

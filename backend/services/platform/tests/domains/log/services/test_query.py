"""审计日志查询服务（Kiwi 3240）：范围收敛、分片路由与详情定位。

口径（06_01）：
- **默认范围**：未给时间范围时回看 `[audit_log].query_default_days` 天；单次跨度超
  `max_query_days` 按参数非法（`90203`）；
- **分片路由**：取台账中落在 `[起始月-1, 结束月+1]` 的分片（覆盖跨月写入延迟）；
- **详情**：由雪花 ID 反解写入月份直接定位单一分片；台账无该分片 → `90201` / `90301`，
  分片在但记录不在 → 同码。

分页断言一律「时间范围 + 主键集合限定 + 包含性」：`total` 是共享库的全局口径，不能与本用例条数全等。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from bms_core.audit.hashchain import BaseHashChain
from bms_core.audit.sha256 import Sha256HashChain
from bms_core.core.config import get_settings
from bms_core.core.exceptions import (
    LoginLogNotFoundError,
    LogTimeRangeExceededError,
    OperationLogNotFoundError,
)
from bms_core.core.id import id_generator
from bms_core.core.id_bits import EPOCH_MS, TIMESTAMP_SHIFT
from bms_core.metrics.prometheus import PrometheusMetrics
from bms_platform.domains.log.services.query import LoginLogQueryService, OperationLogQueryService
from bms_platform.domains.log.services.writer import AuditLogWriter
from tests_support.cases import PlatformDbCase
from tests_support.log import event_row_id, login_event, operation_event, utc_now

pytestmark = pytest.mark.kiwi_id(3240)

_DAY = timedelta(days=1)


def _month_start(months_ago: int) -> datetime:
    """取「若干月前」的月初（构造不在台账里的分片月份用）。"""
    now = utc_now()
    index = now.year * 12 + (now.month - 1) - months_ago
    return datetime(index // 12, index % 12 + 1, 1, tzinfo=UTC)


def _id_of_month_start(months_ago: int) -> int:
    """按雪花位宽构造「某月月初」的日志主键（该月分片未被预建）。"""
    timestamp_ms = int(_month_start(months_ago).timestamp() * 1000)
    return (timestamp_ms - EPOCH_MS) << TIMESTAMP_SHIFT


class _QueryCase(PlatformDbCase):
    """查询服务用例公共构造（平台库会话 + 真写入器造数）。"""

    def tenant_id(self) -> int:
        """本用例日志行的租户主键（链分组键）。"""
        return self.user_id()

    def chain(self) -> BaseHashChain:
        """哈希链实现（与生产缺省一致的 sha256）。"""
        return Sha256HashChain()

    async def seed_operation(self, *, suffix: str, status: int = 200, minutes_ago: int = 1) -> int:
        """写一条操作日志并返回其主键（发生时间按分钟前移，保证排序稳定）。"""
        event = operation_event(
            event_id=self.slug(suffix),
            tenant_id=self.tenant_id(),
            module=self.slug("mod"),
            action=self.slug("act"),
            path=f"/api/v1/{self.slug('p')}",
            status=status,
            user_id=self.tenant_id(),
            username=self.slug("user"),
            occurred_at=utc_now() - timedelta(minutes=minutes_ago),
        )
        await AuditLogWriter(self.session, self.chain()).write(event)
        return await event_row_id(self.session, "operation", self.slug(suffix))

    async def seed_login(self, *, suffix: str, username: str | None = None, status: str = "success") -> int:
        """写一条登录日志并返回其主键。"""
        event = login_event(
            event_id=self.slug(suffix),
            tenant_id=self.tenant_id(),
            username=username or self.slug("login"),
            status=status,
            occurred_at=utc_now() - timedelta(minutes=2),
        )
        await AuditLogWriter(self.session, self.chain()).write(event)
        return await event_row_id(self.session, "login", self.slug(suffix))

    def operation_service(self) -> OperationLogQueryService:
        """操作日志查询服务（真实时钟与参数）。"""
        return OperationLogQueryService(self.session, get_settings().audit_log)

    def login_service(self) -> LoginLogQueryService:
        """登录日志查询服务。"""
        return LoginLogQueryService(self.session, get_settings().audit_log)


class TestOperationLogQuery(_QueryCase):
    """操作日志分页与详情。"""

    async def test_page_returns_own_rows_in_time_order(self) -> None:
        """按发生时间倒序：本用例两行都在结果里，且新行在前。"""
        await self.seed_operation(suffix="q-old", minutes_ago=10)
        await self.seed_operation(suffix="q-new", minutes_ago=1)
        now = utc_now()

        rows, total = await self.operation_service().page(
            user_id=self.tenant_id(),
            module=self.slug("mod"),
            action=None,
            status=None,
            occurred_from=now - _DAY,
            occurred_to=now,
            page=1,
            size=50,
        )

        assert total == 2
        assert [row["event_id"] for row in rows] == [self.slug("q-new"), self.slug("q-old")]

    async def test_page_filters_by_status(self) -> None:
        """状态精确筛选：只命中失败行。"""
        await self.seed_operation(suffix="q-ok", status=200)
        await self.seed_operation(suffix="q-fail", status=500)
        now = utc_now()

        rows, total = await self.operation_service().page(
            user_id=self.tenant_id(),
            module=self.slug("mod"),
            action=self.slug("act"),
            status=500,
            occurred_from=now - _DAY,
            occurred_to=now,
            page=1,
            size=50,
        )

        assert total == 1
        assert rows[0]["event_id"] == self.slug("q-fail")

    async def test_page_default_range_covers_recent_rows(self) -> None:
        """未给时间范围时按默认回看天数收敛（刚写入的行在窗口内）。"""
        await self.seed_operation(suffix="q-default")

        rows, total = await self.operation_service().page(
            user_id=self.tenant_id(),
            module=self.slug("mod"),
            action=None,
            status=None,
            occurred_from=None,
            occurred_to=None,
            page=1,
            size=50,
        )

        assert total == 1
        assert rows[0]["event_id"] == self.slug("q-default")

    async def test_page_rejects_range_overflow(self) -> None:
        """跨度超过 `max_query_days` 按参数非法（90203）。"""
        now = utc_now()
        max_days = get_settings().audit_log.max_query_days

        with pytest.raises(LogTimeRangeExceededError):
            await self.operation_service().page(
                user_id=None,
                module=None,
                action=None,
                status=None,
                occurred_from=now - timedelta(days=max_days + 1),
                occurred_to=now,
                page=1,
                size=10,
            )

    async def test_detail_returns_row(self) -> None:
        """详情按雪花 ID 反解月份定位到单条。"""
        record_id = await self.seed_operation(suffix="q-detail")

        row = await self.operation_service().detail(record_id)

        assert int(str(row["id"])) == record_id
        assert row["event_id"] == self.slug("q-detail")

    async def test_detail_rejects_month_without_shard(self) -> None:
        """台账无该月分片（90201）。"""
        with pytest.raises(OperationLogNotFoundError):
            await self.operation_service().detail(_id_of_month_start(60))

    async def test_detail_rejects_missing_record_in_existing_shard(self) -> None:
        """分片在但记录不在（90201）。"""
        with pytest.raises(OperationLogNotFoundError):
            await self.operation_service().detail(id_generator.next_id())

    async def test_metrics_injection_keeps_query_semantics(self) -> None:
        """注入指标器不改变查询结果与契约。"""
        await self.seed_operation(suffix="q-metrics")
        now = utc_now()
        service = OperationLogQueryService(
            self.session,
            get_settings().audit_log,
            metrics=PrometheusMetrics("platform-test"),
        )

        rows, total = await service.page(
            user_id=self.tenant_id(),
            module=self.slug("mod"),
            action=None,
            status=None,
            occurred_from=now - _DAY,
            occurred_to=now,
            page=1,
            size=50,
        )

        assert total == 1
        assert rows[0]["event_id"] == self.slug("q-metrics")


class TestLoginLogQuery(_QueryCase):
    """登录日志分页与详情。"""

    async def test_page_filters_by_username_and_status(self) -> None:
        """登录名模糊 + 结果精确。"""
        username = self.slug("q-login")
        await self.seed_login(suffix="q-l-ok", username=username, status="success")
        await self.seed_login(suffix="q-l-fail", username=username, status="failed")
        now = utc_now()

        rows, total = await self.login_service().page(
            username=username,
            status="failed",
            ip=None,
            occurred_from=now - _DAY,
            occurred_to=now,
            page=1,
            size=50,
        )

        assert total == 1
        assert rows[0]["username"] == username
        assert rows[0]["status"] == "failed"

    async def test_page_default_range_and_ip_filter(self) -> None:
        """未给时间范围与 IP 筛选（不筛选即命中本用例行）。"""
        username = self.slug("q-login-default")
        await self.seed_login(suffix="q-l-default", username=username)

        rows, total = await self.login_service().page(
            username=username,
            status=None,
            ip=None,
            occurred_from=None,
            occurred_to=None,
            page=1,
            size=50,
        )

        assert total == 1
        assert rows[0]["username"] == username

    async def test_page_rejects_range_overflow(self) -> None:
        """跨度超限（90203）。"""
        now = utc_now()
        max_days = get_settings().audit_log.max_query_days

        with pytest.raises(LogTimeRangeExceededError):
            await self.login_service().page(
                username=None,
                status=None,
                ip=None,
                occurred_from=now - timedelta(days=max_days + 1),
                occurred_to=now,
                page=1,
                size=10,
            )

    async def test_detail_returns_row(self) -> None:
        """详情命中。"""
        record_id = await self.seed_login(suffix="q-l-detail")

        row = await self.login_service().detail(record_id)

        assert int(str(row["id"])) == record_id

    async def test_detail_rejects_month_without_shard(self) -> None:
        """台账无该月分片（90301）。"""
        with pytest.raises(LoginLogNotFoundError):
            await self.login_service().detail(_id_of_month_start(60))

    async def test_detail_rejects_missing_record_in_existing_shard(self) -> None:
        """分片在但记录不在（90301）。"""
        with pytest.raises(LoginLogNotFoundError):
            await self.login_service().detail(id_generator.next_id())

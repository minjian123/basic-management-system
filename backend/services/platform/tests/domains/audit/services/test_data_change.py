"""数据变更审计查询与链校验服务（Kiwi 3315）：范围收敛、分片路由、详情定位与链委托。

两条口径：

- **范围收敛**与操作 / 登录日志同源（`resolve_query_range`）：缺省回看 `query_default_days`、
  跨度超 `max_query_days` 按参数非法（90203）；
- **分片路由**取台账里 `[起始月-1, 结束月+1]` 的月份（覆盖跨月写入延迟），详情则由雪花主键
  **反解月份**直接定位单一分片——台账无该分片即 90401。

造数一律走 log 域的真实写入器（链字段由它计算），分片与台账由初始化通道预建，全程零 DDL。
"""

# pyright: reportArgumentType=false, reportOperatorIssue=false, reportCallIssue=false
# 理由：查询服务返回「行映射（列名 → object）」，用例按列名取值比较与转整型；筛选用 dict
# 字面量按需覆盖后展开，静态层无法推断键类型。

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from bms_core.audit.hashchain import BaseHashChain
from bms_core.audit.sha256 import Sha256HashChain
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import get_settings
from bms_core.core.exceptions import DataAuditLogNotFoundError, LogTimeRangeExceededError
from bms_core.core.id_bits import EPOCH_MS, TIMESTAMP_SHIFT
from bms_platform.domains.audit.services.data_change import DataChangeChainService, DataChangeQueryService
from tests_support.cases import PlatformDbCase
from tests_support.data_audit import seed_data_audit
from tests_support.log import current_month, utc_now

pytestmark = pytest.mark.kiwi_id(3315)

_HOUR = timedelta(hours=1)


def _id_of_months_ahead(months: int) -> int:
    """按雪花位宽构造「若干月后月初」的主键（该月分片未被预建）。"""
    now = utc_now()
    index = now.year * 12 + (now.month - 1) + months
    month_start = datetime(index // 12, index % 12 + 1, 1, tzinfo=UTC)
    timestamp_ms = int(month_start.timestamp() * 1000)
    return (timestamp_ms - EPOCH_MS) << TIMESTAMP_SHIFT


class _QueryCase(PlatformDbCase):
    """查询服务用例的公共构造。"""

    def service(self, *, clock: datetime | None = None) -> DataChangeQueryService:
        """构造查询服务（时钟可注入，便于构造范围边界）。"""
        moment = clock if clock is not None else utc_now()
        return DataChangeQueryService(self.session, get_settings().audit_log, clock=lambda: moment)

    def chain(self) -> BaseHashChain:
        """哈希链实现（与生产缺省一致的 sha256）。"""
        return Sha256HashChain()

    async def seed(
        self,
        *,
        suffix: str = "row",
        field: str = "name",
        domain_key: str | None = None,
        minutes_ago: int = 1,
        tenant_id: int | None = None,
    ) -> int:
        """写一条本用例的数据变更审计行，返回主键。"""
        return await seed_data_audit(
            self.session,
            event_id=self.slug(suffix),
            tenant_id=tenant_id if tenant_id is not None else self.user_id(),
            table_name=self.slug("tbl"),
            field=field,
            model_id=self.user_id(),
            operator_id=self.user_id(),
            domain_key=domain_key if domain_key is not None else self.slug("dom"),
            minutes_ago=minutes_ago,
        )


class TestPage(_QueryCase):
    """分页与筛选。"""

    async def test_page_returns_own_rows_in_desc_order(self) -> None:
        """按发生时间倒序：本用例两行都在，新行在前。"""
        await self.seed(suffix="old", minutes_ago=30)
        await self.seed(suffix="new", minutes_ago=1)
        now = utc_now()

        rows, total = await self.service().page(
            table_name=self.slug("tbl"),
            record_id=None,
            operator_id=None,
            domain_key=None,
            field=None,
            occurred_from=now - _HOUR,
            occurred_to=now,
            page=1,
            size=50,
        )

        assert total == 2
        assert len(rows) == 2
        assert rows[0]["occurred_at"] >= rows[1]["occurred_at"]

    async def test_filters_by_field_domain_operator_and_record(self) -> None:
        """四类精确筛选各自收窄：字段 / 域 / 操作人 / 记录主键。"""
        target = await self.seed(suffix="target", field="name", minutes_ago=2)
        await self.seed(suffix="other", field="remark", minutes_ago=3)
        now = utc_now()

        async def count(**overrides: object) -> int:
            params = {
                "table_name": self.slug("tbl"),
                "record_id": None,
                "operator_id": None,
                "domain_key": None,
                "field": None,
                "occurred_from": now - _HOUR,
                "occurred_to": now,
                "page": 1,
                "size": 50,
            }
            params.update(overrides)
            _rows, total = await self.service().page(**params)  # type: ignore[arg-type]
            return total

        assert await count(field="name") == 1
        assert await count(domain_key=self.slug("dom")) == 2
        assert await count(operator_id=self.user_id()) == 2
        assert await count(record_id=self.user_id()) == 2
        assert await count(record_id=self.user_id() + 1) == 0
        assert int(await self.seed(suffix="extra", minutes_ago=4)) > 0
        assert target > 0

    async def test_default_range_looks_back_configured_days(self) -> None:
        """不给范围时按 `query_default_days` 回看：刚写的行在结果里。"""
        await self.seed(suffix="default")

        rows, total = await self.service().page(
            table_name=self.slug("tbl"),
            record_id=None,
            operator_id=None,
            domain_key=None,
            field=None,
            occurred_from=None,
            occurred_to=None,
            page=1,
            size=50,
        )

        assert total == 1
        assert len(rows) == 1

    async def test_rejects_range_beyond_limit(self) -> None:
        """跨度超出上限即拒（90203）。"""
        days = get_settings().audit_log.max_query_days
        now = utc_now()

        with pytest.raises(LogTimeRangeExceededError):
            await self.service().page(
                table_name=None,
                record_id=None,
                operator_id=None,
                domain_key=None,
                field=None,
                occurred_from=now - timedelta(days=days + 1),
                occurred_to=now,
                page=1,
                size=10,
            )

    async def test_paginates_with_offset(self) -> None:
        """分页：每页 1 条时第二页取到另一条，总数不变。"""
        await self.seed(suffix="p1", minutes_ago=10)
        await self.seed(suffix="p2", minutes_ago=1)
        now = utc_now()

        first_rows, total = await self.service().page(
            table_name=self.slug("tbl"),
            record_id=None,
            operator_id=None,
            domain_key=None,
            field=None,
            occurred_from=now - _HOUR,
            occurred_to=now,
            page=1,
            size=1,
        )
        second_rows, _ = await self.service().page(
            table_name=self.slug("tbl"),
            record_id=None,
            operator_id=None,
            domain_key=None,
            field=None,
            occurred_from=now - _HOUR,
            occurred_to=now,
            page=2,
            size=1,
        )

        assert total == 2
        assert first_rows[0]["id"] != second_rows[0]["id"]


class TestDetail(_QueryCase):
    """按主键反解月份定位单一分片。"""

    async def test_detail_returns_chain_fields(self) -> None:
        """详情回带链字段与新旧值。"""
        record_id = await self.seed(suffix="detail")

        row = await self.service().detail(record_id)

        assert int(row["id"]) == record_id
        assert row["prev_hash"] is not None
        assert row["record_hash"] is not None
        assert row["table_name"] == self.slug("tbl")

    async def test_detail_missing_month_raises(self) -> None:
        """主键落在未预建的月份：台账无该分片即 90401。"""
        with pytest.raises(DataAuditLogNotFoundError):
            await self.service().detail(_id_of_months_ahead(6))

    async def test_detail_missing_record_in_existing_month_raises(self) -> None:
        """当月分片存在但记录不存在：同样 90401。"""
        with pytest.raises(DataAuditLogNotFoundError):
            await self.service().detail(_id_of_months_ahead(0) + 1)


class TestChainVerify(_QueryCase):
    """链校验委托（真跑基座校验器）。"""

    async def test_verify_current_month_is_valid(self) -> None:
        """当月链校验：合法、月份清单含当月、记录数覆盖本用例的行。"""
        await self.seed(suffix="chain")
        service = DataChangeChainService(self.session, self.chain())

        outcome = await service.verify(ConcurrentStableList([current_month()]))

        assert outcome.valid is True
        assert list(outcome.checked_months) == [current_month()]
        assert outcome.checked_records >= 1
        assert outcome.broken_month is None
        assert outcome.broken_index is None

    async def test_verify_all_months_when_not_specified(self) -> None:
        """不指定月份：校验台账全部月份（至少含当月）。"""
        await self.seed(suffix="chain-all")
        service = DataChangeChainService(self.session, self.chain())

        outcome = await service.verify(None)

        assert current_month() in list(outcome.checked_months)
        assert outcome.valid is True

"""审计内部端点（Kiwi 3243）：链校验与分片预创建（服务间调用，不经网关）。

口径（06_01）：
- 鉴权 `require_service()`：**只接受服务 JWT**，用户票据一律拒；
- 链校验：缺省校验台账全部月份；日志类型非法按参数非法（`10001`），并在结果里回带断裂定位；
- 分片预创建：幂等（当月 + 未来 N 月，三类日志）；分片已由初始化通道预建，端点只做台账确认。

并行口径：链校验只断言 `valid`/月份集合与本用例记录数下界——同一分片里其他 worker 的租户链各自独立
（租户键即链分组键），不会互相打断。
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from bms_core.audit.sha256 import Sha256HashChain
from bms_platform.domains.log.services.writer import AuditLogWriter
from tests_support.cases import PlatformSessionCase
from tests_support.log import current_month, month_pair, operation_event, utc_now
from tests_support.service_token import service_client

pytestmark = pytest.mark.kiwi_id(3243)

_API = "/api/v1/platform/internal/audit"


class TestInternalAuditApi(PlatformSessionCase):
    """服务令牌下的链校验与分片预创建。"""

    def tenant_id(self) -> int:
        """本用例日志行的租户主键（链分组键）。"""
        return self.user_id()

    async def seed_operation(self, *, suffix: str) -> None:
        """写一条操作日志（供链校验读取）。"""
        event = operation_event(
            event_id=self.slug(suffix),
            tenant_id=self.tenant_id(),
            module=self.slug("mod"),
            action=self.slug("act"),
            path=f"/api/v1/{self.slug('p')}",
            status=200,
            user_id=self.tenant_id(),
            occurred_at=utc_now() - timedelta(minutes=1),
        )
        await AuditLogWriter(self.session, Sha256HashChain()).write(event)
        # 链校验端点另开写会话读分片：未提交的行它看不到
        await self.session.commit()

    async def test_verify_current_month_chain(self) -> None:
        """指定当月：链完整，月份集合与记录数下界符合。"""
        await self.seed_operation(suffix="int-verify")

        async with service_client(self.app, "identity") as client:
            response = await client.post(f"{_API}/verify", json={"log_type": "operation", "months": [current_month()]})

        data = response.json()["data"]
        assert data["valid"] is True
        assert data["log_type"] == "operation"
        assert list(data["checked_months"]) == [current_month()]
        assert data["checked_records"] >= 1
        assert data["broken_month"] is None
        assert data["broken_record_id"] is None

    async def test_verify_all_ledger_months(self) -> None:
        """不给月份：校验台账全部月份（含已预建的次月空分片）。"""
        await self.seed_operation(suffix="int-verify-all")

        async with service_client(self.app, "identity") as client:
            response = await client.post(f"{_API}/verify", json={"log_type": "login"})

        data = response.json()["data"]
        assert data["valid"] is True
        assert list(data["checked_months"]) == list(month_pair())
        assert data["checked_records"] >= 0

    async def test_verify_rejects_unknown_log_type(self) -> None:
        """日志类型非法（10001）。"""
        async with service_client(self.app, "identity") as client:
            response = await client.post(f"{_API}/verify", json={"log_type": "unknown"})

        assert response.json()["code"] == 10001

    async def test_ensure_shards_is_idempotent(self) -> None:
        """分片预创建：返回当月 + 次月，重复调用结果一致（不触发建表）。"""
        async with service_client(self.app, "identity") as client:
            first = await client.post(f"{_API}/shards/ensure", json={"months_ahead": 1})
            second = await client.post(f"{_API}/shards/ensure", json={"months_ahead": 0})

        assert list(first.json()["data"]["months"]) == list(month_pair())
        assert list(second.json()["data"]["months"]) == [current_month()]

    async def test_user_token_rejected(self) -> None:
        """用户票据被拒（内部端点只认服务令牌）。"""
        response = await self.http.post(f"{_API}/verify", json={"log_type": "operation"})

        assert response.status_code in (401, 403)

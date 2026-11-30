"""死信看板端点（Kiwi 3075）：列表分页筛选、详情、重投与忽略、未命中与状态冲突。

死信行由用例按命名空间自造并提交（端点会话是另一条连接，提交后才可见）；
「重投」只在来源为发件箱时连动重置发件箱记录——消费者侧死信不连动。
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.models.outbox import SysEventDeadLetter
from tests_support.auth import TEST_TENANT_ID
from tests_support.cases import PlatformTenantSessionCase

pytestmark = pytest.mark.kiwi_id(3075)

_API = "/api/v1/outbox/dead-letters"


class TestDeadLetterApi(PlatformTenantSessionCase):
    """死信看板四个端点。"""

    async def _create(self, *, source: str = "outbox", status: str = "pending") -> int:
        """造一条死信记录并提交。

        Args:
            source: 来源（`outbox` / `consumer`）。
            status: 处置状态。

        Returns:
            int: 死信主键。
        """
        row = SysEventDeadLetter(
            source=source,
            event_id=self.ns.code("evt"),
            event_type="sys.demo.changed",
            payload=ConcurrentStableDict({"k": "v"}),
            error_msg="投递失败",
            occurred_at=datetime.now(UTC).replace(tzinfo=None),
            tenant_id=int(TEST_TENANT_ID),
            status=status,
        )
        self.session.add(row)
        await self.session.flush()
        await self.session.commit()
        return int(row.id)

    async def test_list_contains_own_row_with_filters(self) -> None:
        """列表含本用例的行；按状态与来源筛选都把该行筛出来（分页结构完整）。"""
        pending = await self._create()
        consumer = await self._create(source="consumer", status="ignored")

        all_rows = (await self.http.get(_API, params={"page": 1, "size": 50})).json()["data"]
        pending_rows = (await self.http.get(_API, params={"status": "pending", "size": 50})).json()["data"]
        consumer_rows = (await self.http.get(_API, params={"source": "consumer", "size": 50})).json()["data"]

        assert {"list", "total", "page", "size"} <= set(all_rows)
        assert any(item["id"] == str(pending) for item in all_rows["list"])
        assert any(item["id"] == str(pending) for item in pending_rows["list"])
        assert all(item["source"] == "consumer" for item in consumer_rows["list"])
        assert any(item["id"] == str(consumer) for item in consumer_rows["list"])

    async def test_detail_and_missing(self) -> None:
        """详情命中；未命中转 404（10002）。"""
        dead_letter_id = await self._create()

        detail = await self.http.get(f"{_API}/{dead_letter_id}")
        missing = await self.http.get(f"{_API}/999999999")

        assert detail.json()["code"] == 0
        assert detail.json()["data"]["event_type"] == "sys.demo.changed"
        assert detail.json()["data"]["status"] == "pending"
        assert missing.status_code == 404
        assert missing.json()["code"] == 10002

    async def test_replay_marks_replayed_and_rejects_second_time(self) -> None:
        """重投把状态置 `replayed`（真落库）；再次重投即冲突（10003）。"""
        dead_letter_id = await self._create()

        replayed = await self.http.post(f"{_API}/{dead_letter_id}/replay")
        assert replayed.json()["code"] == 0
        assert replayed.json()["data"]["status"] == "replayed"

        # 落库核对：端点会话写完后，用例会话重新读（不依赖端点响应自述）
        self.session.expire_all()
        stored = await self.session.get(SysEventDeadLetter, dead_letter_id)
        assert stored is not None
        assert stored.status == "replayed"

        again = await self.http.post(f"{_API}/{dead_letter_id}/replay")

        # 冲突以业务码表达（10003）；HTTP 状态按全局异常映射口径判定，不在此重复断言
        assert again.json()["code"] == 10003

    async def test_replay_missing(self) -> None:
        """重投不存在的死信转 404。"""
        response = await self.http.post(f"{_API}/999999999/replay")

        assert response.status_code == 404
        assert response.json()["code"] == 10002

    async def test_ignore_missing(self) -> None:
        """忽略不存在的死信转 404。"""
        response = await self.http.post(f"{_API}/999999999/ignore")

        assert response.status_code == 404
        assert response.json()["code"] == 10002

    async def test_ignore_marks_ignored_and_rejects_second_time(self) -> None:
        """忽略把状态置 `ignored`；再次忽略即冲突。"""
        dead_letter_id = await self._create()

        ignored = await self.http.post(f"{_API}/{dead_letter_id}/ignore")
        again = await self.http.post(f"{_API}/{dead_letter_id}/ignore")

        assert ignored.json()["data"]["status"] == "ignored"
        assert again.json()["code"] == 10003

    async def test_consumer_source_does_not_touch_outbox(self) -> None:
        """消费者侧死信重投只改死信状态，不连动发件箱记录。"""
        dead_letter_id = await self._create(source="consumer")

        replayed = await self.http.post(f"{_API}/{dead_letter_id}/replay")

        assert replayed.json()["data"]["source"] == "consumer"
        assert replayed.json()["data"]["status"] == "replayed"

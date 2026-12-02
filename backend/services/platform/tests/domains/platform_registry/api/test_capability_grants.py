"""能力分配授权管理面端点（Kiwi 3323）：清单、人工授予、撤销与四类写校验。

口径：
- 唯一约束是 `(capability_name, consumer_key, deleted_at)`，**能力名由产品清单自持、不可自造**，
  故用例按「能力 × 消费方」组合池逐条领取不同组合，收尾硬删自造行；
- 人工授予是幂等 UPSERT（同组合重复授予改同一行、`source` 固定 manual）；
- 撤销是软撤销（`status=disabled` + `revoked_at`），重复撤销幂等，不存在 10002。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from tests_support.cases import PlatformSessionCase
from tests_support.platform_registry import drop_capability_grant, seed_capability_grant

pytestmark = pytest.mark.kiwi_id(3323)

_API = "/api/v1/capability-grants"

# 组合池（每条用例领不同组合，避免与声明基线及彼此撞唯一约束）
_LIST_CAPABILITY = "notification.read"
_LIST_CONSUMER = "platform"
_GRANT_CAPABILITY = "platform.user.query"
_GRANT_CONSUMER = "biz"
_IDEMPOTENT_CONSUMER = "cw"
_REVOKE_CAPABILITY = "notification.send"
_REVOKE_CONSUMER = "tenant"


class _GrantCase(PlatformSessionCase):
    """授权端点用例构造（造自造组合 + 收尾硬删）。"""

    _ids: ConcurrentStableList[int]

    async def setup_layer(self) -> None:
        """前置：清空本用例自造行登记。"""
        await super().setup_layer()
        self._ids = ConcurrentStableList()

    async def cleanup_layer(self) -> None:
        """后置：硬删自造组合行。"""
        for row_id in self._ids:
            await drop_capability_grant(self.session, row_id)
        await super().cleanup_layer()

    async def create_grant(self, *, capability: str, consumer: str) -> int:
        """造一条启用授权并登记收尾清理。"""
        row_id = await seed_capability_grant(self.session, capability_name=capability, consumer_key=consumer)
        self._ids.add(row_id)
        return row_id

    def track(self, row_id: object) -> None:
        """登记端点写入产生的行（收尾硬删）。"""
        if row_id is not None:
            self._ids.add(int(row_id))  # type: ignore[arg-type]


class TestCapabilityGrantListApi(_GrantCase):
    """清单（分页 + 四类筛选）。"""

    async def test_list_filters_by_pair(self) -> None:
        """按能力名 + 消费方筛选收敛到自造组合。"""
        await self.create_grant(capability=_LIST_CAPABILITY, consumer=_LIST_CONSUMER)

        response = await self.http.get(
            _API,
            params={"capability_name": _LIST_CAPABILITY, "consumer_key": _LIST_CONSUMER},
        )

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["total"] >= 1
        assert data["list"][0]["capability_name"] == _LIST_CAPABILITY
        assert data["list"][0]["consumer_key"] == _LIST_CONSUMER

    async def test_list_filters_by_source(self) -> None:
        """来源筛选下每条都是该来源。"""
        response = await self.http.get(_API, params={"source": "manual", "size": 5})

        assert response.status_code == 200
        assert all(item["source"] == "manual" for item in response.json()["data"]["list"])


class TestCapabilityGrantWriteApi(_GrantCase):
    """人工授予。"""

    async def test_grant_creates_manual_record(self) -> None:
        """授予成功：来源 manual、状态 enabled、理由回带。"""
        response = await self.http.post(
            _API,
            json={"capability_name": _GRANT_CAPABILITY, "consumer_key": _GRANT_CONSUMER, "note": "用例授予"},
        )

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["capability_name"] == _GRANT_CAPABILITY
        assert data["source"] == "manual"
        assert data["status"] == "enabled"
        self.track(data["id"])

    async def test_grant_is_idempotent_upsert(self) -> None:
        """同组合重复授予改同一行（主键不变）。"""
        first = await self.http.post(
            _API, json={"capability_name": _GRANT_CAPABILITY, "consumer_key": _IDEMPOTENT_CONSUMER}
        )
        second = await self.http.post(
            _API, json={"capability_name": _GRANT_CAPABILITY, "consumer_key": _IDEMPOTENT_CONSUMER}
        )

        assert first.json()["data"]["id"] == second.json()["data"]["id"]
        self.track(first.json()["data"]["id"])

    async def test_grant_rejects_unknown_capability(self) -> None:
        """能力未登记 10001。"""
        response = await self.http.post(
            _API, json={"capability_name": f"absent-{self.ns.prefix}", "consumer_key": _GRANT_CONSUMER}
        )

        assert response.status_code == 200
        assert response.json()["code"] == 10001

    async def test_grant_rejects_unknown_consumer(self) -> None:
        """消费方未登记 10001。"""
        response = await self.http.post(
            _API, json={"capability_name": _GRANT_CAPABILITY, "consumer_key": f"absent-{self.ns.prefix}"}
        )

        assert response.status_code == 200
        assert response.json()["code"] == 10001

    async def test_grant_rejects_expired_window(self) -> None:
        """有效期早于当前时间 10001。"""
        expired = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
        response = await self.http.post(
            _API,
            json={
                "capability_name": _GRANT_CAPABILITY,
                "consumer_key": _GRANT_CONSUMER,
                "expire_at": expired,
                "note": "排障",
            },
        )

        assert response.status_code == 200
        assert response.json()["code"] == 10001

    async def test_grant_rejects_temporary_without_note(self) -> None:
        """临时授权缺理由 10001（有效期与理由成对）。"""
        future = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
        response = await self.http.post(
            _API,
            json={"capability_name": _GRANT_CAPABILITY, "consumer_key": _GRANT_CONSUMER, "expire_at": future},
        )

        assert response.status_code == 200
        assert response.json()["code"] == 10001


class TestCapabilityGrantRevokeApi(_GrantCase):
    """撤销（软撤销 + 幂等）。"""

    async def test_revoke_soft_deletes_and_is_idempotent(self) -> None:
        """首次撤销置 disabled 并记时间；再次撤销幂等。"""
        row_id = await self.create_grant(capability=_REVOKE_CAPABILITY, consumer=_REVOKE_CONSUMER)

        first = await self.http.delete(f"{_API}/{row_id}")
        assert first.status_code == 200
        data = first.json()["data"]
        assert data["status"] == "disabled"
        assert data["revoked_at"] is not None

        second = await self.http.delete(f"{_API}/{row_id}")
        assert second.status_code == 200
        assert second.json()["data"]["status"] == "disabled"

    async def test_revoke_unknown_record_not_found(self) -> None:
        """记录不存在 404 + 10002。"""
        response = await self.http.delete(f"{_API}/9000000000000000001")

        assert response.status_code == 404
        assert response.json()["code"] == 10002

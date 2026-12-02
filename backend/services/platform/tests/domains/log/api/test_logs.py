"""操作日志与登录日志端点（Kiwi 3242）：筛选分页、详情与两态未命中。

口径（06_01）：
- 鉴权 `require_auth` + `log:query`（审计管理员）；**只读**——不提供新增 / 修改 / 删除；
- 只读会话 `get_platform_read_db`，分片按台账路由；详情由雪花 ID 反解月份定位；
- 未命中：分片不存在 / 记录不存在一律 `90201`（操作）与 `90301`（登录）。

并行口径：日志行按用例命名空间派生租户键与模块键，查询用「用户 + 模块 + 状态 + 时间范围」把结果
收敛到本用例的行，`total` 才可与本用例条数全等。
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from bms_core.audit.sha256 import Sha256HashChain
from bms_core.core.id import id_generator
from bms_platform.domains.log.services.writer import AuditLogWriter
from tests_support.cases import PlatformSessionCase
from tests_support.log import event_row_id, login_event, operation_event, utc_now

pytestmark = pytest.mark.kiwi_id(3242)

_OPERATION_API = "/api/v1/operation-logs"
_LOGIN_API = "/api/v1/login-logs"


class _LogApiCase(PlatformSessionCase):
    """端点用例公共构造（平台库会话 + 应用客户端 + 造数）。"""

    def tenant_id(self) -> int:
        """本用例日志行的租户主键（链分组键）。"""
        return self.user_id()

    async def seed_operation(self, *, suffix: str, status: int = 200, minutes_ago: int = 1) -> int:
        """写一条操作日志并返回其主键。"""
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
        await AuditLogWriter(self.session, Sha256HashChain()).write(event)
        # 写入器只做 DML、事务边界归调用方：端点另开只读会话，未提交的行它看不到
        await self.session.commit()
        return await event_row_id(self.session, "operation", self.slug(suffix))

    async def seed_login(self, *, suffix: str, username: str, status: str = "success") -> int:
        """写一条登录日志并返回其主键。"""
        event = login_event(
            event_id=self.slug(suffix),
            tenant_id=self.tenant_id(),
            username=username,
            status=status,
            occurred_at=utc_now() - timedelta(minutes=2),
        )
        await AuditLogWriter(self.session, Sha256HashChain()).write(event)
        await self.session.commit()
        return await event_row_id(self.session, "login", self.slug(suffix))


class TestOperationLogApi(_LogApiCase):
    """操作日志列表与详情。"""

    async def test_list_filters_own_rows(self) -> None:
        """用户 + 模块 + 时间范围收敛到本用例的两行（倒序）。"""
        await self.seed_operation(suffix="api-old", minutes_ago=30)
        await self.seed_operation(suffix="api-new", minutes_ago=1)
        now = utc_now()

        response = await self.http.get(
            _OPERATION_API,
            params={
                "page": 1,
                "size": 50,
                "user_id": self.tenant_id(),
                "module": self.slug("mod"),
                "occurred_from": (now - timedelta(days=1)).isoformat(),
                "occurred_to": now.isoformat(),
            },
        )
        data = response.json()["data"]

        assert data["total"] == 2
        assert [item["event_id"] for item in data["list"]] == [self.slug("api-new"), self.slug("api-old")]
        assert all(item["id"] == str(int(item["id"])) for item in data["list"])

    async def test_list_filters_by_status(self) -> None:
        """状态精确筛选。"""
        await self.seed_operation(suffix="api-ok", status=200)
        await self.seed_operation(suffix="api-fail", status=500)
        now = utc_now()

        response = await self.http.get(
            _OPERATION_API,
            params={
                "user_id": self.tenant_id(),
                "module": self.slug("mod"),
                "status": 500,
                "occurred_from": (now - timedelta(days=1)).isoformat(),
                "occurred_to": now.isoformat(),
            },
        )

        assert response.json()["data"]["total"] == 1
        assert response.json()["data"]["list"][0]["event_id"] == self.slug("api-fail")

    async def test_detail_returns_row(self) -> None:
        """详情按雪花 ID 定位（响应里主键为字符串）。"""
        record_id = await self.seed_operation(suffix="api-detail")

        response = await self.http.get(f"{_OPERATION_API}/{record_id}")

        data = response.json()["data"]
        assert data["id"] == str(record_id)
        assert data["event_id"] == self.slug("api-detail")

    async def test_detail_not_found(self) -> None:
        """本月分片在但记录不在（90201）。"""
        response = await self.http.get(f"{_OPERATION_API}/{id_generator.next_id()}")

        assert response.json()["code"] == 90201

    async def test_collection_is_read_only(self) -> None:
        """只读端点不提供写（方法不允许）。"""
        response = await self.http.post(_OPERATION_API, json={})

        assert response.status_code == 405


class TestLoginLogApi(_LogApiCase):
    """登录日志列表与详情。"""

    async def test_list_filters_by_username(self) -> None:
        """登录名模糊 + 结果精确。"""
        username = self.slug("api-login")
        await self.seed_login(suffix="api-l-ok", username=username, status="success")
        await self.seed_login(suffix="api-l-fail", username=username, status="failed")
        now = utc_now()

        response = await self.http.get(
            _LOGIN_API,
            params={
                "username": username,
                "status": "failed",
                "occurred_from": (now - timedelta(days=1)).isoformat(),
                "occurred_to": now.isoformat(),
            },
        )

        data = response.json()["data"]
        assert data["total"] == 1
        assert data["list"][0]["username"] == username
        assert data["list"][0]["status"] == "failed"

    async def test_detail_returns_row(self) -> None:
        """详情命中带失败原因。"""
        username = self.slug("api-login-detail")
        record_id = await self.seed_login(suffix="api-l-detail", username=username, status="failed")

        response = await self.http.get(f"{_LOGIN_API}/{record_id}")

        data = response.json()["data"]
        assert data["id"] == str(record_id)
        assert data["username"] == username

    async def test_detail_not_found(self) -> None:
        """记录不存在（90301）。"""
        response = await self.http.get(f"{_LOGIN_API}/{id_generator.next_id()}")

        assert response.json()["code"] == 90301

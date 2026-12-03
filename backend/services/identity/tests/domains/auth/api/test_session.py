"""会话管理端点：在线列表 / 详情 / 强制踢出（挂 `require_auth` + 权限码）。

端点自己按请求租户开会话（`session_scope`），因此「缺租户」必须在进入库之前就被拒（20001），否则
会按默认库查到别人的会话。列表只列在线、详情含已撤销、踢出即时生效——三者口径不同，逐项断言。
"""

# 用例直调 `_to_item` / `_require_tenant`（记录映射与缺租户判定只在端点内部）
# pyright: reportPrivateUsage=false

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.db.keys import build_tenant_db_key
from bms_core.db.tenant import TenantContext
from bms_core.schemas.pagination import BasePageQuery
from bms_identity.domains.auth.api import session as session_api
from tests_support.identity import (
    RecordingPublisher,
    RecordingSessionStore,
    ScriptedSessionSecurity,
    build_request,
)
from tests_support.service_cases import IdentitySessionCase

pytestmark = pytest.mark.kiwi_id(3457)

_BASE = "/api/v1/sessions"


class _Case(IdentitySessionCase):
    """本文件共用：本用例用户主键与十进制会话 id。"""

    def sid(self, offset: int) -> str:
        """派生十进制会话 id。

        Args:
            offset: 偏移量。

        Returns:
            str: 会话 id。
        """
        return str(self.user_id() * 100 + offset)


class TestList(_Case):
    """在线会话列表。"""

    async def test_lists_only_active_own_sessions(self) -> None:
        """按用户筛选后只含在线会话（撤销行不出现）。"""
        user_id = self.user_id()
        await self.create_session(session_id=self.sid(1), user_id=user_id, device="pytest-agent")
        await self.create_session(session_id=self.sid(2), user_id=user_id, revoked=True)

        response = await self.http.get(_BASE, params={"user_id": user_id, "size": 50})

        data = response.json()["data"]
        assert data["total"] == 1
        assert data["list"][0]["session_id"] == self.sid(1)
        assert data["list"][0]["device"] == "pytest-agent"

    async def test_filters_by_device(self) -> None:
        """设备模糊筛选下推到仓储。"""
        user_id = self.user_id()
        await self.create_session(session_id=self.sid(3), user_id=user_id, device="Mozilla Chrome")
        await self.create_session(session_id=self.sid(4), user_id=user_id, device="curl")

        response = await self.http.get(_BASE, params={"user_id": user_id, "device": "Chrome"})

        assert [item["session_id"] for item in response.json()["data"]["list"]] == [self.sid(3)]

    async def test_missing_tenant_is_unauthorized(self) -> None:
        """缺租户上下文 → 20001（不得落到默认库查出别人的会话）。"""
        request = build_request(self.app, path=_BASE, method="GET")

        with pytest.raises(Exception) as exc:
            await session_api.list_sessions(
                request,
                BasePageQuery(),
                ScriptedSessionSecurity(),
                RecordingSessionStore(),
                RecordingPublisher(),
                None,
            )

        self.assert_error(exc.value, code=20001)

    async def test_tenant_without_id_is_unauthorized(self) -> None:
        """租户缺主键 → 20001（无法定位会话库）。"""
        context = TenantContext(code="demo", db_key=build_tenant_db_key("demo"), name="演示租户")

        with pytest.raises(Exception) as exc:
            session_api._require_tenant(context)

        self.assert_error(exc.value, code=20001)


class TestDetail(_Case):
    """会话详情。"""

    async def test_returns_revoked_row(self) -> None:
        """详情返回已撤销行（供前端展示 revoked 状态）。"""
        await self.create_session(session_id=self.sid(5), user_id=self.user_id(), revoked=True)

        response = await self.http.get(f"{_BASE}/{self.sid(5)}")

        assert response.status_code == 200
        assert response.json()["data"]["revoked_at"] is not None

    async def test_missing_returns_20011(self) -> None:
        """不存在 → 20011。"""
        response = await self.http.get(f"{_BASE}/{self.sid(99)}")

        self.assert_error(response, code=20011)


class TestKick(_Case):
    """强制踢出。"""

    async def test_kick_revokes(self) -> None:
        """踢出即时生效并回撤销时间与原因。"""
        await self.create_session(session_id=self.sid(6), user_id=self.user_id())

        response = await self.http.post(f"{_BASE}/{self.sid(6)}/kick")

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["reason"] == "kick"
        assert data["revoked_at"] is not None

        detail = await self.http.get(f"{_BASE}/{self.sid(6)}")
        assert detail.json()["data"]["revoked_at"] is not None

    async def test_repeat_kick_returns_20013(self) -> None:
        """重复踢出 → 20013。"""
        await self.create_session(session_id=self.sid(7), user_id=self.user_id(), revoked=True)

        response = await self.http.post(f"{_BASE}/{self.sid(7)}/kick")

        self.assert_error(response, code=20013)

    async def test_kick_missing_returns_20011(self) -> None:
        """踢不存在的会话 → 20011。"""
        response = await self.http.post(f"{_BASE}/{self.sid(98)}/kick")

        self.assert_error(response, code=20011)


class TestMapping(_Case):
    """记录 → 契约映射。"""

    async def test_to_item_maps_optional_fields(self) -> None:
        """设备 / IP 为空时契约字段为 None（不是空串）。"""
        record = await self.create_session(session_id=self.sid(8), user_id=self.user_id())

        item = session_api._to_item(record)

        assert item.session_id == self.sid(8)
        assert item.user_id == self.user_id()
        assert item.device is None
        assert item.ip is None
        assert item.revoked_at is None
        assert cast("Any", item).model_dump()["user_id"] == str(self.user_id())

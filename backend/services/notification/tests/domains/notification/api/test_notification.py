"""通知中心端点：列表 / 详情（查看即已读）/ 未读数 / 批量已读 / 删除 / 内部未读数。

未读数是**服务端唯一口径**（前端据此校准角标），因此每次写操作都要回「操作后未读总数」；
权限维度上，列表与详情挂 `notification:query`、写挂 `notification:update` / `notification:delete`，
未读数属登录态内建能力不设权限码。用例逐例用**命名空间派生的用户主键**做主体，互不串行。
"""

# 本文件把查询参数以字典透传给 httpx（值类型统一为 object），
# 故放开相应类型判定。
# pyright: reportArgumentType=false

from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from bms_core.core.concurrent import ConcurrentStableFrozenDict
from bms_notification.domains.notification.models.notification import SysNotification
from tests_support.auth import auth_headers
from tests_support.notification import seed_notification
from tests_support.service_cases import NotificationSessionCase
from tests_support.service_token import service_http

pytestmark = pytest.mark.kiwi_id(3415)

_BASE = "/api/v1/notifications"
_INTERNAL = "/api/v1/notifications/internal/unread-count"


class _ApiCase(NotificationSessionCase):
    """端点用例共用：本用例用户主体与鉴权头。"""

    uid: int

    async def setup_layer(self) -> None:
        """开会话并派生用户主键（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        self.uid = self.user_id()

    def headers(self, subject: int | None = None) -> ConcurrentStableFrozenDict[str, str]:
        """本用例主体的鉴权头。

        Args:
            subject: 用户主键（缺省本用例用户）。

        Returns:
            ConcurrentStableFrozenDict[str, str]: 请求头。
        """
        return auth_headers(subject=str(subject or self.uid))

    async def get(self, url: str, **params: object):
        """以本用例主体发 GET。

        Args:
            url: 路径。
            **params: 查询参数。

        Returns:
            httpx.Response: 响应。
        """
        return await self.http.get(url, params=params or None, headers=self.headers())


class TestList(_ApiCase):
    """列表读面（自己的行 + 筛选）。"""

    async def test_lists_only_own_rows_by_keyword(self) -> None:
        """关键字收敛后只剩自己的行（他人同名行不出现）。"""
        code = self.ns.code("own")
        await seed_notification(self.session, user_id=self.uid, title=f"{code} 我的")
        await seed_notification(self.session, user_id=self.uid + 1, title=f"{code} 他人")
        await self.session.commit()

        response = await self.get(_BASE, keyword=code)

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["total"] == 1
        assert data["list"][0]["title"].startswith(code)

    async def test_filters_by_type_and_read_state(self) -> None:
        """`type` 与 `is_read` 查询参数转成通用筛选条件后下推。"""
        code = self.ns.code("filter")
        await seed_notification(
            self.session, user_id=self.uid, title=f"{code} 甲", notification_type="alert", is_read=True
        )
        await seed_notification(self.session, user_id=self.uid, title=f"{code} 乙", notification_type="system")
        await self.session.commit()

        alerts = await self.get(_BASE, keyword=code, type="alert")
        unread = await self.get(_BASE, keyword=code, is_read="false")

        assert alerts.json()["data"]["total"] == 1
        assert unread.json()["data"]["total"] == 1
        assert unread.json()["data"]["list"][0]["type"] == "system"

    async def test_rejects_malformed_filters(self) -> None:
        """`filters` 非 JSON / 非数组一律 10001（不静默忽略成无条件查询）。"""
        broken = await self.get(_BASE, filters="{not-json")
        not_array = await self.get(_BASE, filters=json.dumps({"field": "type"}))

        self.assert_error(broken, code=10001)
        self.assert_error(not_array, code=10001)


class TestReadState(_ApiCase):
    """详情 / 未读数 / 批量已读。"""

    async def test_unread_count_is_server_side_truth(self) -> None:
        """未读数按主体统计（本用例用户独立，可精确断言）。"""
        await seed_notification(self.session, user_id=self.uid, title=self.ns.code("u1"))
        await seed_notification(self.session, user_id=self.uid, title=self.ns.code("u2"), is_read=True)
        await self.session.commit()

        response = await self.get(f"{_BASE}/unread-count")

        assert response.json()["data"]["count"] == 1

    async def test_detail_marks_read(self) -> None:
        """查看即已读：库内 `is_read` 变 True。"""
        row = await seed_notification(self.session, user_id=self.uid, title=self.ns.code("d1"))
        await self.session.commit()

        response = await self.get(f"{_BASE}/{int(row.id)}")
        await self.session.commit()
        await self.session.refresh(row)

        assert response.json()["data"]["is_read"] is True
        assert bool(row.is_read) is True

    async def test_detail_can_skip_marking(self) -> None:
        """`mark_read=false` 只读不改状态（列表回填场景）。"""
        row = await seed_notification(self.session, user_id=self.uid, title=self.ns.code("d2"))
        await self.session.commit()

        response = await self.get(f"{_BASE}/{int(row.id)}", mark_read="false")
        await self.session.commit()
        await self.session.refresh(row)

        assert response.json()["data"]["is_read"] is False
        assert bool(row.is_read) is False

    async def test_mark_read_returns_remaining_count(self) -> None:
        """批量已读回操作后未读总数（前端据此校准角标）。"""
        row = await seed_notification(self.session, user_id=self.uid, title=self.ns.code("r1"))
        await self.session.commit()

        response = await self.http.post(f"{_BASE}/read", json={"ids": [int(row.id)]}, headers=self.headers())

        assert response.json()["data"]["count"] == 0  # premise: own-data 按本用例用户主键统计，与他人行无关

    async def test_mark_all_read_returns_zero(self) -> None:
        """全部已读回 0。"""
        await seed_notification(self.session, user_id=self.uid, title=self.ns.code("r2"))
        await self.session.commit()

        response = await self.http.post(f"{_BASE}/read-all", headers=self.headers())

        assert response.json()["data"]["count"] == 0  # premise: own-data 按本用例用户主键统计，与他人行无关

    async def test_rejects_empty_read_batch(self) -> None:
        """空 id 列表按 70103 拒绝（避免「全量已读」被误触发）。"""
        response = await self.http.post(f"{_BASE}/read", json={"ids": []}, headers=self.headers())

        self.assert_error(response, code=70103)


class TestOwnership(_ApiCase):
    """越权（读他人 / 删他人）。"""

    async def test_detail_rejects_other_user_row(self) -> None:
        """他人通知按 70102 拒绝（不泄内容）。"""
        row = await seed_notification(self.session, user_id=self.uid + 7, title=self.ns.code("x1"))
        await self.session.commit()

        response = await self.get(f"{_BASE}/{int(row.id)}")

        self.assert_error(response, code=70102)

    async def test_detail_missing_returns_70101(self) -> None:
        """不存在的通知按 70101。"""
        response = await self.get(f"{_BASE}/{self.uid + 100_000}")

        self.assert_error(response, code=70101)

    async def test_delete_soft_deletes_own_row(self) -> None:
        """删除为软删（行仍在、`deleted_at` 有值）。"""
        row = await seed_notification(self.session, user_id=self.uid, title=self.ns.code("x2"))
        await self.session.commit()

        response = await self.http.delete(f"{_BASE}/{int(row.id)}", headers=self.headers())
        await self.session.commit()
        await self.session.refresh(row)

        assert response.json()["data"] is True
        assert row.deleted_at is not None

    async def test_delete_rejects_other_user_row(self) -> None:
        """删他人通知按 70106 拒绝。"""
        row = await seed_notification(self.session, user_id=self.uid + 9, title=self.ns.code("x3"))
        await self.session.commit()

        response = await self.http.delete(f"{_BASE}/{int(row.id)}", headers=self.headers())

        self.assert_error(response, code=70106)

    async def test_deleted_row_disappears_from_list(self) -> None:
        """软删后列表不再出现该行（只处理自己的行，不碰他人）。"""
        code = self.ns.code("gone")
        row = await seed_notification(self.session, user_id=self.uid, title=f"{code} 待删")
        await self.session.commit()
        await self.http.delete(f"{_BASE}/{int(row.id)}", headers=self.headers())
        await self.session.commit()

        response = await self.get(_BASE, keyword=code)

        assert response.json()["data"]["total"] == 0  # premise: own-data 关键字收敛到本用例标题，只含自己的行
        gone = (
            (await self.session.execute(select(SysNotification).where(SysNotification.id == int(row.id))))
            .scalars()
            .first()
        )
        assert gone is not None


class TestInternalUnread(_ApiCase):
    """内部面：显式用户未读数（服务间专用）。"""

    async def test_platform_service_reads_by_user_id(self) -> None:
        """平台服务身份按显式用户主键取未读数（工作台角标统一出口）。"""
        await seed_notification(self.session, user_id=self.uid, title=self.ns.code("i1"))
        await self.session.commit()

        async with service_http("notification", "platform") as client:
            response = await client.get(_INTERNAL, params={"user_id": self.uid})

        assert response.status_code == 200
        assert response.json()["data"]["count"] == 1

    async def test_user_token_rejected(self) -> None:
        """用户票据调内部面一律拒（服务身份不入用户令牌）。"""
        response = await self.http.get(_INTERNAL, params={"user_id": self.uid})

        assert response.status_code in (401, 403)

    async def test_non_positive_user_id_rejected(self) -> None:
        """`user_id` 须为正（0 直接被请求契约拦下）。"""
        async with service_http("notification", "platform") as client:
            response = await client.get(_INTERNAL, params={"user_id": 0})

        assert response.status_code != 200 or response.json().get("code") != 0


class TestFiltersArray(_ApiCase):
    """通用筛选数组（合法 JSON 数组路径）。"""

    async def test_accepts_filter_array(self) -> None:
        """合法 `filters` 数组被解析为筛选条件并下推。"""
        code = self.ns.code("arr")
        await seed_notification(self.session, user_id=self.uid, title=f"{code} 甲", notification_type="alert")
        await seed_notification(self.session, user_id=self.uid, title=f"{code} 乙")
        await self.session.commit()

        filters = json.dumps([{"field": "type", "operator": "eq", "value": "alert"}])
        response = await self.get(_BASE, keyword=code, filters=filters)

        assert response.json()["data"]["total"] == 1

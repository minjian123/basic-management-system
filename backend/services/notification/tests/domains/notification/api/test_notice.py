"""公告端点：管理列表 / 全员列表 / 新建 / 编辑 / 删除 / 详情 / 回执 / 统计 / 内部过期。

公告的状态机与可见性在服务层，端点只负责「取当前语言 + 判定是否管理态 + 把错误码翻译成响应」。
本文件按端点为单位验收；`read-stats` 的成功路径用**直调端点 + 注入替身**覆盖（装配态
`[service_client].provider = http`，真实平台用户出口在本机不可达，见批次偏差登记）。
"""

# 本文件直调公告端点并注入应读人数 / 服务调用替身（端口形状由产品代码定），
# 故放开相应类型判定。
# pyright: reportArgumentType=false, reportOptionalMemberAccess=false

from __future__ import annotations

from datetime import timedelta

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenDict
from bms_core.core.exceptions import NoticeAudienceUnavailableError
from bms_core.optionset.local import LocalOptionSetRegistry
from bms_notification.domains.notification.api import notice as notice_api
from bms_notification.domains.notification.models.notice import SysNoticeRead
from bms_notification.domains.notification.services.notice_audience import NoticeAudienceReader
from tests_support.auth import auth_headers
from tests_support.notification import seed_notice, seed_notice_i18n, utc_now
from tests_support.service_cases import NotificationSessionCase, ServiceUnitCase
from tests_support.service_token import service_http

pytestmark = pytest.mark.kiwi_id(3416)

_BASE = "/api/v1/notices"
_INTERNAL_EXPIRE = "/api/v1/notices/internal/expire"
_LOCALE = "zh-CN"


class _NoticeCase(NotificationSessionCase):
    """公告端点用例共用：本用例用户主体与鉴权头。"""

    uid: int

    async def setup_layer(self) -> None:
        """开会话并派生用户主键（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        self.uid = self.user_id()

    def headers(self) -> ConcurrentStableFrozenDict[str, str]:
        """本用例主体的鉴权头。

        Returns:
            ConcurrentStableFrozenDict[str, str]: 请求头。
        """
        return auth_headers(subject=str(self.uid))


class TestManageList(_NoticeCase):
    """管理列表（状态 / 类型 / 关键字筛选）。"""

    async def test_lists_own_codes_with_all_statuses(self) -> None:
        """管理态可见草稿与发布中（术语闭集外一律 10001）。"""
        code = self.ns.code("list")
        await seed_notice(self.session, title=f"{code} 草稿", status="draft")
        await seed_notice(self.session, title=f"{code} 发布", status="published")
        await self.session.commit()

        response = await self.http.get(_BASE, params={"keyword": code}, headers=self.headers())

        assert response.status_code == 200
        assert response.json()["data"]["total"] == 2

    async def test_filters_status_and_type(self) -> None:
        """状态与类型筛选下推（类型为可增长选项集，合法值直接放行）。"""
        code = self.ns.code("draft")
        await seed_notice(self.session, title=f"{code} 甲", status="draft", notice_type="policy")
        await seed_notice(self.session, title=f"{code} 乙", status="published")
        await self.session.commit()

        drafts = await self.http.get(_BASE, params={"keyword": code, "status": "draft"}, headers=self.headers())
        policies = await self.http.get(_BASE, params={"keyword": code, "type": "policy"}, headers=self.headers())

        assert drafts.json()["data"]["total"] == 1
        assert policies.json()["data"]["total"] == 1

    async def test_rejects_unknown_status(self) -> None:
        """状态不在闭集内按 10001 拒绝（不静默当成无条件）。"""
        response = await self.http.get(_BASE, params={"status": "archived"}, headers=self.headers())

        self.assert_error(response, code=10001)


class TestPublishedList(_NoticeCase):
    """全员发布中列表（可见性下推）。"""

    async def test_only_visible_published_rows(self) -> None:
        """草稿、未来发布、已过期三类都不出现；发布中且窗口内出现。"""
        code = self.ns.code("vis")
        await seed_notice(self.session, title=f"{code} 可见", is_top=True)
        await seed_notice(self.session, title=f"{code} 草稿", status="draft")
        await seed_notice(self.session, title=f"{code} 未来", publish_at=utc_now() + timedelta(days=1))
        await seed_notice(
            self.session,
            title=f"{code} 过期",
            publish_at=utc_now() - timedelta(days=2),
            expire_at=utc_now() - timedelta(days=1),
        )
        await self.session.commit()

        response = await self.http.get(f"{_BASE}/published", params={"size": 200}, headers=self.headers())

        visible = [item["title"] for item in response.json()["data"]["list"] if item["title"].startswith(code)]
        assert visible == [f"{code} 可见"]


class TestCreate(_NoticeCase):
    """新建公告（草稿 / 直接发布 / 内容与时间校验）。"""

    async def test_create_published(self) -> None:
        """直接发布：状态 published 且落多语言附表。"""
        code = self.ns.code("pub")

        response = await self.http.post(
            _BASE,
            json={"i18n": {_LOCALE: {"title": code, "content": "<p>正文</p>"}}},
            params={"locale": _LOCALE},
            headers=self.headers(),
        )

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["status"] == "published"
        assert data["title"] == code

    async def test_create_draft_without_content(self) -> None:
        """草稿允许空正文（发布时才要求可读文本）。"""
        code = self.ns.code("draft-new")

        response = await self.http.post(
            _BASE,
            json={"i18n": {_LOCALE: {"title": code, "content": ""}}, "publish": False},
            params={"locale": _LOCALE},
            headers=self.headers(),
        )

        assert response.json()["data"]["status"] == "draft"

    async def test_publish_requires_content(self) -> None:
        """发布时正文去标签后为空按 70205 拒绝。"""
        response = await self.http.post(
            _BASE,
            json={"i18n": {_LOCALE: {"title": self.ns.code("empty"), "content": "<p> </p>"}}},
            params={"locale": _LOCALE},
            headers=self.headers(),
        )

        self.assert_error(response, code=70205)

    async def test_expire_before_publish_rejected(self) -> None:
        """过期时间必须晚于发布时间（70203）。"""
        now = utc_now()

        response = await self.http.post(
            _BASE,
            json={
                "i18n": {_LOCALE: {"title": self.ns.code("time"), "content": "<p>正文</p>"}},
                "publish_at": (now - timedelta(hours=1)).isoformat(),
                "expire_at": (now - timedelta(hours=2)).isoformat(),
            },
            params={"locale": _LOCALE},
            headers=self.headers(),
        )

        self.assert_error(response, code=70203)

    async def test_missing_required_locale_title_rejected(self) -> None:
        """缺少请求语言的标题按 10001 拒绝。"""
        response = await self.http.post(
            _BASE,
            json={"i18n": {"en-US": {"title": "hello", "content": "<p>x</p>"}}},
            params={"locale": _LOCALE},
            headers=self.headers(),
        )

        self.assert_error(response, code=10001)


class TestUpdateAndDelete(_NoticeCase):
    """编辑与删除（状态机冲突 / 软删连带附表）。"""

    async def test_update_toggles_top_and_republishes_event(self) -> None:
        """编辑已发布公告：置顶生效、状态保持发布中。"""
        row = await seed_notice(self.session, title=self.ns.code("upd"))
        await self.session.commit()

        response = await self.http.put(f"{_BASE}/{int(row.id)}", json={"is_top": True}, headers=self.headers())
        await self.session.commit()
        await self.session.refresh(row)

        assert response.json()["data"]["is_top"] is True
        assert row.status == "published"

    async def test_update_offline_notice_rejected(self) -> None:
        """已下线公告不可再编辑（70204）。"""
        row = await seed_notice(self.session, title=self.ns.code("off"), status="offline")
        await self.session.commit()

        response = await self.http.put(f"{_BASE}/{int(row.id)}", json={"is_top": True}, headers=self.headers())

        self.assert_error(response, code=70204)

    async def test_update_cannot_withdraw_to_draft(self) -> None:
        """不支持把已发布公告撤回草稿（70204）。"""
        row = await seed_notice(self.session, title=self.ns.code("withdraw"))
        await self.session.commit()

        response = await self.http.put(f"{_BASE}/{int(row.id)}", json={"publish": False}, headers=self.headers())

        self.assert_error(response, code=70204)

    async def test_delete_soft_deletes_with_i18n(self) -> None:
        """删除连带软删多语言附表（`sys_notice_i18n` 同步不可见）。"""
        row = await seed_notice(self.session, title=self.ns.code("del"))
        await seed_notice_i18n(self.session, mid=int(row.id), locale=_LOCALE, title=self.ns.code("del"))
        await self.session.commit()

        response = await self.http.delete(f"{_BASE}/{int(row.id)}", headers=self.headers())
        await self.session.commit()
        await self.session.refresh(row)

        assert response.json()["data"] == {"deleted": True}
        assert row.deleted_at is not None

    async def test_delete_missing_returns_70201(self) -> None:
        """删除不存在的公告按 70201。"""
        response = await self.http.delete(f"{_BASE}/{self.uid + 500_000}", headers=self.headers())

        self.assert_error(response, code=70201)


class TestDetailAndReceipt(_NoticeCase):
    """详情与已读回执。"""

    async def test_detail_localizes_title(self) -> None:
        """详情按请求语言取附表标题（缺该语言回落主表快照）。"""
        code = self.ns.code("detail")
        row = await seed_notice(self.session, title=code)
        await seed_notice_i18n(self.session, mid=int(row.id), locale="en-US", title=f"{code} en")
        await self.session.commit()

        response = await self.http.get(f"{_BASE}/{int(row.id)}", params={"locale": "en-US"}, headers=self.headers())

        assert response.json()["data"]["title"] == f"{code} en"

    async def test_detail_missing_returns_70201(self) -> None:
        """不存在的公告按 70201（普通用户与管理态同码）。"""
        response = await self.http.get(f"{_BASE}/{self.uid + 600_000}", headers=self.headers())

        self.assert_error(response, code=70201)

    async def test_read_receipt_is_idempotent(self) -> None:
        """重复阅读回首次时间（回执幂等）。"""
        row = await seed_notice(self.session, title=self.ns.code("read"))
        await self.session.commit()

        first = await self.http.post(f"{_BASE}/{int(row.id)}/read", headers=self.headers())
        second = await self.http.post(f"{_BASE}/{int(row.id)}/read", headers=self.headers())

        assert first.json()["data"]["read_at"] == second.json()["data"]["read_at"]

    async def test_read_rejects_invisible_notice(self) -> None:
        """草稿不可写已读回执（70202）。"""
        row = await seed_notice(self.session, title=self.ns.code("read-draft"), status="draft")
        await self.session.commit()

        response = await self.http.post(f"{_BASE}/{int(row.id)}/read", headers=self.headers())

        self.assert_error(response, code=70202)


class TestReadStatsEndpoint(_NoticeCase):
    """已读统计端点（直调 + 注入应读人数读取器，避免真外呼平台）。"""

    async def test_stats_success(self) -> None:
        """应读 / 已读 / 未读三项按回执去重计算。"""
        row = await seed_notice(self.session, title=self.ns.code("stats"))
        self.session.add(SysNoticeRead(notice_id=int(row.id), user_id=self.uid, read_at=utc_now()))
        await self.session.commit()

        response = await notice_api.get_notice_read_stats(  # pyright: ignore[reportArgumentType]
            self.uow, LocalOptionSetRegistry(), _StubAudience(5), int(row.id)
        )

        data = response.data
        assert (data.audience_count, data.read_count, data.unread_count) == (5, 1, 4)

    async def test_stats_unavailable_maps_to_70206(self) -> None:
        """平台用户出口不可达按 70206（不返回猜测值）。"""
        row = await seed_notice(self.session, title=self.ns.code("stats-bad"))
        await self.session.commit()

        with pytest.raises(NoticeAudienceUnavailableError):
            await notice_api.get_notice_read_stats(  # pyright: ignore[reportArgumentType]
                self.uow, LocalOptionSetRegistry(), _StubAudience(error=True), int(row.id)
            )


class _StubAudience:
    """应读人数读取器替身（业务端口）。"""

    def __init__(self, count: int = 0, *, error: bool = False) -> None:
        """初始化。

        Args:
            count: 要回的应读人数。
            error: 是否抛不可用。
        """
        self.count = count
        self.error = error

    async def count_enabled(self) -> int:
        """回应读人数或抛不可用。

        Returns:
            int: 应读人数。

        Raises:
            NoticeAudienceUnavailableError: 构造时配置为不可用。
        """
        if self.error:
            raise NoticeAudienceUnavailableError("应读人数读取失败：用户服务不可用")
        return self.count


class TestInternalExpire(_NoticeCase):
    """内部过期扫描（平台服务身份）。"""

    async def test_expires_due_notices(self) -> None:
        """到期公告被置为已下线（全局扫描：只断言自己那一条被处理）。"""
        row = await seed_notice(
            self.session,
            title=self.ns.code("exp"),
            publish_at=utc_now() - timedelta(days=2),
            expire_at=utc_now() - timedelta(hours=1),
        )
        await self.session.commit()

        async with service_http("notification", "platform") as client:
            response = await client.post(_INTERNAL_EXPIRE, json={"limit": 200})
        await self.session.commit()
        await self.session.refresh(row)

        assert response.status_code == 200
        assert response.json()["data"]["expired"] >= 1
        assert row.status == "offline"

    async def test_user_token_rejected(self) -> None:
        """用户票据调内部过期端点一律拒（`require_service("platform")`）。"""
        response = await self.http.post(_INTERNAL_EXPIRE, json={"limit": 10}, headers=self.headers())

        assert response.status_code in (401, 403)


class TestAudienceReader(ServiceUnitCase):
    """应读人数读取器（平台用户只读出口的业务端口）。"""

    async def test_rejects_empty_body(self) -> None:
        """响应不是 JSON 对象按 70206。"""
        from tests_support.notification import StubServiceClient

        reader = NoticeAudienceReader(StubServiceClient(payload=None))  # pyright: ignore[reportArgumentType]

        with pytest.raises(NoticeAudienceUnavailableError):
            await reader.count_enabled()

    async def test_rejects_non_zero_code(self) -> None:
        """信封业务码非 0 按 70206。"""
        from tests_support.notification import StubServiceClient

        reader = NoticeAudienceReader(  # pyright: ignore[reportArgumentType]
            StubServiceClient(payload={"code": 30001, "message": "缺权限"})
        )

        with pytest.raises(NoticeAudienceUnavailableError):
            await reader.count_enabled()


class TestLocaleAndAudienceWiring(_NoticeCase):
    """路由共用件：语言解析三级链与应读人数读取器构造（直调）。"""

    def test_resolve_locale_accept_language(self) -> None:
        """无显式语言时取请求头主语言；请求头只有分隔符则回默认语言。"""
        from bms_core.i18n.base import get_default_locale

        assert notice_api._resolve_locale(None, "en-US,en;q=0.9") == "en-US"  # pyright: ignore[reportPrivateUsage]
        assert notice_api._resolve_locale("", " , ") == get_default_locale()  # pyright: ignore[reportPrivateUsage]
        assert notice_api._resolve_locale(None, "") == get_default_locale()  # pyright: ignore[reportPrivateUsage]

    def test_audience_reader_dependency_builds_reader(self) -> None:
        """应读人数依赖按传入客户端构造读取器。"""
        from tests_support.notification import StubServiceClient

        reader = notice_api.get_notice_audience_reader(StubServiceClient())  # pyright: ignore[reportArgumentType]

        assert isinstance(reader, NoticeAudienceReader)

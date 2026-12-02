"""语言包端点（Kiwi 3226）：运行时下发、维护列表、批量保存（三段差异）、缓存主动失效。

语言包在**租户库**（`sys_i18n_message`），种子已播 584 行；`[translator]=db`、`[locale_registry]=sql`、
`[i18n_cache_region]=memory` 都是真实实现。故下发断言看「默认语言打底 + 请求语言覆盖」的真实合并结果，
自造文案用命名空间派生的 key 隔离。
"""

from __future__ import annotations

import httpx
import pytest

from tests_support.cases import PlatformTenantSessionCase

pytestmark = pytest.mark.kiwi_id(3226)

_MESSAGE_API = "/api/v1/i18n/messages"
_MANAGE_API = "/api/v1/i18n/messages/manage"
_INVALIDATE_API = "/api/v1/i18n/cache/invalidate"
_DEFAULT_LOCALE = "zh-CN"


class TestMessagesPayloadApi(PlatformTenantSessionCase):
    """运行时下发（登录即可）。"""

    async def test_payload_contains_own_message(self) -> None:
        """显式语言：返回该语言文案，自造 key 能取到；不触发回退。"""
        msg_key = f"{self.slug('api-msg')}.page.title"
        await self.create_message(msg_key=msg_key, locale=_DEFAULT_LOCALE, value="我的标题")
        # 语言包按下发走缓存：造数绕过服务写路径，须先主动失效才能读到新行
        await self.http.put(_INVALIDATE_API)

        response = await self.http.get(_MESSAGE_API, params={"locale": _DEFAULT_LOCALE})
        data = response.json()["data"]

        assert data["locale"] == _DEFAULT_LOCALE
        assert data["fallback"] is False
        assert data["messages"][msg_key] == "我的标题"
        assert isinstance(data["version"], int)

    async def test_payload_resolves_accept_language(self) -> None:
        """未显式指定时按 `Accept-Language` 解析（en-US 已启用）。"""
        response = await self.http.get(_MESSAGE_API, headers={"Accept-Language": "en-US"})

        assert response.json()["data"]["locale"] == "en-US"

    async def test_payload_falls_back_for_unknown_locale(self) -> None:
        """未登记语言回退默认语言并标记 `fallback`。"""
        response = await self.http.get(_MESSAGE_API, params={"locale": self.locale_code("api-unknown")})
        data = response.json()["data"]

        assert data["locale"] == _DEFAULT_LOCALE
        assert data["fallback"] is True


class TestMessagesManageApi(PlatformTenantSessionCase):
    """维护列表（需要 i18n:query）。"""

    async def test_list_filters_by_module_and_locale(self) -> None:
        """按模块前缀与语言筛选，收敛到自造行。"""
        module = self.slug("api-list")
        await self.create_message(msg_key=f"{module}.page.title", locale=_DEFAULT_LOCALE, value="标题")

        response = await self.http.get(
            _MANAGE_API, params={"page": 1, "size": 10, "module": module, "locale": _DEFAULT_LOCALE}
        )
        items = response.json()["data"]["list"]

        assert [item["msg_key"] for item in items] == [f"{module}.page.title"]
        assert items[0]["module"] == module

    async def test_list_missing_only(self) -> None:
        """只看缺失：空白文案算缺失。"""
        module = self.slug("api-missing")
        await self.create_message(msg_key=f"{module}.page.blank", value="")

        response = await self.http.get(
            _MANAGE_API, params={"page": 1, "size": 50, "module": module, "missing_only": "true"}
        )

        assert [item["msg_key"] for item in response.json()["data"]["list"]] == [f"{module}.page.blank"]


class TestMessagesSaveApi(PlatformTenantSessionCase):
    """批量保存（差异三段 + 行级乐观锁）。"""

    async def test_save_adds_creates_and_upserts(self) -> None:
        """`adds` 首次新建；同 `(key, locale)` 再提交转更新（幂等 upsert）。"""
        msg_key = f"{self.slug('api-save')}.page.title"

        created = await self.http.put(
            _MESSAGE_API, json={"adds": [{"msg_key": msg_key, "locale": _DEFAULT_LOCALE, "value": "第一版"}]}
        )
        updated = await self.http.put(
            _MESSAGE_API, json={"adds": [{"msg_key": msg_key, "locale": _DEFAULT_LOCALE, "value": "第二版"}]}
        )
        listing = await self.http.get(_MANAGE_API, params={"page": 1, "size": 10, "keyword": msg_key})

        assert created.json()["data"]["created"] == 1
        assert updated.json()["data"]["updated"] == 1
        assert listing.json()["data"]["list"][0]["value"] == "第二版"

    async def test_save_updates_requires_version(self) -> None:
        """`updates` 版本不匹配（10004）。"""
        msg_key = f"{self.slug('api-upd')}.page.title"
        message = await self.create_message(msg_key=msg_key, value="旧")

        response = await self.http.put(
            _MESSAGE_API,
            json={"updates": [{"id": str(message.id), "value": "新", "version": int(message.version) + 5}]},
        )

        assert response.json()["code"] == 10004

    async def test_save_deletes_rejects_platform_default(self) -> None:
        """平台默认文案不可删除（44008）：种子行 `is_overridden=false`。"""
        listing = await self.http.get(_MANAGE_API, params={"page": 1, "size": 20, "module": "common"})
        seed_row = next(
            (item for item in listing.json()["data"]["list"] if item["is_overridden"] is False),
            None,
        )

        assert seed_row is not None
        response = await self.http.put(_MESSAGE_API, json={"deletes": [seed_row["id"]]})

        assert response.json()["code"] == 44008

    async def test_save_deletes_own_row(self) -> None:
        """租户自建行可删（软删）。"""
        msg_key = f"{self.slug('api-del')}.page.title"
        message = await self.create_message(msg_key=msg_key, value="待删")

        response = await self.http.put(_MESSAGE_API, json={"deletes": [str(message.id)]})
        listing = await self.http.get(_MANAGE_API, params={"page": 1, "size": 10, "keyword": msg_key})

        assert response.json()["data"]["deleted"] == 1
        assert not listing.json()["data"]["list"]

    async def test_save_rejects_bad_key(self) -> None:
        """文案 key 形态非法（44003）。"""
        response = await self.http.put(
            _MESSAGE_API, json={"adds": [{"msg_key": "NotAKey", "locale": _DEFAULT_LOCALE, "value": "x"}]}
        )

        assert response.json()["code"] == 44003

    async def test_save_rejects_unknown_locale(self) -> None:
        """语言未登记（44003）。"""
        response = await self.http.put(
            _MESSAGE_API,
            json={
                "adds": [
                    {
                        "msg_key": f"{self.slug('api-noloc')}.page.title",
                        "locale": self.locale_code("api-noloc"),
                        "value": "x",
                    }
                ]
            },
        )

        assert response.json()["code"] == 44003


class TestMessagesCacheApi(PlatformTenantSessionCase):
    """缓存主动失效（需要 i18n:manage）。"""

    async def test_invalidate_returns_version_and_flag(self) -> None:
        """失效返回版本号与降级标记（缓存域可用时版本≥0）。"""
        response = await self.http.put(_INVALIDATE_API)
        data = response.json()["data"]

        assert isinstance(data["version"], int)
        assert isinstance(data["degraded"], bool)

    async def test_requires_login(self) -> None:
        """未登录读取语言包被拒（401）。"""
        transport = httpx.ASGITransport(app=self.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get(_MESSAGE_API)

        assert response.status_code == 401

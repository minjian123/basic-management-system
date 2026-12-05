"""语言清单端点（Kiwi 3225）：分页与启用清单与增改删、默认语言与最后一条启用保护。

语言清单在**租户库**（`sys_i18n_locale`），种子已播 `zh-CN`（默认）与 `en-US`。故：
- 新增 / 改名 / 删除都只碰**自己造的语言**（标识用命名空间派生的 IETF 私有码）；
- 「默认语言不可停用 / 不可删除 / 不可取消标记」三个拒绝分支操作种子行 `zh-CN`，**校验在写之前就抛**，无副作用；
- 「新增时设为默认」会清掉所有人的默认标记（`clear_default`），故端点层不测该分支（服务层用仓储替身覆盖）。
"""

from __future__ import annotations

import httpx
import pytest

from tests_support.cases import PlatformTenantSessionCase

pytestmark = pytest.mark.kiwi_id(3225)

_LOCALE_API = "/api/v1/i18n/locales"
_DEFAULT_LOCALE = "zh-CN"


class TestLocaleListApi(PlatformTenantSessionCase):
    """分页与启用清单。"""

    async def test_list_filters_by_keyword(self) -> None:
        """关键字收敛到自己那行。"""
        locale = await self.create_locale(suffix="api-list")

        response = await self.http.get(_LOCALE_API, params={"page": 1, "size": 10, "keyword": locale.code})
        data = response.json()["data"]

        assert [item["code"] for item in data["list"]] == [locale.code]
        assert data["total"] == 1

    async def test_list_includes_trash_rows(self) -> None:
        """回收站视图能看到软删行。"""
        locale = await self.create_locale(suffix="api-trash")
        await self.http.delete(f"{_LOCALE_API}/{locale.code}")
        params = {"page": 1, "size": 10, "keyword": locale.code}

        visible = await self.http.get(_LOCALE_API, params=params)
        with_deleted = await self.http.get(_LOCALE_API, params={**params, "include_deleted": "true"})

        assert not visible.json()["data"]["list"]
        assert [item["deleted_at"] is not None for item in with_deleted.json()["data"]["list"]] == [True]

    async def test_enabled_list_contains_new_locale(self) -> None:
        """启用清单（登录即可读）：新增语言下一次请求即可见，且带排序与默认标记。

        **必须走写端点造数**（不能直插库）：启用清单走能力域缓存，服务的写路径才会失效
        「清单 + 语言包」缓存并刷新快照；直插库时缓存里没有这行，并行档下是否可见取决于
        同进程里谁先读过一次清单（2026-12-05 CI 实测：缓存已被他人预热 → 新行不可见）。
        """
        code = self.locale_code("api-enabled")
        created = await self.http.post(_LOCALE_API, json={"code": code, "name": "启用清单", "sort": 99})
        assert created.status_code == 200

        response = await self.http.get(f"{_LOCALE_API}/enabled")
        items = response.json()["data"]["items"]

        row = next(item for item in items if item["code"] == code)
        assert row["is_default"] is False
        assert row["sort"] == 99
        assert [item["sort"] for item in items] == sorted(item["sort"] for item in items)


class TestLocaleWriteApi(PlatformTenantSessionCase):
    """新增 / 修改 / 删除（含三类保护分支）。"""

    async def test_create_and_duplicate(self) -> None:
        """新增成功回带条目；同标识（大小写不计）再建 44001。"""
        code = self.locale_code("api-new")

        created = await self.http.post(_LOCALE_API, json={"code": code, "name": "新语言"})
        duplicate = await self.http.post(_LOCALE_API, json={"code": code.upper(), "name": "重复"})

        data = created.json()["data"]
        assert data["code"] == code
        assert data["is_overridden"] is True
        assert duplicate.json()["code"] == 44001

    async def test_create_rejects_bad_code_and_status(self) -> None:
        """标识非法 44003；状态非法 44003。"""
        bad_code = await self.http.post(_LOCALE_API, json={"code": "1", "name": "非法"})
        bad_status = await self.http.post(
            _LOCALE_API, json={"code": self.locale_code("api-bad"), "name": "x", "status": "frozen"}
        )

        assert bad_code.json()["code"] in (10001, 44003)
        assert bad_status.json()["code"] == 44003

    async def test_create_rejects_disabled_default(self) -> None:
        """默认语言必须为启用状态（44003）。"""
        response = await self.http.post(
            _LOCALE_API,
            json={"code": self.locale_code("api-def-off"), "name": "x", "status": "disabled", "is_default": True},
        )

        assert response.json()["code"] == 44003

    async def test_update_renames(self) -> None:
        """改名与排序：只改传入字段，版本 +1。"""
        locale = await self.create_locale(suffix="api-upd")

        response = await self.http.put(
            f"{_LOCALE_API}/{locale.code}", json={"name": "改后名", "sort": 5, "version": int(locale.version)}
        )

        data = response.json()["data"]
        assert data["name"] == "改后名"
        assert data["sort"] == 5
        assert data["version"] == int(locale.version) + 1

    async def test_update_conflict_and_missing(self) -> None:
        """版本不匹配 10004；语言不存在 44007。"""
        locale = await self.create_locale(suffix="api-stale")

        stale = await self.http.put(
            f"{_LOCALE_API}/{locale.code}", json={"name": "并发", "version": int(locale.version) + 3}
        )
        missing = await self.http.put(
            f"{_LOCALE_API}/{self.locale_code('api-absent')}", json={"name": "无", "version": 1}
        )

        assert stale.json()["code"] == 10004
        assert missing.json()["code"] == 44007, missing.text

    async def test_update_protects_default_locale(self) -> None:
        """默认语言不可停用 44005；默认标记不可取消 44006。"""
        detail = await self.http.get(_LOCALE_API, params={"page": 1, "size": 10, "keyword": _DEFAULT_LOCALE})
        row = detail.json()["data"]["list"][0]
        version = row["version"]

        disabled = await self.http.put(
            f"{_LOCALE_API}/{_DEFAULT_LOCALE}", json={"status": "disabled", "version": version}
        )
        unset = await self.http.put(f"{_LOCALE_API}/{_DEFAULT_LOCALE}", json={"is_default": False, "version": version})

        assert disabled.json()["code"] == 44005
        assert unset.json()["code"] == 44006

    async def test_delete_protects_default_locale(self) -> None:
        """默认语言不可删除（44005）。"""
        response = await self.http.delete(f"{_LOCALE_API}/{_DEFAULT_LOCALE}")

        assert response.json()["code"] == 44005

    async def test_delete_blocked_by_messages(self) -> None:
        """仍有语言包数据的语言只能停用（44002）。"""
        locale = await self.create_locale(suffix="api-hasmsg")
        await self.create_message(msg_key=f"{self.slug('api-loc')}.page.title", locale=locale.code)

        response = await self.http.delete(f"{_LOCALE_API}/{locale.code}")

        assert response.json()["code"] == 44002

    async def test_delete_success(self) -> None:
        """无文案、非默认、且不是唯一启用语言时可删。"""
        locale = await self.create_locale(suffix="api-del")

        response = await self.http.delete(f"{_LOCALE_API}/{locale.code}")

        assert response.json()["data"]["deleted"] is True
        assert (await self.http.get(f"{_LOCALE_API}/enabled")).json()["data"]["items"]

    async def test_delete_missing(self) -> None:
        """语言不存在（44007）。"""
        response = await self.http.delete(f"{_LOCALE_API}/{self.locale_code('api-absent')}")

        assert response.json()["code"] == 44007

    async def test_requires_login(self) -> None:
        """未登录访问清单被拒（401）。"""
        transport = httpx.ASGITransport(app=self.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get(_LOCALE_API)

        assert response.status_code == 401

"""用户扩展信息端点（Kiwi 2596）：读列表 / 新增 / 更新 / 冲突 / 不存在 / 参数校验 / 保序。

基类体系（《测试规范》14.4）：继承 `PlatformCase` —— 应用、租户库、系统管理员身份、命名空间
全部由基类持有；本文件只写业务意图与断言，没有任何装配 / 库 / 身份 / 参数夹具。
"""

from __future__ import annotations

import pytest

from tests_support.cases import PlatformCase

pytestmark = pytest.mark.kiwi_id(2596)

_API = "/api/v1/user-extensions"


class TestUserExtension(PlatformCase):
    """用户扩展 CRUD 与校验（同一用户下的完整生命周期）。"""

    async def test_flow(self) -> None:
        """读列表（空 → 有）→ 新增 → 更新 → 冲突 / 缺失 / 参数校验各分支。"""
        user_id = self.user_id()

        empty = await self.http.get(_API, params={"user_id": user_id})
        assert empty.status_code == 200
        assert empty.json()["code"] == 0
        assert empty.json()["data"]["items"] == []

        created = await self.http.post(_API, json={"user_id": user_id, "label": "vip", "remark": "重要客户"})
        assert created.json()["code"] == 0
        created_item = created.json()["data"]
        # 契约统一口径：整型字段（含雪花 ID）在 JSON 中以字符串输出，避免前端精度丢失
        assert created_item["user_id"] == str(user_id)
        assert created_item["label"] == "vip"
        assert created_item["remark"] == "重要客户"
        assert created_item["created_at"] != ""
        extension_id = created_item["id"]

        listed = await self.http.get(_API, params={"user_id": user_id})
        assert [item["label"] for item in listed.json()["data"]["items"]] == ["vip"]

        # 隔离：另一个用户（仍在同一命名空间内）看不到本行
        other_user = await self.http.get(_API, params={"user_id": user_id + 1})
        assert other_user.json()["data"]["items"] == []

        conflict = await self.http.post(_API, json={"user_id": user_id, "label": "vip"})
        assert conflict.json()["code"] == 10003

        updated = await self.http.put(f"{_API}/{extension_id}", json={"label": "svip", "remark": None})
        assert updated.json()["code"] == 0
        assert updated.json()["data"]["label"] == "svip"
        assert updated.json()["data"]["remark"] is None

        missing = await self.http.put(f"{_API}/{user_id + 9}", json={"label": "x"})
        assert missing.status_code == 404
        assert missing.json()["code"] == 10002

        assert (await self.http.get(_API, params={"user_id": 0})).json()["code"] == 10001
        assert (await self.http.get(_API)).json()["code"] == 10001
        assert (await self.http.post(_API, json={"user_id": user_id, "label": ""})).json()["code"] == 10001

    async def test_update_label_conflict(self) -> None:
        """更新标签撞上同用户既有行即拒绝；标签不变的保存不做同键探测；列表按主键升序。"""
        user_id = self.user_id()

        first = await self.http.post(_API, json={"user_id": user_id, "label": "vip"})
        second = await self.http.post(_API, json={"user_id": user_id, "label": "inner"})
        first_id = first.json()["data"]["id"]
        second_id = second.json()["data"]["id"]

        clash = await self.http.put(f"{_API}/{second_id}", json={"label": "vip"})
        assert clash.json()["code"] == 10003

        kept = await self.http.put(f"{_API}/{second_id}", json={"label": "inner", "remark": "备注"})
        assert kept.json()["code"] == 0
        assert kept.json()["data"]["label"] == "inner"
        assert kept.json()["data"]["remark"] == "备注"

        ordered = await self.http.get(_API, params={"user_id": user_id})
        assert [item["id"] for item in ordered.json()["data"]["items"]] == [first_id, second_id]

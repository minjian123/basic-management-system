"""偏好仓储真库读写（Kiwi 2978）。

为什么钉住：`sys_user_preference` 是偏好唯一事实源，仓储层四条语义错了就丢配置或读错配置：
① 读只取活行（软删的行不得再被读到）；
② 批量取只返回已存在且 JSON 可解析的键（坏行跳过而不是整体失败）；
③ 键数统计只算活行（上限判定依据）；
④ upsert 复用既有行、reset 走软删除——不物理删行（审计与恢复需要）。

隔离口径：`user_id` 与偏好键都带用例命名空间 / 一次性后缀，只读改本用例自造的行。
"""

# pyright: reportPrivateUsage=false, reportArgumentType=false, reportUnknownArgumentType=false
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

from uuid import uuid4

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.models.platform.user import SysUserPreference
from bms_core.preference.repository import PreferenceRepository
from bms_core.testing.case import DbCase

pytestmark = pytest.mark.kiwi_id(2978)


class _PreferenceRepositoryCase(DbCase):
    """公共前置：共享平台库会话 + 本用例专属用户与键前缀。"""

    db_kind = "platform"

    async def setup_layer(self) -> None:
        """生成隔离标识并构造仓储。"""
        await super().setup_layer()
        self.user_id = int(uuid4().int % 1_000_000_000) + 7_000_000_000
        self.repo = PreferenceRepository(self.db)

    def key(self, name: str) -> str:
        """生成允许域内的唯一偏好键（小写字母 / 数字 / 下划线）。

        Args:
            name: 语义后缀（小写字母 / 数字 / 下划线）。

        Returns:
            str: 形如 `ui.w0ab12cd34_{name}{后缀}` 的键。
        """
        return f"ui.{self.ns.prefix}_{name}{uuid4().hex[:6]}"

    async def insert_raw(self, key: str, value: str) -> SysUserPreference:
        """直接插入一行原始偏好（用于造坏 JSON 行）。

        Args:
            key: 偏好键。
            value: 原始值字符串。

        Returns:
            SysUserPreference: 已 flush 的行。
        """
        row = SysUserPreference(user_id=self.user_id, pref_key=key, pref_value=value)
        self.db.add(row)
        await self.db.flush()
        return row


class TestGetValue(_PreferenceRepositoryCase):
    """按用户与键取活行。"""

    async def test_missing_key_returns_none(self) -> None:
        """未写入的键返回 None。"""
        assert await self.repo.get_value(self.user_id, self.key("missing")) is None

    async def test_written_key_is_returned(self) -> None:
        """写入后可按用户与键读到同一行。"""
        key = self.key("theme")
        await self.repo.upsert(self.user_id, key, '{"mode":"dark"}')

        row = await self.repo.get_value(self.user_id, key)

        assert row is not None
        assert row.pref_value == '{"mode":"dark"}'

    async def test_soft_deleted_row_is_not_returned(self) -> None:
        """软删的行不再被读到（读路径统一过滤）。"""
        key = self.key("deleted")
        await self.repo.upsert(self.user_id, key, '"v1"')
        assert await self.repo.reset(self.user_id, key) is True

        assert await self.repo.get_value(self.user_id, key) is None


class TestUpsert(_PreferenceRepositoryCase):
    """写入与覆盖。"""

    async def test_upsert_creates_row(self) -> None:
        """首次写入新增一行。"""
        key = self.key("new")

        row = await self.repo.upsert(self.user_id, key, '{"v":1}')

        assert row.pref_key == key
        assert row.pref_value == '{"v":1}'

    async def test_upsert_reuses_existing_row(self) -> None:
        """同键再写覆盖值而不是插入新行（键数不增）。"""
        key = self.key("overwrite")
        first = await self.repo.upsert(self.user_id, key, '"v1"')
        before = await self.repo.count_for_user(self.user_id)

        second = await self.repo.upsert(self.user_id, key, '"v2"')

        assert second.id == first.id
        assert second.pref_value == '"v2"'
        assert await self.repo.count_for_user(self.user_id) == before


class TestGetMany(_PreferenceRepositoryCase):
    """批量取。"""

    async def test_empty_keys_returns_empty_dict(self) -> None:
        """空键清单直接返回空结果（不查库）。"""
        result = await self.repo.get_many(self.user_id, ConcurrentStableList())

        assert not result

    async def test_only_existing_and_parsable_keys_are_returned(self) -> None:
        """只返已存在且 JSON 可解析的键（坏行跳过）。"""
        good = self.key("good")
        bad = self.key("bad")
        await self.repo.upsert(self.user_id, good, '{"ok":true}')
        await self.insert_raw(bad, "{bad json")

        result = await self.repo.get_many(
            self.user_id,
            ConcurrentStableList((good, bad, self.key("missing"))),
        )

        assert dict(result) == {good: {"ok": True}}


class TestCountForUser(_PreferenceRepositoryCase):
    """键数统计。"""

    async def test_counts_only_live_rows(self) -> None:
        """软删行不计入键数（上限判定只算活行）。"""
        keep = self.key("keep")
        drop = self.key("drop")
        await self.repo.upsert(self.user_id, keep, '"a"')
        await self.repo.upsert(self.user_id, drop, '"b"')
        before = await self.repo.count_for_user(self.user_id)
        await self.repo.reset(self.user_id, drop)

        assert await self.repo.count_for_user(self.user_id) == before - 1


class TestReset(_PreferenceRepositoryCase):
    """重置（软删除）。"""

    async def test_reset_removes_existing_key(self) -> None:
        """命中既有键：返回 True 且该键不再可读。"""
        key = self.key("reset")
        await self.repo.upsert(self.user_id, key, '"x"')

        assert await self.repo.reset(self.user_id, key) is True
        assert await self.repo.get_value(self.user_id, key) is None

    async def test_reset_missing_key_returns_false(self) -> None:
        """未命中：返回 False（不造行）。"""
        assert await self.repo.reset(self.user_id, self.key("absent")) is False

"""偏好 SQL 存储真库读写（Kiwi 2979）。

为什么钉住：`SqlPreferenceStore` 是平台服务侧的真实偏好实现，五个分支错了会丢配置或越权写：
① 无用户上下文（后台任务）读回落默认、写直接拒绝（写入接口必有登录态）；
② 读路径解析失败回落默认并告警（坏行不得让整个读接口 500）；
③ 写路径先校验键与值，再按「键数上限」拦新增（覆盖既有键不占额度）；
④ 重置走仓储软删除，返回是否命中。

隔离口径：共享平台库真会话经既有引擎路由（`ExistingEngineRouter`，不自建引擎、不换会话工厂），
`user_id` 与偏好键按本用例命名空间一次性派生，只读改自己造的行。
"""

# pyright: reportPrivateUsage=false, reportArgumentType=false, reportUnknownArgumentType=false
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

from uuid import uuid4

import pytest

from bms_core.core.context import reset_current_user_id, set_current_user_id
from bms_core.core.exceptions import PreferenceKeyInvalidError, PreferenceKeyLimitError
from bms_core.models.platform.user import SysUserPreference
from bms_core.preference import sql as preference_sql
from bms_core.preference.repository import PreferenceRepository
from bms_core.preference.sql import SqlPreferenceStore
from bms_core.testing.case import DbCase
from tests_support.db_key_router import ExistingEngineRouter

pytestmark = pytest.mark.kiwi_id(2979)


class _SqlPreferenceCase(DbCase):
    """公共前置：共享平台库真会话路由 + 当前用户上下文 + 隔离标识。"""

    db_kind = "platform"

    async def setup_layer(self) -> None:
        """建路由与存储，并注入当前用户上下文。"""
        await super().setup_layer()
        self.router = ExistingEngineRouter(self.db.bind)
        self.store = SqlPreferenceStore(engines=self.router)
        self.user_id = int(uuid4().int % 1_000_000_000) + 7_000_000_000
        self._user_token = set_current_user_id(self.user_id)

    async def cleanup_layer(self) -> None:
        """复位用户上下文（进程级 ContextVar）。"""
        reset_current_user_id(self._user_token)
        await super().cleanup_layer()

    def key(self, name: str) -> str:
        """生成允许域内的唯一偏好键。

        Args:
            name: 语义后缀（小写字母 / 数字 / 下划线）。

        Returns:
            str: 形如 `ui.w0ab12cd34_{name}{后缀}` 的键。
        """
        return f"ui.{self.ns.prefix}_{name}{uuid4().hex[:6]}"

    async def insert_raw(self, key: str, value: str) -> None:
        """直接插入一行原始偏好并提交（造坏 JSON 行）。

        存储实现用的是**另一个会话**（`session_scope` 自建），未提交的行它读不到，故这里显式提交。

        Args:
            key: 偏好键。
            value: 原始值字符串。
        """
        self.db.add(SysUserPreference(user_id=self.user_id, pref_key=key, pref_value=value))
        await self.db.commit()


class TestGet(_SqlPreferenceCase):
    """读取路径。"""

    async def test_missing_key_returns_default(self) -> None:
        """未设置的键回落调用方默认值。"""
        assert await self.store.get(self.key("missing"), default="light") == "light"

    async def test_written_value_is_returned(self) -> None:
        """写入后可读回同一值。"""
        key = self.key("theme")
        await self.store.set(key, {"mode": "深色"})

        assert await self.store.get(key) == {"mode": "深色"}

    async def test_without_user_context_returns_default(self) -> None:
        """无用户上下文（后台任务）：回落默认值，不查库。"""
        token = set_current_user_id(None)
        try:
            assert await self.store.get(self.key("theme"), default="system") == "system"
        finally:
            reset_current_user_id(token)

    async def test_bad_json_row_returns_default(self) -> None:
        """坏 JSON 行回落默认值并告警（读接口不 500）。"""
        key = self.key("broken")
        await self.insert_raw(key, "{bad json")

        assert await self.store.get(key, default="fallback") == "fallback"


class TestSet(_SqlPreferenceCase):
    """写入路径。"""

    async def test_set_then_overwrite(self) -> None:
        """同键再写覆盖旧值。"""
        key = self.key("overwrite")
        await self.store.set(key, "v1")
        await self.store.set(key, "v2")

        assert await self.store.get(key) == "v2"

    async def test_invalid_key_is_rejected_before_write(self) -> None:
        """键不在允许范围：30021。"""
        with pytest.raises(PreferenceKeyInvalidError) as exc:
            await self.store.set("unknown.key", 1)

        assert exc.value.http_status == 400

    async def test_without_user_context_is_rejected(self) -> None:
        """无用户上下文写入属编码错误：直接拒绝。"""
        token = set_current_user_id(None)
        try:
            with pytest.raises(RuntimeError):
                await self.store.set(self.key("noctx"), 1)
        finally:
            reset_current_user_id(token)

    async def test_new_key_over_limit_is_rejected(self) -> None:
        """键数达上限时新增被拒绝（30023 / 409）。"""
        existing = self.key("existing")
        await self.store.set(existing, 1)
        self.monkeypatch.setattr(preference_sql, "PREF_MAX_KEYS", 1)

        with pytest.raises(PreferenceKeyLimitError) as exc:
            await self.store.set(self.key("new"), 2)

        assert exc.value.http_status == 409

    async def test_overwriting_existing_key_bypasses_limit(self) -> None:
        """覆盖既有键不占新额度（上限只拦新增）。"""
        key = self.key("same")
        await self.store.set(key, 1)
        self.monkeypatch.setattr(preference_sql, "PREF_MAX_KEYS", 1)

        await self.store.set(key, 2)

        assert await self.store.get(key) == 2


class TestReset(_SqlPreferenceCase):
    """重置路径。"""

    async def test_reset_existing_key(self) -> None:
        """命中既有键：返回 True 且读回默认值。"""
        key = self.key("reset")
        await self.store.set(key, "v1")

        assert await self.store.reset(key) is True
        assert await self.store.get(key, default="default") == "default"

    async def test_reset_missing_key_returns_false(self) -> None:
        """未命中：返回 False。"""
        assert await self.store.reset(self.key("absent")) is False

    async def test_reset_soft_deletes_row(self) -> None:
        """重置走软删除（行仍在，但读路径不再命中）。"""
        key = self.key("soft")
        await self.store.set(key, "v1")

        await self.store.reset(key)

        row = await PreferenceRepository(self.db).get_value(self.user_id, key)
        assert row is None

"""系统参数写服务与失效入口（Kiwi 2765）：先写库后失效、覆盖标记、乐观锁冲突与版本递增。

为什么钉住：参数写入只有一条通路——写库 → `DEL` 参数键 → `INCR` 版本键，顺序不可反。
顺序反过来时并发读会把旧值按新版本号写回缓存，成为「污染的有效载荷」，此后所有实例都读错，
且版本号一致所以永远不自愈。删除走软删（恢复平台默认）而不物理删，是「重置」语义的前提。
"""
# pyright: reportArgumentType=false, reportAssignmentType=false, reportAttributeAccessIssue=false, reportCallIssue=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

from typing import Any, cast

import pytest
from sqlalchemy import select
from sqlalchemy.orm.exc import StaleDataError

from bms_core.config.cache import MemoryConfigCacheRegion
from bms_core.config.models import SysConfig
from bms_core.config.service import ConfigService, invalidate_config
from bms_core.core.config import Settings
from bms_core.core.exceptions import ConcurrentConflictError
from bms_core.db.engine import EngineFactory
from bms_core.db.registry import EngineRegistry
from bms_core.testing.case import DbCase

pytestmark = pytest.mark.kiwi_id(2765)


def _settings() -> Settings:
    """构造指向测试租户库的配置（真引擎、真会话；地址取测试基座提供者）。

    Returns:
        Settings: 应用配置。
    """
    from bms_core.testing.case import _providers  # pyright: ignore[reportPrivateUsage]

    url = _providers().db_url("tenant")
    return Settings.model_validate(
        {
            "database": {
                "platform": {"url": url, "url_template": ""},
                "tenants": {"url": url, "url_template": ""},
                "archive": {"url": url},
            }
        }
    )


class _StaleCommit:
    """提交时抛乐观锁冲突的会话（只覆盖错误转换分支，不做数据库操作）。"""

    async def commit(self) -> None:
        """恒抛乐观锁冲突。

        Raises:
            StaleDataError: 恒抛。
        """
        raise StaleDataError("stale")


class _ServiceCase(DbCase):
    """公共前置：真引擎注册表 + 参数服务 + 本用例参数键。"""

    db_kind = "tenant"

    async def setup_layer(self) -> None:
        """建注册表、缓存域与服务实例。"""
        await super().setup_layer()
        self.registry = EngineRegistry(EngineFactory(_settings()))
        self.cache = MemoryConfigCacheRegion()
        self.service = ConfigService(engines=self.registry, cache=self.cache)
        self.config_key = f"{self.ns.prefix}.params.flag".lower()

    async def cleanup_layer(self) -> None:
        """软删本用例造的参数行（不动他人数据）并释放引擎。"""
        statement = select(SysConfig).where(SysConfig.config_key == self.config_key, SysConfig.deleted_at.is_(None))
        for row in (await self.db.execute(statement)).scalars().all():
            row.soft_delete()
        await self.db.commit()
        await self.registry.aclose()
        await super().cleanup_layer()

    async def read_row(self) -> SysConfig | None:
        """按本用例参数键读未删行。

        Returns:
            SysConfig | None: 参数行。
        """
        statement = select(SysConfig).where(SysConfig.config_key == self.config_key, SysConfig.deleted_at.is_(None))
        return (await self.db.execute(statement)).scalar_one_or_none()


class TestSet(_ServiceCase):
    """写入：新建 / 更新 / 备注 / 缓存失效。"""

    async def test_insert_marks_override_and_invalidates_cache(self) -> None:
        """首次写入插入行并标为租户覆盖；参数键被删、版本递增。"""
        self.cache.set(self.cache.config_key(None, self.config_key), "old", 60)

        await self.service.set(config_key=self.config_key, value="v1", remark="备注1")

        row = await self.read_row()
        assert row is not None
        assert (row.value, row.remark, row.is_overridden) == ("v1", "备注1", True)
        assert self.cache.get(self.cache.config_key(None, self.config_key)) is None
        assert await self.cache.aversion(None) == 1

    async def test_update_keeps_remark_when_not_given(self) -> None:
        """已有行更新值并标覆盖；未给备注时保留原备注。"""
        await self.service.set(config_key=self.config_key, value="v1", remark="备注1")

        await self.service.set(config_key=self.config_key, value="v2")

        row = await self.read_row()
        assert row is not None
        assert (row.value, row.remark) == ("v2", "备注1")

    async def test_update_overwrites_remark_when_given(self) -> None:
        """给了备注即覆盖。"""
        await self.service.set(config_key=self.config_key, value="v1", remark="备注1")

        await self.service.set(config_key=self.config_key, value="v1", remark="备注2")

        row = await self.read_row()
        assert row is not None
        assert row.remark == "备注2"

    async def test_stale_write_is_translated_to_conflict(self) -> None:
        """乐观锁冲突转 409 语义业务错（不把 `StaleDataError` 抛给调用方）。"""
        with pytest.raises(ConcurrentConflictError, match="系统参数已被修改"):
            await self.service._commit(cast("Any", _StaleCommit()))  # pyright: ignore[reportPrivateUsage]


class TestDrop(_ServiceCase):
    """删除：软删恢复平台默认；不存在的键无副作用。"""

    async def test_drop_soft_deletes_row(self) -> None:
        """软删后按未删行查不到，缓存同样失效。"""
        await self.service.set(config_key=self.config_key, value="v1")

        await self.service.drop(config_key=self.config_key)

        assert await self.read_row() is None
        assert self.cache.get(self.cache.config_key(None, self.config_key)) is None

    async def test_drop_missing_key_still_invalidates(self) -> None:
        """键不存在时不插入也不报错，但仍递增版本（保证其它实例回源）。"""
        await self.service.drop(config_key=self.config_key)

        assert await self.read_row() is None
        assert await self.cache.aversion(None) == 1


class TestInvalidate(_ServiceCase):
    """失效入口：删值键 + 递增版本键；租户可显式指定。"""

    async def test_explicit_tenant(self) -> None:
        """显式租户：只动该租户的值键，并递增该租户版本。"""
        self.cache.set(self.cache.config_key("t-1", self.config_key), "v1", 60)

        await invalidate_config(self.cache, self.config_key, tenant="t-1")

        assert self.cache.get(self.cache.config_key("t-1", self.config_key)) is None
        assert await self.cache.aversion("t-1") == 1
        assert await self.cache.aversion(None) == 0

    async def test_default_tenant_falls_back_to_context(self) -> None:
        """未显式指定租户时取当前上下文租户位（无上下文即全局位）。"""
        self.cache.set(self.cache.config_key(None, self.config_key), "v1", 60)

        await invalidate_config(self.cache, self.config_key)

        assert self.cache.get(self.cache.config_key(None, self.config_key)) is None
        assert await self.cache.aversion(None) == 1

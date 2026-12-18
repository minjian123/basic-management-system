"""系统参数 SQL 取数（Kiwi 2766）：缓存优先、未命中回源、缺失负缓存、版本比对与降级。

为什么钉住：这是参数读取的唯一权威实现。三条口径必须同时成立：① 一次批量只回源一次 `IN`,
不能变成逐 key 查库；② 缺失键写短 TTL 负缓存防穿透，但不能把「缺失」伪装成空串；
③ 库异常降级返回空结果让调用方回落代码默认，不把一次库抖动变成业务 500。
"""
# pyright: reportArgumentType=false, reportAssignmentType=false, reportAttributeAccessIssue=false, reportCallIssue=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

import pytest
from sqlalchemy import select

from bms_core.config.cache import MemoryConfigCacheRegion
from bms_core.config.models import SysConfig
from bms_core.config.sql import SqlConfigSource
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import ConfigCacheSettings, Settings
from bms_core.core.context import reset_tenant_context, set_tenant_context
from bms_core.db.engine import EngineFactory
from bms_core.db.registry import EngineRegistry
from bms_core.db.tenant import TenantContext
from bms_core.testing.case import DbCase

pytestmark = pytest.mark.kiwi_id(2766)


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


class _SourceCase(DbCase):
    """公共前置：真引擎注册表 + 缓存域 + 取数实例 + 本用例参数键。"""

    db_kind = "tenant"

    async def setup_layer(self) -> None:
        """建注册表、缓存域与取数实例。"""
        await super().setup_layer()
        self.registry = EngineRegistry(EngineFactory(_settings()))
        self.cache = MemoryConfigCacheRegion()
        self.source = SqlConfigSource(engines=self.registry, cache=self.cache)
        self.key = f"{self.ns.prefix}.sql.flag".lower()
        self.missing_key = f"{self.ns.prefix}.sql.absent".lower()

    async def cleanup_layer(self) -> None:
        """软删本用例造的参数行并释放引擎。"""
        statement = select(SysConfig).where(
            SysConfig.config_key.in_((self.key, self.missing_key)), SysConfig.deleted_at.is_(None)
        )
        for row in (await self.db.execute(statement)).scalars().all():
            row.soft_delete()
        await self.db.commit()
        await self.registry.aclose()
        await super().cleanup_layer()

    async def seed(self, value: str) -> None:
        """写入一行参数（经 `self.db` 会话直接落库）。

        Args:
            value: 参数值。
        """
        self.db.add(SysConfig(config_key=self.key, value=value, remark="用例参数"))
        await self.db.commit()

    async def bump_row(self, value: str) -> None:
        """改本用例参数行的值（模拟管理面写入）。

        Args:
            value: 新值。
        """
        statement = select(SysConfig).where(SysConfig.config_key == self.key, SysConfig.deleted_at.is_(None))
        row = (await self.db.execute(statement)).scalar_one()
        row.value = value
        await self.db.commit()


class TestRead(_SourceCase):
    """读路径：回源、缓存命中、缺失负缓存与空入参。"""

    async def test_loads_from_db_then_serves_cache(self) -> None:
        """首次未命中回源取到值；第二次同版本直接命中缓存。"""
        await self.seed("v1")

        first = await self.source.get_many(ConcurrentStableList((self.key, self.missing_key)))
        assert dict(first) == {self.key: "v1"}

        await self.bump_row("v2")
        second = await self.source.get_many(ConcurrentStableList((self.key,)))
        assert dict(second) == {self.key: "v1"}

    async def test_missing_keys_are_negatively_cached(self) -> None:
        """缺失键写负缓存：随后入库也不再回源（TTL 内）。"""
        assert dict(await self.source.get_many(ConcurrentStableList((self.key,)))) == {}

        await self.seed("late")

        assert dict(await self.source.get_many(ConcurrentStableList((self.key,)))) == {}

    async def test_duplicate_and_blank_keys_are_normalized(self) -> None:
        """重复键去重、空键丢弃（契约入参不做格式假设）。"""
        await self.seed("v1")

        values = await self.source.get_many(ConcurrentStableList((self.key, self.key, "")))

        assert dict(values) == {self.key: "v1"}

    async def test_empty_input_skips_work(self) -> None:
        """全空入参直接返回空映射。"""
        assert dict(await self.source.get_many(ConcurrentStableList(("",)))) == {}

    async def test_cache_property_exposes_shared_region(self) -> None:
        """缓存域实例供登记核对（与写入方共用同一实例）。"""
        assert self.source.cache is self.cache


class TestVersionCheck(_SourceCase):
    """版本比对开关：默认按版本回源，关闭后只靠 TTL。"""

    async def test_version_bump_forces_reload(self) -> None:
        """版本号递增后旧缓存视为未命中并回源（「改完即生效」）。"""
        await self.seed("v1")
        await self.source.get_many(ConcurrentStableList((self.key,)))

        await self.bump_row("v2")
        await self.cache.aincrease_version(None)

        assert dict(await self.source.get_many(ConcurrentStableList((self.key,)))) == {self.key: "v2"}

    async def test_version_check_disabled_keeps_cache(self) -> None:
        """关闭版本比对后不因版本变化回源（排障口径）。"""
        source = SqlConfigSource(
            engines=self.registry,
            cache=self.cache,
            options=ConfigCacheSettings(version_check=False),
        )
        await self.seed("v1")
        await source.get_many(ConcurrentStableList((self.key,)))

        await self.bump_row("v2")
        await self.cache.aincrease_version(None)

        assert dict(await source.get_many(ConcurrentStableList((self.key,)))) == {self.key: "v1"}


class TestDegrade(_SourceCase):
    """库不可用降级：返回空结果 + 告警，不抛业务错。"""

    async def test_unusable_database_degrades_to_empty(self) -> None:
        """库键非法（取不到引擎）时返回空映射，不抛错。"""
        token = set_tenant_context(TenantContext(code="bad", db_key="bad key!", name="非法库键"))
        try:
            values = await self.source.get_many(ConcurrentStableList((self.key,)))
        finally:
            reset_tenant_context(token)

        assert dict(values) == {}

"""健康检查三项真实探针（Kiwi 2991）。

为什么钉住：三项探针是 `/readyz` 的取数实现，错了会让编排器误判：
① Redis 探针必须经统一客户端能力域取连接（不自建连接池），注入客户端时优先用注入的，且能被释放；
② 数据库探针必须走真实引擎执行 `SELECT 1`（不假装就绪）；
③ 服务目录探针是**非必需项**：失败只标记降级可见，不产生 503——但它自己的三种前置态
   （读取器未登记 / 读取器抛错 / 正常返回）必须分得清。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false

from __future__ import annotations

from typing import Any, cast

import fakeredis.aioredis
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from bms_core.catalog import loader as catalog_loader
from bms_core.catalog.loader import register_catalog_reader, resolve_catalog_reader
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import CatalogError, ConfigError, RedisUnavailableError
from bms_core.health.checks import CATALOG_CHECK_KEY, CatalogHealthCheck, DatabaseHealthCheck, RedisHealthCheck
from bms_core.redis.base import clear_shared_redis_client, current_shared_redis_client, set_shared_redis_client
from bms_core.services.module_registry import ModuleRecord
from bms_core.testing.case import DbCase
from tests_support.component_app import LocalComponentAppMixin
from tests_support.db_key_router import ExistingEngineRouter
from tests_support.redis import install_process_fake_redis_client

pytestmark = pytest.mark.kiwi_id(2991)


def _no_reader(service: str) -> None:
    """目录读取器查询替身：恒表示未登记。

    Args:
        service: 服务标识（本替身不用）。

    Returns:
        None: 未登记。
    """
    del service
    return None


class TestRedisCheck(DbCase):
    """Redis 探针：注入客户端优先、能释放、未启用即 fail-closed。"""

    async def test_ping_with_injected_client(self) -> None:
        """注入客户端时按其 `ping` 判就绪，且键 / 描述取依赖标识。"""
        client = fakeredis.aioredis.FakeRedis(decode_responses=True)
        check = RedisHealthCheck("redis://fake/0", client=client)
        try:
            result = await check.check()
        finally:
            await check.aclose()

        assert result.ok is True
        assert result.name == "redis"
        assert check.describe().startswith("Redis 健康检查")

    async def test_aclose_is_idempotent(self) -> None:
        """释放幂等：第二次释放不再触达客户端。"""
        client = fakeredis.aioredis.FakeRedis(decode_responses=True)
        check = RedisHealthCheck("redis://fake/0", client=client)

        await check.aclose()
        await check.aclose()

        assert check._client is None

    async def test_shared_client_is_used_when_not_injected(self) -> None:
        """未注入客户端时经统一能力域的共享客户端探测（不自建连接）。"""
        async with install_process_fake_redis_client() as shared:
            result = await RedisHealthCheck("redis://fake/0").check()

        assert result.ok is True
        assert shared is not None

    async def test_missing_shared_client_is_unavailable(self) -> None:
        """未注入客户端且共享客户端未登记：探针抛出不可用（由聚合层收敛为 503）。"""
        previous = current_shared_redis_client()
        clear_shared_redis_client()
        try:
            with pytest.raises(RedisUnavailableError) as exc:
                await RedisHealthCheck("redis://fake/0").check()
        finally:
            if previous is not None:
                set_shared_redis_client(previous)

        assert exc.value.http_status == 503


class TestDatabaseCheck(DbCase):
    """数据库探针：经既有真引擎执行 `SELECT 1`。"""

    async def test_select_one_on_shared_engine(self) -> None:
        """真实共享库上 `SELECT 1` 通过。"""
        check = DatabaseHealthCheck(cast("Any", ExistingEngineRouter(self.db.bind)))

        result = await check.check()

        assert result.ok is True
        assert result.name == "database"
        assert result.error is None
        assert check.describe() == "数据库健康检查（database）"

    async def test_unknown_db_key_is_rejected(self) -> None:
        """库键不认识时按注册表口径报配置错误（不静默回落）。"""
        check = DatabaseHealthCheck(cast("Any", ExistingEngineRouter(self.db.bind, keys=("tenant:other",))))

        with pytest.raises(ConfigError) as exc:
            await check.check()

        assert "未登记的库键" in str(exc.value)


class TestCatalogCheck(LocalComponentAppMixin, DbCase):
    """服务目录探针：非必需项，三态可区分（局部组件应用壳，真实测试平台库）。"""

    async def test_success_returns_ready(self) -> None:
        """权威服务经登记读取器取快照成功。"""
        previous = resolve_catalog_reader("platform")
        register_catalog_reader("platform", _reader_returning_empty)
        try:
            check = CatalogHealthCheck(self.app)

            result = await check.check()
        finally:
            if previous is not None:
                register_catalog_reader("platform", previous)

        assert result.ok is True
        assert result.name == CATALOG_CHECK_KEY
        assert CatalogHealthCheck.required is False
        assert check.describe().startswith("服务目录快照健康检查")

    async def test_missing_reader_is_catalog_error(self) -> None:
        """权威读取器未登记：抛目录错误（启动期校验同口径）。"""
        self.monkeypatch.setattr(catalog_loader, "resolve_catalog_reader", _no_reader)

        with pytest.raises(CatalogError) as exc:
            await CatalogHealthCheck(self.app).check()

        assert "未登记" in str(exc.value)

    async def test_reader_failure_is_wrapped(self) -> None:
        """读取器抛错统一包装为目录错误（保留原因）。"""
        previous = resolve_catalog_reader("platform")
        register_catalog_reader("platform", _reader_raising)
        try:
            with pytest.raises(CatalogError) as exc:
                await CatalogHealthCheck(self.app).check()
        finally:
            if previous is not None:
                register_catalog_reader("platform", previous)

        assert "服务目录不可读" in str(exc.value)


async def _reader_returning_empty(session: AsyncSession) -> ConcurrentStableList[ModuleRecord]:
    """目录读取器：返回空清单（只验证探针链路，不造假目录内容）。

    Args:
        session: 服务库会话（本读取器不用）。

    Returns:
        ConcurrentStableList[ModuleRecord]: 空清单。
    """
    del session
    return ConcurrentStableList()


async def _reader_raising(session: AsyncSession) -> ConcurrentStableList[ModuleRecord]:
    """目录读取器：读失败。

    Args:
        session: 服务库会话（本读取器不用）。

    Raises:
        ConnectionError: 恒抛（模拟库不可读）。
    """
    del session
    raise ConnectionError("catalog store down")

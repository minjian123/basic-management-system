"""缓存管理辅助模块（Kiwi 3647）：前缀登记表与安全扫描 / 统计 / 删除 / 版本递增。"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportAttributeAccessIssue=false, reportUnknownVariableType=false, reportOptionalMemberAccess=false

from __future__ import annotations

import fakeredis.aioredis
import pytest
from redis.exceptions import AuthenticationError, AuthorizationError, BusyLoadingError, ResponseError

from bms_core.cache.admin import (
    CACHE_PERSISTENT_PREFIXES,
    CACHE_REFRESH_DOMAINS,
    CACHE_STATS_SCAN_LIMIT,
    CACHE_WHITELIST_DOMAINS,
    CacheAdminClient,
    _as_str,
    _cursor_done,
    _to_int,
    _to_text,
    build_domain_version_keys,
    classify_key_domain,
    is_persistent_prefix,
    is_redis_unavailable_error,
    is_refresh_domain,
    is_skipped_domain_key,
    is_valid_cache_prefix,
    is_whitelist_domain,
    parse_config_tokens,
)
from bms_core.cache.base import build_cache_key
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.exceptions import RedisUnavailableError
from bms_core.core.keyspace import runtime_key_prefix
from bms_core.db.tenant_registry import tenant_version_key
from bms_core.help.cache import content_version_key
from bms_core.menu.base import menu_version_key
from bms_core.permission.version import permission_version_key
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3647)

_TENANT = "123"
_OTHER_TENANT = "999"


class _InfoRedis:
    """补齐 fakeredis 未实现的 INFO 命令包装。"""

    def __init__(self, inner: fakeredis.aioredis.FakeRedis, info: ConcurrentStableDict[str, object]) -> None:
        self._inner = inner
        self._info = info

    def __getattr__(self, name: str) -> object:
        """把其余命令转发给内层 fake 客户端。"""
        return getattr(self._inner, name)

    async def info(self, *args: object, **kwargs: object) -> ConcurrentStableDict[str, object]:
        """返回固定内存统计映射。"""
        del args, kwargs
        return self._info


class _PagedScanRedis:
    """按预设分页返回 SCAN 游标的假客户端包装（验证多页循环）。"""

    def __init__(
        self,
        inner: _InfoRedis,
        batches: ConcurrentStableList[ConcurrentStableList[str]],
    ) -> None:
        self._inner = inner
        self._batches = batches
        self.calls = 0

    def __getattr__(self, name: str) -> object:
        """把其余命令转发给内层包装。"""
        return getattr(self._inner, name)

    async def scan(self, *args: object, **kwargs: object) -> tuple[int, ConcurrentStableList[str]]:
        """按调用次序返回分页（中间页游标 1，末页游标 0）。"""
        del args, kwargs
        index = self.calls
        self.calls += 1
        batch: ConcurrentStableList[str] = (
            self._batches[index] if index < len(self._batches) else ConcurrentStableList[str]()
        )
        cursor = 1 if index < len(self._batches) - 1 else 0
        return cursor, batch


class _FlakyUnlinkRedis:
    """unlink 首次抛业务异常 / 不可用异常的假客户端包装。"""

    def __init__(self, inner: fakeredis.aioredis.FakeRedis, *, error: BaseException) -> None:
        self._inner = inner
        self._error = error
        self.calls = 0

    def __getattr__(self, name: str) -> object:
        """把其余命令转发给内层 fake 客户端。"""
        return getattr(self._inner, name)

    async def info(self, *args: object, **kwargs: object) -> ConcurrentStableDict[str, object]:
        """补齐 INFO memory 统计。"""
        del args, kwargs
        return ConcurrentStableDict(
            {
                "used_memory": 1024,
                "used_memory_human": "1.00K",
                "maxmemory": 0,
                "maxmemory_human": "0B",
                "maxmemory_policy": "noeviction",
            }
        )

    async def unlink(self, *keys: str) -> object:
        """首次调用抛指定异常，后续转发。"""
        self.calls += 1
        if self.calls == 1:
            raise self._error
        return await self._inner.unlink(*keys)


class TestRegistryAndHelpers(UnitCase):
    """代码登记表与纯辅助函数。"""

    def test_registry_contents(self) -> None:
        """白名单 11 / 持久 13 / 刷新 9 与顺序固定，互不重叠。"""
        assert list(CACHE_WHITELIST_DOMAINS) == [
            "dict",
            "config",
            "i18n",
            "menu",
            "help",
            "tenant",
            "permission",
            "perm",
            "dashboard",
            "form",
            "generic",
        ]
        assert list(CACHE_PERSISTENT_PREFIXES) == [
            "sess",
            "token",
            "lock",
            "idem",
            "rate",
            "captcha",
            "files",
            "worker_id",
            "idpstate",
            "consistency",
            "event",
            "task",
            "open",
        ]
        assert list(CACHE_REFRESH_DOMAINS) == [
            "dict",
            "config",
            "i18n",
            "menu",
            "help",
            "tenant",
            "permission",
            "dashboard",
            "form",
        ]
        assert not set(CACHE_WHITELIST_DOMAINS) & set(CACHE_PERSISTENT_PREFIXES)
        assert set(CACHE_REFRESH_DOMAINS).issubset(set(CACHE_WHITELIST_DOMAINS))
        assert CACHE_STATS_SCAN_LIMIT == 10000

    def test_membership_helpers(self) -> None:
        """登记表查询辅助。"""
        assert is_whitelist_domain("dict") is True
        assert is_whitelist_domain("sess") is False
        assert is_persistent_prefix("sess") is True
        assert is_persistent_prefix("dict") is False
        assert is_refresh_domain("dict") is True
        assert is_refresh_domain("generic") is False

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("dict", True),
            ("config_1", True),
            ("", False),
            ("Dict", False),
            ("dict:zh", False),
            ("dict*", False),
            ("1dict", False),
            ("a" * 33, False),
            (" dict", False),
        ],
    )
    def test_valid_prefix(self, raw: str, expected: bool) -> None:
        """前缀形态校验：小写字母开头、仅小写/数字/下划线、总长 ≤ 32。"""
        assert is_valid_cache_prefix(raw) is expected

    def test_parse_config_tokens(self) -> None:
        """配置令牌解析：去空白、小写、去空项、去重保序。"""
        assert list(parse_config_tokens(" dict, CONFIG , ,lock,dict ")) == ["dict", "config", "lock"]
        assert list(parse_config_tokens("")) == []

    def test_classify_and_skip_helpers(self) -> None:
        """域分类（含 worker_id 特殊形态）与跳过键判定。"""
        assert classify_key_domain("bms:123:dict:zh-CN:role") == "dict"
        assert classify_key_domain("bms:global:sess:abc") == "sess"
        assert classify_key_domain("bms:dev:platform:worker_id:v2:5") == "worker_id"
        assert classify_key_domain("t:123:dict:x", key_prefix="t") == "dict"
        assert classify_key_domain("bms:") == "unknown"
        assert classify_key_domain("bms:123") == "123"
        assert classify_key_domain("other:1:dict:x", key_prefix="bms") == "1"
        assert classify_key_domain("bms:open:alert:window:60:1:total") == "alert"
        assert is_skipped_domain_key("bms:123:dict:version") is True
        assert is_skipped_domain_key("bms:123:help:content_version") is True
        assert is_skipped_domain_key("bms:123:dict:lock:zh-CN:role") is True
        assert is_skipped_domain_key("bms:123:dict:lock") is True
        assert is_skipped_domain_key("bms:123:dict:zh-CN:role") is False
        assert is_skipped_domain_key("bms:123", key_prefix="bms") is False
        assert is_skipped_domain_key("t:123:dict:version", key_prefix="t") is True

    def test_small_helpers(self) -> None:
        """内部小工具：游标、字符串转换、整数转换。"""
        assert _cursor_done(0) is True
        assert _cursor_done("0") is True
        assert _cursor_done(b"0") is True
        assert _cursor_done(1) is False
        assert _cursor_done("5") is False
        assert _as_str("k") == "k"
        assert _as_str(b"k") == "k"
        assert _as_str(7) is None
        assert _to_int(True) == 0
        assert _to_int(3) == 3
        assert _to_int(" 4 ") == 4
        assert _to_int(None) == 0
        assert _to_text(None) == ""
        assert _to_text("x") == "x"

    def test_unavailable_error_classification(self) -> None:
        """依赖不可用异常与业务 / 命令异常分流。"""
        for error in (
            RedisUnavailableError(),
            AuthenticationError("x"),
            AuthorizationError("x"),
            BusyLoadingError("x"),
            ConnectionError("x"),
            OSError("x"),
            TimeoutError("x"),
        ):
            assert is_redis_unavailable_error(error) is True
        assert is_redis_unavailable_error(ResponseError("x")) is False
        assert is_redis_unavailable_error(ValueError("x")) is False

    def test_domain_version_keys(self) -> None:
        """各刷新域版本键复用既有构造器（menu 双版本；未登记域为空）。"""
        tenant = _TENANT
        expected = {
            "dict": [build_cache_key(tenant=tenant, domain="dict", business_key="version")],
            "config": [build_cache_key(tenant=tenant, domain="config", business_key="version")],
            "i18n": [build_cache_key(tenant=tenant, domain="i18n", business_key="version")],
            "menu": [menu_version_key(), permission_version_key(tenant)],
            "help": [content_version_key(tenant=tenant)],
            "tenant": [tenant_version_key()],
            "permission": [permission_version_key(tenant)],
            "dashboard": [build_cache_key(tenant=tenant, domain="dashboard", business_key="version")],
            "form": [build_cache_key(tenant=tenant, domain="form", business_key="version")],
        }
        for domain, keys in expected.items():
            assert list(build_domain_version_keys(domain, tenant=tenant)) == keys
        assert list(build_domain_version_keys("unknown", tenant=tenant)) == []
        assert list(build_domain_version_keys("dict", tenant=None)) == [
            build_cache_key(tenant=None, domain="dict", business_key="version")
        ]


class TestCacheAdminClient(UnitCase):
    """CacheAdminClient 与 fakeredis 的真实命令交互。"""

    async def setup_layer(self) -> None:
        """建假客户端。"""
        await super().setup_layer()
        self.redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
        self.info_redis = _InfoRedis(
            self.redis,
            ConcurrentStableDict(
                {
                    "used_memory": 2048,
                    "used_memory_human": "2.00K",
                    "maxmemory": 4096,
                    "maxmemory_human": "4.00K",
                    "maxmemory_policy": "allkeys-lru",
                }
            ),
        )
        self.admin = CacheAdminClient(self.info_redis, key_prefix="bms")  # type: ignore[arg-type]

    async def cleanup_layer(self) -> None:
        """清理假客户端。"""
        await self.redis.flushall()
        await self.redis.aclose()
        await super().cleanup_layer()

    async def test_ping_and_memory_and_total(self) -> None:
        """连通性 / 总键数 / 内存统计（字段齐全）。"""
        await self.redis.set(f"bms:{_TENANT}:dict:zh-CN:role", "v")
        await self.admin.ping()
        assert await self.admin.total_keys() == 1
        memory = await self.admin.memory_stats()
        assert memory.used_memory_bytes == 2048
        assert memory.used_memory_human == "2.00K"
        assert memory.maxmemory_bytes == 4096
        assert memory.maxmemory_human == "4.00K"
        assert memory.maxmemory_policy == "allkeys-lru"

    async def test_stats_aggregates_tenant_and_global_only(self) -> None:
        """统计只聚合当前租户 + global 域计数，不串其他租户，按登记表顺序输出。"""
        await self.redis.set(f"bms:{_TENANT}:dict:zh-CN:role", "v1")
        await self.redis.set(f"bms:{_TENANT}:dict:version", "3")
        await self.redis.set(f"bms:{_TENANT}:sess:abc", "v2")
        await self.redis.set("bms:global:menu:version", "1")
        await self.redis.set(f"bms:{_TENANT}:zzz:1", "x")
        await self.redis.set(f"bms:{_OTHER_TENANT}:dict:x", "v")

        snapshot = await self.admin.stats(tenant=_TENANT)

        assert snapshot.scanned_keys == 5
        assert snapshot.truncated is False
        assert snapshot.total_keys == 6
        assert [(item.domain, item.key_count) for item in snapshot.domains] == [
            ("dict", 2),
            ("menu", 1),
            ("sess", 1),
            ("zzz", 1),
        ]

    async def test_stats_global_only_when_no_tenant(self) -> None:
        """无租户主键只扫描 global 段。"""
        await self.redis.set("bms:global:tenant:version", "1")
        await self.redis.set(f"bms:{_TENANT}:dict:x", "v")

        snapshot = await self.admin.stats(tenant=None)

        assert snapshot.scanned_keys == 1
        assert [(item.domain, item.key_count) for item in snapshot.domains] == [("tenant", 1)]

    async def test_stats_truncates_at_limit_and_exact_limit_not_truncated(self) -> None:
        """达到上限且仍有后续键时截断；恰好扫完不截断。"""
        for index in range(3):
            await self.redis.set(f"bms:{_TENANT}:dict:k{index}", "v")

        truncated = await self.admin.stats(tenant=_TENANT, scan_limit=2)
        assert truncated.truncated is True
        assert truncated.scanned_keys == 2

        exact = await self.admin.stats(tenant=_TENANT, scan_limit=3)
        assert exact.truncated is False
        assert exact.scanned_keys == 3

    async def test_stats_skips_unparseable_scan_keys_and_uses_default_prefix(self) -> None:
        """SCAN 返回非字符串键时忽略；未指定前缀时取 runtime_key_prefix。"""
        inner = self.redis

        class _WeirdScanRedis:
            async def scan(self, *args: object, **kwargs: object) -> tuple[int, ConcurrentStableList[object]]:
                del args, kwargs
                return 0, ConcurrentStableList((None, f"{runtime_key_prefix()}:global:dict:k"))

            async def info(self, *args: object, **kwargs: object) -> ConcurrentStableDict[str, object]:
                del args, kwargs
                return ConcurrentStableDict({"used_memory": "12", "maxmemory": "x"})

            async def dbsize(self) -> int:
                return 1

            def __getattr__(self, name: str) -> object:
                return getattr(inner, name)

        client = CacheAdminClient(_WeirdScanRedis(), key_prefix=None)  # type: ignore[arg-type]
        snapshot = await client.stats(tenant=None)

        assert snapshot.scanned_keys == 1
        assert snapshot.memory.used_memory_bytes == 12
        assert snapshot.memory.maxmemory_bytes == 0
        assert snapshot.domains[0].domain == "dict"

    async def test_clean_domain_deletes_values_skips_protected_and_other_tenants(self) -> None:
        """清理只删当前租户 + global 值键；version / lock 保留；重复清理幂等。"""
        await self.redis.set(f"bms:{_TENANT}:dict:zh-CN:role", "v")
        await self.redis.set(f"bms:{_TENANT}:dict:zh-CN:user", "v")
        await self.redis.set(f"bms:{_TENANT}:dict:version", "3")
        await self.redis.set(f"bms:{_TENANT}:dict:lock:zh-CN:role", "token")
        await self.redis.set("bms:global:dict:x", "v")
        await self.redis.set(f"bms:{_OTHER_TENANT}:dict:x", "v")

        first = await self.admin.clean_domain("dict", tenant=_TENANT)

        assert (first.scanned, first.deleted, first.skipped, first.failed) == (5, 3, 2, 0)
        assert await self.redis.exists(f"bms:{_TENANT}:dict:version") == 1
        assert await self.redis.exists(f"bms:{_TENANT}:dict:lock:zh-CN:role") == 1
        assert await self.redis.exists(f"bms:{_OTHER_TENANT}:dict:x") == 1
        assert await self.redis.exists("bms:global:dict:x") == 0

        second = await self.admin.clean_domain("dict", tenant=_TENANT)
        assert (second.scanned, second.deleted, second.skipped, second.failed) == (2, 0, 2, 0)

    async def test_clean_partial_failure_continues_and_unavailable_raises(self) -> None:
        """非连接类删除失败计 failed 并继续后续作用域；连接不可用立即上抛。"""
        await self.redis.set(f"bms:{_TENANT}:dict:k1", "v")
        await self.redis.set("bms:global:dict:g1", "v")
        flaky = _FlakyUnlinkRedis(self.redis, error=ResponseError("unlink failed"))
        result = await CacheAdminClient(flaky, key_prefix="bms").clean_domain("dict", tenant=_TENANT)  # type: ignore[arg-type]
        assert (result.scanned, result.deleted, result.failed) == (2, 1, 1)

        await self.redis.set(f"bms:{_TENANT}:dict:k3", "v")
        broken = _FlakyUnlinkRedis(self.redis, error=RedisUnavailableError())
        with pytest.raises(RedisUnavailableError):
            await CacheAdminClient(broken, key_prefix="bms").clean_domain("dict", tenant=_TENANT)  # type: ignore[arg-type]

    async def test_stats_and_clean_multi_page_scan(self) -> None:
        """SCAN 多页游标循环：统计汇总多页、清理删除多页键。"""
        key_a = f"bms:{_TENANT}:dict:a"
        key_b = f"bms:{_TENANT}:dict:b"
        await self.redis.set(key_a, "v")
        await self.redis.set(key_b, "v")
        batches: ConcurrentStableList[ConcurrentStableList[str]] = ConcurrentStableList(
            (
                ConcurrentStableList((key_a,)),
                ConcurrentStableList((key_b,)),
            )
        )
        stats = await CacheAdminClient(_PagedScanRedis(self.info_redis, batches), key_prefix="bms").stats(  # type: ignore[arg-type]
            tenant=_TENANT
        )
        assert stats.scanned_keys == 2
        assert stats.truncated is False
        assert stats.domains[0].key_count == 2

        paged = _PagedScanRedis(
            self.info_redis,
            ConcurrentStableList(
                (
                    ConcurrentStableList((key_a,)),
                    ConcurrentStableList((key_b,)),
                )
            ),
        )
        result = await CacheAdminClient(paged, key_prefix="bms").clean_domain("dict", tenant=_TENANT)  # type: ignore[arg-type]
        assert (result.scanned, result.deleted) == (2, 2)

    async def test_clean_skips_non_string_scan_key(self) -> None:
        """SCAN 返回非字符串键时忽略（不计 scanned）。"""
        inner = self.redis

        class _WeirdKeysRedis:
            async def scan(self, *args: object, **kwargs: object) -> tuple[int, ConcurrentStableList[object]]:
                del args, kwargs
                return 0, ConcurrentStableList((None,))

            def __getattr__(self, name: str) -> object:
                return getattr(inner, name)

        result = await CacheAdminClient(_WeirdKeysRedis(), key_prefix="bms").clean_domain("dict", tenant=_TENANT)  # type: ignore[arg-type]
        assert (result.scanned, result.deleted, result.skipped, result.failed) == (0, 0, 0, 0)

    async def test_bump_domain_version_increments_existing_keys(self) -> None:
        """版本递增复用既有版本键（menu 双版本；未知域返回 0）。"""
        for domain in CACHE_REFRESH_DOMAINS:
            version = await self.admin.bump_domain_version(domain, tenant=_TENANT)
            assert version >= 1
        assert await self.admin.bump_domain_version("menu", tenant=_TENANT) >= 2
        assert await self.admin.bump_domain_version("unknown", tenant=_TENANT) == 0
        for key in build_domain_version_keys("dict", tenant=_TENANT):
            assert await self.redis.get(key) is not None
        for key in build_domain_version_keys("menu", tenant=_TENANT):
            assert await self.redis.get(key) is not None
        assert isinstance(CACHE_WHITELIST_DOMAINS, ConcurrentStableFrozenList)

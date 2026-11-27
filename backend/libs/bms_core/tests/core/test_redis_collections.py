"""Redis 集合封装（Kiwi 2609）：Lua 原子、乐观重试与版本快照。

为什么用真语义的异步假客户端而不是自造替身：被测对象的正确性一半在 Lua 脚本与
WATCH/MULTI 的交互上（索引与数据是否同时写、CAS 是否按旧值判定、重试是否整体重放），
这些只有能执行脚本与事务的 fakeredis 才能跑出来；手写替身只能断言「调了哪个方法」，
把最该验证的原子性放空。

跨副本形态的同步入口（to_list / 迭代 / freeze）不是「实现遗漏」而是**设计拒绝**：
调用方必须 await，误用要立刻炸出来，故逐条钉住 NotImplementedError。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from typing import cast

import pytest
from fakeredis.aioredis import FakeRedis
from redis.asyncio import Redis
from redis.exceptions import WatchError

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import ConcurrentConflictError
from bms_core.core.redis_collections import (
    RedisSnapshot,
    RedisSortedDict,
    RedisSortedSet,
    _dump,
    _load,
    _score_for_key,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2609)


@asynccontextmanager
async def _fake_redis() -> AsyncGenerator[Redis]:
    """异步假 Redis（支持 Lua 脚本与 WATCH/MULTI），用完即关。

    Yields:
        Redis: 客户端。
    """
    client = FakeRedis()
    try:
        yield cast("Redis", client)
    finally:
        await client.aclose()


class TestSerializationAndScore(UnitCase):
    """序列化与分值口径。"""

    async def test_dump_is_stable_and_load_handles_none(self) -> None:
        """键排序、中文不转义；`_load(None)` 原样返回 None。"""
        assert _dump({"b": 1, "a": "中文"}) == '{"a": "中文", "b": 1}'
        assert _load(None) is None
        assert _load(_dump({"a": 1})) == {"a": 1}

    async def test_score_for_key(self) -> None:
        """数值键按数值出分；布尔与其它键一律 0 分（布尔是 int 子类，须先排除）。"""
        assert _score_for_key(5) == 5.0
        assert _score_for_key(2.5) == 2.5
        assert _score_for_key(0) == 0.0
        assert _score_for_key(True) == 0.0
        assert _score_for_key("k1") == 0.0
        assert _score_for_key(None) == 0.0


class TestAsyncSortedRejectsSyncReads(UnitCase):
    """跨副本形态：同步读入口恒拒绝，展示文本不读远端。"""

    async def test_sync_entrypoints_raise(self) -> None:
        """`to_list` / 迭代 / `_json_data` / `_freeze_clone` 均 NotImplementedError。"""
        async with _fake_redis() as client:
            collection = RedisSortedSet[str](client, "bms:global:demo:s")

        with pytest.raises(NotImplementedError):
            collection.to_list()
        with pytest.raises(NotImplementedError):
            iter(collection)
        with pytest.raises(NotImplementedError):
            collection._json_data()
        with pytest.raises(NotImplementedError, match="不支持 freeze"):
            collection._freeze_clone()

    async def test_display_never_reads_remote(self) -> None:
        """`str` / `repr` 只拼键名；未绑定时给占位（调试器打印不得抛错）。"""
        async with _fake_redis() as client:
            bound = RedisSortedSet[str](client, "bms:global:demo:s")
        unbound = cast("RedisSortedSet[str]", object.__new__(RedisSortedSet))

        assert str(bound) == "RedisSortedSet(key='bms:global:demo:s')"
        assert repr(bound) == str(bound)
        assert str(unbound) == "RedisSortedSet(key='<unbound>')"


class TestRedisSortedSet(UnitCase):
    """有序集合：写、读、区间与版本。"""

    async def test_write_and_read(self) -> None:
        """新增 / 更新 / 累加 / 移除 / 取分的返回值语义，版本随写递增。"""
        async with _fake_redis() as client:
            collection = RedisSortedSet[str](client, "bms:global:demo:s")

            assert await collection.add("a", 1.0) is True
            assert await collection.add("a", 3.0) is False
            assert await collection.incr("a", 0.5) == 3.5
            assert await collection.incr("b") == 1.0
            assert await collection.score("a") == 3.5
            assert await collection.score("missing") is None
            assert await collection.size() == 2
            assert await collection.version() == 4
            assert collection.version_key == "bms:global:demo:s:version"
            assert await collection.remove("a") is True
            assert await collection.remove("a") is False

    async def test_ranges(self) -> None:
        """三种区间查询：排名升序、前 N 名降序、分值区间。"""
        async with _fake_redis() as client:
            collection = RedisSortedSet[str](client, "bms:global:demo:r")
            for member, score in (("low", 1.0), ("mid", 5.0), ("high", 9.0)):
                await collection.add(member, score)

            assert await collection.range_by_rank() == ["low", "mid", "high"]
            assert await collection.range_by_rank(1, 1) == ["mid"]
            assert await collection.top(2) == ["high", "mid"]
            assert await collection.range_by_score(2.0, 6.0) == ["mid"]

    async def test_version_starts_at_zero(self) -> None:
        """未写入过版本号为 0（首读不产生写）。"""
        async with _fake_redis() as client:
            collection = RedisSortedSet[str](client, "bms:global:demo:empty")

            assert await collection.version() == 0
            assert await collection.size() == 0


class TestRedisSortedDict(UnitCase):
    """有序字典：Lua 原子写、CAS、取走删除与枚举。"""

    async def test_set_get_contains_items(self) -> None:
        """写读、存在性、枚举（空与非空）、键数量与版本键。"""
        async with _fake_redis() as client:
            dictionary = RedisSortedDict[str, int](client, "bms:global:demo:d")

            assert await dictionary.items() == []
            await dictionary.set("k1", 1)
            await dictionary.set("k2", 2)

            assert await dictionary.get("k1") == 1
            assert await dictionary.get("missing") is None
            assert await dictionary.contains("k1") is True
            assert await dictionary.contains("missing") is False
            assert await dictionary.items() == [("k1", 1), ("k2", 2)]
            assert await dictionary.size() == 2
            assert await dictionary.version() == 2
            assert dictionary.version_key == "bms:global:demo:d:version"

    async def test_set_if_absent(self) -> None:
        """不存在才写入：命中返回既有值且不写，未命中写入并返回 None。"""
        async with _fake_redis() as client:
            dictionary = RedisSortedDict[str, int](client, "bms:global:demo:sia")

            assert await dictionary.set_if_absent("k", 1) is None
            assert await dictionary.set_if_absent("k", 2) == 1
            assert await dictionary.get("k") == 1

    async def test_delete(self) -> None:
        """删除命中返回 True 并递增版本，未命中返回 False。"""
        async with _fake_redis() as client:
            dictionary = RedisSortedDict[str, int](client, "bms:global:demo:del")
            await dictionary.set("k", 1)

            assert await dictionary.delete("k") is True
            assert await dictionary.delete("k") is False
            assert await dictionary.get("k") is None

    async def test_replace_if_equal(self) -> None:
        """CAS：旧值匹配才替换（不匹配 / 键缺失都不动）。"""
        async with _fake_redis() as client:
            dictionary = RedisSortedDict[str, int](client, "bms:global:demo:cas")
            await dictionary.set("k", 1)

            assert await dictionary.replace_if_equal("k", 1, 2) is True
            assert await dictionary.get("k") == 2
            assert await dictionary.replace_if_equal("k", 1, 3) is False
            assert await dictionary.replace_if_equal("missing", 1, 3) is False
            assert await dictionary.get("k") == 2

    async def test_get_and_remove(self) -> None:
        """取走删除：命中返回旧值，二次取返回 None。"""
        async with _fake_redis() as client:
            dictionary = RedisSortedDict[str, int](client, "bms:global:demo:gar")
            await dictionary.set("k", 7)

            assert await dictionary.get_and_remove("k") == 7
            assert await dictionary.get_and_remove("k") is None


class TestOptimisticConcurrency(UnitCase):
    """乐观并发：重放、键缺失与重试超限。"""

    async def test_update_atomic_success_and_missing_key(self) -> None:
        """正常更新返回新值；键缺失抛 KeyError（不带猜测默认值）。"""
        async with _fake_redis() as client:
            dictionary = RedisSortedDict[str, int](client, "bms:global:demo:upd")
            await dictionary.set("k", 1)

            assert await dictionary.update_atomic("k", lambda value: value + 1) == 2
            assert await dictionary.get("k") == 2
            with pytest.raises(KeyError):
                await dictionary.update_atomic("missing", lambda value: value)

    async def test_update_atomic_retries_after_conflict(self) -> None:
        """单次 WATCH 冲突后整体重放成功（重试上限内）。"""
        async with _fake_redis() as client:
            dictionary = RedisSortedDict[str, int](client, "bms:global:demo:retry")
            await dictionary.set("k", 1)
            original = type(dictionary)._optimistic
            attempts = ConcurrentStableList[int]()

            async def flaky(target: RedisSortedDict[str, int], key: str, mutate: Callable[[str | None], str]) -> str:
                attempts.add(1)
                if len(attempts) == 1:
                    raise WatchError
                return await original(target, key, mutate)

            self.monkeypatch.setattr(type(dictionary), "_optimistic", flaky)

            assert await dictionary.update_atomic("k", lambda value: value + 10) == 11
            assert len(attempts) == 2

    async def test_update_atomic_exhausts_retries(self) -> None:
        """持续冲突到上限：抛 `ConcurrentConflictError`，消息带重试次数。"""
        async with _fake_redis() as client:
            dictionary = RedisSortedDict[str, int](client, "bms:global:demo:conflict")
            await dictionary.set("k", 1)

            async def always_conflict(
                target: RedisSortedDict[str, int], key: str, mutate: Callable[[str | None], str]
            ) -> str:
                raise WatchError

            self.monkeypatch.setattr(type(dictionary), "_optimistic", always_conflict)

            with pytest.raises(ConcurrentConflictError, match="乐观重试超限（2 次）"):
                await dictionary.update_atomic("k", lambda value: value, max_retries=2)

    async def test_get_locked_reads_and_writes_back(self) -> None:
        """读改写上下文：holder 写回后落库；键缺失在进入时抛 KeyError。"""
        async with _fake_redis() as client:
            dictionary = RedisSortedDict[str, int](client, "bms:global:demo:lock")
            await dictionary.set("k", 1)

            async with dictionary.get_locked("k") as holder:
                assert holder.value == 1
                holder.value = 9

            assert await dictionary.get("k") == 9
            with pytest.raises(KeyError):
                async with dictionary.get_locked("missing"):
                    pass


class TestRedisSnapshot(UnitCase):
    """版本快照：版本未变命中本地，变化或失效重载。"""

    async def test_reloads_only_on_version_change(self) -> None:
        """首次加载 → 版本未变命中 → 远端版本变化重载。"""
        async with _fake_redis() as client:
            loads = ConcurrentStableList[int]()

            async def loader() -> str:
                loads.add(1)
                return f"v{len(loads)}"

            snapshot = RedisSnapshot[str](client, "bms:global:demo:snap:version", loader)

            assert await snapshot.get() == "v1"
            assert await snapshot.get() == "v1"
            assert len(loads) == 1

            await client.incr("bms:global:demo:snap:version")
            assert await snapshot.get() == "v2"

    async def test_invalidate_forces_reload(self) -> None:
        """`invalidate` 清本地后下次 get 必回源。"""
        async with _fake_redis() as client:
            loads = ConcurrentStableList[int]()

            async def loader() -> str:
                loads.add(1)
                return f"v{len(loads)}"

            snapshot = RedisSnapshot[str](client, "bms:global:demo:snap2:version", loader)
            assert await snapshot.get() == "v1"

            await snapshot.invalidate()
            assert await snapshot.get() == "v2"

    async def test_missing_version_key_is_stable(self) -> None:
        """远端无版本键（None）同样算「版本未变」，不重复回源。"""
        async with _fake_redis() as client:
            loads = ConcurrentStableList[int]()

            async def loader() -> str:
                loads.add(1)
                return "v1"

            snapshot = RedisSnapshot[str](client, "bms:global:demo:snap3:version", loader)

            assert await snapshot.get() == "v1"
            assert await snapshot.get() == "v1"
            assert len(loads) == 1

    async def test_snapshot_rejects_freeze(self) -> None:
        """缓存快照无内容副本：`_freeze_clone` 恒拒绝。"""
        async with _fake_redis() as client:
            snapshot = RedisSnapshot[str](client, "bms:global:demo:snap4:version", _empty_loader)

        with pytest.raises(NotImplementedError, match="不支持 freeze"):
            snapshot._freeze_clone()


async def _empty_loader() -> str:
    """空加载器（仅用于构造快照）。

    Returns:
        str: 空串。
    """
    return ""

"""任务变更信号发布与订阅唤醒（Kiwi 2883）。

为什么钉住：pub/sub **不持久**，它只做「让 beat 立刻醒一次」，正确性由周期轮询兜底。因此三条语义
必须写死：① 发布失败不抛错（任务定义已在库里落定，不能因通知没发出去回滚业务写入）；
② 订阅失败不抛错（调度器照常按周期轮询）；③ 只有 `message` 类型算信号，订阅确认等消息必须忽略
（否则订阅一建立就空跑一轮 tick）。
"""

# pyright: reportArgumentType=false
# 说明：本文件用「按脚本返回消息」的假客户端注入 Redis 端口（只实现 publish / pubsub 两个入口），
# 与 `redis.asyncio.Redis` 的完整协议签名不同；这是端口级替身，不是类型伪造。

from __future__ import annotations

import asyncio

import fakeredis.aioredis
import pytest
from redis.exceptions import RedisError

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import RedisUnavailableError
from bms_core.tasks.signal import DEFAULT_CHANGE_CHANNEL, TaskChangeSignal, close_pubsub
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2883)


class _ScriptedPubSub:
    """按脚本逐步返回消息的订阅对象（脚本项为返回值或待抛异常）。"""

    def __init__(self, script: ConcurrentStableList[object]) -> None:
        """初始化。

        Args:
            script: 逐步返回的消息 / 待抛异常（用尽即抛 `RedisError` 结束循环）。
        """
        self._script = script
        self.subscribed: ConcurrentStableList[str] = ConcurrentStableList()
        self.closed = False

    async def subscribe(self, channel: str) -> None:
        """记录订阅信道。"""
        self.subscribed.add(channel)

    async def get_message(self, *, ignore_subscribe_messages: bool, timeout: float) -> object:
        """取一条消息（脚本项为异常时抛出；用尽后抛错退出循环）。"""
        del ignore_subscribe_messages, timeout
        if not self._script:
            raise RedisError("script exhausted")
        step = self._script.pop(0)
        if isinstance(step, BaseException):
            raise step
        return step

    async def aclose(self) -> None:
        """记录关闭。"""
        self.closed = True


class _ScriptedRedis:
    """按脚本行为的异步客户端（只实现本模块用到的两个入口）。"""

    def __init__(
        self,
        *,
        pubsub: object | None = None,
        publish_error: Exception | None = None,
        subscribe_error: Exception | None = None,
    ) -> None:
        """初始化。

        Args:
            pubsub: `pubsub()` 返回的订阅对象。
            publish_error: 发布时抛出的异常（None 表示成功）。
            subscribe_error: 取订阅对象时抛出的异常（None 表示成功）。
        """
        self._pubsub = pubsub
        self._publish_error = publish_error
        self._subscribe_error = subscribe_error
        self.published: ConcurrentStableList[tuple[str, str]] = ConcurrentStableList()

    async def publish(self, channel: str, body: str) -> int:
        """发布消息（或按配置抛错）。"""
        if self._publish_error is not None:
            raise self._publish_error
        self.published.add((channel, body))
        return 1

    def pubsub(self) -> object:
        """取订阅对象（或按配置抛错）。"""
        if self._subscribe_error is not None:
            raise self._subscribe_error
        return self._pubsub


class TestChannel(UnitCase):
    """信道：缺省名与自定义覆盖。"""

    def test_default_channel(self) -> None:
        """缺省信道为 `bms:global:task:changed`。"""
        assert TaskChangeSignal().channel == DEFAULT_CHANGE_CHANNEL == "bms:global:task:changed"

    def test_custom_channel(self) -> None:
        """可覆盖信道（多环境隔离用）。"""
        assert TaskChangeSignal(channel="custom").channel == "custom"


class TestPublish(UnitCase):
    """发布：成功 True、Redis 抖动降级 False（不抛错）。"""

    async def test_publish_succeeds_with_real_client(self) -> None:
        """进程内假客户端上发布成功返回 True。"""
        client = fakeredis.aioredis.FakeRedis(decode_responses=True)
        try:
            assert await TaskChangeSignal(client=client).publish() is True
        finally:
            await client.aclose()

    async def test_publish_degrades_on_redis_error(self) -> None:
        """Redis 命令异常时记告警并返回 False（不回滚业务写入）。"""
        signal = TaskChangeSignal(client=_ScriptedRedis(publish_error=RedisError("down")))

        assert await signal.publish() is False

    async def test_publish_degrades_on_unavailable_error(self) -> None:
        """Redis 不可用（fail-closed 异常）同样降级为 False。"""
        signal = TaskChangeSignal(client=_ScriptedRedis(publish_error=RedisUnavailableError("down")))

        assert await signal.publish() is False


class TestWakeLoop(UnitCase):
    """订阅唤醒：收到消息置事件、忽略订阅确认、异常与取消的处置。"""

    async def test_message_sets_wake_event(self) -> None:
        """收到 `message` 类型即置唤醒事件，退出时关闭订阅。"""
        pubsub = _ScriptedPubSub(ConcurrentStableList([{"type": "message", "data": "1"}]))
        event = asyncio.Event()

        await TaskChangeSignal(client=_ScriptedRedis(pubsub=pubsub)).wake_loop(event)

        assert event.is_set() is True
        assert list(pubsub.subscribed) == [DEFAULT_CHANGE_CHANNEL]
        assert pubsub.closed is True

    async def test_subscribe_confirmation_is_ignored(self) -> None:
        """订阅确认消息不置事件（否则每建订阅就空跑一轮）。"""
        pubsub = _ScriptedPubSub(ConcurrentStableList([{"type": "subscribe", "data": 1}]))
        event = asyncio.Event()

        await TaskChangeSignal(client=_ScriptedRedis(pubsub=pubsub)).wake_loop(event)

        assert event.is_set() is False
        assert pubsub.closed is True

    async def test_empty_read_does_not_set_event(self) -> None:
        """未读到消息（None）不置事件，继续下一轮（脚本用尽后由 RedisError 退出）。"""
        pubsub = _ScriptedPubSub(ConcurrentStableList([None]))
        event = asyncio.Event()

        await TaskChangeSignal(client=_ScriptedRedis(pubsub=pubsub)).wake_loop(event)

        assert event.is_set() is False

    async def test_subscribe_failure_exits_without_raising(self) -> None:
        """连订阅对象都取不到（Redis 不可用）时直接退出，不关闭任何对象。"""
        signal = TaskChangeSignal(client=_ScriptedRedis(subscribe_error=RedisUnavailableError("down")))
        event = asyncio.Event()

        await signal.wake_loop(event)

        assert event.is_set() is False

    async def test_redis_error_exits_without_raising(self) -> None:
        """订阅中途 Redis 异常时退出且不抛错（调度退化为周期轮询）。"""
        pubsub = _ScriptedPubSub(ConcurrentStableList([RedisError("down")]))
        event = asyncio.Event()

        await TaskChangeSignal(client=_ScriptedRedis(pubsub=pubsub)).wake_loop(event)

        assert event.is_set() is False
        assert pubsub.closed is True

    async def test_cancellation_propagates(self) -> None:
        """取消必须透传（长驻协程的取消不能被吞掉）。"""
        pubsub = _ScriptedPubSub(ConcurrentStableList([asyncio.CancelledError()]))

        with pytest.raises(asyncio.CancelledError):
            await TaskChangeSignal(client=_ScriptedRedis(pubsub=pubsub)).wake_loop(asyncio.Event())

        assert pubsub.closed is True


class TestClosePubSub(UnitCase):
    """订阅关闭：缺失关闭方法、协程关闭与同步关闭三种实现。"""

    async def test_object_without_closer_is_ignored(self) -> None:
        """无 `aclose` 属性时直接返回（兼容无关闭方法的实现）。"""
        assert await close_pubsub(object()) is None

    async def test_coroutine_closer_is_awaited(self) -> None:
        """异步关闭方法会被等待。"""
        closed: ConcurrentStableList[str] = ConcurrentStableList()

        class _AsyncCloser:
            async def aclose(self) -> None:
                closed.add("closed")

        await close_pubsub(_AsyncCloser())

        assert list(closed) == ["closed"]

    async def test_sync_closer_is_called_without_await(self) -> None:
        """同步关闭方法调用即可（不 await，兼容旧实现）。"""
        closed: ConcurrentStableList[str] = ConcurrentStableList()

        class _SyncCloser:
            def aclose(self) -> None:
                closed.add("closed")

        await close_pubsub(_SyncCloser())

        assert list(closed) == ["closed"]

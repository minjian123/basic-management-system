"""实时推送契约与提供者（Kiwi 2966）。

为什么钉住：实时推送是审批待办 / 通知 / 会话踢出的统一出口，契约面决定「推给谁」表达是否充分：
① 事件清单是架构 17「事件路由」的登记项，改名即消费方收不到；
② 推送事件的目标三选一（用户 / 会话 / 房间）必须能在同一契约表达，缺省为空即「未指定」；
③ 原生 WebSocket 不采用——契约只落推送原语（发送 / 加入 / 离开）与目标语义；
④ 提供者按 `[realtime_publisher].provider` 解析并带契约版本校验。
"""

# pyright: reportPrivateUsage=false, reportAbstractUsage=false, reportArgumentType=false
# pyright: reportUnknownArgumentType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

import inspect
from dataclasses import FrozenInstanceError
from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.testing.case import UnitCase
from bms_core.ws import base as ws_base
from bms_core.ws.base import REALTIME_EVENTS, BaseRealtimePublisher, RealtimeEvent, get_realtime_publisher

pytestmark = pytest.mark.kiwi_id(2966)


def _request(settings: Settings | None = None) -> Any:
    """构造只读装配配置的请求载体。

    Args:
        settings: 配置对象；None 用缺省配置。

    Returns:
        Any: 请求载体。
    """
    resolved = settings or Settings()
    return cast("Any", SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=resolved))))


class TestRealtimeConstants(UnitCase):
    """事件清单。"""

    def test_events_match_architecture_routing(self) -> None:
        """三类事件与架构 17「事件路由」登记一致。"""
        assert list(REALTIME_EVENTS) == ["approval.todo", "notification.new", "session.revoked"]


class TestRealtimeEvent(UnitCase):
    """推送事件契约。"""

    def test_targets_default_to_unset(self) -> None:
        """三个目标缺省为空（实现按事件字段选择推送路径）。"""
        event = RealtimeEvent(event="approval.todo", data=ConcurrentStableFrozenDict({"id": "1"}))

        assert event.user_id is None
        assert event.session_id is None
        assert event.room is None

    def test_event_keeps_payload_and_target(self) -> None:
        """载荷与目标原样保留（按用户推送）。"""
        event = RealtimeEvent(
            event="notification.new",
            data=ConcurrentStableFrozenDict({"title": "待办"}),
            user_id="u1",
        )

        assert dict(event.data) == {"title": "待办"}
        assert event.user_id == "u1"

    def test_event_targets_room_for_broadcast(self) -> None:
        """按房间广播时只填房间字段。"""
        event = RealtimeEvent(event="session.revoked", data=ConcurrentStableFrozenDict(), room="tenant:1")

        assert event.room == "tenant:1"
        assert event.user_id is None

    def test_event_is_frozen(self) -> None:
        """事件不可变（广播过程中不得被改写）。"""
        event = RealtimeEvent(event="approval.todo", data=ConcurrentStableFrozenDict())

        with pytest.raises(FrozenInstanceError):
            event.event = "other"  # type: ignore[misc]


class TestRealtimePublisherContract(UnitCase):
    """插件端口的键、版本、抽象性与方法形态。"""

    def test_contract_declares_plugin_key_and_version(self) -> None:
        """插件键与契约版本是装配期解析依据。"""
        assert BaseRealtimePublisher.key == "realtime_publisher"
        assert BaseRealtimePublisher.plugin_key == "realtime_publisher"
        assert BaseRealtimePublisher.plugin_name == "null"
        assert BaseRealtimePublisher.contract_version == "0.1.0"

    def test_contract_is_abstract(self) -> None:
        """契约不能直接实例化。"""
        with pytest.raises(TypeError):
            BaseRealtimePublisher()

    def test_join_and_leave_take_session_and_room(self) -> None:
        """加入 / 离开房间按「会话 + 房间」两参数定位。"""
        for method in (BaseRealtimePublisher.join, BaseRealtimePublisher.leave):
            assert list(inspect.signature(method).parameters) == ["self", "session_id", "room"]


class TestRealtimeProvider(UnitCase):
    """依赖注入提供者按配置解析实现。"""

    def test_provider_uses_configured_implementation(self) -> None:
        """按 `[realtime_publisher].provider` 解析并校验契约版本。"""
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.add((plugin_key, provider, expected_version))
            return "publisher"

        self.monkeypatch.setattr(ws_base, "resolve_plugin", _resolve)
        settings = Settings.model_validate({"realtime_publisher": {"provider": "socketio"}})

        assert get_realtime_publisher(_request(settings)) == "publisher"
        assert list(calls) == [("realtime_publisher", "socketio", BaseRealtimePublisher.contract_version)]

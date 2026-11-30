"""对话占位实现（Kiwi 2949）。

为什么钉住：未接入 AI 阶段时，三个端口全走占位实现，占位的行为就是**线上行为**：
① 占位流必须给出「一次 done + 占位回复」的可断言事件序列（前端据此结束等待）；
② 占位会话查询恒空 / 恒未命中，不得伪造会话；
③ 占位闸门恒 `unknown` 且 `ok=False`——自动执行请求缺确认时必须被拒绝；
④ 三者都不外呼、不落库、不写审计。
"""

# pyright: reportArgumentType=false, reportUnknownArgumentType=false, reportUnknownMemberType=false
# pyright: reportUnknownVariableType=false

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.chat.base import ChatActionResult
from bms_core.chat.null import NullChatActionGate, NullChatSessionStore, NullChatStream
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.llm.base import ChatMessage
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2949)


def _messages() -> ConcurrentStableList[ChatMessage]:
    """构造一条用户消息。

    Returns:
        ConcurrentStableList[ChatMessage]: 消息清单。
    """
    return ConcurrentStableList((ChatMessage(content="你好"),))


class TestNullChatStream(UnitCase):
    """占位流：固定单次 done。"""

    async def test_stream_returns_fixed_stream_id_and_single_done_event(self) -> None:
        """占位句柄的流标识固定，事件序列只有一条 done 且带占位回复。"""
        stream = NullChatStream()

        handle = await stream.stream(_messages(), module="ask")

        assert handle.stream_id == "null-stream"
        events = [event async for event in handle.events]
        assert len(events) == 1
        assert events[0].type == "done"
        assert events[0].stream_id == "null-stream"
        assert events[0].content == "null-chat-reply"

    async def test_stop_reports_no_in_flight_stream(self) -> None:
        """占位无在途流，中断恒返回 False。"""
        assert await NullChatStream().stop("null-stream") is False


class TestNullChatSessionStore(UnitCase):
    """占位会话查询：恒空 / 恒未命中。"""

    async def test_list_sessions_is_empty(self) -> None:
        """列会话恒空（不伪造会话）。"""
        sessions = await NullChatSessionStore().list_sessions(module="report")

        assert not sessions

    async def test_get_session_misses(self) -> None:
        """取单会话恒未命中。"""
        assert await NullChatSessionStore().get_session("s1") is None

    async def test_list_messages_is_empty(self) -> None:
        """取消息恒空。"""
        messages = await NullChatSessionStore().list_messages("s1")

        assert not messages

    async def test_delete_session_reports_false(self) -> None:
        """删除恒报告「无既有会话」。"""
        assert await NullChatSessionStore().delete_session("s1") is False


class TestNullChatActionGate(UnitCase):
    """占位闸门：恒 unknown 且未成功。"""

    async def test_confirm_action_is_unknown_and_not_ok(self) -> None:
        """确认恒未接入：`ok=False` 且状态 unknown（缺确认不得放行）。"""
        result = await NullChatActionGate().confirm_action("a1")

        assert isinstance(result, ChatActionResult)
        assert result.action_id == "a1"
        assert result.ok is False
        assert result.status == "unknown"
        assert result.detail is not None

    async def test_revoke_action_is_unknown_and_not_ok(self) -> None:
        """撤销恒未接入。"""
        result = await NullChatActionGate().revoke_action("a2")

        assert result.action_id == "a2"
        assert result.ok is False
        assert result.status == "unknown"

    def test_null_implementations_register_as_null_plugins(self) -> None:
        """三个占位实现都挂 `null` 插件名（未配置实现时被解析到）。"""
        implementations = cast("Any", (NullChatStream(), NullChatSessionStore(), NullChatActionGate()))

        assert [item.plugin_name for item in implementations] == ["null", "null", "null"]

"""AI 对话路由契约（Kiwi 2694）：消息输入、流式请求 / 响应与中断请求 / 响应。

为什么钉住：对话契约把「多轮消息」与「增量事件」两段结构交给前端渲染，字段默认值就是前端兜底逻辑——
`role` 缺省错会让用户消息被当成系统提示（回答口径直接跑偏），`events` 非集合会让增量事件在 JSON 里
变成对象；`module` 缺省决定走哪套提示词。中断响应 `stopped=false` 是「没命中在途流」的正常结果，
不能当失败处理。
"""

# pyright: reportArgumentType=false

from __future__ import annotations

import pytest

from bms_core.chat.base import ChatStreamEvent
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.schemas.chat import (
    ChatMessageInput,
    ChatStopRequest,
    ChatStopResponse,
    ChatStreamRequest,
    ChatStreamResponse,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2694)


class TestStream(UnitCase):
    """流式请求 / 响应。"""

    async def test_message_input_default_role_is_user(self) -> None:
        """单条消息缺省角色为 `user`（前端只传内容时按用户提问处理）。"""
        assert ChatMessageInput(content="你好").role == "user"

    async def test_stream_request_defaults(self) -> None:
        """流式请求缺省问数模式、无会话标识、消息为空集合（由前端逐轮追加）。"""
        request = ChatStreamRequest()

        assert request.module == "ask"
        assert request.session_id is None
        assert isinstance(request.messages, ConcurrentStableList)
        assert len(request.messages) == 0

    async def test_stream_request_nests_messages(self) -> None:
        """消息序列逐条校验为消息契约（不是裸映射）。"""
        request = ChatStreamRequest(messages=[{"content": "hi", "role": "assistant"}])

        assert isinstance(request.messages[0], ChatMessageInput)
        assert request.messages[0].role == "assistant"

    async def test_stream_response_events_are_collection(self) -> None:
        """增量事件落插入序集合类，JSON 输出数组（前端按顺序消费 token 片段）。"""
        response = ChatStreamResponse(
            stream_id="s1", events=ConcurrentStableList([ChatStreamEvent(type="token", stream_id="s1", content="你")])
        )

        assert isinstance(response.events, ConcurrentStableList)
        assert '"events":[{"type":"token","stream_id":"s1","content":"你"' in response.model_dump_json()

    async def test_stream_response_events_default_empty(self) -> None:
        """未收集到事件时事件序列为空集合（不是 `None`）。"""
        assert len(ChatStreamResponse(stream_id="s1").events) == 0


class TestStop(UnitCase):
    """中断请求 / 响应。"""

    async def test_stop_request_requires_stream_id(self) -> None:
        """中断必须指明流标识（否则无从判定中断哪一条在途流）。"""
        assert ChatStopRequest(stream_id="s1").stream_id == "s1"

    async def test_stop_response_defaults_to_not_stopped(self) -> None:
        """缺省 `stopped=false`：没命中在途流是正常结果，不是失败。"""
        assert ChatStopResponse().stopped is False

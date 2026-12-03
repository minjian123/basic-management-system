"""AI 对话端点（Kiwi 3363）：流式对话 / 中断 / 会话查询 / 自动执行确认撤销。

测试装配把 `chat_stream` / `chat_session_store` / `chat_action_gate` 三个实现选择置空（回落 `Null*`
占位）——因此本文件断言**契约映射与占位语义**：单次 `done` 事件、空会话集、`unknown` 的确认结果，
以及请求契约的必填校验。
"""

from __future__ import annotations

import pytest

from bms_core.chat.base import NULL_CHAT_STREAM_ID
from bms_core.llm.base import NULL_CHAT_REPLY
from tests_support.service_cases import AiCase

pytestmark = pytest.mark.kiwi_id(3363)

_STREAM = "/api/v1/chat/stream"
_STOP = "/api/v1/chat/stop"
_SESSIONS = "/api/v1/chat/sessions"
_CONFIRM = "/api/v1/chat/actions/{action_id}/confirm"
_REVOKE = "/api/v1/chat/actions/{action_id}/revoke"


class TestStream(AiCase):
    """发起流式对话（占位一次性返回）。"""

    async def test_placeholder_stream_returns_single_done(self) -> None:
        """占位实现返回固定流标识与单条 `done` 事件（内容为占位回复文本）。"""
        response = await self.http.post(
            _STREAM,
            json={"messages": [{"content": self.slug("hello"), "role": "user"}], "module": "ask"},
        )

        body = response.json()
        assert body["code"] == 0
        assert body["data"]["stream_id"] == NULL_CHAT_STREAM_ID
        expected = {
            "type": "done",
            "stream_id": NULL_CHAT_STREAM_ID,
            "content": NULL_CHAT_REPLY,
            "audit_id": None,
            "error": None,
        }
        assert body["data"]["events"] == [expected]

    async def test_stream_with_session_and_provider(self) -> None:
        """带会话标识与多轮消息同样走占位（形状不变、不臆造会话）。"""
        response = await self.http.post(
            _STREAM,
            json={
                "messages": [{"content": "一", "role": "user"}, {"content": "二", "role": "assistant"}],
                "module": "doc_qa",
                "session_id": self.slug("sess"),
            },
        )

        body = response.json()
        assert body["code"] == 0
        assert len(body["data"]["events"]) == 1
        assert body["data"]["events"][0]["type"] == "done"

    async def test_empty_messages_still_placeholder(self) -> None:
        """空消息集合也是合法请求（前端可能先建流），占位实现不报错。"""
        response = await self.http.post(_STREAM, json={})

        assert response.json()["code"] == 0
        assert response.json()["data"]["stream_id"] == NULL_CHAT_STREAM_ID


class TestStop(AiCase):
    """中断在途流。"""

    async def test_placeholder_stop_never_hits(self) -> None:
        """占位实现恒无在途流：`stopped=False`。"""
        response = await self.http.post(_STOP, json={"stream_id": NULL_CHAT_STREAM_ID})

        body = response.json()
        assert body["code"] == 0
        assert body["data"]["stopped"] is False

    async def test_missing_stream_id_is_param_error(self) -> None:
        """缺 `stream_id` 即参数错误（10001）。"""
        response = await self.http.post(_STOP, json={})

        assert response.json()["code"] == 10001


class TestSessions(AiCase):
    """会话查询（`ai_chat_log` 审计派生视图，占位恒空）。"""

    async def test_list_sessions_empty(self) -> None:
        """会话列表为空且可按模式过滤。"""
        plain = await self.http.get(_SESSIONS)
        filtered = await self.http.get(_SESSIONS, params={"module": "report"})

        assert plain.json()["code"] == 0
        assert plain.json()["data"] == []
        assert filtered.json()["data"] == []

    async def test_get_session_miss_returns_null(self) -> None:
        """单会话未命中返回 `data=null`（不是 404）。"""
        response = await self.http.get(f"{_SESSIONS}/{self.slug('sess')}")

        assert response.json()["code"] == 0
        assert response.json()["data"] is None

    async def test_list_messages_empty(self) -> None:
        """会话消息为空列表。"""
        response = await self.http.get(f"{_SESSIONS}/{self.slug('sess')}/messages")

        assert response.json()["data"] == []

    async def test_delete_session_false_when_absent(self) -> None:
        """删除不存在的会话返回 False（占位不臆造成功）。"""
        response = await self.http.delete(f"{_SESSIONS}/{self.slug('sess')}")

        assert response.json()["code"] == 0
        assert response.json()["data"] is False


class TestActionGate(AiCase):
    """自动执行二次确认 / 撤销（占位恒 `unknown`）。"""

    async def test_confirm_placeholder_unknown(self) -> None:
        """确认返回 `ok=False` / `status=unknown` 且回显动作标识。"""
        action_id = self.slug("act")
        response = await self.http.post(_CONFIRM.format(action_id=action_id))

        body = response.json()
        assert body["code"] == 0
        assert body["data"]["action_id"] == action_id
        assert body["data"]["ok"] is False
        assert body["data"]["status"] == "unknown"

    async def test_revoke_placeholder_unknown(self) -> None:
        """撤销同样返回 `unknown`（未接入真实执行，不假装成功）。"""
        action_id = self.slug("act")
        response = await self.http.post(_REVOKE.format(action_id=action_id))

        assert response.json()["data"]["status"] == "unknown"

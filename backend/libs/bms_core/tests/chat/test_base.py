"""对话三契约与提供者（Kiwi 2948）。

为什么钉住：对话域对外是三个插件端口（流式对话 / 会话查询 / 自动执行闸门），
契约面的取值集合与数据字段是前端与 AI 阶段实现的共同基准：
① 五组取值集合与两个开关键决定前端渲染与配置校验，改动即破坏同源；
② 六个数据契约的字段默认值决定「缺省即安全」（未知状态、空引用、无结果）；
③ 自动执行闸门的答案是 `ChatActionResult`，撤销 / 拒绝必须能表达；
④ 三个提供者按 `[chat_*]` 段的实现名解析，必须带上各自契约版本做兼容校验。
"""

# pyright: reportPrivateUsage=false, reportAbstractUsage=false, reportArgumentType=false
# pyright: reportUnknownArgumentType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.chat import base as chat_base
from bms_core.chat.base import (
    AI_AUTO_APPROVE_KEY,
    AI_AUTO_EXECUTE_KEY,
    CHAT_ACTION_STATUSES,
    CHAT_CITATION_TYPES,
    CHAT_MESSAGE_ROLES,
    CHAT_MESSAGE_STATUSES,
    CHAT_MODULES,
    CHAT_RESULT_KINDS,
    CHAT_STREAM_EVENT_TYPES,
    NULL_CHAT_STREAM_ID,
    BaseChatActionGate,
    BaseChatSessionStore,
    BaseChatStream,
    ChatActionResult,
    ChatCitation,
    ChatMessageResult,
    ChatSession,
    ChatSessionMessage,
    ChatStreamEvent,
    ChatStreamHandle,
    get_chat_action_gate,
    get_chat_session_store,
    get_chat_stream,
)
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.llm.base import ChatMessage
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2948)


class _Closer:
    """带 `aclose` 的事件源替身（只读记录，不替换引擎 / 会话）。"""

    def __init__(self) -> None:
        """初始化。"""
        self.closed = False

    async def aclose(self) -> None:
        """记录关闭。"""
        self.closed = True


def _request(settings: Settings | None = None) -> Any:
    """构造只读装配配置的请求载体（不写任何 `app.state`）。

    Args:
        settings: 配置对象；None 用缺省配置。

    Returns:
        Any: 请求载体。
    """
    resolved = settings or Settings()
    return cast("Any", SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=resolved))))


class TestChatConstants(UnitCase):
    """取值集合与开关键。"""

    def test_event_types_are_token_done_error(self) -> None:
        """增量事件三值固定且插入序稳定。"""
        assert list(CHAT_STREAM_EVENT_TYPES) == ["token", "done", "error"]

    def test_message_statuses_and_roles(self) -> None:
        """消息状态四值与角色三值固定。"""
        assert list(CHAT_MESSAGE_STATUSES) == ["streaming", "done", "error", "stopped"]
        assert list(CHAT_MESSAGE_ROLES) == ["user", "assistant", "system"]

    def test_modules_are_the_four_frontend_modes(self) -> None:
        """四模式与前端 `AiMode` 同源。"""
        assert list(CHAT_MODULES) == ["ask", "report", "approval", "doc_qa"]

    def test_citation_types_and_result_kinds(self) -> None:
        """引用来源三值与结果形态二值固定。"""
        assert list(CHAT_CITATION_TYPES) == ["file", "article", "record"]
        assert list(CHAT_RESULT_KINDS) == ["chart", "table"]

    def test_action_statuses_cover_confirm_revoke_reject_unknown(self) -> None:
        """确认 / 撤销状态四值固定。"""
        assert list(CHAT_ACTION_STATUSES) == ["confirmed", "revoked", "rejected", "unknown"]

    def test_switch_keys_and_null_stream_id(self) -> None:
        """开关键名与占位流标识是契约字符串，不得改名。"""
        assert AI_AUTO_EXECUTE_KEY == "ai.auto_execute"
        assert AI_AUTO_APPROVE_KEY == "ai.auto_approve"
        assert NULL_CHAT_STREAM_ID == "null-stream"


class TestChatSchemas(UnitCase):
    """数据契约的缺省值。"""

    def test_stream_event_defaults_hide_optional_fields(self) -> None:
        """只填类型与流标识，其余字段取安全缺省。"""
        event = ChatStreamEvent(type="token", stream_id="s1")

        assert event.content == ""
        assert event.audit_id is None
        assert event.error is None

    def test_citation_defaults_to_file_source(self) -> None:
        """引用来源缺省按文件。"""
        citation = ChatCitation(title="设计说明", id="42")

        assert citation.type == "file"
        assert citation.id == "42"

    def test_message_result_defaults_to_empty_rows(self) -> None:
        """问数结果缺省为图表形态且行集为空（不臆造数据）。"""
        result = ChatMessageResult()

        assert result.kind == "chart"
        assert result.chart_type is None
        assert not result.rows

    def test_session_message_defaults_to_assistant_done(self) -> None:
        """会话消息缺省助手口径、已完成、无引用与风险。"""
        message = ChatSessionMessage(id="m1", session_id="s1")

        assert message.role == "assistant"
        assert message.status == "done"
        assert message.content == ""
        assert message.result is None
        assert not message.citations
        assert not message.risks
        assert message.created_at is None

    def test_session_defaults_to_ask_mode(self) -> None:
        """会话缺省问答模式、消息数 0。"""
        session = ChatSession(id="s1")

        assert session.title == ""
        assert session.module == "ask"
        assert session.message_count == 0
        assert session.updated_at is None

    def test_action_result_defaults_to_unknown_not_ok(self) -> None:
        """闸门结果缺省「未成功 / 未知」——不得把缺失当成功。"""
        result = ChatActionResult(action_id="a1")

        assert result.ok is False
        assert result.status == "unknown"
        assert result.detail is None


class TestChatStreamHandle(UnitCase):
    """运行时句柄的生命周期。"""

    def test_handle_exposes_stream_id_and_object_kind(self) -> None:
        """句柄保留流标识，并按框架对象登记类型。"""
        handle = ChatStreamHandle("s1", cast("Any", _Closer()))

        assert handle.stream_id == "s1"
        assert handle.object_kind == "chat_stream_handle"

    async def test_aclose_forwards_to_events_closer(self) -> None:
        """事件源支持 `aclose` 时一并关闭（释放上游流）。"""
        closer = _Closer()
        handle = ChatStreamHandle("s1", cast("Any", closer))

        await handle.aclose()

        assert closer.closed is True

    async def test_aclose_tolerates_events_without_closer(self) -> None:
        """事件源无 `aclose` 时安静返回，不抛错。"""
        handle = ChatStreamHandle("s1", cast("Any", object()))

        await handle.aclose()


class TestChatContracts(UnitCase):
    """三个插件端口的键与版本。"""

    def test_contracts_declare_plugin_keys_and_versions(self) -> None:
        """插件键与契约版本是装配期解析依据。"""
        assert BaseChatStream.key == "chat_stream"
        assert BaseChatStream.plugin_key == "chat_stream"
        assert BaseChatStream.contract_version == "0.1.0"
        assert BaseChatSessionStore.plugin_key == "chat_session_store"
        assert BaseChatActionGate.plugin_key == "chat_action_gate"

    def test_contracts_are_abstract(self) -> None:
        """三个契约都不能直接实例化（缺实现即装配期失败）。"""
        for contract in (BaseChatStream, BaseChatSessionStore, BaseChatActionGate):
            with pytest.raises(TypeError):
                contract()


class TestChatProviders(UnitCase):
    """依赖注入提供者按配置解析实现。"""

    def _install_resolver(self, resolved: object) -> ConcurrentStableList[tuple[str, str | None, str | None]]:
        """替换插件解析为记录器（只读记录，不动注册表）。

        Args:
            resolved: 解析返回值。

        Returns:
            ConcurrentStableList[tuple[str, str | None, str | None]]: 调用记录。
        """
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.add((plugin_key, provider, expected_version))
            return resolved

        self.monkeypatch.setattr(chat_base, "resolve_plugin", _resolve)
        return calls

    def test_get_chat_stream_uses_configured_provider(self) -> None:
        """流式对话按 `[chat_stream].provider` 解析并校验契约版本。"""
        calls = self._install_resolver("stream")
        settings = Settings.model_validate({"chat_stream": {"provider": "openai"}})

        assert get_chat_stream(_request(settings)) == "stream"
        assert list(calls) == [("chat_stream", "openai", BaseChatStream.contract_version)]

    def test_get_chat_session_store_uses_configured_provider(self) -> None:
        """会话查询按 `[chat_session_store].provider` 解析。"""
        calls = self._install_resolver("store")
        settings = Settings.model_validate({"chat_session_store": {"provider": "db"}})

        assert get_chat_session_store(_request(settings)) == "store"
        assert list(calls) == [("chat_session_store", "db", BaseChatSessionStore.contract_version)]

    def test_get_chat_action_gate_uses_configured_provider(self) -> None:
        """自动执行闸门按 `[chat_action_gate].provider` 解析。"""
        calls = self._install_resolver("gate")
        settings = Settings.model_validate({"chat_action_gate": {"provider": "strict"}})

        assert get_chat_action_gate(_request(settings)) == "gate"
        assert list(calls) == [("chat_action_gate", "strict", BaseChatActionGate.contract_version)]

    def test_provider_falls_back_to_null_name_when_unset(self) -> None:
        """未配置实现时 provider 为空串（解析层回落 `null`）。"""
        calls = self._install_resolver("null-stream")

        get_chat_stream(_request(Settings()))

        assert next(iter(calls))[1] == ""


class TestChatMessageBridge(UnitCase):
    """对话消息复用 LLM 契约。"""

    def test_stream_accepts_llm_chat_messages(self) -> None:
        """`ChatMessage` 来自 LLM 域，两条能力域共用同一消息形态。"""
        messages: ConcurrentStableList[ChatMessage] = ConcurrentStableList((ChatMessage(content="你好"),))

        assert messages[0].role == "user"
        assert messages[0].content == "你好"

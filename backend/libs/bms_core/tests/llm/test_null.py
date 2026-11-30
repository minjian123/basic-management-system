"""LLM 占位实现（Kiwi 2961）。

为什么钉住：未接入 AI 阶段时 `NullLlmProvider` 就是线上实现：
① 对话恒定占位回复，并**回显** `provider_key` / `model`——上层据此确认配置是否生效；
② 向量化按入参条数生成固定维度零向量（RAG 管线保持形状，不因占位崩溃）；
③ 识别恒定占位文本；
④ 三者都不调模型、不产生外部调用。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.llm.base import ChatMessage
from bms_core.llm.null import NullLlmProvider
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2961)


class TestNullLlmProvider(UnitCase):
    """占位 Provider：固定返回。"""

    async def test_chat_returns_placeholder_reply_and_echoes_metadata(self) -> None:
        """对话恒定占位回复，模型与 Provider 原样回显。"""
        result = await NullLlmProvider().chat(
            ConcurrentStableList((ChatMessage(content="你好"),)),
            provider_key="openai",
            model="gpt-4o-mini",
        )

        assert result.content == "null-chat-reply"
        assert result.provider_key == "openai"
        assert result.model == "gpt-4o-mini"

    async def test_embedding_produces_one_zero_vector_per_text(self) -> None:
        """向量化按入参条数生成固定维度零向量。"""
        result = await NullLlmProvider().embedding(
            ConcurrentStableList(("第一段", "第二段", "第三段")),
            provider_key="local",
        )

        assert len(result.vectors) == 3
        assert all(len(vector) == 1024 for vector in result.vectors)
        assert all(value == 0.0 for vector in result.vectors for value in vector)
        assert result.provider_key == "local"

    async def test_embedding_of_empty_input_returns_no_vectors(self) -> None:
        """空入参返回空结果（不补造向量）。"""
        result = await NullLlmProvider().embedding(ConcurrentStableList())

        assert not result.vectors

    async def test_ocr_returns_placeholder_text_and_echoes_metadata(self) -> None:
        """识别恒定占位文本，模型与 Provider 原样回显。"""
        result = await NullLlmProvider().ocr(b"\x89PNG", provider_key="ocr", model="paddle")

        assert result.text == "null-ocr-text"
        assert result.provider_key == "ocr"
        assert result.model == "paddle"

    def test_null_provider_registers_as_null_plugin(self) -> None:
        """占位实现挂 `null` 插件名。"""
        assert NullLlmProvider().plugin_name == "null"

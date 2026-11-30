"""LLM 三方法契约与提供者（Kiwi 2960）。

为什么钉住：对话 / 向量化 / 识别是 AI 阶段三类调用的统一入口，契约面决定上层能否只改配置换端点：
① 结果契约是 **frozen 数据对象**——模型名与 Provider 必须能被记录，且下游不能改结果；
② 占位返回常量（零向量维度 / 占位回复 / 占位识别文本）是链路贯穿与断言的锚点；
③ 三个方法都带可选 `provider_key` / `model`，缺省即「用配置缺省」；
④ 提供者按 `[llm_provider].provider` 解析并带契约版本校验。
"""

# pyright: reportPrivateUsage=false, reportAbstractUsage=false, reportArgumentType=false
# pyright: reportUnknownArgumentType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

from dataclasses import FrozenInstanceError
from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.llm import base as llm_base
from bms_core.llm.base import (
    LLM_PROVIDER_TYPES,
    NULL_CHAT_REPLY,
    NULL_EMBEDDING_DIM,
    NULL_OCR_TEXT,
    BaseLlmProvider,
    ChatMessage,
    ChatResult,
    EmbeddingResult,
    OcrResult,
    get_llm_provider,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2960)


def _request(settings: Settings | None = None) -> Any:
    """构造只读装配配置的请求载体。

    Args:
        settings: 配置对象；None 用缺省配置。

    Returns:
        Any: 请求载体。
    """
    resolved = settings or Settings()
    return cast("Any", SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=resolved))))


class TestLlmConstants(UnitCase):
    """Provider 类型与占位返回值。"""

    def test_provider_types_are_three(self) -> None:
        """Provider 类型与 `sys_ai_provider.type` 同源。"""
        assert list(LLM_PROVIDER_TYPES) == ["llm", "embedding", "ocr"]

    def test_null_returns_are_pinned(self) -> None:
        """占位回复 / 向量维度 / 占位识别文本是断言锚点。"""
        assert NULL_CHAT_REPLY == "null-chat-reply"
        assert NULL_EMBEDDING_DIM == 1024
        assert NULL_OCR_TEXT == "null-ocr-text"


class TestLlmResults(UnitCase):
    """结果契约：字段缺省与不可变语义。"""

    def test_chat_message_defaults_to_user_role(self) -> None:
        """对话消息缺省用户角色。"""
        message = ChatMessage(content="你好")

        assert message.role == "user"
        assert message.content == "你好"

    def test_chat_result_defaults_to_no_model_metadata(self) -> None:
        """对话结果缺省未记录模型与 Provider。"""
        result = ChatResult(content="回复")

        assert result.model is None
        assert result.provider_key is None

    def test_embedding_result_keeps_vector_count(self) -> None:
        """向量结果与入参条数等长（一条文本一个向量）。"""
        vectors: ConcurrentStableFrozenList[ConcurrentStableFrozenList[float]] = ConcurrentStableFrozenList(
            (ConcurrentStableFrozenList((0.0, 1.0)), ConcurrentStableFrozenList((2.0, 3.0)))
        )

        result = EmbeddingResult(vectors=vectors)

        assert len(result.vectors) == 2
        assert result.model is None
        assert result.provider_key is None

    def test_ocr_result_defaults_to_no_model_metadata(self) -> None:
        """识别结果缺省未记录模型与 Provider。"""
        result = OcrResult(text="文本")

        assert result.model is None
        assert result.provider_key is None

    def test_results_are_frozen(self) -> None:
        """结果对象不可变（下游不得改回模型给出的结论）。"""
        result = ChatResult(content="回复", model="m1")

        with pytest.raises(FrozenInstanceError):
            result.content = "篡改"  # type: ignore[misc]


class TestLlmContract(UnitCase):
    """插件端口的键、版本与抽象性。"""

    def test_contract_declares_plugin_key_and_version(self) -> None:
        """插件键与契约版本是装配期解析依据。"""
        assert BaseLlmProvider.key == "llm_provider"
        assert BaseLlmProvider.plugin_key == "llm_provider"
        assert BaseLlmProvider.plugin_name == "null"
        assert BaseLlmProvider.contract_version == "0.1.0"

    def test_contract_is_abstract(self) -> None:
        """契约不能直接实例化（三个方法均为抽象）。"""
        with pytest.raises(TypeError):
            BaseLlmProvider()


class TestLlmProvider(UnitCase):
    """依赖注入提供者按配置解析实现。"""

    def test_provider_uses_configured_implementation(self) -> None:
        """按 `[llm_provider].provider` 解析并校验契约版本。"""
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.add((plugin_key, provider, expected_version))
            return "provider"

        self.monkeypatch.setattr(llm_base, "resolve_plugin", _resolve)
        settings = Settings.model_validate({"llm_provider": {"provider": "openai"}})

        assert get_llm_provider(_request(settings)) == "provider"
        assert list(calls) == [("llm_provider", "openai", BaseLlmProvider.contract_version)]

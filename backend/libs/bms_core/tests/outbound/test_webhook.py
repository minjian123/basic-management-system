"""出站 Webhook 契约与提供者（Kiwi 2935）。

为什么钉住：投递结果里的 `attempts` 是「重试了几次才成功」的唯一证据，默认必须是 1（一次尝试即送达）；
`status_code` 可空是因为连接层失败（DNS / 超时）没有 HTTP 状态码。签名密钥可选，但真实实现必须按
`sha256(secret, body)` 计算——契约层不能替实现决定签名算法。
"""

# pyright: reportAbstractUsage=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.outbound import webhook as webhook_module
from bms_core.outbound.webhook import BaseWebhookSender, WebhookResult, get_webhook_sender
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2935)


def _request(settings: Settings) -> Any:
    """构造只读装配配置的请求载体。

    Args:
        settings: 应用配置。

    Returns:
        Any: 轻量请求替身。
    """
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))


class TestContract(UnitCase):
    """投递结果与投递契约。"""

    def test_result_defaults_to_single_attempt(self) -> None:
        """默认一次尝试、状态码可空（连接层失败无状态码）。"""
        result = WebhookResult(delivered=False)

        assert result.delivered is False
        assert result.status_code is None
        assert result.attempts == 1

    def test_result_keeps_failure_detail(self) -> None:
        """非 2xx 时保留状态码与尝试次数。"""
        result = WebhookResult(delivered=False, status_code=500, attempts=3)

        assert (result.status_code, result.attempts) == (500, 3)

    def test_contract_is_abstract_with_plugin_identity(self) -> None:
        """未实现 `send` 前不得实例化；能力域键与插件键一致。"""
        with pytest.raises(TypeError):
            BaseWebhookSender()

        assert BaseWebhookSender.key == "webhook_sender"
        assert BaseWebhookSender.plugin_name == "null"


class TestProvider(UnitCase):
    """依赖注入提供者。"""

    def test_provider_passes_config_and_contract_version(self) -> None:
        """把配置实现名与契约版本原样交给解析器。"""
        settings = Settings()
        sentinel = SimpleNamespace()
        recorded: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            recorded.add((plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(webhook_module, "resolve_plugin", _resolve)

        resolved = get_webhook_sender(_request(settings))

        assert resolved is sentinel
        assert list(recorded) == [
            ("webhook_sender", settings.webhook_sender.provider, BaseWebhookSender.contract_version)
        ]

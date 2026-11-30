"""通知发送契约与渠道值对象（Kiwi 2930）。

为什么钉住：渠道枚举是「一条通知走哪条链路」的唯一判据（站内信落库 + 推送、邮件走模板、短信走云厂商）。
消息契约接收的是**已按收件人语言渲染好的内容**，因此它不带 locale / 模板渲染参数——
若把渲染下沉到发送实现，渠道实现就会各写一套模板口径。提供者同样必须原样传配置实现名与契约版本。
"""

# pyright: reportAbstractUsage=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.notify import base as base_module
from bms_core.notify.base import (
    NULL_MESSAGE_ID,
    BaseNotifier,
    NotificationMessage,
    NotifyChannel,
    SendResult,
    get_notifier,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2930)


def _request(settings: Settings) -> Any:
    """构造只读装配配置的请求载体。

    Args:
        settings: 应用配置。

    Returns:
        Any: 轻量请求替身。
    """
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))


class TestValueObjects(UnitCase):
    """渠道枚举与两个数据契约。"""

    def test_channels_are_fixed(self) -> None:
        """三渠道取值是跨服务契约。"""
        assert NotifyChannel.INBOX == "inbox"
        assert NotifyChannel.EMAIL == "email"
        assert NotifyChannel.SMS == "sms"
        assert [member.value for member in NotifyChannel] == ["inbox", "email", "sms"]

    def test_message_defaults(self) -> None:
        """标题以下字段均可空；内容与收件目标必填。"""
        message = NotificationMessage(channel=NotifyChannel.EMAIL, recipient="a@example.com", content="正文")

        assert message.title == ""
        assert (message.biz_type, message.biz_id) == (None, None)
        assert (message.template_code, message.params) == (None, None)

    def test_message_keeps_template_params(self) -> None:
        """短信模板 code 与参数原样保留（云短信必带）。"""
        message = NotificationMessage(
            channel=NotifyChannel.SMS,
            recipient="13800000000",
            content="验证码",
            template_code="sms_captcha",
            params=ConcurrentStableFrozenDict({"code": "123456"}),
        )

        assert message.template_code == "sms_captcha"
        assert message.params is not None
        assert dict(message.params) == {"code": "123456"}

    def test_send_result_defaults(self) -> None:
        """结果默认成功且无回执 / 说明。"""
        result = SendResult(delivered=True)

        assert result.delivered is True
        assert (result.message_id, result.detail) == (None, None)
        assert NULL_MESSAGE_ID == "null-message-id"


class TestContractAndProvider(UnitCase):
    """发送契约与依赖注入提供者。"""

    def test_contract_is_abstract_with_plugin_identity(self) -> None:
        """未实现 `send` 前不得实例化；能力域键与插件键一致。"""
        with pytest.raises(TypeError):
            BaseNotifier()

        assert BaseNotifier.key == "notifier"
        assert BaseNotifier.plugin_key == "notifier"
        assert BaseNotifier.plugin_name == "null"

    def test_provider_passes_config_and_contract_version(self) -> None:
        """把配置实现名与契约版本原样交给解析器。"""
        settings = Settings()
        sentinel = SimpleNamespace()
        recorded: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            recorded.add((plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(base_module, "resolve_plugin", _resolve)

        resolved = get_notifier(_request(settings))

        assert resolved is sentinel
        assert list(recorded) == [("notifier", settings.notifier.provider, BaseNotifier.contract_version)]

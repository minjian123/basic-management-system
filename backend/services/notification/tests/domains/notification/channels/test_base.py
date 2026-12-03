"""通道协议与结果值对象：抽象不可实例化、结果默认值与冻结语义。

通道实现只负责「把已渲染内容交给外部服务」，模板 / 偏好 / 日志 / 重试一律在外发调度器；
因此协议边界必须只有「入参 + ChannelResult」，多一个能力就会把重试口径劈成两套。
"""

from __future__ import annotations

import dataclasses

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_notification.domains.notification.channels.base import (
    BaseMailChannel,
    BaseSmsChannel,
    ChannelResult,
)
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3421)


class _Mail(BaseMailChannel):
    """最小邮件通道实现（协议签名对齐）。"""

    async def send(self, *, recipient: str, subject: str, content: str, html: bool) -> ChannelResult:
        """回固定成功结果。

        Args:
            recipient: 收件邮箱。
            subject: 主题。
            content: 正文。
            html: 是否 HTML。

        Returns:
            ChannelResult: 成功结果。
        """
        assert (recipient, subject, content, html) == ("a@b.c", "s", "c", True)
        return ChannelResult(delivered=True)


class _Sms(BaseSmsChannel):
    """最小短信通道实现（协议签名对齐）。"""

    async def send(
        self,
        *,
        phone: str,
        provider_template_id: str,
        params: ConcurrentStableDict[str, str],
        param_keys: ConcurrentStableList[str],
    ) -> ChannelResult:
        """回固定失败结果。

        Args:
            phone: 手机号。
            provider_template_id: 厂商模板 ID。
            params: 参数。
            param_keys: 参数顺序。

        Returns:
            ChannelResult: 失败结果。
        """
        assert (phone, provider_template_id) == ("13800000000", "100001")
        assert list(param_keys) == ["code"]
        assert params["code"] == "1234"
        return ChannelResult(delivered=False, error="模拟失败", retryable=False)


class TestProtocols(ServiceUnitCase):
    """两个协议的抽象性与实现可调用性。"""

    def test_abstract_ports_cannot_instantiate(self) -> None:
        """未实现的类不能实例化（避免「忘了实现 send」静默上线）。"""
        with pytest.raises(TypeError):
            BaseMailChannel()  # pyright: ignore[reportAbstractUsage]
        with pytest.raises(TypeError):
            BaseSmsChannel()  # pyright: ignore[reportAbstractUsage]

    async def test_implementations_round_trip(self) -> None:
        """实现类按协议签名收发（结果对象原样返回）。"""
        mail = await _Mail().send(recipient="a@b.c", subject="s", content="c", html=True)
        sms = await _Sms().send(
            phone="13800000000",
            provider_template_id="100001",
            params=ConcurrentStableDict({"code": "1234"}),
            param_keys=ConcurrentStableList(["code"]),
        )

        assert mail.delivered is True
        assert sms.delivered is False


class TestChannelResult(ServiceUnitCase):
    """结果值对象（默认可重试、不可变）。"""

    def test_defaults(self) -> None:
        """未给失败信息即「已送达」；可重试缺省 True（瞬时故障优先重试）。"""
        result = ChannelResult(delivered=True)

        assert result.provider_message_id is None
        assert result.error is None
        assert result.retryable is True

    def test_frozen(self) -> None:
        """通道结果不可变（避免下游改状态导致重试判定漂移）。"""
        result = ChannelResult(delivered=False, error="x")

        with pytest.raises(dataclasses.FrozenInstanceError):
            result.retryable = True  # pyright: ignore[reportAttributeAccessIssue]

"""出站能力域缺省实现（Kiwi 2936）。

为什么钉住：占位实现必须**不外呼**。若占位 HTTP 客户端真的发起请求，开发环境的自动化会打到外部系统；
若占位 Webhook 返回失败，未接入系统集成的产品会把「没配集成」误报成「投递失败」。
"""

from __future__ import annotations

import pytest

from bms_core.core.capability import BaseNullObject
from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.outbound.null import NullHttpClient, NullWebhookSender
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2936)


class TestNullHttpClient(UnitCase):
    """占位 HTTP 客户端：恒 200 空响应。"""

    async def test_returns_empty_success_without_call(self) -> None:
        """任何方法 / 地址都返回 200、空响应头、空字节体。"""
        client = NullHttpClient()

        response = await client.request("POST", "https://example.com/api", content=b"{}", timeout=1)

        assert response.status_code == 200
        assert dict(response.headers) == {}
        assert response.content == b""
        assert isinstance(client, BaseNullObject)


class TestNullWebhookSender(UnitCase):
    """占位 Webhook 发送器：恒投递成功。"""

    async def test_returns_delivered_once(self) -> None:
        """恒返回成功且尝试次数为 1（不重试、不外呼）。"""
        sender = NullWebhookSender()

        result = await sender.send("https://example.com/hook", ConcurrentStableDict({"a": 1}), secret="s")

        assert result.delivered is True
        assert (result.status_code, result.attempts) == (200, 1)
        assert isinstance(sender, BaseNullObject)

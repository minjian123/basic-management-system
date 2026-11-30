"""通知发送缺省实现（Kiwi 2932）。

为什么钉住：占位通知器恒定返回成功（`delivered=True` + 固定占位消息 id），供未接入真实渠道的产品装配。
它不得因为渠道不同而返回不同结果——否则「开发环境能发、生产环境发不出」的差异会隐藏到上线后才暴露。
"""

from __future__ import annotations

import pytest

from bms_core.core.capability import BaseNullObject
from bms_core.notify.base import NULL_MESSAGE_ID, NotificationMessage, NotifyChannel, SendResult
from bms_core.notify.null import NullNotifier
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2932)


class TestNullNotifier(UnitCase):
    """占位通知器：任意渠道恒成功。"""

    async def test_every_channel_reports_delivered(self) -> None:
        """三渠道都返回成功且消息 id 固定。"""
        notifier = NullNotifier()

        for channel in NotifyChannel:
            result = await notifier.send(NotificationMessage(channel=channel, recipient="target", content="正文"))

            assert isinstance(result, SendResult)
            assert result.delivered is True
            assert result.message_id == NULL_MESSAGE_ID
            assert result.detail is None

    async def test_is_null_object(self) -> None:
        """占位实现继承缺省对象标识。"""
        assert isinstance(NullNotifier(), BaseNullObject)

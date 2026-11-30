"""通知发送跨服务实现与降级（Kiwi 2931）。

为什么钉住：权威侧是 notification 服务（模板 / 日志 / 渠道 / 异步作业 / 重试全在其内）。
三处判据错了会给出「假成功」或「假失败」：
① 站内信必须由本服务自己落库，HTTP 通知器不能接（否则站内信永远发不出去）；
② 云短信只接受厂商已审核模板，缺 `template_code` 必须直接判未送达，不能发起调用（会被云厂商拒绝并计费）；
③ 服务不可达 / 非 2xx / 响应体非法一律 `delivered=False`，由调用方按既有语义返回 503，不得抛错穿透。
"""

# pyright: reportPrivateUsage=false, reportArgumentType=false

from __future__ import annotations

import json
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.core.exceptions import ServiceUnavailableError
from bms_core.notify.base import NotificationMessage, NotifyChannel
from bms_core.notify.http import INTERNAL_SEND_PATH, NOTIFICATION_SERVICE, HttpNotifier
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest, ServiceResponse
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2931)

_INVALID_PAYLOADS: ConcurrentStableList[object] = ConcurrentStableList(
    [
        [1, 2],
        {"data": []},
        {"data": {"log_id": 1, "status": "pending"}},
        {"data": {"log_id": "l"}},
    ]
)
"""响应体非法样本（非对象 / 缺 data / 字段类型不对）。"""


class _RecordingServiceClient(BaseServiceClient):
    """服务间调用替身：记录请求并回预设响应 / 抛预设异常（业务端口替身，非引擎 / 会话替身）。"""

    auto_register = False
    plugin_name = "recording"

    def __init__(self, *, response: ServiceResponse | None = None, error: Exception | None = None) -> None:
        """初始化。

        Args:
            response: 预设响应。
            error: 预设异常（非空则调用即抛）。
        """
        self.response = response
        self.error = error
        self.calls: ConcurrentStableList[ServiceRequest] = ConcurrentStableList()

    async def call(self, request: ServiceRequest) -> ServiceResponse:
        """记录请求并回预设结果。

        Args:
            request: 调用请求。

        Returns:
            ServiceResponse: 预设响应。

        Raises:
            Exception: 预设异常（若有）。
        """
        self.calls.add(request)
        if self.error is not None:
            raise self.error
        assert self.response is not None
        return self.response


def _response(body: object, *, status_code: int = 200) -> ServiceResponse:
    """构造 JSON 响应。

    Args:
        body: 可序列化响应体。
        status_code: 状态码。

    Returns:
        ServiceResponse: 响应。
    """
    return ServiceResponse(status_code=status_code, content=json.dumps(body).encode("utf-8"))


def _message(
    channel: NotifyChannel = NotifyChannel.EMAIL,
    *,
    recipient: str = "a@example.com",
    content: str = "正文",
    title: str = "",
    template_code: str | None = None,
    params: ConcurrentStableFrozenDict[str, str] | None = None,
    biz_type: str | None = None,
    biz_id: str | None = None,
) -> NotificationMessage:
    """构造通知消息。

    Args:
        channel: 渠道。
        recipient: 收件目标。
        content: 正文。
        title: 标题。
        template_code: 短信模板 code。
        params: 模板参数。
        biz_type: 业务类型。
        biz_id: 业务标识。

    Returns:
        NotificationMessage: 消息。
    """
    return NotificationMessage(
        channel=channel,
        recipient=recipient,
        content=content,
        title=title,
        template_code=template_code,
        params=params,
        biz_type=biz_type,
        biz_id=biz_id,
    )


class TestGuardBranches(UnitCase):
    """两个本地闸门：站内信不接、短信必须带模板。"""

    async def test_inbox_channel_is_rejected_without_call(self) -> None:
        """站内信由本服务落库推送，HTTP 通知器直接拒发且不外呼。"""
        client = _RecordingServiceClient(response=_response({"data": {"log_id": "l", "status": "pending"}}))

        result = await HttpNotifier(client=client).send(_message(NotifyChannel.INBOX, recipient="42"))

        assert result.delivered is False
        assert result.detail == "通知器不支持站内信渠道"
        assert not list(client.calls)

    async def test_sms_without_template_is_rejected_without_call(self) -> None:
        """短信缺模板 code 直接判未送达（不发起会被云厂商拒绝的调用）。"""
        client = _RecordingServiceClient(response=_response({"data": {"log_id": "l", "status": "pending"}}))

        result = await HttpNotifier(client=client).send(
            _message(NotifyChannel.SMS, recipient="13800000000", content="验证码")
        )

        assert result.delivered is False
        assert result.detail == "短信发送必须提供 template_code"
        assert not list(client.calls)


class TestAccepted(UnitCase):
    """受理路径：请求体口径与响应解析。"""

    async def test_pending_response_is_accepted(self) -> None:
        """`status=pending` 表示已受理（异步发送），回执 id 取日志主键。"""
        client = _RecordingServiceClient(response=_response({"data": {"log_id": "log-9", "status": "pending"}}))
        message = NotificationMessage(
            channel=NotifyChannel.SMS,
            recipient="13800000000",
            content="验证码",
            title="登录",
            template_code="sms_captcha",
            params=ConcurrentStableFrozenDict({"code": "123456"}),
            biz_type="auth",
            biz_id="7",
        )

        result = await HttpNotifier(client=client).send(message)

        assert result.delivered is True
        assert (result.message_id, result.detail) == ("log-9", "accepted")
        request = next(iter(client.calls))
        assert (request.service, request.method, request.path) == (NOTIFICATION_SERVICE, "POST", INTERNAL_SEND_PATH)
        body = dict(cast("Any", request.json_body))
        assert body == {
            "channel": "sms",
            "recipient": "13800000000",
            "title": "登录",
            "content": "验证码",
            "template_code": "sms_captcha",
            "params": {"code": "123456"},
            "biz_type": "auth",
            "biz_id": "7",
            "transactional": True,
        }

    async def test_empty_params_serialize_as_object(self) -> None:
        """无模板参数时传空对象（服务端按统一载荷解析）。"""
        client = _RecordingServiceClient(response=_response({"data": {"log_id": "log-1", "status": "pending"}}))

        await HttpNotifier(client=client).send(_message())

        assert dict(cast("Any", next(iter(client.calls)).json_body))["params"] == {}

    async def test_non_pending_status_is_not_accepted(self) -> None:
        """受理状态不是 pending 时判未送达，但仍回执日志 id（便于排障）。"""
        client = _RecordingServiceClient(response=_response({"data": {"log_id": "log-2", "status": "failed"}}))

        result = await HttpNotifier(client=client).send(_message())

        assert result.delivered is False
        assert result.message_id == "log-2"
        assert result.detail == "发送请求未受理（failed）"


class TestDegrade(UnitCase):
    """失败路径：降级而非抛错。"""

    async def test_unavailable_service_degrades(self) -> None:
        """服务不可达判未送达（细节可读，调用方据此回 503）。"""
        client = _RecordingServiceClient(error=ServiceUnavailableError("down"))

        result = await HttpNotifier(client=client).send(_message())

        assert result.delivered is False
        assert result.detail == "通知发送服务不可达"

    async def test_non_2xx_degrades_with_status(self) -> None:
        """非 2xx 判未送达并带上状态码。"""
        client = _RecordingServiceClient(response=_response({"data": {}}, status_code=502))

        result = await HttpNotifier(client=client).send(_message())

        assert result.delivered is False
        assert result.detail == "通知发送服务返回 502"

    async def test_illegal_payloads_degrade(self) -> None:
        """响应体非对象 / 缺 data / 字段类型不对，一律判响应非法。"""
        for body in _INVALID_PAYLOADS:
            client = _RecordingServiceClient(response=_response(body))

            result = await HttpNotifier(client=client).send(_message())

            assert result.delivered is False
            assert result.detail == "通知发送服务响应非法"

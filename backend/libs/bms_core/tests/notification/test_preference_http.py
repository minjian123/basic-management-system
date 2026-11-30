"""通知偏好跨服务读取与降级（Kiwi 2925）。

为什么钉住：偏好权威侧是 platform 服务（`sys_user_preference` + `sys_user.timezone`），通知服务不直连其库。
跨服务读取的**所有失败都必须降级成默认偏好**（全渠道开启、无免打扰）——若失败抛错或当成「全关」，
一次网络抖动就会让用户永久收不到通知，且故障面板上只看到「没有通知」。
响应体解析同样要宽进：未知渠道键与非布尔值忽略、缺键按开启、免打扰字段类型不对就关闭。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false

from __future__ import annotations

import json
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.core.exceptions import ServiceUnavailableError
from bms_core.notification.preference_http import (
    NOTIFY_PREFERENCE_SERVICE,
    PREFERENCE_RESOLVE_PATH,
    HttpNotificationPreferenceStore,
    _parse_channels,
    _parse_dnd,
    _parse_payload,
)
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest, ServiceResponse
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2925)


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


class TestLoad(UnitCase):
    """读取编排：契约调用 + 失败降级。"""

    async def test_requests_batch_resolve_and_parses_preference(self) -> None:
        """按用户批量取两个偏好键与用户时区，解析成通知偏好。"""
        client = _RecordingServiceClient(
            response=_response(
                {
                    "data": {
                        "values": {
                            "notify.channels": {"inbox": False, "email": "非法值", "unknown": True},
                            "notify.dnd": {"enabled": True, "start": "22:00", "end": "06:00"},
                        },
                        "timezone": "Asia/Shanghai",
                    }
                }
            )
        )

        preference = await HttpNotificationPreferenceStore(client=client).load(42)

        assert preference.channel_enabled("inbox") is False
        assert preference.channel_enabled("email") is True
        assert preference.dnd_enabled is True
        assert (preference.dnd_start, preference.dnd_end) == ("22:00", "06:00")
        assert preference.timezone == "Asia/Shanghai"
        request = next(iter(client.calls))
        assert (request.service, request.method, request.path) == (
            NOTIFY_PREFERENCE_SERVICE,
            "POST",
            PREFERENCE_RESOLVE_PATH,
        )
        body = dict(cast("Any", request.json_body))
        assert body["user_id"] == "42"
        assert list(body["keys"]) == ["notify.channels", "notify.dnd"]

    async def test_unavailable_service_degrades_to_default(self) -> None:
        """服务不可达降级为默认偏好（不抛业务错）。"""
        client = _RecordingServiceClient(error=ServiceUnavailableError("down"))

        preference = await HttpNotificationPreferenceStore(client=client).load(7)

        assert dict(preference.channels) == {"inbox": True, "email": True, "sms": True}
        assert preference.dnd_enabled is False

    async def test_non_2xx_degrades_to_default(self) -> None:
        """非 2xx 响应降级为默认偏好。"""
        client = _RecordingServiceClient(response=_response({"data": {}}, status_code=503))

        preference = await HttpNotificationPreferenceStore(client=client).load(7)

        assert preference.channel_enabled("inbox") is True
        assert preference.dnd_enabled is False


class TestPayloadParsing(UnitCase):
    """响应体解析：宽进 + 非法即回落。"""

    def test_non_mapping_payload_degrades(self) -> None:
        """响应体不是对象即默认偏好。"""
        preference = _parse_payload([1, 2, 3])

        assert dict(preference.channels) == {"inbox": True, "email": True, "sms": True}

    def test_missing_data_object_degrades(self) -> None:
        """`data` 不是对象即默认偏好。"""
        preference = _parse_payload({"data": []})

        assert preference.dnd_enabled is False
        assert preference.timezone is None

    def test_missing_values_opens_all_channels(self) -> None:
        """没有 `values` 时渠道全开、免打扰关闭。"""
        preference = _parse_payload({"data": {}})

        assert dict(preference.channels) == {"inbox": True, "email": True, "sms": True}
        assert (preference.dnd_enabled, preference.dnd_start, preference.dnd_end) == (False, "00:00", "00:00")
        assert preference.timezone is None

    def test_blank_timezone_is_none(self) -> None:
        """时区为空串按未配置处理。"""
        assert _parse_payload({"data": {"timezone": ""}}).timezone is None
        assert _parse_payload({"data": {"timezone": 123}}).timezone is None

    def test_channels_ignore_unknown_and_non_boolean(self) -> None:
        """未知渠道键与非布尔值都忽略，缺键仍开启。"""
        channels = _parse_channels(ConcurrentStableDict({"inbox": False, "sms": "off", "wechat": True}))

        assert dict(channels) == {"inbox": False, "email": True, "sms": True}

    def test_channels_non_object_opens_all(self) -> None:
        """渠道配置不是对象时按缺省全开。"""
        assert dict(_parse_channels("bad")) == {"inbox": True, "email": True, "sms": True}

    def test_dnd_non_object_disables(self) -> None:
        """免打扰配置不是对象即关闭。"""
        assert _parse_dnd("bad") == (False, "00:00", "00:00")

    def test_dnd_illegal_field_types_disable(self) -> None:
        """enabled / start / end 任一类型不对即整体关闭（不半开）。"""
        assert _parse_dnd({"start": "22:00", "end": "06:00"}) == (False, "00:00", "00:00")
        assert _parse_dnd({"enabled": True, "start": 2200, "end": "06:00"}) == (False, "00:00", "00:00")
        assert _parse_dnd({"enabled": True, "start": "22:00", "end": 600}) == (False, "00:00", "00:00")

    def test_dnd_well_formed_passes_through(self) -> None:
        """字段齐全且类型正确时原样返回。"""
        assert _parse_dnd({"enabled": True, "start": "22:00", "end": "06:00"}) == (True, "22:00", "06:00")
        assert _parse_dnd(ConcurrentStableFrozenDict({"enabled": False, "start": "00:00", "end": "00:00"})) == (
            False,
            "00:00",
            "00:00",
        )

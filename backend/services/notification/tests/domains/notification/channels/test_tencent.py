"""腾讯云短信通道：TC3 签名、手机号归一、模板参数顺序与七类响应分流。

腾讯按**数组顺序**下发模板参数，顺序错即内容错位（验证码进到分钟位），因此参数顺序在这里
单独锁定；失败按厂商错误码分类可重试（限流 / 内部错误 / 服务不可用）与不可重试（模板 / 签名）。
外部调用一律用 `httpx.MockTransport` 传输层替身，不打真网络。
"""

# 本文件断言 MockTransport 捕获的原始 JSON / 请求头（值类型由服务端响应决定），并直调签名与归一助手，
# 故放开下标、私有使用与成员类型判定。
# pyright: reportIndexIssue=false, reportPrivateUsage=false, reportUnknownMemberType=false

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import TencentSmsSettings
from bms_notification.domains.notification.channels.tencent import (
    TencentSmsChannel,
    _normalize_phone,
    _signed_headers,
)
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3423)

_PARAMS: ConcurrentStableDict[str, str] = ConcurrentStableDict({"code": "1234", "minutes": "5"})
_KEYS: ConcurrentStableList[str] = ConcurrentStableList(["code", "minutes"])


def _settings(
    *,
    secret_id: str = "AKID-test",
    secret_key: str = "secret-test",
    sdk_app_id: str = "1400000000",
    sign_name: str = "BMS",
    **changes: Any,
) -> TencentSmsSettings:
    """构造腾讯云短信配置（凭据显式给出，避免读到本机环境）。

    Args:
        secret_id: SecretId。
        secret_key: SecretKey。
        sdk_app_id: 短信应用 ID。
        sign_name: 短信签名。
        **changes: 覆盖其余字段。

    Returns:
        TencentSmsSettings: 配置。
    """
    return TencentSmsSettings(
        secret_id=secret_id,
        secret_key=secret_key,
        sdk_app_id=sdk_app_id,
        sign_name=sign_name,
        **changes,
    )


class _TencentCase(ServiceUnitCase):
    """通道用例共用：注入 MockTransport 并发送一条模板短信。"""

    async def send(self, handler: Callable[[httpx.Request], httpx.Response], **changes: Any):
        """用传输层替身发一条短信。

        Args:
            handler: MockTransport 处理函数。
            **changes: 覆盖配置字段。

        Returns:
            object: `ChannelResult`。
        """
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            channel = TencentSmsChannel(_settings(**changes), client=client)
            return await channel.send(
                phone="13800000000", provider_template_id="100001", params=_PARAMS, param_keys=_KEYS
            )
        finally:
            await client.aclose()


class TestNotConfigured(_TencentCase):
    """凭据缺失即短路（不可重试）。"""

    async def test_missing_credentials(self) -> None:
        """缺 SecretId / SdkAppId / 签名时不发请求、判不可重试。"""

        def _never(request: httpx.Request) -> httpx.Response:  # pragma: no cover - 不该被调用
            raise AssertionError(f"不该发请求：{request.url}")

        result = await self.send(_never, secret_id="")

        assert result.delivered is False
        assert result.retryable is False
        assert "未配置" in (result.error or "")


class TestRequestShape(_TencentCase):
    """请求形体（手机号 / 参数顺序 / 签名头）。"""

    async def test_body_and_headers(self) -> None:
        """手机号补 `+86`、参数按 `param_keys` 顺序、TC3 签名头齐备。"""
        captured: ConcurrentStableDict[str, object] = ConcurrentStableDict()

        def _handler(request: httpx.Request) -> httpx.Response:
            captured["body"] = json.loads(request.content.decode("utf-8"))
            captured["headers"] = dict(request.headers)
            return httpx.Response(200, json={"Response": {"SendStatusSet": [{"Code": "Ok", "SerialNo": "serial-1"}]}})

        result = await self.send(_handler)
        body = captured["body"]
        headers = captured["headers"]

        assert result.delivered is True
        assert result.provider_message_id == "serial-1"
        assert body["PhoneNumberSet"] == ["+8613800000000"]
        assert body["TemplateParamSet"] == ["1234", "5"]
        assert body["TemplateId"] == "100001"
        assert body["SignName"] == "BMS"
        assert headers["x-tc-action"] == "SendSms"
        assert headers["authorization"].startswith("TC3-HMAC-SHA256 Credential=AKID-test/")


class TestResponseBranches(_TencentCase):
    """七类响应分流。"""

    async def test_server_error_retryable(self) -> None:
        """HTTP 5xx 判可重试（服务端瞬时故障）。"""
        result = await self.send(lambda request: httpx.Response(503))

        assert result.retryable is True
        assert "服务不可用" in (result.error or "")

    async def test_non_json_body(self) -> None:
        """响应非 JSON 判可重试（网关错误页等）。"""
        result = await self.send(lambda request: httpx.Response(200, text="<html>"))

        assert result.retryable is True
        assert "非 JSON" in (result.error or "")

    async def test_payload_not_object(self) -> None:
        """顶层不是对象判非法。"""
        result = await self.send(lambda request: httpx.Response(200, json=["oops"]))

        assert result.delivered is False
        assert "响应非法" in (result.error or "")

    async def test_missing_response_object(self) -> None:
        """缺 `Response` 对象判非法。"""
        result = await self.send(lambda request: httpx.Response(200, json={"Other": {}}))

        assert result.delivered is False
        assert "响应非法" in (result.error or "")

    async def test_error_code_retryable(self) -> None:
        """限流类错误码可重试。"""
        result = await self.send(
            lambda request: httpx.Response(
                200, json={"Response": {"Error": {"Code": "RequestLimitExceeded", "Message": "too many"}}}
            )
        )

        assert result.retryable is True
        assert "RequestLimitExceeded" in (result.error or "")

    async def test_error_code_not_retryable(self) -> None:
        """模板 / 签名类错误码不可重试。"""
        result = await self.send(
            lambda request: httpx.Response(
                200, json={"Response": {"Error": {"Code": "FailedOperation.TemplateIncorrect", "Message": "bad"}}}
            )
        )

        assert result.retryable is False

    async def test_status_item_failed(self) -> None:
        """`SendStatusSet` 首条非 Ok 时按码分类。"""
        result = await self.send(
            lambda request: httpx.Response(
                200, json={"Response": {"SendStatusSet": [{"Code": "LimitExceeded", "Message": "limit"}]}}
            )
        )

        assert result.delivered is False
        assert result.retryable is True
        assert "LimitExceeded" in (result.error or "")

    async def test_missing_status_set(self) -> None:
        """缺发送状态判可重试（无法确认是否受理）。"""
        result = await self.send(lambda request: httpx.Response(200, json={"Response": {}}))

        assert result.delivered is False
        assert "缺少发送状态" in (result.error or "")

    async def test_transport_error_retryable(self) -> None:
        """传输层异常记可重试。"""

        def _raise(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=request)

        result = await self.send(_raise)

        assert result.retryable is True
        assert "请求失败" in (result.error or "")

    async def test_real_client_path_when_not_injected(self) -> None:
        """未注入客户端时自建连接（指向本机关闭端口即快速失败，仍判可重试）。"""
        channel = TencentSmsChannel(_settings(endpoint="http://127.0.0.1:9/"))

        result = await channel.send(
            phone="13800000000", provider_template_id="100001", params=_PARAMS, param_keys=_KEYS
        )

        assert result.delivered is False
        assert result.retryable is True


class TestHelpers(ServiceUnitCase):
    """签名与手机号归一的纯函数口径。"""

    def test_phone_normalization(self) -> None:
        """三种写法统一 `+86` 前缀。"""
        assert _normalize_phone("13800000000") == "+8613800000000"
        assert _normalize_phone("8613800000000") == "+8613800000000"
        assert _normalize_phone("+8613800000000") == "+8613800000000"
        assert _normalize_phone(" 138 0000 0000 ") == "+8613800000000"
        assert _normalize_phone("138-0000-0000") == "+8613800000000"

    def test_signature_is_deterministic(self) -> None:
        """同一输入同一时刻签名一致；无 netloc 的端点回落默认主机。"""
        first = _signed_headers(
            '{"a":1}',
            secret_id="id",
            secret_key="key",
            timestamp=1700000000,
            region="ap-guangzhou",
            endpoint="https://sms.tencentcloudapi.com",
        )
        second = _signed_headers(
            '{"a":1}',
            secret_id="id",
            secret_key="key",
            timestamp=1700000000,
            region="ap-guangzhou",
            endpoint="https://sms.tencentcloudapi.com",
        )
        fallback = _signed_headers(
            '{"a":1}',
            secret_id="id",
            secret_key="key",
            timestamp=1700000000,
            region="ap-guangzhou",
            endpoint="sms.tencentcloudapi.com",
        )

        assert first == second
        assert first["Host"] == "sms.tencentcloudapi.com"
        assert fallback["Host"] == "sms.tencentcloudapi.com"
        assert first["X-TC-Timestamp"] == "1700000000"


class TestStatusItemShape(_TencentCase):
    """`SendStatusSet` 首条不是对象时按「缺少发送状态」处理。"""

    async def test_first_status_not_object(self) -> None:
        """首条状态为字符串：不猜结果，按可重试失败。"""
        result = await self.send(lambda request: httpx.Response(200, json={"Response": {"SendStatusSet": ["oops"]}}))

        assert result.delivered is False
        assert "缺少发送状态" in (result.error or "")

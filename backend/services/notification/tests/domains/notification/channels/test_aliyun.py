"""阿里云短信通道：RPC 签名、手机号归一、表单参数与六类响应分流。

阿里云按**参数名**下发模板变量（顺序不敏感，但缺键即空串），签名是 HMAC-SHA1 的 RPC 规范；
失败按错误码分类可重试（限流 / 系统错误 / 服务不可用）与不可重试（模板 / 签名）。
外部调用一律用 `httpx.MockTransport` 传输层替身，不打真网络。
"""

# 本文件断言 MockTransport 捕获的表单参数（值类型由响应决定），并直调签名 / 编码 / 归一助手，
# 故放开下标与私有使用判定。
# pyright: reportIndexIssue=false, reportPrivateUsage=false

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import AliyunSmsSettings
from bms_notification.domains.notification.channels.aliyun import (
    AliyunSmsChannel,
    _normalize_phone,
    _percent_encode,
    _sign,
)
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3424)

_PARAMS: ConcurrentStableDict[str, str] = ConcurrentStableDict({"code": "1234"})
_KEYS: ConcurrentStableList[str] = ConcurrentStableList(["code"])


def _settings(
    *,
    access_key_id: str = "AK-test",
    access_key_secret: str = "secret-test",
    sign_name: str = "BMS",
    **changes: Any,
) -> AliyunSmsSettings:
    """构造阿里云短信配置（凭据显式给出，避免读到本机环境）。

    Args:
        access_key_id: AccessKeyId。
        access_key_secret: AccessKeySecret。
        sign_name: 短信签名。
        **changes: 覆盖其余字段。

    Returns:
        AliyunSmsSettings: 配置。
    """
    return AliyunSmsSettings(
        access_key_id=access_key_id,
        access_key_secret=access_key_secret,
        sign_name=sign_name,
        **changes,
    )


class _AliyunCase(ServiceUnitCase):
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
            channel = AliyunSmsChannel(_settings(**changes), client=client)
            return await channel.send(
                phone="13800000000", provider_template_id="SMS_001", params=_PARAMS, param_keys=_KEYS
            )
        finally:
            await client.aclose()


class TestNotConfigured(_AliyunCase):
    """凭据缺失即短路（不可重试）。"""

    async def test_missing_credentials(self) -> None:
        """缺 AK / 签名时不发请求、判不可重试。"""

        def _never(request: httpx.Request) -> httpx.Response:  # pragma: no cover - 不该被调用
            raise AssertionError(f"不该发请求：{request.url}")

        result = await self.send(_never, access_key_id="")

        assert result.delivered is False
        assert result.retryable is False
        assert "未配置" in (result.error or "")


class TestRequestShape(_AliyunCase):
    """请求形体（表单字段 / 模板参数 / 签名）。"""

    async def test_form_fields_and_signature(self) -> None:
        """表单含 Action / 模板码 / 参数 JSON，签名非空且手机号已去 `+86`。"""
        captured: ConcurrentStableDict[str, object] = ConcurrentStableDict()

        def _handler(request: httpx.Request) -> httpx.Response:
            captured["form"] = parse_qs(request.content.decode("utf-8"))
            return httpx.Response(200, json={"Code": "OK", "BizId": "biz-1"})

        result = await self.send(_handler)
        form = captured["form"]

        assert result.delivered is True
        assert result.provider_message_id == "biz-1"
        assert form["Action"] == ["SendSms"]
        assert form["PhoneNumbers"] == ["13800000000"]
        assert form["TemplateCode"] == ["SMS_001"]
        assert form["TemplateParam"] == ['{"code":"1234"}']
        assert form["Signature"][0]


class TestResponseBranches(_AliyunCase):
    """六类响应分流。"""

    async def test_server_error_retryable(self) -> None:
        """HTTP 5xx 判可重试。"""
        result = await self.send(lambda request: httpx.Response(502))

        assert result.retryable is True
        assert "服务不可用" in (result.error or "")

    async def test_non_json_body(self) -> None:
        """响应非 JSON 判可重试。"""
        result = await self.send(lambda request: httpx.Response(200, text="oops"))

        assert result.delivered is False
        assert "非 JSON" in (result.error or "")

    async def test_payload_not_object(self) -> None:
        """顶层不是对象判非法。"""
        result = await self.send(lambda request: httpx.Response(200, json=["oops"]))

        assert result.delivered is False
        assert "响应非法" in (result.error or "")

    async def test_retryable_error_code(self) -> None:
        """限流类错误码可重试。"""
        result = await self.send(
            lambda request: httpx.Response(200, json={"Code": "isv.BUSINESS_LIMIT_CONTROL", "Message": "limit"})
        )

        assert result.delivered is False
        assert result.retryable is True
        assert "BUSINESS_LIMIT_CONTROL" in (result.error or "")

    async def test_non_retryable_error_code(self) -> None:
        """模板 / 签名类错误码不可重试。"""
        result = await self.send(
            lambda request: httpx.Response(200, json={"Code": "isv.SMS_TEMPLATE_ILLEGAL", "Message": "bad"})
        )

        assert result.retryable is False

    async def test_transport_error_retryable(self) -> None:
        """传输层异常记可重试。"""

        def _raise(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("refused", request=request)

        result = await self.send(_raise)

        assert result.retryable is True
        assert "请求失败" in (result.error or "")

    async def test_real_client_path_when_not_injected(self) -> None:
        """未注入客户端时自建连接（指向本机关闭端口即快速失败，仍判可重试）。"""
        channel = AliyunSmsChannel(_settings(endpoint="http://127.0.0.1:9/"))

        result = await channel.send(
            phone="13800000000", provider_template_id="SMS_001", params=_PARAMS, param_keys=_KEYS
        )

        assert result.delivered is False
        assert result.retryable is True


class TestHelpers(ServiceUnitCase):
    """签名、编码与手机号归一的纯函数口径。"""

    def test_phone_normalization(self) -> None:
        """去空格并去掉 `+86` 前缀（阿里云要求纯号码）。"""
        assert _normalize_phone("13800000000") == "13800000000"
        assert _normalize_phone("+8613800000000") == "13800000000"
        assert _normalize_phone(" 138 0000 0000 ") == "13800000000"

    def test_percent_encode_keeps_tilde(self) -> None:
        """RPC 规范：`~` 不编码，空格编码为 `%20`。"""
        assert _percent_encode("a b") == "a%20b"
        assert _percent_encode("~/x") == "~%2Fx"

    def test_signature_is_deterministic(self) -> None:
        """同一表单同一密钥签名一致（顺序按参数名排序后拼接）。"""
        first: ConcurrentStableDict[str, str] = ConcurrentStableDict({"B": "2", "A": "1"})
        second: ConcurrentStableDict[str, str] = ConcurrentStableDict({"A": "1", "B": "2"})

        assert _sign(first, secret="k") == _sign(second, secret="k")

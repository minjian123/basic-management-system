"""收件人解析：经平台用户只读出口取邮箱 / 手机号 / 语言，四类异常一律 10007。

外发是否成立取决于「有没有地址」：出口不可达时**不能**当成「用户没填地址」静默降级，
必须区分「不可达（10007）」与「用户不存在（回全空）」——前者要告警，后者是业务事实。
"""

# 本文件断言下游请求体的可选字段（`json_body` 可空），故放开下标判定。
# pyright: reportOptionalSubscript=false, reportArgumentType=false

from __future__ import annotations

import pytest

from bms_core.core.exceptions import ServiceUnavailableError
from bms_core.servicecall.base import ServiceResponse
from bms_notification.domains.notification.services.recipient import (
    PLATFORM_USER_QUERY_PATH,
    RecipientInfo,
    RecipientResolver,
)
from tests_support.notification import StubServiceClient
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3435)


class TestResolve(ServiceUnitCase):
    """正常解析。"""

    async def test_parses_first_row(self) -> None:
        """取首行的邮箱 / 手机号 / 语言，并带会话租户位。"""
        client = StubServiceClient(
            payload={
                "code": 0,
                "data": {"list": [{"email": "a@example.com", "phone": "13800000000", "locale": "en-US"}]},
            }
        )
        resolver = RecipientResolver(client)  # pyright: ignore[reportArgumentType]

        info = await resolver.resolve(1001)

        assert info == RecipientInfo(email="a@example.com", phone="13800000000", locale="en-US")
        request = client.requests[0]
        assert request.service == "platform"
        assert request.path == PLATFORM_USER_QUERY_PATH
        assert request.json_body["ids"] == ["1001"]

    async def test_empty_list_returns_blank_info(self) -> None:
        """用户不存在（空清单）回全空，不报错。"""
        resolver = RecipientResolver(  # pyright: ignore[reportArgumentType]
            StubServiceClient(payload={"code": 0, "data": {"list": []}})
        )

        assert await resolver.resolve(1001) == RecipientInfo()

    async def test_blank_fields_become_none(self) -> None:
        """空串按「没填」处理（空地址不得进厂商接口）。"""
        resolver = RecipientResolver(  # pyright: ignore[reportArgumentType]
            StubServiceClient(payload={"code": 0, "data": {"list": [{"email": "", "phone": "", "locale": ""}]}})
        )

        assert await resolver.resolve(1001) == RecipientInfo()


class TestFailures(ServiceUnitCase):
    """四类异常（非 2xx / 非对象 / 缺 data / 行非对象）。"""

    async def test_non_2xx_raises(self) -> None:
        """非 2xx 按 10007（不可当成「没有地址」）。"""
        resolver = RecipientResolver(StubServiceClient(status_code=503))  # pyright: ignore[reportArgumentType]

        with pytest.raises(ServiceUnavailableError) as exc:
            await resolver.resolve(1001)

        assert exc.value.code == 10007

    async def test_payload_not_mapping(self) -> None:
        """响应体不是 JSON 对象即判非法。"""
        resolver = RecipientResolver(StubServiceClient(payload=["oops"]))  # pyright: ignore[reportArgumentType]

        with pytest.raises(ServiceUnavailableError):
            await resolver.resolve(1001)

    async def test_missing_data_object(self) -> None:
        """缺 `data` 对象即判非法。"""
        resolver = RecipientResolver(StubServiceClient(payload={"code": 0}))  # pyright: ignore[reportArgumentType]

        with pytest.raises(ServiceUnavailableError):
            await resolver.resolve(1001)

    async def test_row_not_mapping(self) -> None:
        """清单首行不是对象即判非法（半截数据不能猜）。"""
        resolver = RecipientResolver(  # pyright: ignore[reportArgumentType]
            StubServiceClient(payload={"code": 0, "data": {"list": ["oops"]}})
        )

        with pytest.raises(ServiceUnavailableError):
            await resolver.resolve(1001)

    async def test_client_error_propagates(self) -> None:
        """客户端自身抛服务不可用时原样上抛（由调用方决定降级）。"""
        resolver = RecipientResolver(  # pyright: ignore[reportArgumentType]
            StubServiceClient(error=ServiceUnavailableError("平台不可达"))
        )

        with pytest.raises(ServiceUnavailableError):
            await resolver.resolve(1001)

    async def test_payload_none_is_invalid(self) -> None:
        """空响应体按非法（`payload()` 解析不出对象）。"""
        resolver = RecipientResolver(  # pyright: ignore[reportArgumentType]
            StubServiceClient(status_code=200, payload=None)
        )

        with pytest.raises(ServiceUnavailableError):
            await resolver.resolve(1001)


class TestResponseShape(ServiceUnitCase):
    """响应对象本身的口径（业务码非 0 不在本层判定）。"""

    def test_service_response_payload_round_trip(self) -> None:
        """响应体字节按 JSON 解出（收件人解析依赖此语义）。"""
        response = ServiceResponse(status_code=200, content=b'{"ok": true}')

        assert response.payload() == {"ok": True}
        assert ServiceResponse(status_code=200).payload() is None

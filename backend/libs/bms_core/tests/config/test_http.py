"""系统参数跨服务读出口（Kiwi 2761）：契约调用、租户透传、去重与四类降级。

为什么钉住：非 `platform` 服务不直连 `sys_config`，参数只能经这条 HTTP 出口取；出口必须
「取不到就返回空让调用方回落代码默认」，任何一处漏判（超时 / 非 2xx / 响应体非法）都会把
一次对端抖动变成表单页 500。
"""
# pyright: reportArgumentType=false, reportAssignmentType=false, reportAttributeAccessIssue=false, reportCallIssue=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportOperatorIssue=false, reportOptionalSubscript=false

from __future__ import annotations

import json

import pytest

from bms_core.config.http import CONFIG_RESOLVE_PATH, CONFIG_SERVICE_KEY, HttpConfigSource
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.context import get_current_tenant, reset_current_tenant, set_current_tenant
from bms_core.core.exceptions import ServiceUnavailableError
from bms_core.edge.headers import TENANT_ID_HEADER
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest, ServiceResponse
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2761)


class _RecordedClient(BaseServiceClient):
    """记录调用请求并按预设回包 / 抛错的客户端（不发起真实调用）。"""

    auto_register = False

    def __init__(self, *, status_code: int = 200, content: bytes = b"", raises: bool = False) -> None:
        self._status_code = status_code
        self._content = content
        self._raises = raises
        self.requests: ConcurrentStableList[ServiceRequest] = ConcurrentStableList()

    async def call(self, request: ServiceRequest) -> ServiceResponse:
        """记录请求并回包。"""
        self.requests.append(request)
        if self._raises:
            raise ServiceUnavailableError("平台侧不可达")
        return ServiceResponse(status_code=self._status_code, content=self._content)


def _payload(values: object, *, data_wrapped: bool = True) -> bytes:
    """构造统一响应体。

    Args:
        values: `values` 字段内容。
        data_wrapped: 是否包在 `data` 下（False 时直接给顶层结构）。

    Returns:
        bytes: JSON 字节。
    """
    body = {"data": {"values": values}} if data_wrapped else {"values": values}
    return json.dumps(body, ensure_ascii=False).encode("utf-8")


class TestGetMany(UnitCase):
    """批量取数主路径。"""

    async def test_returns_only_requested_existing_keys(self) -> None:
        """按契约调用、只回传被请求且有值的键（多余键丢弃）。"""
        client = _RecordedClient(content=_payload({"a.b": "1", "x.y": "9"}))
        source = HttpConfigSource(client=client)

        values = await source.get_many(ConcurrentStableList(("a.b", "c.d")))

        assert dict(values) == {"a.b": "1"}
        request = client.requests[0]
        assert (request.service, request.method, request.path) == (
            CONFIG_SERVICE_KEY,
            "POST",
            CONFIG_RESOLVE_PATH,
        )
        assert request.json_body is not None

    async def test_deduplicates_and_drops_blank_keys(self) -> None:
        """入参去重并丢弃空键（空键不进契约请求）。"""
        client = _RecordedClient(content=_payload({"a.b": "1"}))
        source = HttpConfigSource(client=client)

        await source.get_many(ConcurrentStableList(("a.b", "a.b", "")))

        body = client.requests[0].json_body
        assert body is not None
        assert list(body["keys"]) == ["a.b"]

    async def test_empty_input_skips_call(self) -> None:
        """全空入参直接返回空映射（不发起调用）。"""
        client = _RecordedClient()
        source = HttpConfigSource(client=client)

        assert dict(await source.get_many(ConcurrentStableList(("",)))) == {}
        assert list(client.requests) == []

    async def test_tenant_header_follows_context(self) -> None:
        """租户上下文存在时透传 `X-Tenant-Id`，不存在时不带该头。"""
        client = _RecordedClient(content=_payload({}))
        source = HttpConfigSource(client=client)

        await source.get_many(ConcurrentStableList(("a.b",)))
        assert TENANT_ID_HEADER not in client.requests[0].headers

        token = set_current_tenant("t-acme")
        try:
            await source.get_many(ConcurrentStableList(("a.b",)))
        finally:
            reset_current_tenant(token)

        assert client.requests[1].headers[TENANT_ID_HEADER] == "t-acme"
        assert get_current_tenant() is None


class TestDegrade(UnitCase):
    """四类降级：不可达 / 非 2xx / 响应体非法 / 结构缺层，一律空结果不抛错。"""

    async def test_unavailable_degrades_to_empty(self) -> None:
        """对端不可达返回空映射。"""
        source = HttpConfigSource(client=_RecordedClient(raises=True))

        assert dict(await source.get_many(ConcurrentStableList(("a.b",)))) == {}

    async def test_non_2xx_degrades_to_empty(self) -> None:
        """非 2xx 返回空映射（不解析响应体）。"""
        source = HttpConfigSource(client=_RecordedClient(status_code=503, content=_payload({"a.b": "1"})))

        assert dict(await source.get_many(ConcurrentStableList(("a.b",)))) == {}

    async def test_illegal_body_degrades_to_empty(self) -> None:
        """非 JSON 响应体 / 顶层不是对象时返回空映射。"""
        assert (
            dict(
                await HttpConfigSource(client=_RecordedClient(content=b"not-json")).get_many(
                    ConcurrentStableList(("a.b",))
                )
            )
            == {}
        )
        assert (
            dict(
                await HttpConfigSource(client=_RecordedClient(content=b"[1,2]")).get_many(
                    ConcurrentStableList(("a.b",))
                )
            )
            == {}
        )

    async def test_missing_data_layer_degrades_to_empty(self) -> None:
        """缺 `data` / 缺 `values` 层返回空映射。"""
        assert (
            dict(
                await HttpConfigSource(client=_RecordedClient(content=b'{"code":0}')).get_many(
                    ConcurrentStableList(("a.b",))
                )
            )
            == {}
        )
        assert (
            dict(
                await HttpConfigSource(client=_RecordedClient(content=b'{"data":{"values":[1]}}')).get_many(
                    ConcurrentStableList(("a.b",))
                )
            )
            == {}
        )

    async def test_values_outside_data_layer_is_rejected(self) -> None:
        """`values` 不在 `data` 下按契约非法处理（收紧后不再兼容旧结构）。"""
        source = HttpConfigSource(client=_RecordedClient(content=_payload({"a.b": "1"}, data_wrapped=False)))

        assert dict(await source.get_many(ConcurrentStableList(("a.b",)))) == {}

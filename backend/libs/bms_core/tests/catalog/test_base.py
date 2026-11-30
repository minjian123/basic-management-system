"""服务目录快照契约客户端（Kiwi 3062）。

为什么钉住：接库校验拿到的目录清单必须与平台登记逐字段一致——解析宽松会把缺字段的旧对端当成
「目录为空」放行（启动校验形同虚设），解析过严又会让旧版本对端无法启动。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false

from __future__ import annotations

import json

import pytest

from bms_core.catalog.base import (
    CATALOG_SERVICE_KEY,
    CATALOG_SNAPSHOT_PATH,
    fetch_catalog_snapshot,
)
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import ServiceUnavailableError
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest, ServiceResponse
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3062)


class _StubClient(BaseServiceClient):
    """按预设响应回包的服务间调用客户端（记录请求）。"""

    auto_register = False

    def __init__(self, *, status_code: int = 200, payload: object | None = None) -> None:
        """初始化。

        Args:
            status_code: 响应状态码。
            payload: 响应体（JSON 可序列化）。
        """
        self._status_code = status_code
        self._payload = payload
        self.requests: ConcurrentStableList[ServiceRequest] = ConcurrentStableList()

    async def call(self, request: ServiceRequest) -> ServiceResponse:
        """记录请求并返回预设响应。

        Args:
            request: 调用请求。

        Returns:
            ServiceResponse: 预设响应。
        """
        self.requests.add(request)
        content = b"" if self._payload is None else json.dumps(self._payload).encode("utf-8")
        return ServiceResponse(status_code=self._status_code, content=content)


_BASE_ROW = {
    "module_key": "platform",
    "name": "平台服务",
    "table_prefix": "platform_",
    "event_domain": "platform",
    "errcode_segment": "platform",
    "service_key": "platform",
    "business_code": None,
    "service_group": "foundation",
    "build_batch": 1,
    "service_version": "0.1.0",
    "contract_version": "0.1.0",
    "product_key": None,
    "status": "enabled",
}
"""完整目录行的缺省字段（类型与 ModuleRecord 对齐；JSON 形态的内置字典）。"""


def _row(*, omit: str = "", **overrides: object) -> object:
    """构造一条完整目录行（JSON 形态的内置字典，缺省字段与 ModuleRecord 对齐）。

    Args:
        omit: 需要省略的字段名（模拟旧对端缺列）。
        **overrides: 字段覆盖。

    Returns:
        object: 目录行（内置字典）。
    """
    row = {**_BASE_ROW, **overrides}
    if omit:
        row.pop(omit)
    return row


class TestFetchCatalogSnapshot(UnitCase):
    """契约调用与响应解析。"""

    async def test_success_maps_rows(self) -> None:
        """成功：按行映射为登记记录，可选字段缺省为 False。"""
        client = _StubClient(payload={"code": 0, "data": [_row()]})

        records = await fetch_catalog_snapshot(client)

        assert len(records) == 1
        record = records[0]
        assert record.module_key == "platform"
        assert record.table_prefix == "platform_"
        assert record.tenant_base is False
        request = client.requests[0]
        assert request.service == CATALOG_SERVICE_KEY
        assert request.method == "GET"
        assert request.path == CATALOG_SNAPSHOT_PATH

    async def test_tenant_base_flag_is_read(self) -> None:
        """`tenant_base` 为真时按真读取（缺省 false、非 true 一律 false）。"""
        client = _StubClient(payload={"code": 0, "data": [_row(tenant_base=True), _row(tenant_base="yes")]})

        records = await fetch_catalog_snapshot(client)

        assert records[0].tenant_base is True
        assert records[1].tenant_base is False

    async def test_custom_service_is_used(self) -> None:
        """可指定提供方服务标识（多平台部署时的取数目标）。"""
        client = _StubClient(payload={"code": 0, "data": []})

        await fetch_catalog_snapshot(client, service="platform-ops")

        assert client.requests[0].service == "platform-ops"

    async def test_non_2xx_is_service_unavailable(self) -> None:
        """非 2xx：服务不可用（10007 / 503）。"""
        client = _StubClient(status_code=503)

        with pytest.raises(ServiceUnavailableError) as exc:
            await fetch_catalog_snapshot(client)

        self.assert_error(exc.value, code=10007)
        assert exc.value.http_status == 503

    @pytest.mark.parametrize("payload", (["not-a-mapping"], {"code": 0}, {"code": 0, "data": "rows"}))
    async def test_invalid_payload_is_service_unavailable(self, payload: object) -> None:
        """响应非对象 / 缺 data / data 非数组：服务不可用。"""
        with pytest.raises(ServiceUnavailableError):
            await fetch_catalog_snapshot(_StubClient(payload=payload))

    async def test_non_mapping_row_is_rejected(self) -> None:
        """行非对象：服务不可用（不静默跳过）。"""
        with pytest.raises(ServiceUnavailableError) as exc:
            await fetch_catalog_snapshot(_StubClient(payload={"code": 0, "data": ["row"]}))

        assert "响应行须为对象" in str(exc.value)

    async def test_missing_required_field_is_rejected(self) -> None:
        """缺必填字段：服务不可用并指出缺哪个字段。"""
        with pytest.raises(ServiceUnavailableError) as exc:
            await fetch_catalog_snapshot(_StubClient(payload={"code": 0, "data": [_row(omit="table_prefix")]}))

        assert "缺字段" in str(exc.value)
        assert "table_prefix" in str(exc.value)

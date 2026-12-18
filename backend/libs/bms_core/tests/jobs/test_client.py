"""作业内部契约客户端（Kiwi 2899）。

为什么钉住：跨服务提交 / 取消 / 重试都经这一个客户端，三处口径错了会让用户看到错误的状态——
① 可选字段（优先级 / 幂等键 / 最大次数 / 负载版本）只在**有值**时写入请求体，写空值会让目标服务
按「显式 0 / 空串」处理，覆盖它自己的声明；
② 响应必须同时校验 HTTP 状态、JSON 对象形态与 `data` 对象形态，任一层放过都会把异常响应当成功；
③ 业务错误码（`71xxx`）必须映射回本端异常类型，映射错会让接口层返回错误状态码。
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.exceptions import (
    JobHandlerNotRegisteredError,
    JobNotCancelableError,
    JobNotFoundError,
    JobNotRetryableError,
    JobPayloadInvalidError,
    JobTypeNotRegisteredError,
    ServiceUnavailableError,
)
from bms_core.jobs import client as client_module
from bms_core.jobs.client import JOB_INTERNAL_PATH, JobInternalClient, build_service_client
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest, ServiceResponse
from bms_core.testing.case import UnitCase

# pyright: reportUnknownLambdaType=false
# 说明：响应脚本用 lambda 直接写固定响应，参数类型由被测客户端协议决定。

pytestmark = pytest.mark.kiwi_id(2899)

_Handler = Any
"""响应脚本签名：`async (request) -> ServiceResponse`。"""


def _response(payload: object, *, status_code: int = 200) -> ServiceResponse:
    """构造响应（JSON 体）。

    Args:
        payload: 响应体对象。
        status_code: HTTP 状态码。

    Returns:
        ServiceResponse: 响应实例。
    """
    return ServiceResponse(status_code=status_code, content=json.dumps(payload).encode("utf-8"))


def _ok(data: object) -> _Handler:
    """构造「业务成功」响应脚本。

    Args:
        data: 响应 `data` 字段。

    Returns:
        _Handler: 异步脚本。
    """

    async def _handler(request: ServiceRequest) -> ServiceResponse:
        del request
        return _response({"code": 0, "data": data})

    return _handler


class _RecordingServiceClient(BaseServiceClient):
    """业务端口替身：记录调用并按脚本返回响应（`auto_register = False`）。"""

    auto_register = False

    def __init__(self, handler: _Handler) -> None:
        """初始化。

        Args:
            handler: 响应脚本。
        """
        self._handler = handler
        self.calls: ConcurrentStableList[ServiceRequest] = ConcurrentStableList()

    async def call(self, request: ServiceRequest) -> ServiceResponse:
        """记录并返回脚本响应。

        Args:
            request: 调用请求。

        Returns:
            ServiceResponse: 脚本响应。
        """
        self.calls.add(request)
        return await self._handler(request)


def _client(handler: _Handler) -> tuple[JobInternalClient, _RecordingServiceClient]:
    """构造客户端与替身。

    Args:
        handler: 响应脚本。

    Returns:
        tuple[JobInternalClient, _RecordingServiceClient]: 客户端与替身。
    """
    transport = _RecordingServiceClient(handler)
    return JobInternalClient(transport), transport


def _body(request: ServiceRequest) -> ConcurrentStableDict[str, object]:
    """取请求体副本。

    Args:
        request: 调用请求。

    Returns:
        ConcurrentStableDict[str, object]: 请求体副本。
    """
    raw = request.json_body
    if raw is None:
        return ConcurrentStableDict[str, object]()
    return ConcurrentStableDict((key, raw.get(key)) for key in raw)


class TestSubmit(UnitCase):
    """提交：必填项必带、可选项按有值才带。"""

    async def test_minimal_body(self) -> None:
        """最简提交只带作业类型与负载（其余交给目标服务取声明）。"""
        client, transport = _client(_ok({"job_id": 5}))

        job_id = await client.submit(service_key="file", job_type="file.cleanup_orphans")

        assert job_id == 5
        request = transport.calls[0]
        assert request.service == "file"
        assert request.method == "POST"
        assert request.path == JOB_INTERNAL_PATH
        assert list(_body(request).keys()) == ["job_type", "payload"]

    async def test_optional_fields_are_forwarded(self) -> None:
        """有值时把优先级 / 幂等键 / 次数 / 负载版本一并写入。"""
        client, transport = _client(_ok({"job_id": "9"}))

        job_id = await client.submit(
            service_key="platform",
            job_type="platform.export.cleanup",
            payload=ConcurrentStableDict({"limit": 5}),
            priority=3,
            idempotency_key="k-1",
            max_attempts=2,
            payload_version="2.0.0",
            tenant_id=77,
        )

        body = _body(transport.calls[0])
        assert job_id == 9
        assert body.get("priority") == 3
        assert body.get("idempotency_key") == "k-1"
        assert body.get("max_attempts") == 2
        assert body.get("payload_version") == "2.0.0"
        assert transport.calls[0].tenant_id == "77"

    async def test_missing_job_id_is_rejected(self) -> None:
        """响应缺 `job_id` 视为下游异常。"""
        client, _ = _client(_ok({}))

        with pytest.raises(ServiceUnavailableError) as exc:
            await client.submit(service_key="file", job_type="demo")

        assert "job_id" in str(exc.value)


class TestActions(UnitCase):
    """取消 / 重试 / 详情：路径与状态回带。"""

    async def test_cancel_with_reason(self) -> None:
        """取消带原因时写入请求体并回带状态。"""
        client, transport = _client(_ok({"status": "canceled"}))

        status = await client.cancel(service_key="file", job_id=3, reason="用户取消", tenant_id=1)

        assert status == "canceled"
        assert transport.calls[0].path == f"{JOB_INTERNAL_PATH}/3/cancel"
        assert _body(transport.calls[0]).get("reason") == "用户取消"

    async def test_cancel_without_reason(self) -> None:
        """取消不带原因时请求体为空对象。"""
        client, transport = _client(_ok({"status": "requested"}))

        status = await client.cancel(service_key="file", job_id=3)

        assert status == "requested"
        assert not _body(transport.calls[0])

    async def test_retry(self) -> None:
        """重试走 `/retry` 并回带状态。"""
        client, transport = _client(_ok({"status": "retried"}))

        status = await client.retry(service_key="file", job_id=4)

        assert status == "retried"
        assert transport.calls[0].path == f"{JOB_INTERNAL_PATH}/4/retry"

    async def test_get_detail(self) -> None:
        """详情走 GET 并返回 data 对象。"""
        client, transport = _client(_ok({"job_id": 4, "status": "succeeded"}))

        detail = await client.get(service_key="file", job_id=4)

        assert transport.calls[0].method == "GET"
        assert detail.get("status") == "succeeded"

    async def test_missing_status_returns_empty(self) -> None:
        """响应无状态位时回空串（调用方按空串处理，不抛错）。"""
        client, _ = _client(_ok({}))

        assert await client.cancel(service_key="file", job_id=3) == ""


class TestErrorMapping(UnitCase):
    """错误映射：HTTP / 形态 / 业务码三层。"""

    async def test_non_2xx_is_rejected(self) -> None:
        """非 2xx 直接报服务不可用（带状态码）。"""
        client, _ = _client(lambda request: _done(_response({"detail": "boom"}, status_code=503)))

        with pytest.raises(ServiceUnavailableError) as exc:
            await client.get(service_key="file", job_id=1)

        assert "503" in str(exc.value)

    async def test_non_object_payload_is_rejected(self) -> None:
        """响应体不是 JSON 对象时报服务不可用。"""
        client, _ = _client(lambda request: _done(_response([1, 2])))

        with pytest.raises(ServiceUnavailableError) as exc:
            await client.get(service_key="file", job_id=1)

        assert "不是 JSON 对象" in str(exc.value)

    async def test_missing_data_is_rejected(self) -> None:
        """业务码 0 但缺 `data` 对象时同样拒绝（不返回半截数据）。"""
        client, _ = _client(lambda request: _done(_response({"code": 0})))

        with pytest.raises(ServiceUnavailableError) as exc:
            await client.get(service_key="file", job_id=1)

        assert "data" in str(exc.value)

    async def test_known_error_codes_map_to_exceptions(self) -> None:
        """`71xxx` 映射回本端异常类型（接口层据此给 HTTP 状态）。"""
        cases: ConcurrentStableList[tuple[int, type[Exception]]] = ConcurrentStableList(
            [
                (71001, JobNotFoundError),
                (71002, JobTypeNotRegisteredError),
                (71003, JobNotCancelableError),
                (71004, JobNotRetryableError),
                (71005, JobPayloadInvalidError),
                (71006, JobHandlerNotRegisteredError),
            ]
        )
        for code, expected in cases:
            client, _ = _client(_payload_response(code))

            with pytest.raises(expected):
                await client.get(service_key="file", job_id=1)

    async def test_unknown_error_code_is_service_unavailable(self) -> None:
        """未登记的业务码转服务不可用（不猜测异常类型）。"""
        client, _ = _client(_payload_response(79999))

        with pytest.raises(ServiceUnavailableError) as exc:
            await client.get(service_key="file", job_id=1)

        assert "79999" in str(exc.value)


class TestBuildClient(UnitCase):
    """工厂：按配置解析服务间调用实现。"""

    def test_returns_registered_client(self) -> None:
        """作业插件登记后解析出真实客户端实现（与 worker 进程同路径）。"""
        from bms_core.core.plugin import default_plugin_registry
        from bms_core.jobs.plugins import ensure_job_plugins

        default_plugin_registry().reset()
        try:
            ensure_job_plugins()
            resolved = build_service_client()
        finally:
            default_plugin_registry().reset()

        assert isinstance(resolved, BaseServiceClient)

    def test_empty_provider_is_rejected(self) -> None:
        """未启用实现时报服务不可用（不静默返回 None）。"""
        self.monkeypatch.setattr(
            client_module,
            "get_settings",
            lambda: Settings.model_validate({"service_client": {"provider": ""}}),
        )

        with pytest.raises(ServiceUnavailableError) as exc:
            build_service_client()

        assert "未启用" in str(exc.value)


async def _done(response: ServiceResponse) -> ServiceResponse:
    """把固定响应包装成异步脚本。

    Args:
        response: 响应实例。

    Returns:
        ServiceResponse: 同一响应。
    """
    return response


def _payload_response(code: int) -> _Handler:
    """构造业务错误响应脚本。

    Args:
        code: 业务错误码。

    Returns:
        _Handler: 异步脚本。
    """

    async def _handler(request: ServiceRequest) -> ServiceResponse:
        del request
        return _response({"code": code, "message": f"错误 {code}"})

    return _handler

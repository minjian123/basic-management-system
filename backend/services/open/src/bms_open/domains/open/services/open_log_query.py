"""开放接口服务：平台只读能力 `platform.log.open-log-query` 消费方（03_02）。

- 按能力名寻址（`resolve_capability` + `build_capability_request`），不手写服务标识 / 路径；
- 能力不可用 / 调用异常 / 非 200 / 业务码非 0 / 响应结构非法统一 `ServiceUnavailableError`
  （10007/503 fail-closed，不影响空结果降级）；
- 返回不可变值对象（明细 / 统计 / 分页元信息），API 层再装配响应契约。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from bms_core.collaboration.request import build_capability_request
from bms_core.collaboration.resolver import resolve_capability
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.exceptions import ServiceUnavailableError
from bms_core.core.objects import BaseFrameworkObject, BaseValueObject
from bms_core.servicecall.base import BaseServiceClient
from bms_open.capabilities import CAPABILITY_PLATFORM_LOG_OPEN_QUERY

__all__ = [
    "OpenLogItemValue",
    "OpenLogQueryClient",
    "OpenLogQueryOutcome",
    "OpenLogStatsValue",
]


@dataclass(frozen=True)
class OpenLogItemValue(BaseValueObject):
    """开放调用日志明细值对象。"""

    id: int
    event_id: str
    tenant_id: int | None
    client_id: str
    method: str
    path: str
    ip: str | None
    status: int
    cost_time: int | None
    error_code: str | None
    error_msg: str | None
    occurred_at: datetime
    prev_hash: str
    record_hash: str
    created_at: datetime


@dataclass(frozen=True)
class OpenLogStatsValue(BaseValueObject):
    """开放调用日志统计值对象。"""

    total_calls: int
    failed_calls: int
    failure_rate: float
    avg_cost_time_ms: float


@dataclass(frozen=True)
class OpenLogQueryOutcome(BaseValueObject):
    """开放调用日志查询结果值对象（当前页明细 + 分页元信息 + 统计）。"""

    items: ConcurrentStableFrozenList[OpenLogItemValue]
    total: int
    page: int
    size: int
    stats: OpenLogStatsValue


class OpenLogQueryClient(BaseFrameworkObject):
    """平台开放调用日志只读能力客户端（fail-closed）。"""

    def __init__(self, *, client: BaseServiceClient) -> None:
        """初始化。

        Args:
            client: 服务间同步调用客户端（附服务令牌，`aud=service`）。
        """
        self._client = client

    async def query(
        self,
        *,
        tenant_id: str,
        client_id: str | None = None,
        path: str | None = None,
        method: str | None = None,
        result: str | None = None,
        status: int | None = None,
        occurred_from: datetime | None = None,
        occurred_to: datetime | None = None,
        sort_by: str = "occurred_at",
        sort_order: str = "desc",
        page: int = 1,
        size: int = 20,
    ) -> OpenLogQueryOutcome:
        """调用平台只读能力查询开放调用日志明细分页与统计。

        Args:
            tenant_id: 当前租户主键（平台侧强制按该租户过滤）。
            client_id: 调用方应用标识（精确）。
            path: 请求路径（精确）。
            method: HTTP 方法（精确）。
            result: 结果筛选（`success` / `failed`）。
            status: HTTP 状态码（精确）。
            occurred_from: 事件时间下界（UTC）。
            occurred_to: 事件时间上界（UTC）。
            sort_by: 排序字段（白名单）。
            sort_order: 排序方向（`asc` / `desc`）。
            page: 页码（从 1 起）。
            size: 每页条数。

        Returns:
            OpenLogQueryOutcome: 解析后的查询结果。

        Raises:
            ServiceUnavailableError: 能力不可用 / 调用失败 / 响应结构非法（10007/503）。
        """
        body: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {
                "tenant_id": tenant_id,
                "sort_by": sort_by,
                "sort_order": sort_order,
                "page": page,
                "size": size,
            }
        )
        _put_optional(body, "client_id", client_id)
        _put_optional(body, "path", path)
        _put_optional(body, "method", method)
        _put_optional(body, "result", result)
        if status is not None:
            body.set("status", status)
        if occurred_from is not None:
            body.set("occurred_from", occurred_from.isoformat())
        if occurred_to is not None:
            body.set("occurred_to", occurred_to.isoformat())
        data = await self._call(ConcurrentStableFrozenDict(body), tenant_id=tenant_id)
        return _parse_outcome(data)

    async def _call(
        self,
        body: ConcurrentStableFrozenDict[str, object],
        *,
        tenant_id: str,
    ) -> ConcurrentStableFrozenDict[str, object]:
        """按能力名发起调用并校验统一响应外壳，返回 `data` 映射。

        Args:
            body: JSON 请求体。
            tenant_id: 当前租户主键（请求头租户位）。

        Returns:
            ConcurrentStableFrozenDict[str, object]: 统一响应 `data` 映射（不可变）。

        Raises:
            ServiceUnavailableError: 能力取用 / 调用 / 响应契约失败（10007/503）。
        """
        try:
            endpoint = resolve_capability(CAPABILITY_PLATFORM_LOG_OPEN_QUERY)
            request = build_capability_request(
                endpoint,
                method="POST",
                json_body=body,
                tenant_id=tenant_id,
            )
            response = await self._client.call(request)
        except Exception as exc:
            raise ServiceUnavailableError(
                f"平台开放调用日志查询能力不可用：{CAPABILITY_PLATFORM_LOG_OPEN_QUERY}"
            ) from exc
        if response.status_code != 200:
            raise ServiceUnavailableError(
                f"平台开放调用日志查询能力返回非 200：{CAPABILITY_PLATFORM_LOG_OPEN_QUERY}（{response.status_code}）"
            )
        payload = response.payload()
        if not isinstance(payload, Mapping):
            raise ServiceUnavailableError("平台开放调用日志查询能力响应体非法")
        envelope = cast("Mapping[str, object]", payload)
        if envelope.get("code") != 0:
            raise ServiceUnavailableError("平台开放调用日志查询能力业务失败")
        data = envelope.get("data")
        if not isinstance(data, Mapping):
            raise ServiceUnavailableError("平台开放调用日志查询能力响应 data 非法")
        return ConcurrentStableFrozenDict(cast("Mapping[str, object]", data))


def _put_optional(body: ConcurrentStableDict[str, object], key: str, value: object) -> None:
    """写入可选字段（None / 空串不写）。"""
    if value is not None and value != "":
        body.set(key, value)


def _as_mapping(value: object, label: str) -> Any:
    """校验响应嵌套对象为映射。"""
    if not isinstance(value, Mapping):
        raise ServiceUnavailableError(f"平台开放调用日志查询能力响应字段非法：{label}")
    return cast("Any", value)


def _require_text(entry: Any, key: str) -> str:
    """取必填字符串字段。"""
    value = entry.get(key)
    if not isinstance(value, str):
        raise ServiceUnavailableError(f"平台开放调用日志查询能力响应字段非法：{key}")
    return value


def _optional_text(entry: Any, key: str) -> str | None:
    """取可空字符串字段（None 原样返回）。"""
    value = entry.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ServiceUnavailableError(f"平台开放调用日志查询能力响应字段非法：{key}")
    return value


def _require_id(entry: Any, key: str) -> int:
    """取必填雪花 ID 字段（JSON 字符串或整数，内部整数口径）。"""
    value = entry.get(key)
    if isinstance(value, bool):
        raise ServiceUnavailableError(f"平台开放调用日志查询能力响应字段非法：{key}")
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    raise ServiceUnavailableError(f"平台开放调用日志查询能力响应字段非法：{key}")


def _optional_id(entry: Any, key: str) -> int | None:
    """取可空雪花 ID 字段（None 原样返回）。"""
    if entry.get(key) is None:
        return None
    return _require_id(entry, key)


def _require_int(entry: Any, key: str) -> int:
    """取必填整数字段（排除布尔）。"""
    value = entry.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ServiceUnavailableError(f"平台开放调用日志查询能力响应字段非法：{key}")
    return value


def _optional_int(entry: Any, key: str) -> int | None:
    """取可空整数字段（排除布尔）。"""
    value = entry.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ServiceUnavailableError(f"平台开放调用日志查询能力响应字段非法：{key}")
    return value


def _require_float(entry: Any, key: str) -> float:
    """取必填数值字段（整型视作浮点；排除布尔）。"""
    value = entry.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ServiceUnavailableError(f"平台开放调用日志查询能力响应字段非法：{key}")
    return float(value)


def _require_datetime(entry: Any, key: str) -> datetime:
    """取必填时间字段（ISO8601 字符串）。"""
    text = _require_text(entry, key)
    try:
        return datetime.fromisoformat(text)
    except ValueError as exc:
        raise ServiceUnavailableError(f"平台开放调用日志查询能力响应时间非法：{key}") from exc


def _parse_item(entry: Any) -> OpenLogItemValue:
    """解析单条明细。"""
    return OpenLogItemValue(
        id=_require_id(entry, "id"),
        event_id=_require_text(entry, "event_id"),
        tenant_id=_optional_id(entry, "tenant_id"),
        client_id=_require_text(entry, "client_id"),
        method=_require_text(entry, "method"),
        path=_require_text(entry, "path"),
        ip=_optional_text(entry, "ip"),
        status=_require_int(entry, "status"),
        cost_time=_optional_int(entry, "cost_time"),
        error_code=_optional_text(entry, "error_code"),
        error_msg=_optional_text(entry, "error_msg"),
        occurred_at=_require_datetime(entry, "occurred_at"),
        prev_hash=_require_text(entry, "prev_hash"),
        record_hash=_require_text(entry, "record_hash"),
        created_at=_require_datetime(entry, "created_at"),
    )


def _parse_stats(data: Any) -> OpenLogStatsValue:
    """解析统计块。"""
    stats = _as_mapping(data.get("stats"), "stats")
    return OpenLogStatsValue(
        total_calls=_require_int(stats, "total_calls"),
        failed_calls=_require_int(stats, "failed_calls"),
        failure_rate=_require_float(stats, "failure_rate"),
        avg_cost_time_ms=_require_float(stats, "avg_cost_time_ms"),
    )


def _parse_outcome(data: Any) -> OpenLogQueryOutcome:
    """解析查询结果（明细列表 + 分页 + 统计）。"""
    raw_list = data.get("list")
    if not isinstance(raw_list, list):
        raise ServiceUnavailableError("平台开放调用日志查询能力响应字段非法：list")
    entries: ConcurrentStableList[object] = ConcurrentStableList(cast("list[object]", raw_list))
    items: ConcurrentStableFrozenList[OpenLogItemValue] = ConcurrentStableFrozenList(
        _parse_item(_as_mapping(entry, "list[]")) for entry in entries
    )
    return OpenLogQueryOutcome(
        items=items,
        total=_require_int(data, "total"),
        page=_require_int(data, "page"),
        size=_require_int(data, "size"),
        stats=_parse_stats(data),
    )

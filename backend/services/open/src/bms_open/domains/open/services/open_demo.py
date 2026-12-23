"""开放接口服务：最小示范开放业务端点处理器（阶段十 03_03）。

- 只读示范端点 `GET /api/open/v1/demo/profile`（登记 scope `open:read`）：返回固定通用示例档案；
- 写入示范端点 `POST /api/open/v1/demo/echo`（登记 scope `open:write`）：接收示例消息并返回无状态回执，
  明确不落库、不写缓存、不跨服务；
- 两处理器位于服务层（同层登记表 `open_registry.OPEN_ENDPOINT_SPECS` 直接引用，避免 `services → api` 反向依赖），
  由网关按登记表统一挂载并经防线 / 参数校验 / 调用审计包装；处理器自身不写日志、不记录消息内容。
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import Request

from bms_core.core.concurrent import ConcurrentStableFrozenList
from bms_core.schemas.common import ApiResponse
from bms_open import CONTRACT_VERSION, SERVICE_NAME
from bms_open.domains.open.schemas.demo import (
    DemoEchoRequest,
    DemoEchoResult,
    DemoItem,
    DemoProfileResult,
)
from bms_open.domains.open.services.open_access import get_open_call_context

__all__ = ["get_demo_profile", "post_demo_echo"]

_DEMO_ITEMS: ConcurrentStableFrozenList[DemoItem] = ConcurrentStableFrozenList(
    (
        DemoItem(
            code="demo-item-1",
            title="示例条目一",
            description="最小示范开放业务端点的静态示例数据（非真实业务数据）",
        ),
        DemoItem(
            code="demo-item-2",
            title="示例条目二",
            description="仅用于验证开放接口鉴权与调用链路，不落库、不写缓存",
        ),
    )
)
"""固定示例条目（不可变；每次响应构造新集合实例）。"""


async def get_demo_profile() -> ApiResponse[DemoProfileResult]:
    """只读示范端点：返回固定通用示例档案。

    Returns:
        ApiResponse: 服务标识、公开契约版本与固定示例条目列表（不含敏感数据）。
    """
    return ApiResponse.ok(
        DemoProfileResult(
            service=SERVICE_NAME,
            contract_version=CONTRACT_VERSION,
            items=ConcurrentStableFrozenList(_DEMO_ITEMS),
        )
    )


async def post_demo_echo(request: Request, payload: DemoEchoRequest) -> ApiResponse[DemoEchoResult]:
    """写入示范端点：接收示例消息并返回无状态回执。

    Args:
        request: 请求对象（取防线写入的开放调用上下文）。
        payload: 请求体（`message` 1~256 字符）。

    Returns:
        ApiResponse: 包含 `received` / 原样 `message` / 调用方 `client_id` / `received_at` 的回执。
    """
    context = get_open_call_context(request)
    return ApiResponse.ok(
        DemoEchoResult(
            received=True,
            message=payload.message,
            client_id=context.client_id,
            received_at=datetime.now(UTC).replace(tzinfo=None),
        )
    )

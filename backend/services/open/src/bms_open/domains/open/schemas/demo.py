"""开放接口示范业务端点契约：示例条目 / 档案查询 / 示例回执（阶段十 03_03）。

- 只读 `GET /api/open/v1/demo/profile` → `DemoProfileResult`（服务标识、契约版本、固定示例条目）；
- 写入 `POST /api/open/v1/demo/echo` → 请求 `DemoEchoRequest`（`message` 1~256 字符）/ 响应 `DemoEchoResult`
  （无状态回执：原样消息 + 调用方标识 + 接收时间）；
- 全部为通用示例数据，不含敏感信息；不持久化、不写缓存。
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import Field

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.schemas.base import CONTRACT_COLLECTION, BaseSchema

__all__ = ["DemoEchoRequest", "DemoEchoResult", "DemoItem", "DemoProfileResult"]


class DemoItem(BaseSchema):
    """示范档案中的单条示例条目（固定示例数据，非业务记录）。"""

    code: str = Field(description="示例条目标识（固定示例值）")
    title: str = Field(description="示例条目名称")
    description: str = Field(description="示例条目说明（通用示例文案，不含敏感信息）")


class DemoProfileResult(BaseSchema):
    """只读示范端点响应：开放服务自持的固定通用示例档案。"""

    service: str = Field(description="服务标识（open）")
    contract_version: str = Field(description="服务公开契约版本")
    items: Annotated[ConcurrentStableList[DemoItem], CONTRACT_COLLECTION] = Field(description="固定示例条目列表")


class DemoEchoRequest(BaseSchema):
    """写入示范端点请求体：无状态示例回执消息。"""

    message: str = Field(min_length=1, max_length=256, description="示例消息（仅原样回执，不落库、不写日志）")


class DemoEchoResult(BaseSchema):
    """写入示范端点响应：无状态示例回执。"""

    received: bool = Field(description="是否已接收并生成回执（固定 true）")
    message: str = Field(description="原样回执本次请求的示例消息")
    client_id: str = Field(description="当前调用方应用标识（来自开放调用上下文）")
    received_at: datetime = Field(description="回执接收时间（UTC）")

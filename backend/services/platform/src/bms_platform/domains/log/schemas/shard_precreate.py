"""分片表通用预创建接口契约（阶段十三 02_03）：内部端点请求 / 响应 / 失败明细。"""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.schemas.base import CONTRACT_COLLECTION, CONTRACT_STABLE_LIST, BaseSchema

__all__ = [
    "PrecreateShardFailure",
    "PrecreateShardsRequest",
    "PrecreateShardsResult",
]


class PrecreateShardsRequest(BaseSchema):
    """分片表通用预创建请求。"""

    months_ahead: int = Field(default=1, ge=0, description="提前月数（0 = 仅当月）")


class PrecreateShardFailure(BaseSchema):
    """单类型预创建失败明细（类型至多一条失败项）。"""

    logical_table: str = Field(description="逻辑表名")
    type_key: str = Field(description="类型展示标识（审计取日志类型，非审计回落逻辑表名）")
    month: str = Field(description="失败月份（yyyyMM）")
    error: str = Field(description="失败摘要（含异常类型与消息，截断至 200 字符内）")


class PrecreateShardsResult(BaseSchema):
    """分片表通用预创建结果（部分类型失败仍返回完整报告）。"""

    months: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_LIST, description="计划月份（yyyyMM，升序）"
    )
    types: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_LIST, description="本次纳入类型展示标识（注册表顺序）"
    )
    logical_tables: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_LIST, description="本次纳入的已启用逻辑表名（注册表顺序）"
    )
    created: int = Field(default=0, description="本次新建项计数")
    existing: int = Field(default=0, description="已存在项计数")
    failed: int = Field(default=0, description="失败项计数")
    failures: Annotated[ConcurrentStableList[PrecreateShardFailure], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_LIST, description="失败明细（单类型至多一条）"
    )

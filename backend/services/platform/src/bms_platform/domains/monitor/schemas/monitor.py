"""系统监控接口契约：依赖状态与 Grafana 入口。

- 响应模型全部继承 `BaseSchema`，集合字段以 `Annotated[集合类, CONTRACT_COLLECTION]` 标注；
- 依赖状态只回传每项 `{name, ok, error, required}`（`error` 仅异常类名）；
- Grafana 入口仅回传启用状态、原因、形态与规范化地址，敏感值（告警地址 / 凭据）不出现。
"""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.schemas.base import CONTRACT_COLLECTION, BaseSchema

__all__ = [
    "MonitorDependenciesView",
    "MonitorDependencyItem",
    "MonitorGrafanaView",
]


class MonitorDependencyItem(BaseSchema):
    """单个依赖检查项结果。"""

    name: str = Field(description="依赖项标识（database / redis / minio / catalog 等）")
    ok: bool = Field(description="检查项是否健康")
    error: str | None = Field(default=None, description="未健康时的异常类名；健康为 null")
    required: bool = Field(description="是否参与整体就绪判定（catalog 等非必需项为 false）")


class MonitorDependenciesView(BaseSchema):
    """依赖状态查询结果。"""

    ok: bool = Field(description="全部必需依赖项是否健康")
    checks: Annotated[ConcurrentStableList[MonitorDependencyItem], CONTRACT_COLLECTION] = Field(
        description="依赖检查项结果（注册顺序稳定）"
    )


class MonitorGrafanaView(BaseSchema):
    """Grafana 入口配置解析结果。"""

    enabled: bool = Field(description="入口是否可用（开关开启且基址合法非空）")
    reason: str | None = Field(default=None, description="未启用原因码：disabled / base_url_missing；启用为 null")
    mode: str | None = Field(default=None, description="入口形态：iframe / redirect；未启用为 null")
    url: str | None = Field(default=None, description="看板地址（规范化基址 + 看板路径）；未启用为 null")
    base_url: str | None = Field(default=None, description="规范化 Grafana 基址（不含凭据）；未启用为 null")
    embed_enabled: bool = Field(description="是否偏好嵌入形态（来自配置）")
    dashboard_path: str | None = Field(default=None, description="规范化默认看板路径；未启用为 null")

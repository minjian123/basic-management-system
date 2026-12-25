"""缓存管理接口契约：统计 / 按前缀清理 / 热数据刷新。

- 响应模型全部继承 `BaseSchema`，集合字段以 `Annotated[集合类, CONTRACT_COLLECTION]` 标注；
- 请求模型不设会触发 422 的约束：`prefix` 缺省空串由服务按 `93102` 校验，`domains` 缺省空列表；
- 统计只回传实例级内存 / 总键数与按域聚合计数（不返回原始 key 名、缓存值或租户名）。
"""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.schemas.base import CONTRACT_COLLECTION, CONTRACT_STABLE_LIST, BaseSchema

__all__ = [
    "MonitorCacheCleanRequest",
    "MonitorCacheCleanView",
    "MonitorCacheDomainItem",
    "MonitorCacheMemoryView",
    "MonitorCacheRefreshDomainResult",
    "MonitorCacheRefreshRequest",
    "MonitorCacheRefreshView",
    "MonitorCacheStatsView",
]


class MonitorCacheMemoryView(BaseSchema):
    """Redis 实例级内存统计（`INFO memory`）。"""

    used_memory_bytes: int = Field(description="已用内存（字节）")
    used_memory_human: str = Field(description="已用内存（人类可读）")
    maxmemory_bytes: int = Field(description="最大内存配置（字节；0 表示未限制）")
    maxmemory_human: str = Field(description="最大内存配置（人类可读）")
    maxmemory_policy: str = Field(description="内存淘汰策略")


class MonitorCacheDomainItem(BaseSchema):
    """单个缓存域的 key 分布汇总。"""

    domain: str = Field(description="域标识（缓存域 / 持久状态前缀 / 未知域）")
    category: str = Field(description="分类：cache 缓存域 / persistent 持久状态类 / unknown 未登记")
    key_count: int = Field(description="该域命中的 key 数量")
    cleanable: bool = Field(description="当前配置下是否允许清理")
    refreshable: bool = Field(description="当前配置下是否允许刷新")


class MonitorCacheStatsView(BaseSchema):
    """缓存统计视图。"""

    scanned_keys: int = Field(description="有界 SCAN 扫描到的唯一键数")
    scan_limit: int = Field(description="扫描上限常量")
    truncated: bool = Field(description="是否因达到扫描上限而截断")
    total_keys: int = Field(description="Redis DBSIZE（实例级总键数）")
    memory: MonitorCacheMemoryView = Field(description="实例级内存统计")
    domains: Annotated[ConcurrentStableList[MonitorCacheDomainItem], CONTRACT_COLLECTION] = Field(
        description="按域聚合的 key 分布（按登记表顺序稳定输出）"
    )
    allowed_prefixes: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        description="配置收窄后的有效可清理前缀清单"
    )
    refresh_domains: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        description="配置收窄后的有效热数据刷新域清单"
    )


class MonitorCacheCleanRequest(BaseSchema):
    """按前缀清理请求。"""

    prefix: str = Field(default="", description="已登记缓存域前缀名（如 dict / config / i18n）")


class MonitorCacheCleanView(BaseSchema):
    """按前缀清理结果。"""

    prefix: str = Field(description="被清理的缓存域前缀")
    scanned: int = Field(description="扫描命中的键总数")
    deleted: int = Field(description="实际删除的键数")
    skipped: int = Field(description="因版本计数器 / 域内互斥锁跳过的键数")


class MonitorCacheRefreshRequest(BaseSchema):
    """热数据刷新请求（可省略；缺省 / 空列表表示按配置生效域全量刷新）。"""

    domains: Annotated[ConcurrentStableList[str], CONTRACT_COLLECTION] = Field(
        default_factory=CONTRACT_STABLE_LIST, description="显式刷新域清单（缺省按配置生效域全量刷新）"
    )


class MonitorCacheRefreshDomainResult(BaseSchema):
    """单个刷新域的执行结果。"""

    domain: str = Field(description="刷新域标识")
    status: str = Field(description="执行状态：refreshed 已刷新 / skipped 已跳过")
    reason: str | None = Field(default=None, description="跳过原因码：locked；已刷新为 null")
    scanned: int = Field(description="扫描命中的键总数")
    deleted: int = Field(description="实际删除的键数")
    skipped: int = Field(description="因版本计数器 / 域内互斥锁跳过的键数")
    version: int | None = Field(default=None, description="刷新后的主版本号；跳过为 null")


class MonitorCacheRefreshView(BaseSchema):
    """热数据刷新结果。"""

    results: Annotated[ConcurrentStableList[MonitorCacheRefreshDomainResult], CONTRACT_COLLECTION] = Field(
        description="逐域刷新结果（按请求顺序 / 配置登记顺序）"
    )

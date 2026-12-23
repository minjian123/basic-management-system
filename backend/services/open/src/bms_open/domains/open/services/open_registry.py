"""开放接口业务接入层登记表：接口 → 所需 scope 映射与写方法校验。

- `OpenEndpointSpec` 描述开放业务端点（方法 / 路径 / 所需 scope / 处理器）；
- `OpenEndpointRegistry` 装载校验（重复 / 非法方法 / 非法路径 / 未登记 scope / 写方法须写 scope /
  读方法不得用写 scope / 非可调用处理器），失败统一 `ConfigError`（40001 / 启动构建期 fail-fast）；
- `OPEN_ENDPOINT_SPECS` 为生产端点登记清单（03_03 按登记表追加两个最小示范端点）；
- `build_open_registry` 构建设计期 / 测试期独立登记表。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.exceptions import ConfigError
from bms_core.core.objects import BaseFrameworkObject, BaseValueObject
from bms_core.oauth.scopes import OpenScope, open_scopes
from bms_open.domains.open.services.open_demo import get_demo_profile, post_demo_echo

__all__ = [
    "ALLOWED_METHODS",
    "OPEN_ENDPOINT_SPECS",
    "WRITE_METHODS",
    "OpenEndpointRegistry",
    "OpenEndpointSpec",
    "build_open_registry",
]

WRITE_METHODS: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(("POST", "PUT", "DELETE", "PATCH"))
"""按写接口要求显式授予写 scope 的 HTTP 方法集合。"""

ALLOWED_METHODS: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(("GET", "POST", "PUT", "DELETE", "PATCH"))
"""开放接口允许登记的全部 HTTP 方法（大写）。"""


@dataclass(frozen=True)
class OpenEndpointSpec(BaseValueObject):
    """开放业务端点登记项（接口 → 所需 scope 的映射声明）。"""

    method: str
    """HTTP 方法（大写：GET / POST / PUT / DELETE / PATCH）。"""

    path: str
    """相对 `/api/open/v1` 的路径（以 `/` 开头，不含查询串）。"""

    required_scope: str
    """接口所需 scope（须在 `open_scopes()` 运行期登记集合内）。"""

    handler: Callable[..., object]
    """FastAPI 端点处理器（可调用）。"""

    @property
    def is_write(self) -> bool:
        """是否写接口（方法命中 `WRITE_METHODS`）。

        Returns:
            bool: 写接口为 True。
        """
        return self.method in WRITE_METHODS


class OpenEndpointRegistry(BaseFrameworkObject):
    """开放业务端点登记表（登记唯一性 + 写 / 读 scope 语义校验）。"""

    def __init__(self) -> None:
        """初始化空登记表（登记保序）。"""
        self._specs: ConcurrentStableList[OpenEndpointSpec] = ConcurrentStableList()

    def register(self, spec: OpenEndpointSpec) -> None:
        """登记开放业务端点并校验契约。

        Args:
            spec: 端点登记项。

        Raises:
            ConfigError: 方法 / 路径 / scope / 处理器非法或 `(method, path)` 重复（40001）。
        """
        validate_open_endpoint_spec(spec)
        for item in self._specs:
            if (item.method, item.path) == (spec.method, spec.path):
                raise ConfigError(f"开放接口端点重复登记：{spec.method} {spec.path}")
        self._specs.add(spec)

    def specs(self) -> ConcurrentStableList[OpenEndpointSpec]:
        """取全部已登记端点（插入序副本）。

        Returns:
            ConcurrentStableList[OpenEndpointSpec]: 端点清单。
        """
        return ConcurrentStableList(self._specs)


def validate_open_endpoint_spec(spec: OpenEndpointSpec) -> None:
    """校验单条开放端点登记的契约口径。

    Args:
        spec: 端点登记项。

    Raises:
        ConfigError: 方法 / 路径 / scope / 处理器非法（40001）。
    """
    if spec.method not in ALLOWED_METHODS:
        raise ConfigError(f"开放接口 HTTP 方法非法或未大写：{spec.method!r}")
    if not spec.path or not spec.path.startswith("/") or "?" in spec.path or "#" in spec.path:
        raise ConfigError(f"开放接口路径非法：{spec.path!r}")
    if any(char.isspace() for char in spec.path):
        raise ConfigError(f"开放接口路径不得含空白：{spec.path!r}")
    scope_record = _scope_record(spec.required_scope)
    if scope_record is None:
        raise ConfigError(f"开放接口所需 scope 未登记：{spec.required_scope!r}")
    if spec.is_write and not scope_record.write:
        raise ConfigError(f"写接口须登记写 scope：{spec.method} {spec.path} → {spec.required_scope}")
    if not spec.is_write and scope_record.write:
        raise ConfigError(f"读接口不得使用写 scope：{spec.method} {spec.path} → {spec.required_scope}")
    if not callable(spec.handler):
        raise ConfigError(f"开放接口处理器不可调用：{spec.method} {spec.path}")


def _scope_record(required_scope: str) -> OpenScope | None:
    """在运行期 scope 登记集合中查找所需 scope。

    Args:
        required_scope: 所需 scope 标识。

    Returns:
        OpenScope | None: 登记记录；未登记返回 None。
    """
    for record in open_scopes():
        if record.scope == required_scope:
            return record
    return None


def build_open_registry(specs: Iterable[OpenEndpointSpec] | None = None) -> OpenEndpointRegistry:
    """构造开放端点登记表并逐条登记。

    Args:
        specs: 端点登记项集合（None 为空表）。

    Returns:
        OpenEndpointRegistry: 已登记端点的登记表。

    Raises:
        ConfigError: 任一端点契约非法或重复登记（40001）。
    """
    registry = OpenEndpointRegistry()
    if specs is not None:
        for spec in specs:
            registry.register(spec)
    return registry


OPEN_ENDPOINT_SPECS: ConcurrentStableList[OpenEndpointSpec] = ConcurrentStableList(
    (
        OpenEndpointSpec(method="GET", path="/demo/profile", required_scope="open:read", handler=get_demo_profile),
        OpenEndpointSpec(method="POST", path="/demo/echo", required_scope="open:write", handler=post_demo_echo),
    )
)
"""生产开放端点登记清单（03_03 示范端点：登记即公开；未登记不公开）。"""

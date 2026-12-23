"""开放接口服务：身份只读能力 `identity.identity_federation.client-config` 消费方。

- 按能力名寻址（`resolve_capability` + `build_capability_request`），不手写服务标识 / 路径；
- 每次调用实时读取、不缓存；能力取用 / 调用异常、非 200、业务码非 0 或响应契约非法统一
  `ServiceUnavailableError`（10007/503 fail-closed），绝不放行；
- 返回 `ClientConfig` 值对象（不含任何密钥明文 / 哈希）。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import cast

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
from bms_core.db.tenant import current_tenant_id_str
from bms_core.servicecall.base import BaseServiceClient
from bms_open.capabilities import CAPABILITY_IDENTITY_CLIENT_CONFIG

__all__ = ["ClientConfig", "OpenClientConfigClient"]


def _empty_frozen_list() -> ConcurrentStableFrozenList[str]:
    """构造空不可变字符串列表默认值。

    Returns:
        ConcurrentStableFrozenList[str]: 空不可变列表。
    """
    return ConcurrentStableFrozenList()


@dataclass(frozen=True)
class ClientConfig(BaseValueObject):
    """身份服务返回的客户端当前配置（实时读取；不含密钥明文与哈希）。"""

    found: bool
    """租户内是否存在该客户端。"""

    client_id: str
    """客户端标识。"""

    tenant_id: str
    """生效租户主键（雪花 id 十进制字符串）。"""

    grant_types: ConcurrentStableFrozenList[str] = field(default_factory=_empty_frozen_list)
    """授权类型。"""

    scopes: ConcurrentStableFrozenList[str] = field(default_factory=_empty_frozen_list)
    """已授予 scope 集合。"""

    ip_whitelist: ConcurrentStableFrozenList[str] = field(default_factory=_empty_frozen_list)
    """IP / CIDR 白名单（空 = 不限制）。"""

    status: str = ""
    """状态（enabled / disabled；未找到为空串）。"""

    version: int = 0
    """客户端配置版本（未找到为 0）。"""


class OpenClientConfigClient(BaseFrameworkObject):
    """身份只读能力客户端：按 `client_id` 读取客户端当前配置（fail-closed）。"""

    def __init__(self, *, client: BaseServiceClient) -> None:
        """初始化。

        Args:
            client: 服务间同步调用客户端（附服务令牌，`aud=service`）。
        """
        self._client = client

    async def fetch(self, *, client_id: str) -> ClientConfig:
        """调用身份服务能力读取客户端当前配置（不缓存）。

        Args:
            client_id: 客户端标识。

        Returns:
            ClientConfig: 客户端配置（`found=False` 表示未找到）。

        Raises:
            ServiceUnavailableError: 能力取用 / 调用 / 响应契约失败（10007/503，fail-closed）。
        """
        body: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        body.set("client_id", client_id)
        data = await self._call(ConcurrentStableFrozenDict(body))
        return _parse_config(data)

    async def _call(
        self,
        body: ConcurrentStableFrozenDict[str, object],
    ) -> ConcurrentStableFrozenDict[str, object]:
        """按能力名发起调用并校验统一响应外壳，返回 `data` 映射。

        Args:
            body: JSON 请求体。

        Returns:
            ConcurrentStableFrozenDict[str, object]: 统一响应 `data` 映射（不可变）。

        Raises:
            ServiceUnavailableError: 能力取用 / 调用 / 响应契约失败（10007/503）。
        """
        try:
            endpoint = resolve_capability(CAPABILITY_IDENTITY_CLIENT_CONFIG)
            request = build_capability_request(
                endpoint,
                method="POST",
                json_body=body,
                tenant_id=current_tenant_id_str(),
            )
            response = await self._client.call(request)
        except Exception as exc:
            raise ServiceUnavailableError(f"身份服务客户端配置能力不可用：{CAPABILITY_IDENTITY_CLIENT_CONFIG}") from exc
        if response.status_code != 200:
            raise ServiceUnavailableError(
                f"身份服务客户端配置能力返回非 200：{CAPABILITY_IDENTITY_CLIENT_CONFIG}（{response.status_code}）"
            )
        payload = response.payload()
        if not isinstance(payload, Mapping):
            raise ServiceUnavailableError("身份服务客户端配置能力响应体非法")
        envelope = cast("Mapping[str, object]", payload)
        if envelope.get("code") != 0:
            raise ServiceUnavailableError("身份服务客户端配置能力业务失败")
        data = envelope.get("data")
        if not isinstance(data, Mapping):
            raise ServiceUnavailableError("身份服务客户端配置能力响应 data 非法")
        return ConcurrentStableFrozenDict(cast("Mapping[str, object]", data))


def _parse_config(data: ConcurrentStableFrozenDict[str, object]) -> ClientConfig:
    """解析能力响应 `data`（严格类型校验，非法即 fail-closed）。

    Args:
        data: 统一响应 `data` 映射。

    Returns:
        ClientConfig: 解析后的配置。

    Raises:
        ServiceUnavailableError: 字段类型 / 形态非法（10007/503）。
    """
    found = _require_bool(data, "found")
    client_id = _require_str(data, "client_id")
    tenant_id = _require_str(data, "tenant_id")
    grant_types = _require_str_list(data, "grant_types")
    scopes = _require_str_list(data, "scopes")
    ip_whitelist = _require_str_list(data, "ip_whitelist")
    status = _require_str(data, "status")
    version = _require_int(data, "version")
    return ClientConfig(
        found=found,
        client_id=client_id,
        tenant_id=tenant_id,
        grant_types=grant_types,
        scopes=scopes,
        ip_whitelist=ip_whitelist,
        status=status,
        version=version,
    )


def _require_bool(data: ConcurrentStableFrozenDict[str, object], key: str) -> bool:
    """取布尔字段（缺失 / 非布尔即拒）。

    Args:
        data: 响应 `data` 映射。
        key: 字段名。

    Returns:
        bool: 字段值。

    Raises:
        ServiceUnavailableError: 字段缺失或类型非法。
    """
    value = data.get(key)
    if not isinstance(value, bool):
        raise ServiceUnavailableError(f"身份服务客户端配置能力响应字段非法：{key}")
    return value


def _require_str(data: ConcurrentStableFrozenDict[str, object], key: str) -> str:
    """取字符串字段（缺失 / 非字符串即拒）。

    Args:
        data: 响应 `data` 映射。
        key: 字段名。

    Returns:
        str: 字段值。

    Raises:
        ServiceUnavailableError: 字段缺失或类型非法。
    """
    value = data.get(key)
    if not isinstance(value, str):
        raise ServiceUnavailableError(f"身份服务客户端配置能力响应字段非法：{key}")
    return value


def _require_int(data: ConcurrentStableFrozenDict[str, object], key: str) -> int:
    """取整数字段（缺失 / 非整数 / 布尔即拒）。

    Args:
        data: 响应 `data` 映射。
        key: 字段名。

    Returns:
        int: 字段值。

    Raises:
        ServiceUnavailableError: 字段缺失或类型非法。
    """
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ServiceUnavailableError(f"身份服务客户端配置能力响应字段非法：{key}")
    return value


def _require_str_list(data: ConcurrentStableFrozenDict[str, object], key: str) -> ConcurrentStableFrozenList[str]:
    """取字符串列表字段（缺失 / 非列表 / 含非字符串即拒）。

    Args:
        data: 响应 `data` 映射。
        key: 字段名。

    Returns:
        ConcurrentStableFrozenList[str]: 不可变字符串列表。

    Raises:
        ServiceUnavailableError: 字段缺失或元素类型非法。
    """
    value = data.get(key)
    if not isinstance(value, list | tuple):
        raise ServiceUnavailableError(f"身份服务客户端配置能力响应字段非法：{key}")
    items = ConcurrentStableList[str]()
    for item in cast("list[object] | tuple[object, ...]", value):
        if not isinstance(item, str):
            raise ServiceUnavailableError(f"身份服务客户端配置能力响应字段元素非法：{key}")
        items.add(item)
    return ConcurrentStableFrozenList(items)

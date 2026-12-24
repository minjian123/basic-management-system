"""出站集成能力域：服务端出站 URL 安全校验（SSRF 防护公共原语）。

- 协议白名单（仅 `http` / `https`）、必须含主机、拒内嵌凭据（userinfo）与非法端口；
- 主机静态校验：禁 `localhost` / `.localhost` 后缀与字面非全局地址（回环 / 内网 / 链路本地 / 保留地址）；
- `allow_private_hosts=True` 时跳过主机私网判定（企业内网 IdP / 本地回调桩等显式放行场景）；
- **不做 DNS 解析后私网校验**（避免 TOCTOU 与部署复杂度；「域名解析到内网」为已知残留，
  后续由统一出站 HTTP 封装在连接级校验）。

调用方约定：本模块抛 `ValueError`（消息为中文可读原因，不含敏感值），领域包装方按本域异常
转译（身份源 `IdpConfigInvalidError` / 网络回调 `WebhookUrlInvalidError` 82103）。
"""

from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

from bms_core.core.concurrent import ConcurrentStableFrozenList

__all__ = ["ALLOWED_OUTBOUND_SCHEMES", "validate_outbound_url"]

ALLOWED_OUTBOUND_SCHEMES: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(("http", "https"))
"""允许的出站协议（小写白名单）。"""


def validate_outbound_url(url: object, *, allow_private_hosts: bool) -> str:
    """校验服务端出站 URL（协议 + 主机静态校验）。

    Args:
        url: 出站地址（须为非空字符串）。
        allow_private_hosts: 是否允许私网 / 回环 / 本机主机（跳过主机私网判定）。

    Returns:
        str: 去首尾空白后的地址。

    Raises:
        ValueError: 地址为空 / 协议不受支持 / 内嵌凭据 / 缺主机名 / 端口非法 / 禁止主机。
    """
    if not isinstance(url, str) or not url.strip():
        raise ValueError("地址不能为空")
    text = url.strip()
    try:
        parts = urlsplit(text)
    except ValueError as exc:
        raise ValueError("出站地址格式非法") from exc
    if parts.scheme.lower() not in ALLOWED_OUTBOUND_SCHEMES:
        raise ValueError("协议不受支持（仅 http / https）")
    if parts.username is not None or parts.password is not None:
        raise ValueError("出站地址不得包含凭据")
    host = (parts.hostname or "").lower()
    if not host:
        raise ValueError("出站地址缺主机名")
    try:
        port = parts.port
    except ValueError as exc:
        raise ValueError("出站地址端口非法") from exc
    if port is not None and port < 1:
        raise ValueError("出站地址端口非法")
    if allow_private_hosts:
        return text
    if host == "localhost" or host.endswith(".localhost"):
        raise ValueError("出站地址禁止本机主机")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return text
    if not address.is_global:
        raise ValueError("出站地址禁止内网 / 保留地址")
    return text

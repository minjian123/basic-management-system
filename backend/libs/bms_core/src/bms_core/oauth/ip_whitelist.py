"""开放接口来源 IP 解析与 IP / CIDR 白名单匹配（共享唯一实现）。

- 来源 IP：可信边缘（`request.state.edge_trusted=True`）依次取 `X-Real-IP`、`X-Forwarded-For` 首值，
  否则取连接地址 `request.client.host`；任一无法解析为合法 IP 返回空串（调用方按白名单 fail-closed）。
- 白名单：空白名单不限制；条目为 IPv4 / IPv6 单地址或 CIDR（`ip_network(strict=False)`），
  非法 / 脏条目跳过不抛错；来源 IP 解析失败且白名单非空视为不命中；IPv4-mapped IPv6 归一为 IPv4 比较。
- 供 `identity` 令牌端点与 `open` 接入层共用，避免两处安全语义漂移。
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable

from fastapi import Request

__all__ = ["first_forwarded", "ip_allowed", "parse_client_ip", "resolve_open_client_ip"]


def resolve_open_client_ip(request: Request) -> str:
    """解析来源 IP（可信边缘取转发头，否则连接地址；解析失败返回空串）。

    Args:
        request: 请求对象。

    Returns:
        str: 合法 IP 文本；无法解析为空串。
    """
    if getattr(request.state, "edge_trusted", False):
        real_ip = parse_client_ip(request.headers.get("x-real-ip"))
        if real_ip:
            return real_ip
        forwarded = first_forwarded(request.headers.get("x-forwarded-for"))
        parsed = parse_client_ip(forwarded)
        if parsed:
            return parsed
    client = request.client
    return parse_client_ip(client.host if client is not None else None)


def first_forwarded(raw: str | None) -> str:
    """取 `X-Forwarded-For` 首值。

    Args:
        raw: 请求头原文（可为 None）。

    Returns:
        str: 首值（去空白）；缺失为空串。
    """
    if not raw:
        return ""
    return raw.split(",", 1)[0].strip()


def parse_client_ip(value: str | None) -> str:
    """校验并归一化 IP 文本。

    Args:
        value: 原始 IP 文本（可为 None）。

    Returns:
        str: 合法 IP 规范文本；缺失 / 非法为空串。
    """
    text = (value or "").strip()
    if not text:
        return ""
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        return ""


def ip_allowed(client_ip: str, entries: Iterable[str]) -> bool:
    """判定来源 IP 是否命中白名单（空白名单不限制）。

    Args:
        client_ip: 来源 IP（可能为空串 / 非 IP 文本）。
        entries: IP / CIDR 白名单条目（IPv4 / IPv6）。

    Returns:
        bool: 空白名单为 True；否则来源 IP 合法且命中任一条目为 True。
    """
    entry_list = tuple(entries)
    if not entry_list:
        return True
    try:
        address: ipaddress.IPv4Address | ipaddress.IPv6Address = ipaddress.ip_address(client_ip.strip())
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    for entry in entry_list:
        try:
            network = ipaddress.ip_network(entry, strict=False)
        except ValueError:
            continue
        if address.version == network.version and address in network:
            return True
    return False

"""共享来源 IP 解析与 IP/CIDR 白名单匹配测试（阶段十 03_01；Kiwi 3622）。

覆盖：
- `resolve_open_client_ip`：非可信边缘忽略转发头取连接地址；可信边缘 `X-Real-IP` 优先 / 非法回落
  `X-Forwarded-For` 首值 / 非法回落连接地址 / 缺失连接地址返回空串；非法 IP 归一化返回空串；
- `parse_client_ip` / `first_forwarded` 辅助分支；
- `ip_allowed`：空白名单放行；非法来源 IP 拒绝；IPv4 / IPv6 命中与未命中；IPv4-mapped 归一；
  非法 / 脏条目跳过；版本不一致不匹配。
"""

from __future__ import annotations

from typing import Any, cast

import pytest
from starlette.requests import Request

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.oauth.ip_whitelist import (
    first_forwarded,
    ip_allowed,
    parse_client_ip,
    resolve_open_client_ip,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3622)


def _request(
    *,
    headers: Any = None,
    edge_trusted: bool = False,
    client_host: str | None = "127.0.0.1",
) -> Request:
    """构造最小请求对象（只带测试所需头、连接地址与边缘信任态）。

    Args:
        headers: 额外请求头。
        edge_trusted: 是否可信边缘。
        client_host: 连接地址（None 表示无连接信息）。

    Returns:
        Request: Starlette 请求对象。
    """
    raw_headers = [(b"host", b"test")]
    for key, value in cast("ConcurrentStableDict[str, str]", headers or {}).items():
        raw_headers.append((key.lower().encode(), value.encode()))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/api/open/v1/demo",
        "raw_path": b"/api/open/v1/demo",
        "query_string": b"",
        "root_path": "",
        "headers": raw_headers,
        "client": (client_host, 12345) if client_host is not None else None,
        "server": ("test", 80),
        "state": {"edge_trusted": edge_trusted},
    }
    return Request(scope)


class TestResolveOpenClientIp(UnitCase):
    """来源 IP 解析（可信边缘与连接地址分支）。"""

    async def test_untrusted_edge_ignores_forwarded_headers(self) -> None:
        """非可信边缘忽略伪造的 X-Real-IP / X-Forwarded-For，取连接地址。"""
        request = _request(headers={"X-Real-IP": "10.0.0.1", "X-Forwarded-For": "10.0.0.2"}, edge_trusted=False)

        assert resolve_open_client_ip(request) == "127.0.0.1"

    async def test_trusted_edge_uses_real_ip_then_forwarded_then_client(self) -> None:
        """可信边缘：合法 X-Real-IP 优先；非法回落 X-Forwarded-For 首值；均非法回落连接地址。"""
        assert resolve_open_client_ip(_request(headers={"X-Real-IP": " 10.0.0.9 "}, edge_trusted=True)) == "10.0.0.9"

        forwarded_only = _request(headers={"X-Forwarded-For": " 10.0.0.7 , 10.0.0.8"}, edge_trusted=True)
        assert resolve_open_client_ip(forwarded_only) == "10.0.0.7"

        invalid_headers = _request(headers={"X-Real-IP": "bad", "X-Forwarded-For": "also-bad"}, edge_trusted=True)
        assert resolve_open_client_ip(invalid_headers) == "127.0.0.1"

    async def test_missing_client_and_invalid_address(self) -> None:
        """无连接信息返回空串；非法 IP 文本返回空串。"""
        assert resolve_open_client_ip(_request(client_host=None)) == ""
        assert parse_client_ip(None) == ""
        assert parse_client_ip("   ") == ""
        assert parse_client_ip("not-an-ip") == ""
        assert parse_client_ip(" 2001:db8::1 ") == "2001:db8::1"
        assert first_forwarded(None) == ""
        assert first_forwarded("") == ""
        assert first_forwarded(" 10.1.1.1 , 10.2.2.2") == "10.1.1.1"


class TestIpAllowed(UnitCase):
    """IP / CIDR 白名单匹配（空名单 / 脏条目 / 版本与映射分支）。"""

    async def test_empty_whitelist_allows_any_source(self) -> None:
        """空白名单不限制（包括来源 IP 无法解析为空串）。"""
        assert ip_allowed("", []) is True
        assert ip_allowed("not-an-ip", []) is True

    async def test_invalid_source_rejected_when_whitelist_present(self) -> None:
        """白名单非空且来源 IP 非法：fail-closed 拒绝。"""
        assert ip_allowed("", ("10.0.0.0/8",)) is False
        assert ip_allowed("bad-ip", ("10.0.0.0/8",)) is False

    async def test_ipv4_and_ipv6_network_matching(self) -> None:
        """IPv4 / IPv6 单地址与 CIDR 命中；未命中 / 版本不一致拒绝。"""
        entries = ("10.0.0.0/8", "192.168.1.5/32", "2001:db8::/32")

        assert ip_allowed("10.1.2.3", entries) is True
        assert ip_allowed("192.168.1.5", entries) is True
        assert ip_allowed("2001:db8::1", entries) is True
        assert ip_allowed("192.168.1.6", entries) is False
        assert ip_allowed("2001:db9::1", entries) is False
        assert ip_allowed("172.16.0.1", entries) is False

    async def test_ipv4_mapped_ipv6_normalized_and_bad_entries_skipped(self) -> None:
        """IPv4-mapped IPv6 归一为 IPv4 匹配；非法/脏条目跳过不抛错。"""
        entries = ("bad-entry", "", "10.0.0.0/8")

        assert ip_allowed("::ffff:10.1.1.1", entries) is True
        assert ip_allowed("::ffff:192.168.1.1", entries) is False

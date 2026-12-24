"""公共出站 URL 安全校验原语测试（阶段十 04_01；共享 Kiwi 用例 3632）。

覆盖：空 / 非字符串、协议白名单、内嵌凭据、缺主机、非法端口、localhost 别名、字面非全局地址、
公网字面量与域名放行、`allow_private_hosts=True` 跳过主机判定。
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.outbound.safety import ALLOWED_OUTBOUND_SCHEMES, validate_outbound_url
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3632)


class TestOutboundSafety(UnitCase):
    """服务端出站 URL 静态校验。"""

    def test_accepts_public_urls_and_trims(self) -> None:
        """公网域名 / 公网字面 IP 放行，首尾空白去除。"""
        assert list(ALLOWED_OUTBOUND_SCHEMES) == ["http", "https"]
        assert (
            validate_outbound_url("  https://idp.example.com/realms/bms  ", allow_private_hosts=False)
            == "https://idp.example.com/realms/bms"
        )
        assert validate_outbound_url("http://idp.example.com", allow_private_hosts=False) == "http://idp.example.com"
        assert validate_outbound_url("https://8.8.8.8/x", allow_private_hosts=False) == "https://8.8.8.8/x"

    def test_rejects_empty_and_non_string(self) -> None:
        """空串 / 空白 / 非字符串拒绝。"""
        for value in ("", "   ", cast("Any", 123), cast("Any", None)):
            with pytest.raises(ValueError, match="地址不能为空"):
                validate_outbound_url(value, allow_private_hosts=False)

    def test_rejects_malformed_url(self) -> None:
        """`urlsplit` 解析异常 → 出站地址格式非法。"""
        with pytest.raises(ValueError, match="格式非法"):
            validate_outbound_url("http://[", allow_private_hosts=False)

    def test_rejects_bad_scheme(self) -> None:
        """协议仅认 http / https。"""
        for url in ("ftp://idp.example.com", "file:///etc/passwd", "gopher://idp.example.com"):
            with pytest.raises(ValueError, match="协议不受支持"):
                validate_outbound_url(url, allow_private_hosts=False)

    def test_rejects_embedded_credentials(self) -> None:
        """内嵌凭据（userinfo）拒绝。"""
        for url in ("https://user:pass@idp.example.com", "https://user@idp.example.com"):
            with pytest.raises(ValueError, match="不得包含凭据"):
                validate_outbound_url(url, allow_private_hosts=False)

    def test_rejects_missing_host(self) -> None:
        """缺主机名拒绝。"""
        with pytest.raises(ValueError, match="缺主机名"):
            validate_outbound_url("https://", allow_private_hosts=False)

    def test_rejects_invalid_port(self) -> None:
        """非数字端口 / 零端口拒绝。"""
        with pytest.raises(ValueError, match="端口非法"):
            validate_outbound_url("https://idp.example.com:abc", allow_private_hosts=False)
        with pytest.raises(ValueError, match="端口非法"):
            validate_outbound_url("https://idp.example.com:0", allow_private_hosts=False)

    def test_rejects_localhost_aliases(self) -> None:
        """localhost 与 `.localhost` 后缀拒绝。"""
        for url in ("http://localhost:8080", "http://api.localhost/x", "http://LOCALHOST"):
            with pytest.raises(ValueError, match="禁止本机主机"):
                validate_outbound_url(url, allow_private_hosts=False)

    def test_rejects_non_global_literals(self) -> None:
        """回环 / 内网 / 链路本地 / 文档保留字面量拒绝（IPv6 用方括号形式）。"""
        for host in ("127.0.0.1", "10.0.0.5", "172.16.3.4", "192.168.1.10", "169.254.1.1", "192.0.2.10"):
            with pytest.raises(ValueError, match="禁止内网 / 保留地址"):
                validate_outbound_url(f"http://{host}/x", allow_private_hosts=False)
        with pytest.raises(ValueError, match="禁止内网 / 保留地址"):
            validate_outbound_url("http://[::1]/x", allow_private_hosts=False)

    def test_allow_private_hosts_skips_host_check(self) -> None:
        """放行开关为 True 时跳过主机私网判定，协议校验仍生效。"""
        assert validate_outbound_url("http://127.0.0.1:8090/x", allow_private_hosts=True) == "http://127.0.0.1:8090/x"
        assert validate_outbound_url("http://localhost/x", allow_private_hosts=True) == "http://localhost/x"
        assert validate_outbound_url("http://10.0.0.5/x", allow_private_hosts=True) == "http://10.0.0.5/x"
        with pytest.raises(ValueError, match="协议不受支持"):
            validate_outbound_url("ftp://127.0.0.1/x", allow_private_hosts=True)

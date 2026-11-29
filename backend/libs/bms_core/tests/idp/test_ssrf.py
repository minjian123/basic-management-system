"""出站与跳转地址校验（Kiwi 2785）：协议白名单 / 主机静态校验 / 内网豁免 / 浏览器地址口径。

为什么钉住：IdP 行配置里的 `issuer` / `cas_server_url` / `api_base_url` 是**服务端出站**目标，写错就等于
让平台替调用方去访问内网（云元数据、Redis、控制面）；`redirect_uri` 这类只是**浏览器跳转**，不做内网校验，
两者混用会把企业内网 IdP 的正常配置误拒，或把服务端出站放开到内网。
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.core.exceptions import IdpConfigInvalidError
from bms_core.idp.ssrf import validate_browser_url, validate_outbound_url
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2785)


class TestOutboundUrl(UnitCase):
    """服务端出站地址：协议 + 主机双重校验。"""

    def test_accepts_public_host_and_trims(self) -> None:
        """公网域名放行，首尾空白去掉（配置里带空格不应静默失效）。"""
        assert (
            validate_outbound_url("  https://idp.example.com/realms/bms  ", allow_private_hosts=False)
            == "https://idp.example.com/realms/bms"
        )
        assert validate_outbound_url("http://idp.example.com", allow_private_hosts=False) == "http://idp.example.com"

    def test_rejects_non_http_scheme(self) -> None:
        """协议只认 http / https（`file:` / `ftp:` 一律拒，错误码 20064）。"""
        for url in ("ftp://idp.example.com", "file:///etc/passwd", "gopher://idp.example.com"):
            with pytest.raises(IdpConfigInvalidError) as exc:
                validate_outbound_url(url, allow_private_hosts=False)
            self.assert_error(exc.value, code=20064, message="协议不受支持")

    def test_rejects_missing_host_or_empty(self) -> None:
        """空串与缺主机名都拒（拼 URL 前先拦住，避免把请求打到当前主机）。"""
        with pytest.raises(IdpConfigInvalidError, match="地址不能为空"):
            validate_outbound_url("   ", allow_private_hosts=False)
        with pytest.raises(IdpConfigInvalidError, match="缺主机名"):
            validate_outbound_url("https://", allow_private_hosts=False)
        with pytest.raises(IdpConfigInvalidError, match="地址不能为空"):
            validate_outbound_url(cast("Any", 123), allow_private_hosts=False)

    def test_rejects_localhost_alias(self) -> None:
        """本机主机名（含 `.localhost` 通配）拒——回环别名绕过点。"""
        for url in ("http://localhost:8080", "http://api.localhost/x", "http://LOCALHOST"):
            with pytest.raises(IdpConfigInvalidError) as exc:
                validate_outbound_url(url, allow_private_hosts=False)
            self.assert_error(exc.value, code=20064, message="禁止本机主机")

    def test_rejects_non_global_literal_addresses(self) -> None:
        """字面内网 / 回环 / 链路本地 / 文档保留地址拒（`is_global` 为假即拒）。"""
        for host in ("127.0.0.1", "10.0.0.5", "172.16.3.4", "192.168.1.10", "169.254.1.1", "192.0.2.10"):
            with pytest.raises(IdpConfigInvalidError) as exc:
                validate_outbound_url(f"http://{host}/x", allow_private_hosts=False)
            self.assert_error(exc.value, code=20064, message="禁止内网 / 保留地址")

    def test_accepts_public_literal_address(self) -> None:
        """公网字面 IP 放行（校验只拦非全局地址，不拦 IP 形态本身）。"""
        assert validate_outbound_url("https://8.8.8.8/x", allow_private_hosts=False) == "https://8.8.8.8/x"

    def test_private_hosts_allowed_skips_host_check(self) -> None:
        """企业内网 IdP 打开豁免后本机与内网地址放行（协议校验仍生效）。"""
        assert validate_outbound_url("http://127.0.0.1:8090/x", allow_private_hosts=True) == "http://127.0.0.1:8090/x"
        assert validate_outbound_url("http://localhost/x", allow_private_hosts=True) == "http://localhost/x"
        with pytest.raises(IdpConfigInvalidError, match="协议不受支持"):
            validate_outbound_url("ftp://127.0.0.1/x", allow_private_hosts=True)


class TestBrowserUrl(UnitCase):
    """浏览器跳转地址：只校验协议与主机存在。"""

    def test_accepts_internal_callback(self) -> None:
        """内网回调地址放行（浏览器跳转不由服务端发起，不做内网校验）。"""
        assert validate_browser_url("https://sso.example.com/callback?x=1") == "https://sso.example.com/callback?x=1"
        assert validate_browser_url(" http://127.0.0.1:5173/cb ") == "http://127.0.0.1:5173/cb"

    def test_rejects_bad_scheme_and_missing_host(self) -> None:
        """协议与主机存在性仍校验（防 `javascript:` / 相对地址写进配置）。"""
        with pytest.raises(IdpConfigInvalidError) as exc:
            validate_browser_url("javascript:alert(1)")
        self.assert_error(exc.value, code=20064, message="协议不受支持")
        with pytest.raises(IdpConfigInvalidError, match="缺主机名"):
            validate_browser_url("https://")
        with pytest.raises(IdpConfigInvalidError, match="地址不能为空"):
            validate_browser_url("")

"""idp 能力域：外部 IdP 出站 URL 校验（SSRF 防护）。

- `validate_outbound_url`：服务端出站地址（OIDC `issuer` / CAS `cas_server_url` / 企微与钉钉
  `api_base_url`）委托公共出站校验原语 `bms_core.outbound.safety`（协议白名单 + 主机静态校验，
  `allow_private_hosts=True` 跳过主机校验），本域错误统一转译 `IdpConfigInvalidError`（20064）。
- `validate_browser_url`：浏览器跳转地址（`redirect_uri` / `login_url` / `oauth_url`）仅校验
  http/https 协议与主机存在（非服务端出站，不做内网校验）。

口径：**不做 DNS 解析后私网校验**（避免 TOCTOU 与部署复杂度；「域名解析到内网」为已知残留）。
"""

from __future__ import annotations

from urllib.parse import urlsplit

from bms_core.core.concurrent import ConcurrentStableSet
from bms_core.core.exceptions import IdpConfigInvalidError
from bms_core.outbound.safety import validate_outbound_url as _validate_shared_outbound_url

__all__ = [
    "validate_browser_url",
    "validate_outbound_url",
]

_ALLOWED_SCHEMES: ConcurrentStableSet[str] = ConcurrentStableSet({"http", "https"})
"""允许的 URL 协议（浏览器跳转校验）。"""


def validate_outbound_url(url: str, *, allow_private_hosts: bool) -> str:
    """校验服务端出站 URL（委托公共出站校验原语）。

    Args:
        url: 出站地址（如 `https://idp.example.com/realms/bms`）。
        allow_private_hosts: 是否允许私网 / 回环主机（企业内网 IdP 场景）。

    Returns:
        str: 去空白后的地址。

    Raises:
        IdpConfigInvalidError: 地址为空 / 协议非 http(s) / 内嵌凭据 / 缺主机 / 端口非法 /
            命中禁止主机（`20064`）。
    """
    try:
        return _validate_shared_outbound_url(url, allow_private_hosts=allow_private_hosts)
    except ValueError as exc:
        raise IdpConfigInvalidError(str(exc)) from exc


def validate_browser_url(url: str) -> str:
    """校验浏览器跳转地址（仅 http/https 协议 + 主机存在）。

    Args:
        url: 跳转地址（`redirect_uri` / `login_url` / `oauth_url`）。

    Returns:
        str: 去空白后的地址。

    Raises:
        IdpConfigInvalidError: 地址为空 / 协议非 http(s) / 缺主机（`20064`）。
    """
    text = _normalize_url(url)
    parts = urlsplit(text)
    if parts.scheme.lower() not in _ALLOWED_SCHEMES:
        raise IdpConfigInvalidError("跳转地址协议不受支持（仅 http / https）")
    if not (parts.hostname or ""):
        raise IdpConfigInvalidError("跳转地址缺主机名")
    return text


def _normalize_url(url: object) -> str:
    """归一化 URL 输入（须为非空字符串）。

    Args:
        url: 原始值。

    Returns:
        str: 去空白后的地址。

    Raises:
        IdpConfigInvalidError: 值为空或非字符串（`20064`）。
    """
    if not isinstance(url, str) or not url.strip():
        raise IdpConfigInvalidError("地址不能为空")
    return url.strip()

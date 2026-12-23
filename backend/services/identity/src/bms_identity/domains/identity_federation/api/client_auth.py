"""客户端凭证解析：OAuth2 令牌端点（OIDC `/token` 与开放接口 `/api/open/token`）共用。

- `resolve_client_credentials`：`Authorization: Basic` 头（`client_id:client_secret`）解析成功优先，
  否则回落表单 `client_id` / `client_secret`（与 OIDC `/token` 既有口径一致）；
- `form_str`：读表单字符串字段（缺失 / 非字符串返回 None）；
- `decode_basic_credentials`：解析 Basic 头（保留 `oidc._decode_basic` 别名供既有用例直调）。
"""

from __future__ import annotations

import base64

from starlette.datastructures import FormData
from starlette.requests import Request

__all__ = [
    "decode_basic_credentials",
    "form_str",
    "resolve_client_credentials",
]


def form_str(form: FormData, key: str) -> str | None:
    """读表单字符串字段（缺失 / 空串 / 非字符串返回 None）。

    Args:
        form: 表单数据。
        key: 字段名。

    Returns:
        str | None: 字段值；缺失或非字符串为 None。
    """
    raw = form.get(key)
    return raw if isinstance(raw, str) and raw != "" else None


def decode_basic_credentials(encoded: str) -> tuple[str, str] | None:
    """解析 Basic 认证（`client_id:client_secret`）。

    Args:
        encoded: Base64 编码串（不含 `Basic ` 前缀）。

    Returns:
        tuple[str, str] | None: 解析结果；非法为 None。
    """
    try:
        raw = base64.b64decode(encoded.strip(), validate=True).decode("utf-8")
    except ValueError, UnicodeDecodeError:
        return None
    if ":" not in raw:
        return None
    client_id, _, secret = raw.partition(":")
    return client_id, secret


def resolve_client_credentials(request: Request, form: FormData) -> tuple[str | None, str | None]:
    """解析客户端认证（Basic 头优先，其次表单）。

    Args:
        request: 请求对象（读取 Authorization 头）。
        form: 表单数据。

    Returns:
        tuple[str | None, str | None]: (client_id, client_secret)。
    """
    authorization = request.headers.get("authorization") or ""
    if authorization.lower().startswith("basic "):
        decoded = decode_basic_credentials(authorization[6:])
        if decoded is not None:
            return decoded
    return form_str(form, "client_id"), form_str(form, "client_secret")

# pyright: reportUnknownVariableType=false, reportUnknownMemberType=false, reportUnknownArgumentType=false
# 理由：宿主生成的测试服务密钥经本地 JSON 读取，字段做运行期兜底。
"""服务令牌签发助手：用装配夹具注入的测试密钥签服务 JWT（跨服务用例共用）。

为什么需要：装配态应用走**真实鉴权**，服务间端点的白名单校验（`sub` ∈ identity / platform）
必须用**合法签名的服务令牌**才能验证；用替身替换 `get_token_verifier` 属「改装配状态」，
已按 测试体系 口径禁止。

密钥来源：装配夹具在装配前把测试密钥写到 `BMS_TEST_SERVICE_TOKEN__KEYS` /
`BMS_TEST_SERVICE_TOKEN__ACTIVE_KID`（`ops.contract_smoke.smoke_service_token_keys` 生成）。
用 `BMS_TEST_` 前缀是为了避开**每例的配置隔离夹具**——它清空 `BMS_*`，不清 `BMS_TEST_*`。
"""

from __future__ import annotations

import json
import os
import time
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from joserfc import jwt
from joserfc.jwk import RSAKey

from bms_core.oauth.token import (
    DEFAULT_SERVICE_TOKEN_ISSUER,
    SERVICE_DOMAIN_CLAIM,
    SERVICE_DOMAIN_SEPARATOR,
    SERVICE_TOKEN_TYPE,
    TOKEN_AUDIENCE_SERVICE,
)

_KEYS_ENV = "BMS_TEST_SERVICE_TOKEN__KEYS"
"""测试密钥环境变量（`BMS_TEST_` 前缀）。"""

_KID_ENV = "BMS_TEST_SERVICE_TOKEN__ACTIVE_KID"
"""当前签名 kid 的环境变量。"""

_TTL = 300
"""签发有效期（秒）：仅覆盖单条用例的执行窗口。"""


def _host_service_secret() -> tuple[str, str] | None:
    """宿主生成的测试服务令牌密钥（`BMS_TEST_SYSTEM_SECRETS` 指向的本地文件）。"""
    raw_path = os.environ.get("BMS_TEST_SYSTEM_SECRETS", "").strip()
    if not raw_path:
        manifest = os.environ.get("BMS_TEST_SYSTEM_MANIFEST", "").strip()
        if manifest:
            candidate = Path(manifest).parent
            try:
                run_id = str(json.loads((candidate / "runtime.json").read_text(encoding="utf-8")).get("run_id", ""))
            except OSError, json.JSONDecodeError:
                run_id = ""
            if run_id:
                secret_path = candidate / run_id / "secrets.json"
                if secret_path.is_file():
                    raw_path = str(secret_path)
    if not raw_path or not Path(raw_path).is_file():
        return None
    try:
        data = json.loads(Path(raw_path).read_text(encoding="utf-8"))
    except OSError, json.JSONDecodeError:
        return None
    section = data.get("service") if isinstance(data, dict) else None
    if not isinstance(section, dict):
        return None
    kid = str(section.get("kid") or "")
    private = str(section.get("private_key") or "")
    if not kid or not private:
        return None
    keys_json = json.dumps(
        {kid: {"algorithm": "RS256", "public_key": str(section.get("public_key") or ""), "private_key": private}}
    )
    return kid, keys_json


def issue_service_token(service: str, *, domains: tuple[str, ...] = ()) -> str:
    """签一枚服务 JWT（`typ=service`、`aud=service`，`sub` / `service` 同为服务标识）。

    能力判定有两道：**域归属**（令牌 `domains` claim 须含被调能力所属域）与**能力分配**。
    要访问 `platform.user.query` 这类按能力分配的端点，`domains` 必须带上 `user`。

    Args:
        service: 服务标识（`identity` / `platform` / `gateway` 等）。
        domains: 令牌声明的承载业务域（空格分隔写入 `domains` claim）。

    Returns:
        str: 紧凑 JWT。

    Raises:
        RuntimeError: 装配夹具没跑（测试密钥未注入）。
    """
    raw = os.environ.get(_KEYS_ENV, "")
    kid = os.environ.get(_KID_ENV, "")
    if not raw or not kid:
        host = _host_service_secret()
        if host is not None:
            kid, raw = host
    if not raw or not kid:
        raise RuntimeError(
            "服务令牌测试密钥未注入：请先启动全局测试宿主（python -m tests_support.test_system_host start）"
        )
    private = str(json.loads(raw)[kid].get("private_key") or "")
    if not private:
        raise RuntimeError(f"服务令牌密钥 {kid} 缺私钥，无法签发")
    key = RSAKey.import_key(private)
    now = int(time.time())
    claims = {
        "iss": DEFAULT_SERVICE_TOKEN_ISSUER,
        "sub": service,
        "aud": TOKEN_AUDIENCE_SERVICE,
        "exp": now + _TTL,
        "iat": now,
        "jti": uuid.uuid4().hex,
        "scope": "",
        "typ": SERVICE_TOKEN_TYPE,
        "service": service,
    }
    if domains:
        claims[SERVICE_DOMAIN_CLAIM] = SERVICE_DOMAIN_SEPARATOR.join(domains)
    return jwt.encode({"alg": "RS256", "kid": kid}, claims, key)


@asynccontextmanager
async def service_client(app: Any, service: str, *, domains: tuple[str, ...] = ()) -> AsyncGenerator[httpx.AsyncClient]:
    """以服务身份访问装配态应用的 ASGI 客户端（服务间端点专用）。

    为什么单独提供：内部端点鉴权是 `require_service(...)` / 能力分配判定，必须用**真服务令牌**；
    用户票据与匿名客户端一律拒。把「签令牌 + 建客户端」收在一处，用例只写业务意图。

    Args:
        app: 装配态应用（`self.app`）。
        service: 服务标识（`identity` / `platform` / `notification` 等）。
        domains: 令牌承载业务域（按能力分配的端点需要）。

    Yields:
        httpx.AsyncClient: 带服务令牌头的客户端。
    """
    headers = {"Authorization": f"Bearer {issue_service_token(service, domains=domains)}"}
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test", headers=headers) as client:
        yield client


@asynccontextmanager
async def service_http(
    service_key: str,
    identity_service: str = "identity",
    *,
    domains: tuple[str, ...] = (),
    tenant_id: str = "1001",
) -> AsyncGenerator[httpx.AsyncClient]:
    """以真实 HTTP + 服务 JWT 访问全局已启动系统中的某服务（15_07 系统模型）。

    Args:
        service_key: 目标服务键（运行清单中的服务）。
        identity_service: 服务令牌的调用方服务标识。
        domains: 服务令牌承载业务域。
        tenant_id: 租户主键请求头（内部服务调用统一传主键）。

    Yields:
        httpx.AsyncClient: 指向真实服务的异步客户端。
    """
    from tests_support.case_providers import service_url

    headers = {
        "Authorization": f"Bearer {issue_service_token(identity_service, domains=domains)}",
        "X-Tenant-ID": tenant_id,
    }
    async with httpx.AsyncClient(base_url=service_url(service_key), headers=headers, timeout=30.0) as client:
        yield client

# pyright: reportUnknownVariableType=false, reportUnknownMemberType=false, reportUnknownArgumentType=false
# 理由：宿主生成的测试密钥为本地 JSON 文件，读取后按运行期字段做类型兜底。
"""系统档测试客户端助手：测试用户令牌密钥对 + 签发 access + 默认鉴权头。

`require_auth` 真实化后，接口用例经真实 HTTP 访问全局宿主，默认携带真实签名用户令牌
（`aud=api`、`type=access`，`jti` 与会话 id 同值）与 `X-Tenant-ID` 租户头（模拟网关注入）；
登录态会话标记写入共享真实 Redis（按运行级键前缀），校验由服务端真实会话存储完成。

- 密钥优先取全局测试宿主生成的一次性密钥文件（所有服务进程与 worker 共享），本地局部组件用例
  缺宿主密钥时进程内惰性生成、仅存内存不落仓库。
- 令牌 `iss=bms`、`aud=api`，与 `[user_token].issuer` / `UnifiedTokenVerifier` 口径一致。
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path

from joserfc import jwt
from joserfc.jwk import RSAKey
from pytest import MonkeyPatch

from bms_core.core.concurrent import ConcurrentStableFrozenDict

TEST_KID = "usr-test"
"""测试用户令牌密钥 kid（须带 `usr-` 前缀）。"""

TEST_ISSUER = "bms"
"""测试用户令牌签发方（与 `[user_token].issuer` 一致）。"""

TEST_SUBJECT = "1001"
"""默认测试用户主体（数字 id）。"""

TEST_SESSION_ID = "1001"
"""默认测试会话 id（= access `jti`）。"""

TEST_TENANT_ID = "1001"
"""默认测试租户主键（雪花 id 十进制字符串；与演示租户映射一致）。"""

TEST_TENANT_CODE = "demo"
"""默认测试租户编码（对外协议 / 展示用；内部标识一律用 `TEST_TENANT_ID`）。"""

TOKEN_AUDIENCE_API = "api"
"""用户令牌受众。"""

_ACCESS_TTL = 1800


def _host_secrets_path() -> Path | None:
    """宿主生成的测试密钥文件（本地进程未注入宿主密钥时返回 None）。"""
    raw = os.environ.get("BMS_TEST_SYSTEM_SECRETS", "").strip()
    if raw:
        path = Path(raw)
        if path.is_file():
            return path
    manifest = os.environ.get("BMS_TEST_SYSTEM_MANIFEST", "").strip()
    if manifest:
        candidate = Path(manifest).parent
        run_id = ""
        try:
            run_id = str(json.loads((candidate / "runtime.json").read_text(encoding="utf-8")).get("run_id", ""))
        except OSError, json.JSONDecodeError:
            run_id = ""
        if run_id:
            secrets = candidate / run_id / "secrets.json"
            if secrets.is_file():
                return secrets
    return None


def _host_secret(section: str) -> dict[str, str] | None:
    path = _host_secrets_path()
    if path is None:
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError, json.JSONDecodeError:
        return None
    data = raw.get(section) if isinstance(raw, dict) else None
    if not isinstance(data, dict):
        return None
    return {str(key): str(value) for key, value in data.items()}


@lru_cache(maxsize=1)
def _local_key_pems() -> tuple[str, str]:
    """本地生成的测试用户令牌 RSA 密钥对（无宿主密钥时兜底，进程内复用）。

    Returns:
        tuple[str, str]: (公钥 PEM, 私钥 PEM)。
    """
    key = RSAKey.generate_key(2048, private=True)
    return key.as_pem(private=False).decode(), key.as_pem(private=True).decode()


def _key_pems() -> tuple[str, str]:
    """取测试用户令牌 RSA 密钥对（优先宿主注入的同一把密钥，缺省本地生成）。

    宿主密钥随 `BMS_TEST_SYSTEM_SECRETS` / 运行清单变化（同进程多轮或临时宿主各自生成），
    故不做跨调用缓存；仅无宿主密钥时的本地兜底密钥对按进程缓存复用。

    Returns:
        tuple[str, str]: (公钥 PEM, 私钥 PEM)。
    """
    host = _host_secret("user")
    if host and host.get("public_key") and host.get("private_key"):
        return host["public_key"], host["private_key"]
    return _local_key_pems()


def configure_token_env(
    monkeypatch: MonkeyPatch | None = None, *, set_env: Callable[[str, str], None] | None = None
) -> None:
    """把测试密钥写入 `[security].keys` 环境变量（供应用装配真实校验器）。

    函数级夹具传 `monkeypatch`（退出自动还原）；模块级夹具传 `set_env`（由调用方负责还原），
    两者写的是同一份键值，避免模块装配另写一套密钥注入。

    Args:
        monkeypatch: pytest `monkeypatch` 夹具。
        set_env: 环境变量写入函数（与 `monkeypatch.setenv` 同形）。

    Raises:
        ValueError: 两者都未提供。
    """
    setter = set_env if set_env is not None else (monkeypatch.setenv if monkeypatch is not None else None)
    if setter is None:
        raise ValueError("configure_token_env 需要 monkeypatch 或 set_env 之一")
    host = _host_secret("user")
    if host and host.get("kid"):
        kid = host["kid"]
        public_key, private_key = host["public_key"], host["private_key"]
    else:
        kid = TEST_KID
        public_key, private_key = _key_pems()
    keys = {kid: {"algorithm": "RS256", "public_key": public_key, "private_key": private_key}}
    setter("BMS_SECURITY__KEYS", json.dumps(keys))
    setter("BMS_SECURITY__ACTIVE_KID", kid)


def issue_access_token(
    subject: str = TEST_SUBJECT,
    session_id: str = TEST_SESSION_ID,
    tenant: str | None = TEST_TENANT_ID,
    scopes: tuple[str, ...] = (),
) -> str:
    """签发一枚测试用户 access 令牌（同步，可直接在夹具内调用）。

    Args:
        subject: 用户主体。
        session_id: 会话 id（`jti`）。
        tenant: 租户主键（雪花 id 十进制字符串；None 不写租户声明）。
        scopes: 授权范围（非空时写 `scope`）。

    Returns:
        str: access 令牌紧凑串。
    """
    _, private_key = _key_pems()
    host = _host_secret("user")
    kid = host.get("kid") if host and host.get("kid") else TEST_KID
    now = int(time.time())
    claims: dict[str, object] = {
        "iss": TEST_ISSUER,
        "sub": subject,
        "aud": TOKEN_AUDIENCE_API,
        "jti": session_id,
        "type": "access",
        "exp": now + _ACCESS_TTL,
        "iat": now,
    }
    if tenant:
        claims["tenant_id"] = tenant
        _ensure_session_marker(session_id=session_id, tenant=tenant, subject=subject)
    if scopes:
        claims["scope"] = " ".join(scopes)
    return jwt.encode({"alg": "RS256", "kid": kid}, claims, RSAKey.import_key(private_key))


def _ensure_session_marker(*, session_id: str, tenant: str, subject: str) -> None:
    """在共享真实 Redis 写入登录态会话标记（模拟登录接口写会话标记）。

    Args:
        session_id: 会话 id（JWT `jti`）。
        tenant: 租户主键（会话标记租户位）。
        subject: 用户主体（数字 id 字符串）。
    """
    manifest = os.environ.get("BMS_TEST_SYSTEM_MANIFEST", "").strip()
    if not manifest:
        return
    try:
        run_id = str(json.loads(Path(manifest).read_text(encoding="utf-8")).get("run_id", ""))
        from bms_core.core.keyspace import key_prefix_scope
        from bms_core.session.base import DEFAULT_SESSION_TTL, build_session_key
        from tests_support import test_system_host as host

        redis_url, db, prefix = host._redis_settings(run_id)  # pyright: ignore[reportPrivateUsage]
        with key_prefix_scope(prefix):
            session_key = build_session_key(session_id, tenant=tenant)
        import redis

        client = redis.Redis.from_url(
            redis_url, db=db, decode_responses=True, socket_timeout=3.0, socket_connect_timeout=3.0
        )
        try:
            payload = json.dumps(
                {"user_id": int(subject) if subject.isdigit() else subject, "tenant": tenant, "ip": None, "ua": None},
                ensure_ascii=False,
            )
            client.set(session_key, payload, ex=DEFAULT_SESSION_TTL)
        finally:
            client.close()
    except Exception:
        return


def auth_headers(
    subject: str = TEST_SUBJECT,
    session_id: str = TEST_SESSION_ID,
    tenant: str | None = TEST_TENANT_ID,
    scopes: tuple[str, ...] = (),
) -> ConcurrentStableFrozenDict[str, str]:
    """默认鉴权头（`Authorization: Bearer <测试 access>`）。

    Args:
        subject: 用户主体。
        session_id: 会话 id。
        tenant: 租户主键（雪花 id 十进制字符串）。
        scopes: 授权范围。

    Returns:
        ConcurrentStableFrozenDict[str, str]: 请求头映射（不可变值对象）。
    """
    headers: ConcurrentStableFrozenDict[str, str] = ConcurrentStableFrozenDict(
        {"Authorization": f"Bearer {issue_access_token(subject, session_id, tenant, scopes)}"}
    )
    if tenant:
        headers = ConcurrentStableFrozenDict(
            {**headers, "X-Tenant-ID": tenant}  # bare-collections:allow - 头部映射构造
        )
    return headers

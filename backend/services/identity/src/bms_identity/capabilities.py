"""认证与身份服务的跨产品能力名常量。

能力名与 `deploy/registry/identity.toml` 的 `[[collaborations]].name` 同名同值，
供内部端点 `require_capability(...)` 与测试引用；改动须与清单同批。
"""

from __future__ import annotations

__all__ = ["CAPABILITY_IDENTITY_CLIENT_CONFIG", "CAPABILITY_IDENTITY_CLIENT_VERIFY"]

CAPABILITY_IDENTITY_CLIENT_VERIFY = "identity.identity_federation.client-verify"
"""客户端凭证校验与配置读取只读能力（`kind=read`；提供方 identity；默认消费方 open）。"""

CAPABILITY_IDENTITY_CLIENT_CONFIG = "identity.identity_federation.client-config"
"""客户端配置读取只读能力（按 `client_id` 取白名单/状态；`kind=read`；默认消费方 open）。"""

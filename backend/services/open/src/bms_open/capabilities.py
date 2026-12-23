"""开放接口服务的跨产品能力常量与消费使用声明。

- 作为**消费方**：客户端凭证校验与配置读取能力 `identity.identity_federation.client-verify`，
  声明 `degrade=none`（不可达 / 失败即整体失败，绝不放行未校验请求；令牌签发与调用校验不得降级）；
- 能力名与提供方 `deploy/registry/identity.toml` 逐字一致，改动须与提供方清单同批。
"""

from __future__ import annotations

from bms_core.collaboration.usage import DEGRADE_NONE, CapabilityUsage
from bms_core.core.concurrent import ConcurrentStableList

__all__ = [
    "CAPABILITY_IDENTITY_CLIENT_CONFIG",
    "CAPABILITY_IDENTITY_CLIENT_VERIFY",
    "OPEN_CAPABILITY_USAGES",
]

CAPABILITY_IDENTITY_CLIENT_VERIFY = "identity.identity_federation.client-verify"
"""客户端凭证校验与配置读取只读能力（提供方 identity；默认消费方 open；不降级）。"""

CAPABILITY_IDENTITY_CLIENT_CONFIG = "identity.identity_federation.client-config"
"""客户端配置读取只读能力（提供方 identity；默认消费方 open；按 client_id 取白名单 / 状态；不降级）。"""

OPEN_CAPABILITY_USAGES: ConcurrentStableList[CapabilityUsage] = ConcurrentStableList(
    (
        CapabilityUsage(name=CAPABILITY_IDENTITY_CLIENT_VERIFY, degrade=DEGRADE_NONE),
        CapabilityUsage(name=CAPABILITY_IDENTITY_CLIENT_CONFIG, degrade=DEGRADE_NONE),
    )
)
"""本服务对外部能力的使用声明（fail-closed，不声明降级）。"""

"""JWT 测试密钥助手：进程内生成 RSA / EC 密钥对并导出 PEM（令牌自签与验签类用例共用）。

为什么需要：签验链路必须用**真密钥**跑——对 joserfc 来说「替身密钥」等于没有可验签的签名，测不出
算法白名单、kid 选键与公钥分发；密钥一次生成后按算法缓存，避免每个用例重复生成 2048 位 RSA
（并行档下每个 worker 各自生成一份，互不共享进程内存）。

密钥只存在于测试进程内存与 PEM 字符串中，不落盘、不入仓、不写日志。
"""

from __future__ import annotations

from functools import lru_cache

from joserfc.jwk import ECKey, RSAKey

__all__ = ["pem_pair", "token_key"]

_RSA_BITS = 2048
"""RSA 密钥长度（与生产 `[security].keys` 同口径）。"""

_EC_CURVE = "P-256"
"""EC 曲线（ES256 对应曲线）。"""


@lru_cache(maxsize=8)
def pem_pair(algorithm: str = "RS256") -> tuple[str, str]:
    """生成（私钥 PEM, 公钥 PEM）密钥对，按算法缓存。

    Args:
        algorithm: 签名算法（`RS256` 走 RSA、`ES256` 走 EC）。

    Returns:
        tuple[str, str]: 私钥 PEM 与公钥 PEM。
    """
    key = RSAKey.generate_key(_RSA_BITS) if algorithm.startswith("RS") else ECKey.generate_key(_EC_CURVE)
    return key.as_pem(private=True).decode("ascii"), key.as_pem(private=False).decode("ascii")


def token_key(kid: str, *, algorithm: str = "RS256", with_private: bool = True) -> object:
    """构造 `bms_core.oauth.keys.TokenKey`（同算法复用同一密钥对）。

    Args:
        kid: 密钥标识（用户令牌 / OIDC Provider 需带 `usr-` 前缀）。
        algorithm: 签名算法（`RS256` / `ES256`）。
        with_private: 是否带私钥（False 表示只发布公钥的验签侧）。

    Returns:
        object: `TokenKey` 实例（延迟导入，避免助手模块反向依赖基座）。
    """
    from bms_core.oauth.keys import TokenKey

    private_pem, public_pem = pem_pair(algorithm)
    return TokenKey(
        kid=kid,
        algorithm=algorithm,
        public_key=public_pem,
        private_key=private_pem if with_private else "",
    )

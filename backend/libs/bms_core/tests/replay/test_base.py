"""防重放校验契约与编排（Kiwi 2944）。

为什么钉住：`verify` 是**模板方法**，短路顺序固定为「时间窗 → 签名 → nonce 去重」，这个顺序决定了两件事：
① 超窗请求不消耗 nonce（否则攻击者可用过期时间戳把合法 nonce 占满）；
② 签名错误不查 nonce（避免把伪造请求写进去重存储）。
`require` 是接口层一行接入，失败必须抛 `AuthError`（20001 / 401），不能返回布尔让调用方自己判。
时间窗边界是 `>` 而不是 `>=`（±5 分钟整点仍放行）。
"""

# pyright: reportAbstractUsage=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableList, ConcurrentStableSet
from bms_core.core.config import Settings
from bms_core.core.exceptions import AuthError
from bms_core.core.security import SIGNATURE_HEADER, SignatureCodec
from bms_core.replay import base as base_module
from bms_core.replay.base import (
    NONCE_HEADER,
    REPLAY_WINDOW,
    TIMESTAMP_HEADER,
    BaseReplayGuard,
    ReplayDecision,
    ReplayReason,
    get_replay_guard,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2944)

_SECRET = "s3cr3t"
_METHOD = "POST"
_PATH = "/open/v1/orders"
_BODY = '{"order_id":"1001"}'
_NOW = 1_767_000_000


def _request(settings: Settings) -> Any:
    """构造只读装配配置的请求载体。

    Args:
        settings: 应用配置。

    Returns:
        Any: 轻量请求替身。
    """
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))


def _signature(timestamp: int, nonce: str, *, secret: str = _SECRET) -> str:
    """按契约串料计算签名。

    Args:
        timestamp: 请求时间戳。
        nonce: 随机串。
        secret: 密钥。

    Returns:
        str: hex 小写签名。
    """
    return SignatureCodec().sign(
        secret=secret, method=_METHOD, path=_PATH, timestamp=timestamp, nonce=nonce, body=_BODY
    )


class _Guard(BaseReplayGuard):
    """可控制 nonce 占用结果的守卫（业务端口替身，非引擎 / 会话替身）。"""

    auto_register = False
    plugin_name = "recording"

    def __init__(self) -> None:
        """初始化占用记录。"""
        super().__init__()
        self.used: ConcurrentStableSet[str] = ConcurrentStableSet()
        self.claim_ttls: ConcurrentStableList[int] = ConcurrentStableList()

    async def claim_nonce(self, nonce: str, *, ttl: int = REPLAY_WINDOW) -> bool:
        """首次占用 True，重复 False。"""
        self.claim_ttls.add(ttl)
        if nonce in self.used:
            return False
        self.used.add(nonce)
        return True


class _GuardCase(UnitCase):
    """公共前置：每个用例一条新的守卫（nonce 占用表不跨用例）。"""

    def setup_guard(self) -> _Guard:
        """创建守卫实例。

        Returns:
            _Guard: 新守卫。
        """
        return _Guard()


class TestCatalogs(UnitCase):
    """请求头常量与拒绝原因。"""

    def test_header_and_window_constants(self) -> None:
        """三个请求头名与 300 秒窗口是开放接口对接契约。"""
        assert TIMESTAMP_HEADER == "X-Timestamp"
        assert NONCE_HEADER == "X-Nonce"
        assert SIGNATURE_HEADER == "X-Signature"
        assert REPLAY_WINDOW == 300

    def test_reason_values_and_decision_defaults(self) -> None:
        """三种拒绝原因固定；放行时原因为空。"""
        assert (ReplayReason.EXPIRED, ReplayReason.BAD_SIGNATURE, ReplayReason.REPLAYED) == (
            "expired",
            "bad_signature",
            "replayed",
        )
        assert ReplayDecision(allowed=True).reason is None
        assert ReplayDecision(allowed=False, reason=ReplayReason.REPLAYED).allowed is False

    def test_guard_contract_is_abstract(self) -> None:
        """未实现 `claim_nonce` 前不得实例化；能力域键与插件键一致。"""
        with pytest.raises(TypeError):
            BaseReplayGuard()

        assert BaseReplayGuard.key == "replay_guard"
        assert BaseReplayGuard.plugin_key == "replay_guard"


class TestVerify(_GuardCase):
    """模板方法：时间窗 → 签名 → nonce 去重（短路）。"""

    async def test_valid_request_is_allowed_and_consumes_nonce(self) -> None:
        """时间窗内 + 签名正确 → 放行并占用 nonce（TTL 与窗口对齐）。"""
        guard = self.setup_guard()

        decision = await guard.verify(
            method=_METHOD,
            path=_PATH,
            timestamp=_NOW,
            nonce="nonce-1",
            signature=_signature(_NOW, "nonce-1"),
            secret=_SECRET,
            body=_BODY,
            now=_NOW,
        )

        assert decision.allowed is True
        assert decision.reason is None
        assert "nonce-1" in guard.used
        assert list(guard.claim_ttls) == [REPLAY_WINDOW]

    async def test_expired_request_is_rejected_before_nonce(self) -> None:
        """超窗即拒，且不消耗 nonce（不给伪造者占位的机会）。"""
        guard = self.setup_guard()

        decision = await guard.verify(
            method=_METHOD,
            path=_PATH,
            timestamp=_NOW - REPLAY_WINDOW - 1,
            nonce="nonce-2",
            signature=_signature(_NOW - REPLAY_WINDOW - 1, "nonce-2"),
            secret=_SECRET,
            body=_BODY,
            now=_NOW,
        )

        assert decision.reason == ReplayReason.EXPIRED
        assert "nonce-2" not in guard.used
        assert not list(guard.claim_ttls)

    async def test_window_edge_is_allowed(self) -> None:
        """恰好落在 ±窗口整点仍放行（判据是严格大于）。"""
        guard = self.setup_guard()
        timestamp = _NOW - REPLAY_WINDOW

        decision = await guard.verify(
            method=_METHOD,
            path=_PATH,
            timestamp=timestamp,
            nonce="nonce-3",
            signature=_signature(timestamp, "nonce-3"),
            secret=_SECRET,
            body=_BODY,
            now=_NOW,
        )

        assert decision.allowed is True

    async def test_bad_signature_is_rejected_and_keeps_nonce_free(self) -> None:
        """签名不符即拒，不占用 nonce。"""
        guard = self.setup_guard()

        decision = await guard.verify(
            method=_METHOD,
            path=_PATH,
            timestamp=_NOW,
            nonce="nonce-4",
            signature=_signature(_NOW, "nonce-4", secret="other"),
            secret=_SECRET,
            body=_BODY,
            now=_NOW,
        )

        assert decision.reason == ReplayReason.BAD_SIGNATURE
        assert "nonce-4" not in guard.used

    async def test_replayed_nonce_is_rejected(self) -> None:
        """窗口内重复 nonce 即拒（签名与时间都合法）。"""
        guard = self.setup_guard()

        first = await guard.verify(
            method=_METHOD,
            path=_PATH,
            timestamp=_NOW,
            nonce="nonce-5",
            signature=_signature(_NOW, "nonce-5"),
            secret=_SECRET,
            body=_BODY,
            now=_NOW,
        )
        second = await guard.verify(
            method=_METHOD,
            path=_PATH,
            timestamp=_NOW,
            nonce="nonce-5",
            signature=_signature(_NOW, "nonce-5"),
            secret=_SECRET,
            body=_BODY,
            now=_NOW,
        )

        assert first.allowed is True
        assert second.reason == ReplayReason.REPLAYED

    async def test_custom_window_narrows_check(self) -> None:
        """窗口参数可收窄（对接方按自己的口径传）。"""
        guard = self.setup_guard()
        timestamp = _NOW - 10

        decision = await guard.verify(
            method=_METHOD,
            path=_PATH,
            timestamp=timestamp,
            nonce="nonce-6",
            signature=_signature(timestamp, "nonce-6"),
            secret=_SECRET,
            body=_BODY,
            window=5,
            now=_NOW,
        )

        assert decision.reason == ReplayReason.EXPIRED


class TestRequire(_GuardCase):
    """强制校验：失败抛鉴权错。"""

    async def test_require_returns_decision_when_allowed(self) -> None:
        """通过时返回判定结果（供调用方记录来源）。"""
        guard = self.setup_guard()

        decision = await guard.require(
            method=_METHOD,
            path=_PATH,
            timestamp=_NOW,
            nonce="nonce-7",
            signature=_signature(_NOW, "nonce-7"),
            secret=_SECRET,
            body=_BODY,
            now=_NOW,
        )

        assert decision.allowed is True

    async def test_require_raises_auth_error_on_failure(self) -> None:
        """任一失败都抛 AuthError（20001 / 401），不返回布尔。"""
        guard = self.setup_guard()

        with pytest.raises(AuthError) as exc:
            await guard.require(
                method=_METHOD,
                path=_PATH,
                timestamp=_NOW,
                nonce="nonce-8",
                signature="bad",
                secret=_SECRET,
                body=_BODY,
                now=_NOW,
            )

        assert exc.value.code == 20001
        assert exc.value.http_status == 401


class TestProvider(UnitCase):
    """依赖注入提供者。"""

    def test_provider_passes_config_and_contract_version(self) -> None:
        """把配置实现名与契约版本原样交给解析器。"""
        settings = Settings()
        sentinel = SimpleNamespace()
        recorded: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            recorded.add((plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(base_module, "resolve_plugin", _resolve)

        assert get_replay_guard(_request(settings)) is sentinel
        assert list(recorded) == [("replay_guard", settings.replay_guard.provider, BaseReplayGuard.contract_version)]

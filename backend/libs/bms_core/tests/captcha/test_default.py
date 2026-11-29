"""验证码真实实现（Kiwi 2869）。

为什么钉住：这是认证链上唯一「服务端出题 + 一次性校验」的实现，失败面全在细节里——
- 挑战**一次性**：校验用 `GETDEL` 原子取出，取出即失效，失败则回写并累计次数（可重试）；
- 滑块**答案不下发**：缺口横坐标只存 Redis，判定靠「落点容差 + 轨迹合理性」双因子，
  「瞬移且像素级对准」判机器人，其余人类形态一律放行（判据写反会把真人挡在登录外）；
- 短信**不放行沉默**：限次（冷却 / 账号 / IP 三维）、渠道未送达、存储不可用三种情况都必须显式失败并删除
  已写入的挑战，否则会出现「收不到码但服务说已发送」或「渠道崩了仍能校验」；
- 存储不可用时 fail-closed：出题与判定都不放行。

外部依赖只有 Redis（经 fakeredis 承载，CI 无外部 Redis）与 Pillow（真出图），不连外部服务。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false
# pyright: reportUnknownVariableType=false

from __future__ import annotations

import base64
import json
from typing import Any, cast

import fakeredis.aioredis
import pytest
from redis.exceptions import RedisError

from bms_core.captcha.base import (
    CAPTCHA_SCENE_CHANNELS,
    CAPTCHA_TTL,
    NULL_CAPTCHA_PAYLOAD,
    SMS_CAPTCHA_TTL,
    CaptchaCredential,
    CaptchaKind,
    build_captcha_key,
)
from bms_core.captcha.default import (
    CAPTCHA_CHARS,
    SMS_CAPTCHA_DIGITS,
    SMS_CAPTCHA_TEMPLATE,
    CaptchaImageOptions,
    CaptchaSliderOptions,
    CaptchaSmsOptions,
    DefaultCaptcha,
    _channel_enabled,
    _dump,
    _load,
    _parse_bool,
    _parse_int,
    _resolve_channels,
)
from bms_core.config.base import BaseConfigSource
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.context import reset_current_client_ip, set_current_client_ip
from bms_core.core.error_codes import ErrorCode
from bms_core.core.exceptions import (
    CaptchaExpiredError,
    CaptchaTooFrequentError,
    CaptchaVerifyError,
    ParamError,
    PluginError,
    RedisUnavailableError,
    ServiceUnavailableError,
)
from bms_core.notify.base import BaseNotifier, NotificationMessage, NotifyChannel, SendResult
from bms_core.ratelimit.base import BaseRateLimiter, RateLimitDecision, RateLimitRule
from bms_core.redis.base import clear_shared_redis_client
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2869)


class _MapConfig(BaseConfigSource):
    """系统参数取数替身（业务端口；不参与插件自动登记，仅回放给定键值）。"""

    auto_register = False

    def __init__(self, values: ConcurrentStableDict[str, str]) -> None:
        """初始化。

        Args:
            values: 键 → 值映射（未给出的键不返回，等价「未配置」）。
        """
        super().__init__()
        self._values = values

    async def get_many(self, keys: ConcurrentStableList[str]) -> ConcurrentStableDict[str, str]:
        """按请求键回放已配置值。

        Args:
            keys: 请求键。

        Returns:
            ConcurrentStableDict[str, str]: 命中值。
        """
        return ConcurrentStableDict({key: self._values[key] for key in keys if key in self._values})


class _RecordingNotifier(BaseNotifier):
    """通知器替身（业务端口）：记录下发内容，可按需返回未送达或抛错。"""

    auto_register = False

    def __init__(self, *, delivered: bool = True, error: Exception | None = None) -> None:
        """初始化。

        Args:
            delivered: 是否送达。
            error: 若给出，`send` 直接抛出该异常。
        """
        super().__init__()
        self._delivered = delivered
        self._error = error
        self.sent: ConcurrentStableList[NotificationMessage] = ConcurrentStableList()

    async def send(self, message: NotificationMessage) -> SendResult:
        """记录并返回结果。

        Args:
            message: 通知消息。

        Returns:
            SendResult: 送达结果。

        Raises:
            Exception: 构造时给定的异常（模拟渠道故障）。
        """
        self.sent.add(message)
        if self._error is not None:
            raise self._error
        return SendResult(delivered=self._delivered, detail=None if self._delivered else "渠道不可用")


class _DenyLimiter(BaseRateLimiter):
    """限流器替身（业务端口）：恒定拒绝并回带剩余秒数。"""

    auto_register = False

    def __init__(self, *, reset_after: int = 30) -> None:
        """初始化。

        Args:
            reset_after: 剩余等待秒数。
        """
        super().__init__()
        self._reset_after = reset_after

    async def check(self, key: str, rule: RateLimitRule) -> RateLimitDecision:
        """恒定拒绝。

        Args:
            key: 限流键。
            rule: 规则。

        Returns:
            RateLimitDecision: 拒绝决策。
        """
        return RateLimitDecision(allowed=False, limit=rule.limit, remaining=0, reset_after=self._reset_after)


class _BrokenRedis:
    """Redis 故障替身：全部命令抛连接错误（模拟存储不可用，不替换引擎 / 会话）。"""

    async def set(self, *args: object, **kwargs: object) -> None:
        """写入命令恒定失败。"""
        raise RedisError("redis down")

    async def pttl(self, *args: object, **kwargs: object) -> int:
        """剩余有效期查询恒定失败。"""
        raise RedisError("redis down")

    async def getdel(self, *args: object, **kwargs: object) -> None:
        """一次性取出恒定失败。"""
        raise RedisError("redis down")

    async def delete(self, *args: object, **kwargs: object) -> int:
        """删除恒定失败。"""
        raise RedisError("redis down")

    async def aclose(self) -> None:
        """关闭恒定失败。"""
        raise RedisError("redis down")


class _PassthroughRedis:
    """客户端包装：默认把全部命令透传给真实（fakeredis）客户端，子类只打破单条命令。"""

    def __init__(self, inner: Any) -> None:
        """初始化。

        Args:
            inner: 真实（fakeredis）客户端。
        """
        self._inner = inner

    async def set(self, *args: object, **kwargs: object) -> object:
        """写命令透传。

        Args:
            *args: 位置参数。
            **kwargs: 关键字参数。

        Returns:
            object: 客户端返回值。
        """
        return await self._inner.set(*args, **kwargs)

    async def pttl(self, key: str) -> int:
        """剩余有效期查询透传。

        Args:
            key: 键。

        Returns:
            int: 剩余毫秒。
        """
        return int(await self._inner.pttl(key))

    async def getdel(self, key: str) -> str | None:
        """一次性取出透传。

        Args:
            key: 键。

        Returns:
            str | None: 原始值。
        """
        return cast("str | None", await self._inner.getdel(key))

    async def delete(self, key: str) -> int:
        """删除透传。

        Args:
            key: 键。

        Returns:
            int: 删除条数。
        """
        return int(await self._inner.delete(key))

    async def aclose(self) -> None:
        """关闭透传。"""
        await self._inner.aclose()


class _SetFailingRedis(_PassthroughRedis):
    """写故障替身：读命令透传，写命令失败（验证「失败计数回写降级」）。"""

    async def set(self, *args: object, **kwargs: object) -> object:
        """写命令失败。

        Args:
            *args: 位置参数。
            **kwargs: 关键字参数。

        Raises:
            RedisError: 恒定失败。
        """
        raise RedisError("write down")


class _DeleteFailingRedis(_PassthroughRedis):
    """删除故障替身：其余命令透传，删除失败（验证「发送失败清理降级」）。"""

    async def delete(self, key: str) -> int:
        """删除失败。

        Args:
            key: 键。

        Raises:
            RedisError: 恒定失败。
        """
        raise RedisError("delete down")


class _AcloseFailingRedis(_PassthroughRedis):
    """关闭故障替身：命令透传，关闭失败（验证「释放只记日志」）。"""

    async def aclose(self) -> None:
        """关闭失败。

        Raises:
            RedisError: 恒定失败。
        """
        raise RedisError("close down")


def _redis() -> Any:
    """构造进程内 Redis（fakeredis）。

    Returns:
        Any: 异步客户端。
    """
    return fakeredis.aioredis.FakeRedis()


def _captcha(**overrides: Any) -> DefaultCaptcha:
    """构造真实验证码实现（缺省注入 fakeredis）。

    Args:
        **overrides: 覆盖构造参数。

    Returns:
        DefaultCaptcha: 验证码实现。
    """
    options: ConcurrentStableDict[str, Any] = ConcurrentStableDict({"url": None, "client": _redis()})
    for key, value in overrides.items():
        options.set(key, value)
    return DefaultCaptcha(**options)


def _record(raw: str | bytes | None) -> Any:
    """解析 Redis 里的挑战记录。

    Args:
        raw: 原始值。

    Returns:
        Any: 已解析字典。
    """
    return json.loads(raw if isinstance(raw, str) else (raw or b"{}").decode())


class TestImageOptions(UnitCase):
    """图形码选项：缺省 / 覆盖 / 非法拒启。"""

    def test_defaults(self) -> None:
        """缺省出图参数。"""
        options = CaptchaImageOptions.from_options()

        assert (options.width, options.height, options.length) == (160, 60, 4)
        assert (options.font_size, options.noise_lines, options.noise_dots, options.rotate_degrees) == (36, 4, 60, 25)

    def test_overrides(self) -> None:
        """选项覆盖生效。"""
        options = CaptchaImageOptions.from_options(
            ConcurrentStableDict({"width": 200, "height": 80, "length": 6, "font_size": 40, "noise_lines": 0})
        )

        assert (options.width, options.height, options.length) == (200, 80, 6)
        assert (options.font_size, options.noise_lines) == (40, 0)

    def test_illegal_type_is_rejected(self) -> None:
        """非整数选项拒启。"""
        for value in (True, [1], "abc"):
            with pytest.raises(PluginError) as exc:
                CaptchaImageOptions.from_options(ConcurrentStableDict({"width": value}))

            self.assert_error(exc.value, code=ErrorCode.PLUGIN)

    def test_out_of_range_is_rejected(self) -> None:
        """越界选项拒启（字号不得超过画布高）。"""
        with pytest.raises(PluginError) as exc:
            CaptchaImageOptions.from_options(ConcurrentStableDict({"height": 30}))

        self.assert_error(exc.value, message="font_size")


class TestSliderOptions(UnitCase):
    """滑块选项：缺省 / 覆盖 / 收敛规则。"""

    def test_defaults(self) -> None:
        """缺省判定参数。"""
        options = CaptchaSliderOptions.from_options()

        assert (options.width, options.height, options.piece_size) == (300, 150, 48)
        assert (options.tolerance, options.exact_tolerance) == (10, 4)
        assert (options.min_duration_ms, options.min_points) == (300, 2)

    def test_overrides(self) -> None:
        """选项覆盖生效。"""
        options = CaptchaSliderOptions.from_options(
            ConcurrentStableDict({"slider_width": 400, "slider_height": 200, "slider_min_points": 3})
        )

        assert (options.width, options.height, options.min_points) == (400, 200, 3)

    def test_exact_tolerance_is_clamped(self) -> None:
        """像素级对齐上限不得超过总容差。"""
        options = CaptchaSliderOptions.from_options(ConcurrentStableDict({"slider_tolerance": 3}))

        assert (options.tolerance, options.exact_tolerance) == (3, 3)

    def test_piece_size_is_bounded_by_canvas(self) -> None:
        """小块尺寸受画布短边约束（不放不下）。"""
        options = CaptchaSliderOptions.from_options(ConcurrentStableDict({"slider_width": 160, "slider_height": 80}))

        assert options.piece_size == (min(160, 80) - 1) // 2

    def test_out_of_range_is_rejected(self) -> None:
        """越界选项拒启。"""
        with pytest.raises(PluginError) as exc:
            CaptchaSliderOptions.from_options(ConcurrentStableDict({"slider_piece_size": 500}))

        self.assert_error(exc.value, message="slider_piece_size")


class TestSmsOptions(UnitCase):
    """短信选项：缺省 / 覆盖 / 越界。"""

    def test_defaults(self) -> None:
        """缺省位数与限次窗口。"""
        options = CaptchaSmsOptions.from_options()

        assert (options.code_length, options.account_limit, options.ip_limit, options.window) == (6, 5, 20, 3600)

    def test_overrides(self) -> None:
        """选项覆盖生效。"""
        options = CaptchaSmsOptions.from_options(
            ConcurrentStableDict({"sms_code_length": 4, "sms_account_limit": 2, "sms_ip_limit": 5, "sms_window": 600})
        )

        assert (options.code_length, options.account_limit, options.ip_limit, options.window) == (4, 2, 5, 600)

    def test_out_of_range_is_rejected(self) -> None:
        """位数越界拒启。"""
        with pytest.raises(PluginError) as exc:
            CaptchaSmsOptions.from_options(ConcurrentStableDict({"sms_code_length": 9}))

        self.assert_error(exc.value, message="sms_code_length")


class TestHelpers(UnitCase):
    """模块内助手：记录编解码 / 宽松解析 / 渠道解析。"""

    def test_load_accepts_bytes_and_json_text(self) -> None:
        """字节与文本都可解析；非字符串 / 非法 JSON / 非对象一律按未命中。"""
        from_bytes = _load(b'{"fails": 1}')
        from_text = _load('{"fails": 1}')

        assert from_bytes is not None
        assert from_text is not None
        assert dict(from_bytes) == {"fails": 1}
        assert dict(from_text) == {"fails": 1}
        assert _load(42) is None
        assert _load("{bad json") is None
        assert _load("[1, 2]") is None

    def test_dump_serializes_unknown_objects(self) -> None:
        """不可序列化项经字符串兜底（不抛错）。"""
        dumped = json.loads(_dump(ConcurrentStableDict({"when": object()})))

        assert dumped["when"].startswith("<object")

    def test_parse_bool(self) -> None:
        """布尔解析：真值 / 假值 / 缺省 / 非法。"""
        assert _parse_bool(True, False) is True
        assert _parse_bool(False, True) is False
        assert _parse_bool("TRUE", False) is True
        assert _parse_bool("1", False) is True
        assert _parse_bool("yes", False) is True
        assert _parse_bool("off", True) is False
        assert _parse_bool("0", True) is False
        assert _parse_bool(None, True) is True
        assert _parse_bool("maybe", False) is False

    def test_parse_int(self) -> None:
        """整数解析：缺省 / 布尔 / 非法 / 越界。"""
        assert _parse_int(None, 7) == 7
        assert _parse_int(True, 7) == 7
        assert _parse_int("abc", 7) == 7
        assert _parse_int(" 9 ", 0) == 9
        assert _parse_int("0", 7, minimum=1) == 7

    def test_channel_enabled(self) -> None:
        """渠道可用性缺省：短信默认关、图形 / 滑块默认开。"""
        values: ConcurrentStableDict[str, str] = ConcurrentStableDict({"captcha.channel.sms": "true"})

        assert _channel_enabled(CaptchaKind.SMS, values) is True
        assert _channel_enabled(CaptchaKind.SMS, ConcurrentStableDict()) is False
        assert _channel_enabled(CaptchaKind.SLIDER, ConcurrentStableDict()) is True

    def test_resolve_channels_keeps_image_last(self) -> None:
        """关闭滑块即只剩图形码（图形码恒兜底）。"""
        values: ConcurrentStableDict[str, str] = ConcurrentStableDict({"captcha.channel.slider": "false"})

        assert [kind.value for kind in _resolve_channels("login", values)] == ["image"]

    def test_resolve_channels_appends_image_when_order_lacks_it(self) -> None:
        """场景顺序里没有图形码时强制补在末位（防御性兜底）。"""
        self.monkeypatch.setitem(CAPTCHA_SCENE_CHANNELS, "temp_scene", ConcurrentStableList((CaptchaKind.SMS,)))

        assert [kind.value for kind in _resolve_channels("temp_scene", ConcurrentStableDict())] == ["image"]

    def test_resolve_channels_uses_default_order_for_unknown_scene(self) -> None:
        """未登记场景回落默认渠道顺序。"""
        assert [kind.value for kind in _resolve_channels("unknown", ConcurrentStableDict())] == [
            "slider",
            "image",
        ]


class TestGenerateImage(UnitCase):
    """图形码出题：真出图 + 一次性记录。"""

    async def test_returns_png_and_stores_code(self) -> None:
        """出图为 PNG，Redis 里存校验码 / 场景 / 形态 / 失败计数。"""
        client = _redis()
        captcha = _captcha(client=client)

        challenge = await captcha.generate("login")

        assert challenge.kind is CaptchaKind.IMAGE
        assert challenge.image[:4] == b"\x89PNG"
        assert (challenge.expires_in, challenge.payload) == (CAPTCHA_TTL, NULL_CAPTCHA_PAYLOAD)

        record = _record(await client.get(build_captcha_key(challenge.captcha_id)))
        assert (record["kind"], record["scene"], record["fails"]) == ("image", "login", 0)
        assert len(record["code"]) == 4
        assert set(record["code"]) <= set(CAPTCHA_CHARS)

        await captcha.aclose()

    async def test_sms_kind_must_use_sms_endpoint(self) -> None:
        """短信形态不得走通用出题入口。"""
        with pytest.raises(ParamError) as exc:
            await _captcha().generate("login", kind=CaptchaKind.SMS)

        self.assert_error(exc.value, code=ErrorCode.PARAM, message="captcha/sms")

    async def test_unsupported_kind_is_rejected(self) -> None:
        """契约外形态显式拒绝（不静默出图形码）。"""
        with pytest.raises(ParamError) as exc:
            await _captcha().generate("login", kind=cast("CaptchaKind", "hologram"))

        self.assert_error(exc.value, code=ErrorCode.PARAM, message="未支持的验证码形态")

    async def test_storage_failure_is_closed(self) -> None:
        """存储不可用时出题显式失败（不放行无记录的挑战）。"""
        captcha = _captcha(client=cast("Any", _BrokenRedis()))

        with pytest.raises(ServiceUnavailableError) as exc:
            await captcha.generate("login")

        self.assert_error(exc.value, code=ErrorCode.SERVICE_UNAVAILABLE)

        await captcha.aclose()


class TestGenerateSlider(UnitCase):
    """滑块出题：合成图片 + 缺口横坐标不下发。"""

    async def test_payload_hides_gap_x(self) -> None:
        """载荷带背景 / 块图 / 画布与块图参数，但不含缺口横坐标。"""
        client = _redis()
        captcha = _captcha(client=client)

        challenge = await captcha.generate("login", kind=CaptchaKind.SLIDER)

        payload = json.loads(challenge.payload)
        assert sorted(payload) == ["background", "height", "piece_size", "piece_y", "slider", "width"]
        assert "gap_x" not in payload
        assert base64.b64decode(payload["background"])[:4] == b"\x89PNG"
        assert base64.b64decode(payload["slider"])[:4] == b"\x89PNG"
        assert (challenge.image, challenge.kind) == (b"", CaptchaKind.SLIDER)

        record = _record(await client.get(build_captcha_key(challenge.captcha_id)))
        assert (record["kind"], record["scene"], record["fails"]) == ("slider", "login", 0)
        assert isinstance(record["gap_x"], int)
        assert isinstance(record["gap_y"], int)
        assert record["gap_y"] == payload["piece_y"]

        await captcha.aclose()

    async def test_storage_failure_is_closed(self) -> None:
        """滑块出题同样在存储不可用时显式失败。"""
        captcha = _captcha(client=cast("Any", _BrokenRedis()))

        with pytest.raises(ServiceUnavailableError):
            await captcha.generate("login", kind=CaptchaKind.SLIDER)

        await captcha.aclose()


class TestSendSms(UnitCase):
    """短信下发：限次 / 下发 / 失败清理。"""

    async def test_success_stores_code_and_reports_masked_target(self) -> None:
        """发送成功：记录存码、回显脱敏目标与冷却，通知走短信渠道且收件人为原值。"""
        client = _redis()
        notifier = _RecordingNotifier()
        captcha = _captcha(client=client, notifier=notifier)

        challenge = await captcha.send_sms("13812345678", "reset_password")

        assert challenge.kind is CaptchaKind.SMS
        assert (challenge.target, challenge.cooldown, challenge.expires_in) == (
            "138****5678",
            60,
            SMS_CAPTCHA_TTL,
        )

        message = next(iter(notifier.sent))
        assert message.channel is NotifyChannel.SMS
        assert message.recipient == "13812345678"
        assert message.template_code == "sms_captcha"
        assert "验证码" in message.content
        assert "分钟" in message.content

        record = _record(await client.get(build_captcha_key(challenge.captcha_id)))
        assert (record["kind"], record["scene"], record["fails"]) == ("sms", "reset_password", 0)
        assert len(record["code"]) == 6
        assert set(record["code"]) <= set(SMS_CAPTCHA_DIGITS)

        await captcha.aclose()

    async def test_template_uses_minutes(self) -> None:
        """模板按有效期折算分钟渲染（含验证码占位）。"""
        assert SMS_CAPTCHA_TEMPLATE.format(code="123456", minutes=5) == "您的验证码是 123456，5 分钟内有效，请勿泄露。"

    async def test_rate_limited_is_rejected_with_reset_after(self) -> None:
        """限次拒绝即抛频次错误，并回带剩余等待秒数（不重置倒计时）。"""
        captcha = _captcha(rate_limiter=_DenyLimiter(reset_after=42))

        with pytest.raises(CaptchaTooFrequentError) as exc:
            await captcha.send_sms("13812345678")

        self.assert_error(exc.value, code=ErrorCode.CAPTCHA_TOO_FREQUENT)
        assert cast("dict[str, object]", exc.value.data)["reset_after"] == 42

        await captcha.aclose()

    async def test_source_ip_dimension_is_checked_when_present(self) -> None:
        """有来源 IP 时追加 IP 维度限次（无 IP 时跳过该维度）。"""
        token = set_current_client_ip("1.2.3.4")
        try:
            client = _redis()
            captcha = _captcha(client=client, notifier=_RecordingNotifier())

            challenge = await captcha.send_sms("13812345678")

            assert challenge.kind is CaptchaKind.SMS
            await captcha.aclose()
        finally:
            reset_current_client_ip(token)

    async def test_notifier_exception_discards_challenge(self) -> None:
        """渠道抛异常时删除已写入的挑战并显式失败（不留可校验记录）。"""
        client = _redis()
        captcha = _captcha(client=client, notifier=_RecordingNotifier(error=RuntimeError("渠道崩了")))

        with pytest.raises(ServiceUnavailableError) as exc:
            await captcha.send_sms("13812345678")

        self.assert_error(exc.value, code=ErrorCode.SERVICE_UNAVAILABLE)
        remaining = await client.keys("bms:global:captcha:*")
        assert not remaining

        await captcha.aclose()

    async def test_undelivered_message_discards_challenge(self) -> None:
        """渠道回执未送达同样删除挑战并失败（不静默放行）。"""
        client = _redis()
        captcha = _captcha(client=client, notifier=_RecordingNotifier(delivered=False))

        with pytest.raises(ServiceUnavailableError):
            await captcha.send_sms("13812345678")

        remaining = await client.keys("bms:global:captcha:*")
        assert not remaining

        await captcha.aclose()

    async def test_cleanup_failure_is_logged_only(self) -> None:
        """清理失败只记日志，仍按渠道失败对外报错。"""
        captcha = _captcha(
            client=cast("Any", _DeleteFailingRedis(_redis())), notifier=_RecordingNotifier(delivered=False)
        )

        with pytest.raises(ServiceUnavailableError):
            await captcha.send_sms("13812345678")

        await captcha.aclose()

    async def test_storage_failure_is_closed(self) -> None:
        """存储不可用时短信显式失败（不假装已发送）。"""
        notifier = _RecordingNotifier()
        captcha = _captcha(client=cast("Any", _BrokenRedis()), notifier=notifier)

        with pytest.raises(ServiceUnavailableError):
            await captcha.send_sms("13812345678")

        assert not list(notifier.sent)
        await captcha.aclose()


class TestVerifyCredential(UnitCase):
    """凭证校验：一次性取出 / 失败回写 / 各形态判定。"""

    async def test_correct_code_passes_once(self) -> None:
        """校验通过后挑战即失效（第二次同码不再通过）。"""
        client = _redis()
        captcha = _captcha(client=client)
        challenge = await captcha.generate("login")
        code = _record(await client.get(build_captcha_key(challenge.captcha_id)))["code"]
        credential = CaptchaCredential(captcha_id=challenge.captcha_id, code=f" {code.lower()} ")

        assert await captcha.verify_credential(credential) is True
        assert await captcha.verify_credential(credential) is False

        await captcha.aclose()

    async def test_wrong_code_keeps_challenge_and_counts_failure(self) -> None:
        """码不符：不通过但保留挑战并累计失败次数（可重试）。"""
        client = _redis()
        captcha = _captcha(client=client)
        challenge = await captcha.generate("login")

        assert await captcha.verify_credential(CaptchaCredential(captcha_id=challenge.captcha_id, code="0000")) is False

        record = _record(await client.get(build_captcha_key(challenge.captcha_id)))
        assert record["fails"] == 1

        await captcha.aclose()

    async def test_missing_challenge_is_rejected(self) -> None:
        """挑战不存在（或已过期）即不通过。"""
        assert await _captcha().verify_credential(CaptchaCredential(captcha_id="missing", code="0000")) is False

    async def test_storage_failure_is_closed(self) -> None:
        """存储不可用时判定不通过（fail-closed，不抛错）。"""
        captcha = _captcha(client=cast("Any", _BrokenRedis()))

        assert await captcha.verify_credential(CaptchaCredential(captcha_id="c1", code="0000")) is False

        await captcha.aclose()

    async def test_failure_write_back_without_ttl(self) -> None:
        """原记录无过期时间时回写不设过期，失败次数照常累计。"""
        client = _redis()
        captcha = _captcha(client=client)
        key = build_captcha_key("c-no-ttl")
        await client.set(key, _dump(ConcurrentStableDict({"kind": "image", "code": "ABCD", "fails": 0})))

        assert await captcha.verify_credential(CaptchaCredential(captcha_id="c-no-ttl", code="ZZZZ")) is False

        record = _record(await client.get(key))
        assert record["fails"] == 1
        assert await client.pttl(key) == -1

        await captcha.aclose()

    async def test_failure_write_back_tolerates_bad_counter(self) -> None:
        """记录里的失败次数不是整数时从 0 起算。"""
        client = _redis()
        captcha = _captcha(client=client)
        key = build_captcha_key("c-bad-counter")
        await client.set(key, _dump(ConcurrentStableDict({"kind": "image", "code": "ABCD", "fails": "x"})))

        assert await captcha.verify_credential(CaptchaCredential(captcha_id="c-bad-counter", code="ZZZZ")) is False

        assert _record(await client.get(key))["fails"] == 1

        await captcha.aclose()

    async def test_failure_counter_write_failure_is_logged_only(self) -> None:
        """回写失败只记日志，判定结果仍为不通过。"""
        inner = _redis()
        captcha = _captcha(client=cast("Any", _SetFailingRedis(inner)))
        key = build_captcha_key("c-write-fail")
        await inner.set(key, _dump(ConcurrentStableDict({"kind": "image", "code": "ABCD", "fails": 0})))

        assert await captcha.verify_credential(CaptchaCredential(captcha_id="c-write-fail", code="ZZZZ")) is False
        assert await inner.get(key) is None

        await captcha.aclose()


class TestSliderVerdict(UnitCase):
    """滑块轨迹判定：落点容差 + 轨迹合理性双因子。"""

    async def _challenge(self, captcha: DefaultCaptcha, client: Any) -> tuple[str, int, int]:
        """出一张滑块题并取回缺口坐标（服务端私有）。

        Args:
            captcha: 验证码实现。
            client: Redis 客户端。

        Returns:
            tuple[str, int, int]: 挑战编号、缺口横坐标、缺口纵坐标。
        """
        challenge = await captcha.generate("login", kind=CaptchaKind.SLIDER)
        record = _record(await client.get(build_captcha_key(challenge.captcha_id)))
        return challenge.captcha_id, int(record["gap_x"]), int(record["gap_y"])

    async def test_slow_and_accurate_passes(self) -> None:
        """慢速且对准：人类形态，放行。"""
        client = _redis()
        captcha = _captcha(client=client)
        captcha_id, gap_x, gap_y = await self._challenge(captcha, client)

        trace = ConcurrentStableFrozenList([(0, gap_y, 0), (gap_x, gap_y, 1200)])

        assert await captcha.verify_credential(CaptchaCredential(captcha_id=captcha_id, trace=trace)) is True

        await captcha.aclose()

    async def test_instant_but_slightly_off_passes(self) -> None:
        """瞬移但略偏：脚本特征不足，按人类放行。"""
        client = _redis()
        captcha = _captcha(client=client)
        captcha_id, gap_x, gap_y = await self._challenge(captcha, client)

        trace = ConcurrentStableFrozenList([(0, gap_y, 0), (gap_x + 8, gap_y, 100)])

        assert await captcha.verify_credential(CaptchaCredential(captcha_id=captcha_id, trace=trace)) is True

        await captcha.aclose()

    async def test_instant_and_exact_is_robot(self) -> None:
        """瞬移且像素级对准：判机器人（真人做不到）。"""
        client = _redis()
        captcha = _captcha(client=client)
        captcha_id, gap_x, gap_y = await self._challenge(captcha, client)

        trace = ConcurrentStableFrozenList([(0, gap_y, 0), (gap_x, gap_y, 100)])

        assert await captcha.verify_credential(CaptchaCredential(captcha_id=captcha_id, trace=trace)) is False

        await captcha.aclose()

    async def test_deviation_beyond_tolerance_fails(self) -> None:
        """落点超出容差即不通过（即便时长正常）。"""
        client = _redis()
        captcha = _captcha(client=client)
        captcha_id, gap_x, gap_y = await self._challenge(captcha, client)

        trace = ConcurrentStableFrozenList([(0, gap_y, 0), (gap_x + 40, gap_y, 1200)])

        assert await captcha.verify_credential(CaptchaCredential(captcha_id=captcha_id, trace=trace)) is False

        await captcha.aclose()

    async def test_trace_shape_rules(self) -> None:
        """点数不足 / 时间回退 / 时间负值一律不通过。"""
        client = _redis()
        captcha = _captcha(client=client)
        for trace_points in (
            [(5, 5, 1000)],
            [(0, 5, 100), (20, 5, 50)],
            [(0, 5, -1), (20, 5, 1000)],
        ):
            captcha_id, _gap_x, _gap_y = await self._challenge(captcha, client)
            trace = ConcurrentStableFrozenList(trace_points)

            assert await captcha.verify_credential(CaptchaCredential(captcha_id=captcha_id, trace=trace)) is False

        await captcha.aclose()

    async def test_record_without_code_is_rejected(self) -> None:
        """记录里没有校验码时判不通过（不把空串当成校验码）。"""
        client = _redis()
        captcha = _captcha(client=client)
        key = build_captcha_key("no-code")
        await client.set(key, _dump(ConcurrentStableDict({"kind": "image", "fails": 0})))

        assert await captcha.verify_credential(CaptchaCredential(captcha_id="no-code", code="")) is False

        await captcha.aclose()

    async def test_malformed_gap_is_rejected(self) -> None:
        """记录里的缺口坐标非整数（含布尔）一律不通过（脏数据不放行）。"""
        client = _redis()
        captcha = _captcha(client=client)
        for index, gap in enumerate(("x", True, None)):
            captcha_id = f"bad-gap-{index}"
            await client.set(
                build_captcha_key(captcha_id),
                _dump(ConcurrentStableDict({"kind": "slider", "gap_x": gap, "fails": 0})),
            )
            trace = ConcurrentStableFrozenList([(0, 0, 0), (10, 0, 1000)])

            assert await captcha.verify_credential(CaptchaCredential(captcha_id=captcha_id, trace=trace)) is False

        await captcha.aclose()


class TestRequireCredential(UnitCase):
    """强制校验：区分「不存在 / 过期」与「码不符」。"""

    async def test_passes_with_correct_code(self) -> None:
        """正确码不抛错。"""
        client = _redis()
        captcha = _captcha(client=client)
        challenge = await captcha.generate("login")
        code = _record(await client.get(build_captcha_key(challenge.captcha_id)))["code"]

        await captcha.require_credential(CaptchaCredential(captcha_id=challenge.captcha_id, code=code))

        await captcha.aclose()

    async def test_missing_challenge_raises_expired(self) -> None:
        """挑战不存在报「不存在或已过期」（20102）。"""
        with pytest.raises(CaptchaExpiredError) as exc:
            await _captcha().require_credential(CaptchaCredential(captcha_id="missing", code="0000"))

        self.assert_error(exc.value, code=ErrorCode.CAPTCHA_EXPIRED)

    async def test_wrong_code_raises_verify_error(self) -> None:
        """码不符报校验不通过（20101）。"""
        client = _redis()
        captcha = _captcha(client=client)
        challenge = await captcha.generate("login")

        with pytest.raises(CaptchaVerifyError) as exc:
            await captcha.require_credential(CaptchaCredential(captcha_id=challenge.captcha_id, code="0000"))

        self.assert_error(exc.value, code=ErrorCode.CAPTCHA_VERIFY_FAILED)

        await captcha.aclose()

    async def test_storage_failure_raises_verify_error(self) -> None:
        """存储不可用报校验不通过（并注明服务不可用）。"""
        captcha = _captcha(client=cast("Any", _BrokenRedis()))

        with pytest.raises(CaptchaVerifyError) as exc:
            await captcha.require_credential(CaptchaCredential(captcha_id="c1", code="0000"))

        self.assert_error(exc.value, code=ErrorCode.CAPTCHA_VERIFY_FAILED, message="不可用")

        await captcha.aclose()


class TestPolicy(UnitCase):
    """场景策略：按租户参数覆盖、非法回落、渠道过滤。"""

    async def test_defaults_from_platform_table(self) -> None:
        """无参数时取平台默认表。"""
        policy = await _captcha().policy("login")

        assert (policy.required, policy.fail_threshold, policy.ttl, policy.cooldown) == (False, 3, 300, 60)
        assert [kind.value for kind in policy.channels] == ["slider", "image"]

    async def test_tenant_overrides(self) -> None:
        """租户参数覆盖强制 / 阈值 / 有效期 / 冷却，并打开短信渠道。"""
        config = _MapConfig(
            ConcurrentStableDict(
                {
                    "captcha.scene.reset_password.required": "true",
                    "captcha.scene.reset_password.fail_threshold": "5",
                    "captcha.scene.reset_password.ttl": "120",
                    "captcha.scene.reset_password.cooldown": "30",
                    "captcha.channel.sms": "true",
                }
            )
        )

        policy = await _captcha(config=config).policy("reset_password")

        assert (policy.required, policy.fail_threshold, policy.ttl, policy.cooldown) == (True, 5, 120, 30)
        assert [kind.value for kind in policy.channels] == ["sms", "slider", "image"]

    async def test_invalid_values_fall_back(self) -> None:
        """非法参数回落平台默认（不因脏配置关掉验证码）。"""
        config = _MapConfig(
            ConcurrentStableDict(
                {
                    "captcha.scene.login.required": "maybe",
                    "captcha.scene.login.fail_threshold": "abc",
                    "captcha.scene.login.ttl": "0",
                    "captcha.scene.login.cooldown": "-1",
                }
            )
        )

        policy = await _captcha(config=config).policy("login")

        assert (policy.required, policy.fail_threshold, policy.ttl, policy.cooldown) == (False, 3, 300, 60)

    async def test_image_channel_cannot_be_disabled(self) -> None:
        """关闭图形码渠道无效（末位恒兜底）。"""
        config = _MapConfig(ConcurrentStableDict({"captcha.channel.image": "false", "captcha.channel.slider": "false"}))

        policy = await _captcha(config=config).policy("login")

        assert [kind.value for kind in policy.channels] == ["image"]


class TestLifecycle(UnitCase):
    """客户端生命周期：懒建连 / 释放幂等 / 释放失败只记日志。"""

    async def test_client_falls_back_to_shared_registry(self) -> None:
        """未注入客户端时取共享登记；未登记即报不可用（不静默新建连不上的客户端）。"""
        clear_shared_redis_client()
        captcha = DefaultCaptcha(url=None)
        try:
            with pytest.raises(RedisUnavailableError):
                _ = captcha.client
        finally:
            clear_shared_redis_client()
            await captcha.aclose()

    async def test_aclose_is_idempotent(self) -> None:
        """释放一次即置空，重复释放不再动客户端。"""
        captcha = _captcha()

        await captcha.aclose()
        await captcha.aclose()

        assert captcha._client is None

    async def test_aclose_tolerates_client_error(self) -> None:
        """客户端释放失败只记日志（不抛给调用方）。"""
        captcha = _captcha(client=cast("Any", _AcloseFailingRedis(_redis())))

        await captcha.aclose()

        assert captcha._client is None

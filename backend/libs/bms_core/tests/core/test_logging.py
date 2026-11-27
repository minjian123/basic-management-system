"""日志基座（Kiwi 2603）：上下文注入、敏感脱敏、处理器链与初始化。

为什么把脱敏写成重点：日志是唯一会「把密码写进磁盘」的横切面——键名判定、后缀、连接串
密码、嵌套与限深任一处漏掉，凭据就会随日志落盘；而配置只可追加不可移除，防止误关内置名单。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import logging
import sys
from types import SimpleNamespace
from typing import Any, cast

import pytest
import structlog
from structlog.testing import capture_logs

from bms_core.core import context as ctx
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.core.logging import (
    BaseLogger,
    StdoutLogger,
    _add_context_fields,
    _add_timestamp,
    _build_processors,
    _build_redact_processor,
    _build_renderer,
    _is_sensitive_key,
    _redact_value,
    configure_logging,
    get_logger,
    mask_sensitive,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2603)


def _sensitive_keys() -> ConcurrentStableSet[str]:
    """本次判定使用的敏感键集合（可变形态，匹配判定函数签名）。

    Returns:
        ConcurrentStableSet[str]: 键集合。
    """
    return ConcurrentStableSet[str]({"password", "token"})


def _sensitive_suffixes() -> ConcurrentStableList[str]:
    """本次判定使用的敏感后缀列表（可变形态，匹配判定函数签名）。

    Returns:
        ConcurrentStableList[str]: 后缀列表。
    """
    return ConcurrentStableList[str](["_password", "_secret"])


def _log_settings(*, level: str = "INFO", fmt: str = "json", keys: object = None, suffixes: object = None) -> Any:
    """构造只含 `[log]` 段的配置替身。

    Args:
        level: 日志级别。
        fmt: 渲染形态（console / json）。
        keys: 追加敏感键。
        suffixes: 追加敏感后缀。

    Returns:
        Any: 配置替身。
    """
    return cast(
        "Any",
        SimpleNamespace(
            log=SimpleNamespace(
                level=level,
                format=fmt,
                redact_keys=ConcurrentStableList[str](cast("Any", keys) or []),
                redact_suffixes=ConcurrentStableList[str](cast("Any", suffixes) or []),
            )
        ),
    )


class TestContextFields(UnitCase):
    """上下文字段注入：非 None 才写、显式值不覆盖。"""

    async def test_injects_all_present_contexts(self) -> None:
        """五类上下文都有值时全部注入。"""
        token_trace = ctx.set_current_trace_id("trace-1")
        token_request = ctx.set_current_request_id("req-1")
        token_tenant = ctx.set_current_tenant("acme")
        token_user = ctx.set_current_user_id(9)
        token_ip = ctx.set_current_client_ip("10.0.0.1")
        try:
            event = _add_context_fields(cast("Any", None), "info", {})
        finally:
            ctx.reset_current_client_ip(token_ip)
            ctx.reset_current_user_id(token_user)
            ctx.reset_current_tenant(token_tenant)
            ctx.reset_current_request_id(token_request)
            ctx.reset_current_trace_id(token_trace)

        assert event == {
            "trace_id": "trace-1",
            "request_id": "req-1",
            "tenant": "acme",
            "user_id": 9,
            "client_ip": "10.0.0.1",
        }

    async def test_skips_absent_contexts(self) -> None:
        """全部缺省：不写任何键（避免日志里出现一堆 null）。"""
        assert _add_context_fields(cast("Any", None), "info", {}) == {}

    async def test_keeps_explicit_values(self) -> None:
        """日志调用已显式给出的键优先（不被上下文覆盖）。"""
        token = ctx.set_current_trace_id("from-context")
        try:
            event = _add_context_fields(cast("Any", None), "info", {"trace_id": "explicit"})
        finally:
            ctx.reset_current_trace_id(token)

        assert event["trace_id"] == "explicit"


class TestTimestamp(UnitCase):
    """时间戳：本地时区 ISO8601，只补缺。"""

    async def test_adds_iso_timestamp(self) -> None:
        """缺省时补 `ts`（带时区偏移）。"""
        event = _add_timestamp(cast("Any", None), "info", {})

        assert "ts" in event
        assert "+" in cast("str", event["ts"]) or cast("str", event["ts"]).endswith("Z")

    async def test_keeps_existing_timestamp(self) -> None:
        """已有 `ts` 不覆盖（上游可能已带精确时间）。"""
        assert _add_timestamp(cast("Any", None), "info", {"ts": "fixed"})["ts"] == "fixed"


class TestSensitiveKey(UnitCase):
    """敏感键判定：内置名 / 后缀 / 忽略大小写。"""

    async def test_matches_exact_names_case_insensitively(self) -> None:
        """键名精确命中（大小写不敏感）。"""
        assert _is_sensitive_key("password", _sensitive_keys(), _sensitive_suffixes())
        assert _is_sensitive_key("PASSWORD", _sensitive_keys(), _sensitive_suffixes())
        assert _is_sensitive_key("token", _sensitive_keys(), _sensitive_suffixes())

    async def test_matches_suffixes(self) -> None:
        """后缀形态命中（`user_password` / `client_secret`）。"""
        assert _is_sensitive_key("user_password", _sensitive_keys(), _sensitive_suffixes())
        assert _is_sensitive_key("DB_PASSWORD", _sensitive_keys(), _sensitive_suffixes())
        assert _is_sensitive_key("client_secret", _sensitive_keys(), _sensitive_suffixes())

    async def test_rejects_unrelated_keys(self) -> None:
        """无关键不误判（`name` / `username` 不进名单）。"""
        assert not _is_sensitive_key("name", _sensitive_keys(), _sensitive_suffixes())
        assert not _is_sensitive_key("username", _sensitive_keys(), _sensitive_suffixes())
        assert not _is_sensitive_key("tokenizer", _sensitive_keys(), _sensitive_suffixes())


class TestRedactValue(UnitCase):
    """递归脱敏：连接串密码、嵌套映射、序列、限深、标量。"""

    async def test_redacts_connection_password(self) -> None:
        """连接串里的密码段替换为掩码（其余部分保留）。"""
        text = "postgresql://u:p@h:5432/db"

        assert _redact_value(text, 0, _sensitive_keys(), _sensitive_suffixes()) == "postgresql://u:***@h:5432/db"

    async def test_plain_string_untouched(self) -> None:
        """普通字符串原样（无连接串形态）。"""
        assert _redact_value("hello", 0, _sensitive_keys(), _sensitive_suffixes()) == "hello"

    async def test_nested_mapping_masks_sensitive_keys(self) -> None:
        """嵌套映射：敏感键值换掩码，其余键继续递归。"""
        value = {"outer": {"password": "p", "note": "postgresql://u:p@h/db"}}

        assert _redact_value(value, 0, _sensitive_keys(), _sensitive_suffixes()) == {
            "outer": {"password": "***", "note": "postgresql://u:***@h/db"}
        }

    async def test_sequence_items_are_redacted(self) -> None:
        """列表与元组逐项递归（统一输出为列表）。"""
        value = [{"password": "p"}, ("token", "x")]

        redacted = _redact_value(value, 0, _sensitive_keys(), _sensitive_suffixes())

        assert redacted == [{"password": "***"}, ["token", "x"]]

    async def test_depth_limit_keeps_deep_value(self) -> None:
        """超过限深（5 层）原样返回：不再向下扫描（防深结构拖垮热路径）。"""
        deep: Any = {"password": "kept"}
        for _ in range(6):
            deep = {"n": deep}

        redacted = _redact_value(deep, 0, _sensitive_keys(), _sensitive_suffixes())

        cursor = redacted
        for _ in range(6):
            cursor = cursor["n"]
        assert cursor == {"password": "kept"}

    async def test_scalars_and_non_string_keys_untouched(self) -> None:
        """标量原样；非字符串键不做敏感判定，只递归值。"""
        assert _redact_value(1, 0, _sensitive_keys(), _sensitive_suffixes()) == 1
        assert _redact_value(None, 0, _sensitive_keys(), _sensitive_suffixes()) is None
        assert _redact_value({1: "postgresql://u:p@h/db"}, 0, _sensitive_keys(), _sensitive_suffixes()) == {
            1: "postgresql://u:***@h/db"
        }


class TestMaskSensitive(UnitCase):
    """对外入口：内置名单恒生效，配置只可追加。"""

    def _patch_settings(self, *, keys: object = None, suffixes: object = None) -> None:
        """把 `mask_sensitive` 读到的配置换成替身。

        Args:
            keys: 追加敏感键。
            suffixes: 追加敏感后缀。
        """
        fake = _log_settings(keys=keys, suffixes=suffixes)
        self.monkeypatch.setattr("bms_core.core.config.get_settings", lambda: fake)

    async def test_builtin_keys_apply_by_default(self) -> None:
        """未配置追加项时内置名单生效（password 被掩码）。"""
        self._patch_settings()

        assert mask_sensitive(ConcurrentStableDict({"password": "p", "name": "n"})) == {
            "password": "***",
            "name": "n",
        }

    async def test_configured_keys_and_suffixes_are_added(self) -> None:
        """配置追加键 / 后缀生效（只增不减）。"""
        self._patch_settings(keys=["x_custom"], suffixes=["_pin"])

        assert mask_sensitive(ConcurrentStableDict({"x_custom": "v", "card_pin": "1234"})) == {
            "x_custom": "***",
            "card_pin": "***",
        }

    async def test_input_is_not_mutated(self) -> None:
        """返回新结构，不改入参（调用方后续还要用原始值）。"""
        self._patch_settings()
        source = ConcurrentStableDict({"password": "p"})

        mask_sensitive(source)

        assert source["password"] == "p"


class TestRedactProcessor(UnitCase):
    """处理器：按键脱敏 + 值内连接串密码，原地返回同一字典。"""

    async def test_processor_masks_keys_and_values(self) -> None:
        """敏感键整体换掩码；非敏感键内的连接串密码递归替换。"""
        processor = _build_redact_processor(_sensitive_keys(), _sensitive_suffixes())
        event = {"password": "p", "dsn": "postgresql://u:p@h/db", "count": 1}

        result = processor(cast("Any", None), "info", event)

        assert result is event
        assert event == {"password": "***", "dsn": "postgresql://u:***@h/db", "count": 1}


class TestStdoutLogger(UnitCase):
    """门面：绑定返回新实例、六个级别输出。"""

    async def test_bind_returns_new_logger_with_merged_fields(self) -> None:
        """绑定返回新门面：原实例不变，新实例保留旧字段并可覆盖。"""
        base = StdoutLogger("bms.test", service="platform")
        bound = base.bind(service="tenant", extra=1)

        assert isinstance(bound, StdoutLogger)
        assert bound is not base
        assert dict(cast("Any", base)._fields) == {"service": "platform"}  # pyright: ignore[reportPrivateUsage]
        assert dict(cast("Any", bound)._fields) == {"service": "tenant", "extra": 1}  # pyright: ignore[reportPrivateUsage]

    async def test_all_levels_emit_events(self) -> None:
        """六个级别都能输出，且字段合并生效（用 capture_logs 捕获，不落 stdout）。"""
        logger = StdoutLogger("bms.test", service="platform")

        with capture_logs() as logs:
            logger.debug("d", n=1)
            logger.info("i")
            logger.warning("w")
            logger.error("e")
            logger.critical("c")
            try:
                raise ValueError("boom")
            except ValueError:
                logger.exception("x")

        events = [entry["event"] for entry in logs]
        assert events == ["d", "i", "w", "e", "c", "x"]
        assert logs[0]["n"] == 1
        assert logs[0]["service"] == "platform"

    async def test_get_logger_returns_facade(self) -> None:
        """模块入口返回门面实例（默认名 bms）。"""
        assert isinstance(get_logger(), StdoutLogger)
        assert isinstance(get_logger("custom"), BaseLogger)


class TestProcessorChain(UnitCase):
    """处理器链与渲染器：不可变快照与两种渲染形态。"""

    async def test_processor_chain_is_immutable_snapshot(self) -> None:
        """返回元组（热路径不持有并发集合锁），且末位是脱敏处理器。"""
        chain = _build_processors(_sensitive_keys(), _sensitive_suffixes())

        assert isinstance(chain, tuple)
        assert len(chain) == 8
        assert callable(chain[-1])

    async def test_renderer_switches_by_format(self) -> None:
        """`console` 出可读渲染器，其余出 JSON 渲染器。"""
        console = _build_renderer(_log_settings(fmt="console"))
        json_renderer = _build_renderer(_log_settings(fmt="json"))

        assert isinstance(console, structlog.dev.ConsoleRenderer)
        assert isinstance(json_renderer, structlog.processors.JSONRenderer)


class TestConfigureLogging(UnitCase):
    """初始化：root handler 唯一、第三方日志接管、幂等。"""

    _SERVER_LOGGERS = ("uvicorn", "uvicorn.error", "hypercorn", "hypercorn.error", "uvicorn.access", "hypercorn.access")

    def _snapshot(self) -> tuple[Any, int, ConcurrentStableDict[str, Any], Any]:
        """保存全局日志状态（用例结束恢复，避免污染其它用例）。

        Returns:
            tuple: root handlers / level / 第三方 logger 状态 / structlog 配置。
        """
        root = logging.getLogger()
        server = ConcurrentStableDict[str, Any](
            {
                name: (
                    ConcurrentStableList(logging.getLogger(name).handlers),
                    logging.getLogger(name).propagate,
                    logging.getLogger(name).disabled,
                )
                for name in self._SERVER_LOGGERS
            }
        )
        return ConcurrentStableList(root.handlers), root.level, server, structlog.get_config()

    def _restore(self, snapshot: tuple[Any, int, ConcurrentStableDict[str, Any], Any]) -> None:
        """恢复全局日志状态。

        Args:
            snapshot: `_snapshot` 的返回值。
        """
        handlers, level, server, config = snapshot
        root = logging.getLogger()
        root.handlers[:] = list(handlers)
        root.setLevel(level)
        for name, (saved_handlers, propagate, disabled) in server.items():
            logger = logging.getLogger(name)
            logger.handlers[:] = list(saved_handlers)
            logger.propagate = propagate
            logger.disabled = disabled
        structlog.configure(**config)

    async def test_sets_root_handler_and_takes_over_server_loggers(self) -> None:
        """root 只留一个带标记的 stdout handler；服务器日志清 handler 并回传 root。"""
        snapshot = self._snapshot()
        try:
            configure_logging(_log_settings(level="DEBUG"))

            root = logging.getLogger()
            marked = [handler for handler in root.handlers if getattr(handler, "_bms_structlog", False)]
            assert len(marked) == 1
            assert isinstance(marked[0], logging.StreamHandler)
            stream_handler = cast("logging.StreamHandler[Any]", marked[0])
            assert stream_handler.stream is sys.stdout
            assert root.level == logging.DEBUG

            for name in ("uvicorn", "hypercorn", "uvicorn.error", "hypercorn.error"):
                logger = logging.getLogger(name)
                assert list(logger.handlers) == []
                assert logger.propagate is True
            assert logging.getLogger("uvicorn.access").disabled is True
            assert logging.getLogger("hypercorn.access").disabled is True
        finally:
            self._restore(snapshot)

    async def test_repeated_configuration_replaces_handler(self) -> None:
        """重复初始化只替换本基座 handler，不累积（否则每条日志打印多份）。"""
        snapshot = self._snapshot()
        try:
            configure_logging(_log_settings())
            configure_logging(_log_settings())

            marked = [handler for handler in logging.getLogger().handlers if getattr(handler, "_bms_structlog", False)]
            assert len(marked) == 1
        finally:
            self._restore(snapshot)

    async def test_console_format_is_applied(self) -> None:
        """`console` 形态可正常配置（渲染器分支在真实初始化路径上被走到）。"""
        snapshot = self._snapshot()
        try:
            configure_logging(_log_settings(fmt="console"))
            marked = [handler for handler in logging.getLogger().handlers if getattr(handler, "_bms_structlog", False)]
            assert len(marked) == 1
            assert marked[0].formatter is not None
        finally:
            self._restore(snapshot)

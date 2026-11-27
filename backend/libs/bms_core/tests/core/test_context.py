"""请求上下文变量（Kiwi 2602）：十二组上下文变量的写入 / 读取 / 复位，作用域 fail-closed。

为什么逐组验证复位：这些 ContextVar 是审计字段、租户作用域、脱敏与链路关联的唯一来源；
写入后未复位会让同一协程后续请求「串上一个请求的租户 / 用户」，且极难从日志看出。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core import context as ctx
from bms_core.core.exceptions import ConfigError
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2602)


def _scope(name: str) -> Any:
    """构造作用域替身（只透传，不读字段）。

    Args:
        name: 标识。

    Returns:
        Any: 作用域替身。
    """
    return cast("Any", SimpleNamespace(tenant_id=name))


class TestScalarContexts(UnitCase):
    """标量上下文：默认值、写入可见、复位回默认。"""

    async def test_user_id(self) -> None:
        """用户标识：默认 None，set 后可见，reset 复位。"""
        assert ctx.get_current_user_id() is None
        token = ctx.set_current_user_id(7)

        assert ctx.get_current_user_id() == 7

        ctx.reset_current_user_id(token)
        assert ctx.get_current_user_id() is None

    async def test_tenant_code_and_primary_key(self) -> None:
        """租户编码与租户主键是两个独立变量（展示用编码 / 内部用雪花 id 字符串）。"""
        assert ctx.get_current_tenant() is None
        assert ctx.get_current_tenant_id() is None
        token_code = ctx.set_current_tenant("acme")
        token_id = ctx.set_current_tenant_id("1234567890")

        assert ctx.get_current_tenant() == "acme"
        assert ctx.get_current_tenant_id() == "1234567890"

        ctx.reset_current_tenant(token_code)
        ctx.reset_current_tenant_id(token_id)
        assert ctx.get_current_tenant() is None
        assert ctx.get_current_tenant_id() is None

    async def test_tenant_context_object(self) -> None:
        """完整租户上下文：透传同一对象，复位后为 None。"""
        value = cast("Any", SimpleNamespace(code="acme"))
        token = ctx.set_tenant_context(value)

        assert ctx.get_tenant_context() is value

        ctx.reset_tenant_context(token)
        assert ctx.get_tenant_context() is None

    async def test_read_only_flag(self) -> None:
        """只读标记：默认 False，`set_read_only()` 缺省置 True。"""
        assert ctx.is_read_only() is False
        token = ctx.set_read_only()

        assert ctx.is_read_only() is True

        ctx.reset_read_only(token)
        assert ctx.is_read_only() is False

    async def test_masker(self) -> None:
        """掩码器：默认 None（序列化直通），可写入与清除。"""
        masker = cast("Any", SimpleNamespace(name="masker"))
        assert ctx.get_current_masker() is None
        token = ctx.set_current_masker(masker)

        assert ctx.get_current_masker() is masker

        ctx.reset_current_masker(token)
        assert ctx.get_current_masker() is None

    async def test_trace_and_span(self) -> None:
        """链路 id 与 span id：两个独立变量，各自可复位。"""
        assert ctx.get_current_trace_id() is None
        assert ctx.get_current_span_id() is None
        token_trace = ctx.set_current_trace_id("trace-1")
        token_span = ctx.set_current_span_id("span-1")

        assert ctx.get_current_trace_id() == "trace-1"
        assert ctx.get_current_span_id() == "span-1"

        ctx.reset_current_trace_id(token_trace)
        ctx.reset_current_span_id(token_span)
        assert ctx.get_current_trace_id() is None
        assert ctx.get_current_span_id() is None

    async def test_request_id_and_client_ip(self) -> None:
        """请求 id 与来源 IP：请求级变量，各自可复位。"""
        assert ctx.get_current_request_id() is None
        assert ctx.get_current_client_ip() is None
        token_request = ctx.set_current_request_id("req-1")
        token_ip = ctx.set_current_client_ip("10.0.0.1")

        assert ctx.get_current_request_id() == "req-1"
        assert ctx.get_current_client_ip() == "10.0.0.1"

        ctx.reset_current_request_id(token_request)
        ctx.reset_current_client_ip(token_ip)
        assert ctx.get_current_request_id() is None
        assert ctx.get_current_client_ip() is None

    async def test_scope_variable(self) -> None:
        """作用域变量：写入后可读，复位后为 None。"""
        scope = _scope("t1")
        token = ctx.set_scope_context(scope)

        assert ctx.get_scope_context() is scope

        ctx.reset_scope_context(token)
        assert ctx.get_scope_context() is None

    async def test_current_app(self) -> None:
        """当前应用：多服务同进程装配时按应用解析插件实例。"""
        app = SimpleNamespace(name="app")
        token = ctx.set_current_app(app)

        assert ctx.current_app.get() is app

        ctx.reset_current_app(token)
        assert ctx.current_app.get() is None


class TestScopeFailClosed(UnitCase):
    """作用域取用：没有就失败，不回落「重新解析」也不放行空作用域。"""

    async def test_require_scope_raises_when_absent(self) -> None:
        """未声明作用域的入口取作用域 → ConfigError（提示入口需声明依赖）。"""
        with pytest.raises(ConfigError, match="没有作用域"):
            ctx.require_scope_context()

    async def test_require_scope_returns_current(self) -> None:
        """已写入则原样返回。"""
        scope = _scope("t2")
        token = ctx.set_scope_context(scope)
        try:
            assert ctx.require_scope_context() is scope
        finally:
            ctx.reset_scope_context(token)

    async def test_scope_context_manager_resets_after_exit(self) -> None:
        """上下文管理器：正常退出即复位。"""
        scope = _scope("t3")

        with ctx.scope_context(scope) as entered:
            assert entered is scope
            assert ctx.get_scope_context() is scope

        assert ctx.get_scope_context() is None

    async def test_scope_context_manager_resets_on_exception(self) -> None:
        """异常路径同样复位（否则失败请求会把作用域留给后续请求）。"""
        scope = _scope("t4")

        with pytest.raises(RuntimeError, match="boom"), ctx.scope_context(scope):
            raise RuntimeError("boom")

        assert ctx.get_scope_context() is None

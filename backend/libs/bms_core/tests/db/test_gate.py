"""db 读写门（Kiwi 2617）：门钩子、物化结果代理、按操作取门的读写会话代理。

为什么这层要逐条测：门的语义是「取锁后立即读写、读完即放」。代理层一旦把门跟到结果消费完，
写者就会在门里等满上限（实测「拿着写门 10 秒」）。故这里钉住三件事：门钩子未注入即直通、
结果一律物化、读写会话只暴露正确的操作面（写会话包门、读会话按次开短会话、流式结果拒绝）。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.db import gate as gate_module
from bms_core.db.gate import (
    GATE_CRITICAL_WAIT,
    LazyGatedSession,
    ReadOperationGatedSession,
    ResultProxy,
    _MappingsProxy,
    _ScalarProxy,
    current_gate_hook,
    db_access_gate,
    requires_gate,
    set_gate_hook,
    set_gate_requirement,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2618)


@asynccontextmanager
async def _no_scope() -> AsyncGenerator[None]:
    """空门上下文（记录进入次数）。

    Yields:
        None: 无副作用。
    """
    yield


class _Row:
    """物化行替身：支持 `row[0]` 与 `row._mapping`。"""

    def __init__(self, value: object, mapping: ConcurrentStableDict[str, object] | None = None) -> None:
        """初始化。

        Args:
            value: 首列值。
            mapping: 行映射。
        """
        self._value = value
        self._mapping = mapping or ConcurrentStableDict({"id": value})

    def __getitem__(self, index: int) -> object:
        """按列序号取值。

        Args:
            index: 列序号（仅 0 有效）。

        Returns:
            object: 列值。
        """
        if index != 0:
            raise IndexError(index)
        return self._value


class _FakeResult:
    """底层执行结果替身（记录是否已关闭）。"""

    def __init__(self, rows: ConcurrentStableList[Any], rowcount: int = -1) -> None:
        """初始化。

        Args:
            rows: 物化行。
            rowcount: 受影响行数。
        """
        self._rows = rows
        self.rowcount = rowcount
        self.closed = False

    def all(self) -> ConcurrentStableList[Any]:
        """全部行。

        Returns:
            list[Any]: 行列表。
        """
        return ConcurrentStableList(self._rows)

    def close(self) -> None:
        """关闭（记录）。"""
        self.closed = True


class _FakeSession:
    """底层会话替身（读路径用）。"""

    def __init__(self, rows: ConcurrentStableList[Any] | None = None) -> None:
        """初始化。

        Args:
            rows: `execute` 返回的行。
        """
        self.rows = rows if rows is not None else ConcurrentStableList([_Row(1)])
        self.calls: ConcurrentStableList[str] = ConcurrentStableList()
        self.closed = False
        self.last_result: _FakeResult | None = None

    async def execute(self, *args: object, **kwargs: object) -> _FakeResult:
        """执行语句。

        Args:
            *args: 位置参数。
            **kwargs: 关键字参数。

        Returns:
            _FakeResult: 结果替身。
        """
        self.calls.add("execute")
        self.last_result = _FakeResult(self.rows, rowcount=7)
        return self.last_result

    async def get(self, *args: object, **kwargs: object) -> str:
        """按主键取对象。

        Args:
            *args: 位置参数。
            **kwargs: 关键字参数。

        Returns:
            str: 固定值。
        """
        self.calls.add("get")
        return "entity"

    async def scalar(self, *args: object, **kwargs: object) -> object:
        """取标量。

        Args:
            *args: 位置参数。
            **kwargs: 关键字参数。

        Returns:
            object: 固定值。
        """
        self.calls.add("scalar")
        return 42

    async def aclose(self) -> None:
        """关闭会话。"""
        self.closed = True


class _FakeWriteSession:
    """底层会话替身（写路径用：区分协程与非协程属性）。"""

    def __init__(self) -> None:
        """初始化。"""
        self.calls: ConcurrentStableList[str] = ConcurrentStableList()
        self.info: ConcurrentStableDict[str, object] = ConcurrentStableDict({"k": "v"})
        self.aclose_fails = False

    async def commit(self) -> None:
        """提交（记录）。"""
        self.calls.add("commit")

    async def rollback(self) -> None:
        """回滚（记录）。"""
        self.calls.add("rollback")

    async def add(self, instance: object) -> None:
        """记录新增。

        Args:
            instance: 待写对象。
        """
        self.calls.add(f"add:{instance}")

    async def aclose(self) -> None:
        """关闭（可配置失败）。"""
        self.calls.add("aclose")
        if self.aclose_fails:
            raise RuntimeError("close failed")

    @property
    def bind(self) -> str:
        """底层绑定标识。

        Returns:
            str: 固定标识。
        """
        return "inner-bind"


class TestGateHook(UnitCase):
    """门钩子与门要求判定：未注入直通、注入后透传四个参数。"""

    async def setup_layer(self) -> None:
        """保存全局钩子（收尾还原，避免污染同进程其它用例）。"""
        await super().setup_layer()
        self._saved_hook = current_gate_hook()
        self._saved_requirement = gate_module._requirement

    async def cleanup_layer(self) -> None:
        """还原全局钩子与门要求判定。"""
        set_gate_hook(self._saved_hook)
        set_gate_requirement(self._saved_requirement)
        await super().cleanup_layer()

    async def test_passthrough_without_hook(self) -> None:
        """未注入钩子时门直通（生产路径零开销）。"""
        set_gate_hook(None)
        assert current_gate_hook() is None
        async with db_access_gate("platform", read_only=False):
            pass

    async def test_hook_receives_arguments(self) -> None:
        """注入后门把（数据源键 / 只读 / 等待上限 / 实际库串）原样透传。"""
        seen: ConcurrentStableList[tuple[str, bool, float | None, str | None]] = ConcurrentStableList()

        @asynccontextmanager
        async def _hook(db_key: str, read_only: bool, wait: float | None, url: str | None) -> AsyncGenerator[None]:
            """记录调用。

            Args:
                db_key: 数据源键。
                read_only: 只读标记。
                wait: 等待上限。
                url: 实际库连接串。

            Yields:
                None: 门区间。
            """
            seen.add((db_key, read_only, wait, url))
            yield

        set_gate_hook(_hook)
        assert current_gate_hook() is _hook
        async with db_access_gate("tenant_demo", read_only=True, wait=GATE_CRITICAL_WAIT, url="sqlite://x"):
            pass
        assert seen[0] == ("tenant_demo", True, GATE_CRITICAL_WAIT, "sqlite://x")

    async def test_requirement_switch(self) -> None:
        """门要求判定：未注入为 False；注入后按判定结果。"""
        set_gate_requirement(None)
        assert requires_gate(SimpleNamespace()) is False
        set_gate_requirement(lambda session: True)
        assert requires_gate(SimpleNamespace()) is True


class TestResultProxies(UnitCase):
    """物化结果代理：常用只读接口与「非恰好一条」的拒绝。"""

    async def test_scalar_proxy(self) -> None:
        """标量视图：取值 / 迭代 / 条数 / 唯一性校验。"""
        proxy = _ScalarProxy(ConcurrentStableList([1, 2]))
        assert proxy.all() == ConcurrentStableList([1, 2])
        assert proxy.first() == 1
        assert list(proxy) == [1, 2]
        assert len(proxy) == 2
        assert proxy.unique() is proxy
        with pytest.raises(ValueError, match="恰好一条标量"):
            proxy.one()
        with pytest.raises(ValueError, match="最多一条标量"):
            proxy.one_or_none()
        single = _ScalarProxy(ConcurrentStableList([7]))
        assert single.one() == 7
        assert single.one_or_none() == 7
        empty = _ScalarProxy(ConcurrentStableList())
        assert empty.first() is None
        assert empty.one_or_none() is None

    async def test_mappings_proxy(self) -> None:
        """字典视图：全部 / 首个 / 迭代。"""
        proxy = _MappingsProxy(
            ConcurrentStableList([_Row(1, ConcurrentStableDict({"id": 1})), _Row(2, ConcurrentStableDict({"id": 2}))])
        )
        assert [dict(item) for item in proxy.all()] == [{"id": 1}, {"id": 2}]
        assert dict(proxy.first() or {}) == {"id": 1}
        assert [dict(item) for item in proxy] == [{"id": 1}, {"id": 2}]
        empty = _MappingsProxy(ConcurrentStableList())
        assert empty.first() is None

    async def test_result_proxy_full_surface(self) -> None:
        """结果代理：行访问 / 标量 / 映射 / 列名 / 迭代 / 关闭占位。"""
        rows = ConcurrentStableList(
            [_Row(10, ConcurrentStableDict({"id": 10})), _Row(20, ConcurrentStableDict({"id": 20}))]
        )
        proxy = ResultProxy(rows, rowcount=2)
        assert proxy.returns_rows is True
        assert proxy.rowcount == 2
        assert proxy.all() == rows
        assert proxy.fetchall() == rows
        assert len(proxy) == 2
        assert [row[0] for row in proxy] == [10, 20]
        assert proxy.first() is rows[0]
        assert proxy.unique() is proxy
        assert proxy.keys() == ConcurrentStableList(["id"])
        assert proxy.scalar() == 10
        assert proxy.scalars().all() == ConcurrentStableList([10, 20])
        assert dict(cast("Any", proxy.mappings().first())) == {"id": 10}
        proxy.close()
        with pytest.raises(ValueError, match="恰好一条结果"):
            proxy.one()
        with pytest.raises(ValueError, match="最多一条结果"):
            proxy.one_or_none()
        with pytest.raises(ValueError, match="恰好一条标量"):
            proxy.scalar_one()
        with pytest.raises(ValueError, match="最多一条标量"):
            proxy.scalar_one_or_none()
        one = ResultProxy(ConcurrentStableList([_Row(5)]))
        assert one.one() is not None
        assert one.one_or_none() is not None
        assert one.scalar_one() == 5
        assert one.scalar_one_or_none() == 5
        empty = ResultProxy(ConcurrentStableList())
        assert empty.first() is None
        assert empty.scalar() is None
        assert empty.scalar_one_or_none() is None
        assert empty.keys() == ConcurrentStableList()
        assert empty.one_or_none() is None


class TestReadOperationGatedSession(UnitCase):
    """读会话：按次开短会话，只暴露读路径，流式结果拒绝。"""

    async def test_read_operations_materialize(self) -> None:
        """execute / scalars / scalar / get 各自开短会话并在门内取完结果。"""
        session = _FakeSession()
        gated = ReadOperationGatedSession(_no_scope, lambda: _as_scope(session), bind="engine")
        assert gated.bind == "engine"
        assert gated.get_bind() == "engine"
        result = await gated.execute("select 1")
        assert isinstance(result, ResultProxy)
        assert result.rowcount == 7
        assert session.last_result is not None and session.last_result.closed is True
        scalars = await gated.scalars("select id")
        assert scalars.all() == ConcurrentStableList([1])
        assert await gated.scalar("select count(*)") == 42
        assert await gated.get("Entity", 1) == "entity"
        assert session.calls == ConcurrentStableList(["execute", "execute", "scalar", "get"])
        await gated.aclose()
        assert repr(gated) == "ReadOperationGatedSession(per-operation)"

    async def test_unknown_attribute_and_stream_rejected(self) -> None:
        """非读路径属性即拒；流式结果不支持（门无法跟到消费结束）。"""
        gated = ReadOperationGatedSession(_no_scope, lambda: _as_scope(_FakeSession()))
        with pytest.raises(AttributeError, match="读会话不提供"):
            _ = gated.add
        with pytest.raises(NotImplementedError, match="不支持流式结果"):
            await gated.stream("select 1")
        with pytest.raises(NotImplementedError, match="不支持流式结果"):
            await gated.stream_scalars("select 1")


@asynccontextmanager
async def _as_scope(session: object) -> AsyncGenerator[object]:
    """把会话包成异步上下文（读会话的 `session_factory` 形态）。

    Args:
        session: 会话对象。

    Yields:
        object: 会话。
    """
    yield session


class TestLazyGatedSession(UnitCase):
    """写会话：每个写操作取写门；事务边界降级为「退出即提交」。"""

    async def test_bind_and_basic_protocol(self) -> None:
        """绑定引擎优先用显式传入的；`info` 透传底层会话。"""
        inner = _FakeWriteSession()
        explicit = LazyGatedSession(_no_scope, inner, bind="engine")
        assert explicit.bind == "engine"
        assert explicit.get_bind() == "engine"
        assert cast("Any", explicit).info == {"k": "v"}
        inherited = LazyGatedSession(_no_scope, inner)
        assert inherited.bind == "inner-bind"
        assert "LazyGatedSession(" in repr(inherited)

    async def test_begin_commits_and_begin_nested_is_null_transaction(self) -> None:
        """`begin()` / `begin_nested()` 不开真实事务，但退出时提交。"""
        inner = _FakeWriteSession()
        gated = LazyGatedSession(_no_scope, inner)
        async with gated.begin():
            pass
        async with gated.begin_nested():
            pass
        assert inner.calls == ConcurrentStableList(["commit", "commit"])

    async def test_begin_rolls_back_on_error(self) -> None:
        """区间内异常：先尽力回滚再原样抛出。"""
        inner = _FakeWriteSession()
        gated = LazyGatedSession(_no_scope, inner)
        with pytest.raises(RuntimeError, match="boom"):
            async with gated.begin():
                raise RuntimeError("boom")
        assert inner.calls == ConcurrentStableList(["rollback"])

    async def test_proxied_calls_take_gate(self) -> None:
        """协程方法逐个包门；非协程属性原样返回。"""
        inner = _FakeWriteSession()
        entered: ConcurrentStableList[str] = ConcurrentStableList()

        @asynccontextmanager
        async def _counting_scope() -> AsyncGenerator[None]:
            """记录进入次数。

            Yields:
                None: 门区间。
            """
            entered.add("enter")
            yield

        gated = LazyGatedSession(_counting_scope, inner)
        await cast("Any", gated).add("row")
        assert entered == ConcurrentStableList(["enter"])
        assert inner.calls == ConcurrentStableList(["add:row"])

    async def test_aclose_suppresses_errors(self) -> None:
        """关闭失败被吞（门已按操作放完，关闭异常不影响请求结果）。"""
        inner = _FakeWriteSession()
        inner.aclose_fails = True
        gated = LazyGatedSession(_no_scope, inner)
        await gated.aclose()
        assert inner.calls == ConcurrentStableList(["aclose"])

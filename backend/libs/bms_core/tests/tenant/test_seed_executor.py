"""种子执行器基类（07B `02_07`）：默认按声明登记、幂等、模板方法钩子。

为什么这层要测：`SeedExecutor` 是「产品不写代码即具备远程可驱动能力」的唯一入口——
登记漏了，平台下发分支只会拿到 `rejected`；钩子时序错了，产品的扩展校验会落在错误的时点。
"""

# pyright: reportPrivateUsage=false, reportUnknownArgumentType=false, reportUnknownMemberType=false

from __future__ import annotations

from collections.abc import Callable
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.services.module_registry import SeedRecord
from bms_core.tenant.seed import handlers
from bms_core.tenant.seed.executor import SeedExecutor
from bms_core.testing.case import UnitCase
from bms_core.transaction.base import BranchHandlerRegistry

pytestmark = pytest.mark.kiwi_id(3515)


def _seed(**fields: object) -> SeedRecord:
    """造一条默认合法的种子声明（归属 platform 服务、写平台库）。"""
    base: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "name": "seed-demo",
            "module": "bms_core.tenant.seed.codes",
            "entry": "seed_product_codes_entry",
            "service": "platform",
            "db_key": "platform_platform",
            "op": "seed-demo",
        }
    )
    base.update(fields.items())
    return SeedRecord(**cast("Any", base))


def _records_of(*records: SeedRecord) -> Callable[[str], ConcurrentStableList[SeedRecord]]:
    """造「按服务取声明」的替身实现（供 monkeypatch 用）。

    Args:
        *records: 要返回的声明。

    Returns:
        Callable[[str], ConcurrentStableList[SeedRecord]]: 取声明函数。
    """

    def _records(service_key: str) -> ConcurrentStableList[SeedRecord]:
        """返回固定声明（忽略服务键）。

        Args:
            service_key: 服务键（未使用）。

        Returns:
            ConcurrentStableList[SeedRecord]: 固定声明。
        """
        del service_key
        return ConcurrentStableList(records)

    return _records


class TestDefaultRegister(UnitCase):
    """默认实现：按声明登记、幂等跳过、入口解析失败即报。"""

    def test_register_by_declaration(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """按声明登记本服务种子入口（`op` 取声明值）。"""
        record = _seed()
        monkeypatch.setattr(handlers, "service_seed_records", _records_of(record))
        registry = BranchHandlerRegistry()

        SeedExecutor(service_key="platform").register(registry)

        assert registry.resolve("seed-demo") is not None

    def test_register_is_idempotent(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """重复登记同一 `op` 不报错、不重复写（先登记者优先）。"""
        record = _seed()
        monkeypatch.setattr(handlers, "service_seed_records", _records_of(record))
        registry = BranchHandlerRegistry()

        SeedExecutor(service_key="platform").register(registry)
        SeedExecutor(service_key="platform").register(registry)

        assert list(registry.ops()) == ["seed-demo"]

    def test_missing_entry_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """声明的入口不可调用 → `TypeError`（装配期即失败，不带半套处理器起服务）。"""
        record = _seed(entry="no_such_entry")
        monkeypatch.setattr(handlers, "service_seed_records", _records_of(record))

        with pytest.raises(TypeError, match="入口不可调用"):
            SeedExecutor(service_key="platform").register(BranchHandlerRegistry())


class _EmptyResult:
    """空结果集桩（台账读取恒为「未应用」）。"""

    def first(self) -> None:
        """无行。"""
        return None


class _NoLedgerSession:
    """无台账的会话桩：读恒空、写忽略（钩子时序用；真库台账路径由 `test_seed_ledger` 覆盖）。"""

    async def execute(self, statement: object) -> _EmptyResult:
        """执行语句（不落库）。

        Args:
            statement: SQLAlchemy 语句（未使用）。

        Returns:
            _EmptyResult: 空结果集。
        """
        del statement
        return _EmptyResult()


class _HookProbe(SeedExecutor):
    """记录钩子时序的执行器（入口为桩，不碰库）。"""

    def __init__(self, record: SeedRecord) -> None:
        """初始化。

        Args:
            record: 唯一一条声明。
        """
        super().__init__(service_key="platform")
        self._record = record
        self.events: ConcurrentStableList[str] = ConcurrentStableList()

    def records(self) -> ConcurrentStableList[SeedRecord]:
        """只返回构造时给的那条声明。"""
        return ConcurrentStableList((self._record,))

    def prepare(self) -> None:
        """记录整体前置钩子。"""
        self.events.add("prepare")

    def before_entry(self, record: SeedRecord) -> None:
        """记录单种子前置钩子。"""
        self.events.add(f"before:{record.name}")

    def after_entry(self, record: SeedRecord) -> None:
        """记录单种子后置钩子。"""
        self.events.add(f"after:{record.name}")

    def _handler_for(self, record: SeedRecord) -> Any:
        """返回记录型桩入口。"""

        async def _entry(session: object, args: object) -> None:
            del session, args
            self.events.add(f"entry:{record.name}")

        return _entry


class TestExtensionHooks(UnitCase):
    """模板方法扩展位：prepare → before → entry → after（每次执行都生效）。"""

    async def test_hooks_wrap_every_entry(self) -> None:
        """钩子时序固定，且对每次分支执行都生效。"""
        probe = _HookProbe(_seed())
        registry = BranchHandlerRegistry()
        probe.register(registry)
        handler = registry.resolve("seed-demo")
        assert handler is not None

        await cast("Any", handler)(_NoLedgerSession(), ConcurrentStableDict())
        await cast("Any", handler)(_NoLedgerSession(), ConcurrentStableDict())

        assert list(probe.events) == [
            "prepare",
            "before:seed-demo",
            "entry:seed-demo",
            "after:seed-demo",
            "before:seed-demo",
            "entry:seed-demo",
            "after:seed-demo",
        ]

    def test_prepare_failure_aborts_registration(self) -> None:
        """`prepare()` 抛错 → 一条都不登记（整体前置失败即失败）。"""

        class _Failing(SeedExecutor):
            """整体前置抛错的执行器。"""

            def prepare(self) -> None:
                raise ValueError("前置校验失败")

            def records(self) -> ConcurrentStableList[SeedRecord]:
                return ConcurrentStableList((_seed(),))

        with pytest.raises(ValueError, match="前置校验失败"):
            _Failing(service_key="platform").register(BranchHandlerRegistry())

    def test_records_override_limits_scope(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """覆写 `records()` 可限制登记范围（只登记列出的种子）。"""
        first = _seed(name="seed-a", op="a")
        second = _seed(name="seed-b", op="b")
        monkeypatch.setattr(handlers, "service_seed_records", _records_of(first, second))

        class _OnlyFirst(SeedExecutor):
            """只登记第一条声明。"""

            def records(self) -> ConcurrentStableList[SeedRecord]:
                return ConcurrentStableList((first,))

        registry = BranchHandlerRegistry()
        _OnlyFirst(service_key="platform").register(registry)

        assert list(registry.ops()) == ["a"]

    def test_service_key_property(self) -> None:
        """`service_key` 暴露本服务标识（编排与自检取用）。"""
        assert SeedExecutor(service_key="platform").service_key == "platform"

    def test_thin_wrapper_registers_by_declaration(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """薄封装 `register_service_seed_handlers` 与基类同一实现（既有调用不破）。"""
        monkeypatch.setattr(handlers, "service_seed_records", _records_of(_seed()))
        registry = BranchHandlerRegistry()

        handlers.register_service_seed_handlers(registry, service_key="platform")

        assert registry.resolve("seed-demo") is not None

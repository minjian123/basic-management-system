"""导入定义契约与注册表（Kiwi 2844）：构建期 fail-fast 与批次事务并入。

为什么钉住：导入定义在构建期登记，重名 / 列键重复在运期只能表现为「某一列永远读不到值」；
批次工作单元若真的开启内层事务，逐行提交就会破坏「全量原子」——错一行也得全批回滚。
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenDict, ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.db.session import DbSession
from bms_core.db.unit_of_work import UnitOfWork
from bms_core.testing.case import UnitCase
from bms_core.transfer.base import ColumnSpec
from bms_core.transfer.definition import (
    BaseImportDefinition,
    ImportBatchUnitOfWork,
    ImportDefinitionRegistry,
    ImportRowContext,
    ImportSummary,
)
from bms_core.transfer.importer import ParsedRow, RowError

pytestmark = pytest.mark.kiwi_id(2844)

_COLUMNS: ConcurrentStableFrozenList[ColumnSpec] = ConcurrentStableFrozenList((ColumnSpec(key="name", title="姓名"),))
"""默认列集（一列）。"""


class _Definition(BaseImportDefinition):
    """最小导入定义（只实现抽象面，供注册表与默认钩子用例使用）。"""

    def __init__(
        self,
        *,
        biz: str = "demo",
        title: str = "示例",
        columns: ConcurrentStableFrozenList[ColumnSpec] = _COLUMNS,
    ) -> None:
        """按用例需要覆盖业务标识 / 标题 / 列集。"""
        self.biz = biz
        self.title = title
        self._columns = columns

    @property
    def columns(self) -> ConcurrentStableFrozenList[ColumnSpec]:
        """静态列集。"""
        return self._columns

    async def validate_row(
        self,
        row: ParsedRow,
        preloaded: object,
        *,
        config: object | None,
    ) -> ConcurrentStableFrozenList[RowError]:
        """恒无错误（本文件只验证注册表与默认钩子）。"""
        del row, preloaded, config
        return ConcurrentStableFrozenList()


class TestImportSummary(UnitCase):
    """执行汇总转作业结果摘要。"""

    def test_to_output_lists_all_five_fields(self) -> None:
        """五项汇总字段按固定键落入作业结果。"""
        summary = ImportSummary(total=10, success_count=7, fail_count=2, blocked_count=1, committed=True)

        assert dict(summary.to_output()) == {
            "total": 10,
            "success_count": 7,
            "fail_count": 2,
            "blocked_count": 1,
            "committed": True,
        }


class TestImportRowContext(UnitCase):
    """执行上下文字段装配。"""

    def test_keeps_all_collaborators(self) -> None:
        """会话 / 工作单元 / 操作人 / 租户 / 审计 / 配额 / 作业 / 参数全部按传入保留。"""
        session = cast("DbSession", object())
        uow = cast("UnitOfWork", object())
        audit = cast("Any", object())
        quota = cast("Any", object())
        job_ctx = cast("Any", object())
        config = cast("Any", object())

        ctx = ImportRowContext(
            session=session,
            uow=uow,
            actor=7,
            tenant_id=3,
            tenant_code="t1",
            audit=audit,
            quota=quota,
            job_ctx=job_ctx,
            config=config,
        )

        assert (ctx.session, ctx.uow) == (session, uow)
        assert (ctx.actor, ctx.tenant_id, ctx.tenant_code) == (7, 3, "t1")
        assert (ctx.audit, ctx.quota, ctx.job_ctx, ctx.config) == (audit, quota, job_ctx, config)

    def test_optional_collaborators_default_to_none(self) -> None:
        """可选协作者缺省为空（同步内联导入无作业上下文 / 审计）。"""
        ctx = ImportRowContext(
            session=cast("DbSession", object()),
            uow=cast("UnitOfWork", object()),
            actor=None,
            tenant_id=None,
            tenant_code=None,
        )

        assert (ctx.audit, ctx.quota, ctx.job_ctx, ctx.config) == (None, None, None, None)


class TestDefinitionDefaults(UnitCase):
    """导入定义默认钩子。"""

    async def test_columns_for_falls_back_to_static_columns(self) -> None:
        """未按布局派生时回落静态列集（既有定义零改动）。"""
        definition = _Definition()

        assert await definition.columns_for(cast("DbSession", object())) is _COLUMNS

    async def test_preload_returns_none(self) -> None:
        """缺省不做批量预取。"""
        assert await _Definition().preload(cast("DbSession", object()), ConcurrentStableList()) is None

    async def test_write_row_without_implementation_raises(self) -> None:
        """未实现写路径时报错（构建期遗漏应尽早暴露，而不是静默跳过该行）。"""
        row = ParsedRow(row_no=2, values=ConcurrentStableFrozenDict())

        with pytest.raises(NotImplementedError) as excinfo:
            await _Definition().write_row(row, cast("ImportRowContext", object()))

        assert "demo" in str(excinfo.value)

    def test_permission_codes_dedupes_single_and_set(self) -> None:
        """单值权限码与集合合并去重保序（同一码重复出现只保留一次）。"""
        definition = _Definition()
        definition.write_permission = "demo:create"
        definition.write_permissions = ConcurrentStableFrozenList(("demo:create", "demo:update"))

        assert definition.permission_codes().to_list() == ["demo:create", "demo:update"]


class TestImportBatchUnitOfWork(UnitCase):
    """批次工作单元：并入外层事务，自身不提交 / 不回滚。"""

    def test_begin_returns_empty_context_and_session_is_exposed(self) -> None:
        """`begin()` 给出空上下文（不开启会话事务），会话原样暴露给调用方。"""
        session = cast("DbSession", object())
        uow = ImportBatchUnitOfWork(session)

        assert uow.session is session

    async def test_empty_context_does_not_swallow_exceptions(self) -> None:
        """空事务上下文进入给 None，退出不吞异常（异常交外层批次回滚）。"""
        uow = ImportBatchUnitOfWork(cast("DbSession", object()))

        async with uow.begin() as entered:
            assert entered is None

        with pytest.raises(RuntimeError):
            async with uow.begin():
                raise RuntimeError("业务写失败")

    async def test_commit_and_rollback_are_noops(self) -> None:
        """提交 / 回滚均为空操作（边界由外层批次持有）。"""
        uow = ImportBatchUnitOfWork(cast("DbSession", object()))

        assert await uow.commit() is None
        assert await uow.rollback() is None


class TestImportDefinitionRegistry(UnitCase):
    """注册表登记拒绝分支与读取。"""

    def test_register_and_read_back(self) -> None:
        """登记成功后按业务标识取用，全量快照为只读副本。"""
        registry = ImportDefinitionRegistry()
        definition = _Definition()

        registry.register(definition)

        assert registry.get("demo") is definition
        assert registry.get("missing") is None
        assert dict(registry.all()) == {"demo": definition}

    def test_rejects_illegal_biz(self) -> None:
        """业务标识必须小写字母开头（路径段口径）。"""
        with pytest.raises(ValueError):
            ImportDefinitionRegistry().register(_Definition(biz="Bad-Biz"))

    def test_rejects_duplicate_biz(self) -> None:
        """同一业务标识不得重复登记。"""
        registry = ImportDefinitionRegistry()
        registry.register(_Definition())

        with pytest.raises(ValueError):
            registry.register(_Definition())

    def test_rejects_empty_title(self) -> None:
        """标题为空即拒（模板与错误明细文件名都要用它）。"""
        with pytest.raises(ValueError):
            ImportDefinitionRegistry().register(_Definition(title="  "))

    def test_rejects_empty_columns(self) -> None:
        """空列集即拒（没有列就没有可导入的字段）。"""
        with pytest.raises(ValueError):
            ImportDefinitionRegistry().register(_Definition(columns=ConcurrentStableFrozenList()))

    def test_rejects_duplicate_column_key(self) -> None:
        """列键重复即拒（同键后写会覆盖前值）。"""
        columns = ConcurrentStableFrozenList(
            (ColumnSpec(key="name", title="姓名"), ColumnSpec(key="name", title="名称"))
        )

        with pytest.raises(ValueError):
            ImportDefinitionRegistry().register(_Definition(columns=columns))

    def test_rejects_duplicate_column_title(self) -> None:
        """列标题重复即拒（模板按表头文本定位列）。"""
        columns = ConcurrentStableFrozenList(
            (ColumnSpec(key="name", title="姓名"), ColumnSpec(key="full_name", title="姓名"))
        )

        with pytest.raises(ValueError):
            ImportDefinitionRegistry().register(_Definition(columns=columns))

    def test_registry_is_process_local_and_independent(self) -> None:
        """两个注册表实例互不影响（无全局单例副作用）。"""
        first = ImportDefinitionRegistry()
        second = ImportDefinitionRegistry()
        first.register(_Definition())

        assert second.get("demo") is None
        assert dict(second.all()) == {}


class TestDefinitionColumnSet(UnitCase):
    """列集口径补充：可选值集合按列独立。"""

    def test_columns_are_frozen_list(self) -> None:
        """列集为不可变集合（运行期不得追加列）。"""
        definition = _Definition()

        assert isinstance(definition.columns, ConcurrentStableFrozenList)
        assert list(definition.columns[0].choices) == []

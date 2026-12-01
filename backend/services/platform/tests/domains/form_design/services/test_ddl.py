"""动态建列执行器（Kiwi 3178）：按方言编译加列语句与执行前的四道校验。

**本用例绝不执行任何 DDL**：`FormDdlExecutor.add_column` 真正执行 `ALTER TABLE` 的那一段属
「结构变更只归初始化通道」，已登记 `deploy/boundaries/coverage_pending_modules.json`；
这里覆盖的是进入执行之前的全部判定——表名 / 列名 / 字段键 / 类型白名单与取锁失败。
"""

from __future__ import annotations

import pytest
from sqlalchemy.dialects import mysql, postgresql, sqlite

from bms_core.core.exceptions import ConcurrentConflictError, NotFoundError, ParamError
from bms_core.fieldtype.mapping import ext_column_type
from bms_core.formdesign.identifier import derive_column_name
from bms_core.lock.base import DEFAULT_LOCK_TTL, DEFAULT_WAIT, BaseDistributedLock
from bms_core.models.platform.form_design import SysFieldExt
from bms_platform.domains.form_design.services.ddl import (
    DDL_LOCK_TTL,
    DDL_LOCK_WAIT,
    DdlOutcome,
    FormDdlExecutor,
    compile_add_column,
)
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3178)

_FIELD_KEY = "text_alpha"
"""本用例的字段键（与列名派生一致）。"""


class _BusyLock(BaseDistributedLock):
    """分布式锁替身：永不取到锁（模拟并发建列，验证 10004 分支）。"""

    auto_register = False
    key = "busy_lock"
    plugin_name = "busy_lock"

    async def acquire(self, key: str, *, ttl: int = DEFAULT_LOCK_TTL, wait: float = DEFAULT_WAIT) -> str | None:
        """恒取锁失败。

        Args:
            key: 锁键。
            ttl: 持有时长。
            wait: 等待上限。

        Returns:
            str | None: 恒 None（未取到）。
        """
        del key, ttl, wait
        return None

    async def release(self, key: str, token: str) -> bool:
        """恒释放失败（未持有）。

        Args:
            key: 锁键。
            token: 持有令牌。

        Returns:
            bool: 恒 False。
        """
        del key, token
        return False

    async def extend(self, key: str, token: str, *, ttl: int = DEFAULT_LOCK_TTL) -> bool:
        """恒续期失败（未持有）。

        Args:
            key: 锁键。
            token: 持有令牌。
            ttl: 持有时长。

        Returns:
            bool: 恒 False。
        """
        del key, token, ttl
        return False


def _field(
    *,
    table_name: str = "sys_role",
    field_key: str = _FIELD_KEY,
    column_name: str | None = None,
    field_type: str = "text",
) -> SysFieldExt:
    """构造一条自建字段行（未落库；DDL 执行器只读它的四个字段）。

    Args:
        table_name: 目标物理表名。
        field_key: 字段键。
        column_name: 物理列名（缺省按字段键派生）。
        field_type: 字段类型。

    Returns:
        SysFieldExt: 自建字段行。
    """
    return SysFieldExt(
        form_code="ns_form",
        field_key=field_key,
        name="自建字段",
        type=field_type,
        column_name=column_name if column_name is not None else derive_column_name(field_key),
        table_name=table_name,
        ddl_status="pending",
        sort=0,
        status="enabled",
    )


class TestCompileAddColumn(PlatformTenantDbCase):
    """按方言编译加列语句（纯函数，不连库）。"""

    async def test_compiles_for_three_dialects(self) -> None:
        """三种方言都产出 `ALTER TABLE … ADD COLUMN`，含表名 / 列名 / 类型。"""
        for dialect in (postgresql.dialect(), mysql.dialect(), sqlite.dialect()):
            statement = compile_add_column(dialect, "sys_role", "ext_a", ext_column_type("text"), "备注")

            assert statement.startswith("ALTER TABLE sys_role ADD COLUMN ext_a ")
            assert "VARCHAR" in statement.upper()

    async def test_column_comment_does_not_leak_into_sql(self) -> None:
        """列注释只进方言元数据，不拼进语句文本（防注入）。"""
        statement = compile_add_column(
            postgresql.dialect(), "sys_role", "ext_a", ext_column_type("number"), "'; DROP TABLE sys_role; --"
        )

        assert "DROP TABLE" not in statement
        assert "ext_a" in statement

    async def test_lock_constants_are_consistent(self) -> None:
        """锁 TTL 与等待时长取自模块常量（30s / 5s，可重试语义）。"""
        assert (DDL_LOCK_TTL, DDL_LOCK_WAIT) == (30, 5.0)

    async def test_outcome_is_frozen_value(self) -> None:
        """执行结果是不变值对象（列名 + 是否本次新建）。"""
        outcome = DdlOutcome(column_name="ext_a", created=True)

        assert (outcome.column_name, outcome.created) == ("ext_a", True)


class TestAddColumnGuards(PlatformTenantDbCase):
    """执行前的白名单与锁判定（不触达 `ALTER TABLE`）。"""

    def _executor(self, lock: BaseDistributedLock | None = None) -> FormDdlExecutor:
        """构造执行器。

        Args:
            lock: 分布式锁（None 用永不取锁成功的替身）。

        Returns:
            FormDdlExecutor: 执行器实例。
        """
        return FormDdlExecutor(self.session, lock=lock or _BusyLock(), tenant="ns_tenant")

    async def test_rejects_illegal_table_name(self) -> None:
        """表名不在白名单形态时拒（10001），不进入锁与探测。"""
        with pytest.raises(ParamError):
            await self._executor().add_column(_field(table_name="sys-role"), comment="备注")

    async def test_rejects_illegal_column_name(self) -> None:
        """列名形态非法时拒（10001）。"""
        with pytest.raises(ParamError):
            await self._executor().add_column(_field(column_name="ext a"), comment="备注")

    async def test_rejects_column_not_matching_field_key(self) -> None:
        """列名与字段键派生结果不一致时拒（40406，防绕过白名单改列名）。"""
        from bms_core.core.exceptions import FormColumnConflictError

        with pytest.raises((FormColumnConflictError, ParamError)):
            await self._executor().add_column(_field(column_name="ext_other"), comment="备注")

    async def test_rejects_illegal_field_key(self) -> None:
        """字段键含非法字符时拒（10001）。"""
        with pytest.raises(ParamError):
            await self._executor().add_column(_field(field_key="Bad Key"), comment="备注")

    async def test_rejects_unknown_field_type(self) -> None:
        """类型不在四库映射白名单时拒（10002）。"""
        with pytest.raises(NotFoundError):
            await self._executor().add_column(_field(field_type="rich_text"), comment="备注")

    async def test_lock_busy_raises_retryable_conflict(self) -> None:
        """取不到 DDL 锁时报并发冲突（10004，可重试），不执行任何语句。"""
        with pytest.raises(ConcurrentConflictError):
            await self._executor().add_column(_field(), comment="备注")

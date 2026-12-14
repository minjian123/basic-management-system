"""动态建列执行器（Kiwi 3178）：方言编译、执行前四道校验与临时库上真建列。

**结构变更只归初始化通道**：`add_column` 真执行 `ALTER TABLE` 的整段（探列 → 编译 → 执行 →
幂等命中 / 失败回写）只在 `tests_support.init_channel` 开出的**一次性临时库**上验证，退出即删；
共享库上仍只跑到执行前判定——表名 / 列名 / 字段键 / 类型白名单与取锁失败。
"""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import Column, Integer, MetaData, Table
from sqlalchemy.dialects import mysql, postgresql, sqlite

from bms_core.core.exceptions import ConcurrentConflictError, FormDdlFailedError, NotFoundError, ParamError
from bms_core.db.bootstrap import apply_metadata_schema
from bms_core.fieldtype.mapping import ext_column_type
from bms_core.formdesign.identifier import derive_column_name
from bms_core.lock.base import DEFAULT_LOCK_TTL, DEFAULT_WAIT, BaseDistributedLock
from bms_core.models.platform.form_design import SysFieldExt
from bms_core.testing.shared_db import open_shared_session
from bms_platform.domains.form_design.services.ddl import (
    DDL_LOCK_TTL,
    DDL_LOCK_WAIT,
    DdlOutcome,
    FormDdlExecutor,
    compile_add_column,
)
from tests_support.cases import PlatformTenantDbCase
from tests_support.init_channel import temporary_databases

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


class _OpenLock(BaseDistributedLock):
    """分布式锁替身：恒取到锁（验证建列主路径；真锁语义由锁专项用例覆盖）。"""

    auto_register = False
    key = "open_lock"
    plugin_name = "open_lock"

    async def acquire(self, key: str, *, ttl: int = DEFAULT_LOCK_TTL, wait: float = DEFAULT_WAIT) -> str | None:
        """恒取锁成功。

        Args:
            key: 锁键。
            ttl: 持有时长。
            wait: 等待上限。

        Returns:
            str | None: 持有令牌。
        """
        del key, ttl, wait
        return "open-token"

    async def release(self, key: str, token: str) -> bool:
        """恒释放成功。

        Args:
            key: 锁键。
            token: 持有令牌。

        Returns:
            bool: 恒 True。
        """
        del key, token
        return True

    async def extend(self, key: str, token: str, *, ttl: int = DEFAULT_LOCK_TTL) -> bool:
        """恒续期成功。

        Args:
            key: 锁键。
            token: 持有令牌。
            ttl: 持有时长。

        Returns:
            bool: 恒 True。
        """
        del key, token, ttl
        return True


_PROBE_TABLE = "probe_field_table"
"""临时库上的探针表名（形态合法即可，不依赖归属登记）。"""


class TestAddColumnExecution(PlatformTenantDbCase):
    """一次性临时库上真执行加列（探列 / 编译 / ALTER / 幂等命中 / 失败回写）。

    结构变更只归初始化通道：目标表与列都只建在通道开出的临时库里，退出即删。
    """

    async def _prepare(self, url: str) -> None:
        """在临时库建探针表（只有主键列，加列由被测执行器完成）。

        Args:
            url: 临时库连接串。
        """
        metadata = MetaData()
        Table(_PROBE_TABLE, metadata, Column("id", Integer, primary_key=True))
        await asyncio.to_thread(apply_metadata_schema, url, metadata, target="form-ddl-probe")

    async def test_adds_column_then_hits_idempotent_branch(self) -> None:
        """首次建列 created=True；同字段再建命中「列已存在」返回 created=False。"""
        async with temporary_databases("form_ddl", count=1) as urls:
            url = urls[0]
            await self._prepare(url)

            async with open_shared_session(url) as session:
                executor = FormDdlExecutor(session, lock=_OpenLock(), tenant="ns_tenant")
                field = _field(table_name=_PROBE_TABLE)

                first = await executor.add_column(field, comment="备注")
                # 提交后再探列：未提交的 ALTER 会持有该表排他锁，而探测走 inspect(engine) 新连接，
                # 同会话不提交就会自己等自己（实测卡死）。
                await session.commit()
                second = await executor.add_column(field, comment="备注")

                assert first == DdlOutcome(column_name=derive_column_name(_FIELD_KEY), created=True)
                assert second == DdlOutcome(column_name=derive_column_name(_FIELD_KEY), created=False)

    async def test_execution_failure_is_wrapped(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """执行期异常包成 FormDdlFailedError（含表 / 列 / 语句），不吞错。"""
        async with temporary_databases("form_ddl_fail", count=1) as urls:
            url = urls[0]
            await self._prepare(url)

            async def _boom(self: FormDdlExecutor, sql: str) -> None:
                raise RuntimeError(f"ddl boom: {sql}")

            monkeypatch.setattr(FormDdlExecutor, "_execute_ddl", _boom)
            async with open_shared_session(url) as session:
                executor = FormDdlExecutor(session, lock=_OpenLock(), tenant=None)

                with pytest.raises(FormDdlFailedError, match="建列失败"):
                    await executor.add_column(_field(table_name=_PROBE_TABLE), comment="备注")

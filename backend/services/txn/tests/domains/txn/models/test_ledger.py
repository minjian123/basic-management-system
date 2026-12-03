"""账本三表声明：表名、关键列、唯一约束与索引。

ORM 声明是纯配置，业务用例只会「用到」而不会「断言」它；表名或列名写错时数据库层面报错要等到
真写入才暴露，故这里按《数据库设计》表文件逐项对齐一次。
"""

# 本文件读 SQLAlchemy 表对象（`__table__.constraints` / `indexes` 在类型桩里落在未声明的基类上），
# 故放开成员与变量类型判定，并放开表对象属性访问。
# pyright: reportAttributeAccessIssue=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportReturnType=false

from __future__ import annotations

import pytest
from sqlalchemy import UniqueConstraint

from bms_core.core.concurrent import ConcurrentStableList, ConcurrentStableSet
from bms_core.models.base import BaseModel, SnowflakeId
from bms_txn.domains.txn.models import ledger as ledger_module
from bms_txn.domains.txn.models.ledger import GlobalTxn, GlobalTxnBranch, GlobalTxnRecovery
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3492)


def _columns(model: type[BaseModel]) -> ConcurrentStableList[str]:
    """取模型映射列名（按声明顺序）。

    Args:
        model: 模型类。

    Returns:
        ConcurrentStableList[str]: 列名清单。
    """
    return ConcurrentStableList(column.name for column in model.__table__.columns)


def _unique_names(model: type[BaseModel]) -> ConcurrentStableList[str]:
    """取模型表级唯一约束名。

    Args:
        model: 模型类。

    Returns:
        ConcurrentStableList[str]: 唯一约束名清单。
    """
    return ConcurrentStableList(
        constraint.name or "" for constraint in model.__table__.constraints if isinstance(constraint, UniqueConstraint)
    )


class TestTxnModelDeclarations(ServiceUnitCase):
    """账本三张表的声明形态。"""

    async def test_export_surface(self) -> None:
        """模型模块出口只列三个模型符号，且与包再导出同一对象。"""
        assert list(ledger_module.__all__) == ["GlobalTxn", "GlobalTxnBranch", "GlobalTxnRecovery"]
        assert ledger_module.GlobalTxn is GlobalTxn
        assert ledger_module.GlobalTxnBranch is GlobalTxnBranch
        assert ledger_module.GlobalTxnRecovery is GlobalTxnRecovery

    async def test_table_names(self) -> None:
        """三张表名与《数据库设计》一致（`txn_` 前缀，单数 snake_case）。"""
        assert GlobalTxn.__tablename__ == "txn_global"
        assert GlobalTxnBranch.__tablename__ == "txn_global_branch"
        assert GlobalTxnRecovery.__tablename__ == "txn_global_recovery"

    async def test_global_txn_columns(self) -> None:
        """主记录：全局事务标识、发起方、状态机、截止与决定点，外加基座系统列。"""
        names = _columns(GlobalTxn)

        assert names[:5] == ["global_txn_id", "caller_service", "state", "deadline_at", "decided_at"]
        for system in ("id", "created_at", "created_by", "updated_at", "updated_by", "deleted_at", "version"):
            assert system in names

    async def test_global_txn_branch_columns(self) -> None:
        """分支：事务 + 分支标识、参与方寻址（服务 / 库键 / xid）、状态与驱动痕迹。"""
        names = _columns(GlobalTxnBranch)

        assert names[:9] == [
            "global_txn_id",
            "branch_id",
            "service",
            "db_key",
            "xid",
            "state",
            "retry_count",
            "last_error",
            "request_hash",
        ]
        assert "parent_id" in names

    async def test_global_txn_recovery_columns(self) -> None:
        """台账：被处置事务、处置动作与处置方、发现时刻与结论（只留痕不改业务数据）。"""
        names = _columns(GlobalTxnRecovery)

        assert names[:9] == [
            "global_txn_id",
            "caller_service",
            "branch_id",
            "detected_at",
            "hung_seconds",
            "action",
            "actor",
            "handler",
            "conclusion",
        ]
        assert "parent_id" in names

    async def test_unique_constraints(self) -> None:
        """两张业务表各一条「业务键 + 软删时刻」复合唯一（软删后可重建同键行）。"""
        assert _unique_names(GlobalTxn) == ["uq_txn_global_txn_id_deleted_at"]
        assert _unique_names(GlobalTxnBranch) == ["uq_txn_global_branch_txn_branch_deleted_at"]
        assert _unique_names(GlobalTxnRecovery) == []

    async def test_indexes(self) -> None:
        """索引覆盖「状态 + 截止」「事务 + 状态」「状态 + 更新时间」三类扫描面。"""
        global_indexes = ConcurrentStableSet(index.name or "" for index in GlobalTxn.__table__.indexes)
        branch_indexes = ConcurrentStableSet(index.name or "" for index in GlobalTxnBranch.__table__.indexes)
        recovery_indexes = ConcurrentStableSet(index.name or "" for index in GlobalTxnRecovery.__table__.indexes)

        assert ConcurrentStableSet({"idx_txn_global_state"}) <= global_indexes
        assert ConcurrentStableSet({"idx_txn_global_branch_txn", "idx_txn_global_branch_state"}) <= branch_indexes
        assert (
            ConcurrentStableSet({"idx_txn_global_recovery_txn", "idx_txn_global_recovery_detected_at"})
            <= recovery_indexes
        )

    async def test_defaults_and_nullability(self) -> None:
        """状态与重试次数有缺省；决定点 / 失败原因可空（未发生即 NULL）。"""
        txn_columns = {column.name: column for column in GlobalTxn.__table__.columns}
        branch_columns = {column.name: column for column in GlobalTxnBranch.__table__.columns}

        assert getattr(txn_columns["state"].default, "arg", None) == "active"
        assert txn_columns["decided_at"].nullable is True
        assert getattr(branch_columns["state"].default, "arg", None) == "active"
        assert getattr(branch_columns["retry_count"].default, "arg", None) == 0
        assert branch_columns["last_error"].nullable is True

    async def test_parent_id_uses_snowflake_type(self) -> None:
        """`parent_id` 是自引用明细归属列，必须用雪花 ID 类型（禁用裸 BigInteger）。"""
        branch_columns = {column.name: column for column in GlobalTxnBranch.__table__.columns}
        recovery_columns = {column.name: column for column in GlobalTxnRecovery.__table__.columns}

        assert isinstance(branch_columns["parent_id"].type, SnowflakeId)
        assert isinstance(recovery_columns["parent_id"].type, SnowflakeId)

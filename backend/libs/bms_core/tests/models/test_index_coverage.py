"""索引覆盖走查与缺口修复（Kiwi 3663）：表文件↔模型索引、补齐清单、四方言 DDL 与建表落表。"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportAttributeAccessIssue=false, reportArgumentType=false

from __future__ import annotations

import asyncio
import importlib
import re
from typing import Any

import pytest
from dmSQLAlchemy.dmpython import DMDialect_dmPython  # pyright: ignore[reportMissingTypeStubs]
from sqlalchemy import MetaData, Table, UniqueConstraint, inspect
from sqlalchemy.dialects import mysql, postgresql, sqlite
from sqlalchemy.schema import CreateIndex

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.db.bootstrap import _dm_safe_metadata, apply_metadata_schema
from bms_core.db.migration import REPO_ROOT
from bms_core.db.sync import create_sync_engine
from bms_core.models.base import Base
from bms_core.testing.case import UnitCase
from ops.check_tables import imported_model_tables
from tests_support.init_channel import temporary_sqlite_url

pytestmark = pytest.mark.kiwi_id(3663)

_DOC_ROOT = REPO_ROOT / "bms文档/设计/数据库设计/数据表设计"
_INDEX_ROW = re.compile(r"^\| `(?P<name>[^`]+)` \| (?P<kind>唯一|普通) \| `(?P<cols>[^`]+)` \|", re.M)
_FIELD_ROW = re.compile(
    r"^\| `(?P<name>[^`]+)` \| (?P<type>[^|]+) \| (?P<nullable>[^|]+) \| (?P<constraint>[^|]+) \|", re.M
)
_WORD = re.compile(r"[a-z_][a-z0-9_]*")

_DOC_ONLY_TABLES = ConcurrentStableSet(
    {"sys_data_audit_log", "sys_login_log", "sys_open_log", "sys_operation_log", "sys_product_contract"}
)
# 仅模型、无表文件的表：`ai_chat_log` 为暂缓表；`demo` 为示例模型（登记在表归属无域表，
# 模块在平台模型清单内，被同进程任一测试导入后即进入 `Base.metadata`，故意无表文件）。
_MODEL_ONLY_TABLES = ConcurrentStableSet({"ai_chat_log", "demo"})

# 本轮确认补齐的 24 表 34 个普通索引（表 → [(索引名, 列清单)]）
_NEW_INDEXES: ConcurrentStableDict[str, ConcurrentStableList[tuple[str, str]]] = ConcurrentStableDict(
    {
        "sys_collaboration": ConcurrentStableList(
            [
                ("idx_sys_collaboration_product_status", "product_key,status"),
                ("idx_sys_collaboration_domain_status", "domain,status"),
            ]
        ),
        "sys_collaboration_usage": ConcurrentStableList(
            [("idx_sys_collaboration_usage_capability", "capability_name,status")]
        ),
        "sys_dashboard_card_i18n": ConcurrentStableList([("idx_sys_dashboard_card_i18n_mid", "mid")]),
        "sys_dashboard_template": ConcurrentStableList([("idx_sys_dashboard_template_scope_role", "scope,role_id")]),
        "sys_data_source": ConcurrentStableList([("idx_sys_data_source_product_status", "product_key,status")]),
        "sys_errcode": ConcurrentStableList(
            [
                ("idx_sys_errcode_product_status", "product_key,status"),
                ("idx_sys_errcode_segment", "segment,status"),
            ]
        ),
        "sys_seed": ConcurrentStableList(
            [
                ("idx_sys_seed_product_status", "product_key,status"),
                ("idx_sys_seed_select", "owner_level,db_kind,status"),
            ]
        ),
        "sys_client": ConcurrentStableList(
            [("idx_sys_client_name", "name"), ("idx_sys_client_created_at", "created_at")]
        ),
        "sys_config": ConcurrentStableList(
            [("idx_sys_config_status", "status"), ("idx_sys_config_updated_at", "updated_at")]
        ),
        "sys_i18n_message": ConcurrentStableList([("idx_sys_i18n_message_updated_at", "updated_at")]),
        "sys_job_type": ConcurrentStableList([("idx_sys_job_type_created_at", "created_at")]),
        "sys_mail_template": ConcurrentStableList(
            [
                ("idx_sys_mail_template_created_at", "created_at"),
                ("idx_sys_mail_template_updated_at", "updated_at"),
            ]
        ),
        "sys_release_manifest": ConcurrentStableList(
            [
                ("idx_sys_release_manifest_topology_version", "topology_version"),
                ("idx_sys_release_manifest_status", "status"),
            ]
        ),
        "sys_release_manifest_domain": ConcurrentStableList([("idx_sys_release_manifest_domain_status", "status")]),
        "sys_role": ConcurrentStableList([("idx_sys_role_name", "name")]),
        "sys_session": ConcurrentStableList(
            [("idx_sys_session_login_at", "login_at"), ("idx_sys_session_expires_at", "expires_at")]
        ),
        "sys_tenant_topology": ConcurrentStableList(
            [
                ("idx_sys_tenant_topology_topology_version", "topology_version"),
                ("idx_sys_tenant_topology_status", "status"),
            ]
        ),
        "txn_global": ConcurrentStableList([("idx_txn_global_created_at", "created_at")]),
        "txn_global_branch": ConcurrentStableList([("idx_txn_global_branch_created_at", "created_at")]),
        "sys_help_article": ConcurrentStableList([("idx_sys_help_article_package_id", "package_id")]),
        "sys_user": ConcurrentStableList(
            [("idx_sys_user_phone", "phone"), ("idx_sys_user_status_last_login_at", "status,last_login_at")]
        ),
        "sys_task_log": ConcurrentStableList([("idx_sys_task_log_status_started_at", "status,started_at")]),
        "wf_event_wait": ConcurrentStableList([("idx_wf_event_wait_status_updated_at", "status,updated_at")]),
        "wf_task_reminder": ConcurrentStableList([("idx_wf_task_reminder_status_reminded_at", "status,reminded_at")]),
    }
)

_CONTENT_HASH_DOC_TABLES = ConcurrentStableSet(
    {
        "sys_collaboration",
        "sys_collaboration_usage",
        "sys_data_source",
        "sys_domain",
        "sys_errcode",
        "sys_product_form",
        "sys_product_route",
        "sys_seed",
    }
)


def _doc_indexes(table: str) -> ConcurrentStableDict[str, str]:
    """解析表文件 §3 索引表：索引名 → `类型|列1,列2`。"""
    text = (_DOC_ROOT / f"{table}.md").read_text(encoding="utf-8")
    result: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    for match in _INDEX_ROW.finditer(text):
        cols = ",".join(_WORD.findall(match.group("cols")))
        result.set(match.group("name"), f"{match.group('kind')}|{cols}")
    return result


def _model_indexes(table: Table) -> ConcurrentStableDict[str, str]:
    """模型表索引声明：索引名 → `类型|列1,列2`（跳过 BaseModel 公共软删除索引）。"""
    result: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    for index in table.indexes:
        name = str(index.name)
        if name == f"idx_{table.name}_deleted_at":
            continue
        cols = ",".join(str(column.name) for column in index.columns)
        result.set(name, f"{'唯一' if index.unique else '普通'}|{cols}")
    for constraint in table.constraints:
        if isinstance(constraint, UniqueConstraint):
            cols = ",".join(str(column.name) for column in constraint.columns)
            result.set(str(constraint.name), f"唯一|{cols}")
    return result


def _touched_metadata() -> MetaData:
    """复制本轮 24 张受影响表的元数据（供建表 / 方言断言，不污染全局元数据）。"""
    metadata = MetaData(naming_convention=Base.metadata.naming_convention)
    for name in sorted(_NEW_INDEXES):
        Base.metadata.tables[name].to_metadata(metadata)
    return metadata


class TestIndexDocumentAlignment(UnitCase):
    """表文件 ↔ 模型索引声明一致性（覆盖全量 109 张有表文件模型）。"""

    async def test_table_inventory_matches_table_files(self) -> None:
        """表文件 ↔ 模型表：4 分片 + 暂缓契约表仅文档，ai_chat_log / demo 仅模型。"""
        # 显式导入示例模型模块，使断言与测试执行顺序无关（`imported_model_tables` 只统计已导入的
        # declared 模块；全量批次中同进程其它测试可能先导入 `demo`，单文件运行则没有）。
        importlib.import_module("bms_core.models.platform.demo")
        modeled = imported_model_tables()
        docs = ConcurrentStableSet(path.stem for path in _DOC_ROOT.glob("*.md"))
        assert docs - modeled == _DOC_ONLY_TABLES
        assert modeled - docs == _MODEL_ONLY_TABLES

    async def test_every_model_table_indexes_match_table_file(self) -> None:
        """所有同时有表文件与模型的表，索引名 / 列序 / 唯一性与表文件 §3 逐项一致。"""
        modeled = imported_model_tables()
        docs = ConcurrentStableSet(path.stem for path in _DOC_ROOT.glob("*.md"))
        mismatches: ConcurrentStableList[str] = ConcurrentStableList()
        for name in sorted(modeled & docs):
            table = Base.metadata.tables[name]
            if _model_indexes(table) != _doc_indexes(name):
                mismatches.add(name)
        assert mismatches == ConcurrentStableList()

    async def test_new_indexes_present_and_index_budget_within_five(self) -> None:
        """34 个新增索引名副其实、表文件有记录，且每表索引总数（含公共软删）≤5。"""
        imported_model_tables()
        for table_name, entries in _NEW_INDEXES.items():
            table = Base.metadata.tables[table_name]
            model_indexes = _model_indexes(table)
            doc_indexes = _doc_indexes(table_name)
            for index_name, cols in entries:
                expected = f"普通|{cols}"
                assert model_indexes.get(index_name) == expected, (table_name, index_name)
                assert doc_indexes.get(index_name) == expected, (table_name, index_name)
            assert (
                len(table.indexes) + sum(1 for item in table.constraints if isinstance(item, UniqueConstraint)) <= 5
            ), table_name

    async def test_content_hash_field_notes_corrected_without_useless_index(self) -> None:
        """8 张声明表字段约束列改为「—」且无 content_hash 索引；seed_ledger 索引保留。"""
        imported_model_tables()
        for table_name in _CONTENT_HASH_DOC_TABLES:
            text = (_DOC_ROOT / f"{table_name}.md").read_text(encoding="utf-8")
            constraints: ConcurrentStableDict[str, str] = ConcurrentStableDict()
            for match in _FIELD_ROW.finditer(text):
                constraints.set(match.group("name"), match.group("constraint").strip())
            assert constraints.get("content_hash") == "—", table_name
            maybe_indexes: ConcurrentStableList[str] = ConcurrentStableList(
                name for name in _doc_indexes(table_name) if "content_hash" in name
            )
            assert maybe_indexes == ConcurrentStableList()
            table = Base.metadata.tables[table_name]
            assert not any("content_hash" in str(index.name) for index in table.indexes), table_name
        seed_ledger = Base.metadata.tables["sys_seed_ledger"]
        assert "idx_sys_seed_ledger_content_hash" in ConcurrentStableSet(
            str(index.name) for index in seed_ledger.indexes
        )


class TestFourDialectIndexDdl(UnitCase):
    """四方言 DDL 编译断言（SQLite / MySQL / PostgreSQL / 达梦）。"""

    async def test_new_indexes_compile_on_four_dialects(self) -> None:
        """每个新增索引在四方言下均生成 `CREATE INDEX` 且名 / 表 / 列齐全。"""
        imported_model_tables()
        dialects = (
            ("sqlite", sqlite.dialect()),
            ("mysql", mysql.dialect()),
            ("postgresql", postgresql.dialect()),
            ("dm", DMDialect_dmPython()),
        )
        for table_name, entries in _NEW_INDEXES.items():
            table = Base.metadata.tables[table_name]
            index_by_name: ConcurrentStableDict[str, Any] = ConcurrentStableDict(
                {str(index.name): index for index in table.indexes}
            )
            for index_name, cols in entries:
                ddl_index = index_by_name[index_name]
                for dialect_name, dialect in dialects:
                    ddl = str(CreateIndex(ddl_index).compile(dialect=dialect))
                    assert f"CREATE INDEX {index_name}" in ddl, (dialect_name, index_name)
                    assert f"ON {table_name}" in ddl, (dialect_name, index_name)
                    for col in cols.split(","):
                        assert col in ddl, (dialect_name, index_name, col)

    async def test_dm_safe_metadata_keeps_plain_indexes(self) -> None:
        """达梦建表副本只剔除含可空列的唯一约束 / 唯一索引，本批普通索引全部保留。"""
        imported_model_tables()
        copied = _dm_safe_metadata(_touched_metadata())
        for table_name, entries in _NEW_INDEXES.items():
            names: ConcurrentStableSet[str] = ConcurrentStableSet(
                str(index.name) for index in copied.tables[table_name].indexes
            )
            for index_name, _cols in entries:
                assert index_name in names, (table_name, index_name)


class TestTemporarySqliteIndexCreation(UnitCase):
    """既有建表入口在临时 SQLite 新库真实落表且幂等。"""

    async def test_apply_metadata_schema_creates_indexes_idempotently(self) -> None:
        """首次建 24 表并生成新增索引；重跑全命中已存在且索引仍在。"""
        imported_model_tables()
        metadata = _touched_metadata()
        rows: ConcurrentStableList[tuple[str, str]] = ConcurrentStableList(
            (table_name, index_name) for table_name, entries in _NEW_INDEXES.items() for index_name, _cols in entries
        )
        async with temporary_sqlite_url("index-coverage") as url:
            first = await asyncio.to_thread(apply_metadata_schema, url, metadata, target="index-coverage")
            second = await asyncio.to_thread(apply_metadata_schema, url, metadata, target="index-coverage")
            engine = create_sync_engine(url)
            try:
                with engine.connect() as connection:
                    inspector = inspect(connection)
                    for table_name, index_name in rows:
                        names: ConcurrentStableSet[str] = ConcurrentStableSet(
                            str(item["name"]) for item in inspector.get_indexes(table_name)
                        )
                        assert index_name in names, (table_name, index_name)
            finally:
                engine.dispose()
        assert (first.total, first.created, first.existing) == (24, 24, 0)
        assert (second.total, second.created, second.existing) == (24, 0, 24)

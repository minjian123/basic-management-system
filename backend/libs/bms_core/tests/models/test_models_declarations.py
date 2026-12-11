"""models 子包声明口径（Kiwi 2634）：72 张表的类型、命名与约束护栏。

为什么这层要测：这批模型是 identity / platform / tenant 三个子包的**表结构声明**，没有业务逻辑可测，
但声明本身有硬约束——① 以 `_id` 结尾的列承载雪花主键，用裸 `BigInteger` 会在 SQLite 丢精度；
② 多值列必须 `StableJson`，裸 `JSON` 读回是内置容器，与声明类型不符；③ 不建物理外键（逻辑外键约定）；
④ 唯一约束与索引名要带 `uq_` / `idx_` 前缀，否则命名规范与 Alembic 生成物对不上。

用例只做「聚合护栏 + 快照」，不逐表逐字段堆断言——那只是把表结构抄一遍。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportAttributeAccessIssue=false

from __future__ import annotations

import importlib
import pkgutil
import re
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableList, ConcurrentStableSet
from bms_core.models.base import Base, BaseModel, SnowflakeId, StableJson
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2634)

_SNAKE_CASE = re.compile(r"^[a-z][a-z0-9_]*$")
"""表名 / 列名的 snake_case 口径。"""

_SUBPACKAGE_MODEL_COUNT = 74
"""三个子包模型数快照（02_08 新增 `SysProductForm` / `SysProductFormField`，72 → 74）。"""
"""identity / platform / tenant 三个子包的 `BaseModel` 子类数量快照（新增模型时同步本行）。"""

_INTEGER_FAMILY = ("BigInteger", "Integer", "SmallInteger", "DECIMAL")
"""雪花 ID 禁止使用的整型族（SQLite 会把超过 64 位的整数转 `REAL` 丢精度）。"""

_STANDARD_COLUMNS = ("id", "created_at", "created_by", "updated_at", "updated_by", "deleted_at", "version")
"""`BaseModel` 为每张表提供的标准列。"""


def _import_all_models() -> None:
    """导入三个子包下的全部模型模块，确保类定义进入注册表。"""
    import bms_core.models.identity as identity_pkg
    import bms_core.models.platform as platform_pkg
    import bms_core.models.tenant as tenant_pkg

    for package in (identity_pkg, platform_pkg, tenant_pkg):
        for info in pkgutil.iter_modules(package.__path__, prefix=f"{package.__name__}."):
            importlib.import_module(info.name)


def _all_base_models() -> ConcurrentStableList[type[BaseModel]]:
    """收集全部 `BaseModel` 子类（含多层继承）。

    Returns:
        ConcurrentStableList[type[BaseModel]]: 模型类清单。
    """
    collected: ConcurrentStableList[type[BaseModel]] = ConcurrentStableList()

    def _walk(root: type[BaseModel]) -> None:
        """递归收集子类。

        Args:
            root: 起始基类。
        """
        for sub in root.__subclasses__():
            collected.add(sub)
            _walk(sub)

    _walk(BaseModel)
    return collected


class TestModelInventory(UnitCase):
    """模型清单：数量快照、表名唯一与命名。"""

    async def test_model_and_table_counts(self) -> None:
        """三个子包的模型数符合快照；全局登记表至少含子包表与归档表。"""
        _import_all_models()
        subpackage = ConcurrentStableList(
            model
            for model in _all_base_models()
            if model.__module__.startswith(
                ("bms_core.models.identity", "bms_core.models.platform", "bms_core.models.tenant")
            )
        )
        assert len(subpackage) == _SUBPACKAGE_MODEL_COUNT
        tables = ConcurrentStableSet(Base.metadata.tables)
        assert {"sys_session", "sys_user", "sys_menu", "sys_tenant", "sys_archive_record"} <= tables

    async def test_table_names_unique_and_snake_case(self) -> None:
        """表名唯一且为 snake_case（无重复登记、无大小写混写）。"""
        _import_all_models()
        names = ConcurrentStableList(model.__table__.name for model in _all_base_models())
        assert len(names) == len(set(names))
        assert all(_SNAKE_CASE.match(name) for name in names)

    async def test_no_physical_foreign_keys(self) -> None:
        """不建物理外键（逻辑外键约定，跨库迁移不受约束牵连）。"""
        _import_all_models()
        offenders = ConcurrentStableList[str]()
        for table in Base.metadata.tables.values():
            if table.foreign_keys:
                offenders.add(table.name)
        assert offenders == ConcurrentStableList()


class TestStandardColumns(UnitCase):
    """标准列与雪花主键。"""

    async def test_every_model_has_standard_columns(self) -> None:
        """每张业务表都有 `BaseModel` 的七个标准列。"""
        _import_all_models()
        missing = ConcurrentStableList[str]()
        for model in _all_base_models():
            table = model.__table__
            for column in _STANDARD_COLUMNS:
                if column not in table.c:
                    missing.add(f"{table.name}.{column}")
        assert missing == ConcurrentStableList()

    async def test_primary_key_is_snowflake(self) -> None:
        """主键 `id` 一律 `SnowflakeId` 且是单列主键。"""
        _import_all_models()
        offenders = ConcurrentStableList[str]()
        for model in _all_base_models():
            table = model.__table__
            id_column = table.c.id
            if not isinstance(id_column.type, SnowflakeId) or not id_column.primary_key:
                offenders.add(table.name)
            if len(table.primary_key.columns) != 1:
                offenders.add(f"{table.name}:复合主键")
        assert offenders == ConcurrentStableList()


class TestSnowflakeColumns(UnitCase):
    """雪花 ID 列口径：以 `_id` 结尾的列不得用裸整型。"""

    async def test_id_columns_never_use_plain_integers(self) -> None:
        """`id` / `*_id` 列要么 `SnowflakeId`，要么字符串业务标识——绝不落整型族。"""
        _import_all_models()
        offenders = ConcurrentStableList[str]()
        for model in _all_base_models():
            table = model.__table__
            for column in table.columns:
                if column.name != "id" and not column.name.endswith("_id"):
                    continue
                type_name = type(column.type).__name__
                if isinstance(column.type, SnowflakeId):
                    continue
                if type_name in _INTEGER_FAMILY:
                    offenders.add(f"{table.name}.{column.name}:{type_name}")
        assert offenders == ConcurrentStableList()

    async def test_string_id_columns_are_varchar(self) -> None:
        """字符串型 `*_id` 列必须是 `String`（外部标识），不能是 `Text` 无长度或 `JSON`。"""
        _import_all_models()
        offenders = ConcurrentStableList[str]()
        for model in _all_base_models():
            table = model.__table__
            for column in table.columns:
                if column.name != "id" and not column.name.endswith("_id"):
                    continue
                if isinstance(column.type, SnowflakeId):
                    continue
                if type(column.type).__name__ != "String":
                    offenders.add(f"{table.name}.{column.name}:{type(column.type).__name__}")
        assert offenders == ConcurrentStableList()


class TestStableJsonColumns(UnitCase):
    """多值列：一律 `StableJson`（写入内置容器、读回插入序集合类）。"""

    async def test_json_columns_use_stable_json(self) -> None:
        """没有任何裸 `JSON` 列（含 payload / config / layout 等）。"""
        _import_all_models()
        offenders = ConcurrentStableList[str]()
        for table in Base.metadata.tables.values():
            for column in table.columns:
                if type(column.type).__name__ == "JSON" and not isinstance(column.type, StableJson):
                    offenders.add(f"{table.name}.{column.name}")
        assert offenders == ConcurrentStableList()


class TestNamingConventions(UnitCase):
    """约束与索引命名前缀。"""

    async def test_constraint_and_index_prefixes(self) -> None:
        """唯一约束 / 主键 / 检查约束与索引都带规范前缀。"""
        _import_all_models()
        offenders = ConcurrentStableList[str]()
        for table in Base.metadata.tables.values():
            for constraint in table.constraints:
                name = constraint.name or ""
                if name and not name.startswith(("uq_", "pk_", "ck_")):
                    offenders.add(f"{table.name}:约束:{name}")
            for index in table.indexes:
                name = index.name or ""
                if name and not name.startswith("idx_"):
                    offenders.add(f"{table.name}:索引:{name}")
        assert offenders == ConcurrentStableList()


class TestArchiveTableException(UnitCase):
    """归档记录表的例外口径：不继承 `BaseModel`（无审计与软删列）。"""

    async def test_archive_record_is_not_base_model(self) -> None:
        """归档表只有归档载荷与来源定位列，不带审计 / 版本 / 软删。"""
        _import_all_models()
        from bms_core.models.platform.archive import SysArchiveRecord

        assert not issubclass(SysArchiveRecord, BaseModel)
        columns = ConcurrentStableSet(SysArchiveRecord.__table__.c.keys())
        assert columns == ConcurrentStableSet(
            {
                "id",
                "tenant_id",
                "source_table",
                "source_id",
                "source_month",
                "source_datasource",
                "policy_id",
                "batch_id",
                "payload",
                "archived_at",
            }
        )
        # 归档表不在业务模型清单里，但确实登记进同一份元数据
        assert SysArchiveRecord.__table__.name in Base.metadata.tables
        assert cast("Any", SysArchiveRecord).__tablename__ == "sys_archive_record"

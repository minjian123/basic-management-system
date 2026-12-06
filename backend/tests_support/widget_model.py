"""测试专用 ORM 模型（ORM 基类用例用）。

为什么单列：`Widget` 只存在于测试库，不进生产模型元数据；表由**初始化阶段**建好
（`tests_support.shared_db.prepare_platform` 调用本模块的 `ensure_widget_table`），
用例不再自己建库 / 建表。
"""

from __future__ import annotations

from typing import cast

from sqlalchemy import MetaData, String, Table, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from bms_core.db.bootstrap import apply_metadata_schema
from bms_core.models.base import BaseModel


class Widget(BaseModel):
    """测试模型：带 `(name, deleted_at)` 复合唯一，用于验证基类软删与乐观锁。"""

    __tablename__ = "widget"
    __table_args__ = (UniqueConstraint("name", "deleted_at", name="uq_widget_name_deleted_at"),)

    name: Mapped[str] = mapped_column(String(16))


def ensure_widget_table(url: str) -> None:
    """在给定库建 `widget` 表（幂等；同步，供初始化阶段调用）。

    **方言无关**：经 `bms_core.db.bootstrap.apply_metadata_schema` 的异步 / 同步分流建表。
    原先只把 `+aiosqlite` 剥掉再用同步 `create_engine`，于是 `mysql+aiomysql` 仍是异步方言
    （建连即 `MissingGreenlet`），达梦则根本没有异步驱动（CI #1946 实测三档皆红）。

    Args:
        url: 数据库连接串（可为异步驱动串，也可为达梦同步驱动串）。
    """
    metadata = MetaData()
    cast("Table", Widget.__table__).to_metadata(metadata)  # pyright: ignore[reportAttributeAccessIssue]
    apply_metadata_schema(url, metadata, target="test_widget")

"""初始化项应用台账模型（16-3）：一行 = 某个初始化项在**本库**的应用状态。

与声明表 `sys_seed`（平台库、登记声明）分工：本表只记「已应用版本 / 内容指纹 / 最近一次统计 /
执行形态」，不存声明内容、不存逐行业务数据。

口径：

- **每库一份**：平台库与各租户库同构（随 `platform:platform` / `platform:tenant` 链幂等建表），
  离线脚本只保证单库原子，台账与数据同库才能自洽；归档库不建（无种子写入）；
- **归属登记**：`bms_core/services/table_registry.py::TABLE_OWNERSHIP` 登记为基础设施表
  （`owner=*`、`datasource=both`、`domain` 空）；
- **写入归属**：种子执行器与 SQL 脚本在同一分支事务内写；业务代码不写；
- **软删除**：种子退役时台账行软删（本轮只留语义，触发点归后续任务）；重新应用新建行，
  保留软删历史（唯一键 `(name, deleted_at)` 允许）。

表结构以《数据库设计》数据表文件 `sys_seed_ledger.md` 为唯一事实源。
"""

from datetime import datetime

from sqlalchemy import CHAR, DateTime, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from bms_core.models.base import BaseModel

__all__ = ["SysSeedLedger"]


class SysSeedLedger(BaseModel):
    """初始化项应用台账（`sys_seed_ledger`）：每个目标库一份。"""

    __tablename__ = "sys_seed_ledger"
    __table_args__ = (UniqueConstraint("name", "deleted_at", name="uq_sys_seed_ledger_name_deleted_at"),)

    name: Mapped[str] = mapped_column(String(64), comment="种子名（与声明 sys_seed.name 同键）")
    db_key: Mapped[str] = mapped_column(String(64), comment="落库时展开后的目标库键（审计与对账用）")
    declared_version: Mapped[int] = mapped_column(Integer, default=1, comment="已应用的声明版本")
    content_hash: Mapped[str] = mapped_column(
        CHAR(64), index=True, comment="已应用内容的 SHA-256 指纹（声明要素 + 目标行值）"
    )
    applied_at: Mapped[datetime] = mapped_column(DateTime, comment="最近一次应用时间（UTC）")
    source: Mapped[str] = mapped_column(String(8), default="engine", comment="执行形态（engine/script）")
    inserted_count: Mapped[int] = mapped_column(Integer, default=0, comment="最近一次新建行数")
    updated_count: Mapped[int] = mapped_column(Integer, default=0, comment="最近一次更新行数")
    skipped_count: Mapped[int] = mapped_column(Integer, default=0, comment="最近一次跳过行数")
    retired_count: Mapped[int] = mapped_column(Integer, default=0, comment="最近一次清退行数")

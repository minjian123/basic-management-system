"""菜单元数据种子（16-1 第四批迁数据文件）：数据在 `deploy/initdata/platform/platform/seed-menu.toml`。

**为什么不再是代码常量**：业务码 / 动作码 / 权限码 / 菜单 / 表单 / 按钮 / 字段是清单类数据，客户与实施会改
（改名、调排序、加字段），写成常量就逼着改代码重发版（需求 16 R1 / R2）。迁移后本模块只保留：

1. **数据文件读取助手**：`load_package()` 与测试取码中文名（`business_seeds()` / `action_seeds()`）；
2. **期望行构造**（`expected_rows()`）：纯函数，供冲突预检接线；
3. **单步执行**（`seed(url)`）：自建引擎并提交，供 `ops.seed_menu` 排障用；编排路径走通用执行器
   （`bms_core.seed.executor:run_data_seed`），不经过本模块。

**父子口径**：菜单父子在数据文件里按「父菜单 path」的 `$ref` 声明（不再用位置索引——历史索引在 `/platform`
前插入 3 个 `/sys` 子项后未维护，曾使 8 条菜单父级错位）。

**帮助锚点**：迁移前本模块顺带装载平台锚点声明表（`MENU_HELP_KEYS` 等，当前全为空集）；迁移后暂无落点，
零行为差异，去向登记在阶段计划「偏差与遗留」（平台锚点需求落地时随 16-7 通道补齐）。
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.seed.datafile import DataPackage, DataRef, data_seed_path, load_data_file
from bms_core.seed.executor import run_data_package
from bms_core.tenant.seed.contract import ExpectedRow

__all__ = [
    "DATA_FILE",
    "action_seeds",
    "business_seeds",
    "expected_rows",
    "load_package",
    "seed",
]

DATA_FILE = "platform/platform/seed-menu.toml"
"""数据文件相对路径（相对 `deploy/initdata/`）。"""

POLICY = "insert_only"
"""幂等口径：已存在即跳过，不覆盖客户对菜单 / 按钮 / 字段的调整。"""

ZH = "zh-CN"
EN = "en-US"


def load_package() -> DataPackage:
    """读取并解析菜单数据文件。

    Returns:
        DataPackage: 解析结果（行序即执行序：父行先于子行）。

    Raises:
        DataFileError: 文件缺失或结构非法。
    """
    return load_data_file(data_seed_path(DATA_FILE))


def _names(table: str, i18n_table: str) -> ConcurrentStableList[tuple[str, str, str]]:
    """从数据文件取「编码 → 中文名 / 英文名」（编码顺序保持文件声明序）。

    Args:
        table: 主表名（`sys_business` / `sys_action`）。
        i18n_table: 文案附表名。

    Returns:
        ConcurrentStableList[tuple[str, str, str]]: （编码，中文名，英文名）。

    Raises:
        ValueError: 文案附表的归属引用不是 `$ref`（数据文件结构被改坏）。
    """
    package = load_package()
    texts: ConcurrentStableDict[tuple[str, str], str] = ConcurrentStableDict()
    order: ConcurrentStableList[str] = ConcurrentStableList()
    for row in package.rows:
        if row.table == table:
            order.add(str(row.key["code"]))
        elif row.table == i18n_table:
            mid = row.key.get("mid")
            if not isinstance(mid, DataRef):
                raise ValueError(f"数据文件文案附表 {i18n_table} 的 mid 须为 $ref")
            texts.set((str(mid.key["code"]), str(row.key.get("locale") or "")), str(row.values.get("name") or ""))
    return ConcurrentStableList((code, texts.get((code, ZH), ""), texts.get((code, EN), "")) for code in order)


def business_seeds() -> ConcurrentStableList[tuple[str, str, str]]:
    """业务码种子（编码 / 中文名 / 英文名；数据文件是唯一来源）。

    Returns:
        ConcurrentStableList[tuple[str, str, str]]: 业务码清单。
    """
    return _names("sys_business", "sys_business_i18n")


def action_seeds() -> ConcurrentStableList[tuple[str, str, str]]:
    """动作码字典种子（全局动词维度；数据文件是唯一来源）。

    Returns:
        ConcurrentStableList[tuple[str, str, str]]: 动作码清单。
    """
    return _names("sys_action", "sys_action_i18n")


def expected_rows() -> ConcurrentStableList[ExpectedRow]:
    """业务码 / 动作码 / 菜单的期望行（冲突预检用；纯函数，只读数据文件）。

    只覆盖**有稳定自然键**的三类：`sys_business`（按 `code`）、`sys_action`（按 `code`）、
    `sys_menu`（按 `path`）；权限码 / 表单 / 按钮 / 字段的组合键依赖运行期主键，不在此比对。

    Returns:
        ConcurrentStableList[ExpectedRow]: 期望行（业务码 + 动作码 + 菜单）。
    """
    rows: ConcurrentStableList[ExpectedRow] = ConcurrentStableList()
    for code, zh, _en in business_seeds():
        rows.add(
            ExpectedRow(
                table="sys_business",
                key=ConcurrentStableFrozenDict({"code": code}),
                values=ConcurrentStableFrozenDict({"name": zh}),
            )
        )
    for code, zh, _en in action_seeds():
        rows.add(
            ExpectedRow(
                table="sys_action",
                key=ConcurrentStableFrozenDict({"code": code}),
                values=ConcurrentStableFrozenDict({"name": zh}),
            )
        )
    for row in load_package().rows:
        if row.table != "sys_menu":
            continue
        rows.add(
            ExpectedRow(
                table="sys_menu",
                key=ConcurrentStableFrozenDict({"path": str(row.key["path"])}),
                values=ConcurrentStableFrozenDict({"name": str(row.values.get("name") or "")}),
            )
        )
    return rows


async def seed(url: str) -> int:
    """单步写入菜单元数据种子（自建引擎并自行提交；排障用）。

    **前提（2026-12-14 明确）**：目标库须已建表——结构归初始化通道（`ops.init_schema` /
    启动期建表），本函数只写数据。数据包首行即 `sys_business` 且后续行按 `$ref` 回查该表，
    空库直接执行会报 `no such table`（CI 的 `help-coverage` 作业已按此序先建表）。

    Args:
        url: 平台库连接串（须已存在表结构）。

    Returns:
        int: 数据文件行数（幂等：已存在的行只跳过，不改写）。
    """
    package = load_package()
    engine = create_async_engine(url)
    factory: async_sessionmaker[AsyncSession] = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with factory() as session:
            await run_data_package(session, data_file=DATA_FILE, policy=POLICY)
            await session.commit()
    finally:
        await engine.dispose()
    return len(package.rows)

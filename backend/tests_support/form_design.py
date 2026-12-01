"""表单定制域造数助手（只造数、不建表、不自建会话）。

隔离口径（《测试规范》§4 / `tests_support/README.md` R2）：

- **不建表、不建库、不删库、不改结构**：布局 / 属性 / 自建字段四表在租户库、元数据三表在平台库，
  结构由初始化通道建好；本模块既不 `create_all` 也不开自己的引擎——**会话一律由调用方传入**；
- **只写自己的行**：`form_code`、字段键、列名均由用例命名空间派生；平台库的种子业务码（如 `role`）
  经 `cases.py` 的 `create_business()` 复用首行，不删不改他人行；
- **写入即提交**：服务侧另开事务读取，未提交的行它看不到（第 67 批实测踩坑）。

**两类 `form_code` 的分工**（第 70 批实测约束，勿混用）：

- 布局 / 属性 / 生效解析 / 动态校验**不需要物理表名**，用命名空间派生码（`PlatformDbCase.slug()`）
  即可完全隔离，`(form_code, scope, role_id)` 复合唯一天然不冲突；
- 自建字段**新建**要求 `snapshot.table_name` 可解析，而该值来自装配态 `app.state.form_registry`
  （`FORM_CATALOG`）；用例不得改 app 状态，故只能取真实登记码——见 `CATALOG_FORM_CODE`。
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import cast

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableList,
)
from bms_core.db.session import DbSession
from bms_core.formdesign.identifier import derive_column_name
from bms_core.models.platform.form_design import (
    DDL_STATUS_ACTIVE,
    NO_ROLE_ID,
    SCOPE_TENANT,
    SysFieldExt,
    SysFieldExtI18n,
    SysFormFieldAttr,
    SysFormLayout,
)

__all__ = [
    "CATALOG_FORM_CODE",
    "CATALOG_FORM_TABLE",
    "seed_ext_field",
    "seed_ext_field_i18n",
    "seed_form_field_attr",
    "seed_form_layout",
]

CATALOG_FORM_CODE = "role"
"""真实登记码（`FORM_CATALOG` 的 `form_key` → `sys_role`）。

只有「自建字段新建」这条路径需要它：`table_name` 由装配态清单解析，命名空间派生码解析不到。
字段键仍由命名空间派生（`sys_field_ext` 的唯一约束是 `(form_code, field_key)`），故并行安全。
"""

CATALOG_FORM_TABLE = "sys_role"
"""与 `CATALOG_FORM_CODE` 对应的物理表名（仅供造数断言用，不参与写入）。"""

_EMPTY_LAYOUT: ConcurrentStableFrozenDict[str, object] = ConcurrentStableFrozenDict({})
"""空布局配置（方法默认值用模块常量，避免签名里调构造触发 B008）。"""

_EMPTY_ATTRS: ConcurrentStableFrozenDict[str, object] = ConcurrentStableFrozenDict({})
"""空字段属性（同上）。"""

_DEFAULT_EXT_NAMES: ConcurrentStableFrozenDict[str, str] = ConcurrentStableFrozenDict({"zh-CN": "自建字段"})
"""缺省自建字段多语言文案（同上）。"""


def _plain(value: object) -> object:
    """把基座并发集合递归转内置容器（`json.dumps` 只接受内置容器）。

    Args:
        value: 任意值（并发集合 / 标量 / 容器）。

    Returns:
        object: 可 JSON 序列化的等价结构。
    """
    if value is None or isinstance(value, str | int | float | bool):
        return value
    entries = getattr(value, "items", None)
    if callable(entries):
        pairs = cast("Mapping[object, object]", value).items()
        return {str(key): _plain(item) for key, item in pairs}
    if isinstance(value, Iterable):
        return [_plain(item) for item in cast("Iterable[object]", value)]
    return value


def json_text(payload: object) -> str:
    """把配置字典序列化为库内文本形态（UTF-8 直出，不转义中文）。

    Args:
        payload: 配置（字典 / 并发集合 / 已序列化字符串）。

    Returns:
        str: JSON 文本；传入字符串时原样返回（调用方已序列化）。
    """
    if isinstance(payload, str):
        return payload
    return json.dumps(_plain(payload), ensure_ascii=False)


async def seed_form_layout(
    session: DbSession,
    *,
    form_code: str,
    scope: str = SCOPE_TENANT,
    role_id: int = NO_ROLE_ID,
    layout_config: object = _EMPTY_LAYOUT,
    status: str = "enabled",
) -> SysFormLayout:
    """造一条层级布局并提交（租户库 `sys_form_layout`）。

    Args:
        session: 租户库会话。
        form_code: 表单标识（业务码；布局类用例用命名空间派生码）。
        scope: 层级（`platform` / `tenant` / `role`）。
        role_id: 角色主键（非角色层级传 0）。
        layout_config: 布局配置（字典或已序列化 JSON 文本）。
        status: 状态（`enabled` / `disabled`）。

    Returns:
        SysFormLayout: 已落库的布局行。
    """
    row = SysFormLayout(
        form_code=form_code,
        scope=scope,
        role_id=role_id,
        layout_config=json_text(layout_config),
        status=status,
    )
    session.add(row)
    await session.commit()
    return row


async def seed_form_field_attr(
    session: DbSession,
    *,
    form_code: str,
    field_key: str,
    scope: str = SCOPE_TENANT,
    role_id: int = NO_ROLE_ID,
    attrs: object = _EMPTY_ATTRS,
) -> SysFormFieldAttr:
    """造一条层级字段属性并提交（租户库 `sys_form_field_attr`）。

    Args:
        session: 租户库会话。
        form_code: 表单标识（业务码）。
        field_key: 字段键（引用平台字段或自建字段）。
        scope: 层级（`platform` / `tenant` / `role`）。
        role_id: 角色主键（非角色层级传 0）。
        attrs: 字段属性（字典或已序列化 JSON 文本）。

    Returns:
        SysFormFieldAttr: 已落库的属性行。
    """
    row = SysFormFieldAttr(
        form_code=form_code,
        scope=scope,
        role_id=role_id,
        field_key=field_key,
        attrs=json_text(attrs),
    )
    session.add(row)
    await session.commit()
    return row


async def seed_ext_field(
    session: DbSession,
    *,
    form_code: str,
    field_key: str,
    name: str | None = None,
    field_type: str = "text",
    option_set_key: str | None = None,
    column_name: str | None = None,
    table_name: str = CATALOG_FORM_TABLE,
    ddl_status: str = DDL_STATUS_ACTIVE,
    sort: int = 0,
    status: str = "enabled",
) -> SysFieldExt:
    """造一条自建字段并提交（租户库 `sys_field_ext`）。

    **只写元数据、绝不执行 DDL**：`ext_*` 物理列是否存在与断言无关（本域读面只认本表行）。

    Args:
        session: 租户库会话。
        form_code: 表单标识（业务码）。
        field_key: 字段键（须符合 `^[a-z][a-z0-9_]*$`，用例侧用 `slug()` 派生）。
        name: 字段名（缺省取字段键）。
        field_type: 字段类型（自建字段白名单）。
        option_set_key: 选项集标识（仅枚举类型）。
        column_name: 物理列名（缺省按字段键派生，与生产派生规则同源）。
        table_name: 目标物理表名。
        ddl_status: 建列生命周期（`pending` / `active` / `failed`）。
        sort: 同表单内排序。
        status: 状态（`enabled` / `disabled`）。

    Returns:
        SysFieldExt: 已落库的自建字段行。
    """
    row = SysFieldExt(
        form_code=form_code,
        field_key=field_key,
        name=name or field_key,
        type=field_type,
        option_set_key=option_set_key,
        column_name=column_name or derive_column_name(field_key),
        table_name=table_name,
        ddl_status=ddl_status,
        sort=sort,
        status=status,
    )
    session.add(row)
    await session.commit()
    return row


async def seed_ext_field_i18n(
    session: DbSession,
    *,
    field_id: int,
    names: ConcurrentStableFrozenDict[str, str] = _DEFAULT_EXT_NAMES,
) -> ConcurrentStableList[SysFieldExtI18n]:
    """造自建字段名的多语言行并提交（租户库 `sys_field_ext_i18n`）。

    Args:
        session: 租户库会话。
        field_id: 自建字段主键（落 `mid`）。
        names: 语言 → 文案（缺省一条中文）。

    Returns:
        ConcurrentStableList[SysFieldExtI18n]: 已落库的多语言行（插入序）。
    """
    rows: ConcurrentStableList[SysFieldExtI18n] = ConcurrentStableList()
    for locale, name in names.items():
        row = SysFieldExtI18n(mid=field_id, locale=locale, name=name)
        session.add(row)
        rows.add(row)
    await session.commit()
    return rows


def layout_section(field_keys: ConcurrentStableList[str], *, key: str = "main") -> ConcurrentStableDict[str, object]:
    """按字段键生成一份最小可解析布局配置（main 一个分区、顺序排列）。

    Args:
        field_keys: 分区内字段键（引用形态 `{"key": ...}`）。
        key: 分区键。

    Returns:
        ConcurrentStableDict[str, object]: `layout_config` 结构。
    """
    fields: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList(
        ConcurrentStableDict({"key": field_key}) for field_key in field_keys
    )
    sections: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList(
        (
            ConcurrentStableDict(
                {
                    "key": key,
                    "title": "基本信息",
                    "columns": 2,
                    "fields": fields,
                    "groups": ConcurrentStableList(),
                }
            ),
        )
    )
    return ConcurrentStableDict({"main": ConcurrentStableDict({"sections": sections})})

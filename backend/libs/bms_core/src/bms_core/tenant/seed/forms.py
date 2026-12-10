"""产品声明表单落地种子（07B `02_08`）：把产品声明的业务码 / 表单 / 字段写进平台自有字典表。

**为什么在平台执行**：`sys_business` / `sys_form` / `sys_field` 归**平台库**，按「写哪个库由哪个
单元执行」的口径（执行器契约，架构 38 §7.1），这类数据只能由平台进程写；产品只负责**声明**
（自持清单 `[[product_forms]]`，经注册通道落库为第十一类声明），平台按声明落地，平台代码里
不出现任何产品字面量（红线三）。

**与 `seed-product-codes` 的分工**：那个种子落业务码 + 权限码（`[[collaborations]] kind = "codes"`）；
本种子落业务码 + 表单 + 字段（`[[product_forms]]`）。两者都以业务码为自然键、都可幂等共存，
但**同一业务码在两处声明且显示名不同**时会各自报异值错误（不静默择一）。

**幂等与冲突**：业务码按 `code`、表单按 `business_id`、字段按 `(mid, field_key)` 判存——同值跳过
（幂等）、异值抛 `ParamError`（不覆盖，报差异）；冲突由编排器事务前的预检提前列出，事务内再兜底。
"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableList,
)
from bms_core.core.exceptions import ParamError
from bms_core.models.platform.menu_form import SysField, SysForm
from bms_core.models.platform.permission_meta import SysBusiness
from bms_core.services.module_registry import ProductFormRecord, product_forms_view
from bms_core.tenant.seed.contract import ExpectedRow

__all__ = ["expected_rows", "seed_product_forms_entry"]

_STATUS_ENABLED = "enabled"
"""启用状态（与 `seed-menu` / `seed-product-codes` 同值）。"""


def declared_forms() -> ConcurrentStableList[ProductFormRecord]:
    """按注册表 `product_forms` 声明派生待落地的表单清单（**纯函数**，不连库）。

    只取 `status = enabled` 的声明；字段明细随表单整体返回（顺序即声明顺序）。

    Returns:
        ConcurrentStableList[ProductFormRecord]: 表单声明（插入序）。
    """
    return ConcurrentStableList(record for record in product_forms_view() if record.status == _STATUS_ENABLED)


def expected_rows() -> ConcurrentStableList[ExpectedRow]:
    """产品声明表单的期望行（编排器冲突预检用）。

    **纯函数**：只读注册表视图，不连库、不写库。`sys_form` / `sys_field` 依赖自增主键，
    不列入期望行，靠唯一约束与入口内全字段比对兜底（与 `codes.py` 同口径）。

    Returns:
        ConcurrentStableList[ExpectedRow]: 期望行（业务码一条一行）。
    """
    rows: ConcurrentStableList[ExpectedRow] = ConcurrentStableList()
    for form in declared_forms():
        rows.add(
            ExpectedRow(
                table="sys_business",
                key=ConcurrentStableFrozenDict({"code": form.code}),
                values=ConcurrentStableFrozenDict({"name": form.name, "form_key": form.form_key}),
            )
        )
    return rows


async def seed_product_forms_entry(session: AsyncSession, args: ConcurrentStableDict[str, object]) -> None:
    """XA 分支入口：把产品声明的业务码 / 表单 / 字段幂等写入平台字典表（**不提交**）。

    Args:
        session: 已绑定 XA 分支连接的会话（写入自动并入分支事务）。
        args: 分支参数（本种子不消费）。

    Raises:
        ParamError: 业务码 / 表单 / 字段已存在且与声明不一致（拒绝覆盖，报差异）。
    """
    del args
    for form in declared_forms():
        business = await _ensure_business(session, form)
        business_id = int(business.id)
        sys_form = await _ensure_form(session, form, business_id=business_id)
        for field in form.fields:
            await _ensure_field(session, form, field_key=field.field_key, form_id=int(sys_form.id))


async def _ensure_business(session: AsyncSession, form: ProductFormRecord) -> SysBusiness:
    """按 `code` 幂等写业务码。

    Args:
        session: XA 分支会话。
        form: 表单声明。

    Returns:
        SysBusiness: 已存在或新建的业务码行。

    Raises:
        ParamError: 已存在且名称 / `form_key` 与声明不一致。
    """
    existing = (
        await session.execute(
            select(SysBusiness).where(SysBusiness.code == form.code, SysBusiness.deleted_at.is_(None))
        )
    ).scalar_one_or_none()
    if existing is None:
        created = SysBusiness(code=form.code, name=form.name, form_key=form.form_key, status=_STATUS_ENABLED)
        session.add(created)
        await session.flush()
        return created
    _ensure_same(
        label=f"业务码 {form.code}",
        values=ConcurrentStableFrozenDict({"name": form.name, "form_key": form.form_key}),
        existing=existing,
    )
    return existing


async def _ensure_form(session: AsyncSession, form: ProductFormRecord, *, business_id: int) -> SysForm:
    """按 `business_id` 幂等写表单。

    Args:
        session: XA 分支会话。
        form: 表单声明。
        business_id: 业务码主键。

    Returns:
        SysForm: 已存在或新建的表单行。

    Raises:
        ParamError: 已存在且组件标识与声明不一致。
    """
    existing = (
        await session.execute(select(SysForm).where(SysForm.business_id == business_id, SysForm.deleted_at.is_(None)))
    ).scalar_one_or_none()
    if existing is None:
        created = SysForm(business_id=business_id, component=form.component, status=_STATUS_ENABLED)
        session.add(created)
        await session.flush()
        return created
    _ensure_same(
        label=f"表单 business_id={business_id}",
        values=ConcurrentStableFrozenDict({"component": form.component}),
        existing=existing,
    )
    return existing


async def _ensure_field(
    session: AsyncSession,
    form: ProductFormRecord,
    *,
    field_key: str,
    form_id: int,
) -> SysField:
    """按 `(mid, field_key)` 幂等写字段。

    Args:
        session: XA 分支会话。
        form: 表单声明（取字段要素）。
        field_key: 字段键。
        form_id: 表单主键（写入明细归属列 `mid`）。

    Returns:
        SysField: 已存在或新建的字段行。

    Raises:
        ParamError: 已存在且字段名 / 类型 / 排序与声明不一致。
    """
    field = next(item for item in form.fields if item.field_key == field_key)
    existing = (
        await session.execute(
            select(SysField).where(
                SysField.mid == form_id,
                SysField.field_key == field_key,
                SysField.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if existing is None:
        created = SysField(
            mid=form_id,
            field_key=field_key,
            name=field.name,
            type=field.type,
            sort=field.sort,
            status=_STATUS_ENABLED,
        )
        session.add(created)
        await session.flush()
        return created
    _ensure_same(
        label=f"表单 {form.code} 字段 {field_key}",
        values=ConcurrentStableFrozenDict({"name": field.name, "type": field.type, "sort": field.sort}),
        existing=existing,
    )
    return existing


def _ensure_same(*, label: str, values: ConcurrentStableFrozenDict[str, object], existing: object) -> None:
    """比对已存在行与声明值（同值通过、异值抛 `ParamError`）。

    Args:
        label: 错误定位文本（业务码 / 表单 / 字段）。
        values: 声明值（列名 → 期望值）。
        existing: 已存在的 ORM 行。

    Raises:
        ParamError: 任一列值与期望值不同。
    """
    diffs = [
        f"{column}：现有 {getattr(existing, column, None)!r} / 期望 {expected!r}"
        for column, expected in values.items()
        if getattr(existing, column, None) != expected
    ]
    if diffs:
        raise ParamError(f"{label} 已存在且与声明不一致（{'；'.join(diffs)}）")

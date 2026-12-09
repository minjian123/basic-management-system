"""产品声明码落地种子（07B `02_07`）：把产品声明的业务码 / 权限码写进平台自有字典表。

**为什么在平台执行**：`sys_business` / `sys_permission` / `sys_action` 归**平台库**，按「写哪个库
由哪个单元执行」的口径（执行器契约，架构 38 §7.1），这类数据只能由平台进程写；产品只负责
**声明**（自持清单 `[[collaborations]] kind = "codes"` 的 `permission_codes`），平台按声明落地，
平台代码里不出现任何产品字面量（红线三）。

**与 `seed-menu` 的分工**：`seed-menu` 落平台自身的业务码 / 动作码 / 权限码 / 菜单 / 表单；
本种子只补**产品声明**那部分，动作码复用 `seed-menu` 已落的行（故声明顺序 `after = ["seed-menu"]`）。

**幂等与冲突**：业务码按 `code` 判存——同值跳过（幂等）、异值抛 `ParamError`（不覆盖，报差异）；
权限码按 `(business_id, action_id)` 判存。冲突由编排器事务前的预检提前列出，事务内再兜底。
"""

from dataclasses import dataclass
from dataclasses import field as dataclass_field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.exceptions import ParamError
from bms_core.core.objects import BaseValueObject
from bms_core.models.platform.permission_meta import SysAction, SysBusiness, SysPermission
from bms_core.services.module_registry import (
    CollaborationKind,
    CollaborationStatus,
    collaboration_catalog_view,
    product_catalog_view,
)
from bms_core.tenant.seed.contract import ExpectedRow

__all__ = ["CodeBusiness", "code_businesses", "expected_rows", "seed_product_codes_entry"]

CODE_SEPARATOR = ":"
"""权限码里的业务码分隔符（`{业务码}:{动作码}`）。"""

_STATUS_ENABLED = "enabled"
"""新建行的状态（与 `seed-menu` 同值）。"""


@dataclass(frozen=True)
class CodeBusiness(BaseValueObject):
    """一个待落地的业务码及其权限码动作（声明派生结果，非增量状态）。"""

    code: str
    """业务码（`sys_business.code`）。"""

    name: str
    """业务码显示名（取声明方产品档案名；档案缺失回退产品键）。"""

    actions: ConcurrentStableFrozenList[str] = dataclass_field(default_factory=lambda: ConcurrentStableFrozenList())
    """该业务码下声明的动作码（`sys_action.code`；去重、插入序）。"""


def _split_code(code: str) -> tuple[str, str]:
    """把权限码拆成（业务码, 动作码）。

    Args:
        code: 权限码（形如「业务码:动作码」）。

    Returns:
        tuple[str, str]: （业务码, 动作码）。

    Raises:
        ParamError: 形态非法（缺分隔符 / 任一段为空）。
    """
    business, separator, action = code.partition(CODE_SEPARATOR)
    if not separator or not business or not action:
        raise ParamError(f"权限码形态非法：{code!r}（须为「业务码:动作码」）")
    return business, action


def code_businesses() -> ConcurrentStableList[CodeBusiness]:
    """按注册表 `kind = codes` 声明派生待落地的业务码清单（**纯函数**，不连库）。

    Returns:
        ConcurrentStableList[CodeBusiness]: 业务码 → （显示名, 动作码集合），插入序。

    Raises:
        ParamError: 同一业务码被两个产品以不同显示名声明（目录拒绝静默择一）。
    """
    names: ConcurrentStableDict[str, str] = ConcurrentStableDict(
        (record.product_key, record.name) for record in product_catalog_view() if record.product_key
    )
    actions: ConcurrentStableDict[str, ConcurrentStableList[str]] = ConcurrentStableDict()
    order: ConcurrentStableList[str] = ConcurrentStableList()
    display: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    for record in collaboration_catalog_view():
        if record.kind != CollaborationKind.CODES or record.status != CollaborationStatus.ENABLED:
            continue
        product_key = record.product_key or ""
        name = names.get(product_key) or product_key
        for code in record.permission_codes:
            business, action = _split_code(code)
            existing_name = display.get(business)
            if existing_name is not None and existing_name != name:
                raise ParamError(
                    f"业务码 {business} 被两个产品以不同显示名声明（{existing_name!r} / {name!r}）：目录拒绝择一"
                )
            if business not in actions:
                actions.set(business, ConcurrentStableList())
                order.add(business)
            display.set(business, name)
            bucket = actions.get(business)
            if bucket is not None and action not in bucket:
                bucket.add(action)
    result: ConcurrentStableList[CodeBusiness] = ConcurrentStableList()
    for business in order:
        result.add(
            CodeBusiness(
                code=business,
                name=display.get(business) or business,
                actions=ConcurrentStableFrozenList(actions.get(business) or ConcurrentStableList()),
            )
        )
    return result


def expected_rows() -> ConcurrentStableList[ExpectedRow]:
    """产品声明业务码的期望行（编排器冲突预检用）。

    **纯函数**：只读注册表视图，不连库、不写库。权限码依赖自增主键，不列入期望行，
    靠 `(business_id, action_id)` 唯一约束与入口内判存兜底。

    Returns:
        ConcurrentStableList[ExpectedRow]: 期望行（业务码一条一行）。
    """
    rows: ConcurrentStableList[ExpectedRow] = ConcurrentStableList()
    for business in code_businesses():
        rows.add(
            ExpectedRow(
                table="sys_business",
                key=ConcurrentStableFrozenDict({"code": business.code}),
                values=ConcurrentStableFrozenDict({"name": business.name}),
            )
        )
    return rows


async def seed_product_codes_entry(session: AsyncSession, args: ConcurrentStableDict[str, object]) -> None:
    """XA 分支入口：把产品声明的业务码 / 权限码幂等写入平台字典表（**不提交**）。

    Args:
        session: 已绑定 XA 分支连接的会话（写入自动并入分支事务）。
        args: 分支参数（本种子不消费）。

    Raises:
        ParamError: 动作码未登记 / 业务码已存在且名称不同（声明与库内数据不一致）。
    """
    del args
    for business in code_businesses():
        row = (
            await session.execute(
                select(SysBusiness).where(SysBusiness.code == business.code, SysBusiness.deleted_at.is_(None))
            )
        ).scalar_one_or_none()
        if row is None:
            row = SysBusiness(code=business.code, name=business.name, status=_STATUS_ENABLED)
            session.add(row)
            await session.flush()
        elif row.name != business.name:
            raise ParamError(
                f"业务码 {business.code} 已存在且名称不同（现有 {row.name!r} / 声明 {business.name!r}）：拒绝覆盖"
            )
        business_id = int(row.id)
        for action_code in business.actions:
            action = (
                await session.execute(
                    select(SysAction).where(SysAction.code == action_code, SysAction.deleted_at.is_(None))
                )
            ).scalar_one_or_none()
            if action is None:
                # 动作码是**平台全局动词字典**：产品声明了平台菜单里还没出现的通用动词时，
                # 由本种子补建（幂等）——不能依赖同事务内 `seed-menu` 分支的未提交写入
                # （XA 分支之间不可见，实测 2026-12-09：`publish` 在同事务内仍报未登记）。
                action = SysAction(code=action_code, name=action_code, status=_STATUS_ENABLED)
                session.add(action)
                await session.flush()
            exists = (
                await session.execute(
                    select(SysPermission).where(
                        SysPermission.business_id == business_id,
                        SysPermission.action_id == int(action.id),
                        SysPermission.deleted_at.is_(None),
                    )
                )
            ).scalar_one_or_none()
            if exists is None:
                session.add(SysPermission(business_id=business_id, action_id=int(action.id), status=_STATUS_ENABLED))
                await session.flush()

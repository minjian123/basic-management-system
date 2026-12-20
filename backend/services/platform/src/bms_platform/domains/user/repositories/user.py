"""平台服务 repositories 层：用户最小模型仓储（`sys_user`）。"""

from datetime import datetime

from sqlalchemy import ColumnElement, and_, func, or_, select

from bms_core.core.concurrent import ConcurrentStableList, ConcurrentStableSet
from bms_core.models.platform.role import SysUserRole
from bms_core.models.platform.user import SysUser
from bms_core.repositories.base_db_repository import BaseDbRepository
from bms_core.schemas.pagination import BasePageQuery
from bms_core.schemas.sorting import BaseSortQuery


class UserRepository(BaseDbRepository[SysUser]):
    """用户仓储（`sys_user`）：按账号 / 主键取数 + 基类 CRUD（作用域含软删除）。"""

    model = SysUser
    sortable_fields = ConcurrentStableSet({"id", "username"})

    async def flush(self) -> None:
        """落库当前会话变更（服务层在同一事务内直接改 ORM 属性后调用）。"""
        await self._session.flush()

    async def get_by_id(self, user_id: int) -> SysUser | None:
        """按主键查询单条记录（作用域过滤；不存在返回 None）。

        Args:
            user_id: 用户主键。

        Returns:
            SysUser | None: 用户记录；不存在返回 None。
        """
        return await self.get(user_id)

    async def get_by_username(self, username: str) -> SysUser | None:
        """按登录账号查询单条记录（作用域过滤；不存在返回 None）。

        Args:
            username: 登录账号。

        Returns:
            SysUser | None: 用户记录；不存在返回 None。
        """
        statement = self._select().where(self._column("username") == username)
        return (await self._session.execute(statement)).scalar_one_or_none()

    async def list_existing_usernames(self, usernames: ConcurrentStableList[str]) -> ConcurrentStableSet[str]:
        """按账号集合查询已存在的账号（不含软删除；导入预检用）。

        Args:
            usernames: 登录账号集合（空集返回空集合）。

        Returns:
            ConcurrentStableSet[str]: 已存在的账号集合。
        """
        if not usernames:
            return ConcurrentStableSet()
        statement = self._select().where(self._column("username").in_(tuple(usernames)))
        rows = (await self._session.execute(statement)).scalars().all()
        return ConcurrentStableSet(row.username for row in rows)

    async def list_by_ids(self, user_ids: ConcurrentStableList[int]) -> ConcurrentStableList[SysUser]:
        """按主键集合批量取用户（不含软删除）。

        Args:
            user_ids: 用户主键清单。

        Returns:
            ConcurrentStableList[SysUser]: 用户列表（库返回序）。
        """
        if not user_ids:
            return ConcurrentStableList()
        statement = self._select().where(self._column("id").in_(tuple(user_ids)))
        return ConcurrentStableList((await self._session.execute(statement)).scalars().all())

    async def get_by_email(self, email: str) -> SysUser | None:
        """按邮箱查询单条记录（小写不敏感；多命中取最早一条）。

        Args:
            email: 邮箱地址。

        Returns:
            SysUser | None: 用户记录；不存在返回 None。
        """
        statement = (
            self._select()
            .where(func.lower(self._column("email")) == email.lower())
            .order_by(self._column("id").asc())
            .limit(1)
        )
        return (await self._session.execute(statement)).scalars().first()

    async def get_by_phone(self, phone: str) -> SysUser | None:
        """按手机号查询单条记录（精确匹配；多命中取最早一条）。

        Args:
            phone: 手机号。

        Returns:
            SysUser | None: 用户记录；不存在返回 None。
        """
        statement = self._select().where(self._column("phone") == phone).order_by(self._column("id").asc()).limit(1)
        return (await self._session.execute(statement)).scalars().first()

    async def list_filtered(
        self,
        query: BasePageQuery,
        *,
        keyword: str | None = None,
        status: str | None = None,
        ids: ConcurrentStableList[int] | None = None,
        role_id: int | None = None,
    ) -> ConcurrentStableList[SysUser]:
        """按筛选条件分页查询用户（页码分页；排序经白名单）。

        Args:
            query: 页码分页请求（含排序参数）。
            keyword: 关键字（匹配账号 / 姓名 / 邮箱 / 手机号，大小写不敏感）。
            status: 状态（精确）。
            ids: 限定集合（非空时只在该集合内筛选）。
            role_id: 角色主键（非空时仅保留该角色直接分配的用户）。

        Returns:
            ConcurrentStableList[SysUser]: 当前页记录。
        """
        statement = (
            self._apply_sort(self._select(), self._resolve_sort(query))
            .where(*self._filter_conditions(keyword=keyword, status=status, ids=ids, role_id=role_id))
            .limit(query.size)
            .offset((query.page - 1) * query.size)
        )
        return ConcurrentStableList((await self._session.execute(statement)).scalars().all())

    async def count_filtered(
        self,
        *,
        keyword: str | None = None,
        status: str | None = None,
        ids: ConcurrentStableList[int] | None = None,
        role_id: int | None = None,
    ) -> int:
        """按筛选条件统计用户数（与 `list_filtered` 同口径）。

        Args:
            keyword: 关键字（匹配账号 / 姓名）。
            status: 状态（精确）。
            ids: 限定集合（非空时只在该集合内筛选）。
            role_id: 角色主键（非空时仅保留该角色直接分配的用户）。

        Returns:
            int: 记录条数。
        """
        statement = (
            select(func.count())
            .select_from(self.model)
            .where(
                *self._scope_where(),
                *self._filter_conditions(keyword=keyword, status=status, ids=ids, role_id=role_id),
            )
        )
        return int((await self._session.execute(statement)).scalar_one())

    async def list_export_chunk(
        self,
        *,
        keyword: str | None = None,
        status: str | None = None,
        ids: ConcurrentStableList[int] | None = None,
        role_id: int | None = None,
        order_by: str | None = None,
        order: str = "asc",
        offset: int = 0,
        limit: int = 500,
    ) -> ConcurrentStableList[SysUser]:
        """导出取数分批查询（与列表同过滤 / 同排序，不受页码深度限制）。

        与 `list_filtered` 共用 `_filter_conditions` / `_apply_sort` / `_scope_where`，仅把页码换成显式
        offset：导出需要一次拉取远超 `[pagination].max_page` 的数据，走页码会撞参数上限。末尾追加主键
        升序作为稳定次序，避免多列排序（非唯一）时翻页重复或漏行。

        Args:
            keyword: 关键字（匹配账号 / 姓名 / 邮箱 / 手机号）。
            status: 状态（精确）。
            ids: 限定集合（非空时只在该集合内筛选）。
            role_id: 角色主键（非空时仅保留该角色直接分配的用户）。
            order_by: 排序字段（白名单外忽略）。
            order: 排序方向（asc / desc）。
            offset: 起始偏移（自 0 起）。
            limit: 本批上限。

        Returns:
            ConcurrentStableList[SysUser]: 本批记录。
        """
        sort_query = BaseSortQuery(
            order_by=order_by,
            order=None if order_by is None else ConcurrentStableList((order,)),
        )
        statement = (
            self._apply_sort(self._select(), self._resolve_sort(sort_query))
            .where(*self._filter_conditions(keyword=keyword, status=status, ids=ids, role_id=role_id))
            .order_by(self._column("id").asc())
            .offset(offset)
            .limit(limit)
        )
        return ConcurrentStableList((await self._session.execute(statement)).scalars().all())

    def _filter_conditions(
        self,
        *,
        keyword: str | None,
        status: str | None,
        ids: ConcurrentStableList[int] | None = None,
        role_id: int | None = None,
    ) -> ConcurrentStableList[ColumnElement[bool]]:
        """组装列表 / 统计筛选条件。

        Args:
            keyword: 关键字（账号 / 姓名 / 邮箱 / 手机号模糊，大小写不敏感）。
            status: 状态（精确）。
            ids: 限定集合（非空时只在该集合内筛选；空 / None 不限定）。
            role_id: 角色主键（非空时仅保留该角色直接分配的用户）。

        Returns:
            ConcurrentStableList[ColumnElement[bool]]: SQL 条件列表。
        """
        conditions: ConcurrentStableList[ColumnElement[bool]] = ConcurrentStableList()
        if keyword:
            pattern = f"%{keyword.lower()}%"
            conditions.add(
                or_(
                    func.lower(self._column("username")).like(pattern),
                    func.lower(self._column("name")).like(pattern),
                    func.lower(self._column("email")).like(pattern),
                    func.lower(self._column("phone")).like(pattern),
                )
            )
        if status is not None:
            conditions.add(self._column("status") == status)
        if ids:
            conditions.add(self._column("id").in_(tuple(ids)))
        if role_id is not None:
            role_users = select(SysUserRole.user_id).where(
                SysUserRole.role_id == role_id,
                SysUserRole.deleted_at.is_(None),
            )
            conditions.add(self._column("id").in_(role_users))
        return conditions

    async def list_inactive(
        self,
        threshold: datetime,
        *,
        now: datetime,
        user_ids: ConcurrentStableList[int] | None = None,
    ) -> ConcurrentStableList[SysUser]:
        """列出不活跃待锁定候选：启用、未锁定、最近登录（或建号）早于阈值。

        - 未软删除、`status = enabled`、`locked_until` 为 NULL 或已到期；
        - `last_login_at` 非空且早于阈值，或 `last_login_at` 为空（从未登录）且 `created_at` 早于阈值。

        Args:
            threshold: 不活跃阈值时间（UTC naive）。
            now: 当前时间（UTC naive；判定锁定是否仍生效）。
            user_ids: 限定扫描范围的用户主键（None 为全量；分批扫描时按片传入）。

        Returns:
            ConcurrentStableList[SysUser]: 候选用户列表。
        """
        never_logged_in = and_(
            self._column("last_login_at").is_(None),
            self._column("created_at") < threshold,
        )
        stale_login = and_(
            self._column("last_login_at").is_not(None),
            self._column("last_login_at") < threshold,
        )
        conditions = [
            self._column("deleted_at").is_(None),
            self._column("status") == "enabled",
            or_(self._column("locked_until").is_(None), self._column("locked_until") <= now),
            or_(never_logged_in, stale_login),
        ]
        if user_ids:
            conditions.append(self._column("id").in_(list(user_ids)))
        statement = self._select().where(*conditions)
        return ConcurrentStableList((await self._session.execute(statement)).scalars().all())

"""repositories 层数据库实现：BaseDbRepository（异步 CRUD / 作用域 SQL / 软删除 / 乐观锁）。

- 会话经构造注入（`get_db` / `get_write_db` / `get_uow` 同一请求同会话）；仓储只 `flush`
  不 `commit`，事务边界归服务层工作单元。
- 作用域条件（软删除 → 数据范围 → 租户）统一翻译为 SQL WHERE；写入字段严格白名单，
  租户 `create` 注入 / `update` 禁改；乐观锁冲突经 `_guard_version` 统一转 409。
- 排序：白名单字段 → ORDER BY，**NULL 恒末位**（`列 IS NULL` 排序键，跨四库一致）+
  主键兜底 `id ASC`；游标分页为 **keyset**（排序键 + 主键元组比较，`LIMIT` 无 OFFSET）；
  查询一律不拼用户原始输入。
"""

from abc import ABC
from collections.abc import Callable, Iterable, Sequence, Set
from typing import Any, ClassVar, cast

from sqlalchemy import ColumnElement, Select, false, func, insert, inspect, literal, select, update
from sqlalchemy import exists as sa_exists
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import InstrumentedAttribute

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.core.context import current_user_id
from bms_core.core.exceptions import ConfigError
from bms_core.core.logging import get_logger
from bms_core.db.session import DbSession
from bms_core.db.tenant import current_tenant_context
from bms_core.models.base import BaseModel, utc_now
from bms_core.permission.cache import current_permission_cache_store
from bms_core.repositories.base_scoped_repository import BaseScopedRepository
from bms_core.repositories.ordering import keyset_condition, order_criteria
from bms_core.schemas.cursor import decode_cursor_for
from bms_core.schemas.pagination import BaseCursorQuery, BasePageQuery
from bms_core.schemas.sorting import SortSpec
from bms_core.scope.base import ScopeCondition

_WRITE_BLOCKED_FIELDS: ConcurrentStableSet[str] = ConcurrentStableSet(
    {"id", "created_at", "created_by", "updated_at", "updated_by", "deleted_at", "version"}
)
"""写入保留字段：由 ORM 事件 / `soft_delete()` / `version_id_col` 维护，禁止手动赋值。"""


def _build_in(column: InstrumentedAttribute[Any], value: object) -> ColumnElement[bool]:
    """`in` 翻译：空序列恒假（与内存基线 `any(...)` 同义）。

    值容器按 `Sequence` / `Set` **协议**判定（数据范围规则物化后是基座集合类
    `ConcurrentStableSet`，不是内建 `set`）；字符串 / 字节不算容器，避免把字符序列拼进 `IN`。

    Args:
        column: 模型列。
        value: 目标值集合。

    Returns:
        ColumnElement[bool]: 条件表达式。

    Raises:
        ConfigError: 值不是序列 / 集合。
    """
    if not isinstance(value, Sequence | Set) or isinstance(value, str | bytes):
        raise ConfigError("作用域条件 `in` 的值须为序列")
    members = list(cast("Iterable[object]", value))
    if not members:
        return false()
    return column.in_(members)


def _build_like(column: InstrumentedAttribute[Any], value: object) -> ColumnElement[bool]:
    """`like` 翻译：子串匹配（与内存基线 `target in value` 同义，通配符自动转义）。

    Args:
        column: 模型列。
        value: 目标子串。

    Returns:
        ColumnElement[bool]: 条件表达式。

    Raises:
        ConfigError: 值不是字符串。
    """
    if not isinstance(value, str):
        raise ConfigError("作用域条件 `like` 的值须为字符串")
    return column.contains(value, autoescape=True)


def _build_between(column: InstrumentedAttribute[Any], value: object) -> ColumnElement[bool]:
    """`between` 翻译：闭区间（值须为二元序列）。

    Args:
        column: 模型列。
        value: 区间（两元素）。

    Returns:
        ColumnElement[bool]: 条件表达式。

    Raises:
        ConfigError: 值不是二元序列。
    """
    if not isinstance(value, (list, tuple)):
        raise ConfigError("作用域条件 `between` 的值须为二元序列")
    sequence = cast("list[object] | tuple[object, ...]", value)
    if len(sequence) != 2:
        raise ConfigError("作用域条件 `between` 的值须为二元序列")
    return column.between(sequence[0], sequence[1])


_OPERATOR_BUILDERS: ConcurrentStableDict[str, Callable[[InstrumentedAttribute[Any], object], ColumnElement[bool]]] = (
    ConcurrentStableDict(
        {
            "eq": lambda column, value: column == value,
            "ne": lambda column, value: column != value,
            "in": _build_in,
            "like": _build_like,
            "gt": lambda column, value: column > value,
            "gte": lambda column, value: column >= value,
            "lt": lambda column, value: column < value,
            "lte": lambda column, value: column <= value,
            "between": _build_between,
            "is_null": lambda column, _value: column.is_(None),
            "is_not_null": lambda column, _value: column.is_not(None),
        }
    )
)
"""作用域操作符 → SQL 条件构造器（与内存基线 `_match` 的 11 种操作符一一对应）。"""

_NO_COERCE_OPERATORS: ConcurrentStableSet[str] = ConcurrentStableSet({"like", "is_null", "is_not_null"})
"""不做值类型归一的算子（`like` 模式必为字符串；空值算子无值）。"""


def _python_type(column: InstrumentedAttribute[Any]) -> type | None:
    """取列对应的 Python 类型（不可判返回 None）。

    Args:
        column: 模型列。

    Returns:
        type | None: 列类型（`int` / `str` / `datetime` 等）；方言不支持时为 None。
    """
    try:
        return cast("type", column.type.python_type)
    except NotImplementedError, AttributeError:
        return None


def _coerce_member(raw: object, python_type: type | None) -> tuple[object, bool]:
    """把单个值按列类型归一（数据权限集合值来自字典项，多为字符串）。

    Args:
        raw: 原始值。
        python_type: 列 Python 类型（None 表示不归一）。

    Returns:
        tuple[object, bool]: 归一后的值 + 是否成功（失败即该条件按永假处置）。
    """
    if python_type is None or raw is None or isinstance(raw, bool):
        return raw, True
    if python_type is int:
        if isinstance(raw, int):
            return raw, True
        try:
            return int(cast("Any", raw)), True
        except TypeError, ValueError:
            return raw, False
    if python_type is float:
        if isinstance(raw, float | int):
            return float(raw), True
        try:
            return float(cast("Any", raw)), True
        except TypeError, ValueError:
            return raw, False
    if python_type is str:
        return (raw, True) if isinstance(raw, str) else (str(raw), True)
    return raw, True


def _coerce_value(column: InstrumentedAttribute[Any], operator: str, value: object) -> tuple[object, bool]:
    """把条件值按目标列类型归一（`in` 逐元素、`between` 逐端点、其余单值）。

    Args:
        column: 模型列（取类型）。
        operator: 作用域操作符。
        value: 条件值。

    Returns:
        tuple[object, bool]: 归一后的值 + 是否成功（False 表示该条件按永假处置）。
    """
    original: object = value
    if operator in _NO_COERCE_OPERATORS:
        return original, True
    python_type = _python_type(column)
    if operator == "in":
        if not isinstance(value, Sequence | Set) or isinstance(value, str | bytes):
            return original, True
        members: ConcurrentStableList[object] = ConcurrentStableList()
        for member in cast("Iterable[object]", value):
            coerced, ok = _coerce_member(member, python_type)
            if not ok:
                return original, False
            members.add(coerced)
        return members, True
    if operator == "between":
        if not isinstance(value, (list, tuple)):
            return original, True
        sequence = cast("Sequence[object]", value)
        if len(sequence) != 2:
            return original, True
        low, ok_low = _coerce_member(sequence[0], python_type)
        high, ok_high = _coerce_member(sequence[1], python_type)
        if not (ok_low and ok_high):
            return original, False
        return (low, high), True
    return _coerce_member(original, python_type)


class BaseDbRepository[ModelT: BaseModel](BaseScopedRepository[ModelT], ABC):
    """数据库仓储实现：真实异步 CRUD + 作用域过滤 + 软删除 + 乐观锁（会话构造注入）。

    子类声明 `model`（所操作的 ORM 模型）并经依赖注入传入请求级会话；写操作 `flush()`
    后由服务层工作单元提交，仓储不自行 `commit`。
    """

    model: ClassVar[type[BaseModel]]
    """所操作的 ORM 模型（子类声明；泛型参数 `ModelT` 为同一模型的具体类型）。"""

    def __init__(self, session: DbSession) -> None:
        """初始化。

        Args:
            session: 请求级异步会话（与服务事务同会话）。
        """
        self._session = session
        # 字段白名单取 **ORM 属性名**（`mapper.column_attrs`），与 `_column` / `_write_values` 的
        # `getattr` / `model(**payload)` / `setattr` 同口径——DB 列名可经 `mapped_column("code")`
        # 与属性名不同（系统字段口径：标识列 DB 名统一 `code`，属性名与契约字段名保持）。
        self._columns: ConcurrentStableSet[str] = ConcurrentStableSet(
            attribute.key for attribute in inspect(self.model).mapper.column_attrs
        )

    async def list(self, *, sort: ConcurrentStableList[SortSpec] | None = None) -> ConcurrentStableList[ModelT]:
        """查询全部记录（作用域过滤 + 排序，默认 `id` 升序）。

        Args:
            sort: 生效排序规格（经 `_resolve_sort` 白名单校验后传入）。

        Returns:
            ConcurrentStableList[ModelT]: 记录列表。
        """
        statement = self._apply_sort(self._select(), sort or ConcurrentStableList())
        result = await self._session.execute(statement)
        return ConcurrentStableList(result.scalars().all())

    async def get(self, item_id: int) -> ModelT | None:
        """按 ID 查询记录（作用域过滤；已软删 / 不在范围返回 None）。

        Args:
            item_id: 记录 ID。

        Returns:
            ModelT | None: 记录；不存在返回 None。
        """
        statement = self._select().where(self._column("id") == item_id)
        return (await self._session.execute(statement)).scalar_one_or_none()

    async def exists(self, item_id: int) -> bool:
        """记录是否存在（`SELECT EXISTS`，不取整行）。

        Args:
            item_id: 记录 ID。

        Returns:
            bool: 存在 True。
        """
        statement = select(sa_exists().where(self._column("id") == item_id, *self._scope_where()))
        return bool((await self._session.execute(statement)).scalar())

    async def count(self) -> int:
        """记录总数（作用域过滤）。

        Returns:
            int: 记录条数。
        """
        statement = select(func.count()).select_from(self.model).where(*self._scope_where())
        return int((await self._session.execute(statement)).scalar_one())

    async def create(self, **values: object) -> ModelT:
        """创建记录（白名单校验 → 落库 flush，雪花 ID / 审计即时生效）。

        Args:
            **values: 创建字段值（租户仓储自动注入 `tenant_id`）。

        Returns:
            ModelT: 新建记录。

        Raises:
            ConfigError: 字段不在白名单 / 租户值与上下文不一致。
        """
        payload = self._write_values(ConcurrentStableDict(values), creating=True)
        item = self.model(**payload)
        self._session.add(item)
        await self._session.flush()
        return cast("ModelT", item)

    async def insert_if_absent(
        self,
        values: ConcurrentStableDict[str, object],
        *,
        match: ConcurrentStableList[ColumnElement[bool]],
        model: type[BaseModel] | None = None,
    ) -> bool:
        """原子插入：`match` 命中未删行则跳过（并发启动不产生重复行）。

        为什么不用 ORM 插入：ORM 插入是「先查无、再插」两步，两个进程同时启动会各插一行。
        唯一键含可空 `deleted_at` 时数据库**约束不到**（SQLite / 达梦把多个 NULL 视为互不相等），
        于是同键出现两行，后续 `scalar_one_or_none` 直接抛 `MultipleResultsFound`。本方法把
        「不存在才插」压成一条 `INSERT ... SELECT ... WHERE NOT EXISTS`，由数据库原子判定。

        Args:
            values: 业务列值（**ORM 属性名**）。系统列（`id` / `version` / 审计四件套）由本方法补齐；
                未给出的列沿用模型列默认值——SQLAlchemy 会把默认值补进 `SELECT` 投影。
            match: 判定「同一条记录」的条件（业务键列；作用域条件由本方法追加）。
            model: 目标模型；None 用仓储声明的 `model`（多表共用的仓储按类别传入）。

        Returns:
            bool: 是否真的插入一行（False 表示同键已存在、本次跳过）。

        Raises:
            ConfigError: 字段不在模型映射列 / 试图手写系统列。
        """
        target = self.model if model is None else model
        payload: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        for field, value in values.items():
            self._column_object(field, model=target)
            if field in _WRITE_BLOCKED_FIELDS:
                raise ConfigError(f"字段不可经原子插入写入：{target.__name__}.{field}")
            if value is not None:
                payload.set(field, value)
        now = utc_now()
        payload.set("created_at", now)
        payload.set("updated_at", now)
        payload.set("created_by", current_user_id.get())
        payload.set("updated_by", current_user_id.get())
        columns: ConcurrentStableList[Any] = ConcurrentStableList(
            self._column_object(field, model=target) for field in payload
        )
        projection: ConcurrentStableList[Any] = ConcurrentStableList(
            literal(payload[field], type_=self._column_object(field, model=target).type) for field in payload
        )
        guard = select(literal(1)).where(*match, *self._scope_where(model=target))
        statement = insert(target).from_select(columns, select(*projection).where(~sa_exists(guard)))
        # 唯一约束兜底：并发事务在 NOT EXISTS 判定后同时插入时，后到者撞唯一键；用保存点隔离
        # 单条语句回滚，按「同键已存在、本次跳过」返回 False，外层事务仍可继续。
        try:
            async with self._session.begin_nested():
                result = await self._session.execute(statement)
        except IntegrityError:
            return False
        return int(cast("Any", result).rowcount) > 0

    async def update_where(
        self,
        match: ConcurrentStableList[ColumnElement[bool]],
        *,
        values: ConcurrentStableDict[str, object],
        model: type[BaseModel] | None = None,
    ) -> int:
        """原子更新：符合 `match` 即直接覆盖，**不做「读到的版本」谓词**。

        为什么不用 ORM 赋值：ORM 更新会把读取时的 `version` 写进 `WHERE`，并发的声明同步
        只要有一方先写，另一方就 `StaleDataError`（0 行匹配）。声明同步的语义是「以本次声明
        为准覆盖」，与「读到的版本」无关，故用 Core 语句直接覆盖；`version` 仍自增，其它走
        ORM 乐观锁的写路径依旧能发现并发变更。

        Args:
            match: 定位条件（业务键列；作用域条件由本方法追加）。
            values: 待覆盖的业务列值（**ORM 属性名**）。
            model: 目标模型；None 用仓储声明的 `model`（多表共用的仓储按类别传入）。

        Returns:
            int: 受影响行数（0 表示目标行不存在或已被软删除）。

        Raises:
            ConfigError: 字段不在模型映射列 / 试图手写系统列。
        """
        target = self.model if model is None else model
        payload: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        for field, value in values.items():
            self._column_object(field, model=target)
            if field in _WRITE_BLOCKED_FIELDS:
                raise ConfigError(f"字段不可经原子更新写入：{target.__name__}.{field}")
            payload.set(field, value)
        payload.set("updated_at", utc_now())
        payload.set("updated_by", current_user_id.get())
        payload.set("version", target.version + 1)
        statement = (
            update(target)
            .where(*match, *self._scope_where(model=target))
            .values(**payload)
            .execution_options(synchronize_session=False)
        )
        result = await self._session.execute(statement)
        return int(cast("Any", result).rowcount)

    async def soft_delete_where(
        self,
        match: ConcurrentStableList[ColumnElement[bool]],
        *,
        now: object | None = None,
        model: type[BaseModel] | None = None,
    ) -> int:
        """原子软删：符合 `match` 的未删行置 `deleted_at`（并发下幂等）。

        为什么需要单独原语：`update_where` 的白名单禁写 `deleted_at`（软删是语义动作，不是普通覆盖），
        而「整批替换」类写入（如租户部署拓扑）必须能原子地把旧版本行一次性软删。

        Args:
            match: 定位条件（业务键 / 版本条件；未删过滤由本方法追加）。
            now: 软删时刻；None 取当前 UTC。
            model: 目标模型；None 用仓储声明的 `model`（多表共用的仓储按类别传入）。

        Returns:
            int: 受影响行数（0 表示没有可软删的行——并发下的正常结果）。
        """
        target = self.model if model is None else model
        moment = utc_now() if now is None else now
        statement = (
            update(target)
            .where(*match, *self._scope_where(model=target))
            .values(
                deleted_at=moment,
                updated_at=moment,
                updated_by=current_user_id.get(),
                version=target.version + 1,
            )
            .execution_options(synchronize_session=False)
        )
        result = await self._session.execute(statement)
        return int(cast("Any", result).rowcount)

    def _column_object(self, field: str, *, model: type[BaseModel] | None = None) -> Any:
        """属性名 → 表列对象（兼容 `mapped_column("code")` 这类属性名与列名不同的映射）。

        Args:
            field: ORM 属性名。
            model: 目标模型；None 用仓储声明的 `model`。

        Returns:
            Any: 表列对象（`Column`）。

        Raises:
            ConfigError: 字段不在模型映射列。
        """
        target = self.model if model is None else model
        for attribute in inspect(target).mapper.column_attrs:
            if attribute.key == field:
                return attribute.columns[0]
        raise ConfigError(f"字段不存在：{target.__name__}.{field}")

    async def update(self, item_id: int, **values: object) -> ModelT | None:
        """更新记录（作用域内取行 → 赋值 → flush；不存在返回 None）。

        Args:
            item_id: 记录 ID。
            **values: 更新字段值（禁止 `tenant_id`）。

        Returns:
            ModelT | None: 更新后的记录；不存在返回 None。

        Raises:
            ConfigError: 字段不在白名单 / 尝试修改 `tenant_id`。
            ConcurrentConflictError: 乐观锁冲突（`StaleDataError` 转译）。
        """
        payload = self._write_values(ConcurrentStableDict(values), creating=False)
        item = await self.get(item_id)
        if item is None:
            return None
        for field, value in payload.items():
            setattr(item, field, value)
        async with self._guard_version():
            await self._session.flush()
        return item

    async def delete(self, item_id: int) -> bool:
        """删除记录（`soft_delete_enabled=True` 软删、否则物理删）。

        Args:
            item_id: 记录 ID。

        Returns:
            bool: 删除成功 True；不存在（或不在作用域）False。
        """
        if self.soft_delete_enabled:
            return await self.soft_delete(item_id)
        return await self.hard_delete(item_id)

    async def soft_delete(self, item_id: int) -> bool:
        """软删除记录（置 `deleted_at`；恢复见模型 `restore()`）。

        Args:
            item_id: 记录 ID。

        Returns:
            bool: 删除成功 True；不存在（或不在作用域）False。
        """
        item = await self.get(item_id)
        if item is None:
            return False
        item.soft_delete()
        async with self._guard_version():
            await self._session.flush()
        return True

    async def hard_delete(self, item_id: int) -> bool:
        """物理删除记录（回收站清理 / 运维出口；穿透软删过滤，保留租户与数据范围条件）。

        Args:
            item_id: 记录 ID。

        Returns:
            bool: 删除成功 True；不存在（或不在作用域）False。
        """
        statement = self._select(include_soft_delete=False).where(self._column("id") == item_id)
        item = (await self._session.execute(statement)).scalar_one_or_none()
        if item is None:
            return False
        await self._session.delete(item)
        async with self._guard_version():
            await self._session.flush()
        return True

    async def list_page(self, query: BasePageQuery) -> ConcurrentStableList[ModelT]:
        """页码分页查询（SQL 侧 `LIMIT/OFFSET`）。

        Args:
            query: 页码分页请求（含排序参数）。

        Returns:
            ConcurrentStableList[ModelT]: 当前页记录。
        """
        statement = self._apply_sort(self._select(), self._resolve_sort(query))
        statement = statement.limit(query.size).offset((query.page - 1) * query.size)
        result = await self._session.execute(statement)
        return ConcurrentStableList(result.scalars().all())

    async def list_cursor(self, query: BaseCursorQuery) -> ConcurrentStableList[ModelT]:
        """游标分页查询（keyset：排序键 + 主键元组比较，`LIMIT` 无 `OFFSET`）。

        Args:
            query: 游标分页请求（含排序参数与游标令牌）。

        Returns:
            ConcurrentStableList[ModelT]: 当前批记录。

        Raises:
            ParamError: 游标非法或与当前排序不一致。
        """
        sort = self._resolve_sort(query)
        statement = self._apply_sort(self._select(), sort)
        if query.cursor:
            payload = decode_cursor_for(query.cursor, sort)
            statement = statement.where(
                keyset_condition(
                    sort,
                    ConcurrentStableList(payload.specs),
                    ConcurrentStableList(payload.values),
                    payload.item_id,
                    resolve=self._sort_column,
                    id_column=self._column("id"),
                )
            )
        result = await self._session.execute(statement.limit(query.limit))
        return ConcurrentStableList(result.scalars().all())

    def _apply_sort[StatementT](self, statement: StatementT, sort: ConcurrentStableList[SortSpec]) -> StatementT:
        """排序语句钩子：白名单字段 → ORDER BY（NULL 恒末位 + 主键兜底）。

        字段经白名单过滤后解析为模型列（`_sort_column`），未知字段忽略、全忽略回落
        `id ASC`；NULL 位次用 `列 IS NULL` 排序键显式表达（四库一致）。

        Args:
            statement: 查询语句。
            sort: 生效排序规格。

        Returns:
            StatementT: 附加排序后的语句。
        """
        select_statement = cast("Select[Any]", statement)
        criteria = order_criteria(sort, resolve=self._sort_column, id_column=self._column("id"))
        return cast("StatementT", select_statement.order_by(*criteria))

    def _select(self, *, include_soft_delete: bool = True) -> Select[tuple[ModelT]]:
        """基础查询语句：模型全列 + 作用域 WHERE。

        Args:
            include_soft_delete: 是否包含软删除过滤（物理删除出口穿透时为 False）。

        Returns:
            Select[tuple[ModelT]]: 查询语句。
        """
        statement = select(self.model).where(*self._scope_where(include_soft_delete=include_soft_delete))
        return cast("Select[tuple[ModelT]]", statement)

    def _scope_where(
        self, *, include_soft_delete: bool = True, model: type[BaseModel] | None = None
    ) -> ConcurrentStableList[ColumnElement[bool]]:
        """作用域条件翻译为 SQL WHERE（次序软删除 → 数据范围 → 租户）。

        Args:
            include_soft_delete: 是否包含软删除过滤。
            model: 目标模型；None 用仓储声明的 `model`（多表共用的仓储按类别传入）。

        Returns:
            ConcurrentStableList[ColumnElement[bool]]: 条件表达式列表。
        """
        conditions = self._scope_conditions(include_soft_delete=include_soft_delete)
        return ConcurrentStableList(self._condition_expression(condition, model=model) for condition in conditions)

    def _condition_expression(
        self, condition: ScopeCondition, *, model: type[BaseModel] | None = None
    ) -> ColumnElement[bool]:
        """单条作用域条件 → SQL 条件。

        Args:
            condition: 作用域条件。
            model: 目标模型；None 用仓储声明的 `model`。

        Returns:
            ColumnElement[bool]: 条件表达式。

        Raises:
            ConfigError: 字段不在模型映射列 / 操作符不受支持 / 值形态非法。
        """
        builder = _OPERATOR_BUILDERS.get(condition.operator)
        if builder is None:
            raise ConfigError(f"作用域条件操作符不受支持：{condition.operator}")
        column = self._column(condition.field, model=model)
        value, ok = _coerce_value(column, condition.operator, condition.value)
        if not ok:
            get_logger("bms").warning(
                "数据范围条件值无法按列类型归一，按永假处置",
                field=condition.field,
                operator=condition.operator,
                data_source_key=condition.data_source_key,
            )
            current_permission_cache_store().record_invalid_rule()
            return false()
        return builder(column, value)

    def _column(self, field: str, *, model: type[BaseModel] | None = None) -> InstrumentedAttribute[Any]:
        """字段名 → 模型列对象（非映射列快速失败）。

        Args:
            field: 字段名。
            model: 目标模型；None 用仓储声明的 `model`。

        Returns:
            InstrumentedAttribute[Any]: 模型列。

        Raises:
            ConfigError: 字段不在模型映射列。
        """
        target = self.model if model is None else model
        if field not in self._attribute_keys(target):
            raise ConfigError(f"字段不存在：{target.__name__}.{field}")
        return cast("InstrumentedAttribute[Any]", getattr(target, field))

    def _attribute_keys(self, model: type[BaseModel]) -> ConcurrentStableSet[str]:
        """取模型映射列属性名集合（多表共用仓储按类别校验字段用）。

        Args:
            model: 目标模型。

        Returns:
            ConcurrentStableSet[str]: 属性名集合。
        """
        if model is self.model:
            return self._columns
        return ConcurrentStableSet(attribute.key for attribute in inspect(model).mapper.column_attrs)

    def _sort_column(self, field: str) -> InstrumentedAttribute[Any] | None:
        """排序字段 → 模型列（白名单外返回 None，由调用方忽略）。

        Args:
            field: 排序字段。

        Returns:
            InstrumentedAttribute[Any] | None: 模型列；非映射列返回 None。
        """
        if field not in self._columns:
            return None
        return cast("InstrumentedAttribute[Any]", getattr(self.model, field))

    def _write_values(
        self, values: ConcurrentStableDict[str, object], *, creating: bool
    ) -> ConcurrentStableDict[str, object]:
        """写入字段白名单与租户写入口径。

        Args:
            values: 原始字段值。
            creating: 是否创建（区分租户注入与禁改）。

        Returns:
            ConcurrentStableDict[str, object]: 可写字段值。

        Raises:
            ConfigError: 字段不在模型映射列 / 属保留字段 / 租户写入越界。
        """
        payload: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        for field, value in values.items():
            if field in _WRITE_BLOCKED_FIELDS:
                raise ConfigError(f"字段不可经仓储写入：{self.model.__name__}.{field}")
            if field not in self._columns:
                raise ConfigError(f"字段不存在：{self.model.__name__}.{field}")
            payload.set(field, value)
        return self._apply_tenant_scope(payload, creating=creating)

    def _apply_tenant_scope(
        self, payload: ConcurrentStableDict[str, object], *, creating: bool
    ) -> ConcurrentStableDict[str, object]:
        """租户写入口径：create 注入 / 校验，update 禁改。

        Args:
            payload: 已过白名单的字段值。
            creating: 是否创建。

        Returns:
            ConcurrentStableDict[str, object]: 注入租户后的字段值。

        Raises:
            ConfigError: 模型声明 `tenant_scoped` 但无 `tenant_id` 列 / 租户值与上下文不一致 / 尝试修改租户。
        """
        if not self.tenant_scoped:
            return payload
        tenant_id = current_tenant_context().tenant_id
        if tenant_id is None:
            return payload
        if "tenant_id" not in self._columns:
            raise ConfigError(f"{self.model.__name__} 声明 tenant_scoped 但无 tenant_id 列")
        if not creating:
            if "tenant_id" in payload:
                raise ConfigError("禁止修改 tenant_id（跨租户搬移）")
            return payload
        explicit = payload.get("tenant_id")
        if explicit is None:
            payload.set("tenant_id", tenant_id)
        elif explicit != tenant_id:
            raise ConfigError("tenant_id 与当前租户不一致")
        return payload

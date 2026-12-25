"""仓储契约基类（Kiwi 2750）：派生分页 / 排序白名单 / 路由与分片钩子 / 乐观锁转译。

为什么钉住：这层是「内存基线与数据库实现行为一致」的唯一约束点。三处口径错了就出真问题：
① 排序必须过白名单（否则用户传任意字段名就能排全表，甚至拼出非映射列）；
② 游标分页的默认实现必须与 SQL keyset 同义（同一游标在两种实现下取到同一批）；
③ 乐观锁冲突必须转成 409 语义的业务错，不能把 `StaleDataError` 抛给调用方。
"""
# pyright: reportArgumentType=false, reportAssignmentType=false, reportAttributeAccessIssue=false, reportCallIssue=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

import pytest
from sqlalchemy.orm.exc import StaleDataError

from bms_core.core.concurrent import ConcurrentStableList, ConcurrentStableSet
from bms_core.core.context import read_only
from bms_core.core.exceptions import ConcurrentConflictError, ParamError
from bms_core.db.keys import PLATFORM_DB_KEY
from bms_core.db.routing import READ_BINDING, WRITE_BINDING
from bms_core.repositories.base_repository import BaseRepository
from bms_core.schemas.cursor import decode_cursor_for
from bms_core.schemas.pagination import BaseCursorQuery, BasePageQuery
from bms_core.schemas.sorting import BaseSortQuery, SortDirection, SortSpec
from bms_core.sharding.base import ShardBinding
from bms_core.sharding.monthly import MonthlyShardingRouter
from bms_core.sharding.null import NullShardingRouter
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2750)


@dataclass(frozen=True)
class _Item:
    """仓储条目（用例用最小实体）。"""

    id: int
    name: str
    score: int | None = None


class _Repo(BaseRepository[_Item]):
    """内存实现的仓储（只实现契约要求的六个方法）。"""

    sortable_fields = ConcurrentStableSet({"score", "name"})

    def __init__(self, items: ConcurrentStableList[_Item] | None = None) -> None:
        """初始化。

        Args:
            items: 初始条目。
        """
        self.items: ConcurrentStableList[_Item] = items if items is not None else ConcurrentStableList()

    async def list(self, *, sort: ConcurrentStableList[SortSpec] | None = None) -> ConcurrentStableList[_Item]:
        """按 ID 升序返回（忽略排序，排序由派生用例单独验证）。

        Args:
            sort: 排序规格。

        Returns:
            ConcurrentStableList[_Item]: 条目。
        """
        del sort
        return ConcurrentStableList(sorted(self.items, key=lambda item: item.id))

    async def get(self, item_id: int) -> _Item | None:
        """按 ID 取条目。

        Args:
            item_id: 主键。

        Returns:
            _Item | None: 条目。
        """
        return next((item for item in self.items if item.id == item_id), None)

    async def count(self) -> int:
        """条目总数。

        Returns:
            int: 条数。
        """
        return len(self.items)

    async def create(self, **values: object) -> _Item:
        """创建条目。

        Args:
            **values: 字段值。

        Returns:
            _Item: 新条目。
        """
        item = _Item(**values)  # type: ignore[arg-type]
        self.items.add(item)
        return item

    async def update(self, item_id: int, **values: object) -> _Item | None:
        """更新条目。

        Args:
            item_id: 主键。
            **values: 字段值。

        Returns:
            _Item | None: 更新后的条目。
        """
        del item_id, values
        return None

    async def delete(self, item_id: int) -> bool:
        """删除条目。

        Args:
            item_id: 主键。

        Returns:
            bool: 是否存在。
        """
        return await self.get(item_id) is not None


class _Router:
    """分片路由替身（只实现解析，记录显式分片键）。"""

    def resolve(self, logical_table: str, *, shard_key: str | datetime | None = None) -> ShardBinding:
        """解析到物理表。

        Args:
            logical_table: 逻辑表名。
            shard_key: 分片键（替身拼入物理表名以便断言显式传入）。

        Returns:
            ShardBinding: 绑定。
        """
        suffix = shard_key if isinstance(shard_key, str) else "202611"
        return ShardBinding(db_key="platform", physical_table=f"{logical_table}_{suffix}")


class TestContract(UnitCase):
    """契约面与缺省值。"""

    async def test_abstract_surface(self) -> None:
        """CRUD 六个方法为抽象面（派生方法不要求子类实现）。"""
        assert BaseRepository.__abstractmethods__ == frozenset({"list", "get", "count", "create", "update", "delete"})

    async def test_sortable_default_is_empty(self) -> None:
        """缺省不开放排序（白名单为空即忽略排序请求）。"""

        class _Plain(BaseRepository[_Item]):
            async def list(self, *, sort: ConcurrentStableList[SortSpec] | None = None) -> ConcurrentStableList[_Item]:
                del sort
                return ConcurrentStableList()

            async def get(self, item_id: int) -> _Item | None:
                del item_id
                return None

            async def count(self) -> int:
                return 0

            async def create(self, **values: object) -> _Item:
                return _Item(**values)  # type: ignore[arg-type]

            async def update(self, item_id: int, **values: object) -> _Item | None:
                del item_id, values
                return None

            async def delete(self, item_id: int) -> bool:
                del item_id
                return False

        assert isinstance(_Plain.sortable_fields, ConcurrentStableSet)
        assert len(_Plain.sortable_fields) == 0

    async def test_exists_is_derived_from_get(self) -> None:
        """`exists` 由 `get` 派生（子类不必各写一份）。"""
        repo = _Repo(ConcurrentStableList([_Item(1, "a")]))

        assert await repo.exists(1) is True
        assert await repo.exists(2) is False


class TestPaging(UnitCase):
    """页码分页与游标分页的派生实现。"""

    async def test_list_page_slices(self) -> None:
        """页码分页按 `(page-1)*size` 切片。"""
        repo = _Repo(ConcurrentStableList([_Item(index, f"n{index}") for index in (1, 2, 3)]))

        page = await repo.list_page(BasePageQuery(page=2, size=2))

        assert [item.id for item in page] == [3]

    async def test_list_cursor_without_cursor_returns_head(self) -> None:
        """无游标时取头部 `limit` 条。"""
        repo = _Repo(ConcurrentStableList([_Item(index, f"n{index}") for index in (1, 2, 3)]))

        page = await repo.list_cursor(BaseCursorQuery(limit=2))

        assert [item.id for item in page] == [1, 2]

    async def test_list_cursor_filters_after_cursor(self) -> None:
        """带游标时只取严格在其后的条目（键集语义）。"""
        repo = _Repo(ConcurrentStableList([_Item(index, f"n{index}", index * 10) for index in (1, 2, 3)]))
        query = BaseCursorQuery(limit=2, order_by="score", order=ConcurrentStableList(["asc"]))
        sort = repo.effective_sort(query)
        token = _encode(sort, [20], 2)

        later = await repo.list_cursor(
            BaseCursorQuery(limit=5, order_by="score", order=ConcurrentStableList(["asc"]), cursor=token)
        )

        assert [item.id for item in later] == [3]

    async def test_build_cursor_needs_full_page(self) -> None:
        """不足一页即无下一批游标；满页时给出可回放的游标。"""
        repo = _Repo()
        query = BaseCursorQuery(limit=2, order_by="score", order=ConcurrentStableList(["asc"]))

        assert repo.build_cursor(query, ConcurrentStableList([_Item(1, "a", 10)])) is None

        token = repo.build_cursor(query, ConcurrentStableList([_Item(1, "a", 10), _Item(2, "b", 20)]))
        assert token is not None
        payload = decode_cursor_for(token, repo.effective_sort(query))
        assert payload.item_id == 2


class TestSorting(UnitCase):
    """排序白名单解析与语句钩子。"""

    async def test_no_query_means_no_sort(self) -> None:
        """未传排序请求即空规格。"""
        assert len(_Repo().effective_sort()) == 0
        assert len(_Repo().effective_sort(None)) == 0

    async def test_whitelist_filters_fields(self) -> None:
        """白名单外字段被忽略，白名单内保留。"""
        repo = _Repo()

        specs = repo.effective_sort(
            BaseSortQuery(order_by="score,name,ghost", order=ConcurrentStableList(["asc", "desc"]))
        )

        assert [(spec.field, spec.direction) for spec in specs] == [
            ("score", SortDirection.ASC),
            ("name", SortDirection.DESC),
        ]

    async def test_apply_sort_is_noop_for_non_sql(self) -> None:
        """非 SQL 实现默认原样返回语句。"""
        statement = object()

        assert _Repo()._apply_sort(statement, ConcurrentStableList()) is statement  # pyright: ignore[reportPrivateUsage]

    async def test_item_id_reads_primary_key(self) -> None:
        """兜底键取条目主键。"""
        assert _Repo()._item_id(_Item(9, "x")) == 9  # pyright: ignore[reportPrivateUsage]


class TestHooks(UnitCase):
    """绑定 / 数据范围 / 分片 / 乐观锁钩子。"""

    async def test_binding_follows_flag(self) -> None:
        """只读走读绑定、写走写绑定；未指定时取上下文标记。"""
        repo = _Repo()

        assert repo._resolve_binding(read_only=True) == READ_BINDING  # pyright: ignore[reportPrivateUsage]
        assert repo._resolve_binding(read_only=False) == WRITE_BINDING  # pyright: ignore[reportPrivateUsage]

        token = read_only.set(True)
        try:
            assert repo._resolve_binding() == READ_BINDING  # pyright: ignore[reportPrivateUsage]
        finally:
            read_only.reset(token)

    async def test_data_scope_is_mounted(self) -> None:
        """数据范围注入只挂载（读写过滤随 RBAC 阶段回补）。"""
        repo = _Repo()
        scope = object()

        repo._apply_data_scope(cast("Any", scope))  # pyright: ignore[reportPrivateUsage]

        assert repo._data_scope is scope  # pyright: ignore[reportPrivateUsage]

    async def test_shard_routing(self) -> None:
        """未注入路由即逻辑表名；注入后按显式分片键解析（绑定钩子 + 物理表薄壳）。"""
        repo = _Repo()
        assert repo._resolve_shard_binding("biz_order", shard_key="202611") == ShardBinding(  # pyright: ignore[reportPrivateUsage]
            db_key="default", physical_table="biz_order"
        )
        assert repo._resolve_shard("biz_order", shard_key="202611") == "biz_order"  # pyright: ignore[reportPrivateUsage]

        repo._sharding_router = cast("Any", _Router())  # pyright: ignore[reportPrivateUsage]
        assert repo._resolve_shard_binding("biz_order", shard_key="202611") == ShardBinding(  # pyright: ignore[reportPrivateUsage]
            db_key="platform", physical_table="biz_order_202611"
        )
        assert repo._resolve_shard("biz_order", shard_key="202611") == "biz_order_202611"  # pyright: ignore[reportPrivateUsage]
        assert repo._resolve_shard_binding("biz_order", shard_key=None) == ShardBinding(  # pyright: ignore[reportPrivateUsage]
            db_key="platform", physical_table="biz_order_202611"
        )
        assert repo._resolve_shard_binding("biz_order", shard_key="bad") == ShardBinding(  # pyright: ignore[reportPrivateUsage]
            db_key="platform", physical_table="biz_order_bad"
        )

    async def test_registered_shard_requires_key_even_without_router(self) -> None:
        """已登记 enabled 表：缺键 / 非法键拒绝（未注入 / Null 占位均 fail-closed）；合法键按既有占位透传。"""
        repo = _Repo()

        for bad_key in (None, "bad", "202613", cast("Any", 202611)):
            with pytest.raises(ParamError):
                repo._resolve_shard("sys_operation_log", shard_key=bad_key)  # pyright: ignore[reportPrivateUsage]
        assert repo._resolve_shard_binding("sys_operation_log", shard_key="202611") == ShardBinding(  # pyright: ignore[reportPrivateUsage]
            db_key="default", physical_table="sys_operation_log"
        )
        assert repo._resolve_shard("sys_operation_log", shard_key=datetime(2026, 11, 15)) == "sys_operation_log"  # pyright: ignore[reportPrivateUsage]

        repo._sharding_router = cast("Any", NullShardingRouter())  # pyright: ignore[reportPrivateUsage]
        with pytest.raises(ParamError):
            repo._resolve_shard_binding("sys_login_log", shard_key=None)  # pyright: ignore[reportPrivateUsage]
        assert repo._resolve_shard("sys_login_log", shard_key="202611") == "sys_login_log"  # pyright: ignore[reportPrivateUsage]

        repo._sharding_router = cast("Any", MonthlyShardingRouter())  # pyright: ignore[reportPrivateUsage]
        assert repo._resolve_shard("sys_operation_log", shard_key="202611") == "sys_operation_log_202611"  # pyright: ignore[reportPrivateUsage]
        assert repo._resolve_shard_binding("sys_operation_log", shard_key="202611") == ShardBinding(  # pyright: ignore[reportPrivateUsage]
            db_key=PLATFORM_DB_KEY, physical_table="sys_operation_log_202611"
        )
        with pytest.raises(ParamError):
            repo._resolve_shard_binding("sys_operation_log", shard_key=None)  # pyright: ignore[reportPrivateUsage]

    async def test_planned_and_custom_router_matrix(self) -> None:
        """planned 表（ai_chat_log）任意键均拒绝；自定义 router 先过守卫再委托。"""
        repo = _Repo()
        for key in (None, "202611", datetime(2026, 11, 15)):
            with pytest.raises(ParamError):
                repo._resolve_shard_binding("ai_chat_log", shard_key=key)  # pyright: ignore[reportPrivateUsage]
        repo._sharding_router = cast("Any", MonthlyShardingRouter())  # pyright: ignore[reportPrivateUsage]
        with pytest.raises(ParamError):
            repo._resolve_shard("ai_chat_log", shard_key="202611")  # pyright: ignore[reportPrivateUsage]

        repo._sharding_router = cast("Any", _Router())  # pyright: ignore[reportPrivateUsage]
        assert repo._resolve_shard("sys_operation_log", shard_key="202611") == "sys_operation_log_202611"  # pyright: ignore[reportPrivateUsage]
        with pytest.raises(ParamError):
            repo._resolve_shard("sys_operation_log", shard_key=None)  # pyright: ignore[reportPrivateUsage]

    async def test_version_guard_translates_conflict(self) -> None:
        """版本冲突转业务错（409 语义）；正常路径原样通过。"""
        repo = _Repo()

        async with repo._guard_version():  # pyright: ignore[reportPrivateUsage]
            pass

        with pytest.raises(ConcurrentConflictError, match="并发更新冲突"):
            async with repo._guard_version():  # pyright: ignore[reportPrivateUsage]
                raise StaleDataError("stale")


def _encode(sort: ConcurrentStableList[SortSpec], values: ConcurrentStableList[int], item_id: int) -> str:
    """按仓储口径编码游标。

    Args:
        sort: 生效排序规格。
        values: 末行排序键值。
        item_id: 末行主键。

    Returns:
        str: 游标令牌。
    """
    from bms_core.schemas.cursor import encode_cursor

    return encode_cursor(sort, ConcurrentStableList[object](values), item_id)

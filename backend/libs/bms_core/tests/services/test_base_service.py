"""服务层基类（Kiwi 2648）：通用 CRUD 委派、统一不存在语义与事务边界。

为什么这层要测：`BaseService` / `BaseTransactionalService` 是所有模块服务的父类，
它们的错不会在某个业务用例里暴露，而是「每个服务都错一遍」：
① 不存在语义统一在基类——若某方法漏判 `None`，上层拿到 `None` 继续用会在很远的地方炸成 500；
② 事务边界是写操作的唯一入口——写漏包事务 = 部分成功，读被误包 = 长事务占连接；
③ 异常必须原样上抛（不能吞、不能包装成 NotFound），否则前端拿到的错误码与契约不符。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableList, ConcurrentStableSet
from bms_core.core.exceptions import NotFoundError, ParamError
from bms_core.db.null import NullUnitOfWork
from bms_core.db.unit_of_work import UnitOfWork
from bms_core.repositories.base_repository import BaseRepository
from bms_core.schemas.pagination import BaseCursorQuery, BasePageQuery
from bms_core.schemas.sorting import SortSpec
from bms_core.services.base_service import BaseService
from bms_core.services.base_transactional_service import BaseTransactionalService
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2648)


class _Repo(BaseRepository[SimpleNamespace]):
    """仓储替身：内存列表 + 调用记录 + 可注入失败。"""

    sortable_fields = ConcurrentStableSet({"id"})

    def __init__(self, items: ConcurrentStableList[SimpleNamespace] | None = None) -> None:
        self.items: ConcurrentStableList[SimpleNamespace] = (
            ConcurrentStableList() if items is None else ConcurrentStableList(items)
        )
        self.calls: ConcurrentStableList[tuple[str, object]] = ConcurrentStableList()
        self.failure: Exception | None = None

    async def list(
        self, *, sort: ConcurrentStableList[SortSpec] | None = None
    ) -> ConcurrentStableList[SimpleNamespace]:
        self.calls.add(("list", sort))
        if self.failure is not None:
            raise self.failure
        return ConcurrentStableList(self.items)

    async def get(self, item_id: int) -> SimpleNamespace | None:
        self.calls.add(("get", item_id))
        return self._find(item_id)

    async def count(self) -> int:
        self.calls.add(("count", None))
        return len(self.items)

    async def create(self, **values: object) -> SimpleNamespace:
        self.calls.add(("create", ConcurrentStableList(values.items())))
        if self.failure is not None:
            raise self.failure
        item = SimpleNamespace(id=len(self.items) + 1, **values)
        self.items.add(item)
        return item

    async def update(self, item_id: int, **values: object) -> SimpleNamespace | None:
        self.calls.add(("update", ConcurrentStableList(values.items())))
        if self.failure is not None:
            raise self.failure
        item = self._find(item_id)
        if item is None:
            return None
        for key, value in values.items():
            setattr(item, key, value)
        return item

    async def delete(self, item_id: int) -> bool:
        self.calls.add(("delete", item_id))
        if self.failure is not None:
            raise self.failure
        item = self._find(item_id)
        if item is None:
            return False
        self.items.remove(item)
        return True

    def _find(self, item_id: int) -> SimpleNamespace | None:
        for item in self.items:
            if item.id == item_id:
                return item
        return None


class _RecorderUnitOfWork(UnitOfWork):
    """工作单元替身：只记录边界事件，不建事务。"""

    def __init__(self) -> None:
        self.events: ConcurrentStableList[str] = ConcurrentStableList()

    def begin(self) -> Any:
        return self._transaction()

    @asynccontextmanager
    async def _transaction(self) -> AsyncGenerator[None]:
        self.events.add("enter")
        try:
            yield None
        except BaseException:
            self.events.add("error")
            raise
        self.events.add("exit")

    async def commit(self) -> None:
        self.events.add("commit")

    async def rollback(self) -> None:
        self.events.add("rollback")


def _items(*ids: int) -> ConcurrentStableList[SimpleNamespace]:
    """按 ID 造记录列表。"""
    return ConcurrentStableList(SimpleNamespace(id=item_id, name=f"n{item_id}") for item_id in ids)


class TestBaseServiceDelegation(UnitCase):
    """通用 CRUD 委派与统一不存在语义。"""

    async def test_list_passes_sort_through(self) -> None:
        repo = _Repo(_items(1))
        service: BaseService[SimpleNamespace] = BaseService(repo)
        sort: ConcurrentStableList[SortSpec] = ConcurrentStableList([SortSpec(field="id", direction="desc")])

        result = await service.list(sort=sort)

        assert [item.id for item in result] == [1]
        assert repo.calls.to_list() == [("list", sort)]

    async def test_exists_uses_repository_lookup(self) -> None:
        repo = _Repo(_items(1))
        service: BaseService[SimpleNamespace] = BaseService(repo)

        assert await service.exists(1) is True
        assert await service.exists(2) is False

    async def test_count_returns_total(self) -> None:
        service: BaseService[SimpleNamespace] = BaseService(_Repo(_items(1, 2, 3)))

        assert await service.count() == 3

    async def test_create_returns_new_record(self) -> None:
        repo = _Repo()
        service: BaseService[SimpleNamespace] = BaseService(repo)

        created = await service.create(name="alpha")

        assert created.id == 1
        assert created.name == "alpha"
        assert repo.calls.to_list()[0][0] == "create"

    async def test_get_returns_record(self) -> None:
        service: BaseService[SimpleNamespace] = BaseService(_Repo(_items(7)))

        assert (await service.get(7)).id == 7

    async def test_get_missing_raises_not_found(self) -> None:
        service: BaseService[SimpleNamespace] = BaseService(_Repo(_items(7)))

        with pytest.raises(NotFoundError) as caught:
            await service.get(8)

        assert "8" in str(caught.value)

    async def test_update_returns_updated_record(self) -> None:
        service: BaseService[SimpleNamespace] = BaseService(_Repo(_items(1)))

        updated = await service.update(1, name="changed")

        assert updated.name == "changed"

    async def test_update_missing_raises_not_found(self) -> None:
        service: BaseService[SimpleNamespace] = BaseService(_Repo(_items(1)))

        with pytest.raises(NotFoundError):
            await service.update(2, name="x")

    async def test_delete_removes_record(self) -> None:
        repo = _Repo(_items(1, 2))
        service: BaseService[SimpleNamespace] = BaseService(repo)

        await service.delete(1)

        assert [item.id for item in repo.items] == [2]

    async def test_delete_missing_raises_not_found(self) -> None:
        service: BaseService[SimpleNamespace] = BaseService(_Repo(_items(1)))

        with pytest.raises(NotFoundError):
            await service.delete(9)

    async def test_page_returns_slice_and_total(self) -> None:
        service: BaseService[SimpleNamespace] = BaseService(_Repo(_items(1, 2, 3, 4, 5)))

        response = await service.page(BasePageQuery(page=2, size=2))

        assert [item.id for item in response.list] == [3, 4]
        assert response.total == 5
        assert (response.page, response.size) == (2, 2)

    async def test_cursor_page_reports_more_when_full_batch(self) -> None:
        service: BaseService[SimpleNamespace] = BaseService(_Repo(_items(1, 2, 3)))

        response = await service.cursor_page(BaseCursorQuery(limit=2))

        assert [item.id for item in response.list] == [1, 2]
        assert response.next_cursor
        assert response.has_more is True

    async def test_cursor_page_reports_no_more_on_last_batch(self) -> None:
        service: BaseService[SimpleNamespace] = BaseService(_Repo(_items(1)))

        response = await service.cursor_page(BaseCursorQuery(limit=2))

        assert response.next_cursor is None
        assert response.has_more is False


class TestTransactionalService(UnitCase):
    """写操作包事务、读操作不进事务、异常原样上抛。"""

    async def test_default_unit_of_work_is_null(self) -> None:
        service: BaseTransactionalService[SimpleNamespace] = BaseTransactionalService(_Repo())

        assert isinstance(service._uow, NullUnitOfWork)
        created = await service.create(name="alpha")
        assert created.name == "alpha"

    async def test_create_opens_transaction(self) -> None:
        uow = _RecorderUnitOfWork()
        service: BaseTransactionalService[SimpleNamespace] = BaseTransactionalService(_Repo(), uow)

        await service.create(name="alpha")

        assert uow.events.to_list() == ["enter", "exit"]

    async def test_update_opens_transaction(self) -> None:
        uow = _RecorderUnitOfWork()
        service: BaseTransactionalService[SimpleNamespace] = BaseTransactionalService(_Repo(_items(1)), uow)

        await service.update(1, name="x")

        assert uow.events.to_list() == ["enter", "exit"]

    async def test_delete_opens_transaction(self) -> None:
        uow = _RecorderUnitOfWork()
        service: BaseTransactionalService[SimpleNamespace] = BaseTransactionalService(_Repo(_items(1)), uow)

        await service.delete(1)

        assert uow.events.to_list() == ["enter", "exit"]

    async def test_reads_do_not_open_transaction(self) -> None:
        uow = _RecorderUnitOfWork()
        service: BaseTransactionalService[SimpleNamespace] = BaseTransactionalService(_Repo(_items(1)), uow)

        await service.list()
        await service.get(1)
        await service.count()

        assert uow.events.to_list() == []

    async def test_transaction_exits_on_missing_record(self) -> None:
        uow = _RecorderUnitOfWork()
        service: BaseTransactionalService[SimpleNamespace] = BaseTransactionalService(_Repo(), uow)

        with pytest.raises(NotFoundError):
            await service.delete(3)

        assert uow.events.to_list() == ["enter", "error"]

    async def test_repository_error_propagates_unwrapped(self) -> None:
        repo = _Repo()
        repo.failure = ParamError("底层拒绝")
        uow = _RecorderUnitOfWork()
        service: BaseTransactionalService[SimpleNamespace] = BaseTransactionalService(repo, uow)

        with pytest.raises(ParamError) as caught:
            await service.create(name="alpha")

        assert caught.value is repo.failure
        assert uow.events.to_list() == ["enter", "error"]

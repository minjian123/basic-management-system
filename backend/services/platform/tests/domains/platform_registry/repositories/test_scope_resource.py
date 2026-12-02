"""作用域资源类型仓储（Kiwi 3345）：按类型取行、未退役全量与 flush。

表 `sys_scope_resource_type` 的写入口唯一（声明态由注册通道写、运营态由运营服务写），本仓储只提供
两条读路径与 `flush`。故用例一律造**自造类型行**（命名空间派生的 `{module_key}.{kind}`），收尾硬删。

`retired` 语义：退役由「本次注册未声明」表达，视图重建时不进视图——`list_declared` 用 `status != retired`
过滤，这里显式验证一次（否则退役行会跟着进运行期视图）。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_platform.domains.platform_registry.repositories.scope_resource import ScopeResourceTypeRepository
from tests_support.cases import PlatformDbCase
from tests_support.platform_registry import drop_scope_resource_type, plain_code, seed_scope_resource_type

pytestmark = pytest.mark.kiwi_id(3345)


class _ScopeResourceCase(PlatformDbCase):
    """自造类型行与收尾清理。"""

    async def setup_layer(self) -> None:
        """前置：派生自造类型键与收尾登记。"""
        await super().setup_layer()
        self.module_key = plain_code(self.ns.prefix, "mod")
        self._ids: ConcurrentStableList[int] = ConcurrentStableList()

    async def cleanup_layer(self) -> None:
        """后置：硬删自造类型行。"""
        for row_id in self._ids:
            await drop_scope_resource_type(self.session, row_id)
        await super().cleanup_layer()

    async def seed(self, *, kind: str = "probe", status: str = "enabled") -> int:
        """造一条自造资源类型行。

        Args:
            kind: 类型短名（拼在模块键之后）。
            status: 声明态。

        Returns:
            int: 记录主键。
        """
        row_id = await seed_scope_resource_type(
            self.session,
            resource_type_key=f"{self.module_key}.{kind}",
            status=status,
        )
        self._ids.add(row_id)
        return row_id

    def repo(self) -> ScopeResourceTypeRepository:
        """当前会话的仓储。

        Returns:
            ScopeResourceTypeRepository: 仓储实例。
        """
        return ScopeResourceTypeRepository(self.session)


class TestGetByKey(_ScopeResourceCase):
    """按类型标识取行。"""

    async def test_hit_and_miss(self) -> None:
        """命中返回该行（字段保真），未命中返回 None。"""
        await self.seed()

        row = await self.repo().get_by_key(f"{self.module_key}.probe")

        assert row is not None
        assert row.resource_type_key == f"{self.module_key}.probe"
        assert row.status == "enabled"
        assert await self.repo().get_by_key(f"{self.module_key}.absent") is None


class TestListDeclared(_ScopeResourceCase):
    """未退役全量。"""

    async def test_excludes_retired(self) -> None:
        """启用与停用都在清单里，退役行不出现。"""
        await self.seed(kind="live")
        await self.seed(kind="off", status="disabled")
        retired_id = await self.seed(kind="gone", status="retired")
        repo = self.repo()

        rows = await repo.list_declared()
        keys = [row.resource_type_key for row in rows]

        assert f"{self.module_key}.live" in keys
        assert f"{self.module_key}.off" in keys
        assert f"{self.module_key}.gone" not in keys
        retired = await repo.get_by_key(f"{self.module_key}.gone")
        assert retired is not None
        assert retired.id == retired_id
        assert [row.id for row in rows] == sorted(row.id for row in rows)


class TestFlush(_ScopeResourceCase):
    """写回会话。"""

    async def test_flush_persists_attribute_change(self) -> None:
        """直接改 ORM 属性后 `flush`，再取行即新值（事务边界由服务层提交）。"""
        await self.seed()
        repo = self.repo()
        row = await repo.get_by_key(f"{self.module_key}.probe")
        assert row is not None

        row.name = "探针改名"
        await repo.flush()

        refreshed = await repo.get_by_key(f"{self.module_key}.probe")
        assert refreshed is not None
        assert refreshed.name == "探针改名"

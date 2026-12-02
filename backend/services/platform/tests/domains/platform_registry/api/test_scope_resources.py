"""作用域资源类型运营面端点（Kiwi 3322）：清单、停用 / 恢复、幂等与非法输入。

口径：
- 运营面只改 `admin_status`（声明态 `status` 不动），`effective_status` 由两者派生；
- 每次写入后服务按库**整表重建**进程内视图，故用例收尾必须「删自造行 + 复位视图」，
  否则同进程后续用例会看到自造类型；
- 幂等：目标运营态与现值一致时不写库、不记审计（`disabled_at` 不变）。
"""

from __future__ import annotations

from datetime import datetime

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.models.platform.declaration import SysScopeResourceType
from bms_core.resource_scope import (
    register_scope_resource_types,
    reset_scope_resource_types,
    scope_resource_type_view,
)
from bms_core.resource_scope.base import ScopeResourceTypeRecord
from tests_support.cases import PlatformSessionCase
from tests_support.platform_registry import drop_scope_resource_type, seed_scope_resource_type

pytestmark = pytest.mark.kiwi_id(3322)

_API = "/api/v1/scope-resource-types"


class _ScopeResourceCase(PlatformSessionCase):
    """作用域资源类型端点用例构造（造自造类型 + 视图复位）。"""

    _saved: ConcurrentStableList[ScopeResourceTypeRecord]
    _ids: ConcurrentStableList[int]

    async def setup_layer(self) -> None:
        """前置：保存进程内视图快照（收尾原样恢复）。"""
        await super().setup_layer()
        self._saved = ConcurrentStableList(scope_resource_type_view().values())
        self._ids = ConcurrentStableList()
        self.resource_type_key = f"{self.ns.prefix}-topic"

    async def cleanup_layer(self) -> None:
        """后置：删自造行并复位进程内视图。"""
        for row_id in self._ids:
            await drop_scope_resource_type(self.session, row_id)
        reset_scope_resource_types()
        register_scope_resource_types(self._saved)
        await super().cleanup_layer()

    async def create_type(self, *, status: str = "enabled") -> int:
        """造一条自造类型并登记收尾清理。"""
        row_id = await seed_scope_resource_type(
            self.session,
            resource_type_key=self.resource_type_key,
            name="探针主题",
            status=status,
        )
        self._ids.add(row_id)
        return row_id


class TestScopeResourceListApi(_ScopeResourceCase):
    """运营面清单。"""

    async def test_list_contains_created_type(self) -> None:
        """清单包含自造类型（含已停用项，运营核对与恢复用）。"""
        await self.create_type()

        response = await self.http.get(_API)

        assert response.status_code == 200
        items = response.json()["data"]
        keys = [item["resource_type_key"] for item in items]
        assert self.resource_type_key in keys
        created = next(item for item in items if item["resource_type_key"] == self.resource_type_key)
        assert created["status"] == "enabled"
        assert created["effective_status"] == "enabled"


class TestScopeResourceWriteApi(_ScopeResourceCase):
    """运营态变更。"""

    async def test_disable_then_enable(self) -> None:
        """停用只切运营态、有效态同步；恢复后回到启用。"""
        await self.create_type()

        disabled = await self.http.patch(f"{_API}/{self.resource_type_key}", json={"admin_status": "disabled"})
        assert disabled.status_code == 200
        data = disabled.json()["data"]
        assert data["admin_status"] == "disabled"
        assert data["status"] == "enabled"
        assert data["effective_status"] == "disabled"

        enabled = await self.http.patch(f"{_API}/{self.resource_type_key}", json={"admin_status": "enabled"})
        assert enabled.json()["data"]["admin_status"] == "enabled"
        assert enabled.json()["data"]["effective_status"] == "enabled"

    async def test_repeated_disable_is_idempotent(self) -> None:
        """同值重复停用不写库（`disabled_at` 保持不变）。"""
        row_id = await self.create_type()
        first = await self.http.patch(f"{_API}/{self.resource_type_key}", json={"admin_status": "disabled"})
        assert first.status_code == 200

        stored = await self.session.get(SysScopeResourceType, row_id)
        assert stored is not None
        await self.session.refresh(stored)
        stamped: datetime | None = stored.disabled_at
        assert stamped is not None

        second = await self.http.patch(f"{_API}/{self.resource_type_key}", json={"admin_status": "disabled"})
        assert second.status_code == 200
        await self.session.refresh(stored)
        assert stored.disabled_at == stamped

    async def test_rejects_illegal_admin_status(self) -> None:
        """运营态取值非法 10001。"""
        await self.create_type()

        response = await self.http.patch(f"{_API}/{self.resource_type_key}", json={"admin_status": "retired"})

        assert response.status_code == 200
        assert response.json()["code"] == 10001

    async def test_rejects_retired_type(self) -> None:
        """已退役（声明态）类型不可停用 / 恢复。"""
        await self.create_type(status="retired")

        response = await self.http.patch(f"{_API}/{self.resource_type_key}", json={"admin_status": "disabled"})

        assert response.status_code == 200
        assert response.json()["code"] == 10001

    async def test_unknown_type_not_found(self) -> None:
        """未登记类型 404 + 10002。"""
        response = await self.http.patch(f"{_API}/{self.ns.prefix}-absent", json={"admin_status": "disabled"})

        assert response.status_code == 404
        assert response.json()["code"] == 10002

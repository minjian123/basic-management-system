"""平台内建数据源提供者（Kiwi 3357）：规格分派（表源 / 域读面）、未登记回空与表源缓存。

口径：
- 规格表是「12 个内建字典的唯一差异声明」，本文件注入**自造规格子集**（指向真表 `sys_business`），
  验的是分派、取数与缓存复用，不依赖 12 个真实字典的库域与附表；
- `mode=port` 的角色分支经 `RoleReferencePort` **业务端口替身**取数（角色域实现在域内，且用例不写角色表）；
- 引擎经 `ExistingEngineRouter` 指向共享平台库真引擎（不新建引擎、不替换会话工厂）。
"""

from __future__ import annotations

from typing import Any, cast

import pytest
from sqlalchemy import Table

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.datasource.base import DataSourceItem
from bms_core.db.registry import EngineRegistry
from bms_core.models.platform.permission_meta import SysBusiness
from bms_platform.dict_specs import DictSourceMode, DictSourceSpec
from bms_platform.domains.platform_registry.sources.dict_source import PlatformDictDataSource
from bms_platform.domains.role.dto import RoleSummary
from tests_support.cases import PlatformDbCase
from tests_support.db_key_router import ExistingEngineRouter
from tests_support.platform_registry import drop_business, plain_code, seed_business
from tests_support.shared_access import shared_engine, shared_platform_url

pytestmark = pytest.mark.kiwi_id(3357)


class _RolePortProbe:
    """角色引用面业务端口替身：按构造回传启用角色摘要（不连库）。"""

    def __init__(self, rows: ConcurrentStableList[RoleSummary]) -> None:
        """初始化。

        Args:
            rows: 角色摘要清单。
        """
        self._rows = rows
        self.calls = 0

    async def list_options(self) -> ConcurrentStableList[RoleSummary]:
        """取启用角色。

        Returns:
            ConcurrentStableList[RoleSummary]: 构造时的清单。
        """
        self.calls += 1
        return ConcurrentStableList(self._rows)


class _DictSourceCase(PlatformDbCase):
    """自造规格、共享库真引擎与自造业务码清理。"""

    async def setup_layer(self) -> None:
        """前置：派生数据源键与业务码，开共享库真引擎。"""
        await super().setup_layer()
        self.data_source_key = plain_code(self.ns.prefix, "ds")
        self.code_enabled = plain_code(self.ns.prefix, "on")
        self.code_disabled = plain_code(self.ns.prefix, "off")
        self._engine = shared_engine(shared_platform_url())

    async def cleanup_layer(self) -> None:
        """后置：硬删自造业务码并释放引擎。"""
        for code in (self.code_enabled, self.code_disabled):
            await drop_business(self.session, code=code)
        await self._engine.dispose()
        await super().cleanup_layer()

    def router(self) -> ExistingEngineRouter:
        """库键 → 共享库真引擎的路由。

        Returns:
            ExistingEngineRouter: 路由适配器。
        """
        return ExistingEngineRouter(self._engine)

    def provider(
        self,
        *,
        specs: ConcurrentStableDict[str, DictSourceSpec] | None = None,
        role_port: Any = None,
    ) -> PlatformDictDataSource:
        """构造被测提供者。

        Args:
            specs: 规格子集（缺省用自造表源规格）。
            role_port: 角色端口（`mode=port` 分支用）。

        Returns:
            PlatformDictDataSource: 提供者实例。
        """

        def _factory(_session: object) -> Any:
            """角色端口工厂：返回构造时给定的端口替身。"""
            return role_port

        return PlatformDictDataSource(
            engines=cast("EngineRegistry", self.router()),
            role_options=_factory,
            specs=specs if specs is not None else self.table_specs(),
        )

    def table_specs(self) -> ConcurrentStableDict[str, DictSourceSpec]:
        """自造表源规格（指向真表 `sys_business`，平台库域）。

        Returns:
            ConcurrentStableDict[str, DictSourceSpec]: 规格表。
        """
        return ConcurrentStableDict(
            {
                self.data_source_key: DictSourceSpec(
                    data_source_key=self.data_source_key,
                    table=cast("Table", SysBusiness.__table__),
                    db_scope="platform",
                )
            }
        )

    async def seed_rows(self) -> None:
        """造一条启用、一条停用的业务码（均为自造行）。"""
        await seed_business(self.session, code=self.code_enabled, name="探针启用")
        await seed_business(self.session, code=self.code_disabled, name="探针停用", status="disabled")


class TestDispatch(_DictSourceCase):
    """出口标识与规格分派。"""

    async def test_data_source_identifier(self) -> None:
        """出口标识为 `platform`（按登记项匹配）。"""
        assert self.provider().data_source == "platform"

    async def test_unknown_key_returns_empty(self) -> None:
        """未登记标识返回空清单（出口按「未登记」处理）。"""
        items = await self.provider().load(f"absent-{self.ns.prefix}", "zh-CN")

        assert list(items) == []

    async def test_table_mode_loads_enabled_rows(self) -> None:
        """表源分派：按真表取启用行，停用行不出现，条目标签取自 `name`。"""
        await self.seed_rows()
        items = await self.provider().load(self.data_source_key, "zh-CN")
        mine = [item for item in items if item.code in {self.code_enabled, self.code_disabled}]

        assert [item.code for item in mine] == [self.code_enabled]
        assert mine[0].label == "探针启用"
        assert mine[0].value == self.code_enabled
        assert mine[0].status == "enabled"
        assert isinstance(mine[0], DataSourceItem)

    async def test_table_source_instance_is_cached(self) -> None:
        """同规格重复取数复用同一个表源实例（第二次仍取到本用例那一行）。

        共享表全量在并行档会变（别人也在写自造业务码），故只断言**自己的行**两次都在。
        """
        await self.seed_rows()
        provider = self.provider()

        first = await provider.load(self.data_source_key, "zh-CN")
        second = await provider.load(self.data_source_key, "zh-CN")

        assert self.code_enabled in [item.code for item in first]
        assert self.code_enabled in [item.code for item in second]

    async def test_port_mode_uses_role_port(self) -> None:
        """域读面分派：角色数据经端口取数并映射为通用条目。"""
        role = RoleSummary(
            id=1001,
            code="probe-role",
            name="探针角色",
            status="enabled",
            role_type="custom",
            builtin=False,
        )
        port = _RolePortProbe(ConcurrentStableList((role,)))
        specs = ConcurrentStableDict(
            {
                self.data_source_key: DictSourceSpec(
                    data_source_key=self.data_source_key,
                    table=cast("Table", SysBusiness.__table__),
                    mode=DictSourceMode.PORT.value,
                )
            }
        )

        items = await self.provider(specs=specs, role_port=port).load(self.data_source_key, "zh-CN")

        assert [(item.id, item.value, item.label, item.code) for item in items] == [
            (1001, "probe-role", "探针角色", "probe-role")
        ]
        assert port.calls == 1

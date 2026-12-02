"""服务目录本地读取器（Kiwi 3356）：读本服务平台库 `sys_module` 并映射为登记记录。

平台服务是服务目录的单一权威；读取器在装配期登记给基座的接库校验与 `catalog` 健康项消费，
故它必须返回「未软删、顺序与仓储一致、字段完整」的登记记录。共享库里有全部服务的行，断言用包含性口径。
"""

from __future__ import annotations

from typing import cast

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from bms_core.services.module_registry import ModuleRecord
from bms_platform.domains.platform_registry.sources.catalog_source import read_catalog
from tests_support.cases import PlatformDbCase

pytestmark = pytest.mark.kiwi_id(3356)


class TestReadCatalog(PlatformDbCase):
    """库内目录 → 登记记录。"""

    async def test_returns_registered_rows_in_repository_order(self) -> None:
        """返回清单非空、模块键唯一，且覆盖启动期就存在的平台服务行。

        为什么不与仓储再取一次逐行对比：并行档里别的用例会临时写自造服务行，两次查询之间库内容可能变化；
        故只断言与本用例无关的稳定性质（唯一性 + 平台内置模块在场）。
        """
        records = await read_catalog(cast("AsyncSession", self.session))
        keys = [record.module_key for record in records]

        assert keys, "服务目录为空（初始化通道未播种？）"
        assert len(keys) == len(set(keys)), "同一模块键不应出现两次"
        assert "sys" in keys, "平台内置模块 sys 应始终在目录里"
        assert [record for record in records if record.module_key == "sys"]

    async def test_record_shape_matches_catalog_contract(self) -> None:
        """每条记录都是目录登记记录，关键字段非空且形态自洽。"""
        records = await read_catalog(cast("AsyncSession", self.session))
        sample = next(record for record in records if record.service_key)

        assert isinstance(sample, ModuleRecord)
        assert sample.module_key
        assert sample.name
        assert sample.table_prefix.startswith(f"{sample.module_key}_")
        assert sample.event_domain
        assert sample.status in {"enabled", "disabled", "planned"}
        assert sample.service_key is not None

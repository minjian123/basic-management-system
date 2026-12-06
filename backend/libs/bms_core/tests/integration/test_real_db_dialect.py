"""三库真库方言用例：初始化阶段建表播种后，在真实方言库上真连真读真写。

为什么单列一档：本仓并行档只连 PostgreSQL；MySQL / 达梦能否由**初始化阶段**建出结构并播种、
读写语义是否一致，只有真连库才能证明。CI 的 `integration-mysql` / `integration-postgres` /
`integration-dm8` 三档各跑一次，用 `-k <方言>` 选中本档类名（`TestMysqlRealDb` /
`TestPostgresRealDb` / `TestDm8RealDb`）。

用例**不自建库 / 不自建引擎 / 不建表**：三库由 CI 的 `ops.test_db` 建空库、由初始化阶段建表播种，
这里只经 `tests_support.shared_access.shared_dialect_session` 按方言读写（达梦走同步门面）。
"""

from __future__ import annotations

import pytest
from sqlalchemy.engine import make_url

from bms_core.core.exceptions import ConfigError
from bms_core.testing.case import FlowCase
from tests_support import real_db
from tests_support.shared_access import shared_platform_url

pytestmark = [pytest.mark.kiwi_id(3510), pytest.mark.integration]


class _RealDbCases(FlowCase):
    """真库方言公共用例（三个方言档共用同一套断言，差异归方言实现）。"""

    dialect = ""
    """本档期望的方言（后端名；与注入的连接串不符即跳过，避免在别档库里「假绿」）。"""

    async def setup_layer(self) -> None:
        """真库档前置：连接串缺失或方言不符即跳过（并行档只连 PostgreSQL）。"""
        await super().setup_layer()
        try:
            url = shared_platform_url()
        except ConfigError:
            pytest.skip("未配置真库连接串（BMS_TEST_DB_URL）：真库方言档由 CI 注入")
        backend = make_url(url).get_backend_name()
        if backend != self.dialect:
            pytest.skip(f"本档只跑 {self.dialect} 真库：当前注入的是 {backend}")

    async def test_seed_tenants_present(self) -> None:
        """种子租户落库且主键对齐（`demo` → 1001、`acme` → 2002）。"""
        await real_db.assert_seed_tenants()

    async def test_table_ownership_seeded(self) -> None:
        """表归属登记已在真库播种（启动期接库对账的输入）。"""
        await real_db.assert_table_ownership_seeded()

    async def test_service_catalog_seeded(self) -> None:
        """服务目录已在真库播种（平台库准备集 `seed_catalog=True`）。"""
        await real_db.assert_catalog_seeded()

    async def test_ordered_pagination(self) -> None:
        """按表名升序分页：首页行数与排序在方言侧一致。"""
        await real_db.assert_ordered_pagination()

    async def test_archive_database_ready(self) -> None:
        """归档库（第三库）独立存在且建出归档数据行表。"""
        await real_db.assert_archive_table_ready()

    async def test_write_rollback_leaves_no_row(self) -> None:
        """租户库写入后回滚不留痕（方言侧事务语义一致）。"""
        await real_db.assert_write_rollback_leaves_no_row()


class TestMysqlRealDb(_RealDbCases):
    """MySQL 真库档（`-k mysql`）。"""

    dialect = "mysql"


class TestPostgresRealDb(_RealDbCases):
    """PostgreSQL 真库档（`-k postgres`）。"""

    dialect = "postgresql"


class TestDm8RealDb(_RealDbCases):
    """达梦 DM8 真库档（`-k dm8`）。"""

    dialect = "dm"

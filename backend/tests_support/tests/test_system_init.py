"""全局初始化与生产库拓扑（T4，Kiwi 3550）。"""

from __future__ import annotations

import json
import os
import time

import pytest
from sqlalchemy import func, select

from bms_core.models.platform.archive import SysArchiveRecord
from bms_core.models.platform.user import SysUser
from bms_core.models.tenant.tenant import TENANT_KIND_PLATFORM, TENANT_STATUS_ACTIVE, SysTenant
from bms_core.models.tenant.tenant_module import SysTenantModule
from bms_core.testing.case import UnitCase
from bms_core.testing.shared_db import open_shared_session
from bms_txn.domains.txn.models.ledger import GlobalTxn
from tests_support import system_init
from tests_support.auth import TEST_SUBJECT
from tests_support.system_init import SystemInitError, database_url

pytestmark = pytest.mark.kiwi_id(3550)


class TestSystemInitTopology(UnitCase):
    """生产同构库拓扑准备、幂等与版本戳拒绝。"""

    async def test_topology_result_and_representative_databases(self) -> None:
        result = await system_init.prepare_system_databases_async(f"t4-{os.getpid()}-{time.time_ns()}")
        assert len(result.services) == 10
        assert list(result.tenants) == ["platform", "demo", "acme"]
        assert list(result.databases) == [
            "bms_test_platform",
            "bms_test_tenant_platform",
            "bms_test_tenant_demo",
            "bms_test_tenant_acme",
            "bms_test_archive",
        ]

        async with open_shared_session(database_url("platform")) as session:
            total_txn = (await session.execute(select(func.count()).select_from(GlobalTxn))).scalar_one()
            assert total_txn >= 0
        async with open_shared_session(database_url("tenant", "demo")) as session:
            user_id = (await session.execute(select(SysUser.id).where(SysUser.id == 1001))).scalar_one_or_none()
            assert user_id is not None
        async with open_shared_session(database_url("archive")) as session:
            total = (await session.execute(select(func.count()).select_from(SysArchiveRecord))).scalar_one()
            assert total >= 0
        async with open_shared_session(database_url("platform")) as session:
            platform_row = (
                await session.execute(
                    select(SysTenant).where(SysTenant.code == "platform", SysTenant.deleted_at.is_(None))
                )
            ).scalar_one_or_none()
            assert platform_row is not None
            assert platform_row.kind == TENANT_KIND_PLATFORM
            assert platform_row.status == TENANT_STATUS_ACTIVE
            base_modules = (
                (
                    await session.execute(
                        select(SysTenantModule.module_key).where(
                            SysTenantModule.mid == platform_row.id,
                            SysTenantModule.deleted_at.is_(None),
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(base_modules) > 0

    async def test_version_mismatch_rejected_with_rebuild_command(self) -> None:
        marker = self.workdir / "init.json"
        self.monkeypatch.setattr(system_init, "init_marker_path", lambda: marker)
        marker.write_text(json.dumps({"version": "stale-version"}), encoding="utf-8")
        with pytest.raises(SystemInitError) as exc_info:
            await system_init.prepare_system_databases_async(f"t4-mismatch-{time.time_ns()}")
        message = str(exc_info.value)
        assert "版本戳不符" in message
        assert "ops.test_db drop" in message

    async def test_missing_marker_with_existing_structure_rejected(self) -> None:
        marker = self.workdir / "absent-init.json"
        self.monkeypatch.setattr(system_init, "init_marker_path", lambda: marker)
        with pytest.raises(SystemInitError) as exc_info:
            await system_init.prepare_system_databases_async(f"t4-unknown-{time.time_ns()}")
        assert "版本戳未知" in str(exc_info.value)

    async def test_system_version_is_stable_across_absolute_paths(self) -> None:
        """版本戳按相对仓根路径哈希：同一内容换挂载根不变，内容变化才变。"""
        base = self.workdir / "版本戳"
        root_a = base / "根甲"
        root_b = base / "根乙"
        root_c = base / "根丙"
        for root, content in ((root_a, "print('v1')\n"), (root_b, "print('v1')\n"), (root_c, "print('v2')\n")):
            target = root / "backend" / "tests_support" / "shared_db.py"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        self.monkeypatch.setattr(system_init, "repo_root", lambda: root_a)
        first = system_init.system_version()
        self.monkeypatch.setattr(system_init, "repo_root", lambda: root_b)
        second = system_init.system_version()
        self.monkeypatch.setattr(system_init, "repo_root", lambda: root_c)
        third = system_init.system_version()
        assert first == second
        assert first != third

    async def test_force_rerun_is_idempotent(self) -> None:
        tenant_db_url = database_url("tenant", "demo")
        seeded_subject = select(func.count()).select_from(SysUser).where(SysUser.id == int(TEST_SUBJECT))
        async with open_shared_session(tenant_db_url) as session:
            before = (await session.execute(seeded_subject)).scalar_one()
        result = await system_init.prepare_system_databases_async(f"t4-force-{time.time_ns()}", force=True)
        async with open_shared_session(tenant_db_url) as session:
            after = (await session.execute(seeded_subject)).scalar_one()
        async with open_shared_session(database_url("platform")) as session:
            platform_count = (
                await session.execute(
                    select(func.count())
                    .select_from(SysTenant)
                    .where(SysTenant.code == "platform", SysTenant.deleted_at.is_(None))
                )
            ).scalar_one()
        # 共享租户库上并行用例会持续写入业务行，幂等锚定到初始化簇自持的种子主体与库拓扑。
        assert before == 1
        assert after == before
        assert platform_count == 1
        assert list(result.databases) == [
            "bms_test_platform",
            "bms_test_tenant_platform",
            "bms_test_tenant_demo",
            "bms_test_tenant_acme",
            "bms_test_archive",
        ]

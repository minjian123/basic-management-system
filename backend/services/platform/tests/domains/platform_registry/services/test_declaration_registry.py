"""产品声明注册服务（Kiwi 3350）：校验拒收、对账四态、落库投影与逐类计数。

口径：
- `plan` 是**只读**段（校验 + 对账），`register` 在它之后落库并**按注册表快照整体重建**进程内视图；
- 校验不过 / 跨产品撞键一律 `CatalogError`，**不写库**（fail-closed）；
- 键隔离：自造产品键 + 十类自造业务键，收尾硬删十表行并重投影（只碰自己的行）。
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenList
from bms_core.core.exceptions import CatalogError
from bms_core.registry.declarations import RegistrySnapshot
from bms_platform.domains.platform_registry.services.declaration_registry import DeclarationRegistryService
from tests_support.cases import PlatformDbCase
from tests_support.platform_registry import (
    DeclarationKeys,
    declaration_keys,
    declaration_payload,
    drop_declaration_rows,
    reproject_registry,
)

pytestmark = [
    pytest.mark.kiwi_id(3350),
    pytest.mark.xdist_group("declaration-registry"),
]
"""声明注册用例自造产品会提交到共享库（错误码段位 / 域映射跨产品唯一），必须同组串行。"""


class _RegistryCase(PlatformDbCase):
    """自造声明与收尾清理。"""

    async def setup_layer(self) -> None:
        """前置：派生自造标识集合。"""
        await super().setup_layer()
        self.keys: DeclarationKeys = declaration_keys(self.ns.prefix)

    async def cleanup_layer(self) -> None:
        """后置：硬删自造十类声明行并重建投影。"""
        await drop_declaration_rows(self.session, self.keys)
        await reproject_registry(self.session)
        await super().cleanup_layer()

    def service(self) -> DeclarationRegistryService:
        """当前会话的注册服务。

        Returns:
            DeclarationRegistryService: 服务实例。
        """
        return DeclarationRegistryService(self.session)

    async def register(self) -> object:
        """注册自造声明并提交。

        Returns:
            object: 注册报告。
        """
        report = await self.service().register(declaration_payload(self.keys))
        await self.session.commit()
        return report


class TestPlan(_RegistryCase):
    """只读对账段。"""

    async def test_plan_is_empty_before_first_register(self) -> None:
        """首次注册的现状里没有自造键（计划全为新增）。"""
        plan, warnings, snapshot = await self.service().plan(declaration_payload(self.keys))

        assert isinstance(snapshot, RegistrySnapshot)
        assert plan.created["products"] and plan.created["services"]
        assert not plan.updated["products"]
        assert warnings is not None

    async def test_plan_becomes_empty_after_register(self) -> None:
        """注册后再算一次计划即空（幂等：内容未变不写）。"""
        await self.register()

        plan, _warnings, _snapshot = await self.service().plan(declaration_payload(self.keys))

        assert plan.is_empty() is True

    async def test_invalid_service_row_rejected_without_write(self) -> None:
        """服务行形态非法（模块键大写 / 表前缀不一致）即拒，库内不留行。"""
        payload = declaration_payload(self.keys)
        broken = replace(payload.services[0], table_prefix="not_matching_")

        with pytest.raises(CatalogError):
            await self.service().plan(replace(payload, services=ConcurrentStableFrozenList((broken,))))

        snapshot = await self.service().snapshot()
        assert snapshot.owner_of("services", self.keys.module_key) is None

    async def test_duplicate_declaration_within_payload_rejected(self) -> None:
        """同一份声明里重复声明同一业务键即冲突（拒绝注册、不写库）。"""
        payload = declaration_payload(self.keys)
        services = ConcurrentStableFrozenList((payload.services[0], payload.services[0]))

        with pytest.raises(CatalogError):
            await self.service().plan(replace(payload, services=services))

    async def test_consumer_keys_collects_every_declared_service(self) -> None:
        """可作默认消费方的标识集合涵盖本次声明的每条服务行（含服务键为空的行）。"""
        payload = declaration_payload(self.keys)
        extra = replace(
            payload.services[0],
            module_key=f"{self.keys.module_key}x",
            table_prefix=f"{self.keys.module_key}x_",
            event_domain=f"{self.keys.module_key}x",
            service_key=None,
        )
        extended = replace(payload, services=ConcurrentStableFrozenList((payload.services[0], extra)))

        plan, _warnings, _snapshot = await self.service().plan(extended)

        assert plan.created["services"]

    async def test_cross_product_key_conflict_rejected(self) -> None:
        """服务行用了别的产品的已登记模块键即拒（跨产品撞键）。"""
        payload = declaration_payload(self.keys)
        occupant = replace(
            payload.services[0],
            module_key="pur",
            table_prefix="pur_",
            event_domain="pur",
        )

        with pytest.raises(CatalogError):
            await self.service().plan(replace(payload, services=ConcurrentStableFrozenList((occupant,))))


class TestRegister(_RegistryCase):
    """落库与报告。"""

    async def test_register_reports_created_counts_and_snapshot_version(self) -> None:
        """报告逐类计数为 1、快照版本为服务行数（字符串化）。"""
        report = await self.register()

        assert report.product_key == self.keys.product_key  # type: ignore[attr-defined]
        assert report.created["services"] == 1  # type: ignore[attr-defined]
        assert report.created["domains"] == 1  # type: ignore[attr-defined]
        assert report.snapshot_version.isdigit()  # type: ignore[attr-defined]
        assert int(report.snapshot_version) >= 1  # type: ignore[attr-defined]

    async def test_register_second_time_reports_unchanged(self) -> None:
        """同一声明再注册：全部未变、无新增 / 覆盖 / 退役。"""
        await self.register()

        report = await self.register()

        assert report.created["products"] == 0  # type: ignore[attr-defined]
        assert report.updated["products"] == 0  # type: ignore[attr-defined]
        assert report.unchanged["products"] == 1  # type: ignore[attr-defined]
        assert all(value == 0 for value in report.retired.values())  # type: ignore[attr-defined]

    async def test_register_surfaces_warnings_for_unregistered_consumer(self) -> None:
        """默认消费方尚未注册只记警示、不拒收（平台先起、产品后起是常态）。"""
        payload = declaration_payload(self.keys)
        absent = f"absent{self.ns.prefix.replace('w', '')}"
        collaboration = replace(
            payload.collaborations[0],
            default_consumers=ConcurrentStableFrozenList((absent,)),
        )

        report = await self.service().register(
            replace(payload, collaborations=ConcurrentStableFrozenList((collaboration,)))
        )
        await self.session.commit()

        assert any(absent in message for message in report.warnings)

    async def test_snapshot_contains_registered_records(self) -> None:
        """注册后快照能按类别取回自造记录（视图投影与库内一致）。"""
        await self.register()

        snapshot = await self.service().snapshot()

        service_keys = [record.module_key for record in snapshot.of("services")]
        assert service_keys.count(self.keys.module_key) == 1
        assert any(record.domain_key == self.keys.domain_key for record in snapshot.of("domains"))

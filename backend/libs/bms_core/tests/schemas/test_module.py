"""服务目录与带参快照契约（Kiwi 2704）：模块登记记录、产品 / 能力 / 资源类型三段与快照响应。

为什么钉住：这份契约是前端「按注册表快照装载」的唯一数据面——`tenant_base` 派生标记决定租户侧
是否恒开通模块，`kind` 决定前端按「业务域 + 种类」取址，`status` 是**有效态**（声明态与运营态同时启用）。
三项快照段与模块本体的区别是「按 `with` 声明下发」，未声明的段必须是空数组而不是缺字段，
否则前端要么整页报错、要么把「没请求」误读成「没有数据」。
"""

# pyright: reportArgumentType=false

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.schemas.module import (
    CatalogSnapshotResponse,
    CollaborationSnapshotItem,
    ModuleResponse,
    ProductSnapshotItem,
    ScopeResourceTypeSnapshotItem,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2704)


def _module(**overrides: object) -> ModuleResponse:
    """构造一条模块登记记录。

    Args:
        **overrides: 覆盖项。

    Returns:
        ModuleResponse: 模块登记记录。
    """
    fields: ConcurrentStableDict[str, object] = ConcurrentStableDict[str, object](
        {
            "module_key": "bms.core",
            "service_key": "platform",
            "name": "平台核心",
            "table_prefix": "sys_",
            "business_code": None,
            "errcode_segment": None,
            "event_domain": "core",
            "service_group": "platform",
            "build_batch": 1,
            "service_version": "1.0.0",
            "contract_version": "1.0.0",
            "product_key": None,
            "status": "enabled",
        }
    )
    for key, value in overrides.items():
        fields.set(key, value)
    return ModuleResponse.model_validate(dict(fields))


class TestModuleRecord(UnitCase):
    """模块登记记录：派生标记与必填标识。"""

    async def test_tenant_base_defaults_false(self) -> None:
        """`tenant_base` 缺省 False（平台模块是否恒开通由注册表显式声明，不默认放开）。"""
        assert _module().tenant_base is False

    async def test_tenant_base_can_be_declared(self) -> None:
        """声明为恒开通后原样下发（租户服务据此跳过开通校验）。"""
        assert '"tenant_base":true' in _module(tenant_base=True).model_dump_json()

    async def test_module_key_is_required(self) -> None:
        """模块标识必填（快照按标识索引，缺失即无法装载）。"""
        with pytest.raises(ValidationError):
            ModuleResponse.model_validate(
                {
                    "service_key": None,
                    "name": "x",
                    "table_prefix": "x_",
                    "business_code": None,
                    "errcode_segment": None,
                    "event_domain": "x",
                    "service_group": "x",
                    "build_batch": 1,
                    "service_version": "1.0.0",
                    "contract_version": "1.0.0",
                    "product_key": None,
                    "status": "enabled",
                }
            )


class TestSnapshotItems(UnitCase):
    """三段快照条目：关键字段与「不外泄」口径。"""

    async def test_product_item(self) -> None:
        """产品段只含产品键 / 名称 / 状态，不含构建期信息（`frontend_package_source` 不外泄）。"""
        item = ProductSnapshotItem(product_key="biz", name="企业运营", status="enabled")

        assert "frontend_package_source" not in ProductSnapshotItem.model_json_schema()["properties"]
        assert item.product_key == "biz"

    async def test_collaboration_item_has_no_path(self) -> None:
        """能力段不含服务内部路径与授权信息（不向浏览器暴露内部路由）。"""
        item = CollaborationSnapshotItem(
            name="biz.user.read",
            domain="user",
            kind="read",
            product_key="biz",
            frontend_prefix="/biz",
            contract_version="1.0.0",
            status="enabled",
            replacement=None,
        )

        assert "path" not in CollaborationSnapshotItem.model_json_schema()["properties"]
        assert item.replacement is None

    async def test_scope_resource_type_item(self) -> None:
        """资源类型段：声明版本与运营态分开下发（便于定位是产品停用还是平台停用）。"""
        item = ScopeResourceTypeSnapshotItem(
            resource_type_key="biz.order",
            name="订单",
            name_pattern="^[a-z]+$",
            max_length=64,
            retention_days=30,
            removal_policy="archive",
            product_key="biz",
            status="disabled",
            admin_status="enabled",
            declaration_version=2,
        )

        assert item.status == "disabled"
        assert item.admin_status == "enabled"


class TestSnapshot(UnitCase):
    """带参快照响应：未声明段为空数组，模块本体恒下发。"""

    async def test_undeclared_segments_are_empty_arrays(self) -> None:
        """未声明的段为空数组（不是缺字段，也不是 `null`）。"""
        snapshot = CatalogSnapshotResponse(
            modules=ConcurrentStableList([_module()]),
            products=ConcurrentStableList(),
            collaborations=ConcurrentStableList(),
            resource_types=ConcurrentStableList(),
            snapshot_version="1",
            warnings=ConcurrentStableList[str](["产品声明未装载"]),
        )

        assert len(snapshot.products) == 0
        assert snapshot.snapshot_version == "1"
        assert snapshot.model_dump_json().endswith('"warnings":["产品声明未装载"]}')

    async def test_warnings_is_collection(self) -> None:
        """降级提示落集合类，逐条下发（不静默吞掉装载问题）。"""
        snapshot = CatalogSnapshotResponse(
            modules=ConcurrentStableList(),
            products=ConcurrentStableList(),
            collaborations=ConcurrentStableList(),
            resource_types=ConcurrentStableList(),
            snapshot_version="1",
            warnings=ConcurrentStableList[str](),
        )

        assert isinstance(snapshot.warnings, ConcurrentStableList)
        assert len(snapshot.modules) == 0

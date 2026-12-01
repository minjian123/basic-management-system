"""端口适配器（Kiwi 3170）：四个适配器只做形状转换，不含业务规则。

适配器把基座能力（平台库元数据仓储 / 选项集注册表 / 字段权限求值器 / 角色读面）适配为本域
`Protocol`。本用例验证「委托不越权」「条目形状稳定」「多角色收窄项按字段分桶」三项契约。
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableFrozenList,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.models.platform.menu_form import SysField, SysForm
from bms_core.models.platform.permission_meta import SysBusiness
from bms_core.optionset.base import OptionItem
from bms_core.optionset.local import LocalOptionSetRegistry
from bms_core.optionset.manifest import ManifestOptionSet, OptionSetRecord
from bms_core.permission.field import BaseFieldPermissionProvider, FieldPermission
from bms_core.registry.forms import FormRecord, FormRegistry
from bms_platform.domains.form_design.repositories.adapters import (
    FieldPermissionAdapter,
    OptionSetAdapter,
    PlatformMetadataAdapter,
    RoleQueryAdapter,
)
from bms_platform.domains.form_design.repositories.metadata import MetadataRepository
from tests_support.cases import PlatformDualDbCase

pytestmark = pytest.mark.kiwi_id(3170)

_OPTION_SET_KEY = "bms.form_design.test.status"
"""本用例独占的选项集标识（不与他人登记冲突）。"""


class _MetadataModels:
    """平台库三表模型集合（装配面注入的同形结构）。"""

    business = SysBusiness
    form = SysForm
    field = SysField


class _FieldPermissionProvider(BaseFieldPermissionProvider):
    """字段权限求值替身：按构造清单原样回带（合并逻辑归适配器）。"""

    auto_register = False

    def __init__(self, permissions: ConcurrentStableFrozenList[FieldPermission]) -> None:
        """初始化。

        Args:
            permissions: 收窄项清单。
        """
        self._permissions = permissions

    async def resolve(
        self, *, role_ids: ConcurrentStableSet[int], form_ids: ConcurrentStableSet[int]
    ) -> ConcurrentStableList[FieldPermission]:
        """回带构造时给定的收窄项。

        Args:
            role_ids: 角色集（替身忽略）。
            form_ids: 表单集（替身忽略）。

        Returns:
            ConcurrentStableList[FieldPermission]: 收窄项。
        """
        del role_ids, form_ids
        return ConcurrentStableList(self._permissions)


@dataclass(frozen=True)
class _RoleSummary:
    """角色摘要替身（只带适配器用到的两个属性）。"""

    id: int
    role_type: str


class _RoleReader:
    """角色读面替身：按构造清单回带摘要。"""

    def __init__(self, summaries: ConcurrentStableFrozenList[_RoleSummary]) -> None:
        """初始化。

        Args:
            summaries: 角色摘要清单。
        """
        self._summaries = summaries

    async def list_by_user(self, user_id: int) -> ConcurrentStableList[_RoleSummary]:
        """回带构造时给定的摘要。

        Args:
            user_id: 用户主键（替身忽略）。

        Returns:
            ConcurrentStableList[_RoleSummary]: 角色摘要。
        """
        del user_id
        return ConcurrentStableList(self._summaries)


class TestPlatformMetadataAdapter(PlatformDualDbCase):
    """元数据适配器：委托平台库仓储。"""

    def _adapter(self, registry: FormRegistry) -> PlatformMetadataAdapter:
        """构造适配器（内部委托真元数据仓储）。

        Args:
            registry: 表单标识清单。

        Returns:
            PlatformMetadataAdapter: 适配器实例。
        """
        repository = MetadataRepository(self.platform_session, registry=registry, models=_MetadataModels())
        return PlatformMetadataAdapter(repository)

    async def test_delegates_load(self) -> None:
        """命中时原样回快照（含表单主键与物理表名）。"""
        form_code = self.slug("adapt")
        business_id = await self.create_business(suffix="adapt", code=form_code)
        form = await self.create_form(business_id=business_id)
        adapter = self._adapter(
            FormRegistry(records=ConcurrentStableList((FormRecord(form_key=form_code, table="sys_role", name="角色"),)))
        )

        snapshot = await adapter.load(form_code)

        assert snapshot is not None
        assert (snapshot.form_id, snapshot.table_name) == (int(form.id), "sys_role")

    async def test_returns_none_for_unknown(self) -> None:
        """未登记业务码原样回 None（适配器不吞结果）。"""
        adapter = self._adapter(FormRegistry(records=ConcurrentStableList()))

        assert await adapter.load(self.slug("absent")) is None


class TestOptionSetAdapter(PlatformDualDbCase):
    """选项集适配器：注册表条目转契约形状。"""

    def _adapter(self) -> OptionSetAdapter:
        """登记本用例的选项集并构造适配器。

        Returns:
            OptionSetAdapter: 适配器实例。
        """
        registry = LocalOptionSetRegistry()
        registry.register(
            ManifestOptionSet(
                OptionSetRecord(
                    option_set_key=_OPTION_SET_KEY,
                    name="测试状态",
                    items=ConcurrentStableFrozenList(
                        (
                            OptionItem(value="enabled", label="启用", sort=1),
                            OptionItem(
                                value="disabled",
                                label="停用",
                                label_key="status.disabled",
                                color="red",
                                disabled=True,
                                sort=2,
                            ),
                        )
                    ),
                )
            )
        )
        return OptionSetAdapter(registry)

    async def test_registered_and_resolved(self) -> None:
        """已登记为真、未登记为假。"""
        adapter = self._adapter()

        assert adapter.is_registered(_OPTION_SET_KEY) is True
        assert adapter.is_registered("bms.not.registered") is False

    async def test_items_carry_optional_fields(self) -> None:
        """条目带 `value` / `label` / `sort`，可选字段有值才出现。"""
        items = self._adapter().resolve_items(_OPTION_SET_KEY)

        assert [dict(item) for item in items] == [
            {"value": "enabled", "label": "启用", "sort": 1},
            {
                "value": "disabled",
                "label": "停用",
                "labelKey": "status.disabled",
                "color": "red",
                "disabled": True,
                "sort": 2,
            },
        ]


class TestFieldPermissionAdapter(PlatformDualDbCase):
    """字段权限适配器：多角色收窄项按字段分桶。"""

    async def test_groups_narrowing_by_field(self) -> None:
        """同字段多条收窄项归入同一桶，字段间互不影响。"""
        provider = _FieldPermissionProvider(
            ConcurrentStableFrozenList(
                (
                    FieldPermission(form_id=1, field_key="a", visible=False, editable=True),
                    FieldPermission(form_id=1, field_key="a", visible=True, editable=False),
                    FieldPermission(form_id=1, field_key="b", visible=True, editable=True),
                )
            )
        )

        resolved = await FieldPermissionAdapter(provider).resolve(form_id=1, role_ids=ConcurrentStableList((1, 2)))

        assert list(resolved) == ["a", "b"]
        assert [dict(item) for item in resolved.get("a") or ConcurrentStableFrozenList()] == [
            {"visible": False, "editable": True},
            {"visible": True, "editable": False},
        ]
        assert [dict(item) for item in resolved.get("b") or ConcurrentStableFrozenList()] == [
            {"visible": True, "editable": True}
        ]

    async def test_empty_narrowing(self) -> None:
        """无收窄项时回空映射（全开语义）。"""
        resolved = await FieldPermissionAdapter(_FieldPermissionProvider(ConcurrentStableFrozenList())).resolve(
            form_id=1, role_ids=ConcurrentStableList()
        )

        assert not resolved


class TestRoleQueryAdapter(PlatformDualDbCase):
    """角色集适配器：摘要转 `(role_type, role_id)`。"""

    async def test_converts_summaries(self) -> None:
        """按插入序转成类型与主键二元组。"""
        adapter = RoleQueryAdapter(
            _RoleReader(
                ConcurrentStableFrozenList(
                    (
                        _RoleSummary(id=7, role_type="custom"),
                        _RoleSummary(id=3, role_type="system"),
                    )
                )
            )
        )

        pairs = await adapter.roles_of_user(1)

        assert list(pairs) == [("custom", 7), ("system", 3)]

    async def test_empty_roles(self) -> None:
        """无角色时回空（调用方据此走租户 / 平台层级）。"""
        adapter = RoleQueryAdapter(_RoleReader(ConcurrentStableFrozenList()))

        assert not await adapter.roles_of_user(1)

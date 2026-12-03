"""platform 权限只读契约：字段口径、默认值与非法值拒收。

两侧同源——identity 取的是 platform 内部权限端点的**原始数据**，在本地跑基座引擎。契约一旦放宽
（例如允许 `perm_type` 任意字符串），本地引擎会按未知授权类型静默忽略，表现为「明明授权了却没有
权限」，故非法值一律拒收。
"""

# 负向契约：故意缺必填字段构造模型，验证一律拒收（缺参数正是被测行为）
# pyright: reportCallIssue=false

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_identity.schemas.permission import (
    PlatformPermissionDataScope,
    PlatformPermissionField,
    PlatformPermissionGrant,
    PlatformPermissionMetadata,
    PlatformPermissionSubject,
)
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3448)


class TestSubjectContract(ServiceUnitCase):
    """按用户取回的聚合输入。"""

    async def test_defaults_are_empty_collections(self) -> None:
        """五个集合字段缺省为空集合（角色 / 授权 / 数据范围 / 字段收窄都没有 = 无任何权限）。"""
        subject = PlatformPermissionSubject()

        assert list(subject.role_ids) == []
        assert dict(subject.role_types) == {}
        assert list(subject.grants) == []
        assert list(subject.data_scope_rules) == []
        assert list(subject.field_perms) == []

    async def test_parses_platform_payload(self) -> None:
        """平台侧载荷（主键字符串化、嵌套列表）原样解析。"""
        subject = PlatformPermissionSubject.model_validate(
            {
                "role_ids": ["1001", 2002],
                "role_types": {"1001": "builtin", "2002": "custom"},
                "grants": [{"perm_type": "menu", "target_id": "3003"}],
                "data_scope_rules": [{"data_source_key": "4004", "policy_type": "select", "config": [{"a": 1}]}],
                "field_perms": [{"form_id": "5005", "field_key": "name", "visible": False, "editable": False}],
            }
        )

        assert list(subject.role_ids) == [1001, 2002]
        assert subject.role_types["2002"] == "custom"
        assert subject.grants[0].target_id == 3003
        assert subject.data_scope_rules[0].config[0]["a"] == 1
        assert subject.field_perms[0].visible is False

    async def test_grant_requires_fields(self) -> None:
        """授权行缺 `perm_type` / `target_id` 一律拒收。"""
        with pytest.raises(ValidationError):
            PlatformPermissionGrant(target_id="1")
        with pytest.raises(ValidationError):
            PlatformPermissionGrant(perm_type="menu")

    async def test_field_permission_requires_switches(self) -> None:
        """字段收窄项的两枚开关必填（缺省即拒，不默认全开）。"""
        with pytest.raises(ValidationError):
            PlatformPermissionField(form_id="1", field_key="name")


class TestMetadataContract(ServiceUnitCase):
    """权限元数据索引。"""

    async def test_defaults(self) -> None:
        """版本缺省 0、两张索引缺省为空。"""
        metadata = PlatformPermissionMetadata()

        assert metadata.version == 0
        assert dict(metadata.menu_forms) == {}
        assert dict(metadata.permission_codes) == {}

    async def test_parses_indexes(self) -> None:
        """菜单 → 表单列表与权限码主键 → 权限码原样保留。"""
        metadata = PlatformPermissionMetadata.model_validate(
            {"version": 7, "menu_forms": {"1": [10, 11]}, "permission_codes": {"2": "session:query"}}
        )

        assert metadata.version == 7
        assert list(metadata.menu_forms["1"]) == [10, 11]
        assert metadata.permission_codes["2"] == "session:query"

    async def test_menu_forms_rejects_non_numeric(self) -> None:
        """菜单 → 表单列表的元素必须是整数主键（字符串会让本地索引键错位）。"""
        with pytest.raises(ValidationError):
            PlatformPermissionMetadata.model_validate({"menu_forms": {"1": ["not-a-number"]}})


class TestDataScopeContract(ServiceUnitCase):
    """数据范围规则行。"""

    async def test_config_defaults_to_empty(self) -> None:
        """规则行缺省为空集合（策略求值器按空规则处理）。"""
        rule = PlatformPermissionDataScope(data_source_key="1", policy_type="region")

        assert list(rule.config) == []

    async def test_requires_key_and_policy(self) -> None:
        """字典类型主键与策略类型必填。"""
        with pytest.raises(ValidationError):
            PlatformPermissionDataScope(policy_type="select")

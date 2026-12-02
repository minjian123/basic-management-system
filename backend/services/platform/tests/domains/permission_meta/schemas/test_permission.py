"""权限内部契约（Kiwi 3212）：失效请求与结果、聚合输入五段、元数据索引。

两条只读出口供 identity 侧「经契约取数」：返回的是**原始数据**（角色 / 类型 / 授权 / 数据范围 /
字段收窄）与元数据索引，算法仍在各服务进程内的基座引擎里跑——故契约字段一律有缺省，未命中即空集合，
调用方不需要为「查无此人」特判。
"""

# pyright: reportArgumentType=false
# 理由：契约用例刻意用「字面量映射 / 字符串化雪花主键」构造入参——静态类型拒绝这些形态，而它们正是运行期
# 校验要拦的边界（口径同第 70 批契约用例）。

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_platform.domains.permission_meta.schemas.permission import (
    PermissionDataScopeItem,
    PermissionFieldItem,
    PermissionGrantItem,
    PermissionInvalidateRequest,
    PermissionInvalidateResult,
    PermissionMetadataResult,
    PermissionSubjectRequest,
    PermissionSubjectResult,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3212)


class TestInvalidateContracts(PlatformUnitCase):
    """快照失效请求与结果。"""

    async def test_request_defaults_to_full_tenant(self) -> None:
        """用户清单缺省为空（空 = 全租户版本 +1）。"""
        request = PermissionInvalidateRequest()

        assert isinstance(request.user_ids, ConcurrentStableList)
        assert not request.user_ids

    async def test_request_accepts_user_ids(self) -> None:
        """可指定受影响用户（入参字符串化，模型内落整型）。"""
        request = PermissionInvalidateRequest(user_ids=ConcurrentStableList(["1001", "1002"]))

        assert list(request.user_ids) == [1001, 1002]

    async def test_result_requires_version(self) -> None:
        """结果为递增后的版本号（必填）。"""
        assert PermissionInvalidateResult(version=7).version == 7
        with pytest.raises(ValidationError):
            PermissionInvalidateResult.model_validate({})


class TestSubjectContracts(PlatformUnitCase):
    """按用户取聚合输入的请求与结果。"""

    async def test_request_requires_user(self) -> None:
        """用户主键必填（入参字符串化，模型内落整型）。"""
        assert PermissionSubjectRequest(user_id="1001").user_id == 1001
        with pytest.raises(ValidationError):
            PermissionSubjectRequest.model_validate({})

    async def test_result_defaults_are_empty(self) -> None:
        """五段缺省全空（未知用户返回空聚合输入，不透 null）。"""
        result = PermissionSubjectResult()

        assert not result.role_ids
        assert not result.role_types
        assert not result.grants
        assert not result.data_scope_rules
        assert not result.field_perms
        assert isinstance(result.role_types, ConcurrentStableDict)

    async def test_grant_item_requires_type_and_target(self) -> None:
        """授权行两字段必填。"""
        grant = PermissionGrantItem(perm_type="menu", target_id="9")

        assert grant.perm_type == "menu"
        assert grant.target_id == 9
        with pytest.raises(ValidationError):
            PermissionGrantItem.model_validate({"perm_type": "menu"})

    async def test_data_scope_item_defaults_empty_config(self) -> None:
        """数据范围规则的可选配置缺省空集合（原样交策略求值器解析）。"""
        rule = PermissionDataScopeItem(data_source_key="dept", policy_type="select")

        assert not rule.config
        assert isinstance(rule.config, ConcurrentStableList)

    async def test_field_item_requires_all_four(self) -> None:
        """字段收窄项四字段必填（未列出即全开，故可见 / 可编辑必须显式）。"""
        item = PermissionFieldItem(form_id="9", field_key="name", visible=False, editable=False)

        assert item.visible is False
        assert item.editable is False
        with pytest.raises(ValidationError):
            PermissionFieldItem.model_validate({"form_id": "9", "field_key": "name", "visible": True})


class TestMetadataContracts(PlatformUnitCase):
    """权限元数据索引。"""

    async def test_defaults_are_empty(self) -> None:
        """两类索引缺省为空（版本必填）。"""
        metadata = PermissionMetadataResult(version=3)

        assert metadata.version == 3
        assert not metadata.menu_forms
        assert not metadata.permission_codes
        assert isinstance(metadata.menu_forms, ConcurrentStableDict)

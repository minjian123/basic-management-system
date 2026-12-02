"""权限内部端点（Kiwi 3204）：快照失效、按用户取聚合输入、元数据索引、服务令牌。

三条路由一律按**能力分配记录**判定（能力名 `platform.permission_meta.*`），故服务令牌的 `domains` claim
必须带上 `permission_meta` 域；用户票据与匿名客户端一律拒。只读出口返回的是**原始数据**（算法仍在各服务
进程内的基座引擎里跑），故断言看字段结构与本用例自造的角色行，不看「算好的结果」。
"""

# pyright: reportPrivateUsage=false
# 理由：内部契约的两个映射助手（`_to_subject_result` / `_to_metadata_result`）是纯转换函数，没有公开入口；
# 端点用例覆盖真实链路后，字段级分支（未命中回空聚合 / 五段齐全 / 两张索引）只能直调验证。

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.permission.field import FieldPermission
from bms_core.permission.sources import (
    DataScopeRule,
    PermissionGrant,
    PermissionMetadata,
    PermissionSubjectData,
)
from bms_platform.domains.permission_meta.api.permission import _to_metadata_result, _to_subject_result
from tests_support.cases import PlatformDualSessionCase, PlatformUnitCase
from tests_support.service_token import service_client

pytestmark = pytest.mark.kiwi_id(3204)

_API = "/api/v1/platform/internal/permissions"
_ABSENT_ID = 9_000_000_000_000_000_001


class TestInvalidateEndpoint(PlatformDualSessionCase):
    """权限快照失效（版本 +1，可指定用户）。"""

    async def test_invalidate_full_tenant_and_users(self) -> None:
        """全租户失效与指定用户失效都返回递增后的版本号。

        `platform.permission_meta.invalidate` 的基线授予方是产品侧（`default_consumers = ["mdm"]`），
        平台自身服务（identity）不在授予范围内——故这里按登记表用 mdm 服务身份调用。
        """
        user = await self.create_user(suffix="perm-inv")

        async with service_client(self.app, "mdm", domains=("permission_meta",)) as client:
            full = await client.post(f"{_API}/invalidate", json={})
            partial = await client.post(f"{_API}/invalidate", json={"user_ids": [str(user.id)]})

        assert full.status_code == 200
        assert isinstance(full.json()["data"]["version"], int)
        assert partial.json()["data"]["version"] >= full.json()["data"]["version"]

    async def test_invalidate_rejects_user_token(self) -> None:
        """用户票据不得访问内部端点（401 / 403）。"""
        response = await self.http.post(f"{_API}/invalidate", json={})

        assert response.status_code in (401, 403)


class TestSubjectEndpoint(PlatformDualSessionCase):
    """按用户取聚合输入（角色 / 类型 / 授权 / 数据范围 / 字段收窄）。"""

    async def test_subject_returns_own_role(self) -> None:
        """命中用户：角色集合含本用例分配的角色，角色类型字典按主键字符串化。"""
        user = await self.create_user(suffix="perm-sub")
        role = await self.create_role(suffix="perm-sub")
        await self.create_user_role(role_id=int(role.id), user_id=int(user.id))

        async with service_client(self.app, "identity", domains=("permission_meta",)) as client:
            response = await client.post(f"{_API}/subject", json={"user_id": str(user.id)})

        data = response.json()["data"]
        assert str(role.id) in data["role_ids"]
        assert data["role_types"][str(role.id)] == role.role_type

    async def test_subject_absent_user_returns_empty_aggregate(self) -> None:
        """未命中用户：返回五段齐全的空聚合（不透 null）。"""
        async with service_client(self.app, "identity", domains=("permission_meta",)) as client:
            response = await client.post(f"{_API}/subject", json={"user_id": str(_ABSENT_ID)})

        data = response.json()["data"]
        assert not data["role_ids"]
        assert not data["grants"]
        assert not data["data_scope_rules"]
        assert not data["field_perms"]


class TestMetadataEndpoint(PlatformDualSessionCase):
    """权限元数据索引（菜单 → 表单、权限码 id → 权限码）。"""

    async def test_metadata_returns_indexes(self) -> None:
        """返回版本号与两类索引（平台库有菜单数据，故索引可为空但不报错）。"""
        async with service_client(self.app, "identity", domains=("permission_meta",)) as client:
            response = await client.get(f"{_API}/metadata", params={"locale": "zh-CN"})

        data = response.json()["data"]
        assert isinstance(data["version"], int)
        assert isinstance(data["menu_forms"], dict)
        assert isinstance(data["permission_codes"], dict)

    async def test_metadata_rejects_user_token(self) -> None:
        """用户票据不得读取只读出口（401 / 403）。"""
        response = await self.http.get(f"{_API}/metadata")

        assert response.status_code in (401, 403)


class TestContractMapping(PlatformUnitCase):
    """内部契约映射（纯转换函数：未命中回空聚合、五段齐全、两张索引）。"""

    async def test_subject_mapping_of_absent_data(self) -> None:
        """未命中用户：返回五段齐全的空聚合（不透 null）。"""
        result = _to_subject_result(None)

        assert not result.role_ids
        assert not result.role_types
        assert not result.grants
        assert not result.data_scope_rules
        assert not result.field_perms

    async def test_subject_mapping_of_full_data(self) -> None:
        """有数据：角色主键字符串化、授权 / 数据范围 / 字段收窄逐项映射。"""
        data = PermissionSubjectData(role_ids=ConcurrentStableSet([1, 2]))
        data.role_types.set(1, "custom")
        data.grants.add(PermissionGrant(perm_type="menu", target_id=7))
        data.data_scope_rules.add(
            DataScopeRule(data_source_key="dept", policy_type="select", config=ConcurrentStableList())
        )
        data.field_perms = ConcurrentStableList(
            [FieldPermission(form_id=3, field_key="name", visible=False, editable=True)]
        )

        result = _to_subject_result(data)

        assert list(result.role_ids) == [1, 2]
        assert dict(result.role_types) == {"1": "custom"}
        assert [(item.perm_type, item.target_id) for item in result.grants] == [("menu", 7)]
        assert result.data_scope_rules[0].data_source_key == "dept"
        assert (result.field_perms[0].form_id, result.field_perms[0].visible) == (3, False)

    async def test_metadata_mapping_of_indexes(self) -> None:
        """元数据索引：菜单主键字符串化 → 表单清单，权限码主键字符串化 → 权限码。"""
        metadata = PermissionMetadata(version=2)
        metadata.menu_forms.set(1, ConcurrentStableList([11, 12]))
        metadata.permission_codes.set(99, "biz:query")

        result = _to_metadata_result(metadata)

        assert result.version == 2
        assert list(result.menu_forms["1"]) == [11, 12]
        assert dict(result.permission_codes) == {"99": "biz:query"}

    async def test_metadata_mapping_of_empty_index(self) -> None:
        """空元数据：两张索引都为空映射。"""
        result = _to_metadata_result(PermissionMetadata(version=0))

        assert isinstance(result.menu_forms, ConcurrentStableDict)
        assert not result.menu_forms
        assert not result.permission_codes

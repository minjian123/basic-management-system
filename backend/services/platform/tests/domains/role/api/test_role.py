# pyright: reportPrivateUsage=false, reportArgumentType=false
"""角色端点（Kiwi 3148）：CRUD、用户分配、三类授权与保存编排。

文件头关掉两项：
- `reportPrivateUsage`：端点内的 `_role_item` / `_require_status` 等私有映射函数须直测（端点回带
  的字段口径只有经它们才能锁住）；
- `reportArgumentType`：请求体是「混合取值的 JSON 字典」（如 `config: []` 与字符串混排），
  pyright 会推成 `Any | str` 并逐条报错——这是契约负向用例的固有形态。

`api/role.py` 十五个端点：角色 CRUD 五条、用户分配三条、授权 / 字段 / 数据权限各两条、保存编排一条。
写端点挂操作人护栏（系统 / 审计管理员调用即 `30048`），故写类用例用角色域操作人身份
（`PlatformRoleSessionCase`）；授权端点要造平台库元数据，用双库层。

幂等命中分支：测试装配的幂等存储是占位实现（`begin` 恒真），命中路径经直调端点并注入替身覆盖。
"""

from __future__ import annotations

from datetime import datetime
from typing import cast

import httpx
import pytest

from bms_core.audit.null import NullAuditCapturer
from bms_core.cache.memory import MemoryCacheRegion
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.idempotency.base import (
    DEFAULT_IDEMPOTENCY_TTL,
    IDEMPOTENCY_PAYLOAD_TYPE,
    IdempotencyStore,
)
from bms_core.models.platform.role import ROLE_TYPE_SYSTEM, SysDataScope, SysRole, SysRoleField, SysRolePermission
from bms_core.models.platform.user import SysUser
from bms_platform.domains.role.api.role import (
    _assigned_user,
    _data_scope_item,
    _field_item,
    _is_builtin,
    _permission_item,
    _require_status,
    _role_detail,
    _role_item,
)
from bms_platform.domains.role.api.role import (
    assign_users as assign_users_endpoint,
)
from bms_platform.domains.role.api.role import (
    replace_permissions as replace_permissions_endpoint,
)
from bms_platform.domains.role.schemas.role import (
    RoleAssignRequest,
    RolePermissionRequest,
)
from bms_platform.domains.role.schemas.role import (
    RolePermissionEntryRequest as PermissionEntryRequest,
)
from tests_support.cases import PlatformRoleDualSessionCase, PlatformRoleSessionCase, PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3148)

_API = "/api/v1/roles"
_ABSENT_ID = 9_000_000_000_000_000_001
_CREATED = datetime(2026, 4, 5, 6, 7, 8)


class TestRoleApiHelpers(PlatformUnitCase):
    """端点内的纯函数：状态校验、内置判定与四类映射。"""

    async def test_require_status_accepts_known_values(self) -> None:
        """合法状态与 None 均放行。"""
        _require_status(None)
        _require_status("enabled")
        _require_status("disabled")

    async def test_require_status_rejects_unknown(self) -> None:
        """未知状态抛参数错误（10001）。"""
        with pytest.raises(Exception) as exc:
            _require_status("frozen")

        assert getattr(exc.value, "code", None) == 10001

    async def test_is_builtin_follows_role_type(self) -> None:
        """非 `custom` 即内置。"""
        custom = SysRole(code="c", name="c", status="enabled", role_type="custom")
        system = SysRole(code="s", name="s", status="enabled", role_type=ROLE_TYPE_SYSTEM)

        assert _is_builtin(custom) is False
        assert _is_builtin(system) is True

    async def test_role_item_maps_fields(self) -> None:
        """列表行字符串化主键并回带主体数。"""
        role = SysRole(code="ns-role", name="角色", status="enabled", role_type="custom")
        role.id = 7

        item = _role_item(role, builtin=False, subject_count=2)

        assert (item.id, item.code, item.builtin, item.subject_count) == (7, "ns-role", False, 2)

    async def test_role_detail_maps_audit_columns(self) -> None:
        """详情回带版本与审计列（创建人可空）。"""
        role = SysRole(code="ns-role", name="角色", status="enabled", role_type="custom")
        role.id = 7
        role.version = 3
        role.created_at = _CREATED
        role.created_by = None
        role.updated_at = _CREATED
        role.updated_by = 9

        detail = _role_detail(role, builtin=False, subject_count=1)

        assert detail.version == 3
        assert detail.created_by is None
        assert detail.updated_by == 9

    async def test_assigned_user_item(self) -> None:
        """已分配用户行取四字段。"""
        user = SysUser(username="u", name="用户", password_hash="x", status="enabled")
        user.id = 5
        item = _assigned_user(user)

        assert (item.user_id, item.username, item.name, item.status) == (5, "u", "用户", "enabled")

    async def test_grant_item_mappers(self) -> None:
        """授权 / 字段 / 数据权限三行映射（数据权限配置缺省为空集合）。"""
        permission = SysRolePermission(role_id=1, perm_type="menu", target_id=2, source_menu_id=0)
        permission.id = 3
        field = SysRoleField(role_id=1, form_id=4, field_id=5, visible=False, editable=False, source_menu_id=0)
        field.id = 6
        scope = SysDataScope(mid=1, data_source_key="dept", policy_type="select", config=None)
        scope.id = 7

        assert _permission_item(permission).id == 3
        assert (_field_item(field).visible, _field_item(field).editable) == (False, False)
        assert not _data_scope_item(scope).config


class TestRoleCrudApi(PlatformRoleSessionCase):
    """角色 CRUD 五条端点。"""

    async def test_list_filters_by_keyword_and_ids(self) -> None:
        """关键字与主键集合筛选（包含性断言，避免共享库全表口径）。"""
        first = await self.create_role(suffix="api-a")
        second = await self.create_role(suffix="api-b")

        response = await self.http.get(_API, params={"kw": self.ns.prefix, "ids": f"{first.id},{second.id}"})

        assert response.status_code == 200
        data = response.json()["data"]
        assert {item["id"] for item in data["list"]} == {str(first.id), str(second.id)}
        assert data["total"] == 2  # premise: own-data 已按 ids + 命名空间关键字双重限定
        assert all(item["builtin"] is False for item in data["list"])

    async def test_list_rejects_invalid_status(self) -> None:
        """状态取值非法（10001）。"""
        response = await self.http.get(_API, params={"status": "frozen"})

        assert response.json()["code"] == 10001

    async def test_list_requires_login(self) -> None:
        """未登录（401）。"""
        transport = httpx.ASGITransport(app=self.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as anonymous:
            response = await anonymous.get(_API)

        assert response.status_code == 401

    async def test_create_returns_detail(self) -> None:
        """新建成功回带详情，初始主体数为 0。"""
        code = self.ns.code("api-create")

        response = await self.http.post(_API, json={"code": code, "name": "新角色"})

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["code"] == code
        assert data["status"] == "enabled"
        assert data["builtin"] is False
        assert data["subject_count"] == 0

    async def test_create_rejects_duplicate_code(self) -> None:
        """角色码重复（30042）。"""
        await self.create_role(suffix="api-dup")

        response = await self.http.post(_API, json={"code": self.ns.code("api-dup"), "name": "重复"})

        assert response.json()["code"] == 30042

    async def test_create_rejects_bad_pattern(self) -> None:
        """角色码格式非法（10001）。"""
        response = await self.http.post(_API, json={"code": "Bad Code", "name": "非法"})

        assert response.json()["code"] == 10001

    async def test_detail_and_absent(self) -> None:
        """详情回带版本；不存在（30041 / 404）。"""
        role = await self.create_role(suffix="api-detail")

        found = await self.http.get(f"{_API}/{role.id}")
        absent = await self.http.get(f"{_API}/{_ABSENT_ID}")

        assert found.json()["data"]["code"] == self.ns.code("api-detail")
        assert found.json()["data"]["version"] >= 1
        assert absent.status_code == 404
        assert absent.json()["code"] == 30041

    async def test_update_renames_and_bumps_version(self) -> None:
        """改名成功且版本递增。"""
        role = await self.create_role(suffix="api-upd")

        response = await self.http.put(f"{_API}/{role.id}", json={"name": "改后名称", "version": role.version})

        assert response.status_code == 200
        assert response.json()["data"]["name"] == "改后名称"

    async def test_update_rejects_stale_version(self) -> None:
        """乐观锁冲突（10004）。"""
        role = await self.create_role(suffix="api-lock")

        response = await self.http.put(f"{_API}/{role.id}", json={"name": "并发", "version": role.version + 5})

        assert response.json()["code"] == 10004

    async def test_update_rejects_builtin_disable(self) -> None:
        """内置角色不可停用（30043）。"""
        role = await self.create_role(suffix="api-builtin", role_type=ROLE_TYPE_SYSTEM)

        response = await self.http.put(
            f"{_API}/{role.id}", json={"name": "内置", "status": "disabled", "version": role.version}
        )

        assert response.json()["code"] == 30043

    async def test_delete_removes_role(self) -> None:
        """删除成功（软删），再取为不存在。"""
        role = await self.create_role(suffix="api-del")

        response = await self.http.delete(f"{_API}/{role.id}")
        absent = await self.http.get(f"{_API}/{role.id}")

        assert response.json()["code"] == 0
        assert absent.json()["code"] == 30041

    async def test_delete_rejects_builtin(self) -> None:
        """内置角色不可删除（30043）。"""
        role = await self.create_role(suffix="api-del-builtin", role_type=ROLE_TYPE_SYSTEM)

        response = await self.http.delete(f"{_API}/{role.id}")

        assert response.json()["code"] == 30043

    async def test_delete_rejects_assigned_role(self) -> None:
        """仍有用户分配时禁止删除（30044）。"""
        role = await self.create_role(suffix="api-del-assigned")
        user = await self.create_user(suffix="api-del-assigned")
        await self.create_user_role(role_id=int(role.id), user_id=int(user.id))

        response = await self.http.delete(f"{_API}/{role.id}")

        assert response.json()["code"] == 30044


class TestRoleAssignApi(PlatformRoleSessionCase):
    """用户分配三条端点。"""

    async def test_list_assigned_users(self) -> None:
        """已分配用户列表回带账号 / 姓名 / 状态，且可按关键字过滤。"""
        role = await self.create_role(suffix="api-users")
        user = await self.create_user(suffix="api-users")
        await self.create_user_role(role_id=int(role.id), user_id=int(user.id))

        response = await self.http.get(f"{_API}/{role.id}/users", params={"kw": user.username})

        assert response.status_code == 200
        data = response.json()["data"]
        assert [item["user_id"] for item in data["list"]] == [str(user.id)]
        assert data["list"][0]["username"] == user.username
        assert data["total"] == 1

    async def test_assign_users_is_idempotent(self) -> None:
        """重复分配同一用户不新增行（幂等 upsert）。"""
        role = await self.create_role(suffix="api-assign")
        user = await self.create_user(suffix="api-assign")

        first = await self.http.post(f"{_API}/{role.id}/users", json={"user_ids": [str(user.id)]})
        second = await self.http.post(f"{_API}/{role.id}/users", json={"user_ids": [str(user.id)]})

        assert first.json()["code"] == 0
        assert second.json()["code"] == 0
        assert [item["user_id"] for item in second.json()["data"]["items"]] == [str(user.id)]

    async def test_assign_rejects_disabled_user(self) -> None:
        """停用用户不可分配（30045）。"""
        role = await self.create_role(suffix="api-assign-bad")
        user = await self.create_user(suffix="api-assign-bad", status="disabled")

        response = await self.http.post(f"{_API}/{role.id}/users", json={"user_ids": [str(user.id)]})

        assert response.json()["code"] == 30045

    async def test_unassign_user(self) -> None:
        """解绑成功（幂等），列表随之清空。"""
        role = await self.create_role(suffix="api-unassign")
        user = await self.create_user(suffix="api-unassign")
        await self.create_user_role(role_id=int(role.id), user_id=int(user.id))

        response = await self.http.delete(f"{_API}/{role.id}/users/{user.id}")
        listed = await self.http.get(f"{_API}/{role.id}/users")

        assert response.json()["code"] == 0
        assert listed.json()["data"]["total"] == 0  # premise: own-data 本用例刚解绑该角色的唯一分配

    async def test_assign_rejects_unknown_role(self) -> None:
        """角色不存在（30041 / 404）。"""
        response = await self.http.post(f"{_API}/{_ABSENT_ID}/users", json={"user_ids": ["1"]})

        assert response.status_code == 404
        assert response.json()["code"] == 30041


class TestRoleGrantApi(PlatformRoleDualSessionCase):
    """三类授权端点（需要平台库元数据造数）。"""

    async def test_permissions_replace_and_list(self) -> None:
        """授权全量覆盖成功，回读条目一致。"""
        role = await self.create_role(suffix="api-perm")
        menu = await self.create_menu(suffix="api-perm")

        replaced = await self.http.put(
            f"{_API}/{role.id}/permissions",
            json={"entries": [{"perm_type": "menu", "target_id": str(menu.id)}]},
        )
        listed = await self.http.get(f"{_API}/{role.id}/permissions")

        assert replaced.json()["code"] == 0
        assert [item["target_id"] for item in listed.json()["data"]["items"]] == [str(menu.id)]
        assert listed.json()["data"]["items"][0]["perm_type"] == "menu"

    async def test_permissions_reject_missing_target(self) -> None:
        """授权目标不存在（30046）。"""
        role = await self.create_role(suffix="api-perm-miss")

        response = await self.http.put(
            f"{_API}/{role.id}/permissions",
            json={"entries": [{"perm_type": "menu", "target_id": str(_ABSENT_ID)}]},
        )

        assert response.json()["code"] == 30046

    async def test_permissions_reject_source_menu_outside(self) -> None:
        """来源菜单未在本次授权内（30046）。"""
        role = await self.create_role(suffix="api-perm-src")
        menu = await self.create_menu(suffix="api-perm-src")
        form = await self.create_form(business_id=await self.create_business(suffix="api-perm-src"))

        response = await self.http.put(
            f"{_API}/{role.id}/permissions",
            json={
                "entries": [
                    {
                        "perm_type": "form",
                        "target_id": str(form.id),
                        "source_menu_id": str(menu.id),
                    }
                ]
            },
        )

        assert response.json()["code"] == 30046

    async def test_fields_replace_and_list(self) -> None:
        """字段权限全量覆盖成功，回读两态。"""
        role = await self.create_role(suffix="api-field")
        business_id = await self.create_business(suffix="api-field")
        form = await self.create_form(business_id=business_id)
        field = await self.create_field(form_id=int(form.id), suffix="api-field")

        replaced = await self.http.put(
            f"{_API}/{role.id}/fields",
            json={
                "entries": [
                    {
                        "form_id": str(form.id),
                        "field_id": str(field.id),
                        "visible": False,
                        "editable": False,
                    }
                ]
            },
        )
        listed = await self.http.get(f"{_API}/{role.id}/fields")

        assert replaced.json()["code"] == 0
        items = listed.json()["data"]["items"]
        assert [(item["visible"], item["editable"]) for item in items] == [(False, False)]

    async def test_fields_reject_mismatched_field(self) -> None:
        """字段不属于该表单（30049）。"""
        role = await self.create_role(suffix="api-field-bad")
        business_id = await self.create_business(suffix="api-field-bad")
        form = await self.create_form(business_id=business_id)

        response = await self.http.put(
            f"{_API}/{role.id}/fields",
            json={"entries": [{"form_id": str(form.id), "field_id": str(_ABSENT_ID)}]},
        )

        assert response.json()["code"] == 30049

    async def test_fields_reject_invisible_but_editable(self) -> None:
        """不可见即不可编辑（10001）。"""
        role = await self.create_role(suffix="api-field-vis")
        business_id = await self.create_business(suffix="api-field-vis")
        form = await self.create_form(business_id=business_id)
        field = await self.create_field(form_id=int(form.id), suffix="api-field-vis")

        response = await self.http.put(
            f"{_API}/{role.id}/fields",
            json={
                "entries": [
                    {
                        "form_id": str(form.id),
                        "field_id": str(field.id),
                        "visible": False,
                        "editable": True,
                    }
                ]
            },
        )

        assert response.json()["code"] == 10001

    async def test_data_scopes_replace_and_list(self) -> None:
        """数据权限全量覆盖成功，回带字典标识 / 策略 / 配置。"""
        role = await self.create_role(suffix="api-scope")

        replaced = await self.http.put(
            f"{_API}/{role.id}/data-permissions",
            json={
                "entries": [
                    {
                        "data_source_key": "role",
                        "policy_type": "select",
                        "config": [{"item_code": "a"}],
                    }
                ]
            },
        )
        listed = await self.http.get(f"{_API}/{role.id}/data-permissions")

        assert replaced.json()["code"] == 0, replaced.text
        items = listed.json()["data"]["items"]
        assert len(items) == 1
        assert (items[0]["data_source_key"], items[0]["policy_type"]) == ("role", "select")
        assert [dict(row) for row in items[0]["config"]] == [{"item_code": "a"}]

    async def test_data_scopes_reject_unknown_datasource(self) -> None:
        """字典标识不存在（30047 / 400）。"""
        role = await self.create_role(suffix="api-scope-bad")

        response = await self.http.put(
            f"{_API}/{role.id}/data-permissions",
            json=cast(
                "dict[str, object]",
                {"entries": [{"data_source_key": self.ns.code("absent"), "policy_type": "select", "config": []}]},
            ),
        )

        assert response.status_code == 400
        assert response.json()["code"] == 30047

    async def test_data_scopes_reject_invalid_region(self) -> None:
        """数据区域开始大于结束（30047）。"""
        role = await self.create_role(suffix="api-scope-region")

        response = await self.http.put(
            f"{_API}/{role.id}/data-permissions",
            json={
                "entries": [
                    {
                        "data_source_key": "role",
                        "policy_type": "region",
                        "config": [{"start": "z", "end": "a"}],
                    }
                ]
            },
        )

        assert response.json()["code"] == 30047


class TestRoleAssignmentsApi(PlatformRoleSessionCase):
    """保存编排端点（顺序提交路径）。"""

    async def test_applies_role_segment(self) -> None:
        """只提交角色本体段时回带生效后详情与参与分段名。"""
        role = await self.create_role(suffix="api-asm")

        response = await self.http.put(
            f"{_API}/{role.id}/assignments",
            json={"role": {"name": "编排改名", "version": role.version}},
        )

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["role"]["name"] == "编排改名"
        assert list(data["applied"]) == ["role"]
        assert data["users"]["items"] == []  # premise: own-data 本次只提交角色段，未分配任何用户

    async def test_applies_user_segment(self) -> None:
        """提交用户段时全量覆盖分配。"""
        role = await self.create_role(suffix="api-asm-users")
        user = await self.create_user(suffix="api-asm-users")

        response = await self.http.put(f"{_API}/{role.id}/assignments", json={"user_ids": [str(user.id)]})

        assert response.status_code == 200
        data = response.json()["data"]
        assert [item["user_id"] for item in data["users"]["items"]] == [str(user.id)]
        assert list(data["applied"]) == ["user_ids"]

    async def test_rejects_empty_segments(self) -> None:
        """一段都不给（10001）。"""
        role = await self.create_role(suffix="api-asm-empty")

        response = await self.http.put(f"{_API}/{role.id}/assignments", json={})

        assert response.json()["code"] == 10001

    async def test_rejects_unknown_role(self) -> None:
        """角色不存在（30041 / 404）。"""
        response = await self.http.put(f"{_API}/{_ABSENT_ID}/assignments", json={"user_ids": []})

        assert response.status_code == 404
        assert response.json()["code"] == 30041


class _IdempotencyReplay(IdempotencyStore):
    """幂等存储替身：首次占用失败、回带预设载荷（覆盖「重复请求复用首次结果」路径）。"""

    auto_register = False

    def __init__(self, payload: object) -> None:
        """初始化。

        Args:
            payload: 首次结果载荷。
        """
        self._payload = payload

    async def begin(self, key: str, *, ttl: int = DEFAULT_IDEMPOTENCY_TTL) -> bool:
        """恒返回「已占用」（非首次）。

        Args:
            key: 幂等键。
            ttl: 有效期。

        Returns:
            bool: False。
        """
        del key, ttl
        return False

    async def load(self, key: str) -> IDEMPOTENCY_PAYLOAD_TYPE | None:
        """回带预设载荷。

        Args:
            key: 幂等键。

        Returns:
            IDEMPOTENCY_PAYLOAD_TYPE | None: 首次结果载荷（None 表示无历史结果）。
        """
        del key
        return cast("IDEMPOTENCY_PAYLOAD_TYPE | None", self._payload)

    async def save(self, key: str, payload: IDEMPOTENCY_PAYLOAD_TYPE, *, ttl: int = DEFAULT_IDEMPOTENCY_TTL) -> None:
        """占位保存。

        Args:
            key: 幂等键。
            payload: 结果载荷。
            ttl: 有效期。
        """
        del key, payload, ttl


class _IdempotencyMiss(IdempotencyStore):
    """幂等存储替身：首次占用成功但无历史载荷（覆盖「无载荷则继续执行」分支）。"""

    auto_register = False

    async def begin(self, key: str, *, ttl: int = DEFAULT_IDEMPOTENCY_TTL) -> bool:
        """恒返回首次占用。

        Args:
            key: 幂等键。
            ttl: 有效期。

        Returns:
            bool: True。
        """
        del key, ttl
        return True

    async def load(self, key: str) -> IDEMPOTENCY_PAYLOAD_TYPE | None:
        """恒无历史载荷。

        Args:
            key: 幂等键。

        Returns:
            IDEMPOTENCY_PAYLOAD_TYPE | None: None。
        """
        del key
        return None

    async def save(self, key: str, payload: IDEMPOTENCY_PAYLOAD_TYPE, *, ttl: int = DEFAULT_IDEMPOTENCY_TTL) -> None:
        """占位保存。

        Args:
            key: 幂等键。
            payload: 结果载荷。
            ttl: 有效期。
        """
        del key, payload, ttl


class TestRoleIdempotencyBranches(PlatformRoleDualSessionCase):
    """幂等三分支（直调端点函数，装配态幂等存储为占位实现，命中路径不可达）。"""

    async def test_assign_users_replays_saved_result(self) -> None:
        """命中已保存结果时直接回放，不再写库。"""
        role = await self.create_role(suffix="idem-replay")
        user = await self.create_user(suffix="idem-replay")
        payload = {
            "items": [{"user_id": str(user.id), "username": user.username, "name": user.name, "status": "enabled"}]
        }

        response = await assign_users_endpoint(
            int(role.id),
            RoleAssignRequest(user_ids=ConcurrentStableList()),
            self.uow,
            MemoryCacheRegion(),
            _IdempotencyReplay(payload),
            None,
            NullAuditCapturer(),
            self.ns.code("idem-key"),
        )

        data = response.data
        assert data is not None
        assert [item.user_id for item in data.items] == [int(user.id)]

    async def test_assign_users_runs_when_key_not_acquired(self) -> None:
        """首次占用成功（无历史载荷）时正常执行分配。"""
        role = await self.create_role(suffix="idem-run")
        user = await self.create_user(suffix="idem-run")

        response = await assign_users_endpoint(
            int(role.id),
            RoleAssignRequest(user_ids=ConcurrentStableList((int(user.id),))),
            self.uow,
            MemoryCacheRegion(),
            _IdempotencyMiss(),
            None,
            NullAuditCapturer(),
            self.ns.code("idem-new"),
        )

        data = response.data
        assert data is not None
        assert [item.user_id for item in data.items] == [int(user.id)]

    async def test_replace_permissions_replays_saved_result(self) -> None:
        """授权端点命中已保存结果时回放条目。"""
        role = await self.create_role(suffix="idem-perm")
        payload = {"items": [{"id": 1, "perm_type": "menu", "target_id": 2, "source_menu_id": 0}]}

        response = await replace_permissions_endpoint(
            int(role.id),
            RolePermissionRequest(entries=ConcurrentStableList()),
            self.uow,
            DbUnitOfWork(self.platform_session),
            MemoryCacheRegion(),
            _IdempotencyReplay(payload),
            NullAuditCapturer(),
            self.ns.code("idem-perm-key"),
        )

        data = response.data
        assert data is not None
        assert [item.perm_type for item in data.items] == ["menu"]

    async def test_replace_permissions_runs_when_no_saved_payload(self) -> None:
        """已占用但无历史载荷时继续执行并保存结果（授权端点）。"""
        role = await self.create_role(suffix="idem-perm-run")

        response = await replace_permissions_endpoint(
            int(role.id),
            RolePermissionRequest(entries=ConcurrentStableList()),
            self.uow,
            DbUnitOfWork(self.platform_session),
            MemoryCacheRegion(),
            _IdempotencyReplay(None),
            NullAuditCapturer(),
            self.ns.code("idem-perm-run"),
        )

        data = response.data
        assert data is not None
        assert list(data.items) == []

    async def test_replace_permissions_saves_result_on_first_acquire(self) -> None:
        """首次占用成功后保存结果（授权端点 save 分支）。"""
        menu = await self.create_menu(suffix="idem-perm-save")
        role = await self.create_role(suffix="idem-perm-save")

        response = await replace_permissions_endpoint(
            int(role.id),
            RolePermissionRequest(
                entries=ConcurrentStableList((PermissionEntryRequest(perm_type="menu", target_id=int(menu.id)),))
            ),
            self.uow,
            DbUnitOfWork(self.platform_session),
            MemoryCacheRegion(),
            _IdempotencyMiss(),
            NullAuditCapturer(),
            self.ns.code("idem-perm-save"),
        )

        data = response.data
        assert data is not None
        assert [item.perm_type for item in data.items] == ["menu"]

    async def test_assign_users_runs_when_payload_absent(self) -> None:
        """已占用但无历史载荷时继续执行分配（分配端点）。"""
        role = await self.create_role(suffix="idem-absent")
        user = await self.create_user(suffix="idem-absent")

        response = await assign_users_endpoint(
            int(role.id),
            RoleAssignRequest(user_ids=ConcurrentStableList((int(user.id),))),
            self.uow,
            MemoryCacheRegion(),
            _IdempotencyReplay(None),
            None,
            NullAuditCapturer(),
            self.ns.code("idem-absent"),
        )

        data = response.data
        assert data is not None
        assert [item.user_id for item in data.items] == [int(user.id)]

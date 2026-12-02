"""权限元数据服务（Kiwi 3213）：业务码动作码权限码的增改删停用与补生成、引用校验、锚点唯一。

服务同时握**三张平台库表**（业务码 / 动作码 / 权限码）与两条只读探测：按钮挂接（平台库）、角色授权
（**租户库**）——故用双库会话。跨域探测以 Protocol 注入，本文件经装配面 `build_permission_service`
构造真实探测实现，不对服务内部的仓储做替换（不可达分支的处理口径见开批确认记录）。
"""

# pyright: reportArgumentType=false, reportOptionalMemberAccess=false
# 理由：请求契约的主键字段在入参侧是「字符串化雪花主键」，用例按前端同形传字符串字面量（服务端再转整型）；
# 另外直接读列表结果的行字段（`items[0].id`）——静态层把列表元素当可空，实际断言前已限定非空。

from __future__ import annotations

import pytest

from bms_core.audit.base import AuditCapturer
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import (
    MenuCodeConflictError,
    MenuHelpKeyInvalidError,
    MenuI18nRequiredError,
    MenuNotFoundError,
    MenuPermissionExistsError,
    MenuReferencedError,
)
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.models.platform.permission_meta import SysAction, SysBusiness
from bms_core.models.platform.role import PERM_TYPE_PERMISSION
from bms_core.outbox.null import NullOutboxStore
from bms_platform.domains.permission_meta.repositories.business import (
    ActionRepository,
    BusinessRepository,
    PermissionRepository,
)
from bms_platform.domains.permission_meta.schemas.permission_meta import (
    ActionCreateRequest,
    ActionUpdateRequest,
    BusinessCreateRequest,
    BusinessUpdateRequest,
    PermissionCreateRequest,
    PermissionGenerateRequest,
    PermissionUpdateRequest,
)
from bms_platform.domains.permission_meta.services.permission_meta import PermissionMetadataService
from bms_platform.wiring import build_permission_service
from tests_support.audit import RecordingAudit
from tests_support.cases import PlatformDualSessionCase
from tests_support.role import ensure_action

pytestmark = pytest.mark.kiwi_id(3213)

_ABSENT_ID = 9_000_000_000_000_000_001
_NAMES: ConcurrentStableDict[str, str] = ConcurrentStableDict({"zh-CN": "测试文案"})


class _EmptyBusinessRepository(BusinessRepository):
    """业务码清单替身：恒空（让「不传范围」的补生成不触碰共享库的数百行业务码）。"""

    async def list_all(self) -> ConcurrentStableList[SysBusiness]:
        """恒返回空清单。"""
        return ConcurrentStableList()


class _EmptyActionRepository(ActionRepository):
    """动作码清单替身：恒空（同上）。"""

    async def list_all(self) -> ConcurrentStableList[SysAction]:
        """恒返回空清单。"""
        return ConcurrentStableList()


class _EmptyButtonProbe:
    """按钮挂接探测替身：恒无挂接（补生成不涉及按钮校验）。"""

    auto_register: bool = False

    async def list_by_permission(self, permission_id: int) -> ConcurrentStableList[object]:
        """恒返回空挂接清单。"""
        del permission_id
        return ConcurrentStableList()


class _EmptyFormProbe:
    """表单挂接探测替身：恒未挂接。"""

    auto_register: bool = False

    async def get_by_business(self, business_id: int) -> object | None:
        """恒返回 None（无表单挂接）。"""
        del business_id
        return None


class _ServiceCase(PlatformDualSessionCase):
    """本域服务用例的公共构造（平台库工作单元 + 租户库引用探测会话）。"""

    def service(self, *, audit: AuditCapturer | None = None, with_tenant: bool = True) -> PermissionMetadataService:
        """构造权限元数据服务。

        Args:
            audit: 审计捕获器（None = 不留痕）。
            with_tenant: 是否注入租户库会话（False = 不探测角色授权引用）。

        Returns:
            PermissionMetadataService: 服务实例。
        """
        return build_permission_service(
            uow=DbUnitOfWork(self.platform_session),
            outbox=NullOutboxStore(),
            cache=self.app.state.cache,
            tenant_session=self.session if with_tenant else None,
            audit=audit,
        )

    async def own_action(self, suffix: str = "act") -> int:
        """造一个本用例专属动作码（全局动词字典按码复用首行）。"""
        return await ensure_action(self.platform_session, code=self.slug(suffix))


class TestReadSide(_ServiceCase):
    """三个只读清单（含派生字段与缺失项跳过）。"""

    async def test_list_businesses_reports_permission_count(self) -> None:
        """业务码清单：包含本用例的行，权限码数按本业务码统计。"""
        business_id = await self.create_business(suffix="read-biz")
        permission_id = await self.create_permission_code(business_id=business_id, action_code=self.slug("read-act"))

        listing = await self.service().list_businesses()
        row = next(item for item in listing.items if int(item.id) == business_id)

        assert row.code == self.slug("read-biz")
        assert row.permission_count == 1
        assert permission_id > 0

    async def test_list_actions_reports_help_key(self) -> None:
        """动作码清单：包含本用例的行，帮助锚点原样回显。"""
        code = self.slug("read-act-list")
        action_id = await ensure_action(self.platform_session, code=code)

        listing = await self.service().list_actions()
        row = next(item for item in listing.items if int(item.id) == action_id)

        assert row.code == code
        assert row.help_key is None

    async def test_list_permissions_derives_code_and_name(self) -> None:
        """权限码清单：code 为 `业务码:动作码`，名称为 `业务名·动作名`。"""
        business_id = await self.create_business(suffix="read-perm", name="读面业务")
        action_code = self.slug("read-perm-act")
        await self.create_permission_code(business_id=business_id, action_code=action_code)

        listing = await self.service().list_permissions(business_id)

        assert [item.code for item in listing.items] == [f"{self.slug('read-perm')}:{action_code}"]
        assert listing.items[0].name
        assert "·" in listing.items[0].name

    async def test_list_permissions_filters_by_business(self) -> None:
        """按业务码过滤：只回本业务码的组合。"""
        first = await self.create_business(suffix="read-f1")
        second = await self.create_business(suffix="read-f2")
        await self.create_permission_code(business_id=first, action_code=self.slug("read-f1-act"))
        await self.create_permission_code(business_id=second, action_code=self.slug("read-f2-act"))

        listing = await self.service().list_permissions(first)

        assert all(int(item.business_id) == first for item in listing.items)

    async def test_list_permissions_skips_orphan_rows(self) -> None:
        """动作码被软删后，其权限码行在清单里被跳过（不留半截数据）。"""
        business_id = await self.create_business(suffix="read-orphan")
        action_id = await self.own_action("read-orphan-act")
        await self.create_permission_code(business_id=business_id, action_code=self.slug("read-orphan-act"))
        await ActionRepository(self.platform_session).soft_delete(action_id)
        await self.platform_session.commit()

        listing = await self.service().list_permissions(business_id)

        assert not [item for item in listing.items if int(item.business_id) == business_id]


class TestBusinessWrite(_ServiceCase):
    """业务码写路径（建 / 改 / 删 / 停用连带）。"""

    async def test_create_business(self) -> None:
        """新增成功：名称按请求语言派生、状态可指定。"""
        row = await self.service().create_business(
            BusinessCreateRequest(code=self.slug("w-biz"), i18n=ConcurrentStableDict({"zh-CN": "新业务"}))
        )

        assert row.code == self.slug("w-biz")
        assert row.name == "新业务"
        assert row.status == "enabled"

    async def test_create_business_rejects_duplicate_code(self) -> None:
        """同码重复新增拒绝（40209）。"""
        await self.create_business(suffix="w-dup")

        with pytest.raises(MenuCodeConflictError):
            await self.service().create_business(
                BusinessCreateRequest(code=self.slug("w-dup"), i18n=ConcurrentStableDict({"zh-CN": "重复"}))
            )

    async def test_create_business_requires_locale_name(self) -> None:
        """缺请求语言文案拒绝（40208）。"""
        with pytest.raises(MenuI18nRequiredError):
            await self.service().create_business(
                BusinessCreateRequest(code=self.slug("w-noname"), i18n=ConcurrentStableDict({"en-US": "only en"}))
            )

    async def test_create_business_restores_soft_deleted(self) -> None:
        """同码软删行自动恢复（不新增第二行）。"""
        business_id = await self.create_business(suffix="w-restore")
        service = self.service()
        await service.delete_business(business_id)

        row = await service.create_business(
            BusinessCreateRequest(code=self.slug("w-restore"), i18n=ConcurrentStableDict({"zh-CN": "恢复"}))
        )

        assert int(row.id) == business_id
        assert row.name == "恢复"

    async def test_update_business_missing(self) -> None:
        """更新不存在（40201）。"""
        with pytest.raises(MenuNotFoundError):
            await self.service().update_business(_ABSENT_ID, BusinessUpdateRequest(i18n=_NAMES))

    async def test_update_business_renames_and_replaces_i18n(self) -> None:
        """改名：主表默认文案跟随请求语言，多语言整表替换。"""
        business_id = await self.create_business(suffix="w-rename")

        row = await self.service().update_business(
            business_id,
            BusinessUpdateRequest(i18n=ConcurrentStableDict({"zh-CN": "改后名", "en-US": "renamed"})),
        )

        assert row.name == "改后名"
        assert await self.platform_session.get(type(row), business_id) is not None

    async def test_update_business_disable_disables_permissions(self) -> None:
        """停用业务码：其下权限码连带停用。"""
        business_id = await self.create_business(suffix="w-disable")
        permission_id = await self.create_permission_code(business_id=business_id, action_code=self.slug("w-dis-act"))

        await self.service().update_business(business_id, BusinessUpdateRequest(status="disabled", i18n=_NAMES))
        listing = await self.service().list_permissions(business_id)

        assert [int(item.id) for item in listing.items] == [permission_id]
        assert listing.items[0].status == "disabled"

    async def test_update_business_disable_rejected_by_button(self) -> None:
        """停用业务码：其权限码被按钮挂接时拒绝（40206）。"""
        business_id = await self.create_business(suffix="w-btn")
        permission_id = await self.create_permission_code(business_id=business_id, action_code=self.slug("w-btn-act"))
        form = await self.create_form(business_id=business_id)
        await self.create_button(form_id=int(form.id), permission_id=permission_id)

        with pytest.raises(MenuReferencedError):
            await self.service().update_business(business_id, BusinessUpdateRequest(status="disabled", i18n=_NAMES))

    async def test_delete_business_missing(self) -> None:
        """删除不存在（40201）。"""
        with pytest.raises(MenuNotFoundError):
            await self.service().delete_business(_ABSENT_ID)

    async def test_delete_business_rejected_by_permissions(self) -> None:
        """仍有权限码时删除拒绝（40206）。"""
        business_id = await self.create_business(suffix="w-del-perm")
        await self.create_permission_code(business_id=business_id, action_code=self.slug("w-del-perm-act"))

        with pytest.raises(MenuReferencedError):
            await self.service().delete_business(business_id)

    async def test_delete_business_rejected_by_form(self) -> None:
        """被表单挂接时删除拒绝（40206）。"""
        business_id = await self.create_business(suffix="w-del-form")
        await self.create_form(business_id=business_id)

        with pytest.raises(MenuReferencedError):
            await self.service().delete_business(business_id)

    async def test_delete_business_soft_deletes_i18n(self) -> None:
        """删除成功：主表与多语言附表一并软删，清单里不再出现。"""
        business_id = await self.create_business(suffix="w-del-ok")
        service = self.service()

        await service.delete_business(business_id)
        listing = await service.list_businesses()

        assert business_id not in [int(item.id) for item in listing.items]


class TestActionWrite(_ServiceCase):
    """动作码写路径（含帮助锚点唯一与审计留痕）。"""

    async def test_create_action_with_help_key(self) -> None:
        """新增成功：动作名派生、帮助锚点归一保留。"""
        anchor = f"platform::::{self.slug('act-anchor')}"

        row = await self.service().create_action(
            ActionCreateRequest(
                code=self.slug("w-act"),
                i18n=ConcurrentStableDict({"zh-CN": "新建动作"}),
                help_key=anchor,
            )
        )

        assert row.code == self.slug("w-act")
        assert row.name == "新建动作"
        assert row.help_key == anchor

    async def test_create_action_rejects_duplicate_code(self) -> None:
        """同码重复新增拒绝（40209）。"""
        await self.own_action("w-act-dup")

        with pytest.raises(MenuCodeConflictError):
            await self.service().create_action(
                ActionCreateRequest(code=self.slug("w-act-dup"), i18n=ConcurrentStableDict({"zh-CN": "重复"}))
            )

    async def test_create_action_rejects_bad_help_key(self) -> None:
        """帮助锚点形态非法拒绝（40211）。"""
        with pytest.raises(MenuHelpKeyInvalidError):
            await self.service().create_action(
                ActionCreateRequest(
                    code=self.slug("w-act-bad"),
                    i18n=ConcurrentStableDict({"zh-CN": "坏锚点"}),
                    help_key="not-an-anchor",
                )
            )

    async def test_create_action_rejects_conflicting_help_key(self) -> None:
        """同一锚点已被占用时拒绝（40211，跨表唯一）。"""
        anchor = f"platform::::{self.slug('act-shared')}"
        await self.service().create_action(
            ActionCreateRequest(
                code=self.slug("w-act-a"),
                i18n=ConcurrentStableDict({"zh-CN": "先占"}),
                help_key=anchor,
            )
        )

        with pytest.raises(MenuHelpKeyInvalidError):
            await self.service().create_action(
                ActionCreateRequest(
                    code=self.slug("w-act-b"),
                    i18n=ConcurrentStableDict({"zh-CN": "后占"}),
                    help_key=anchor,
                )
            )

    async def test_create_action_restores_soft_deleted(self) -> None:
        """同码软删行自动恢复。"""
        action_id = await self.own_action("w-act-restore")
        service = self.service()
        await service.delete_action(action_id)

        row = await service.create_action(
            ActionCreateRequest(code=self.slug("w-act-restore"), i18n=ConcurrentStableDict({"zh-CN": "恢复动作"}))
        )

        assert int(row.id) == action_id

    async def test_update_action_missing(self) -> None:
        """更新不存在（40201）。"""
        with pytest.raises(MenuNotFoundError):
            await self.service().update_action(_ABSENT_ID, ActionUpdateRequest(i18n=_NAMES))

    async def test_update_action_disable_disables_permissions(self) -> None:
        """停用动作码：其下权限码连带停用。"""
        business_id = await self.create_business(suffix="w-act-dis")
        action_id = await self.own_action("w-act-dis")
        permission_id = await self.create_permission_code(business_id=business_id, action_code=self.slug("w-act-dis"))

        await self.service().update_action(action_id, ActionUpdateRequest(status="disabled", i18n=_NAMES))
        listing = await self.service().list_permissions(business_id)

        assert [int(item.id) for item in listing.items] == [permission_id]
        assert listing.items[0].status == "disabled"

    async def test_update_action_disable_rejected_by_reference(self) -> None:
        """停用动作码：其权限码被角色授权引用时拒绝（40206）。"""
        business_id = await self.create_business(suffix="w-act-ref")
        action_id = await self.own_action("w-act-ref")
        permission_id = await self.create_permission_code(business_id=business_id, action_code=self.slug("w-act-ref"))
        role = await self.create_role(suffix="w-act-ref")
        await self.create_role_permission(role_id=int(role.id), target_id=permission_id, perm_type=PERM_TYPE_PERMISSION)

        with pytest.raises(MenuReferencedError):
            await self.service().update_action(action_id, ActionUpdateRequest(status="disabled", i18n=_NAMES))

    async def test_update_action_captures_help_key_change(self) -> None:
        """帮助锚点实际变化时显式留痕（同一锚点重复提交不留痕）。"""
        action_id = await self.own_action("w-act-audit")
        audit = RecordingAudit()
        service = self.service(audit=audit)
        anchor = f"platform::::{self.slug('act-audit')}"

        await service.update_action(action_id, ActionUpdateRequest(help_key=anchor, i18n=_NAMES))
        await service.update_action(action_id, ActionUpdateRequest(help_key=anchor, i18n=_NAMES))

        assert len(list(audit.events)) == 1
        assert audit.events[0][0] == "sys_action"
        assert audit.events[0][1] == action_id
        assert audit.events[0][2][0].field == "help_key"

    async def test_update_action_survives_audit_failure(self) -> None:
        """留痕失败只告警，不反噬业务写。"""
        action_id = await self.own_action("w-act-audit-fail")
        anchor = f"platform::::{self.slug('act-audit-fail')}"

        row = await self.service(audit=RecordingAudit(fail=True)).update_action(
            action_id, ActionUpdateRequest(help_key=anchor, i18n=_NAMES)
        )

        assert row.help_key == anchor

    async def test_delete_action_missing(self) -> None:
        """删除不存在（40201）。"""
        with pytest.raises(MenuNotFoundError):
            await self.service().delete_action(_ABSENT_ID)

    async def test_delete_action_rejected_by_permissions(self) -> None:
        """仍有权限码时删除拒绝（40206）。"""
        business_id = await self.create_business(suffix="w-act-del")
        action_id = await self.own_action("w-act-del")
        await self.create_permission_code(business_id=business_id, action_code=self.slug("w-act-del"))

        with pytest.raises(MenuReferencedError):
            await self.service().delete_action(action_id)

    async def test_delete_action_soft_deletes_i18n(self) -> None:
        """删除成功：主表与附表一并软删。"""
        action_id = await self.own_action("w-act-del-ok")
        service = self.service()

        await service.delete_action(action_id)
        listing = await service.list_actions()

        assert action_id not in [int(item.id) for item in listing.items]


class TestPermissionWrite(_ServiceCase):
    """权限码写路径（组合唯一、补生成、引用校验）。"""

    async def test_create_permission_requires_business(self) -> None:
        """业务码不存在（40201）。"""
        action_id = await self.own_action("w-perm-nobiz")

        with pytest.raises(MenuNotFoundError):
            await self.service().create_permission(
                PermissionCreateRequest(business_id=str(_ABSENT_ID), action_id=str(action_id))
            )

    async def test_create_permission_requires_action(self) -> None:
        """动作码不存在（40201）。"""
        business_id = await self.create_business(suffix="w-perm-noact")

        with pytest.raises(MenuNotFoundError):
            await self.service().create_permission(
                PermissionCreateRequest(business_id=str(business_id), action_id=str(_ABSENT_ID))
            )

    async def test_create_permission_rejects_existing_pair(self) -> None:
        """组合已存在（40210）。"""
        business_id = await self.create_business(suffix="w-perm-dup")
        action_id = await self.own_action("w-perm-dup")
        await self.create_permission_code(business_id=business_id, action_code=self.slug("w-perm-dup"))

        with pytest.raises(MenuPermissionExistsError):
            await self.service().create_permission(
                PermissionCreateRequest(business_id=str(business_id), action_id=str(action_id))
            )

    async def test_create_permission_restores_deleted_pair(self) -> None:
        """同组合软删行自动恢复。"""
        business_id = await self.create_business(suffix="w-perm-restore")
        action_id = await self.own_action("w-perm-restore")
        permission_id = await self.create_permission_code(
            business_id=business_id, action_code=self.slug("w-perm-restore")
        )
        service = self.service()
        await service.delete_permission(permission_id)

        row = await service.create_permission(
            PermissionCreateRequest(business_id=str(business_id), action_id=str(action_id))
        )

        assert int(row.id) == permission_id

    async def test_generate_permissions_scoped(self) -> None:
        """补生成限定范围：首次新建、再次全部跳过、软删后恢复。"""
        business_id = await self.create_business(suffix="w-gen")
        action_id = await self.own_action("w-gen")
        service = self.service()
        request = PermissionGenerateRequest(
            business_ids=ConcurrentStableList([str(business_id)]),
            action_ids=ConcurrentStableList([str(action_id)]),
        )

        first = await service.generate_permissions(request)
        second = await service.generate_permissions(request)
        listing = await service.list_permissions(business_id)
        # 只读方法会开启隐式事务（不回滚 / 不提交），紧接写方法前必须结束它，否则 begin 会报「已有事务」
        await self.platform_session.commit()
        await service.delete_permission(int(listing.items[0].id))
        restored = await service.generate_permissions(request)

        assert (first.created, first.restored, first.skipped) == (1, 0, 0)
        assert (second.created, second.restored, second.skipped) == (0, 0, 1)
        assert restored.restored == 1

    async def test_generate_permissions_includes_disabled_only_when_asked(self) -> None:
        """停用项默认不参与补生成，显式 `include_disabled` 才纳入。"""
        business_id = await self.create_business(suffix="w-gen-off", status="disabled")
        action_id = await self.own_action("w-gen-off")
        service = self.service()
        request = PermissionGenerateRequest(
            business_ids=ConcurrentStableList([str(business_id)]),
            action_ids=ConcurrentStableList([str(action_id)]),
        )

        skipped_all = await service.generate_permissions(request)
        included = await service.generate_permissions(
            PermissionGenerateRequest(
                business_ids=ConcurrentStableList([str(business_id)]),
                action_ids=ConcurrentStableList([str(action_id)]),
                include_disabled=True,
            )
        )

        assert (skipped_all.created, skipped_all.skipped) == (0, 0)
        assert included.created == 1

    async def test_update_permission_missing(self) -> None:
        """更新不存在（40201）。"""
        with pytest.raises(MenuNotFoundError):
            await self.service().update_permission(_ABSENT_ID, PermissionUpdateRequest(status="disabled"))

    async def test_update_permission_rejected_by_reference(self) -> None:
        """停用权限码：被角色授权引用时拒绝（40206）。"""
        business_id = await self.create_business(suffix="w-perm-ref")
        permission_id = await self.create_permission_code(business_id=business_id, action_code=self.slug("w-perm-ref"))
        role = await self.create_role(suffix="w-perm-ref")
        await self.create_role_permission(role_id=int(role.id), target_id=permission_id, perm_type=PERM_TYPE_PERMISSION)

        with pytest.raises(MenuReferencedError):
            await self.service().update_permission(permission_id, PermissionUpdateRequest(status="disabled"))

    async def test_update_permission_status(self) -> None:
        """同组合改状态成功（组合本身不可换绑）。"""
        business_id = await self.create_business(suffix="w-perm-status")
        permission_id = await self.create_permission_code(
            business_id=business_id, action_code=self.slug("w-perm-status")
        )

        row = await self.service().update_permission(permission_id, PermissionUpdateRequest(status="disabled"))

        assert row.status == "disabled"

    async def test_delete_permission_missing(self) -> None:
        """删除不存在（40201）。"""
        with pytest.raises(MenuNotFoundError):
            await self.service().delete_permission(_ABSENT_ID)

    async def test_delete_permission_rejected_by_button(self) -> None:
        """删除权限码：被按钮挂接时拒绝（40206）。"""
        business_id = await self.create_business(suffix="w-perm-btn")
        permission_id = await self.create_permission_code(business_id=business_id, action_code=self.slug("w-perm-btn"))
        form = await self.create_form(business_id=business_id)
        await self.create_button(form_id=int(form.id), permission_id=permission_id)

        with pytest.raises(MenuReferencedError):
            await self.service().delete_permission(permission_id)

    async def test_delete_permission_success(self) -> None:
        """未被引用时删除成功，清单里不再出现。"""
        business_id = await self.create_business(suffix="w-perm-del")
        permission_id = await self.create_permission_code(business_id=business_id, action_code=self.slug("w-perm-del"))
        service = self.service()

        await service.delete_permission(permission_id)

        assert permission_id not in [int(item.id) for item in (await service.list_permissions(business_id)).items]

    async def test_generate_permissions_without_scope_uses_empty_catalogue(self) -> None:
        """不传范围时按「全部启用项」处理；空清单下不产生任何组合（替身让三个清单为空，不触碰共享库）。"""
        service = PermissionMetadataService(
            uow=DbUnitOfWork(self.platform_session),
            businesses=_EmptyBusinessRepository(self.platform_session),
            actions=_EmptyActionRepository(self.platform_session),
            permissions=PermissionRepository(self.platform_session),
            buttons=_EmptyButtonProbe(),
            forms=_EmptyFormProbe(),
            cache=self.app.state.cache,
        )

        result = await service.generate_permissions(PermissionGenerateRequest())

        assert (result.created, result.restored, result.skipped) == (0, 0, 0)

    async def test_update_permission_same_status_is_noop(self) -> None:
        """已停用的权限码再停用：不改引用校验，直接更新成功。"""
        business_id = await self.create_business(suffix="w-perm-noop")
        permission_id = await self.create_permission_code(business_id=business_id, action_code=self.slug("w-perm-noop"))
        service = self.service()
        await service.update_permission(permission_id, PermissionUpdateRequest(status="disabled"))

        row = await service.update_permission(permission_id, PermissionUpdateRequest(status="disabled"))

        assert row.status == "disabled"

    async def test_without_tenant_session_skips_role_probe(self) -> None:
        """未注入租户库会话时不探测角色授权（仅按钮挂接仍拦截）。"""
        business_id = await self.create_business(suffix="w-perm-noprobe")
        permission_id = await self.create_permission_code(
            business_id=business_id, action_code=self.slug("w-perm-noprobe")
        )
        role = await self.create_role(suffix="w-perm-noprobe")
        await self.create_role_permission(role_id=int(role.id), target_id=permission_id, perm_type=PERM_TYPE_PERMISSION)

        row = await self.service(with_tenant=False).update_permission(
            permission_id, PermissionUpdateRequest(status="disabled")
        )

        assert row.status == "disabled"

"""用户查询与服务间出口（Kiwi 3106）：最小只读查询 / 内部出口 / 概要 / 重置目标 / 统一建号。"""

from __future__ import annotations

from typing import cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import ServiceUnavailableError
from bms_core.schemas.pagination import BasePageQuery
from bms_core.tenant.membership import TenantMembershipStore
from bms_platform.domains.user.repositories.user import UserRepository
from bms_platform.domains.user.services.users import (
    CHANNEL_EMAIL,
    CHANNEL_SMS,
    SSO_PASSWORD_PLACEHOLDER,
    InternalUserQueryService,
    UserCreateService,
    UserProfileService,
    UserQueryService,
    UserResetTargetService,
)
from bms_platform.wiring import role_assignment
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3106)

_ABSENT_ID = 9_000_000_000_000_000_001


class _MembershipProbe:
    """关系数据源替身：记录 `ensure` 参数，可按需抛不可用（按契约注入时强转）。"""

    auto_register = False

    def __init__(self, *, fail: bool = False) -> None:
        self._fail = fail
        self.calls: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()

    async def ensure(self, *, tenant_id: int, user_id: int, target_tenant_id: int, source: str) -> None:
        """记录一次关系维护（或抛不可用）。

        Args:
            tenant_id: 上下文租户主键。
            user_id: 用户主键。
            target_tenant_id: 目标租户主键。
            source: 建号来源。

        Raises:
            ServiceUnavailableError: 预设为真时抛出（模拟对端不可达）。
        """
        self.calls.add(
            ConcurrentStableDict(
                {
                    "tenant_id": tenant_id,
                    "user_id": user_id,
                    "target_tenant_id": target_tenant_id,
                    "source": source,
                }
            )
        )
        if self._fail:
            raise ServiceUnavailableError("关系数据源不可用")


class TestUserQueryService(PlatformTenantDbCase):
    """最小只读查询（选择用户弹窗与已分配列表回显）。"""

    def _service(self) -> UserQueryService:
        """构造查询服务。

        Returns:
            UserQueryService: 服务实例。
        """
        return UserQueryService(UserRepository(self.session))

    async def test_filters_by_keyword_status_and_ids(self) -> None:
        """关键字 / 状态 / 限定集合三类筛选分别生效。"""
        alpha = await self.create_user(suffix="query-alpha")
        beta = await self.create_user(suffix="query-beta", status="disabled")
        service = self._service()
        query = BasePageQuery(page=1, size=10)

        by_keyword, keyword_total = await service.list_users(query, keyword=alpha.username)
        by_status, _ = await service.list_users(query, status="disabled", ids=ConcurrentStableList((int(beta.id),)))
        by_ids, ids_total = await service.list_users(query, ids=ConcurrentStableList((int(alpha.id), int(beta.id))))

        assert [row.id for row in by_keyword] == [alpha.id]
        assert keyword_total == 1
        assert [row.id for row in by_status] == [beta.id]
        assert {row.id for row in by_ids} == {alpha.id, beta.id}
        assert ids_total == 2

    async def test_empty_ids_means_unbounded(self) -> None:
        """空集合不限定（不影响筛选结果）。"""
        user = await self.create_user(suffix="query-empty")
        service = self._service()

        rows, total = await service.list_users(
            BasePageQuery(page=1, size=200), keyword=user.username, ids=ConcurrentStableList()
        )

        assert [row.id for row in rows] == [user.id]
        assert total == 1


class TestInternalUserQueryService(PlatformTenantDbCase):
    """服务间只读出口（分页口径与列表一致）。"""

    async def test_query_reports_page_and_total(self) -> None:
        """按页取数与总数同口径。"""
        first = await self.create_user(suffix="internal-a")
        second = await self.create_user(suffix="internal-b")
        service = InternalUserQueryService(UserRepository(self.session), role_assignment(self.session))

        rows, total = await service.query(ids=ConcurrentStableList((int(first.id), int(second.id))), page=1, size=1)

        assert len(rows) == 1
        assert total == 2

    async def test_query_status_filter(self) -> None:
        """状态筛选（enabled / disabled）。"""
        disabled = await self.create_user(suffix="internal-disabled", status="disabled")
        service = InternalUserQueryService(UserRepository(self.session), role_assignment(self.session))

        rows, total = await service.query(status="disabled", ids=ConcurrentStableList((int(disabled.id),)))

        assert [row.id for row in rows] == [disabled.id]
        assert total == 1

    async def test_query_role_filter_combines_with_status_and_ids(self) -> None:
        """角色直接分配过滤（`sys_user_role`），可与状态 / 限定集合组合。"""
        role = await self.create_role(suffix="internal-role")
        alice = await self.create_user(suffix="internal-role-a")
        bob = await self.create_user(suffix="internal-role-b", status="disabled")
        carol = await self.create_user(suffix="internal-role-c")
        await self.create_user_role(role_id=int(role.id), user_id=int(alice.id))
        await self.create_user_role(role_id=int(role.id), user_id=int(bob.id))
        service = InternalUserQueryService(UserRepository(self.session), role_assignment(self.session))

        rows, total = await service.query(role_id=int(role.id))
        assert {int(row.id) for row in rows} == {int(alice.id), int(bob.id)}
        assert total == 2

        enabled_rows, enabled_total = await service.query(role_id=int(role.id), status="enabled")
        assert [int(row.id) for row in enabled_rows] == [int(alice.id)]
        assert enabled_total == 1

        ids_rows, ids_total = await service.query(
            role_id=int(role.id), ids=ConcurrentStableList((int(bob.id), int(carol.id)))
        )
        assert [int(row.id) for row in ids_rows] == [int(bob.id)]
        assert ids_total == 1

    async def test_query_role_filter_empty_and_disjoint(self) -> None:
        """角色无直接用户或与限定集合无交集时回空（不误查全量）。"""
        empty_role = await self.create_role(suffix="internal-role-empty")
        role = await self.create_role(suffix="internal-role-disjoint")
        member = await self.create_user(suffix="internal-role-disjoint-member")
        outsider = await self.create_user(suffix="internal-role-disjoint-outsider")
        await self.create_user_role(role_id=int(role.id), user_id=int(member.id))
        service = InternalUserQueryService(UserRepository(self.session), role_assignment(self.session))

        empty_rows, empty_total = await service.query(role_id=int(empty_role.id))
        assert not empty_rows
        assert empty_total == 0

        disjoint_rows, disjoint_total = await service.query(
            role_id=int(role.id), ids=ConcurrentStableList((int(outsider.id),))
        )
        assert not disjoint_rows
        assert disjoint_total == 0


class TestUserProfileService(PlatformTenantDbCase):
    """按主键取用户概要。"""

    async def test_found_profile(self) -> None:
        """命中时回带概要与强制改密标志。"""
        user = await self.create_user(suffix="profile-hit", locale="zh-CN", timezone="Asia/Shanghai")

        result = await UserProfileService(UserRepository(self.session)).profile(int(user.id))

        assert result.found is True
        assert result.user is not None
        assert result.user.username == user.username
        assert result.user.locale == "zh-CN"
        assert result.user.timezone == "Asia/Shanghai"
        assert result.user.pwd_reset_required is False

    async def test_absent_profile(self) -> None:
        """未命中只回 found=False。"""
        result = await UserProfileService(UserRepository(self.session)).profile(_ABSENT_ID)

        assert result.found is False
        assert result.user is None


class TestUserResetTargetService(PlatformTenantDbCase):
    """找回密码重置目标解析：标识分类 + 通道选择。"""

    async def test_resolve_by_email_is_case_insensitive(self) -> None:
        """邮箱按小写不敏感匹配，通道为邮件。"""
        email = f"{self.ns.code('reset-mail')}@example.com"
        user = await self.create_user(suffix="reset-mail", email=email)

        result = await UserResetTargetService(UserRepository(self.session)).resolve(email.upper())

        assert result.found is True
        assert result.user_id == user.id
        assert result.account == user.username
        assert result.channel == CHANNEL_EMAIL
        assert result.target == email
        assert result.deliverable is True

    async def test_resolve_by_phone(self) -> None:
        """手机号标识命中，通道为短信。"""
        phone = f"139{int(self.ns.prefix[2:], 16) % 100_000_000:08d}"
        user = await self.create_user(suffix="reset-phone")

        await UserRepository(self.session).update(int(user.id), phone=phone)
        await self.db.commit()

        result = await UserResetTargetService(UserRepository(self.session)).resolve(phone)

        assert result.found is True
        assert result.channel == CHANNEL_SMS
        assert result.target == phone

    async def test_resolve_by_username(self) -> None:
        """非邮箱非手机形态按登录账号匹配。"""
        user = await self.create_user(suffix="reset-name")

        result = await UserResetTargetService(UserRepository(self.session)).resolve(user.username)

        assert result.found is True
        assert result.account == user.username

    async def test_absent_identifier(self) -> None:
        """标识不存在：found=False 且通道为空。"""
        result = await UserResetTargetService(UserRepository(self.session)).resolve(self.ns.code("reset-absent"))

        assert result.found is False
        assert result.deliverable is False
        assert result.channel == ""

    async def test_disabled_user_is_not_deliverable(self) -> None:
        """停用账号不可送达（但账号存在）。"""
        email = f"{self.ns.code('reset-off')}@example.com"
        await self.create_user(suffix="reset-off", email=email, status="disabled")

        result = await UserResetTargetService(UserRepository(self.session)).resolve(email)

        assert result.found is True
        assert result.deliverable is False
        assert result.channel == CHANNEL_EMAIL

    async def test_no_contact_channel(self) -> None:
        """无邮箱无手机：通道与目标为空串。"""
        user = await self.create_user(suffix="reset-nochannel")

        result = await UserResetTargetService(UserRepository(self.session)).resolve(user.username)

        assert result.found is True
        assert result.channel == ""
        assert result.target == ""
        assert result.deliverable is False


class TestUserCreateService(PlatformTenantDbCase):
    """统一建号入口（JIT）与归属关系维护。"""

    def _service(self, membership: object | None = None) -> UserCreateService:
        """构造建号服务。

        Args:
            membership: 关系数据源（None 表示不维护）。

        Returns:
            UserCreateService: 服务实例。
        """
        return UserCreateService(
            UserRepository(self.session),
            self.uow,
            membership=cast("TenantMembershipStore", membership) if membership is not None else None,
        )

    async def test_creates_user_with_placeholder_password(self) -> None:
        """建号成功：启用状态 + 占位口令（禁止本地口令登录）。"""
        username = self.ns.code("create-ok")

        result = await self._service().create_user(username=username, name="张三")

        assert result.created is True
        assert result.reason is None
        assert result.user is not None
        assert result.user.status == "enabled"
        stored = await UserRepository(self.session).get_by_username(username)
        assert stored is not None
        assert stored.password_hash == SSO_PASSWORD_PLACEHOLDER

    async def test_conflict_returns_reason(self) -> None:
        """撞名返回 created=False + username_conflict（不抛错）。"""
        user = await self.create_user(suffix="create-conflict")

        result = await self._service().create_user(username=user.username, name="重复")

        assert result.created is False
        assert result.reason == "username_conflict"

    async def test_membership_is_maintained_when_configured(self) -> None:
        """配置了租户归属时按来源维护关系。"""
        probe = _MembershipProbe()

        result = await self._service(probe).create_user(
            username=self.ns.code("create-member"),
            name="李四",
            source="admin_create",
            owner_tenant_id=1001,
        )

        assert result.created is True
        assert len(probe.calls) == 1
        call = probe.calls[0]
        assert call["tenant_id"] == 1001
        assert call["target_tenant_id"] == 1001
        assert call["source"] == "admin_create"
        assert result.user is not None
        assert call["user_id"] == result.user.id

    async def test_membership_skipped_without_tenant(self) -> None:
        """未给归属租户时不维护关系。"""
        probe = _MembershipProbe()

        result = await self._service(probe).create_user(username=self.ns.code("create-nomember"), name="王五")

        assert result.created is True
        assert not probe.calls

    async def test_membership_failure_does_not_block(self) -> None:
        """关系写入不可用不阻断建号（交对账巡检补齐）。"""
        probe = _MembershipProbe(fail=True)

        result = await self._service(probe).create_user(
            username=self.ns.code("create-degraded"), name="赵六", owner_tenant_id=1001
        )

        assert result.created is True
        assert len(probe.calls) == 1

    async def test_locale_and_timezone_persisted(self) -> None:
        """语言 / 时区随建号写入。"""
        username = self.ns.code("create-locale")

        result = await self._service().create_user(username=username, name="钱七", locale="en-US", timezone="UTC")

        assert result.user is not None
        assert result.user.locale == "en-US"
        assert result.user.timezone == "UTC"

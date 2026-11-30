"""用户管理面服务（Kiwi 3107）：CRUD / 启停 / 软删引用校验 / 重置密码策略 / 保护规则 / 事件发射。"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import json
from datetime import datetime
from typing import cast

import pytest

from bms_core.audit.base import AuditCapturer, FieldChange
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.context import current_user_id
from bms_core.core.exceptions import (
    ConcurrentConflictError,
    InternalError,
    ParamError,
    PasswordPolicyViolationError,
    PasswordReusedError,
    UsernameExistsError,
    UserNotFoundError,
    UserProtectedError,
    UserReferencedError,
)
from bms_core.formdesign.validator import BaseFormValidator, FieldError, ValidationResult
from bms_core.models.platform.role import ROLE_TYPE_SYSTEM, SysRole, SysUserRole
from bms_core.models.platform.user import LOCK_TYPE_MANUAL, UNLOCK_MODE_AUTO, SysAccountLock
from bms_core.outbox.base import BaseOutboxStore
from bms_core.password.base import BasePasswordPolicy
from bms_core.password.null import NullPasswordPolicy
from bms_core.security.pbkdf2 import PBKDF2_MIN_ITERATIONS, Pbkdf2PasswordHasher
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest
from bms_platform.domains.user.repositories.account_lock import AccountLockRepository
from bms_platform.domains.user.repositories.user import UserRepository
from bms_platform.domains.user.services.user_sessions import UserSessionClient
from bms_platform.domains.user.services.users_admin import (
    USER_CREATED_EVENT,
    USER_DELETED_EVENT,
    USER_PASSWORD_RESET_EVENT,
    USER_UPDATED_EVENT,
    UserAdminService,
)
from bms_platform.wiring import role_assignment, role_query
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3107)

_PASSWORD = "Passw0rd!"
_ABSENT_ID = 9_000_000_000_000_000_001
_EMPTY_KEYS: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(())
"""跳过必填校验的空键集（与基座契约默认值同源，避免在参数默认值里调用构造）。"""


class _Response:
    """服务间调用响应替身。"""

    auto_register = False

    def __init__(self, status_code: int = 200, payload: object = None) -> None:
        self.status_code = status_code
        self._payload = payload if payload is not None else {"code": 0, "data": {"revoked": 1}}

    def payload(self) -> object:
        """回带载荷。

        Returns:
            object: JSON 载荷。
        """
        return self._payload


class _ClientProbe:
    """服务间调用客户端替身：记录请求并回带固定响应。"""

    auto_register = False

    def __init__(self, status_code: int = 200) -> None:
        self.status_code = status_code
        self.requests: ConcurrentStableList[ServiceRequest] = ConcurrentStableList()

    async def call(self, request: ServiceRequest) -> _Response:
        """记录请求并回带响应。

        Args:
            request: 服务间请求。

        Returns:
            _Response: 响应。
        """
        self.requests.add(request)
        return _Response(self.status_code)


class _OutboxProbe:
    """发件箱替身：记录事件类型 / 载荷 / 聚合键。"""

    auto_register = False

    def __init__(self) -> None:
        self.events: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()

    async def enqueue(self, session: object, event: object) -> str:
        """记录一次入队。

        Args:
            session: 会话。
            event: 事件信封。

        Returns:
            str: 事件标识。
        """
        del session
        event_type = str(getattr(event, "event_type", ""))
        raw_payload = getattr(event, "payload", None)
        payload: ConcurrentStableDict[str, object] = (
            cast("ConcurrentStableDict[str, object]", raw_payload)
            if raw_payload is not None
            else ConcurrentStableDict()
        )
        self.events.add(
            ConcurrentStableDict(
                {
                    "type": event_type,
                    "payload": dict(payload),
                    "aggregate": str(getattr(event, "aggregate_key", "")),
                }
            )
        )
        return str(len(self.events))

    def types(self) -> ConcurrentStableList[str]:
        """已发事件类型清单。

        Returns:
            ConcurrentStableList[str]: 事件类型。
        """
        return ConcurrentStableList(str(item["type"]) for item in self.events)


class _PolicyProbe(BasePasswordPolicy):
    """可配密码策略替身。"""

    auto_register = False

    def __init__(
        self,
        *,
        violations: ConcurrentStableFrozenList[str] | None = None,
        reused: bool = False,
        history_count: int = 5,
    ) -> None:
        self._violations = violations or ConcurrentStableFrozenList()
        self._reused = reused
        self._history_count = history_count

    async def validate(self, password: str, *, username: str | None = None) -> ConcurrentStableList[str]:
        """返回预设违规清单。

        Args:
            password: 密码明文。
            username: 账号名。

        Returns:
            ConcurrentStableList[str]: 违规原因码。
        """
        del password, username
        return ConcurrentStableList(self._violations)

    async def expired(self, pwd_changed_at: object, *, now: object = None) -> bool:
        """恒定未过期。

        Args:
            pwd_changed_at: 改密时间。
            now: 当前时间。

        Returns:
            bool: False。
        """
        del pwd_changed_at, now
        return False

    async def reused(self, password: str, *, history: ConcurrentStableList[str]) -> bool:
        """返回预设重复判定。

        Args:
            password: 密码明文。
            history: 历史密码。

        Returns:
            bool: 是否重复。
        """
        del password, history
        return self._reused

    async def history_count(self) -> int:
        """返回预设历史保留条数。

        Returns:
            int: 条数。
        """
        return self._history_count


class _ValidatorProbe(BaseFormValidator):
    """表单校验器替身：按预设返回字段错误。"""

    auto_register = False

    def __init__(self, errors: ConcurrentStableFrozenList[FieldError] | None = None) -> None:
        self._errors = errors or ConcurrentStableFrozenList()

    def describe(self) -> str:
        """替身元信息。

        Returns:
            str: 说明。
        """
        return "表单校验器替身（返回预设字段错误）"

    async def validate(
        self,
        form_code: str,
        values: ConcurrentStableDict[str, object],
        *,
        locale: str | None = None,
        skip_required_keys: ConcurrentStableFrozenList[str] = _EMPTY_KEYS,
    ) -> ValidationResult:
        """返回预设校验结果。

        Args:
            form_code: 表单标识。
            values: 待校验值。
            locale: 当前语言。
            skip_required_keys: 跳过必填的字段键。

        Returns:
            ValidationResult: 校验结果。
        """
        del form_code, values, locale, skip_required_keys
        return ValidationResult(errors=ConcurrentStableFrozenList(self._errors))


class _AdminFixture(PlatformTenantDbCase):
    """用户管理面用例公共构造：真库 + 真角色装配 + 替身端口。"""

    def _build(
        self,
        *,
        policy: BasePasswordPolicy | None = None,
        outbox: _OutboxProbe | None = None,
        client: _ClientProbe | None = None,
        validator: BaseFormValidator | None = None,
    ) -> UserAdminService:
        """构造用户管理面服务。

        Args:
            policy: 密码策略（缺省恒定通过）。
            outbox: 发件箱替身（缺省新建）。
            client: 服务间客户端替身（缺省新建）。
            validator: 表单校验器（缺省不校验）。

        Returns:
            UserAdminService: 服务实例。
        """
        session = self.session
        return UserAdminService(
            session,
            self.uow,
            UserRepository(session),
            role_assignment(session),
            role_query(session),
            AccountLockRepository(session),
            Pbkdf2PasswordHasher(iterations=PBKDF2_MIN_ITERATIONS),
            policy or NullPasswordPolicy(),
            cast("BaseOutboxStore", outbox if outbox is not None else _OutboxProbe()),
            UserSessionClient(cast("BaseServiceClient", client if client is not None else _ClientProbe())),
            validator,
        )

    async def _add_role(self, user_id: int, *, role_type: str = "custom") -> SysRole:
        """给用户直插一个角色并绑定。

        Args:
            user_id: 用户主键。
            role_type: 角色类型（`custom` / `system` 等）。

        Returns:
            SysRole: 角色记录。
        """
        role = SysRole(code=self.ns.code(f"role-{role_type}"), name="角色", role_type=role_type)
        self.db.add(role)
        await self.db.flush()
        self.db.add(SysUserRole(role_id=int(role.id), user_id=user_id))
        await self.db.commit()
        return role


class TestUserAdminQuery(_AdminFixture):
    """取数与角色查看。"""

    async def test_get_user_and_absent(self) -> None:
        """按主键取用户；不存在抛 30002。"""
        user = await self.create_user(suffix="admin-get")
        service = self._build()

        found = await service.get_user(int(user.id))

        assert found.id == user.id
        with pytest.raises(UserNotFoundError):
            await service.get_user(_ABSENT_ID)

    async def test_list_user_roles_empty_and_filled(self) -> None:
        """无角色返回空清单；有角色按主键升序返回摘要。"""
        empty = await self.create_user(suffix="admin-norole")
        bound = await self.create_user(suffix="admin-role")
        role = await self._add_role(int(bound.id))
        service = self._build()

        assert not await service.list_user_roles(int(empty.id))
        roles = await service.list_user_roles(int(bound.id))

        assert [item.id for item in roles] == [role.id]
        assert roles[0].role_type == "custom"

    async def test_list_user_roles_absent_user(self) -> None:
        """用户不存在（30002）。"""
        with pytest.raises(UserNotFoundError):
            await self._build().list_user_roles(_ABSENT_ID)


class TestUserAdminCreate(_AdminFixture):
    """新建用户：口令生成 / 冲突 / 参数 / 策略 / 表单校验 / 事件。"""

    async def test_generates_initial_password(self) -> None:
        """不传密码时后端生成并回带（仅本次返回）。"""
        outbox = _OutboxProbe()
        username = self.ns.code("admin-create")

        user, generated = await self._build(outbox=outbox).create_user(
            username=username,
            name="张三",
            password=None,
            pwd_reset_required=True,
            email="a@example.com",
            phone="13800000009",
            status="enabled",
        )

        assert generated is not None
        assert len(generated) == 16
        assert user.username == username
        assert user.email == "a@example.com"
        assert [event["type"] for event in outbox.events] == [USER_CREATED_EVENT]
        assert outbox.events[0]["payload"] == {
            "user_id": str(user.id),
            "username": username,
            "status": "enabled",
        }
        assert str(outbox.events[0]["aggregate"]) == f"user:{user.id}"

    async def test_uses_provided_password(self) -> None:
        """指定密码时不回带初始密码。"""
        _, generated = await self._build().create_user(
            username=self.ns.code("admin-pwd"),
            name="李四",
            password=_PASSWORD,
            pwd_reset_required=False,
            email=None,
            phone=None,
            status="enabled",
        )

        assert generated is None

    async def test_rejects_duplicate_username(self) -> None:
        """账号已被占用（30003）。"""
        user = await self.create_user(suffix="admin-dup")

        with pytest.raises(UsernameExistsError):
            await self._build().create_user(
                username=user.username,
                name="重复",
                password=None,
                pwd_reset_required=True,
                email=None,
                phone=None,
                status="enabled",
            )

    async def test_rejects_invalid_status_and_contacts(self) -> None:
        """状态 / 邮箱 / 手机形态非法（10001）。"""
        service = self._build()

        with pytest.raises(ParamError):
            await service.create_user(
                username=self.ns.code("admin-bad-status"),
                name="x",
                password=None,
                pwd_reset_required=True,
                email=None,
                phone=None,
                status="frozen",
            )
        with pytest.raises(ParamError):
            await service.create_user(
                username=self.ns.code("admin-bad-mail"),
                name="x",
                password=None,
                pwd_reset_required=True,
                email="bad",
                phone=None,
                status="enabled",
            )
        with pytest.raises(ParamError):
            await service.create_user(
                username=self.ns.code("admin-bad-phone"),
                name="x",
                password=None,
                pwd_reset_required=True,
                email=None,
                phone="abc",
                status="enabled",
            )

    async def test_rejects_password_policy_violation(self) -> None:
        """指定密码不合规（30005，带违规清单）。"""
        service = self._build(policy=_PolicyProbe(violations=ConcurrentStableFrozenList(("too_short",))))

        with pytest.raises(PasswordPolicyViolationError) as caught:
            await service.create_user(
                username=self.ns.code("admin-weak"),
                name="x",
                password="short",
                pwd_reset_required=True,
                email=None,
                phone=None,
                status="enabled",
            )

        assert caught.value.data == {"violations": ["too_short"]}

    async def test_random_password_failure_raises_internal(self) -> None:
        """策略过严导致随机密码 8 次未过（10002）。"""
        service = self._build(policy=_PolicyProbe(violations=ConcurrentStableFrozenList(("too_weak",))))

        with pytest.raises(InternalError):
            await service.create_user(
                username=self.ns.code("admin-strict"),
                name="x",
                password=None,
                pwd_reset_required=True,
                email=None,
                phone=None,
                status="enabled",
            )

    async def test_form_validator_failure_carries_field_details(self) -> None:
        """表单校验不通过（10001，`data.errors` 带字段级明细）。"""
        validator = _ValidatorProbe(
            errors=ConcurrentStableFrozenList((FieldError(field_key="name", rule="max_length"),))
        )

        with pytest.raises(ParamError) as caught:
            await self._build(validator=validator).create_user(
                username=self.ns.code("admin-form"),
                name="x",
                password=None,
                pwd_reset_required=True,
                email=None,
                phone=None,
                status="enabled",
            )

        details = cast("ConcurrentStableDict[str, object]", caught.value.data)
        errors = cast("list[object]", details["errors"])
        assert list(cast("ConcurrentStableDict[str, object]", errors[0]).values()) == ["name", "max_length"]

    async def test_form_validator_pass_does_not_block(self) -> None:
        """表单校验通过时照常建号。"""
        user, _ = await self._build(validator=_ValidatorProbe()).create_user(
            username=self.ns.code("admin-form-ok"),
            name="x",
            password=None,
            pwd_reset_required=True,
            email=None,
            phone=None,
            status="enabled",
        )

        assert user.username.endswith("admin-form-ok")


class TestUserAdminUpdate(_AdminFixture):
    """修改资料 / 启停 / 软删 / 重置密码。"""

    async def test_update_profile_fields_and_clear_contact(self) -> None:
        """改昵称、手机号置空（空串即清空）、邮箱保留。"""
        user = await self.create_user(suffix="admin-update", email="keep@example.com", phone="13800000010")
        service = self._build()

        updated = await service.update_user(int(user.id), name=" 新名字 ", email=None, phone="", version=user.version)

        assert updated.name == "新名字"
        assert updated.phone is None
        assert updated.email == "keep@example.com"

    async def test_update_rejects_version_conflict(self) -> None:
        """乐观锁冲突（10003）。"""
        user = await self.create_user(suffix="admin-conflict")

        with pytest.raises(ConcurrentConflictError):
            await self._build().update_user(int(user.id), name="x", email=None, phone=None, version=user.version + 5)

    async def test_update_email_only(self) -> None:
        """只给邮箱：昵称与手机不动。"""
        user = await self.create_user(suffix="admin-update-mail")

        updated = await self._build().update_user(
            int(user.id), name=None, email="m@example.com", phone=None, version=user.version
        )

        assert updated.email == "m@example.com"
        assert updated.name == user.name
        assert updated.phone is None

    async def test_enable_user_does_not_revoke(self) -> None:
        """启用账号不触发会话撤销。"""
        user = await self.create_user(suffix="admin-enable", status="disabled")
        client = _ClientProbe()

        result, revoked = await self._build(client=client).update_status(int(user.id), status="enabled")

        assert result.status == "enabled"
        assert revoked is False
        assert not client.requests

    async def test_update_absent_user(self) -> None:
        """用户不存在（30002）。"""
        with pytest.raises(UserNotFoundError):
            await self._build().update_user(_ABSENT_ID, name="x", email=None, phone=None, version=1)

    async def test_update_rejects_invalid_contact(self) -> None:
        """邮箱形态非法（10001）。"""
        user = await self.create_user(suffix="admin-update-bad")

        with pytest.raises(ParamError):
            await self._build().update_user(int(user.id), name=None, email="bad", phone=None, version=user.version)

    async def test_status_same_value_is_noop(self) -> None:
        """状态未变化时不做撤销（session_revoked=False）。"""
        user = await self.create_user(suffix="admin-same")

        result, revoked = await self._build().update_status(int(user.id), status="enabled")

        assert result.status == "enabled"
        assert revoked is False

    async def test_disable_revokes_sessions(self) -> None:
        """停用即失效全部会话（跨服务返回成功）。"""
        user = await self.create_user(suffix="admin-disable")
        client = _ClientProbe()

        result, revoked = await self._build(client=client).update_status(int(user.id), status="disabled")

        assert result.status == "disabled"
        assert revoked is True
        assert len(client.requests) == 1

    async def test_disable_reports_revoke_failure(self) -> None:
        """跨服务不可达时状态已改、撤销返回失败（不阻断）。"""
        user = await self.create_user(suffix="admin-disable-fail")

        result, revoked = await self._build(client=_ClientProbe(status_code=503)).update_status(
            int(user.id), status="disabled"
        )

        assert result.status == "disabled"
        assert revoked is False

    async def test_status_invalid_value(self) -> None:
        """状态取值非法（10001）。"""
        user = await self.create_user(suffix="admin-status-bad")

        with pytest.raises(ParamError):
            await self._build().update_status(int(user.id), status="frozen")

    async def test_disable_self_is_protected(self) -> None:
        """不得停用当前操作人自身（30009）。"""
        user = await self.create_user(suffix="admin-self")
        token = current_user_id.set(int(user.id))
        try:
            with pytest.raises(UserProtectedError):
                await self._build().update_status(int(user.id), status="disabled")
        finally:
            current_user_id.reset(token)

    async def test_disable_builtin_admin_is_protected(self) -> None:
        """内置管理员不可停用（30009）。"""
        user = await self.create_user(suffix="admin-builtin")
        await self._add_role(int(user.id), role_type=ROLE_TYPE_SYSTEM)

        with pytest.raises(UserProtectedError):
            await self._build().update_status(int(user.id), status="disabled")

    async def test_delete_self_is_protected(self) -> None:
        """不得删除当前操作人自身（30009）。"""
        user = await self.create_user(suffix="admin-del-self")
        token = current_user_id.set(int(user.id))
        try:
            with pytest.raises(UserProtectedError):
                await self._build().delete_user(int(user.id))
        finally:
            current_user_id.reset(token)

    async def test_delete_builtin_admin_is_protected(self) -> None:
        """内置管理员不可删除（30009）。"""
        user = await self.create_user(suffix="admin-del-builtin")
        await self._add_role(int(user.id), role_type=ROLE_TYPE_SYSTEM)

        with pytest.raises(UserProtectedError):
            await self._build().delete_user(int(user.id))

    async def test_delete_referenced_user_is_rejected(self) -> None:
        """仍有角色分配时禁止删除（30011）。"""
        user = await self.create_user(suffix="admin-del-ref")
        await self._add_role(int(user.id))

        with pytest.raises(UserReferencedError):
            await self._build().delete_user(int(user.id))

    async def test_delete_soft_deletes_and_closes_locks(self) -> None:
        """删除：软删 + 关闭未解锁锁 + 失效会话 + 发事件。"""
        user = await self.create_user(suffix="admin-del-ok")
        lock = SysAccountLock(
            mid=int(user.id), lock_type=LOCK_TYPE_MANUAL, reason="锁", locked_at=datetime(2026, 11, 1)
        )
        self.db.add(lock)
        await self.db.commit()
        outbox = _OutboxProbe()
        client = _ClientProbe()

        revoked = await self._build(outbox=outbox, client=client).delete_user(int(user.id))

        assert revoked is True
        stored = await UserRepository(self.session).get_by_id(int(user.id))
        assert stored is None
        refreshed = await AccountLockRepository(self.session).get(int(lock.id))
        assert refreshed is not None
        assert refreshed.unlock_mode == UNLOCK_MODE_AUTO
        assert [event["type"] for event in outbox.events] == [USER_DELETED_EVENT]

    async def test_delete_absent_user(self) -> None:
        """用户不存在（30002）。"""
        with pytest.raises(UserNotFoundError):
            await self._build().delete_user(_ABSENT_ID)

    async def test_reset_password_success(self) -> None:
        """重置密码：写新哈希与历史、强制改密、发事件、失效会话。"""
        user = await self.create_user(suffix="admin-reset")
        old_hash = user.password_hash
        outbox = _OutboxProbe()
        client = _ClientProbe()

        revoked = await self._build(policy=_PolicyProbe(history_count=3), outbox=outbox, client=client).reset_password(
            int(user.id), new_password="NewPassw0rd!", force_change=True
        )

        assert revoked is True
        stored = await UserRepository(self.session).get_by_id(int(user.id))
        assert stored is not None
        assert stored.pwd_reset_required is True
        assert stored.pwd_changed_at is not None
        assert json.loads(stored.pwd_history or "[]") == [old_hash]
        assert [event["type"] for event in outbox.events] == [USER_PASSWORD_RESET_EVENT]
        assert outbox.events[0]["payload"] == {"user_id": str(user.id)}

    async def test_reset_password_policy_violation(self) -> None:
        """新密码不合规（30005）。"""
        user = await self.create_user(suffix="admin-reset-weak")

        with pytest.raises(PasswordPolicyViolationError):
            await self._build(
                policy=_PolicyProbe(violations=ConcurrentStableFrozenList(("too_short",)))
            ).reset_password(int(user.id), new_password="short", force_change=True)

    async def test_reset_password_history_reused(self) -> None:
        """新密码与历史重复（30006）。"""
        user = await self.create_user(suffix="admin-reset-dup")

        with pytest.raises(PasswordReusedError):
            await self._build(policy=_PolicyProbe(reused=True)).reset_password(
                int(user.id), new_password=_PASSWORD, force_change=True
            )

    async def test_reset_password_absent_user(self) -> None:
        """用户不存在（30002）。"""
        with pytest.raises(UserNotFoundError):
            await self._build().reset_password(_ABSENT_ID, new_password=_PASSWORD, force_change=True)

    async def test_update_emits_event(self) -> None:
        """修改资料发 `sys.user.updated`。"""
        user = await self.create_user(suffix="admin-event")
        outbox = _OutboxProbe()

        await self._build(outbox=outbox).update_user(
            int(user.id), name="事件", email=None, phone=None, version=user.version
        )

        assert [event["type"] for event in outbox.events] == [USER_UPDATED_EVENT]


class TestUserAdminAuditPlaceholder(_AdminFixture):
    """审计捕获器占位（接口可注入、不在本服务写留痕）。"""

    async def test_audit_capturer_interface_available(self) -> None:
        """服务构造不依赖审计捕获器（写路径留痕归端点层）。"""
        assert AuditCapturer is not None
        assert FieldChange(field="name", old=None, new="x").field == "name"

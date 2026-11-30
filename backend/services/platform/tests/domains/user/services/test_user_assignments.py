"""用户保存编排（Kiwi 3108）：分段收集与主要项校验 / 顺序提交 / 全局事务分支 / 提交后副作用。"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from typing import cast

import pytest

from bms_core.cache.base import CacheRegion
from bms_core.collaboration.base import CapabilityEndpoint, CapabilityTarget
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.context import current_user_id
from bms_core.core.exceptions import (
    ConcurrentConflictError,
    ParamError,
    RoleSubjectInvalidError,
    ServiceUnavailableError,
    TransactionUnavailableError,
    UserNotFoundError,
    UserProtectedError,
)
from bms_core.models.platform.role import ROLE_TYPE_SYSTEM, SysRole, SysUserRole
from bms_core.outbox.base import BaseOutboxStore
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest
from bms_core.transaction.base import (
    BRANCH_PREPARED,
    BRANCH_REJECTED,
    BaseTransactionManager,
    BaseTransactionParticipant,
    BranchRef,
    BranchSpec,
    GlobalTransaction,
)
from bms_platform.domains.user.repositories.user import UserRepository
from bms_platform.domains.user.schemas.users import (
    UserAssignmentDepts,
    UserAssignmentPosts,
    UserAssignmentProfile,
    UserAssignmentsRequest,
)
from bms_platform.domains.user.services.user_assignments import (
    SEGMENT_DEPTS,
    SEGMENT_POSTS,
    SEGMENT_PROFILE,
    SEGMENT_ROLES,
    UserAssignmentsService,
    UserAssignmentWriter,
    _branch_state,
    _clean_optional,
    _depts_args,
    _posts_args,
    _require_pattern,
    build_branch_ops,
    collect_segments,
    resolve_branch_endpoints,
)
from bms_platform.domains.user.services.user_sessions import UserSessionClient
from bms_platform.wiring import role_assignment, role_query
from tests_support.cases import PlatformTenantDbCase, PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3108)

_ABSENT_ID = 9_000_000_000_000_000_001


class _Response:
    """服务间调用响应替身。"""

    auto_register = False

    def __init__(self, status_code: int = 200, payload: object = None) -> None:
        self.status_code = status_code
        self._payload = payload if payload is not None else {"code": 0, "data": {"state": BRANCH_PREPARED}}

    def payload(self) -> object:
        """回带载荷。

        Returns:
            object: JSON 载荷。
        """
        return self._payload


class _ClientProbe:
    """服务间客户端替身：记录请求并回带固定响应。"""

    auto_register = False

    def __init__(self, *, status_code: int = 200, payload: object = None) -> None:
        self.status_code = status_code
        self._payload = payload
        self.requests: ConcurrentStableList[ServiceRequest] = ConcurrentStableList()

    async def call(self, request: ServiceRequest) -> _Response:
        """记录请求并回带响应。

        Args:
            request: 服务间请求。

        Returns:
            _Response: 响应。
        """
        self.requests.add(request)
        return _Response(self.status_code, self._payload)


class _OutboxProbe:
    """发件箱替身：记录事件类型。"""

    auto_register = False

    def __init__(self) -> None:
        self.types: ConcurrentStableList[str] = ConcurrentStableList()

    async def enqueue(self, session: object, event: object) -> str:
        """记录一次入队。

        Args:
            session: 会话。
            event: 事件信封。

        Returns:
            str: 事件标识。
        """
        del session
        self.types.add(str(getattr(event, "event_type", "")))
        return str(len(self.types))


class _CacheProbe:
    """缓存域替身：记录权限版本递增调用。"""

    auto_register = False

    def __init__(self) -> None:
        self.increased: ConcurrentStableList[str] = ConcurrentStableList()

    async def aincrease(self, key: str) -> int:
        """记录一次递增。

        Args:
            key: 版本键。

        Returns:
            int: 递增后的值。
        """
        self.increased.add(key)
        return len(self.increased)


class _SessionsProbe:
    """会话失效客户端替身：记录撤销调用。"""

    auto_register = False

    def __init__(self) -> None:
        self.calls: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()

    async def revoke_user_sessions(self, user_id: int, *, reason: str) -> bool:
        """记录一次撤销。

        Args:
            user_id: 用户主键。
            reason: 撤销原因。

        Returns:
            bool: 恒成功。
        """
        self.calls.add(ConcurrentStableDict({"user_id": user_id, "reason": reason}))
        return True


class _ManagerProbe:
    """事务管理器替身：可配启用态与 begin 回带分支。"""

    auto_register = False

    def __init__(self, *, enabled: bool, branch_ids: ConcurrentStableFrozenList[str] | None = None) -> None:
        self._enabled = enabled
        self._branch_ids = branch_ids if branch_ids is not None else ConcurrentStableFrozenList(("p",))
        self.committed: str | None = None
        self.rolled_back: str | None = None

    @property
    def enabled(self) -> bool:
        """是否启用全局事务。

        Returns:
            bool: 启用为 True。
        """
        return self._enabled

    async def begin(self, *, caller_service: str, branches: ConcurrentStableList[BranchSpec]) -> GlobalTransaction:
        """回带含指定分支的全局事务快照。

        Args:
            caller_service: 发起方服务键。
            branches: 请求的分支声明。

        Returns:
            GlobalTransaction: 事务快照。
        """
        del branches
        refs = ConcurrentStableFrozenList(
            BranchRef(branch_id=branch_id, service="platform", db_key="tenant", xid=f"xid-{branch_id}")
            for branch_id in self._branch_ids
        )
        return GlobalTransaction(global_txn_id="g-1", caller_service=caller_service, state="active", branches=refs)

    async def commit(self, global_txn_id: str) -> GlobalTransaction:
        """记录提交。

        Args:
            global_txn_id: 全局事务标识。

        Returns:
            GlobalTransaction: 终态快照。
        """
        self.committed = global_txn_id
        return GlobalTransaction(global_txn_id=global_txn_id, caller_service="platform", state="committed")

    async def rollback(self, global_txn_id: str) -> GlobalTransaction:
        """记录回滚。

        Args:
            global_txn_id: 全局事务标识。

        Returns:
            GlobalTransaction: 终态快照。
        """
        self.rolled_back = global_txn_id
        return GlobalTransaction(global_txn_id=global_txn_id, caller_service="platform", state="rolled_back")


class _ParticipantProbe:
    """事务参与方替身：回带固定分支状态。"""

    auto_register = False

    def __init__(self, state: str = BRANCH_PREPARED) -> None:
        self._state = state
        self.calls: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()

    async def execute_branch(self, *, xid: str, db_key: str, ops: ConcurrentStableList[object]) -> str:
        """记录一次分支执行。

        Args:
            xid: 分支事务标识。
            db_key: 目标库键。
            ops: 分支操作清单。

        Returns:
            str: 分支状态。
        """
        self.calls.add(ConcurrentStableDict({"xid": xid, "db_key": db_key, "ops": len(ops)}))
        return self._state


def _endpoint(name: str, *, branch_id: str = "m", branch_op: str = "mdm.set_user_posts") -> CapabilityEndpoint:
    """构造能力取用结果（txn-branch 类）。

    Args:
        name: 能力名。
        branch_id: 参与者短标识。
        branch_op: 分支动作名。

    Returns:
        CapabilityEndpoint: 能力端点。
    """
    return CapabilityEndpoint(
        name=name,
        domain="mdm",
        kind="txn-branch",
        contract_version="1.0",
        target=CapabilityTarget(mode="remote", unit_key="mdm", service_key="mdm", base_url="http://mdm"),
        path="/api/v1/mdm/internal/users/{user_id}/posts",
        branch_op=branch_op,
        branch_id=branch_id,
    )


class TestCollectSegments(PlatformUnitCase):
    """分段收集与主要项校验（纯函数）。"""

    async def test_empty_request(self) -> None:
        """未提供任何分段返回空清单。"""
        assert not collect_segments(UserAssignmentsRequest())

    async def test_collects_in_registration_order(self) -> None:
        """四段按登记序收集。"""
        request = UserAssignmentsRequest(
            profile=UserAssignmentProfile(version=1),
            role_ids=ConcurrentStableList(),
            user_posts=UserAssignmentPosts(),
            user_depts=UserAssignmentDepts(),
        )

        assert list(collect_segments(request)) == [SEGMENT_PROFILE, SEGMENT_ROLES, SEGMENT_POSTS, SEGMENT_DEPTS]

    async def test_primary_post_must_be_in_set(self) -> None:
        """主要岗位不在集合内（10001）。"""
        request = UserAssignmentsRequest(
            user_posts=UserAssignmentPosts(post_ids=ConcurrentStableList((1,)), primary_post_id=2)
        )

        with pytest.raises(ParamError):
            collect_segments(request)

    async def test_primary_dept_must_be_in_set(self) -> None:
        """主要部门不在集合内（10001）。"""
        request = UserAssignmentsRequest(
            user_depts=UserAssignmentDepts(dept_ids=ConcurrentStableList((1,)), primary_dept_id=2)
        )

        with pytest.raises(ParamError):
            collect_segments(request)

    async def test_branch_ops_with_posts_only(self) -> None:
        """只给岗位段：操作清单只含一条（部门分支不参与）。"""
        request = UserAssignmentsRequest(user_posts=UserAssignmentPosts(post_ids=ConcurrentStableList((11,))))
        endpoints = ConcurrentStableList((_endpoint("mdm.user_posts"),))

        ops = build_branch_ops(user_id=7, req=request, idempotency_key=None, endpoints=endpoints)

        assert [op for op, _ in ops] == ["mdm.set_user_posts"]
        assert "idempotency_key" not in ops[0][1]

    async def test_branch_ops_with_depts_only(self) -> None:
        """只给部门段：操作清单只含一条（岗位分支不参与）。"""
        request = UserAssignmentsRequest(user_depts=UserAssignmentDepts(dept_ids=ConcurrentStableList((22,))))
        endpoints = ConcurrentStableList((_endpoint("mdm.user_depts"),))

        ops = build_branch_ops(user_id=7, req=request, idempotency_key=None, endpoints=endpoints)

        assert [op for op, _ in ops] == ["mdm.set_user_posts"]

    async def test_branch_ops_follow_endpoint_order(self) -> None:
        """分支操作清单按「岗位 → 部门」与端点同序，载荷带用户与幂等键。"""
        request = UserAssignmentsRequest(
            user_posts=UserAssignmentPosts(post_ids=ConcurrentStableList((11,)), primary_post_id=11),
            user_depts=UserAssignmentDepts(dept_ids=ConcurrentStableList((22,))),
        )
        endpoints = ConcurrentStableList(
            (
                _endpoint("mdm.user_posts", branch_op="mdm.set_user_posts"),
                _endpoint("mdm.user_depts", branch_op="mdm.set_user_depts"),
            )
        )

        ops = build_branch_ops(user_id=7, req=request, idempotency_key="k1", endpoints=endpoints)

        assert [op for op, _ in ops] == ["mdm.set_user_posts", "mdm.set_user_depts"]
        assert ops[0][1]["post_ids"] == [11]
        assert ops[0][1]["user_id"] == 7
        assert ops[0][1]["idempotency_key"] == "k1"
        assert ops[1][1]["dept_ids"] == [22]


class TestAssignmentWriter(PlatformTenantDbCase):
    """platform 侧写入器：基础资料与角色全量覆盖。"""

    def _writer(self, *, outbox: _OutboxProbe | None = None) -> UserAssignmentWriter:
        """构造写入器。

        Args:
            outbox: 发件箱替身。

        Returns:
            UserAssignmentWriter: 写入器。
        """
        session = self.session
        return UserAssignmentWriter(
            session,
            self.uow,
            UserRepository(session),
            role_assignment(session),
            role_query(session),
            cast("BaseOutboxStore", outbox if outbox is not None else _OutboxProbe()),
        )

    async def test_profile_segment_updates_fields(self) -> None:
        """基础资料分段：昵称 / 邮箱 / 手机 / 状态逐项生效并发事件。"""
        user = await self.create_user(suffix="writer-profile")
        outbox = _OutboxProbe()
        profile = UserAssignmentProfile(
            name="新名字", email="n@example.com", phone="", status="enabled", version=user.version
        )

        updated = await self._writer(outbox=outbox).write(user_id=int(user.id), profile=profile, role_ids=None)

        assert updated.name == "新名字"
        assert updated.email == "n@example.com"
        assert updated.phone is None
        assert len(outbox.types) == 1

    async def test_profile_version_conflict(self) -> None:
        """乐观锁冲突（10003）。"""
        user = await self.create_user(suffix="writer-conflict")
        profile = UserAssignmentProfile(version=user.version + 3)

        with pytest.raises(ConcurrentConflictError):
            await self._writer().write(user_id=int(user.id), profile=profile, role_ids=None)

    async def test_profile_invalid_status(self) -> None:
        """状态取值非法（10001）；绕过契约层枚举校验以覆盖服务侧兜底判定。"""
        user = await self.create_user(suffix="writer-status")
        profile = UserAssignmentProfile.model_construct(version=user.version, status="frozen")

        with pytest.raises(ParamError):
            await self._writer().write(user_id=int(user.id), profile=profile, role_ids=None)

    async def test_disable_protected_builtin_admin(self) -> None:
        """内置管理员不可停用（30009）。"""
        user = await self.create_user(suffix="writer-protected")
        role = SysRole(code=self.ns.code("writer-role"), name="内置", role_type=ROLE_TYPE_SYSTEM)
        self.db.add(role)
        await self.db.flush()
        self.db.add(SysUserRole(role_id=int(role.id), user_id=int(user.id)))
        await self.db.commit()
        profile = UserAssignmentProfile(status="disabled", version=user.version)

        with pytest.raises(UserProtectedError):
            await self._writer().write(user_id=int(user.id), profile=profile, role_ids=None)

    async def test_profile_invalid_contact(self) -> None:
        """联系方式形态非法（10001）。"""
        user = await self.create_user(suffix="writer-contact")
        profile = UserAssignmentProfile(email="bad", version=user.version)

        with pytest.raises(ParamError):
            await self._writer().write(user_id=int(user.id), profile=profile, role_ids=None)

    async def test_roles_segment_rebinds(self) -> None:
        """角色分段全量覆盖：绑定后读回、空集清空。"""
        user = await self.create_user(suffix="writer-roles")
        role = SysRole(code=self.ns.code("writer-bind"), name="角色")
        self.db.add(role)
        await self.db.commit()
        writer = self._writer()

        await writer.write(user_id=int(user.id), profile=None, role_ids=ConcurrentStableList((int(role.id),)))
        await self.db.commit()
        bound = await role_assignment(self.session).list_role_ids_of_user(int(user.id))
        await self.db.commit()
        await writer.write(user_id=int(user.id), profile=None, role_ids=ConcurrentStableList())
        await self.db.commit()
        cleared = await role_assignment(self.session).list_role_ids_of_user(int(user.id))

        assert list(bound) == [int(role.id)]
        assert not cleared

    async def test_roles_rejected_for_disabled_user(self) -> None:
        """停用账号不可参与分配（30045）。"""
        user = await self.create_user(suffix="writer-disabled", status="disabled")

        with pytest.raises(RoleSubjectInvalidError):
            await self._writer().write(user_id=int(user.id), profile=None, role_ids=ConcurrentStableList((1,)))

    async def test_disable_self_is_protected(self) -> None:
        """操作人不得停用自身（30009）。"""
        user = await self.create_user(suffix="writer-self")
        token = current_user_id.set(int(user.id))
        try:
            with pytest.raises(UserProtectedError):
                await self._writer().write(
                    user_id=int(user.id),
                    profile=UserAssignmentProfile(status="disabled", version=user.version),
                    role_ids=None,
                )
        finally:
            current_user_id.reset(token)

    async def test_disable_user_with_custom_role_allowed(self) -> None:
        """绑定自定义角色的普通用户可停用（循环走完全部角色）。"""
        user = await self.create_user(suffix="writer-custom")
        role = SysRole(code=self.ns.code("writer-custom"), name="自定义")
        self.db.add(role)
        await self.db.flush()
        self.db.add(SysUserRole(role_id=int(role.id), user_id=int(user.id)))
        await self.db.commit()

        updated = await self._writer().write(
            user_id=int(user.id),
            profile=UserAssignmentProfile(status="disabled", version=user.version),
            role_ids=None,
        )

        assert updated.status == "disabled"

    async def test_disable_plain_user_allowed(self) -> None:
        """普通用户（无内置角色、无操作人上下文）可停用。"""
        user = await self.create_user(suffix="writer-plain")

        updated = await self._writer().write(
            user_id=int(user.id),
            profile=UserAssignmentProfile(status="disabled", version=user.version),
            role_ids=None,
        )

        assert updated.status == "disabled"

    async def test_absent_user(self) -> None:
        """用户不存在（30002）。"""
        with pytest.raises(UserNotFoundError):
            await self._writer().write(user_id=_ABSENT_ID, profile=None, role_ids=None)


class _BranchResponse:
    """分支执行响应替身（状态码 + 载荷）。"""

    auto_register = False

    def __init__(self, status_code: int, payload: object) -> None:
        self.status_code = status_code
        self._payload = payload

    def payload(self) -> object:
        """回带载荷。

        Returns:
            object: JSON 载荷。
        """
        return self._payload


class TestAssignmentHelpers(PlatformUnitCase):
    """模块级纯函数与私有分支（清洗 / 载荷 / 分支状态 / 缺分支）。"""

    async def test_clean_optional(self) -> None:
        """None 原样、空白串归一为空、其余去空白。"""
        assert _clean_optional(None) is None
        assert _clean_optional("   ") is None
        assert _clean_optional(" x ") == "x"

    async def test_require_pattern_rejects_invalid(self) -> None:
        """形态不符即参数错误；空值不校验。"""
        _require_pattern(None, r"^\d+$", "字段")
        with pytest.raises(ParamError):
            _require_pattern("abc", r"^\d+$", "字段")

    async def test_posts_args_variants(self) -> None:
        """岗位载荷：带主人与幂等键 / 不带。"""
        with_meta = _posts_args(
            UserAssignmentPosts(post_ids=ConcurrentStableList((7,)), primary_post_id=7),
            user_id=7,
            idempotency_key="k",
        )
        plain = _posts_args(UserAssignmentPosts())

        assert with_meta["user_id"] == 7
        assert with_meta["idempotency_key"] == "k"
        assert with_meta["primary_post_id"] == 7
        assert "user_id" not in plain
        assert "idempotency_key" not in plain

    async def test_depts_args_variants(self) -> None:
        """部门载荷：带主人与幂等键 / 不带。"""
        with_meta = _depts_args(
            UserAssignmentDepts(dept_ids=ConcurrentStableList((8,))), user_id=8, idempotency_key="k2"
        )
        plain = _depts_args(UserAssignmentDepts())

        assert with_meta["user_id"] == 8
        assert with_meta["idempotency_key"] == "k2"
        assert with_meta["dept_ids"] == [8]
        assert "user_id" not in plain

    async def test_branch_state_reads_prepared(self) -> None:
        """合法响应回带分支状态。"""
        assert _branch_state(_BranchResponse(200, {"code": 0, "data": {"state": BRANCH_PREPARED}})) == BRANCH_PREPARED

    async def test_branch_state_rejects_malformed(self) -> None:
        """非 2xx / 非对象 / 业务非 0 / 缺 data 一律按不可用。"""
        for response in (
            _BranchResponse(500, {}),
            _BranchResponse(200, []),
            _BranchResponse(200, {"code": 1, "message": "否决"}),
            _BranchResponse(200, {"code": 0}),
        ):
            with pytest.raises(ServiceUnavailableError):
                _branch_state(response)

    async def test_xid_of_missing_branch(self) -> None:
        """全局事务缺少指定分支（10013）。"""
        txn = GlobalTransaction(global_txn_id="g", caller_service="platform", state="active")

        with pytest.raises(TransactionUnavailableError):
            UserAssignmentsService._xid_of(txn, "p")

    async def test_platform_args_variants(self) -> None:
        """分支载荷：有 profile / 有 role_ids / 带幂等键，空请求不带这些键。"""
        filled = UserAssignmentsService._platform_args(
            user_id=3,
            req=UserAssignmentsRequest(
                profile=UserAssignmentProfile(name="n", version=1),
                role_ids=ConcurrentStableList((5,)),
            ),
            idempotency_key="k",
        )
        empty = UserAssignmentsService._platform_args(user_id=3, req=UserAssignmentsRequest(), idempotency_key=None)

        assert filled["user_id"] == 3
        assert filled["role_ids"] == [5]
        assert filled["idempotency_key"] == "k"
        assert "profile" not in empty
        assert "role_ids" not in empty
        assert "idempotency_key" not in empty

    async def test_resolve_branch_endpoints_requires_declaration(self) -> None:
        """未声明能力：岗位段与部门段各自抛参数错误。"""
        with pytest.raises(ParamError):
            resolve_branch_endpoints(UserAssignmentsRequest(user_posts=UserAssignmentPosts()))
        with pytest.raises(ParamError):
            resolve_branch_endpoints(UserAssignmentsRequest(user_depts=UserAssignmentDepts()))


class _AssignmentsFixture(PlatformTenantDbCase):
    """编排用例公共构造：真库写入器 + 替身编排端口。"""

    def _service(
        self,
        *,
        outbox: _OutboxProbe | None = None,
        manager: _ManagerProbe | None = None,
        participant: _ParticipantProbe | None = None,
        client: _ClientProbe | None = None,
        cache: _CacheProbe | None = None,
        sessions: _SessionsProbe | None = None,
    ) -> UserAssignmentsService:
        """构造编排服务。

        Args:
            outbox: 发件箱替身。
            manager: 事务管理器替身（缺省未启用＝顺序提交）。
            participant: 事务参与方替身。
            client: 服务间客户端替身。
            cache: 缓存域替身。
            sessions: 会话失效客户端替身。

        Returns:
            UserAssignmentsService: 编排服务。
        """
        session = self.session
        user_roles = role_assignment(session)
        roles = role_query(session)
        users = UserRepository(session)
        writer = UserAssignmentWriter(
            session,
            self.uow,
            users,
            user_roles,
            roles,
            cast("BaseOutboxStore", outbox if outbox is not None else _OutboxProbe()),
        )
        return UserAssignmentsService(
            writer=writer,
            user_roles=user_roles,
            roles=roles,
            users=users,
            sessions=cast("UserSessionClient", sessions if sessions is not None else _SessionsProbe()),
            cache=cast("CacheRegion", cache if cache is not None else _CacheProbe()),
            manager=cast("BaseTransactionManager", manager if manager is not None else _ManagerProbe(enabled=False)),
            participant=cast(
                "BaseTransactionParticipant",
                participant if participant is not None else _ParticipantProbe(),
            ),
            client=cast("BaseServiceClient", client if client is not None else _ClientProbe()),
            tenant_id="1001",
        )


class TestAssignmentsSequential(_AssignmentsFixture):
    """`provider=null` 顺序提交路径。"""

    async def test_requires_at_least_one_segment(self) -> None:
        """未提供任何分段（10001）。"""
        user = await self.create_user(suffix="assign-empty")

        with pytest.raises(ParamError):
            await self._service().apply(user_id=int(user.id), req=UserAssignmentsRequest())

    async def test_profile_only_applies(self) -> None:
        """只给基础资料：写入并回带 applied 与生效后用户。"""
        user = await self.create_user(suffix="assign-profile")

        result_user, roles, applied = await self._service().apply(
            user_id=int(user.id),
            req=UserAssignmentsRequest(profile=UserAssignmentProfile(name="编排", version=user.version)),
        )

        assert result_user.name == "编排"
        assert not roles
        assert list(applied) == [SEGMENT_PROFILE]

    async def test_absent_user_raises(self) -> None:
        """目标用户不存在（30002）。"""
        with pytest.raises(UserNotFoundError):
            await self._service().apply(user_id=_ABSENT_ID, req=UserAssignmentsRequest(role_ids=ConcurrentStableList()))

    async def test_roles_segment_reads_back_bound_roles(self) -> None:
        """角色段指向既有角色：写入后回读生效角色清单。"""
        user = await self.create_user(suffix="assign-bind")
        role = SysRole(code=self.ns.code("assign-bind"), name="角色")
        self.db.add(role)
        await self.db.commit()

        _, roles, applied = await self._service().apply(
            user_id=int(user.id), req=UserAssignmentsRequest(role_ids=ConcurrentStableList((int(role.id),)))
        )

        assert [item.id for item in roles] == [role.id]
        assert list(applied) == [SEGMENT_ROLES]

    async def test_roles_segment_bumps_permission_version(self) -> None:
        """角色段提交后递增权限版本（提交后副作用）。"""
        user = await self.create_user(suffix="assign-roles")
        cache = _CacheProbe()

        await self._service(cache=cache).apply(
            user_id=int(user.id), req=UserAssignmentsRequest(role_ids=ConcurrentStableList())
        )

        assert len(cache.increased) == 1
        assert "1001" in cache.increased[0]

    async def test_disabled_profile_revokes_sessions(self) -> None:
        """基础资料段停用账号：提交后失效会话。"""
        user = await self.create_user(suffix="assign-disable")
        sessions = _SessionsProbe()

        await self._service(sessions=sessions).apply(
            user_id=int(user.id),
            req=UserAssignmentsRequest(profile=UserAssignmentProfile(status="disabled", version=user.version)),
        )

        assert [call["reason"] for call in sessions.calls] == ["user_disabled"]

    async def test_cross_domain_segment_requires_declaration(self) -> None:
        """岗位段在未声明能力时直接报参数错误（不留本地半成品）。"""
        user = await self.create_user(suffix="assign-undeclared")

        with pytest.raises(ParamError):
            await self._service().apply(
                user_id=int(user.id),
                req=UserAssignmentsRequest(user_posts=UserAssignmentPosts(post_ids=ConcurrentStableList((1,)))),
            )

    async def test_cross_domain_segment_calls_internal_write(self) -> None:
        """声明存在时按能力声明调内部写通道（承载服务与路径取自声明）。"""
        user = await self.create_user(suffix="assign-cross")
        client = _ClientProbe()

        class _Service(UserAssignmentsService):
            """覆写能力解析（源码预留的测试覆写点）。"""

            auto_register = False

            def _resolve_capability(self, name: str) -> CapabilityEndpoint:
                """返回固定能力端点。

                Args:
                    name: 能力名。

                Returns:
                    CapabilityEndpoint: 能力端点。
                """
                assert name
                return _endpoint(name)

        session = self.session
        service = _Service(
            writer=UserAssignmentWriter(
                session,
                self.uow,
                UserRepository(session),
                role_assignment(session),
                role_query(session),
                cast("BaseOutboxStore", _OutboxProbe()),
            ),
            user_roles=role_assignment(session),
            roles=role_query(session),
            users=UserRepository(session),
            sessions=cast("UserSessionClient", _SessionsProbe()),
            cache=cast("CacheRegion", _CacheProbe()),
            manager=cast("BaseTransactionManager", _ManagerProbe(enabled=False)),
            participant=cast("BaseTransactionParticipant", _ParticipantProbe()),
            client=cast("BaseServiceClient", client),
            tenant_id="1001",
        )

        await service.apply(
            user_id=int(user.id),
            req=UserAssignmentsRequest(
                user_posts=UserAssignmentPosts(post_ids=ConcurrentStableList((33,))),
                user_depts=UserAssignmentDepts(dept_ids=ConcurrentStableList((44,))),
            ),
            idempotency_key="idem-1",
        )

        assert len(client.requests) == 2
        assert client.requests[0].service == "mdm"
        assert client.requests[0].path.startswith(f"/api/v1/mdm/internal/users/{user.id}")
        assert client.requests[0].path.endswith("/posts")


class TestAssignmentsGlobalTxn(_AssignmentsFixture):
    """`provider=xa` 全局事务路径（分支状态与失败处置）。"""

    async def test_platform_branch_missing_raises(self) -> None:
        """TM 未分配 platform 分支（10013）。"""
        user = await self.create_user(suffix="assign-nobranch")
        with pytest.raises(TransactionUnavailableError):
            await self._service(manager=_ManagerProbe(enabled=True, branch_ids=ConcurrentStableFrozenList())).apply(
                user_id=int(user.id),
                req=UserAssignmentsRequest(profile=UserAssignmentProfile(name="x", version=user.version)),
            )

    async def test_platform_branch_not_prepared_rolls_back(self) -> None:
        """platform 分支未就绪：抛 10013 并回滚全局事务。"""
        user = await self.create_user(suffix="assign-rejected")
        manager = _ManagerProbe(enabled=True)
        participant = _ParticipantProbe(state=BRANCH_REJECTED)
        with pytest.raises(TransactionUnavailableError):
            await self._service(manager=manager, participant=participant).apply(
                user_id=int(user.id),
                req=UserAssignmentsRequest(profile=UserAssignmentProfile(name="x", version=user.version)),
            )

        assert manager.rolled_back == "g-1"
        assert manager.committed is None

    async def test_success_commits_and_applies_side_effects(self) -> None:
        """全部分支就绪后提交，并执行提交后副作用。"""
        user = await self.create_user(suffix="assign-commit")
        manager = _ManagerProbe(enabled=True)
        cache = _CacheProbe()
        await self._service(manager=manager, cache=cache).apply(
            user_id=int(user.id), req=UserAssignmentsRequest(role_ids=ConcurrentStableList())
        )

        assert manager.committed == "g-1"
        assert len(cache.increased) == 1

    async def test_cross_domain_branch_success_commits(self) -> None:
        """跨产品域分支就绪后提交全局事务。"""
        user = await self.create_user(suffix="assign-branch-ok")
        manager = _ManagerProbe(enabled=True, branch_ids=ConcurrentStableFrozenList(("p", "m")))
        client = _ClientProbe(payload={"code": 0, "data": {"state": BRANCH_PREPARED}})
        service = self._branch_service(manager=manager, client=client)

        await service.apply(
            user_id=int(user.id),
            req=UserAssignmentsRequest(user_posts=UserAssignmentPosts(post_ids=ConcurrentStableList((77,)))),
        )

        assert manager.committed == "g-1"
        assert len(client.requests) == 1

    async def test_cross_domain_branch_rejected_raises(self) -> None:
        """跨产品域分支返回非就绪状态（10013）并回滚。"""
        user = await self.create_user(suffix="assign-branch-reject")
        manager = _ManagerProbe(enabled=True, branch_ids=ConcurrentStableFrozenList(("p", "m")))
        client = _ClientProbe(payload={"code": 0, "data": {"state": BRANCH_REJECTED}})
        service = self._branch_service(manager=manager, client=client)

        with pytest.raises(TransactionUnavailableError):
            await service.apply(
                user_id=int(user.id),
                req=UserAssignmentsRequest(user_posts=UserAssignmentPosts(post_ids=ConcurrentStableList((66,)))),
            )

        assert manager.rolled_back == "g-1"

    def _branch_service(self, *, manager: _ManagerProbe, client: _ClientProbe) -> UserAssignmentsService:
        """构造覆写了跨段能力解析的编排服务。

        Args:
            manager: 事务管理器替身。
            client: 服务间客户端替身。

        Returns:
            UserAssignmentsService: 编排服务。
        """

        class _Service(UserAssignmentsService):
            """覆写跨段能力解析（源码预留的测试覆写点）。"""

            auto_register = False

            def _resolve_branch_endpoints(
                self, req: UserAssignmentsRequest
            ) -> ConcurrentStableList[CapabilityEndpoint]:
                """返回单条跨产品域能力端点。

                Args:
                    req: 分段请求。

                Returns:
                    ConcurrentStableList[CapabilityEndpoint]: 端点清单。
                """
                del req
                return ConcurrentStableList((_endpoint("mdm.user_posts"),))

        session = self.session
        return _Service(
            writer=UserAssignmentWriter(
                session,
                self.uow,
                UserRepository(session),
                role_assignment(session),
                role_query(session),
                cast("BaseOutboxStore", _OutboxProbe()),
            ),
            user_roles=role_assignment(session),
            roles=role_query(session),
            users=UserRepository(session),
            sessions=cast("UserSessionClient", _SessionsProbe()),
            cache=cast("CacheRegion", _CacheProbe()),
            manager=cast("BaseTransactionManager", manager),
            participant=cast("BaseTransactionParticipant", _ParticipantProbe()),
            client=cast("BaseServiceClient", client),
            tenant_id="1001",
        )

    async def test_cross_domain_branch_failure_raises(self) -> None:
        """跨产品域分支非 2xx 时抛 10007 并回滚。"""
        user = await self.create_user(suffix="assign-branch-fail")
        manager = _ManagerProbe(enabled=True, branch_ids=ConcurrentStableFrozenList(("p", "m")))
        client = _ClientProbe(status_code=500)

        class _Service(UserAssignmentsService):
            """覆写跨段能力解析（源码预留的测试覆写点）。"""

            auto_register = False

            def _resolve_branch_endpoints(
                self, req: UserAssignmentsRequest
            ) -> ConcurrentStableList[CapabilityEndpoint]:
                """返回单条跨产品域能力端点。

                Args:
                    req: 分段请求。

                Returns:
                    ConcurrentStableList[CapabilityEndpoint]: 端点清单。
                """
                del req
                return ConcurrentStableList((_endpoint("mdm.user_posts"),))

        session = self.session
        service = _Service(
            writer=UserAssignmentWriter(
                session,
                self.uow,
                UserRepository(session),
                role_assignment(session),
                role_query(session),
                cast("BaseOutboxStore", _OutboxProbe()),
            ),
            user_roles=role_assignment(session),
            roles=role_query(session),
            users=UserRepository(session),
            sessions=cast("UserSessionClient", _SessionsProbe()),
            cache=cast("CacheRegion", _CacheProbe()),
            manager=cast("BaseTransactionManager", manager),
            participant=cast("BaseTransactionParticipant", _ParticipantProbe()),
            client=cast("BaseServiceClient", client),
            tenant_id="1001",
        )
        with pytest.raises(ServiceUnavailableError):
            await service.apply(
                user_id=int(user.id),
                req=UserAssignmentsRequest(user_posts=UserAssignmentPosts(post_ids=ConcurrentStableList((55,)))),
            )

        assert manager.rolled_back == "g-1"

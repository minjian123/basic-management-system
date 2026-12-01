# pyright: reportPrivateUsage=false
"""角色保存编排（Kiwi 3160）：分段覆盖、双路径与载荷构造。

文件头关掉 `reportPrivateUsage`：`_execute_user_role_branches` / `_require_role` / `_platform_args`
等是模块私有实现，「分支为 None 即空操作」「回读阶段缺角色即 30041」两条不变量只有直测才能锁住。

`services/role_assignments.py` 有两条路径：`provider=xa` 时经 TM 全局事务（platform 分支进程内 +
跨产品域分支经参与端点），`provider=null`（test 装配）时顺序提交。测试装配的 TM / 参与方 / 服务
客户端一律为业务端口替身（`auto_register = False`），跨产品域能力经生产入口登记声明。
"""

from __future__ import annotations

from datetime import datetime
from typing import cast

import pytest

from bms_core.cache.memory import MemoryCacheRegion
from bms_core.collaboration.topology import (
    DEFAULT_TOPOLOGY_TENANT,
    TopologyEntry,
    TopologySnapshot,
    register_topology_snapshot,
)
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.exceptions import (
    ConcurrentConflictError,
    ParamError,
    RoleCodeExistsError,
    RoleNotFoundError,
    RoleProtectedError,
    RoleSubjectInvalidError,
    ServiceUnavailableError,
    TransactionUnavailableError,
)
from bms_core.models.platform.role import ROLE_TYPE_SECURITY, ROLE_TYPE_SYSTEM, SysUserRole
from bms_core.permission.version import permission_version_key
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest
from bms_core.services.module_registry import (
    CollaborationRecord,
    register_collaboration_records,
    register_domain_services,
)
from bms_core.transaction.base import (
    BRANCH_PREPARED,
    BaseTransactionManager,
    BaseTransactionParticipant,
    BranchOp,
    BranchRef,
    BranchSpec,
    BranchStats,
    GlobalTransaction,
)
from bms_platform import SERVICE_NAME
from bms_platform.capabilities import CAPABILITY_MDM_ROLE_DEPTS, CAPABILITY_MDM_ROLE_POSTS
from bms_platform.domains.role.repositories.role import RoleRepository, UserRoleRepository
from bms_platform.domains.role.schemas.role import (
    RoleAssignmentDepts,
    RoleAssignmentPosts,
    RoleAssignmentProfile,
    RoleAssignmentsRequest,
)
from bms_platform.domains.role.services.role_assignments import (
    SEGMENT_ROLE,
    SEGMENT_ROLE_DEPTS,
    SEGMENT_ROLE_POSTS,
    SEGMENT_USER_IDS,
    RoleAssignmentsService,
    RoleAssignmentWriter,
    _branch_state,
    _depts_args,
    _posts_args,
    build_branch_ops,
    collect_segments,
    resolve_branch_endpoints,
)
from bms_platform.domains.role.services.separation import SeparationGuard
from bms_platform.domains.user.public import SysUser, UserRepository
from bms_platform.services.user_role_branch import UserRoleBranch
from tests_support.cases import PlatformTenantDbCase
from tests_support.collaboration import clear_collaboration_catalogs, isolated_collaboration_catalogs

pytestmark = pytest.mark.kiwi_id(3160)

_ABSENT_ID = 9_000_000_000_000_000_001
_EMPTY_DEADLINE = datetime(2026, 6, 7, 8, 9, 10)


class _ConfigProbe:
    """系统参数取数替身：恒未配置（角色码走缺省格式）。"""

    auto_register = False

    async def get_many(self, keys: ConcurrentStableList[str]) -> ConcurrentStableDict[str, str]:
        """恒回空表。

        Args:
            keys: 参数键序列。

        Returns:
            ConcurrentStableDict[str, str]: 空映射。
        """
        del keys
        return ConcurrentStableDict()


class _ManagerProbe(BaseTransactionManager):
    """事务管理器替身：按预设返回全局事务快照并记录提交 / 回滚。"""

    auto_register = False

    def __init__(self, *, state: str = BRANCH_PREPARED, enabled: bool = True, branch_limit: int | None = None) -> None:
        """初始化。

        Args:
            state: 各分支的初始状态。
            enabled: 是否启用强一致路径。
            branch_limit: 只回带前 N 个分支（None 表示全部；用于构造「全局事务缺分支」）。
        """
        self._state = state
        self._enabled = enabled
        self._branch_limit = branch_limit
        self.committed: ConcurrentStableList[str] = ConcurrentStableList()
        self.rolled_back: ConcurrentStableList[str] = ConcurrentStableList()

    @property
    def enabled(self) -> bool:
        """是否启用。

        Returns:
            bool: 预设值。
        """
        return self._enabled

    async def begin(
        self,
        *,
        caller_service: str,
        branches: ConcurrentStableList[BranchSpec],
        timeout_seconds: float | None = None,
    ) -> GlobalTransaction:
        """按声明分配分支 `xid`。

        Args:
            caller_service: 发起方服务键。
            branches: 分支声明。
            timeout_seconds: 截止秒数。

        Returns:
            GlobalTransaction: 全局事务快照。
        """
        del timeout_seconds
        refs: ConcurrentStableList[BranchRef] = ConcurrentStableList()
        for index, spec in enumerate(branches):
            if self._branch_limit is not None and index >= self._branch_limit:
                break
            refs.add(
                BranchRef(
                    branch_id=spec.branch_id,
                    service=spec.service,
                    db_key=spec.db_key,
                    xid=f"xid-{index}",
                    state=self._state,
                )
            )
        return GlobalTransaction(
            global_txn_id="g-1",
            caller_service=caller_service,
            state="prepared",
            deadline_at=_EMPTY_DEADLINE,
            branches=ConcurrentStableFrozenList(refs),
        )

    async def commit(self, global_txn_id: str) -> GlobalTransaction:
        """记录提交。

        Args:
            global_txn_id: 全局事务标识。

        Returns:
            GlobalTransaction: 终态快照。
        """
        self.committed.add(global_txn_id)
        return GlobalTransaction(global_txn_id=global_txn_id, caller_service=SERVICE_NAME, state="committed")

    async def rollback(self, global_txn_id: str) -> GlobalTransaction:
        """记录回滚。

        Args:
            global_txn_id: 全局事务标识。

        Returns:
            GlobalTransaction: 终态快照。
        """
        self.rolled_back.add(global_txn_id)
        return GlobalTransaction(global_txn_id=global_txn_id, caller_service=SERVICE_NAME, state="rolled_back")

    async def status(self, global_txn_id: str) -> GlobalTransaction:
        """回带当前状态。

        Args:
            global_txn_id: 全局事务标识。

        Returns:
            GlobalTransaction: 快照。
        """
        return GlobalTransaction(global_txn_id=global_txn_id, caller_service=SERVICE_NAME, state="prepared")


class _ParticipantProbe(BaseTransactionParticipant):
    """参与方替身：分支执行恒回预设状态。"""

    auto_register = False

    def __init__(self, *, state: str = BRANCH_PREPARED) -> None:
        """初始化。

        Args:
            state: 分支执行返回状态。
        """
        self._state = state
        self.ops: ConcurrentStableList[BranchOp] = ConcurrentStableList()

    @property
    def enabled(self) -> bool:
        """是否启用分支执行。

        Returns:
            bool: True。
        """
        return True

    async def execute_branch(self, *, xid: str, db_key: str, ops: ConcurrentStableList[BranchOp]) -> str:
        """记录分支操作并回带预设状态。

        Args:
            xid: 分支事务标识。
            db_key: 库键。
            ops: 分支操作清单。

        Returns:
            str: 预设状态。
        """
        del xid, db_key
        for op in ops:
            self.ops.add(op)
        return self._state

    async def execute_branch_with_stats(
        self, *, xid: str, db_key: str, ops: ConcurrentStableList[BranchOp]
    ) -> tuple[str, BranchStats]:
        """占位（本用例不走统计入口）。

        Args:
            xid: 分支事务标识。
            db_key: 库键。
            ops: 分支操作清单。

        Returns:
            tuple[str, BranchStats]: 不会返回。

        Raises:
            NotImplementedError: 本替身不实现统计入口。
        """
        del xid, db_key, ops
        raise NotImplementedError

    async def commit_branch(self, *, xid: str, db_key: str) -> str:
        """占位提交。

        Args:
            xid: 分支事务标识。
            db_key: 库键。

        Returns:
            str: 空串。
        """
        del xid, db_key
        return ""

    async def rollback_branch(self, *, xid: str, db_key: str) -> str:
        """占位回滚。

        Args:
            xid: 分支事务标识。
            db_key: 库键。

        Returns:
            str: 空串。
        """
        del xid, db_key
        return ""

    async def branch_state(self, *, xid: str, db_key: str) -> str:
        """占位查询。

        Args:
            xid: 分支事务标识。
            db_key: 库键。

        Returns:
            str: 空串。
        """
        del xid, db_key
        return ""

    async def recover_branches(self, *, db_key: str) -> ConcurrentStableList[str]:
        """占位恢复。

        Args:
            db_key: 库键。

        Returns:
            ConcurrentStableList[str]: 空清单。
        """
        del db_key
        return ConcurrentStableList()


class _Response:
    """服务间响应替身。"""

    auto_register = False

    def __init__(self, *, status_code: int = 200, payload: object = None) -> None:
        """初始化。

        Args:
            status_code: HTTP 状态码。
            payload: 回应载荷。
        """
        self.status_code = status_code
        self._payload = payload

    def payload(self) -> object:
        """回带载荷。

        Returns:
            object: JSON 载荷。
        """
        return self._payload


class _ClientProbe:
    """服务间客户端替身：记录请求并回带预设响应。"""

    auto_register = False

    def __init__(self, *, response: _Response | None = None) -> None:
        """初始化。

        Args:
            response: 预设响应。
        """
        self._response = (
            response if response is not None else _Response(payload={"code": 0, "data": {"state": BRANCH_PREPARED}})
        )
        self.requests: ConcurrentStableList[ServiceRequest] = ConcurrentStableList()

    async def call(self, request: ServiceRequest) -> _Response:
        """记录请求并回带响应。

        Args:
            request: 服务间请求。

        Returns:
            _Response: 预设响应。
        """
        self.requests.add(request)
        return self._response


def _request(
    *,
    role: RoleAssignmentProfile | None = None,
    user_ids: ConcurrentStableList[int] | None = None,
    posts: RoleAssignmentPosts | None = None,
    depts: RoleAssignmentDepts | None = None,
) -> RoleAssignmentsRequest:
    """构造保存编排请求。

    Args:
        role: 角色本体分段。
        user_ids: 用户段。
        posts: 岗位段。
        depts: 部门段。

    Returns:
        RoleAssignmentsRequest: 请求值对象。
    """
    return RoleAssignmentsRequest(role=role, user_ids=user_ids, role_posts=posts, role_depts=depts)


class TestSegmentHelpers(PlatformTenantDbCase):
    """分段收集与载荷构造（纯函数）。"""

    async def test_collect_segments_keeps_declaration_order(self) -> None:
        """四段按声明序收集，未出现的段不出现。"""
        request = _request(
            role=RoleAssignmentProfile(version=1),
            user_ids=ConcurrentStableList(),
            posts=RoleAssignmentPosts(),
            depts=RoleAssignmentDepts(),
        )

        assert list(collect_segments(request)) == [
            SEGMENT_ROLE,
            SEGMENT_USER_IDS,
            SEGMENT_ROLE_POSTS,
            SEGMENT_ROLE_DEPTS,
        ]
        assert not collect_segments(RoleAssignmentsRequest())

    async def test_posts_and_depts_args(self) -> None:
        """岗位 / 部门段载荷带主键与幂等键；不给主键时不写该字段。"""
        with_role = _posts_args(
            RoleAssignmentPosts(post_ids=ConcurrentStableList((1,))), role_id=7, idempotency_key="k"
        )
        without_role = _depts_args(RoleAssignmentDepts(dept_ids=ConcurrentStableList((2,))))

        assert dict(with_role) == {"role_id": 7, "post_ids": [1], "idempotency_key": "k"}
        assert dict(without_role) == {"dept_ids": [2]}

    async def test_branch_state_parses_prepared(self) -> None:
        """正常响应取 `data.state`。"""
        assert _branch_state(_Response(payload={"code": 0, "data": {"state": BRANCH_PREPARED}})) == BRANCH_PREPARED

    async def test_branch_state_rejects_non_2xx(self) -> None:
        """非 2xx → 跨服务不可用（10007）。"""
        with pytest.raises(ServiceUnavailableError):
            _branch_state(_Response(status_code=500, payload={}))

    async def test_branch_state_rejects_non_object(self) -> None:
        """响应体非对象 → 跨服务不可用。"""
        with pytest.raises(ServiceUnavailableError):
            _branch_state(_Response(payload=["x"]))

    async def test_branch_state_rejects_business_error(self) -> None:
        """业务码非 0 → 跨服务不可用。"""
        with pytest.raises(ServiceUnavailableError):
            _branch_state(_Response(payload={"code": 10007, "message": "失败"}))

    async def test_branch_state_rejects_missing_data(self) -> None:
        """缺 `data` → 跨服务不可用。"""
        with pytest.raises(ServiceUnavailableError):
            _branch_state(_Response(payload={"code": 0}))


class _CapabilityCase(PlatformTenantDbCase):
    """登记岗位 / 部门两条跨产品域能力声明（进程级全局，收尾恢复）。"""

    async def setup_layer(self) -> None:
        """用例前保存并清空协作域登记，再登记两条写能力。"""
        await super().setup_layer()
        self._stack.enter_context(isolated_collaboration_catalogs())
        register_domain_services(ConcurrentStableFrozenDict({"mdm": "mdm"}))
        register_topology_snapshot(
            TopologySnapshot(
                tenant_id=DEFAULT_TOPOLOGY_TENANT,
                version=1,
                entries=ConcurrentStableFrozenDict({"mdm": TopologyEntry(unit_key="mdm")}),
            )
        )
        register_collaboration_records(
            (
                _capability(name=CAPABILITY_MDM_ROLE_POSTS, branch_op="assign-posts"),
                _capability(name=CAPABILITY_MDM_ROLE_DEPTS, branch_op="assign-depts"),
            )
        )


def _capability(*, name: str, branch_op: str) -> CollaborationRecord:
    """构造一条写能力记录（带事务分支标识与动作名）。

    Args:
        name: 能力名。
        branch_op: 分支动作名。

    Returns:
        CollaborationRecord: 能力记录。
    """
    return CollaborationRecord(
        name=name,
        domain="mdm",
        kind="write",
        contract_version="1.0.0",
        path="/api/v1/mdm/role-assign/{role_id}",
        branch_id="m",
        branch_op=branch_op,
    )


class TestBranchOps(_CapabilityCase):
    """跨产品域分支操作清单（纯函数 + 生产入口声明）。"""

    async def test_resolve_endpoints_follows_segments(self) -> None:
        """两段都给时岗位在前、部门在后；只给一段时只出一条。"""
        both = resolve_branch_endpoints(_request(posts=RoleAssignmentPosts(), depts=RoleAssignmentDepts()))
        only_posts = resolve_branch_endpoints(_request(posts=RoleAssignmentPosts()))

        assert [endpoint.name for endpoint in both] == [CAPABILITY_MDM_ROLE_POSTS, CAPABILITY_MDM_ROLE_DEPTS]
        assert [endpoint.name for endpoint in only_posts] == [CAPABILITY_MDM_ROLE_POSTS]

    async def test_build_branch_ops_pairs_actions(self) -> None:
        """分支 op 清单与声明逐段对位，载荷带角色主键与幂等键。"""
        request = _request(
            posts=RoleAssignmentPosts(post_ids=ConcurrentStableList((1,))),
            depts=RoleAssignmentDepts(dept_ids=ConcurrentStableList((2,))),
        )
        ops = build_branch_ops(role_id=7, req=request, idempotency_key="k", endpoints=resolve_branch_endpoints(request))

        assert [op for op, _ in ops] == ["assign-posts", "assign-depts"]
        assert dict(ops[0][1])["role_id"] == 7

    async def test_build_branch_ops_posts_only(self) -> None:
        """只给岗位段时 op 清单只有一条（部门分支不评估）。"""
        request = _request(posts=RoleAssignmentPosts(post_ids=ConcurrentStableList((1,))))
        ops = build_branch_ops(
            role_id=7, req=request, idempotency_key=None, endpoints=resolve_branch_endpoints(request)
        )

        assert [op for op, _ in ops] == ["assign-posts"]

    async def test_build_branch_ops_depts_only(self) -> None:
        """只给部门段时 op 清单只有一条（岗位分支不评估）。"""
        request = _request(depts=RoleAssignmentDepts(dept_ids=ConcurrentStableList((2,))))
        ops = build_branch_ops(
            role_id=7, req=request, idempotency_key=None, endpoints=resolve_branch_endpoints(request)
        )

        assert [op for op, _ in ops] == ["assign-depts"]

    async def test_undeclared_capability_raises(self) -> None:
        """能力未声明时取用即拒（10001）。"""
        clear_collaboration_catalogs()

        with pytest.raises(ParamError):
            resolve_branch_endpoints(_request(posts=RoleAssignmentPosts()))


class TestWriter(PlatformTenantDbCase):
    """platform 侧写入器：角色本体 + 用户段（不含跨服务调用）。"""

    def _writer(self, *, guard: bool = False) -> RoleAssignmentWriter:
        """构造写入器。

        Args:
            guard: 是否注入三权校验器。

        Returns:
            RoleAssignmentWriter: 写入器。
        """
        return RoleAssignmentWriter(
            self.session,
            self.uow,
            RoleRepository(self.session),
            UserRoleRepository(self.session),
            UserRepository(self.session),
            cast("object", _ConfigProbe()),  # type: ignore[arg-type]
            SeparationGuard(
                roles=RoleRepository(self.session),
                user_roles=UserRoleRepository(self.session),
            )
            if guard
            else None,
        )

    async def test_requires_existing_role(self) -> None:
        """角色不存在（30041）。"""
        with pytest.raises(RoleNotFoundError):
            await self._writer().write(role_id=_ABSENT_ID, profile=None, user_ids=None)

    async def test_noop_when_both_segments_none(self) -> None:
        """两段都为 None 时不改任何东西（仍回带角色）。"""
        role = await self.create_role(suffix="w1")

        written = await self._writer().write(role_id=int(role.id), profile=None, user_ids=None)

        assert written.id == role.id

    async def test_profile_updates_name_and_status(self) -> None:
        """本体段改名 + 停用（自定义角色）。"""
        role = await self.create_role(suffix="w2")

        written = await self._writer().write(
            role_id=int(role.id),
            profile=RoleAssignmentProfile(name="改后", status="disabled", version=role.version),
            user_ids=None,
        )

        assert (written.name, written.status) == ("改后", "disabled")

    async def test_profile_rejects_stale_version(self) -> None:
        """乐观锁冲突（10004）。"""
        role = await self.create_role(suffix="w3")

        with pytest.raises(ConcurrentConflictError):
            await self._writer().write(
                role_id=int(role.id),
                profile=RoleAssignmentProfile(name="并发", version=role.version + 1),
                user_ids=None,
            )

    async def test_profile_rejects_bad_status(self) -> None:
        """状态非法（10001）。

        用 `model_construct` 绕开契约校验：状态取值域在 pydantic 层已收口，服务层这道判定是
        防「契约之外调用方」的兜底，只有构造未校验实例才能触达。
        """
        role = await self.create_role(suffix="w4")
        profile = RoleAssignmentProfile.model_construct(code=None, name=None, status="frozen", version=role.version)

        with pytest.raises(ParamError):
            await self._writer().write(role_id=int(role.id), profile=profile, user_ids=None)

    async def test_profile_rejects_builtin_disable(self) -> None:
        """内置角色不可停用（30043）。"""
        role = await self.create_role(suffix="w5", role_type=ROLE_TYPE_SECURITY)

        with pytest.raises(RoleProtectedError):
            await self._writer().write(
                role_id=int(role.id),
                profile=RoleAssignmentProfile(status="disabled", version=role.version),
                user_ids=None,
            )

    async def test_profile_rejects_bad_code_pattern(self) -> None:
        """角色码格式非法（10001）。"""
        role = await self.create_role(suffix="w6")

        with pytest.raises(ParamError):
            await self._writer().write(
                role_id=int(role.id),
                profile=RoleAssignmentProfile(code="Bad Code", version=role.version),
                user_ids=None,
            )

    async def test_profile_rejects_duplicate_code(self) -> None:
        """角色码被其他角色占用（30042）。"""
        role = await self.create_role(suffix="w7")
        other = await self.create_role(suffix="w8")

        with pytest.raises(RoleCodeExistsError):
            await self._writer().write(
                role_id=int(role.id),
                profile=RoleAssignmentProfile(code=other.code, version=role.version),
                user_ids=None,
            )

    async def test_profile_same_code_is_noop(self) -> None:
        """改成自身同码不查重、不报错。"""
        role = await self.create_role(suffix="w9")

        written = await self._writer().write(
            role_id=int(role.id),
            profile=RoleAssignmentProfile(code=role.code, version=role.version),
            user_ids=None,
        )

        assert written.code == role.code

    async def test_users_segment_overwrites(self) -> None:
        """用户段全量覆盖：集合外软删、集合内新建。"""
        role = await self.create_role(suffix="w10")
        keep = await self.create_user(suffix="w10a")
        drop = await self.create_user(suffix="w10b")
        await self.create_user_role(role_id=int(role.id), user_id=int(drop.id))

        await self._writer().write(role_id=int(role.id), profile=None, user_ids=ConcurrentStableList((int(keep.id),)))

        assert await UserRoleRepository(self.session).list_user_ids_by_role(int(role.id)) == [int(keep.id)]

    async def test_users_segment_rejects_invalid_subject(self) -> None:
        """用户不存在 / 停用（30045）。"""
        role = await self.create_role(suffix="w11")
        disabled = await self.create_user(suffix="w11", status="disabled")

        with pytest.raises(RoleSubjectInvalidError):
            await self._writer().write(
                role_id=int(role.id), profile=None, user_ids=ConcurrentStableList((int(disabled.id),))
            )

    async def test_users_segment_with_guard(self) -> None:
        """注入三权校验器时正常分配放行。"""
        role = await self.create_role(suffix="w12")
        user = await self.create_user(suffix="w12")

        await self._writer(guard=True).write(
            role_id=int(role.id), profile=None, user_ids=ConcurrentStableList((int(user.id),))
        )

        assert await UserRoleRepository(self.session).count_by_role(int(role.id)) == 1

    async def test_profile_renames_code_successfully(self) -> None:
        """改码成功（格式合法且未被占用）。"""
        role = await self.create_role(suffix="w13")
        new_code = self.ns.code("w13b")

        written = await self._writer().write(
            role_id=int(role.id),
            profile=RoleAssignmentProfile(code=new_code, version=role.version),
            user_ids=None,
        )

        assert written.code == new_code

    async def test_users_segment_skips_existing_and_restores_deleted(self) -> None:
        """用户段：已生效行跳过、历史软删行恢复（都不新增行），入参重复自动去重。"""
        role = await self.create_role(suffix="w14")
        kept = await self.create_user(suffix="w14a")
        recycled = await self.create_user(suffix="w14b")
        kept_id = int(kept.id)
        recycled_id = int(recycled.id)
        role_id = int(role.id)
        repository = UserRoleRepository(self.session)
        await self.create_user_role(role_id=role_id, user_id=kept_id)
        removed = await self.create_user_role(role_id=role_id, user_id=recycled_id)
        removed_id = int(removed.id)
        removed.soft_delete()
        await self.session.commit()

        await self._writer().write(
            role_id=role_id,
            profile=None,
            user_ids=ConcurrentStableList((kept_id, recycled_id, kept_id)),
        )

        assert await repository.count_by_role(role_id) == 2
        reloaded = await self.session.get(SysUserRole, removed_id, populate_existing=True)
        assert reloaded is not None and reloaded.deleted_at is None


class TestSequentialPath(_CapabilityCase):
    """`provider = null`：顺序提交路径（本地事务 → 跨产品域内部写通道）。"""

    def _service(
        self,
        *,
        client: _ClientProbe | None = None,
        cache: MemoryCacheRegion | None = None,
    ) -> RoleAssignmentsService:
        """构造编排服务。

        Args:
            client: 服务间客户端替身。
            cache: 缓存域。

        Returns:
            RoleAssignmentsService: 编排服务。
        """
        return RoleAssignmentsService(
            writer=RoleAssignmentWriter(
                self.session,
                self.uow,
                RoleRepository(self.session),
                UserRoleRepository(self.session),
                UserRepository(self.session),
                cast("object", _ConfigProbe()),  # type: ignore[arg-type]
            ),
            roles=RoleRepository(self.session),
            users=UserRepository(self.session),
            user_roles=UserRoleRepository(self.session),
            cache=cache if cache is not None else MemoryCacheRegion(),
            manager=_ManagerProbe(enabled=False),
            participant=_ParticipantProbe(),
            client=cast("BaseServiceClient", client if client is not None else _ClientProbe()),
            tenant_id=None,
        )

    async def test_applies_role_and_users(self) -> None:
        """两段同时提交：本体改名 + 用户覆盖，回带生效后清单。"""
        role = await self.create_role(suffix="s1")
        user = await self.create_user(suffix="s1")

        written, users, applied = await self._service().apply(
            role_id=int(role.id),
            req=_request(
                role=RoleAssignmentProfile(name="编排改名", version=role.version),
                user_ids=ConcurrentStableList((int(user.id),)),
            ),
        )

        assert written.name == "编排改名"
        assert [item.id for item in users] == [int(user.id)]
        assert list(applied) == [SEGMENT_ROLE, SEGMENT_USER_IDS]

    async def test_rejects_empty_segments(self) -> None:
        """一段都不给（10001）。"""
        role = await self.create_role(suffix="s2")

        with pytest.raises(ParamError):
            await self._service().apply(role_id=int(role.id), req=RoleAssignmentsRequest())

    async def test_calls_posts_and_depts_channels(self) -> None:
        """岗位 / 部门段各调一次内部写通道（路径带角色主键、幂等键经请求头透传）。"""
        role = await self.create_role(suffix="s3")
        client = _ClientProbe()

        await self._service(client=client).apply(
            role_id=int(role.id),
            req=_request(
                posts=RoleAssignmentPosts(post_ids=ConcurrentStableList((1,))),
                depts=RoleAssignmentDepts(dept_ids=ConcurrentStableList((2,))),
            ),
            idempotency_key="idem-1",
        )

        assert len(client.requests) == 2
        assert all(request.method == "PUT" for request in client.requests)
        assert str(role.id) in client.requests[0].path
        headers = client.requests[0].headers
        assert headers is not None
        assert headers.get("Idempotency-Key") == "idem-1"

    async def test_undeclared_posts_capability_rejected_before_write(self) -> None:
        """未声明对端能力时在落库前即拒（不留本地半成品）。"""
        role = await self.create_role(suffix="s4")
        clear_collaboration_catalogs()

        with pytest.raises(ParamError):
            await self._service().apply(
                role_id=int(role.id),
                req=_request(
                    role=RoleAssignmentProfile(name="不该落库", version=role.version),
                    posts=RoleAssignmentPosts(),
                ),
            )

    async def test_bumps_version_once_after_commit(self) -> None:
        """提交后按参与分段递增一次权限版本。"""
        role = await self.create_role(suffix="s5")
        cache = MemoryCacheRegion()
        key = permission_version_key(None)

        await self._service(cache=cache).apply(
            role_id=int(role.id), req=_request(role=RoleAssignmentProfile(name="x", version=role.version))
        )

        assert cache.get(key) == 1

    async def test_no_version_bump_for_cross_segments_only(self) -> None:
        """只提交岗位 / 部门段时不递增权限版本。"""
        role = await self.create_role(suffix="s6")
        cache = MemoryCacheRegion()
        key = permission_version_key(None)

        await self._service(cache=cache).apply(role_id=int(role.id), req=_request(posts=RoleAssignmentPosts()))

        assert not cache.get(key)

    async def test_version_bump_for_user_segment_only(self) -> None:
        """只提交用户段时同样递增权限版本（角色段不在场）。"""
        role = await self.create_role(suffix="s7")
        user = await self.create_user(suffix="s7")
        cache = MemoryCacheRegion()
        key = permission_version_key(None)

        await self._service(cache=cache).apply(
            role_id=int(role.id), req=_request(user_ids=ConcurrentStableList((int(user.id),)))
        )

        assert cache.get(key) == 1


class TestGlobalTransactionPath(_CapabilityCase):
    """`provider = xa`：TM 全局事务路径（分支替身）。"""

    def _service(
        self,
        *,
        manager: _ManagerProbe | None = None,
        participant: _ParticipantProbe | None = None,
        client: _ClientProbe | None = None,
    ) -> RoleAssignmentsService:
        """构造编排服务。

        Args:
            manager: 事务管理器替身。
            participant: 参与方替身。
            client: 服务间客户端替身。

        Returns:
            RoleAssignmentsService: 编排服务。
        """
        return RoleAssignmentsService(
            writer=RoleAssignmentWriter(
                self.session,
                self.uow,
                RoleRepository(self.session),
                UserRoleRepository(self.session),
                UserRepository(self.session),
                cast("object", _ConfigProbe()),  # type: ignore[arg-type]
            ),
            roles=RoleRepository(self.session),
            users=UserRepository(self.session),
            user_roles=UserRoleRepository(self.session),
            cache=MemoryCacheRegion(),
            manager=manager if manager is not None else _ManagerProbe(),
            participant=participant if participant is not None else _ParticipantProbe(),
            client=cast("BaseServiceClient", client if client is not None else _ClientProbe()),
            tenant_id=None,
        )

    async def test_commits_when_platform_branch_prepared(self) -> None:
        """platform 分支 PREPARED 后提交全局事务。"""
        role = await self.create_role(suffix="g1")
        manager = _ManagerProbe()
        participant = _ParticipantProbe()

        await self._service(manager=manager, participant=participant).apply(
            role_id=int(role.id), req=_request(role=RoleAssignmentProfile(name="xa", version=role.version))
        )

        assert list(manager.committed) == ["g-1"]
        assert not manager.rolled_back
        assert [op.op for op in participant.ops]

    async def test_rolls_back_when_platform_branch_not_prepared(self) -> None:
        """platform 分支未就绪 → 回滚并报 10013。"""
        role = await self.create_role(suffix="g2")
        manager = _ManagerProbe()

        with pytest.raises(TransactionUnavailableError):
            await self._service(manager=manager, participant=_ParticipantProbe(state="rejected")).apply(
                role_id=int(role.id), req=_request(role=RoleAssignmentProfile(name="xa", version=role.version))
            )

        assert list(manager.rolled_back) == ["g-1"]

    async def test_executes_cross_domain_branch(self) -> None:
        """跨产品域段经参与端点执行（同一分支一次请求提交两段 op）。"""
        role = await self.create_role(suffix="g3")
        manager = _ManagerProbe()
        client = _ClientProbe()

        await self._service(manager=manager, client=client).apply(
            role_id=int(role.id),
            req=_request(
                posts=RoleAssignmentPosts(post_ids=ConcurrentStableList((1,))),
                depts=RoleAssignmentDepts(dept_ids=ConcurrentStableList((2,))),
            ),
        )

        assert len(client.requests) == 1
        body = client.requests[0].json_body
        assert isinstance(body, ConcurrentStableFrozenDict)
        ops = cast("ConcurrentStableList[object]", body.get("ops"))
        assert [dict(cast("dict[str, object]", item))["op"] for item in ops] == ["assign-posts", "assign-depts"]
        assert list(manager.committed) == ["g-1"]

    async def test_cross_domain_branch_rejected(self) -> None:
        """跨产品域分支未就绪 → 回滚并报 10013。"""
        role = await self.create_role(suffix="g4")
        manager = _ManagerProbe()
        client = _ClientProbe(response=_Response(payload={"code": 0, "data": {"state": "rejected"}}))

        with pytest.raises(TransactionUnavailableError):
            await self._service(manager=manager, client=client).apply(
                role_id=int(role.id), req=_request(posts=RoleAssignmentPosts())
            )

        assert list(manager.rolled_back) == ["g-1"]

    async def test_platform_args_carry_both_segments(self) -> None:
        """XA 路径同时提交角色段与用户段：分支载荷两段与幂等键都写。"""
        role = await self.create_role(suffix="g6")
        user = await self.create_user(suffix="g6")
        participant = _ParticipantProbe()

        await self._service(participant=participant).apply(
            role_id=int(role.id),
            req=_request(
                role=RoleAssignmentProfile(name="xa 两段", version=role.version),
                user_ids=ConcurrentStableList((int(user.id),)),
            ),
            idempotency_key="idem-xa",
        )

        assert participant.ops
        args = participant.ops[0].args
        assert "role" in args
        assert "user_ids" in args
        assert args.get("idempotency_key") == "idem-xa"

    async def test_require_role_rejects_absent(self) -> None:
        """回读阶段角色不存在（30041，防御分支直测）。"""
        with pytest.raises(RoleNotFoundError):
            await _xa_service(self)._require_role(_ABSENT_ID)

    async def test_missing_branch_raises(self) -> None:
        """全局事务缺分支时 fail-closed（10013）。"""
        role = await self.create_role(suffix="g7")
        manager = _ManagerProbe(branch_limit=1)

        with pytest.raises(TransactionUnavailableError):
            await self._service(manager=manager).apply(role_id=int(role.id), req=_request(posts=RoleAssignmentPosts()))

        assert list(manager.rolled_back) == ["g-1"]


def _xa_service(
    case: PlatformTenantDbCase,
    *,
    manager: BaseTransactionManager | None = None,
    participant: BaseTransactionParticipant | None = None,
    client: object | None = None,
) -> RoleAssignmentsService:
    """构造走全局事务路径的编排服务（模块级，两个用例类共用）。

    Args:
        case: 用例实例（取会话 / 工作单元）。
        manager: 事务管理器替身。
        participant: 参与方替身。
        client: 服务间客户端替身。

    Returns:
        RoleAssignmentsService: 编排服务。
    """
    session = case.session
    return RoleAssignmentsService(
        writer=RoleAssignmentWriter(
            session,
            case.uow,
            RoleRepository(session),
            UserRoleRepository(session),
            UserRepository(session),
            cast("object", _ConfigProbe()),  # type: ignore[arg-type]
        ),
        roles=RoleRepository(session),
        users=UserRepository(session),
        user_roles=UserRoleRepository(session),
        cache=MemoryCacheRegion(),
        manager=manager if manager is not None else _ManagerProbe(),
        participant=participant if participant is not None else _ParticipantProbe(),
        client=cast("BaseServiceClient", client if client is not None else _ClientProbe()),
        tenant_id=None,
    )


class TestBranchExecutionDirect(_CapabilityCase):
    """`_execute_user_role_branches` 的边界分支（直调）。"""

    async def test_none_branch_is_noop(self) -> None:
        """分支为 None 时直接返回（无跨产品域分段）。"""
        service = _xa_service(self)

        await service._execute_user_role_branches(
            xid="x",
            branch=None,
            endpoints=ConcurrentStableList(),
            role_id=1,
            req=RoleAssignmentsRequest(),
            idempotency_key=None,
        )

    async def test_branch_payload_uses_declared_db_key(self) -> None:
        """分支请求体带分支库键与 xid。"""
        role = await self.create_role(suffix="g5")
        client = _ClientProbe()
        service = _xa_service(self, client=client)
        request = _request(posts=RoleAssignmentPosts())

        await service._execute_user_role_branches(
            xid="xid-m",
            branch=UserRoleBranch(branch_id="m", service_key="mdm", db_key="tenant:mdm"),
            endpoints=resolve_branch_endpoints(request),
            role_id=int(role.id),
            req=request,
            idempotency_key="idem",
        )

        body = client.requests[0].json_body
        assert isinstance(body, ConcurrentStableFrozenDict)
        assert body.get("xid") == "xid-m"
        assert body.get("db_key") == "tenant:mdm"


class TestRoleAssignmentTypes(PlatformTenantDbCase):
    """写入器的用户段与类型保护（补充分支）。"""

    async def test_system_role_cannot_disable(self) -> None:
        """系统管理员角色不可停用（30043）。"""
        role = await self.create_role(suffix="t1", role_type=ROLE_TYPE_SYSTEM)
        writer = RoleAssignmentWriter(
            self.session,
            self.uow,
            RoleRepository(self.session),
            UserRoleRepository(self.session),
            UserRepository(self.session),
            cast("object", _ConfigProbe()),  # type: ignore[arg-type]
        )

        with pytest.raises(RoleProtectedError):
            await writer.write(
                role_id=int(role.id),
                profile=RoleAssignmentProfile(status="disabled", version=role.version),
                user_ids=None,
            )

    async def test_user_type_exported(self) -> None:
        """用户 DTO 供编排回读（`SysUser` 可用）。"""
        user = await self.create_user(suffix="t2")

        assert isinstance(user, SysUser)

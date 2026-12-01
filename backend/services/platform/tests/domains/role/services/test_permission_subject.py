# pyright: reportPrivateUsage=false, reportUnknownMemberType=false
"""主体链角色解析（Kiwi 3162）：直接角色与岗位 / 部门链。

`services/permission_subject.py` 只保留**取数**部分：直接角色查本库 `sys_user_role`；岗位 / 部门链
按能力名取用产品主数据域只读出口（非严格模式降级为空集、严格模式上抛 `InternalError`）。

文件头关掉 `reportPrivateUsage`：`_fetch` / `_read_role_ids` / `_empty_role_ids` 是模块私有实现，
「非 2xx 即失败」「响应体非法回落空集」两条不变量只有直测才能锁住。
"""

from __future__ import annotations

from typing import cast

import pytest

from bms_core.collaboration.base import CapabilityEndpoint
from bms_core.collaboration.resolver import resolve_capability
from bms_core.collaboration.topology import (
    DEFAULT_TOPOLOGY_TENANT,
    TopologyEntry,
    TopologySnapshot,
    register_topology_snapshot,
)
from bms_core.collaboration.usage import (
    DEGRADE_EMPTY,
    CapabilityUsage,
    call_capability,
    register_capability_usages,
)
from bms_core.core.concurrent import (
    ConcurrentStableFrozenDict,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.exceptions import InternalError, ServiceUnavailableError
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest
from bms_core.services.module_registry import (
    CollaborationRecord,
    register_collaboration_records,
    register_domain_services,
)
from bms_platform import SERVICE_NAME
from bms_platform.capabilities import CAPABILITY_MDM_USER_ROLES
from bms_platform.domains.role.repositories.role import UserRoleRepository
from bms_platform.domains.role.services.permission_subject import (
    DeptPostRoleResolver,
    DirectRoleResolver,
    _empty_role_ids,
    _read_role_ids,
)
from tests_support.cases import PlatformTenantDbCase, PlatformUnitCase
from tests_support.collaboration import clear_collaboration_catalogs, isolated_collaboration_catalogs

pytestmark = pytest.mark.kiwi_id(3162)

_USER_ID = 4242


def _snapshot() -> TopologySnapshot:
    """默认拓扑快照：`mdm` 域由 `mdm` 单元承载。

    Returns:
        TopologySnapshot: 拓扑快照（版本 1）。
    """
    return TopologySnapshot(
        tenant_id=DEFAULT_TOPOLOGY_TENANT,
        version=1,
        entries=ConcurrentStableFrozenDict({"mdm": TopologyEntry(unit_key="mdm")}),
    )


def _capability(*, name: str, path: str = "/api/v1/mdm/user-roles") -> CollaborationRecord:
    """构造一条读能力记录。

    Args:
        name: 能力名。
        path: 访问面路径。

    Returns:
        CollaborationRecord: 能力记录。
    """
    return CollaborationRecord(
        name=name,
        domain="mdm",
        kind="read",
        contract_version="1.0.0",
        path=path,
    )


class _Response:
    """服务间调用响应替身（可配状态码与载荷）。"""

    auto_register = False

    def __init__(self, *, status_code: int = 200, payload: object = None) -> None:
        """初始化。

        Args:
            status_code: HTTP 状态码。
            payload: 响应体载荷。
        """
        self.status_code = status_code
        self._payload = payload

    def payload(self) -> object:
        """回带响应体。

        Returns:
            object: 响应体载荷。
        """
        return self._payload


class _ClientProbe:
    """服务间客户端替身：回带预设响应或抛出预设异常。"""

    auto_register = False

    def __init__(self, *, response: _Response | None = None, error: Exception | None = None) -> None:
        """初始化。

        Args:
            response: 预设响应（None 时用默认 200 空载荷）。
            error: 预设异常（优先抛出）。
        """
        self._response = response if response is not None else _Response(payload={"data": {"role_ids": []}})
        self._error = error
        self.requests: ConcurrentStableList[ServiceRequest] = ConcurrentStableList()

    async def call(self, request: ServiceRequest) -> _Response:
        """记录请求并回带响应。

        Args:
            request: 服务间请求。

        Returns:
            _Response: 预设响应。

        Raises:
            Exception: 预设异常。
        """
        self.requests.add(request)
        if self._error is not None:
            raise self._error
        return self._response


class TestDirectRoleResolver(PlatformTenantDbCase):
    """直接角色解析（本库 `sys_user_role`）。"""

    async def test_resolves_assigned_roles(self) -> None:
        """把用户持有的角色主键原样回带为集合。"""
        user = await self.create_user(suffix="pr1")
        role = await self.create_role(suffix="pr1")
        await self.create_user_role(role_id=int(role.id), user_id=int(user.id))
        resolver = DirectRoleResolver(UserRoleRepository(self.session))

        assert await resolver.resolve(user_id=int(user.id)) == ConcurrentStableSet({int(role.id)})

    async def test_resolves_empty_for_unassigned_user(self) -> None:
        """无分配的用户回空集。"""
        user = await self.create_user(suffix="pr2")

        assert not await DirectRoleResolver(UserRoleRepository(self.session)).resolve(user_id=int(user.id))

    async def test_declares_key_and_order(self) -> None:
        """解析器标识与执行序固定（主体链按序收敛）。"""
        resolver = DirectRoleResolver(UserRoleRepository(self.session))

        assert (resolver.key, resolver.order) == ("direct", 10)


class TestPayloadParsing(PlatformUnitCase):
    """响应体解析（只认 `data.role_ids` 里的整数，其余一律回落空集）。"""

    async def test_reads_integer_ids(self) -> None:
        """正常载荷取整数主键。"""
        assert set(_read_role_ids({"data": {"role_ids": [1, 2, 3]}})) == {1, 2, 3}

    async def test_ignores_non_integer_and_bool(self) -> None:
        """浮点 / 字符串 / 布尔一律忽略（布尔是 int 子类，须显式排除）。"""
        assert set(_read_role_ids({"data": {"role_ids": [1, "2", 3.0, True]}})) == {1}

    async def test_non_object_payload(self) -> None:
        """非对象载荷回落空集。"""
        assert not _read_role_ids(["data"])
        assert not _read_role_ids(None)

    async def test_data_not_object(self) -> None:
        """`data` 非对象回落空集。"""
        assert not _read_role_ids({"data": [1, 2]})

    async def test_role_ids_not_sequence(self) -> None:
        """`role_ids` 不是列表 / 元组时回落空集。"""
        assert not _read_role_ids({"data": {"role_ids": "1,2"}})
        assert not _read_role_ids({"data": {"role_ids": {"a": 1}}})

    async def test_tuple_payload_accepted(self) -> None:
        """元组与列表同口径（序列都接受）。"""
        assert set(_read_role_ids({"data": {"role_ids": (5, 6)}})) == {5, 6}

    async def test_empty_fallback(self) -> None:
        """降级兜底恒为空集。"""
        assert not _empty_role_ids()


class TestDeptPostRoleResolver(PlatformTenantDbCase):
    """岗位 / 部门链解析（能力声明 + 客户端替身）。"""

    async def setup_layer(self) -> None:
        """用例前保存并清空协作域登记（进程级全局，收尾恢复）。"""
        await super().setup_layer()
        self._stack.enter_context(isolated_collaboration_catalogs())
        register_domain_services(ConcurrentStableFrozenDict({"mdm": "mdm"}))
        register_topology_snapshot(_snapshot())
        register_collaboration_records((_capability(name=CAPABILITY_MDM_USER_ROLES),))

    def _resolver(self, probe: _ClientProbe, *, require_roles: bool = False) -> DeptPostRoleResolver:
        """构造解析器。

        Args:
            probe: 客户端替身。
            require_roles: 严格模式。

        Returns:
            DeptPostRoleResolver: 解析器。
        """
        return DeptPostRoleResolver(cast("BaseServiceClient", probe), require_roles=require_roles)

    async def test_capability_declares_path_and_branch(self) -> None:
        """能力取用结果带业务域 / 访问面（解析器不写死对端服务与路径）。"""
        endpoint = resolve_capability(CAPABILITY_MDM_USER_ROLES)

        assert isinstance(endpoint, CapabilityEndpoint)
        assert (endpoint.domain, endpoint.path) == ("mdm", "/api/v1/mdm/user-roles")

    async def test_fetch_returns_ids(self) -> None:
        """正常响应按 `data.role_ids` 回带集合。"""
        probe = _ClientProbe(response=_Response(payload={"data": {"role_ids": [7, 8]}}))
        resolver = self._resolver(probe)

        assert await resolver.resolve(user_id=_USER_ID) == ConcurrentStableSet({7, 8})

    async def test_fetch_rejects_non_2xx(self) -> None:
        """非 200 响应转「跨产品域不可用」（10007）。"""
        probe = _ClientProbe(response=_Response(status_code=503, payload={}))
        resolver = self._resolver(probe)

        with pytest.raises(ServiceUnavailableError):
            await resolver._fetch(resolve_capability(CAPABILITY_MDM_USER_ROLES), user_id=_USER_ID)

    async def test_non_strict_passes_through_failure_without_degrade(self) -> None:
        """未声明降级时调用失败原样上抛。"""
        probe = _ClientProbe(error=RuntimeError("对端不可达"))
        resolver = self._resolver(probe)

        with pytest.raises(RuntimeError):
            await resolver.resolve(user_id=_USER_ID)

    async def test_non_strict_degrades_to_empty(self) -> None:
        """声明 `degrade = empty` 时调用失败回落空集。"""
        register_capability_usages(
            SERVICE_NAME,
            (CapabilityUsage(name=CAPABILITY_MDM_USER_ROLES, degrade=DEGRADE_EMPTY, reason="主数据未就绪"),),
        )
        probe = _ClientProbe(error=RuntimeError("对端不可达"))

        assert not await self._resolver(probe).resolve(user_id=_USER_ID)

    async def test_non_strict_degrades_on_resolve_failure(self) -> None:
        """能力未声明但已声明降级时，取用失败也回落空集（启动窗口常态）。"""
        register_capability_usages(
            SERVICE_NAME,
            (CapabilityUsage(name="mdm.mdm.absent", degrade=DEGRADE_EMPTY, reason="产品后起"),),
        )
        probe = _ClientProbe()

        async def _endpoint_call(endpoint: CapabilityEndpoint) -> object:
            """占位调用（本分支在取用阶段就失败，不会进入这里）。

            Args:
                endpoint: 能力取用结果。

            Returns:
                object: 不会返回。
            """
            del endpoint
            raise AssertionError("取用失败时不应进入调用")

        result = await call_capability(
            "mdm.mdm.absent",
            consumer=SERVICE_NAME,
            metrics=None,
            call=_endpoint_call,
            fallback=_empty_role_ids,
        )

        assert not result
        assert not probe.requests

    async def test_strict_mode_returns_ids(self) -> None:
        """严格模式成功时直接回带集合（不走降级通道）。"""
        probe = _ClientProbe(response=_Response(payload={"data": {"role_ids": [11]}}))

        assert await self._resolver(probe, require_roles=True).resolve(user_id=_USER_ID) == ConcurrentStableSet({11})

    async def test_strict_mode_wraps_failure(self) -> None:
        """严格模式失败一律转 `InternalError`（10002）。"""
        probe = _ClientProbe(error=RuntimeError("对端不可达"))

        with pytest.raises(InternalError):
            await self._resolver(probe, require_roles=True).resolve(user_id=_USER_ID)

    async def test_strict_mode_wraps_undeclared_capability(self) -> None:
        """严格模式下能力未声明同样转 `InternalError`。"""
        clear_collaboration_catalogs()
        probe = _ClientProbe()

        with pytest.raises(InternalError):
            await self._resolver(probe, require_roles=True).resolve(user_id=_USER_ID)

    async def test_declares_key_and_order(self) -> None:
        """解析器标识与执行序固定（岗位 / 部门链排在直接角色之后）。"""
        resolver = self._resolver(_ClientProbe())

        assert (resolver.key, resolver.order) == ("dept_post", 20)

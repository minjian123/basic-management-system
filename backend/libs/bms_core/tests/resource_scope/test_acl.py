"""资源级 ACL 接入约束（Kiwi 2748）：判定顺序固定、声明才启用、未声明不查。

为什么钉住：资源级 ACL 是产品特有扩展，基座只给顺序与约束，顺序本身就是安全边界——
① 基座 RBAC 必须先过（否则查资源会泄露「资源存在性」）；② 形态校验只做形态、**不查登记表**
（避免在 ACL 前暴露资源是否登记）；④ 作用域归属最终兜底（ACL 说允许也越不过归属）。
另外「产品未声明 `resource_acl` 扩展点即跳过 ③」——未声明却执行会拿占位实现把请求打成配置错。
"""
# pyright: reportArgumentType=false, reportAssignmentType=false, reportAttributeAccessIssue=false, reportCallIssue=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import Request

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList, ConcurrentStableSet
from bms_core.core.context import (
    reset_current_tenant_id,
    set_current_tenant_id,
    set_current_user_id,
)
from bms_core.core.exceptions import ParamError
from bms_core.core.exceptions import PermissionError as BmsPermissionError
from bms_core.db.tenant import TenantContext
from bms_core.extension.base import RESOURCE_ACL_KEY, ExtensionRequirement
from bms_core.permission.snapshot import PermissionSnapshot, set_current_permission_snapshot
from bms_core.resource_scope import acl as acl_module
from bms_core.resource_scope.acl import (
    AclContext,
    BaseResourceAcl,
    current_roles,
    get_resource_acl,
    require_resource_access,
)
from bms_core.resource_scope.base import ResourceScopeKey
from bms_core.resource_scope.resolver import ResolvedScope
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2748)


def _request(
    *,
    path: ConcurrentStableDict[str, str] | None = None,
    query: ConcurrentStableDict[str, str] | None = None,
    app: object = None,
) -> Request:
    """构造请求对象。

    Args:
        path: 路径参数。
        query: 查询参数。
        app: 应用对象。

        Returns:
            Request: 请求对象。
    """
    return cast(
        "Request",
        SimpleNamespace(
            path_params=ConcurrentStableDict(path or {}),
            query_params=ConcurrentStableDict(query or {}),
            app=app,
        ),
    )


class _Acl(BaseResourceAcl):
    """记录判定入参的 ACL 实现（用例用）。"""

    def __init__(self) -> None:
        """初始化。"""
        self.calls: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList()
        self.last: AclContext | None = None

    def check(self, ctx: AclContext, *, action: str) -> None:
        """记录一次判定（不拒绝）。

        Args:
            ctx: 判定入参。
            action: 动作名。
        """
        self.last = ctx
        self.calls = ConcurrentStableFrozenList([*self.calls, action])


class _Resolver:
    """固定返回作用域的解析器（只实现依赖用到的 `require`）。"""

    def __init__(self) -> None:
        """初始化。"""
        self.calls = 0

    async def require(self, **kwargs: object) -> ResolvedScope:
        """返回固定作用域。

        Args:
            **kwargs: 判定入参（忽略）。

        Returns:
            ResolvedScope: 固定作用域。
        """
        del kwargs
        self.calls += 1
        return ResolvedScope(
            tenant=TenantContext(code="t1", db_key="tenant_t1", name="t1"), key=ResourceScopeKey(1, "bms")
        )


class TestContextAndPort(UnitCase):
    """判定入参与端口。"""

    async def test_context_defaults(self) -> None:
        """角色缺省空集合、资源与操作人可空。"""
        ctx = AclContext(tenant_id=1, module_key="bms")

        assert isinstance(ctx.roles, ConcurrentStableFrozenList)
        assert len(ctx.roles) == 0
        assert (ctx.resource_type, ctx.resource_key, ctx.user_id) == (None, None, None)

    async def test_port_identity(self) -> None:
        """端口标识取扩展点键，抽象面只有 `check`。"""
        assert BaseResourceAcl.key == RESOURCE_ACL_KEY
        assert BaseResourceAcl.__abstractmethods__ == frozenset({"check"})


class TestRoles(UnitCase):
    """角色读取：唯一出口。"""

    async def test_without_snapshot_is_empty(self) -> None:
        """无权限快照即无角色（服务身份 / 未装载快照）。"""
        set_current_permission_snapshot(None)

        assert len(current_roles()) == 0

    async def test_with_snapshot_is_sorted_text(self) -> None:
        """取自快照角色集合，转十进制字符串并按主键升序去重。"""
        set_current_permission_snapshot(PermissionSnapshot(role_ids=ConcurrentStableSet({30, 10, 20})))

        assert list(current_roles()) == ["10", "20", "30"]


class TestInjection(UnitCase):
    """依赖注入：按装配配置解析 ACL 实现。"""

    async def test_resolves_plugin(self, monkeypatch: Any) -> None:
        """从请求装配配置解析实现。"""
        sentinel = object()
        monkeypatch.setattr(acl_module, "resolve_plugin", lambda *args, **kwargs: sentinel)
        app = SimpleNamespace(
            state=SimpleNamespace(settings=SimpleNamespace(resource_acl=SimpleNamespace(provider="x")))
        )

        assert get_resource_acl(_request(app=app)) is sentinel


class TestDeclared(UnitCase):
    """扩展点声明判定。"""

    async def test_no_state_attribute_means_undeclared(self) -> None:
        """应用未挂扩展声明即视为未声明（多数产品无资源级授权）。"""
        assert acl_module._declared(_request(app=SimpleNamespace(state=SimpleNamespace()))) is False  # pyright: ignore[reportPrivateUsage]

    async def test_empty_or_unrelated_requirements(self) -> None:
        """空清单 / 只有别的扩展点都视为未声明。"""
        empty = SimpleNamespace(state=SimpleNamespace(extension_requirements=[]))
        other = SimpleNamespace(state=SimpleNamespace(extension_requirements=[ExtensionRequirement("scope_rule", "x")]))

        assert acl_module._declared(_request(app=empty)) is False  # pyright: ignore[reportPrivateUsage]
        assert acl_module._declared(_request(app=other)) is False  # pyright: ignore[reportPrivateUsage]

    async def test_matching_requirement_declares(self) -> None:
        """声明了 `resource_acl` 扩展点即启用第 ③ 步。"""
        app = SimpleNamespace(
            state=SimpleNamespace(extension_requirements=[ExtensionRequirement(RESOURCE_ACL_KEY, "biz_acl")])
        )

        assert acl_module._declared(_request(app=app)) is True  # pyright: ignore[reportPrivateUsage]


class TestTenantRequirement(UnitCase):
    """租户上下文：资源级判定必须有租户主键。"""

    async def test_missing_tenant_is_param_error(self) -> None:
        """无租户上下文即参数错（不构成资源级判定）。"""
        with pytest.raises(ParamError, match="缺少租户上下文"):
            acl_module._tenant_id_required()  # pyright: ignore[reportPrivateUsage]

    async def test_non_numeric_tenant_is_param_error(self) -> None:
        """租户主键非十进制即参数错。"""
        token = set_current_tenant_id("abc")
        try:
            with pytest.raises(ParamError, match="租户上下文主键非法"):
                acl_module._tenant_id_required()  # pyright: ignore[reportPrivateUsage]
        finally:
            reset_current_tenant_id(token)

    async def test_numeric_tenant_is_returned(self) -> None:
        """十进制主键转整数返回。"""
        token = set_current_tenant_id("42")
        try:
            assert acl_module._tenant_id_required() == 42  # pyright: ignore[reportPrivateUsage]
        finally:
            reset_current_tenant_id(token)


class TestDependency(UnitCase):
    """组合依赖：RBAC → 形态 → ACL → 归属。"""

    async def setup_layer(self) -> None:
        """准备 RBAC 替身与解析器替身（每个用例独立）。"""
        await super().setup_layer()
        self.acl = _Acl()
        self.resolver = _Resolver()
        self.rbac_calls = 0

    def _patch(self, monkeypatch: Any, *, declared: bool) -> None:
        """装配依赖所需的替身。

        Args:
            monkeypatch: pytest 补丁工具。
            declared: 是否声明资源级 ACL。
        """

        async def _rbac(request: Request) -> None:
            del request
            self.rbac_calls += 1

        monkeypatch.setattr(acl_module, "require_permission", lambda permission: _rbac)
        monkeypatch.setattr(acl_module, "get_resource_acl", lambda request: self.acl)
        monkeypatch.setattr(acl_module, "get_scope_resolver", lambda request: self.resolver)
        requirements = [ExtensionRequirement(RESOURCE_ACL_KEY, "biz_acl")] if declared else []
        self._app = SimpleNamespace(
            state=SimpleNamespace(extension_requirements=requirements, settings=SimpleNamespace())
        )

    async def test_rbac_runs_first(self, monkeypatch: Any) -> None:
        """基座 RBAC 未过即终止（不查资源、不进 ACL）。"""
        self._patch(monkeypatch, declared=True)

        def _deny(permission: str) -> Any:
            del permission

            async def _dep(request: Request) -> None:
                del request
                raise BmsPermissionError("权限不足")

            return _dep

        monkeypatch.setattr(acl_module, "require_permission", _deny)
        dependency = require_resource_access("bms:read", module_key="bms")
        request = _request(path={"resource_key": "user"}, app=self._app)

        with pytest.raises(BmsPermissionError):
            await dependency(request)
        assert len(self.acl.calls) == 0

    async def test_undeclared_skips_acl(self, monkeypatch: Any) -> None:
        """未声明扩展点即跳过 ACL，但归属校验照常执行。"""
        self._patch(monkeypatch, declared=False)
        dependency = require_resource_access("bms:read", module_key="bms")
        request = _request(path={"resource_key": "user"}, app=self._app)

        scope = await dependency(request)

        assert scope.module_key == "bms"
        assert len(self.acl.calls) == 0
        assert self.resolver.calls == 1

    async def test_declared_builds_context_and_calls_acl(self, monkeypatch: Any) -> None:
        """声明后构造判定入参并调用 ACL（动作缺省取权限码动词）。"""
        self._patch(monkeypatch, declared=True)
        set_current_user_id(9)
        token = set_current_tenant_id("1")
        try:
            dependency = require_resource_access("bms:consume", module_key="bms", resource_type="bms.user")
            request = _request(path={"resource_key": "user"}, app=self._app)

            await dependency(request)
        finally:
            reset_current_tenant_id(token)

        assert list(self.acl.calls) == ["consume"]
        assert self.acl.last is not None
        assert (self.acl.last.user_id, self.acl.last.tenant_id) == (9, 1)

    async def test_declared_requires_tenant_context(self, monkeypatch: Any) -> None:
        """声明了 ACL 但无租户上下文即参数错（不放行）。"""
        self._patch(monkeypatch, declared=True)
        dependency = require_resource_access("bms:read", module_key="bms")
        request = _request(path={"resource_key": "user"}, app=self._app)

        with pytest.raises(ParamError, match="缺少租户上下文"):
            await dependency(request)

    async def test_declared_rejects_illegal_identifier(self, monkeypatch: Any) -> None:
        """标识形态非法即参数错（形态校验不查登记表）。"""
        self._patch(monkeypatch, declared=True)
        token = set_current_tenant_id("1")
        try:
            dependency = require_resource_access("bms:read", module_key="bms")
            request = _request(path={"resource_key": "bad-key"}, app=self._app)

            with pytest.raises(ParamError, match="资源标识形态非法"):
                await dependency(request)
        finally:
            reset_current_tenant_id(token)

    async def test_owner_param_is_forwarded(self, monkeypatch: Any) -> None:
        """`owner=True` 时把归属租户一并交给作用域解析。"""
        self._patch(monkeypatch, declared=False)
        captured: ConcurrentStableDict[str, object] = ConcurrentStableDict()

        async def _require(**kwargs: object) -> ResolvedScope:
            captured.update(kwargs)
            return ResolvedScope(
                tenant=TenantContext(code="t1", db_key="tenant_t1", name="t1"), key=ResourceScopeKey(1, "bms")
            )

        monkeypatch.setattr(self.resolver, "require", _require)
        dependency = require_resource_access("bms:read", module_key="bms", owner=True)
        request = _request(path={"resource_key": "user"}, query={"owner_tenant_id": "1"}, app=self._app)

        await dependency(request)

        assert captured.get("owner_tenant_id") == 1

    async def test_owner_reads_query_param_only_when_required(self, monkeypatch: Any) -> None:
        """未启用 `owner` 时不读归属参数（缺参不报错）。"""
        self._patch(monkeypatch, declared=False)
        dependency = require_resource_access("bms:read", module_key="bms")
        request = _request(path={"resource_key": "user"}, app=self._app)

        assert (await dependency(request)).module_key == "bms"

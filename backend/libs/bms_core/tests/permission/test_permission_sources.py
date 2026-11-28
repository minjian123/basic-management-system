"""校验契约与缓存键（Kiwi 2636）：依赖工厂、模块门禁、键派生、数据来源注册表。

为什么这层要测：`require_permission` 是绝大多数业务端点的鉴权入口——它要是漏了模块门禁，
未开通的产品模块仍能被调用；审计留痕用 `setdefault` 保留首个权限码，写错就把多权限端点的主权限记成次要码。
缓存键派生错一位，失效就变成「改了权限但旧快照还在用」，这是权限系统最难排查的故障。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.cache.base import GLOBAL_TENANT
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.core.context import current_tenant, current_tenant_id
from bms_core.core.exceptions import PermissionError
from bms_core.core.plugin import NULL_PLUGIN_NAME
from bms_core.permission import base as base_module
from bms_core.permission import sources as sources_module
from bms_core.permission.base import (
    BasePermissionChecker,
    get_permission_checker,
    prepare_permission_dependency,
    require_permission,
)
from bms_core.permission.sources import (
    DEFAULT_PERMISSION_DATA_SOURCE_KEY,
    BasePermissionDataSource,
    DataScopeRule,
    PermissionGrant,
    PermissionMetadata,
    PermissionSubjectData,
    current_permission_data_source,
    current_permission_data_source_factory,
    has_permission_data_source,
    register_permission_data_source,
    register_permission_data_source_factory,
    reset_permission_data_sources,
)
from bms_core.permission.version import (
    METADATA_LAYER,
    PERMISSION_CACHE_DOMAIN,
    PERMISSION_VERSION_BUSINESS_KEY,
    RULE_FINGERPRINT_LENGTH,
    SNAPSHOT_LAYER,
    SUBJECT_LAYER,
    permission_metadata_key,
    permission_rule_key,
    permission_snapshot_key,
    permission_subject_key,
    permission_user_cache_key,
    permission_user_token,
    permission_version_key,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2636)


class _Checker(BasePermissionChecker):
    """权限校验替身（可配置结论，记录预加载）。"""

    def __init__(self, allowed: bool = True) -> None:
        """初始化。

        Args:
            allowed: `check` 的返回结论。
        """
        self.allowed = allowed
        self.prepared = ConcurrentStableList[object]()
        self.checked = ConcurrentStableList[str]()

    async def aprepare(self, *, request: Any) -> None:
        """记录预加载调用。

        Args:
            request: 请求对象。
        """
        self.prepared.add(request)

    def check(self, code: str) -> bool:
        """记录并返回预置结论。

        Args:
            code: 权限码。

        Returns:
            bool: 预置结论。
        """
        self.checked.add(code)
        return self.allowed


class _Gate:
    """租户模块门禁替身。"""

    def __init__(self) -> None:
        """初始化调用记录。"""
        self.calls = ConcurrentStableList[dict[str, object]]()

    async def ensure(self, *, tenant_id: int, tenant_code: str | None, module_key: str) -> None:
        """记录门禁校验入参。

        Args:
            tenant_id: 租户主键。
            tenant_code: 租户编码。
            module_key: 产品模块键。
        """
        self.calls.add({"tenant_id": tenant_id, "tenant_code": tenant_code, "module_key": module_key})


def _request() -> Any:
    """构造最小请求替身（依赖只用到 scope 与其自身）。

    Returns:
        Any: 请求替身。
    """
    return SimpleNamespace(scope={}, app=SimpleNamespace(state=SimpleNamespace()))


class TestCheckerContract(UnitCase):
    """契约元信息、缺省预加载与强制校验。"""

    async def test_contract_metadata(self) -> None:
        """能力键 / 插件键 / 占位名对齐插件体系。"""
        assert (BasePermissionChecker.key, BasePermissionChecker.plugin_key) == ("permission", "permission")
        assert BasePermissionChecker.plugin_name == NULL_PLUGIN_NAME

    async def test_default_aprepare_is_noop(self) -> None:
        """基类预加载钩子默认什么都不做。"""
        assert await BasePermissionChecker.aprepare(cast("Any", _Checker()), request=_request()) is None

    async def test_require_raises_when_missing(self) -> None:
        """不持权限码抛权限错误并带上权限码。"""
        _Checker().require("sys:user:view")
        with pytest.raises(PermissionError, match="缺少权限：sys:user:create"):
            _Checker(allowed=False).require("sys:user:create")

    async def test_provider_resolves_by_configured_plugin(self) -> None:
        """按配置 provider 解析并校验契约版本。"""
        calls = ConcurrentStableList[tuple[object, ...]]()

        def _resolve(*args: object, **kwargs: object) -> object:
            """记录解析入参。

            Args:
                *args: 位置参数。
                **kwargs: 关键字参数。

            Returns:
                object: 哨兵。
            """
            calls.add((*args, kwargs.get("expected_version")))
            return "checker"

        self.monkeypatch.setattr(base_module, "resolve_plugin", _resolve)
        request = SimpleNamespace(
            app=SimpleNamespace(
                state=SimpleNamespace(settings=SimpleNamespace(permission=SimpleNamespace(provider="null")))
            )
        )
        assert get_permission_checker(cast("Any", request)) == "checker"
        assert calls[0] == ("permission", "null", BasePermissionChecker.contract_version)


class TestRequirePermission(UnitCase):
    """依赖工厂：审计留痕、预加载、校验与模块门禁。"""

    async def test_records_audit_action_and_prepares(self) -> None:
        """首个权限码写入审计位（后续码不覆盖），预加载先于校验。"""
        checker = _Checker()
        self.monkeypatch.setattr(base_module, "get_permission_checker", lambda request: checker)
        self.monkeypatch.setattr(base_module, "module_for_business", lambda business: None)
        request = _request()
        dependency = require_permission("sys:user:create")
        await dependency(request)
        assert request.scope["state"]["audit_action"] == "sys:user:create"
        assert list(checker.prepared) == [request]
        assert list(checker.checked) == ["sys:user:create"]
        # 同一请求再挂一个依赖：审计位保留首个
        await require_permission("sys:user:delete")(request)
        assert request.scope["state"]["audit_action"] == "sys:user:create"

    async def test_rejects_when_checker_denies(self) -> None:
        """校验不过即抛，不进入模块门禁。"""
        self.monkeypatch.setattr(base_module, "get_permission_checker", lambda request: _Checker(allowed=False))
        with pytest.raises(PermissionError):
            await require_permission("sys:user:create")(_request())

    async def test_module_gate_is_checked_for_known_business(self) -> None:
        """业务段命中产品模块且有租户时校验门禁。"""
        gate = _Gate()
        self.monkeypatch.setattr(base_module, "get_permission_checker", lambda request: _Checker())
        self.monkeypatch.setattr(base_module, "module_for_business", lambda business: "msg")
        self.monkeypatch.setattr(base_module, "get_tenant_module_gate", lambda request: gate)
        self.monkeypatch.setattr(base_module, "_current_tenant_id", lambda: 9)
        token = current_tenant.set("demo")
        try:
            await require_permission("msg:message:send")(_request())
        finally:
            current_tenant.reset(token)
        assert list(gate.calls) == [{"tenant_id": 9, "tenant_code": "demo", "module_key": "msg"}]

    async def test_module_gate_skipped_without_business_or_tenant(self) -> None:
        """无产品模块或无租户上下文时跳过门禁。"""
        gate = _Gate()
        self.monkeypatch.setattr(base_module, "get_permission_checker", lambda request: _Checker())
        self.monkeypatch.setattr(base_module, "get_tenant_module_gate", lambda request: gate)
        self.monkeypatch.setattr(base_module, "module_for_business", lambda business: None)
        self.monkeypatch.setattr(base_module, "_current_tenant_id", lambda: 9)
        await require_permission("sys:x")(_request())
        self.monkeypatch.setattr(base_module, "module_for_business", lambda business: "msg")
        self.monkeypatch.setattr(base_module, "_current_tenant_id", lambda: None)
        await require_permission("msg:x")(_request())
        assert gate.calls == ConcurrentStableList()

    async def test_dependency_skips_prepare_when_absent(self) -> None:
        """实现没有预加载钩子时直接校验（不因缺钩子抛错）。"""
        plain = _Checker()
        # 把预加载钩子置为不可调用（模拟早期实现没有该钩子）
        cast("Any", plain).aprepare = None
        self.monkeypatch.setattr(base_module, "get_permission_checker", lambda request: plain)
        self.monkeypatch.setattr(base_module, "module_for_business", lambda business: None)
        await require_permission("sys:x")(_request())

    async def test_prepare_only_dependency(self) -> None:
        """「仅预加载」依赖只调 aprepare，不校验。"""
        checker = _Checker(allowed=False)
        self.monkeypatch.setattr(base_module, "get_permission_checker", lambda request: checker)
        request = _request()
        await prepare_permission_dependency()(request)
        assert list(checker.prepared) == [request]
        assert checker.checked == ConcurrentStableList()

    async def test_current_tenant_id_parsing(self) -> None:
        """租户主键为空 / 非数字返回 None，正常值转 int。"""
        assert base_module._current_tenant_id() is None
        token = current_tenant_id.set("not-a-number")
        try:
            assert base_module._current_tenant_id() is None
        finally:
            current_tenant_id.reset(token)
        token = current_tenant_id.set("42")
        try:
            assert base_module._current_tenant_id() == 42
        finally:
            current_tenant_id.reset(token)


class TestVersionKeys(UnitCase):
    """缓存键派生：统一前缀、全局兜底、层级段、内容指纹。"""

    async def test_version_key_uses_cache_key_format(self) -> None:
        """版本键走统一缓存键格式，租户为空落 global。"""
        assert permission_version_key("demo") == f"bms:demo:{PERMISSION_CACHE_DOMAIN}:{PERMISSION_VERSION_BUSINESS_KEY}"
        assert (
            permission_version_key(None)
            == f"bms:{GLOBAL_TENANT}:{PERMISSION_CACHE_DOMAIN}:{PERMISSION_VERSION_BUSINESS_KEY}"
        )

    async def test_layer_keys_layout(self) -> None:
        """用户缓存键走对外格式；三层键与用户索引按 `|` 分段且全局兜底。"""
        assert permission_user_cache_key("demo", 7, 3) == "bms:demo:perm:7:3"
        assert permission_subject_key("src", "demo", 7, 3) == f"src|{SUBJECT_LAYER}|demo|7|3"
        assert permission_snapshot_key("src", None, 7, 3) == f"src|{SNAPSHOT_LAYER}|{GLOBAL_TENANT}|7|3"
        assert permission_metadata_key("src", "zh-CN", 3) == f"src|{METADATA_LAYER}|zh-CN|3"
        assert permission_user_token("src", None, 7) == f"src|{GLOBAL_TENANT}|7"

    async def test_rule_key_is_content_addressed(self) -> None:
        """规则键按内容指纹：键序无关、内容变则键变。"""
        first = permission_rule_key(
            data_source_key="user",
            policy_type="dept",
            config=ConcurrentStableList([ConcurrentStableDict({"a": 1, "b": 2})]),
        )
        second = permission_rule_key(
            data_source_key="user",
            policy_type="dept",
            config=[{"b": 2, "a": 1}],
        )
        assert first is not None and second is not None
        assert first == second
        assert first.split("|")[:2] == ["user", "dept"]
        assert len(first.split("|")[2]) == RULE_FINGERPRINT_LENGTH
        changed = permission_rule_key(data_source_key="user", policy_type="dept", config=[{"a": 9}])
        assert changed != first

    async def test_rule_key_returns_none_when_unserializable(self) -> None:
        """含不可序列化对象时放弃缓存（返回 None，由调用方退化为直接求值）。"""
        assert permission_rule_key(data_source_key="user", policy_type="dept", config=[object()]) is None

    async def test_canonical_rejects_foreign_objects(self) -> None:
        """规范化只接受标量 / 映射 / 序列，其余抛 TypeError。"""
        assert version_canonical({"a": [1, {"b": None}]}) == {"a": [1, {"b": None}]}
        with pytest.raises(TypeError, match="不可规范化"):
            version_canonical(object())


def version_canonical(value: object) -> object:
    """调用版本模块的内部规范化函数（避免在用例里重复实现）。

    Args:
        value: 待规范化值。

    Returns:
        object: 规范化结果。
    """
    from bms_core.permission import version as version_module

    return version_module._canonical(value)


class TestSources(UnitCase):
    """数据来源契约默认值与注册表。"""

    async def test_contract_defaults(self) -> None:
        """四类契约的默认值（集合类初始化、版本 0）。"""
        grant = PermissionGrant(perm_type="menu", target_id=3)
        assert (grant.perm_type, grant.target_id) == ("menu", 3)
        rule = DataScopeRule(data_source_key="user", policy_type="dept")
        assert isinstance(rule.config, ConcurrentStableList)
        subject = PermissionSubjectData()
        assert isinstance(subject.role_ids, ConcurrentStableSet)
        assert isinstance(subject.role_types, ConcurrentStableDict)
        assert (len(subject.grants), len(subject.data_scope_rules), len(subject.field_perms)) == (0, 0, 0)
        metadata = PermissionMetadata()
        assert metadata.version == 0

    async def test_source_contract_key(self) -> None:
        """数据来源契约标识与抽象方法存在。"""
        assert BasePermissionDataSource.key == DEFAULT_PERMISSION_DATA_SOURCE_KEY

    async def test_register_instance_and_take_last(self) -> None:
        """实例登记同 key 覆盖、多个 key 取最后；工厂同理。"""
        reset_permission_data_sources()
        try:
            assert has_permission_data_source() is False
            first = SimpleNamespace(key="a", tag="first")
            second = SimpleNamespace(key="b", tag="second")
            register_permission_data_source(cast("Any", first))
            register_permission_data_source(cast("Any", second))
            assert current_permission_data_source() is second
            assert has_permission_data_source() is True

            factory = cast("Any", lambda request: None)
            register_permission_data_source_factory("f1", factory)
            assert current_permission_data_source_factory() is factory
        finally:
            reset_permission_data_sources()
        assert has_permission_data_source() is False
        assert current_permission_data_source() is None

    async def test_factory_alone_counts_as_registered(self) -> None:
        """只登记请求级工厂也算「已有数据来源」。"""
        reset_permission_data_sources()
        try:
            register_permission_data_source_factory("only-factory", cast("Any", lambda request: None))
            assert has_permission_data_source() is True
            assert current_permission_data_source() is None
        finally:
            reset_permission_data_sources()

    async def test_reset_clears_both_registries(self) -> None:
        """清空实例与工厂两张表。"""
        register_permission_data_source(cast("Any", SimpleNamespace(key="x")))
        register_permission_data_source_factory("y", cast("Any", lambda request: None))
        reset_permission_data_sources()
        assert (current_permission_data_source(), current_permission_data_source_factory()) == (None, None)
        assert ConcurrentStableDict() == sources_module._SOURCES
        assert ConcurrentStableDict() == sources_module._FACTORIES

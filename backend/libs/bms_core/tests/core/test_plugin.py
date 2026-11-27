"""插件机制（Kiwi 2608）：登记元信息、构建校验、实例缓存与按应用隔离解析。

为什么构建校验要逐条造反例：注册表是进程级唯一事实源，校验漏一条就会把「重名 / 抽象类 /
半成品实现」带进运行期，表现为某个能力域随机拿到另一个实现——这类错在业务侧极难定位，
只能靠在构建期把每条拒绝路径跑出来。解析侧则钉住「缓存身份」与「按应用优先」两条：
前者防止每次请求重建实例，后者防止多服务同进程时拿到别家应用的实例。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from abc import ABC, abstractmethod
from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core import plugin
from bms_core.core.capability import BaseNullObject
from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.context import reset_current_app, set_current_app
from bms_core.core.exceptions import PluginError
from bms_core.core.plugin import BasePluggable, PluginRegistry
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2608)


class _Alpha(BasePluggable):
    """普通插件实现（不进默认注册表）。"""

    plugin_key = "demo"
    plugin_name = "alpha"
    auto_register = False


class _Beta(_Alpha):
    """同键不同名的实现。"""

    plugin_name = "beta"


class _NullImpl(BasePluggable, BaseNullObject):
    """空实现：未声明实现名时应登记为 `null`，describe 带占位后缀。"""

    plugin_key = "demo"
    auto_register = False


class _NeedsDep(BasePluggable):
    """构造需要参数：不自动登记（必须显式工厂）。"""

    plugin_key = "demo"
    plugin_name = "needs-dep"
    auto_register = False

    def __init__(self, dep: object) -> None:
        """保存依赖。

        Args:
            dep: 依赖。
        """
        self.dep = dep


class _Variadic(BasePluggable):
    """可变参数构造：无默认值但属 VAR_POSITIONAL，视为可零参实例化。"""

    plugin_key = "demo"
    plugin_name = "variadic"
    auto_register = False

    def __init__(self, *args: object) -> None:
        """接收任意参数。

        Args:
            *args: 参数。
        """
        self.args = args


class _AbstractImpl(BasePluggable, ABC):
    """抽象实现：构建期剔除 / 显式登记拒绝。"""

    plugin_key = "demo"
    plugin_name = "abstract"
    auto_register = False

    @abstractmethod
    def run(self) -> None:
        """抽象方法。"""


def _make(plugin_key: str, plugin_name: str, **attrs: Any) -> type[BasePluggable]:
    """动态造一个不自动收集的插件类。

    Args:
        plugin_key: 插件键。
        plugin_name: 实现名。
        **attrs: 附加类属性（可覆盖 `key` 等）。

    Returns:
        type[BasePluggable]: 插件类。
    """
    namespace = {
        "plugin_key": plugin_key,
        "plugin_name": plugin_name,
        "auto_register": False,
        **attrs,
    }
    return cast("type[BasePluggable]", type(f"_{plugin_key}_{plugin_name}", (BasePluggable,), namespace))


class TestRegistrationMetadata(UnitCase):
    """登记元信息与生命周期默认实现。"""

    async def test_key_and_name_fallbacks(self) -> None:
        """插件键回退 `key`；未声明实现名且非 Null 时为空（构建期跳过）。"""

        class _Plain(BasePluggable):
            key = "fallback-key"
            auto_register = False

        plain = cast("type[BasePluggable]", _Plain)
        assert plugin._registration_key(plain) == "fallback-key"
        assert plugin._registration_name(plain) == ""
        assert _Plain().describe() == "fallback-key:@0.1.0"

    async def test_null_subclass_registers_as_null(self) -> None:
        """`BaseNullObject` 子类未声明实现名时取 `null`，describe 追加占位说明。"""
        assert plugin._registration_name(_NullImpl) == plugin.NULL_PLUGIN_NAME
        assert _NullImpl().describe() == "demo:null@0.1.0（占位实现，待回补真实实现）"

    async def test_declared_plugin_name_wins(self) -> None:
        """类自身声明的实现名直接生效（端口基类的声明不被继承，见 `_registration_name`）。"""
        assert plugin._registration_name(_Alpha) == "alpha"
        assert _Alpha().describe() == "demo:alpha@0.1.0"

    async def test_constructor_argument_detection(self) -> None:
        """无默认值的位置 / 关键字参数才算「需显式参数」；可变参数不算。"""
        assert plugin._requires_constructor_args(_NeedsDep) is True
        assert plugin._requires_constructor_args(_Alpha) is False
        assert plugin._requires_constructor_args(_Variadic) is False

    async def test_lifecycle_defaults_are_noop(self) -> None:
        """`setup` / `aclose` 默认空实现（可重复调用，释放幂等）。"""
        instance = _Alpha()

        assert await instance.setup() is None
        assert await instance.aclose() is None
        assert await instance.aclose() is None


class TestAutoCollection(UnitCase):
    """`__init_subclass__` 自动收集：只收 `auto_register=True` 的子类。"""

    async def test_collects_only_opted_in(self) -> None:
        """默认替身注册表：opt-in 子类进候选，opt-out 不进。"""
        fresh = PluginRegistry()
        self.monkeypatch.setattr(plugin, "_DEFAULT_REGISTRY", fresh)

        class _Auto(BasePluggable):
            plugin_key = "collected"
            plugin_name = "auto"

        class _Manual(BasePluggable):
            plugin_key = "collected"
            plugin_name = "manual"
            auto_register = False

        assert fresh._candidates.to_list() == [_Auto]
        assert _Manual not in fresh._candidates


class TestRegistryBuild(UnitCase):
    """构建：双轨合并、逐类校验、冻结与实例缓存清理。"""

    async def test_merges_auto_and_explicit(self) -> None:
        """自动候选与显式登记汇入同一快照，按 key / name 排序。"""
        registry = PluginRegistry()
        registry.collect(_Beta)
        registry.register("demo", "alpha", _Alpha)

        snapshot = registry.build()

        assert registry.is_built is True
        assert sorted(snapshot["demo"]) == ["alpha", "beta"]

    async def test_skips_abstract_nonzero_arg_and_unnamed(self) -> None:
        """抽象类 / 需参数 / 无名实现一律跳过（不是错误，属工具类或待显式工厂）。"""
        registry = PluginRegistry()
        registry.collect(_AbstractImpl)
        registry.collect(_NeedsDep)
        registry.collect(_make("demo", ""))

        assert len(registry.build()) == 0

    async def test_missing_key_and_bad_version_are_errors(self) -> None:
        """缺插件键与契约版本格式非法均拒启，错误明细聚合。"""
        registry = PluginRegistry()
        registry.collect(_make("", "no-key", key=""))
        registry.collect(_make("demo", "bad-version", contract_version="1.0"))

        with pytest.raises(PluginError) as caught:
            registry.build()
        assert "候选缺少 plugin_key" in str(caught.value)
        assert "契约版本格式非法" in str(caught.value)

    async def test_duplicate_name_is_error(self) -> None:
        """(键, 名) 重复不静默覆盖，明细给出两侧实现标签。"""
        registry = PluginRegistry()
        registry.collect(_make("demo", "dup"))
        registry.collect(_make("demo", "dup"))

        with pytest.raises(PluginError, match="重名"):
            registry.build()

    async def test_duplicate_with_factory_labels_both_sides(self) -> None:
        """重名明细两侧都要能读：类给全限定名，工厂给 `repr`（否则报错时看不出是哪份）。"""
        registry = PluginRegistry()
        registry.collect(_make("demo", "dup"))
        registry.register("demo", "dup", cast("Any", lambda: _Alpha()))

        with pytest.raises(PluginError) as caught:
            registry.build()
        assert "重名" in str(caught.value)
        assert "lambda" in str(caught.value)

    async def test_explicit_registration_errors(self) -> None:
        """显式登记三条拒绝：缺键名 / 抽象类 / 不可调用。"""
        registry = PluginRegistry()
        registry.register("", "n", _Alpha)
        registry.register("demo", "abstract", _AbstractImpl)
        registry.register("demo", "not-callable", cast("Any", object()))

        with pytest.raises(PluginError) as caught:
            registry.build()
        message = str(caught.value)
        assert "显式登记缺少 plugin_key" in message
        assert "不可实例化（抽象类）" in message
        assert "不可调用" in message

    async def test_build_freezes_snapshot(self) -> None:
        """构建后两级映射均冻结：运行期改写抛 TypeError。"""
        registry = PluginRegistry()
        registry.collect(_Alpha)
        snapshot = registry.build()

        with pytest.raises(TypeError, match="只读快照"):
            snapshot["demo"]["alpha"] = _Beta

    async def test_register_after_build_rejected_and_reset_allows(self) -> None:
        """构建后只读；`reset` 回到未构建态后可再登记（候选与显式登记保留）。"""
        registry = PluginRegistry()
        registry.build()
        with pytest.raises(PluginError, match="运行期只读"):
            registry.register("demo", "alpha", _Alpha)

        registry.reset()
        assert registry.is_built is False
        registry.register("demo", "alpha", _Alpha)
        assert sorted(registry.build()["demo"]) == ["alpha"]

    async def test_register_replaces_same_key_name(self) -> None:
        """同键同名以最后者生效（不产生重名错误）。"""
        registry = PluginRegistry()
        registry.register("demo", "alpha", _Alpha)
        registry.register("demo", "alpha", _Beta)

        snapshot = registry.build()

        assert snapshot["demo"]["alpha"] is _Beta

    async def test_build_clears_instance_cache(self) -> None:
        """重建清缓存：解析实例不跨快照复用。"""
        registry = PluginRegistry()
        registry.collect(_Alpha)
        registry.build()
        first = registry.resolve("demo", "alpha")

        registry.build()

        assert registry.resolve("demo", "alpha") is not first


class TestResolve(UnitCase):
    """解析：缺省回退、未注册清单、实例缓存与契约版本校验。"""

    async def test_defaults_to_null(self) -> None:
        """provider 缺省 / 空串一律回退 `null`。"""
        registry = PluginRegistry()
        registry.collect(_NullImpl)
        registry.build()

        assert isinstance(registry.resolve("demo"), _NullImpl)
        assert isinstance(registry.resolve("demo", ""), _NullImpl)

    async def test_unregistered_reports_available(self) -> None:
        """未注册实现报「已注册清单」；整个能力域缺失报「无」。"""
        registry = PluginRegistry()
        registry.collect(_Alpha)
        registry.build()

        with pytest.raises(PluginError, match="alpha"):
            registry.resolve("demo", "missing")
        with pytest.raises(PluginError, match="无"):
            registry.resolve("absent", "x")

    async def test_same_provider_reuses_instance(self) -> None:
        """同 provider 复用唯一实例（每次请求不重建）。"""
        registry = PluginRegistry()
        registry.collect(_Alpha)
        registry.build()

        assert registry.resolve("demo", "alpha") is registry.resolve("demo", "alpha")

    async def test_expected_version_compatible(self) -> None:
        """主版本一致即通过（次版本差异不拒）。"""
        registry = PluginRegistry()
        registry.collect(_Alpha)
        registry.build()

        assert isinstance(registry.resolve("demo", "alpha", expected_version="0.9.9"), _Alpha)

    async def test_expected_version_rejections(self) -> None:
        """期望版本格式非法 / 实现缺版本 / 实现版本非法 / 主版本不匹配均拒。"""
        registry = PluginRegistry()
        registry.collect(_Alpha)
        registry.register("demo", "factory", cast("Any", lambda: object()))
        registry.register("demo", "bad-version", _make("demo", "bad-version", contract_version="1.0"))
        registry.register("demo", "next-major", _make("demo", "next-major", contract_version="2.0.0"))
        registry.build()

        with pytest.raises(PluginError, match="期望契约版本格式非法"):
            registry.resolve("demo", "alpha", expected_version="1.2")
        with pytest.raises(PluginError, match="缺少 contract_version"):
            registry.resolve("demo", "factory", expected_version="1.0.0")
        with pytest.raises(PluginError, match="实现契约版本格式非法"):
            registry.resolve("demo", "bad-version", expected_version="1.0.0")
        with pytest.raises(PluginError, match="不兼容"):
            registry.resolve("demo", "next-major", expected_version="1.0.0")

    async def test_snapshot_builds_lazily(self) -> None:
        """未构建时 `snapshot()` 先构建（与 `build` 同结果）。"""
        registry = PluginRegistry()
        registry.collect(_Alpha)

        snapshot = registry.snapshot()

        assert registry.is_built is True
        assert snapshot["demo"]["alpha"] is _Alpha


class TestOwnership(UnitCase):
    """快照归属：同进程多应用装配时决定是否重建。"""

    async def test_owner_binding(self) -> None:
        """未登记归属时对任何应用均为 False；登记后仅归属该应用。"""
        registry = PluginRegistry()
        app = SimpleNamespace()

        assert registry.owned_by(app) is False
        registry.bind_owner(app)
        assert registry.owned_by(app) is True
        assert registry.owned_by(SimpleNamespace()) is False


class TestAppScopedResolve(UnitCase):
    """按应用隔离解析：请求期优先本应用已装配实例。"""

    def _registry(self) -> PluginRegistry:
        """构建只含 `demo:alpha` 的注册表并设为默认。

        Returns:
            PluginRegistry: 注册表。
        """
        registry = PluginRegistry()
        registry.collect(_Alpha)
        registry.build()
        self.monkeypatch.setattr(plugin, "_DEFAULT_REGISTRY", registry)
        return registry

    def _app(self, *, instances: object, providers: object) -> object:
        """造带装配槽的应用替身。

        Args:
            instances: `plugin_instances` 槽值。
            providers: `plugin_providers` 槽值。

        Returns:
            object: 应用替身。
        """
        return SimpleNamespace(state=SimpleNamespace(plugin_instances=instances, plugin_providers=providers))

    async def test_falls_back_without_context_or_slots(self) -> None:
        """无请求上下文 / 应用无装配槽 / 槽类型不符时回落默认注册表。"""
        self._registry()
        token = set_current_app(None)
        try:
            assert isinstance(plugin.resolve_plugin("demo", "alpha"), _Alpha)
        finally:
            reset_current_app(token)

        app = SimpleNamespace(state=SimpleNamespace())
        token = set_current_app(app)
        try:
            assert isinstance(plugin.resolve_plugin("demo", "alpha"), _Alpha)
        finally:
            reset_current_app(token)

        app = self._app(instances={}, providers={})
        token = set_current_app(app)
        try:
            assert isinstance(plugin.resolve_plugin("demo", "alpha"), _Alpha)
        finally:
            reset_current_app(token)

    async def test_provider_mismatch_falls_back(self) -> None:
        """应用装配的 provider 与请求不一致时不复用（避免拿错实现）。"""
        self._registry()
        instance = _Alpha()
        app = self._app(
            instances=ConcurrentStableDict({"demo": instance}),
            providers=ConcurrentStableDict({"demo": "beta"}),
        )
        token = set_current_app(app)
        try:
            resolved = plugin.resolve_plugin("demo", "alpha")
        finally:
            reset_current_app(token)

        assert isinstance(resolved, _Alpha)
        assert resolved is not instance

    async def test_returns_app_scoped_instance(self) -> None:
        """provider 一致时返回本应用实例，并照常校验期望版本。"""
        self._registry()
        instance = _Alpha()
        app = self._app(
            instances=ConcurrentStableDict({"demo": instance}),
            providers=ConcurrentStableDict({"demo": "alpha"}),
        )
        token = set_current_app(app)
        try:
            assert plugin.resolve_plugin("demo", "alpha") is instance
            assert plugin.resolve_plugin("demo", "alpha", expected_version="0.2.0") is instance
            with pytest.raises(PluginError, match="不兼容"):
                plugin.resolve_plugin("demo", "alpha", expected_version="1.0.0")
        finally:
            reset_current_app(token)


class TestDefaultRegistryWrappers(UnitCase):
    """模块级包装函数：登记 / 构建 / 快照走同一默认注册表。"""

    async def test_default_registry_is_singleton(self) -> None:
        """`default_plugin_registry()` 返回进程级唯一实例。"""
        assert plugin.default_plugin_registry() is plugin._DEFAULT_REGISTRY

    async def test_wrappers_share_default_registry(self) -> None:
        """登记 → 构建 → 快照三入口串起来（构建后再登记即拒）。"""
        fresh = PluginRegistry()
        self.monkeypatch.setattr(plugin, "_DEFAULT_REGISTRY", fresh)

        plugin.register_plugin("demo", "alpha", _Alpha)
        built = plugin.build_plugin_registry()

        assert built["demo"]["alpha"] is _Alpha
        assert plugin.plugin_registry_snapshot() is built
        with pytest.raises(PluginError, match="运行期只读"):
            plugin.register_plugin("demo", "beta", _Beta)

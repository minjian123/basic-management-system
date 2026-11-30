"""卡片提供者与注册表契约（Kiwi 3055）。

为什么钉住：卡片注册表是「前端不硬编码卡片清单」的唯一来源——注册表漏拒重会让同名卡片互相
覆盖；聚合模板未命中若不抛 404，前端会拿空元数据渲染出裸骨架。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false

from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi import Request

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.config import Settings
from bms_core.core.exceptions import ConflictError, NotFoundError, PluginError
from bms_core.dashboard.base import (
    CARD_TYPES,
    BaseDashboardCardProvider,
    BaseDashboardCardRegistry,
    get_dashboard_card_registry,
)
from bms_core.dashboard.null import NullDashboardCardRegistry
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3055)


class _CardProvider(BaseDashboardCardProvider):
    """卡片提供者替身：固定元数据与取数结果。"""

    def __init__(self, card_key: str, *, fail: bool = False) -> None:
        """初始化。

        Args:
            card_key: 卡片标识。
            fail: 取数是否抛错。
        """
        self._key = card_key
        self._fail = fail
        self.fetched: ConcurrentStableDict[str, object] = ConcurrentStableDict()

    @property
    def key(self) -> str:
        """卡片标识。

        Returns:
            str: 卡片标识。
        """
        return self._key

    def describe(self) -> str:
        """元信息描述。

        Returns:
            str: 描述。
        """
        return f"卡片 {self._key}"

    def metadata(self) -> ConcurrentStableDict[str, object]:
        """卡片元数据。

        Returns:
            ConcurrentStableDict[str, object]: 元数据。
        """
        return ConcurrentStableDict({"code": self._key, "render_key": "builtin"})

    async def fetch(self, params: ConcurrentStableDict[str, object]) -> ConcurrentStableDict[str, object]:
        """卡片取数。

        Args:
            params: 取数参数。

        Returns:
            ConcurrentStableDict[str, object]: 取数结果。

        Raises:
            ConnectionError: 预设失败时。
        """
        self.fetched.update(params)
        if self._fail:
            raise ConnectionError("data source down")
        return ConcurrentStableDict({"total": 3})


class _CardRegistry(BaseDashboardCardRegistry):
    """卡片注册表（继承公共登记实现，只声明注册项键）。"""

    auto_register = False

    @classmethod
    def _provider_key(cls, provider: BaseDashboardCardProvider) -> str:
        """注册项键：卡片标识。

        Args:
            provider: 卡片提供者。

        Returns:
            str: 卡片标识。
        """
        return provider.key


def _request(settings: Settings) -> Request:
    """构造请求替身（只带应用配置）。

    Args:
        settings: 应用配置。

    Returns:
        Request: 请求。
    """
    app = SimpleNamespace(state=SimpleNamespace(settings=settings))
    return Request({"type": "http", "app": app, "headers": [], "method": "GET", "path": "/"})


class TestCardTypes(UnitCase):
    """卡片类型双轨制。"""

    def test_card_types_are_builtin_and_dataset(self) -> None:
        """两种卡片类型：内置功能卡与数据集图表卡。"""
        assert list(CARD_TYPES) == ["builtin", "dataset"]


class TestCardRegistry(UnitCase):
    """注册表：登记唯一性与聚合模板。"""

    def test_register_and_keys(self) -> None:
        """登记后可按标识取且键保序。"""
        registry = _CardRegistry()
        provider = _CardProvider("todo")

        registry.register(provider)

        assert registry.get("todo") is provider
        assert list(registry.keys()) == ["todo"]
        assert list(registry.values()) == [provider]
        assert registry.get("missing") is None

    def test_duplicate_registration_is_rejected(self) -> None:
        """重复标识：拒（不静默覆盖）。"""
        registry = _CardRegistry()
        registry.register(_CardProvider("todo"))

        with pytest.raises(ConflictError) as exc:
            registry.register(_CardProvider("todo"))

        self.assert_error(exc.value, code=10003)

    def test_metadata_delegates_to_provider(self) -> None:
        """元数据模板方法：解析卡片 → 委托。"""
        registry = _CardRegistry()
        registry.register(_CardProvider("todo"))

        metadata = registry.metadata("todo")

        assert metadata["code"] == "todo"
        assert metadata["render_key"] == "builtin"

    async def test_fetch_delegates_to_provider(self) -> None:
        """取数模板方法：解析卡片 → 委托（参数原样传入）。"""
        registry = _CardRegistry()
        provider = _CardProvider("todo")
        registry.register(provider)

        result = await registry.fetch("todo", ConcurrentStableDict({"days": 7}))

        assert result["total"] == 3
        assert dict(provider.fetched) == {"days": 7}

    def test_unknown_card_metadata_raises_not_found(self) -> None:
        """未登记卡片取元数据：404（全局处理器统一转响应）。"""
        with pytest.raises(NotFoundError) as exc:
            _CardRegistry().metadata("missing")

        self.assert_error(exc.value, code=10002)
        assert exc.value.http_status == 404
        assert "missing" in str(exc.value)

    async def test_unknown_card_fetch_raises_not_found(self) -> None:
        """未登记卡片取数：404。"""
        with pytest.raises(NotFoundError) as exc:
            await _CardRegistry().fetch("missing", ConcurrentStableDict())

        self.assert_error(exc.value, code=10002)

    async def test_provider_failure_propagates(self) -> None:
        """提供者取数失败原样上抛（聚合层不吞）。"""
        registry = _CardRegistry()
        registry.register(_CardProvider("todo", fail=True))

        with pytest.raises(ConnectionError):
            await registry.fetch("todo", ConcurrentStableDict())


class TestCardRegistryProvider(UnitCase):
    """依赖注入提供者。"""

    def test_resolves_null_registry_by_default(self) -> None:
        """配置未选实现：解析到占位注册表。"""
        settings = Settings.model_validate({"app": {"name": "bms"}, "dashboard_card_registry": {"provider": ""}})

        registry = get_dashboard_card_registry(_request(settings))

        assert isinstance(registry, NullDashboardCardRegistry)

    def test_unknown_provider_is_rejected(self) -> None:
        """写了未注册的实现名：解析期报插件错误。"""
        settings = Settings.model_validate({"app": {"name": "bms"}, "dashboard_card_registry": {"provider": "nope"}})

        with pytest.raises(PluginError):
            get_dashboard_card_registry(_request(settings))

    def test_registry_contract_identity(self) -> None:
        """契约身份：能力域键 / 插件键 / 占位名。"""
        registry = NullDashboardCardRegistry()

        assert registry.key == "dashboard_card_registry"
        assert registry.plugin_key == "dashboard_card_registry"
        assert registry.plugin_name == "null"

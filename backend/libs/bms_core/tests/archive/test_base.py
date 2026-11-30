"""归档策略与查询路由契约（Kiwi 3059）。

为什么钉住：归档与查询路由是「在线库 / 归档库」两侧的分派入口——位置取值或提供者解析写错，
查询会打到没有该表的库上（表现为「表不存在」而不是明确的归档缺口）。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false

from __future__ import annotations

import dataclasses
from types import SimpleNamespace

import pytest
from fastapi import Request

from bms_core.archive.base import (
    ARCHIVE_LOCATIONS,
    ArchiveResult,
    BaseArchivePolicy,
    BaseArchiveQueryRouter,
    get_archive_policy,
    get_archive_query_router,
)
from bms_core.archive.null import NullArchivePolicy, NullArchiveQueryRouter
from bms_core.core.config import Settings
from bms_core.core.exceptions import PluginError
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3059)


def _request(settings: Settings) -> Request:
    """构造请求替身（只带应用配置）。

    Args:
        settings: 应用配置。

    Returns:
        Request: 请求。
    """
    app = SimpleNamespace(state=SimpleNamespace(settings=settings))
    return Request({"type": "http", "app": app, "headers": [], "method": "GET", "path": "/"})


def _settings(*, provider: str) -> Settings:
    """构造只设归档两段实现名的配置。

    Args:
        provider: 实现名。

    Returns:
        Settings: 配置。
    """
    return Settings.model_validate(
        {
            "app": {"name": "bms"},
            "archive_policy": {"provider": provider},
            "archive_query_router": {"provider": provider},
        }
    )


class TestArchiveContract(UnitCase):
    """位置清单、结果值对象与契约身份。"""

    def test_locations_are_online_and_archive(self) -> None:
        """数据位置：在线库与归档库两项。"""
        assert list(ARCHIVE_LOCATIONS) == ["online", "archive"]

    def test_result_defaults_and_frozen(self) -> None:
        """归档结果：说明可选、值对象不可变。"""
        result = ArchiveResult(matched=10, archived=8)

        assert result.detail is None
        with pytest.raises(dataclasses.FrozenInstanceError):
            result.archived = 9  # type: ignore[misc]

    def test_policy_contract_identity(self) -> None:
        """策略契约身份：能力域键 / 插件键 / 占位名 / 契约版本。"""
        policy = NullArchivePolicy()

        assert policy.key == "archive_policy"
        assert policy.plugin_key == "archive_policy"
        assert policy.plugin_name == "null"
        assert policy.contract_version

    def test_router_contract_identity(self) -> None:
        """路由器契约身份：能力域键 / 插件键 / 占位名。"""
        router = NullArchiveQueryRouter()

        assert router.key == "archive_query_router"
        assert router.plugin_key == "archive_query_router"
        assert router.plugin_name == "null"

    def test_contracts_are_abstract(self) -> None:
        """两个契约都是抽象类：缺实现即不可实例化。"""
        with pytest.raises(TypeError):
            BaseArchivePolicy()  # type: ignore[abstract]
        with pytest.raises(TypeError):
            BaseArchiveQueryRouter()  # type: ignore[abstract]


class TestArchiveProviders(UnitCase):
    """依赖注入提供者。"""

    def test_policy_provider_resolves_null_by_default(self) -> None:
        """配置未选实现：解析到占位策略。"""
        assert isinstance(get_archive_policy(_request(_settings(provider=""))), NullArchivePolicy)

    def test_router_provider_resolves_null_by_default(self) -> None:
        """配置未选实现：解析到占位路由。"""
        assert isinstance(get_archive_query_router(_request(_settings(provider=""))), NullArchiveQueryRouter)

    def test_unknown_policy_provider_is_rejected(self) -> None:
        """未注册的策略实现名：解析期报插件错误。"""
        with pytest.raises(PluginError):
            get_archive_policy(_request(_settings(provider="nope")))

    def test_unknown_router_provider_is_rejected(self) -> None:
        """未注册的路由实现名：解析期报插件错误。"""
        with pytest.raises(PluginError):
            get_archive_query_router(_request(_settings(provider="nope")))

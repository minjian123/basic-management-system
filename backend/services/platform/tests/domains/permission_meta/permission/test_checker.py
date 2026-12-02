"""平台权限校验器装配（Kiwi 3206）：数据来源工厂、字段权限 provider、注册幂等。

本模块只剩三件装配事（登记数据来源工厂 / 登记字段权限工厂 / 登记真实校验器）——校验器本体与判定口径都在
基座。故这里验证的是「按请求装配出什么」：配置项到参数的映射、工厂是否被回调、重复登记是否幂等。
"""

# pyright: reportPrivateUsage=false
# 理由：本文件断言「进程级登记清单按注册表实例幂等」与「partial 绑定的构造参数」——两者都是装配契约的一部分，
# 没有公开访问器；只读取、不修改装配态。
# pyright: reportArgumentType=false, reportUnknownLambdaType=false
# 理由：假请求用 `SimpleNamespace` 拼装（`app.state` 的七个属性由装配态提供），静态层看不到这些属性的类型，
# 而「工厂收到什么」正是本文件要验的装配契约。

from __future__ import annotations

import math
from types import SimpleNamespace
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import get_settings
from bms_platform.domains.permission_meta.permission.checker import (
    _REGISTERED_REGISTRIES,
    PLATFORM_DATA_SOURCE_KEY,
    build_platform_source,
    register_platform_permission,
)
from bms_platform.domains.permission_meta.permission.source import DEFAULT_METADATA_TTL
from tests_support.cases import PlatformSessionCase

pytestmark = pytest.mark.kiwi_id(3206)


class TestRegisterPlatformPermission(PlatformSessionCase):
    """登记幂等：插件注册按注册表实例去重，模块级工厂每次补齐。"""

    async def test_repeated_registration_is_idempotent(self) -> None:
        """连续登记两次不抛错，且注册表实例清单不重复增长。"""
        before = len(list(_REGISTERED_REGISTRIES))
        settings = get_settings()

        register_platform_permission(settings)
        register_platform_permission(settings)

        assert len(list(_REGISTERED_REGISTRIES)) == before

    async def test_data_source_key_matches_source(self) -> None:
        """装配登记的数据来源标识与实现类一致（解析时按它取工厂）。"""
        assert PLATFORM_DATA_SOURCE_KEY == "platform_permission_data_source"


class TestBuildPlatformSource(PlatformSessionCase):
    """按请求构造数据来源：配置项映射到构造参数。"""

    def _request(self, options: object, *, metrics: object = None) -> SimpleNamespace:
        """构造带装配态资源的假请求（只读 app.state，不写装配结果）。

        Args:
            options: `[permission.options]` 的取值（可故意传非法形态）。
            metrics: 指标记录器（None = 未装配）。

        Returns:
            SimpleNamespace: 具备 `app.state` 七个属性的请求替身。
        """
        built: ConcurrentStableList[ConcurrentStableDict[str, Any]] = ConcurrentStableList()

        def resolvers_builder(session: object, **kwargs: Any) -> ConcurrentStableList[object]:
            built.add(ConcurrentStableDict({"session": session, **kwargs}))
            return ConcurrentStableList()

        state = SimpleNamespace(
            settings=SimpleNamespace(permission=SimpleNamespace(options=options)),
            engine_registry=self.app.state.engine_registry,
            cache=self.app.state.cache,
            service_client=self.app.state.service_client,
            metrics=metrics,
            role_resolvers_factory=resolvers_builder,
            role_grant_factory=lambda session: SimpleNamespace(session=session),
        )
        return SimpleNamespace(app=SimpleNamespace(state=state), built=built)

    async def test_defaults_when_options_empty(self) -> None:
        """未配置时：TTL 取缺省、不强制岗位部门链。"""
        request = self._request({})

        source = await build_platform_source(request)  # pyright: ignore[reportArgumentType]
        source._resolvers_factory(SimpleNamespace())

        assert source.key == "platform_permission_data_source"
        assert source._ttl == DEFAULT_METADATA_TTL
        assert request.built[0]["require_dept_post"] is False  # pyright: ignore[reportAttributeAccessIssue]

    async def test_options_override_ttl_and_strictness(self) -> None:
        """配置项覆盖 TTL 与严格模式，并把指标记录器一路透传。"""
        metrics = SimpleNamespace(name="metrics")
        request = self._request({"snapshot_ttl_seconds": 120, "require_dept_post_roles": True}, metrics=metrics)

        source = await build_platform_source(request)  # pyright: ignore[reportArgumentType]
        source._resolvers_factory(SimpleNamespace())

        assert source._ttl == 120
        assert request.built[0]["require_dept_post"] is True  # pyright: ignore[reportAttributeAccessIssue]
        assert request.built[0]["metrics"] is metrics  # pyright: ignore[reportAttributeAccessIssue]

    async def test_illegal_ttl_and_bool_are_ignored(self) -> None:
        """布尔与浮点等非整数 TTL 一律回落缺省（不把 True 当 1 用）。"""
        for illegal in (True, 1.5, "120", math.inf):
            request = self._request({"snapshot_ttl_seconds": illegal})

            source = await build_platform_source(request)  # pyright: ignore[reportArgumentType]

            assert source._ttl == DEFAULT_METADATA_TTL

    async def test_non_mapping_options_falls_back(self) -> None:
        """`options` 不是映射时整体回落缺省（不让脏配置打断装配）。"""
        source = await build_platform_source(self._request("not-a-mapping"))  # pyright: ignore[reportArgumentType]

        assert source._ttl == DEFAULT_METADATA_TTL

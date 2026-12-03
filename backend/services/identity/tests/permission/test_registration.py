"""权限接入装配：登记真实校验器 + 数据来源工厂（`04_01` 下沉后 identity 的唯一接入点）。

两层幂等口径必须分开：**数据来源登记**每次补齐（模块级注册表，可被用例隔离重置）；**插件注册**
按注册表实例幂等（注册表构建后只读，重复登记会炸）。`build_identity_source` 从请求取服务间客户端，
生产 / 测试都走装配态那一份，不自建客户端。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.config import get_settings
from bms_identity.permission import (
    IDENTITY_DATA_SOURCE_KEY,
    build_identity_source,
    register_identity_permission,
)
from bms_identity.permission.source import PlatformContractPermissionDataSource
from tests_support.identity import ScriptedServiceClient
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3446)


class TestRegister(ServiceUnitCase):
    """登记数据来源工厂与真实校验器。"""

    async def test_registers_data_source_factory(self) -> None:
        """登记后按标识能取到工厂（identity 是 platform 契约来源）。"""
        from bms_core.permission.sources import (
            current_permission_data_source_factory,
            reset_permission_data_sources,
        )

        reset_permission_data_sources()
        register_identity_permission(get_settings().model_copy(deep=True))

        assert current_permission_data_source_factory() is not None

    async def test_key_matches_implementation(self) -> None:
        """对外标识与实现类 `key` 一致（两处写错即取不到实现）。"""
        assert PlatformContractPermissionDataSource.key == IDENTITY_DATA_SOURCE_KEY

    async def test_register_is_idempotent(self) -> None:
        """重复登记不报错，且工厂对象保持同一份（注册表实例幂等）。"""
        from bms_core.permission.sources import current_permission_data_source_factory

        settings = get_settings().model_copy(deep=True)
        register_identity_permission(settings)
        first = current_permission_data_source_factory()
        register_identity_permission(settings)

        assert current_permission_data_source_factory() is first

    async def test_registration_installs_factory_without_request(self) -> None:
        """工厂在无请求时即可取到（校验器按请求实例化，不靠预先造一个共享实例）。"""
        from bms_core.permission.sources import current_permission_data_source_factory, reset_permission_data_sources

        reset_permission_data_sources()
        register_identity_permission(get_settings().model_copy(deep=True))

        assert current_permission_data_source_factory() is not None


class TestBuildSource(ServiceUnitCase):
    """按请求构造数据来源。"""

    async def test_build_uses_request_service_client(self) -> None:
        """构造结果直接复用装配态客户端（取数一次即在该客户端上留一条请求）。"""
        client = ScriptedServiceClient()
        request = cast("Any", SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(service_client=client))))

        source = await build_identity_source(request)
        await source.load_subject(user_id=1)

        assert isinstance(source, PlatformContractPermissionDataSource)
        assert len(client.requests) == 1
        assert client.requests[0].service == "platform"

    async def test_missing_service_client_raises(self) -> None:
        """装配缺客户端属配置错误（构造期直接报错，不静默造一个空客户端）。"""
        request = cast("Any", SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace())))

        with pytest.raises(AttributeError):
            await build_identity_source(request)

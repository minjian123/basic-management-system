"""服务目录快照取数编排（Kiwi 3063）。

为什么钉住：目录权威路径走「本库直读 + 注册读取器」（不自 HTTP 自调），其余服务走内部契约——
两条路径的失败语义不同（权威读失败必须拒启、契约不可达由调用方按降级处置），混淆会让启动校验
在库不可读时静默放行。权威路径用共享平台库真会话验证（不新建引擎、不替换会话工厂）。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import cast

import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bms_core.catalog import loader as catalog_loader
from bms_core.catalog.base import CATALOG_SERVICE_KEY
from bms_core.catalog.loader import (
    is_catalog_authority,
    load_catalog_snapshot,
    register_catalog_reader,
    resolve_catalog_reader,
)
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.exceptions import CatalogError, ServiceUnavailableError
from bms_core.models.platform.catalog import SysModule
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest, ServiceResponse
from bms_core.services.module_registry import ModuleRecord
from bms_core.testing.case import DbCase, UnitCase
from tests_support.component_app import LocalComponentAppMixin

pytestmark = pytest.mark.kiwi_id(3063)


class _StubClient(BaseServiceClient):
    """按预设响应回包的服务间调用客户端（记录请求）。"""

    auto_register = False

    def __init__(self, *, status_code: int = 200, payload: object | None = None) -> None:
        """初始化。

        Args:
            status_code: 响应状态码。
            payload: 响应体（JSON 可序列化）。
        """
        self._status_code = status_code
        self._payload = payload
        self.requests: ConcurrentStableList[ServiceRequest] = ConcurrentStableList()

    async def call(self, request: ServiceRequest) -> ServiceResponse:
        """记录请求并返回预设响应。

        Args:
            request: 调用请求。

        Returns:
            ServiceResponse: 预设响应。
        """
        self.requests.add(request)
        content = b"" if self._payload is None else json.dumps(self._payload).encode("utf-8")
        return ServiceResponse(status_code=self._status_code, content=content)


class _FixedResolver:
    """插件解析替身：恒返回给定客户端（业务端口替身，不涉引擎 / 会话）。"""

    def __init__(self, client: BaseServiceClient) -> None:
        """初始化。

        Args:
            client: 服务间调用客户端。
        """
        self._client = client

    def __call__(self, *_args: object, **_kwargs: object) -> object:
        """返回固定客户端。

        Args:
            *_args: 位置参数（忽略）。
            **_kwargs: 关键字参数（忽略）。

        Returns:
            object: 客户端。
        """
        return self._client


async def _read_platform_modules(session: AsyncSession) -> ConcurrentStableList[ModuleRecord]:
    """真读共享平台库 `sys_module` 的读取器（目录权威本地路径）。

    Args:
        session: 平台库会话（由被测编排以真引擎打开）。

    Returns:
        ConcurrentStableList[ModuleRecord]: 目录清单。
    """
    result = await session.execute(select(SysModule).order_by(SysModule.module_key).limit(5))
    return ConcurrentStableList(ModuleRecord.from_row(row) for row in result.scalars())


async def _reader_catalog_error(session: AsyncSession) -> ConcurrentStableList[ModuleRecord]:
    """读取器：抛目录错误（模拟表缺失等配置问题）。

    Args:
        session: 平台库会话（本读取器不用）。

    Raises:
        CatalogError: 恒抛。
    """
    del session
    raise CatalogError("目录表不存在")


async def _reader_connection_error(session: AsyncSession) -> ConcurrentStableList[ModuleRecord]:
    """读取器：抛非目录错误（模拟库不可读）。

    Args:
        session: 平台库会话（本读取器不用）。

    Raises:
        ConnectionError: 恒抛。
    """
    del session
    raise ConnectionError("platform db down")


def _settings(*, service: str = "identity") -> Settings:
    """构造装配配置（只给服务标识，服务间调用走占位实现）。

    Args:
        service: 本服务标识。

    Returns:
        Settings: 配置。
    """
    return Settings.model_validate({"app": {"name": "bms", "service": service}, "service_client": {"provider": ""}})


def _drop_reader() -> None:
    """清掉平台读取器登记（注册表无「清空单项」公开入口，删除前先判存在）。"""
    if catalog_loader._CATALOG_READERS.get(CATALOG_SERVICE_KEY) is not None:
        catalog_loader._CATALOG_READERS.delete(CATALOG_SERVICE_KEY)


def _app(settings: Settings) -> FastAPI:
    """构造应用替身（非权威路径只需要身份与配置）。

    Args:
        settings: 配置。

    Returns:
        FastAPI: 应用替身。
    """
    state = SimpleNamespace(settings=settings, service_identity=SimpleNamespace(name=settings.app.service))
    return cast("FastAPI", SimpleNamespace(state=state))


class TestCatalogAuthority(UnitCase):
    """权威判定与读取器登记。"""

    def test_only_platform_is_authority(self) -> None:
        """目录权威只有平台服务。"""
        assert CATALOG_SERVICE_KEY == "platform"
        assert is_catalog_authority("platform") is True
        assert is_catalog_authority("identity") is False

    def test_reader_registration_and_lookup(self) -> None:
        """读取器登记后可解析；未登记返回 None；重登记以后者为准。"""
        previous = resolve_catalog_reader("platform")
        try:
            register_catalog_reader("platform", _read_platform_modules)

            assert resolve_catalog_reader("platform") is _read_platform_modules
            assert resolve_catalog_reader("identity") is None
        finally:
            if previous is not None:
                register_catalog_reader("platform", previous)
            else:
                _drop_reader()


class TestAuthoritySnapshot(LocalComponentAppMixin, DbCase):
    """权威路径：经局部组件应用壳（真实测试平台库会话）读快照。"""

    async def setup_layer(self) -> None:
        """用例前留存原读取器。"""
        await super().setup_layer()
        self._previous = resolve_catalog_reader(CATALOG_SERVICE_KEY)

    async def cleanup_layer(self) -> None:
        """用例后恢复读取器（不留进程级残留）。"""
        _drop_reader()
        if self._previous is not None:
            register_catalog_reader(CATALOG_SERVICE_KEY, self._previous)
        await super().cleanup_layer()

    async def test_reads_shared_platform_db_through_registered_reader(self) -> None:
        """注册真读取器：返回共享平台库里的目录行（真会话、真表）。"""
        register_catalog_reader(CATALOG_SERVICE_KEY, _read_platform_modules)

        records = await load_catalog_snapshot(self.app)

        assert isinstance(records, ConcurrentStableList)
        assert records
        for record in records:
            assert isinstance(record, ModuleRecord)
            assert record.module_key
            assert record.table_prefix

    async def test_missing_reader_is_catalog_error(self) -> None:
        """权威读取器未登记：目录错误（启动期拒启口径）。"""
        _drop_reader()

        with pytest.raises(CatalogError) as exc:
            await load_catalog_snapshot(self.app)

        assert "本地读取器未登记" in str(exc.value)

    async def test_catalog_error_from_reader_is_transparent(self) -> None:
        """读取器抛目录错误：原样透传（不二次包装）。"""
        register_catalog_reader(CATALOG_SERVICE_KEY, _reader_catalog_error)

        with pytest.raises(CatalogError) as exc:
            await load_catalog_snapshot(self.app)

        assert str(exc.value) == "目录表不存在"

    async def test_other_failure_is_wrapped(self) -> None:
        """读取器抛其它异常：包装为目录错误并提示先做迁移。"""
        register_catalog_reader(CATALOG_SERVICE_KEY, _reader_connection_error)

        with pytest.raises(CatalogError) as exc:
            await load_catalog_snapshot(self.app)

        assert "服务目录不可读" in str(exc.value)
        assert "platform db down" in str(exc.value)


class TestNonAuthoritySnapshot(UnitCase):
    """非权威路径：经服务间契约定向平台取快照。"""

    async def test_uses_service_client_contract(self) -> None:
        """契约可用：返回平台清单（客户端只用业务端口替身）。"""
        payload: object = {
            "code": 0,
            "data": [
                {
                    "module_key": "platform",
                    "name": "平台服务",
                    "table_prefix": "platform_",
                    "event_domain": "platform",
                    "errcode_segment": "platform",
                    "service_key": "platform",
                    "business_code": None,
                    "service_group": "foundation",
                    "build_batch": 1,
                    "service_version": "0.1.0",
                    "contract_version": "0.1.0",
                    "product_key": None,
                    "status": "enabled",
                }
            ],
        }
        client = _StubClient(payload=payload)
        self.monkeypatch.setattr(catalog_loader, "resolve_plugin", _FixedResolver(client))

        records = await load_catalog_snapshot(_app(_settings(service="identity")))

        assert [record.module_key for record in records] == ["platform"]
        assert client.requests[0].service == CATALOG_SERVICE_KEY

    async def test_contract_failure_is_service_unavailable(self) -> None:
        """契约不可达 / 响应非法：服务不可用（由调用方按降级处置）。"""
        self.monkeypatch.setattr(catalog_loader, "resolve_plugin", _FixedResolver(_StubClient(status_code=503)))

        with pytest.raises(ServiceUnavailableError):
            await load_catalog_snapshot(_app(_settings(service="identity")))

    async def test_placeholder_client_yields_unavailable(self) -> None:
        """未装配真实客户端（占位实现返回空体）：按服务不可用处理（不静默当空目录）。"""
        app = _app(_settings(service="identity"))

        with pytest.raises(ServiceUnavailableError):
            await load_catalog_snapshot(app)

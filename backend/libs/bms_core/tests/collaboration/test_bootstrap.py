"""授权视图与部署拓扑的进程引导（Kiwi 3036）。

为什么钉住：产品进程的授权视图与拓扑都靠装配期引导装载——引导静默失败会让进程带着「空授权 /
过渡解析」长期运行（表现为全量越权拒绝或错址调用），而装配缺失必须拒启、不可降级。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import cast

import pytest
from fastapi import FastAPI

from bms_core.collaboration.bootstrap import (
    TOPOLOGY_SNAPSHOT_PATH,
    bootstrap_remote_capability_grants,
    bootstrap_remote_topologies,
    warm_capability_grant_views,
)
from bms_core.collaboration.grant import (
    CapabilityGrant,
    ensure_grant_view,
    register_capability_grant_source,
)
from bms_core.collaboration.topology import (
    DEFAULT_TOPOLOGY_TENANT,
    TenantTopologyResolver,
    TopologyResolverResource,
    resolve_for,
    resolve_topology,
    topology_snapshot,
)
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableList,
)
from bms_core.core.config import Settings
from bms_core.core.exceptions import CatalogError
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest, ServiceResponse
from bms_core.services.module_registry import register_domain_services
from bms_core.testing.case import UnitCase
from tests_support.collaboration import isolated_collaboration_catalogs

pytestmark = pytest.mark.kiwi_id(3036)

_CAPABILITY = "biz.identity.user.read"


class _GrantSource:
    """授权视图来源替身：按维度返回同一批记录（记录批量调用参数）。"""

    def __init__(self, grants: ConcurrentStableList[CapabilityGrant] | None = None) -> None:
        """初始化。

        Args:
            grants: 加载返回的记录。
        """
        self.grants: ConcurrentStableList[CapabilityGrant] = grants or ConcurrentStableList()
        self.batch_calls: ConcurrentStableList[str] = ConcurrentStableList()

    async def load(
        self, *, provider: str | None = None, consumer: str | None = None
    ) -> ConcurrentStableList[CapabilityGrant]:
        """按维度加载。

        Args:
            provider: 提供方业务域。
            consumer: 消费方服务键。

        Returns:
            ConcurrentStableList[CapabilityGrant]: 记录。
        """
        del provider, consumer
        return self.grants

    async def load_all(
        self, *, providers: ConcurrentStableList[str], consumer: str | None = None
    ) -> ConcurrentStableDict[str, ConcurrentStableList[CapabilityGrant]]:
        """一次加载多维度。

        Args:
            providers: 提供方业务域清单。
            consumer: 消费方服务键。

        Returns:
            ConcurrentStableDict[str, ConcurrentStableList[CapabilityGrant]]: 视图键 → 记录。
        """
        self.batch_calls.add(f"{sorted(providers)}|{consumer}")
        views: ConcurrentStableDict[str, ConcurrentStableList[CapabilityGrant]] = ConcurrentStableDict()
        for provider in providers:
            views.set(f"provider:{provider}", self.grants)
        if consumer is not None:
            views.set(f"consumer:{consumer}", self.grants)
        return views


class _StubClient(BaseServiceClient):
    """按预设响应回包的服务间调用客户端（不发起真实调用）。"""

    auto_register = False

    def __init__(self, *, status_code: int = 200, payload: object | None = None, raises: bool = False) -> None:
        """初始化。

        Args:
            status_code: 响应状态码。
            payload: 响应体（JSON 可序列化）。
            raises: 是否直接抛错（模拟出口不可达）。
        """
        self._status_code = status_code
        self._payload = payload
        self._raises = raises
        self.requests: ConcurrentStableList[ServiceRequest] = ConcurrentStableList()

    async def call(self, request: ServiceRequest) -> ServiceResponse:
        """记录请求并返回预设响应。

        Args:
            request: 调用请求。

        Returns:
            ServiceResponse: 预设响应。

        Raises:
            ConnectionError: 预设抛错时。
        """
        self.requests.add(request)
        if self._raises:
            raise ConnectionError("platform not ready")
        content = b"" if self._payload is None else json.dumps(self._payload).encode("utf-8")
        return ServiceResponse(status_code=self._status_code, content=content)


class _Resources:
    """资源管理器替身：记录登记项。"""

    def __init__(self) -> None:
        """初始化。"""
        self.registered: ConcurrentStableList[object] = ConcurrentStableList()

    def register(self, resource: object) -> None:
        """登记一项资源。

        Args:
            resource: 资源对象。
        """
        self.registered.add(resource)


def _settings(*, service: str = "identity", distribute: bool = True, units: object = None) -> Settings:
    """构造装配配置（只给本文件关心的两段）。

    Args:
        service: 本服务标识。
        distribute: 拓扑分发开关。
        units: 本实例承载单元（None 表示未声明）。

    Returns:
        Settings: 配置实例。
    """
    document = {
        "app": {"name": "bms", "service": service},
        "topology": {"distribute": distribute, "units": units},
    }
    return Settings.model_validate(document)


def _app(*, settings: Settings, client: object | None, resources: _Resources | None = None) -> FastAPI:
    """构造应用替身（只读 state，不写装配态应用的 state）。

    Args:
        settings: 配置。
        client: 服务间调用客户端（None 表示装配缺失）。
        resources: 资源管理器。

    Returns:
        FastAPI: 应用替身。
    """
    state = SimpleNamespace(
        settings=settings,
        service_client=client,
        resources=resources or _Resources(),
        service_identity=SimpleNamespace(name=settings.app.service),
    )
    return cast("FastAPI", SimpleNamespace(state=state))


def _topology_payload() -> object:
    """构造拓扑快照出口响应（默认拓扑含 identity / user）。

    Returns:
        object: 响应体。
    """
    return {
        "code": 0,
        "data": {
            "snapshots": [
                {
                    "tenant_id": 0,
                    "version": 1,
                    "rows": [
                        {"domain_key": "identity", "unit_key": "core"},
                        {"domain_key": "user", "unit_key": "core"},
                    ],
                }
            ]
        },
    }


class _BootstrapCase(UnitCase):
    """协作域进程级登记隔离。"""

    async def setup_layer(self) -> None:
        """用例前保存并清空协作域登记。"""
        await super().setup_layer()
        self._stack.enter_context(isolated_collaboration_catalogs())


class TestWarmGrantViews(_BootstrapCase):
    """承载域授权视图预热。"""

    async def test_warm_merges_provider_dimension_with_consumer(self) -> None:
        """承载域与自身消费方维合并成一次装载。"""
        register_domain_services(ConcurrentStableFrozenDict({"identity": "identity", "user": "platform"}))
        source = _GrantSource()
        register_capability_grant_source(source)

        await warm_capability_grant_views("identity")

        assert list(source.batch_calls) == ["['identity']|identity"]

    async def test_provider_only_warm_skips_consumer_dimension(self) -> None:
        """产品进程只预热提供方维（不并消费方）。"""
        register_domain_services(ConcurrentStableFrozenDict({"identity": "identity"}))
        source = _GrantSource()
        register_capability_grant_source(source)

        await warm_capability_grant_views("identity", consumer=False)

        assert list(source.batch_calls) == ["['identity']|None"]

    async def test_nothing_to_warm_returns_silently(self) -> None:
        """既无承载域也无消费方：直接返回（来源未登记也不报错）。"""
        await warm_capability_grant_views("", consumer=False)

    async def test_consumer_only_warm_requires_source(self) -> None:
        """只有消费方维要预热时仍需来源：未登记即拒。"""
        with pytest.raises(CatalogError) as exc:
            await warm_capability_grant_views("identity")

        assert "来源未登记" in str(exc.value)


class TestBootstrapRemoteGrants(_BootstrapCase):
    """产品进程引导：登记远端来源并预热。"""

    async def test_distribute_off_is_skipped(self) -> None:
        """分发开关关闭（无平台对端）：跳过，不发起远端调用也不抛错。"""
        client = _StubClient(raises=True)
        app = _app(settings=_settings(distribute=False), client=client)

        await bootstrap_remote_capability_grants(app)

        assert not client.requests

    async def test_missing_client_is_rejected(self) -> None:
        """装配缺服务间调用客户端：拒启（配置漂移）。"""
        with pytest.raises(CatalogError) as exc:
            await bootstrap_remote_capability_grants(_app(settings=_settings(), client=None))

        assert "缺少服务间调用客户端" in str(exc.value)

    async def test_registers_source_and_warms_views(self) -> None:
        """登记远端来源并预热承载域：随后可按维度读到授权记录。"""
        register_domain_services(ConcurrentStableFrozenDict({"identity": "identity"}))
        client = _StubClient(
            payload={"code": 0, "data": {"grants": [{"capability_name": _CAPABILITY, "consumer_key": "platform"}]}}
        )

        await bootstrap_remote_capability_grants(_app(settings=_settings(service="identity"), client=client))

        snapshot = await ensure_grant_view(provider="identity")
        assert [item.capability_name for item in snapshot.grants] == [_CAPABILITY]

    async def test_warm_failure_is_wrapped_as_catalog_error(self) -> None:
        """预热失败（平台未就绪）：包装为目录错误并拒启。"""
        register_domain_services(ConcurrentStableFrozenDict({"identity": "identity"}))
        client = _StubClient(raises=True)

        with pytest.raises(CatalogError) as exc:
            await bootstrap_remote_capability_grants(_app(settings=_settings(service="identity"), client=client))

        assert "授权视图预热失败" in str(exc.value)


class TestBootstrapRemoteTopologies(_BootstrapCase):
    """拓扑快照分发引导。"""

    async def test_distribute_off_is_skipped(self) -> None:
        """分发开关关闭：跳过（沿用过渡实现），不抛错。"""
        app = _app(settings=_settings(distribute=False), client=None)

        await bootstrap_remote_topologies(app)

        assert topology_snapshot(DEFAULT_TOPOLOGY_TENANT) is None

    async def test_platform_process_reads_local_authority(self) -> None:
        """平台进程自己就是权威：不走容器内 HTTP。"""
        client = _StubClient(payload=_topology_payload())

        await bootstrap_remote_topologies(_app(settings=_settings(service="platform"), client=client))

        assert not client.requests
        assert topology_snapshot(DEFAULT_TOPOLOGY_TENANT) is None

    async def test_missing_client_is_rejected(self) -> None:
        """非平台进程缺服务间调用客户端：拒启。"""
        with pytest.raises(CatalogError) as exc:
            await bootstrap_remote_topologies(_app(settings=_settings(service="identity"), client=None))

        assert "缺少服务间调用客户端" in str(exc.value)

    async def test_unreachable_export_is_rejected(self) -> None:
        """出口不可达：拒启（带旧实现启动会错址）。"""
        with pytest.raises(CatalogError) as exc:
            await bootstrap_remote_topologies(
                _app(settings=_settings(service="identity"), client=_StubClient(raises=True))
            )

        assert "拓扑快照拉取失败" in str(exc.value)

    async def test_non_2xx_export_is_rejected(self) -> None:
        """出口非 200：拒启。"""
        with pytest.raises(CatalogError) as exc:
            await bootstrap_remote_topologies(
                _app(settings=_settings(service="identity"), client=_StubClient(status_code=503))
            )

        assert "出口不可达" in str(exc.value)

    async def test_empty_snapshot_is_rejected(self) -> None:
        """平台尚未自举（快照为空）：拒启并提示先完成平台启动。"""
        with pytest.raises(CatalogError) as exc:
            await bootstrap_remote_topologies(
                _app(
                    settings=_settings(service="identity"),
                    client=_StubClient(payload={"code": 0, "data": {"snapshots": []}}),
                )
            )

        assert "拓扑快照为空" in str(exc.value)

    async def test_success_registers_snapshot_resolver_and_units(self) -> None:
        """成功：登记快照、第二段解析实现、本实例承载单元与资源释放器。"""
        resources = _Resources()
        client = _StubClient(payload=_topology_payload())

        await bootstrap_remote_topologies(
            _app(settings=_settings(service="identity", units=["core"]), client=client, resources=resources)
        )

        snapshot = topology_snapshot(DEFAULT_TOPOLOGY_TENANT)
        assert snapshot is not None
        assert list(snapshot.entries) == ["identity", "user"]
        assert isinstance(resolve_topology(), TenantTopologyResolver)
        assert len(resources.registered) == 1
        assert isinstance(resources.registered[0], TopologyResolverResource)
        request = client.requests[0]
        assert request.service == "platform"
        assert request.path == TOPOLOGY_SNAPSHOT_PATH

    async def test_unknown_unit_is_rejected(self) -> None:
        """本实例声明的单元未在快照登记：拒启（配置漂移）。"""
        with pytest.raises(CatalogError) as exc:
            await bootstrap_remote_topologies(
                _app(
                    settings=_settings(service="identity", units=["dom-unknown"]),
                    client=_StubClient(payload=_topology_payload()),
                )
            )

        assert "未在默认拓扑登记" in str(exc.value)

    async def test_resolved_target_uses_distributed_snapshot(self) -> None:
        """分发后第二段解析按快照解析（不再走域布局承载服务）。"""
        register_domain_services(ConcurrentStableFrozenDict({"identity": "identity"}))

        await bootstrap_remote_topologies(
            _app(
                settings=_settings(service="identity", units=["core"]),
                client=_StubClient(payload=_topology_payload()),
            )
        )

        target = resolve_for(DEFAULT_TOPOLOGY_TENANT, "identity")

        assert target.unit_key == "core"


class TestBootstrapConstants(UnitCase):
    """引导常量。"""

    def test_snapshot_path_is_internal_platform_export(self) -> None:
        """快照出口走平台内部面（服务间鉴权）。"""
        assert TOPOLOGY_SNAPSHOT_PATH == "/api/v1/platform/internal/tenant-topologies"

"""能力分配声明差异与授权视图判定（Kiwi 3038）。

为什么钉住：授权是「有有效分配即合法、无分配即越界」的唯一判据——差异计划算错会让声明装载
把人工撤销又打开；入站判定错会让越界调用放行、或让合法调用被拒。声明是基线、人工是覆盖，
撤销不删行、有界生效（TTL 内）都在这里钉住。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from bms_core.collaboration.grant import (
    CALL_RESULT_ALLOWED,
    CALL_RESULT_DENIED,
    CALL_RESULT_EXPIRED,
    GRANT_VIEW_TTL_SECONDS,
    METRIC_CAPABILITY_CALL,
    METRIC_CAPABILITY_DENIED,
    SCOPE_PREFIX,
    CapabilityGrant,
    GrantViewSnapshot,
    RemoteCapabilityGrantSource,
    capability_grant_pairs,
    check_capability_access,
    decide_capability_access,
    declare_capability_grants,
    ensure_grant_view,
    grant_view_key,
    granted_consumers,
    granted_scopes,
    invalidate_capability_grants,
    is_grant_effective,
    plan_grant_sync,
    prime_grant_views,
    record_capability_call,
    register_capability_grant_source,
    scope_action_of,
    warm_grant_views,
)
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.exceptions import CatalogError, PermissionError
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest, ServiceResponse
from bms_core.services.module_registry import CollaborationRecord, register_collaboration_records
from bms_core.testing.case import UnitCase
from tests_support.collaboration import isolated_collaboration_catalogs
from tests_support.metrics import RecordingMetrics

pytestmark = pytest.mark.kiwi_id(3038)

_READ = "biz.identity.user.read"
_READ_2 = "biz.identity.user.list"
_WRITE = "biz.identity.user.write"
_CODES = "biz.identity.user.codes"
_NOW = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)
_PAST = datetime(2020, 1, 1, tzinfo=UTC)
"""确定过去的时刻（真实时钟判定的过期用例用它，避免依赖执行时刻）。"""


def _catalog() -> ConcurrentStableList[CollaborationRecord]:
    """构造三条能力记录（读 / 写 / 码表），读能力默认分配给 platform。

    Returns:
        ConcurrentStableList[CollaborationRecord]: 能力记录。
    """
    return ConcurrentStableList(
        (
            CollaborationRecord(
                name=_READ,
                domain="identity",
                kind="read",
                contract_version="1.0.0",
                path="/api/v1/identity/users",
                default_consumers=ConcurrentStableFrozenList(("platform",)),
            ),
            CollaborationRecord(
                name=_READ_2,
                domain="identity",
                kind="read",
                contract_version="1.0.0",
                path="/api/v1/identity/users",
            ),
            CollaborationRecord(
                name=_WRITE,
                domain="identity",
                kind="write",
                contract_version="1.0.0",
                path="/api/v1/identity/users",
            ),
            CollaborationRecord(
                name=_CODES,
                domain="identity",
                kind="codes",
                contract_version="1.0.0",
            ),
        )
    )


def _grant(
    capability: str,
    consumer: str = "platform",
    *,
    source: str = "declared",
    status: str = "enabled",
    expire_at: datetime | None = None,
) -> CapabilityGrant:
    """构造授权记录。

    Args:
        capability: 能力名。
        consumer: 消费方。
        source: 来源。
        status: 状态。
        expire_at: 有效期。

    Returns:
        CapabilityGrant: 授权记录。
    """
    return CapabilityGrant(
        capability_name=capability,
        consumer_key=consumer,
        source=source,
        status=status,
        expire_at=expire_at,
    )


def _views(
    provider: str, grants: ConcurrentStableList[CapabilityGrant]
) -> ConcurrentStableDict[str, ConcurrentStableList[CapabilityGrant]]:
    """构造单维度预热视图。

    Args:
        provider: 提供方业务域。
        grants: 该维度授权记录。

    Returns:
        ConcurrentStableDict[str, ConcurrentStableList[CapabilityGrant]]: 视图键 → 记录。
    """
    views: ConcurrentStableDict[str, ConcurrentStableList[CapabilityGrant]] = ConcurrentStableDict()
    views.set(grant_view_key(provider=provider), grants)
    return views


def _consumer_views(
    consumer: str, grants: ConcurrentStableList[CapabilityGrant]
) -> ConcurrentStableDict[str, ConcurrentStableList[CapabilityGrant]]:
    """构造消费方维度的预热视图（出站 scope 派生用）。

    Args:
        consumer: 消费方服务键。
        grants: 该维度授权记录。

    Returns:
        ConcurrentStableDict[str, ConcurrentStableList[CapabilityGrant]]: 视图键 → 记录。
    """
    views: ConcurrentStableDict[str, ConcurrentStableList[CapabilityGrant]] = ConcurrentStableDict()
    views.set(grant_view_key(consumer=consumer), grants)
    return views


class _GrantSource:
    """授权视图来源替身（按维度返回预设记录；可设加载失败次数）。"""

    def __init__(self, grants: ConcurrentStableList[CapabilityGrant] | None = None, *, failures: int = 0) -> None:
        """初始化。

        Args:
            grants: 加载返回的记录。
            failures: 前 N 次加载抛错。
        """
        self.grants: ConcurrentStableList[CapabilityGrant] = grants or ConcurrentStableList()
        self.failures = failures
        self.loads: ConcurrentStableList[str] = ConcurrentStableList()
        self.batch_calls: ConcurrentStableList[str] = ConcurrentStableList()

    async def load(
        self, *, provider: str | None = None, consumer: str | None = None
    ) -> ConcurrentStableList[CapabilityGrant]:
        """按维度加载（可注入失败）。

        Args:
            provider: 提供方业务域。
            consumer: 消费方服务键。

        Returns:
            ConcurrentStableList[CapabilityGrant]: 记录。

        Raises:
            ConnectionError: 仍在失败注入窗口内。
        """
        self.loads.add(provider or consumer or "")
        if self.failures > 0:
            self.failures -= 1
            raise ConnectionError("grant view down")
        return self.grants

    async def load_all(
        self, *, providers: ConcurrentStableList[str], consumer: str | None = None
    ) -> ConcurrentStableDict[str, ConcurrentStableList[CapabilityGrant]]:
        """一次加载多维度（记录调用参数）。

        Args:
            providers: 提供方业务域清单。
            consumer: 消费方服务键。

        Returns:
            ConcurrentStableDict[str, ConcurrentStableList[CapabilityGrant]]: 视图键 → 记录。
        """
        self.batch_calls.add(f"{sorted(providers)}|{consumer}")
        views: ConcurrentStableDict[str, ConcurrentStableList[CapabilityGrant]] = ConcurrentStableDict()
        for provider in providers:
            views.set(grant_view_key(provider=provider), self.grants)
        if consumer is not None:
            views.set(grant_view_key(consumer=consumer), self.grants)
        return views


class _StubClient(BaseServiceClient):
    """按预设响应回包的服务间调用客户端（不发起真实调用）。"""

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


class _GrantCase(UnitCase):
    """协作域进程级登记隔离。"""

    async def setup_layer(self) -> None:
        """用例前保存并清空协作域登记（含授权来源与快照）。"""
        await super().setup_layer()
        self._stack.enter_context(isolated_collaboration_catalogs())

    def install(self) -> None:
        """登记能力目录。"""
        register_collaboration_records(_catalog())


class TestGrantEffectiveness(_GrantCase):
    """授权有效性与访问面到 scope 动作。"""

    def test_effective_when_enabled_and_not_expired(self) -> None:
        """启用且未过期（含长期有效）：有效。"""
        assert is_grant_effective(_grant(_READ)) is True
        assert is_grant_effective(_grant(_READ, expire_at=_NOW + timedelta(minutes=5)), now=_NOW) is True

    def test_ineffective_when_disabled_or_expired(self) -> None:
        """停用或已过期：无效。"""
        assert is_grant_effective(_grant(_READ, status="disabled")) is False
        assert is_grant_effective(_grant(_READ, expire_at=_NOW), now=_NOW) is False

    @pytest.mark.parametrize(
        ("kind", "expected"),
        (("read", "read"), ("dataset", "read"), ("write", "write"), ("txn-branch", "write"), ("codes", None)),
    )
    def test_scope_action_of(self, kind: str, expected: str | None) -> None:
        """读与数据集派生读 scope，写与事务分支派生写 scope，码表不产生。"""
        assert scope_action_of(kind) == expected


class TestDeclareAndPlan(_GrantCase):
    """声明基线与差异计划（纯函数）。"""

    def test_declare_collects_default_consumers(self) -> None:
        """声明基线取自能力记录的默认分配。"""
        self.install()

        declared = declare_capability_grants()

        assert [(item.capability_name, item.consumer_key) for item in declared] == [(_READ, "platform")]
        assert declared[0].source == "declared"

    def test_plan_creates_missing_grants(self) -> None:
        """库中无记录：需新建。"""
        plan = plan_grant_sync(ConcurrentStableList((_grant(_READ),)), ConcurrentStableList(), now=_NOW)

        assert [item.capability_name for item in plan.creates] == [_READ]
        assert not plan.restores
        assert not plan.revokes
        assert not plan.warnings

    def test_plan_keeps_enabled_declared_grant(self) -> None:
        """库中已有启用的声明记录：无需动作。"""
        plan = plan_grant_sync(
            ConcurrentStableList((_grant(_READ),)),
            ConcurrentStableList((_grant(_READ),)),
            now=_NOW,
        )

        assert not plan.creates
        assert not plan.restores
        assert not plan.revokes

    def test_plan_restores_disabled_declared_grant(self) -> None:
        """库中声明记录被停用：恢复为启用。"""
        plan = plan_grant_sync(
            ConcurrentStableList((_grant(_READ),)),
            ConcurrentStableList((_grant(_READ, status="disabled"),)),
            now=_NOW,
        )

        assert [item.status for item in plan.restores] == ["enabled"]
        assert plan.restores[0].note

    def test_plan_respects_manual_override(self) -> None:
        """人工来源仍有效：声明装载不重新打开（无动作、无警示）。"""
        plan = plan_grant_sync(
            ConcurrentStableList((_grant(_READ),)),
            ConcurrentStableList((_grant(_READ, source="manual"),)),
            now=_NOW,
        )

        assert not plan.creates
        assert not plan.restores
        assert not plan.warnings

    def test_plan_warns_when_manual_override_is_inactive(self) -> None:
        """人工撤销优先：声明与人工不一致只告警，不静默择一。"""
        plan = plan_grant_sync(
            ConcurrentStableList((_grant(_READ),)),
            ConcurrentStableList((_grant(_READ, source="manual", status="disabled"),)),
            now=_NOW,
        )

        assert not plan.creates
        assert len(plan.warnings) == 1
        assert "声明与人工不一致" in plan.warnings[0]

    def test_plan_revokes_removed_declaration(self) -> None:
        """库中声明记录已不在基线：置撤销。"""
        plan = plan_grant_sync(ConcurrentStableList(), ConcurrentStableList((_grant(_READ),)), now=_NOW)

        assert [item.status for item in plan.revokes] == ["disabled"]
        assert plan.revokes[0].note

    def test_plan_ignores_manual_or_disabled_rows_on_revoke(self) -> None:
        """人工来源与已停用记录不参与撤销计算。"""
        plan = plan_grant_sync(
            ConcurrentStableList(),
            ConcurrentStableList(
                (_grant(_READ, source="manual"), _grant(_WRITE, status="disabled")),
            ),
            now=_NOW,
        )

        assert not plan.revokes

    def test_plan_deduplicates_declared_pairs(self) -> None:
        """基线内同键重复只算一次。"""
        plan = plan_grant_sync(
            ConcurrentStableList((_grant(_READ), _grant(_READ))),
            ConcurrentStableList(),
            now=_NOW,
        )

        assert len(plan.creates) == 1


class TestGrantViewKeyAndSnapshot(_GrantCase):
    """视图键与快照值对象。"""

    def test_view_key_requires_exactly_one_dimension(self) -> None:
        """维度须且只须给一个。"""
        assert grant_view_key(provider="identity") == "provider:identity"
        assert grant_view_key(consumer="platform") == "consumer:platform"

        with pytest.raises(CatalogError) as exc:
            grant_view_key()

        assert "只须给出" in str(exc.value)

        with pytest.raises(CatalogError):
            grant_view_key(provider="identity", consumer="platform")

    def test_snapshot_defaults_to_empty_grants(self) -> None:
        """快照缺省无授权记录。"""
        snapshot = GrantViewSnapshot(key="provider:identity", loaded_at=_NOW)

        assert not snapshot.grants


class TestGrantViewCache(_GrantCase):
    """授权视图来源 / TTL / 失败兜底。"""

    async def test_first_load_caches_snapshot(self) -> None:
        """首次加载建快照；TTL 内不重拉。"""
        source = _GrantSource(ConcurrentStableList((_grant(_READ),)))
        register_capability_grant_source(source)

        first = await ensure_grant_view(provider="identity", now=_NOW)
        second = await ensure_grant_view(provider="identity", now=_NOW)

        assert [item.capability_name for item in first.grants] == [_READ]
        assert second is first
        assert list(source.loads) == ["identity"]

    async def test_expired_snapshot_is_reloaded(self) -> None:
        """超过 TTL 重拉。"""
        source = _GrantSource(ConcurrentStableList((_grant(_READ),)))
        register_capability_grant_source(source)

        await ensure_grant_view(provider="identity", now=_NOW)
        await ensure_grant_view(provider="identity", now=_NOW + timedelta(seconds=GRANT_VIEW_TTL_SECONDS + 1))

        assert len(source.loads) == 2

    async def test_missing_source_raises(self) -> None:
        """来源未登记：抛目录错误（首访即断链，fail-closed）。"""
        with pytest.raises(CatalogError) as exc:
            await ensure_grant_view(provider="identity", now=_NOW)

        assert "来源未登记" in str(exc.value)

    async def test_refresh_failure_keeps_stale_snapshot(self) -> None:
        """刷新失败保留旧快照（有界生效，不因一次失败全断）。"""
        source = _GrantSource(ConcurrentStableList((_grant(_READ),)), failures=0)
        register_capability_grant_source(source)
        await ensure_grant_view(provider="identity", now=_NOW)
        source.failures = 1

        snapshot = await ensure_grant_view(
            provider="identity", now=_NOW + timedelta(seconds=GRANT_VIEW_TTL_SECONDS + 1)
        )

        assert [item.capability_name for item in snapshot.grants] == [_READ]

    async def test_first_load_failure_propagates(self) -> None:
        """首次加载失败且无旧快照：原样上抛。"""
        register_capability_grant_source(_GrantSource(failures=1))

        with pytest.raises(ConnectionError):
            await ensure_grant_view(provider="identity", now=_NOW)

    def test_prime_and_read_pairs(self) -> None:
        """批量预热后可同步读快照；未预热维度返回空。"""
        prime_grant_views(_views("identity", ConcurrentStableList((_grant(_READ),))), now=_NOW)

        assert [item.capability_name for item in capability_grant_pairs(provider="identity")] == [_READ]
        assert not capability_grant_pairs(provider="user")

    def test_prime_tolerates_missing_records(self) -> None:
        """预热视图值为空时按空快照处理（不抛错）。"""
        views: ConcurrentStableDict[str, ConcurrentStableList[CapabilityGrant]] = ConcurrentStableDict()
        views.set("provider:identity", None)  # type: ignore[arg-type]

        prime_grant_views(views, now=_NOW)

        assert not capability_grant_pairs(provider="identity")

    def test_invalidate_by_dimension_or_all(self) -> None:
        """失效按键或不限维度清空。"""
        prime_grant_views(_views("identity", ConcurrentStableList((_grant(_READ),))), now=_NOW)
        prime_grant_views(_views("user", ConcurrentStableList((_grant(_WRITE),))), now=_NOW)

        invalidate_capability_grants(provider="identity")

        assert not capability_grant_pairs(provider="identity")
        assert capability_grant_pairs(provider="user")

        invalidate_capability_grants()

        assert not capability_grant_pairs(provider="user")

    def test_invalidate_unknown_dimension_is_noop(self) -> None:
        """失效一个从未预热的维度：无副作用。"""
        invalidate_capability_grants(provider="identity")

        assert not capability_grant_pairs(provider="identity")

    def test_invalidate_consumer_dimension(self) -> None:
        """按消费方维度失效：只删除该维度快照。"""
        prime_grant_views(_consumer_views("platform", ConcurrentStableList((_grant(_READ),))), now=_NOW)
        prime_grant_views(_views("identity", ConcurrentStableList((_grant(_READ),))), now=_NOW)

        invalidate_capability_grants(consumer="platform")

        assert not capability_grant_pairs(consumer="platform")
        assert capability_grant_pairs(provider="identity")

    async def test_warm_skips_fresh_and_loads_stale(self) -> None:
        """预热只拉陈旧维度；已新鲜的消费方维不重拉。"""
        source = _GrantSource(ConcurrentStableList((_grant(_READ),)))
        register_capability_grant_source(source)

        await warm_grant_views(
            providers=ConcurrentStableList(("identity",)),
            consumer="platform",
            now=_NOW,
        )
        await warm_grant_views(
            providers=ConcurrentStableList(("identity",)),
            consumer="platform",
            now=_NOW,
        )

        assert list(source.batch_calls) == ["['identity']|platform"]

    async def test_warm_all_fresh_returns_without_source(self) -> None:
        """全部新鲜时直接返回（来源未登记也不报错）。"""
        prime_grant_views(_views("identity", ConcurrentStableList((_grant(_READ),))), now=_NOW)

        await warm_grant_views(
            providers=ConcurrentStableList(("identity",)),
            consumer=None,
            now=_NOW,
        )

        assert [item.capability_name for item in capability_grant_pairs(provider="identity")] == [_READ]

    async def test_warm_requires_source(self) -> None:
        """需要拉取但来源未登记：抛目录错误。"""
        with pytest.raises(CatalogError) as exc:
            await warm_grant_views(providers=ConcurrentStableList(("identity",)), now=_NOW)

        assert "来源未登记" in str(exc.value)


class TestGrantDerivation(_GrantCase):
    """出站 scope 与入站消费方派生。"""

    def test_granted_scopes_derive_read_and_write(self) -> None:
        """按有效授权派生 `svc:{域}:{动作}`，同域同动作去重。"""
        self.install()
        prime_grant_views(
            _consumer_views(
                "platform",
                ConcurrentStableList((_grant(_READ), _grant(_READ_2), _grant(_WRITE), _grant(_CODES))),
            ),
            now=_NOW,
        )

        scopes = granted_scopes("platform")

        assert list(scopes) == [f"{SCOPE_PREFIX}:identity:read", f"{SCOPE_PREFIX}:identity:write"]

    def test_granted_scopes_skip_ineffective_and_unknown(self) -> None:
        """过期 / 停用授权与未登记能力都不产生 scope。"""
        self.install()
        prime_grant_views(
            _consumer_views(
                "platform",
                ConcurrentStableList(
                    (
                        _grant(_READ, expire_at=_PAST),
                        _grant(_WRITE, status="disabled"),
                        _grant("biz.identity.missing"),
                    )
                ),
            ),
            now=_NOW,
        )

        assert not granted_scopes("platform")

    def test_granted_scopes_without_consumer_is_empty(self) -> None:
        """未给消费方：空集（不猜）。"""
        assert not granted_scopes("")

    def test_granted_consumers_filters_by_capability(self) -> None:
        """入站允许集合只取本能力的有效授权，去重保序。"""
        self.install()
        prime_grant_views(
            _views(
                "identity",
                ConcurrentStableList(
                    (
                        _grant(_READ, "platform"),
                        _grant(_READ, "tenant"),
                        _grant(_READ, "platform"),
                        _grant(_WRITE, "identity"),
                        _grant(_READ, "ops", expire_at=_PAST),
                    )
                ),
            ),
            now=_NOW,
        )

        assert list(granted_consumers(_READ)) == ["platform", "tenant"]

    def test_unknown_capability_has_no_domain(self) -> None:
        """未登记能力取域：抛目录错误（配置漂移）。"""
        with pytest.raises(CatalogError) as exc:
            granted_consumers("biz.identity.missing")

        assert "能力未登记" in str(exc.value)


class TestAccessDecision(_GrantCase):
    """入站判定与打点。"""

    def test_allowed_denied_and_expired(self) -> None:
        """三种判定：有有效分配放行、无分配越界、仅有过期记录按过期。"""
        self.install()
        prime_grant_views(
            _views(
                "identity",
                ConcurrentStableList(
                    (
                        _grant(_READ, "platform"),
                        _grant(_WRITE, "tenant", expire_at=_NOW - timedelta(seconds=1)),
                    )
                ),
            ),
            now=_NOW,
        )

        assert decide_capability_access(_READ, "platform", now=_NOW) == CALL_RESULT_ALLOWED
        assert decide_capability_access(_READ, "tenant", now=_NOW) == CALL_RESULT_DENIED
        assert decide_capability_access(_WRITE, "tenant", now=_NOW) == CALL_RESULT_EXPIRED

    async def test_record_call_counts_allowed_without_denied(self) -> None:
        """放行只计调用量，不记越权。"""
        metrics = RecordingMetrics()

        await record_capability_call(metrics, capability=_READ, consumer="platform", result=CALL_RESULT_ALLOWED)

        assert metrics.counter_values(METRIC_CAPABILITY_CALL) == [1.0]
        assert not metrics.counter_values(METRIC_CAPABILITY_DENIED)

    async def test_record_call_counts_denied(self) -> None:
        """越界同时记调用量与越权计数。"""
        metrics = RecordingMetrics()

        await record_capability_call(metrics, capability=_READ, consumer="tenant", result=CALL_RESULT_DENIED)

        assert metrics.counter_values(METRIC_CAPABILITY_CALL) == [1.0]
        assert metrics.counter_values(METRIC_CAPABILITY_DENIED) == [1.0]

    async def test_record_call_without_metrics(self) -> None:
        """无指标器时静默跳过（不因打点缺失失败）。"""
        await record_capability_call(None, capability=_READ, consumer="tenant", result=CALL_RESULT_DENIED)

    async def test_check_passes_for_granted_consumer(self) -> None:
        """有有效分配：校验通过（且不抛错）。"""
        self.install()
        register_capability_grant_source(_GrantSource(ConcurrentStableList((_grant(_READ, "platform"),))))
        metrics = RecordingMetrics()

        await check_capability_access(_READ, "platform", metrics=metrics)

        assert metrics.counter_values(METRIC_CAPABILITY_CALL) == [1.0]

    async def test_check_rejects_missing_consumer(self) -> None:
        """缺调用方标识：无法判定，直接拒绝。"""
        with pytest.raises(PermissionError) as exc:
            await check_capability_access(_READ, "")

        self.assert_error(exc.value, code=30001)
        assert "缺少调用方服务标识" in str(exc.value)

    async def test_check_rejects_unregistered_capability(self) -> None:
        """能力未登记：抛目录错误（不按越权处理）。"""
        with pytest.raises(CatalogError):
            await check_capability_access("biz.identity.missing", "platform")

    async def test_check_rejects_denied_with_reason(self) -> None:
        """无有效分配：拒绝并标注越界原因。"""
        self.install()
        register_capability_grant_source(_GrantSource(ConcurrentStableList((_grant(_READ, "platform"),))))

        with pytest.raises(PermissionError) as exc:
            await check_capability_access(_READ, "tenant")

        self.assert_error(exc.value, code=30001)
        assert "无有效分配" in str(exc.value)

    async def test_check_rejects_expired_with_reason(self) -> None:
        """仅有过期分配：拒绝并标注已过期。"""
        self.install()
        register_capability_grant_source(
            _GrantSource(ConcurrentStableList((_grant(_READ, "platform", expire_at=_PAST),)))
        )

        with pytest.raises(PermissionError) as exc:
            await check_capability_access(_READ, "platform")

        assert "授权已过期" in str(exc.value)


class TestRemoteGrantSource(_GrantCase):
    """跨进程来源：经内部出口拉取并校验响应。"""

    async def test_load_success_maps_rows(self) -> None:
        """成功响应按行映射为授权记录；有效期无时区按 UTC 补齐。"""
        client = _StubClient(
            payload={
                "code": 0,
                "data": {
                    "grants": [
                        {
                            "capability_name": _READ,
                            "consumer_key": "platform",
                            "expire_at": "2027-01-01T00:00:00",
                        },
                        {"capability_name": _WRITE, "consumer_key": "tenant"},
                    ]
                },
            }
        )
        source = RemoteCapabilityGrantSource(client)

        grants = await source.load(provider="identity")

        assert [item.capability_name for item in grants] == [_READ, _WRITE]
        assert grants[0].expire_at is not None
        assert grants[0].expire_at.tzinfo is not None
        assert grants[1].expire_at is None
        request = client.requests[0]
        assert request.service == "platform"
        assert request.path.endswith("/capability-grants")
        assert request.query is not None
        assert dict(request.query) == {"provider": "identity"}

    async def test_load_uses_consumer_dimension_when_provider_missing(self) -> None:
        """未给提供方维度时按消费方维度查询（空串也照传）。"""
        client = _StubClient(payload={"code": 0, "data": {"grants": []}})
        source = RemoteCapabilityGrantSource(client)

        await source.load()

        request = client.requests[0]
        assert request.query is not None
        assert dict(request.query) == {"consumer": ""}

    async def test_load_invalid_expire_at_falls_back_to_none(self) -> None:
        """有效期非法视为长期有效（告警，不抛错）。"""
        client = _StubClient(
            payload={"code": 0, "data": {"grants": [{"capability_name": _READ, "consumer_key": "p", "expire_at": "x"}]}}
        )

        grants = await RemoteCapabilityGrantSource(client).load(provider="identity")

        assert grants[0].expire_at is None

    @pytest.mark.parametrize(
        ("status_code", "payload"),
        (
            (503, None),
            (200, ["not-an-object"]),
            (200, {"code": 0}),
            (200, {"code": 0, "data": {}}),
            (200, {"code": 0, "data": {"grants": ["row"]}}),
        ),
    )
    async def test_load_rejects_invalid_responses(self, status_code: int, payload: object) -> None:
        """非 2xx / 非对象 / 缺 data / 缺 grants / 行非对象：一律目录错误。"""
        client = _StubClient(status_code=status_code, payload=payload)

        with pytest.raises(CatalogError):
            await RemoteCapabilityGrantSource(client).load(provider="identity")

    async def test_load_all_groups_by_view_key(self) -> None:
        """预热走逐维拉取并按视图键分组。"""
        client = _StubClient(
            payload={"code": 0, "data": {"grants": [{"capability_name": _READ, "consumer_key": "platform"}]}}
        )
        source = RemoteCapabilityGrantSource(client)

        views = await source.load_all(providers=ConcurrentStableList(("identity", "user")), consumer="platform")

        assert list(views) == ["provider:identity", "provider:user", "consumer:platform"]
        assert len(client.requests) == 3

    async def test_load_all_without_consumer_skips_consumer_dimension(self) -> None:
        """未给消费方：只拉提供方维度。"""
        client = _StubClient(payload={"code": 0, "data": {"grants": []}})

        views = await RemoteCapabilityGrantSource(client).load_all(providers=ConcurrentStableList(("identity",)))

        assert list(views) == ["provider:identity"]

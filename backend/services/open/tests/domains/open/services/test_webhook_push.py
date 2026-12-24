"""网络回调订阅匹配、消费组声明与最小消费处理器测试（阶段十 04_01；Kiwi 用例 3633）。

覆盖：`webhook-push` 消费组按可订阅事件动态派生（当前 18 条）、合并 / 校验通过、`ApplicationFactory`
覆写入口；订阅匹配器按当前租户库直查启用未软删订阅 + 事件名精确匹配；最小处理器租户解析、缺租户 /
租户不可解析失败分支、注入与默认懒建路径（不写记录、不外呼）；配置节与文档口径一致性。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import OpenSettings, SecretCipherSettings, Settings
from bms_core.core.exceptions import EventConsumeError
from bms_core.db.registry import EngineRegistry
from bms_core.db.session import DbSession
from bms_core.db.tenant import TenantContext
from bms_core.events.base import EventConsumer, EventEnvelope
from bms_core.events.consumer_records import (
    merge_event_consumer_records,
    validate_event_consumer_records,
)
from bms_core.events.contracts import subscribable_event_types
from bms_core.events.platform_events import register_platform_event_contracts
from bms_open.domains.open.models.webhook import SysWebhook
from bms_open.domains.open.repositories.webhook import SysWebhookRepository
from bms_open.domains.open.services import webhook_consumer as consumer_module
from bms_open.domains.open.services.webhook_consumer import (
    WEBHOOK_PUSH_GROUP,
    WebhookPushConsumer,
    event_consumer_records,
)
from bms_open.domains.open.services.webhook_matcher import WebhookSubscriptionMatcher
from bms_open.main import ApplicationFactory
from tests_support.db_key_router import ExistingEngineRouter
from tests_support.service_cases import OpenCase, OpenDbCase, ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3633)

_BACKEND_ROOT = Path(__file__).resolve().parents[6]
_REPO_ROOT = _BACKEND_ROOT.parent
_CONFIG_PATH = _BACKEND_ROOT / "config.toml"
_CONFIG_DEV_PATH = _BACKEND_ROOT / "config.dev.toml"
_SYS_WEBHOOK_DOC = _REPO_ROOT / "bms文档" / "设计" / "数据库设计" / "数据表设计" / "sys_webhook.md"
_WEBHOOK_OVERVIEW = _REPO_ROOT / "bms文档" / "设计" / "概要设计" / "21_概要设计_Webhook管理.md"
_BACKEND_BASE_DOC = _REPO_ROOT / "bms文档" / "后端基类清单.md"


def _tenant() -> TenantContext:
    """演示租户上下文（demo / 1001）。"""
    return TenantContext(code="demo", db_key="tenant_demo", name="演示租户", tenant_id=1001)


def _event(event_type: str, *, tenant_id: str | None = "1001") -> EventEnvelope:
    """构造事件信封。"""
    return EventEnvelope(
        event_type=event_type,
        payload=ConcurrentStableDict({"k": "v"}),
        tenant_id=tenant_id,
        event_id=uuid4().hex,
    )


class _FakeLookup:
    """脚本化租户源替身：按主键返回演示租户，未知主键抛 `TenantNotFoundError`。"""

    def __init__(self, *, error: bool = False) -> None:
        self.error = error
        self.lookups: ConcurrentStableList[str] = ConcurrentStableList()

    async def by_id(self, tenant_id: str, *, readonly: bool = False) -> TenantContext:
        """按主键解析租户。"""
        del readonly
        self.lookups.add(tenant_id)
        if self.error:
            raise RuntimeError("tenant lookup failed")
        return _tenant()


class _RecordingMatcher(WebhookSubscriptionMatcher):
    """记录型匹配器替身（转调真实匹配逻辑并记录事件类型）。"""

    def __init__(self) -> None:
        super().__init__()
        self.events: ConcurrentStableList[str] = ConcurrentStableList()

    async def match(self, session: DbSession, event_type: str) -> ConcurrentStableList[SysWebhook]:
        """记录事件类型后调用真实匹配逻辑。"""
        self.events.add(event_type)
        return await super().match(session, event_type)


class TestConsumerDeclaration(ServiceUnitCase):
    """消费组声明、合并校验与应用工厂覆写。"""

    def test_records_follow_subscribable_events(self) -> None:
        """每条可订阅事件一条声明：组名 webhook-push、并行无序、工厂可构造处理器。"""
        register_platform_event_contracts()
        expected = subscribable_event_types()
        records = event_consumer_records()

        assert len(expected) == 18
        assert [record.event_type for record in records] == list(expected)
        assert [record.consumer for record in records] == [WEBHOOK_PUSH_GROUP] * len(expected)
        assert all(record.ordered is False for record in records)
        assert all(record.description for record in records)
        for record in records:
            first = record.handler_factory()
            second = record.handler_factory()
            assert isinstance(first, WebhookPushConsumer)
            assert isinstance(first, EventConsumer)
            assert first is not second
            assert first.event_type == record.event_type

    def test_merge_and_validate_qualifies_group_name(self) -> None:
        """合并补前缀为 `bms-webhook-push`，声明通过装配校验。"""
        register_platform_event_contracts()
        records = event_consumer_records()

        merged = merge_event_consumer_records(records, group_prefix="bms")

        assert len(merged) == len(records)
        assert {record.consumer for record in merged} == {"bms-webhook-push"}
        assert list(validate_event_consumer_records(merged)) == []
        assert list(validate_event_consumer_records(merge_event_consumer_records(records))) == []

    def test_factory_overrides_event_consumer_records(self) -> None:
        """`ApplicationFactory.event_consumer_records()` 返回推送组声明（服务应用工厂自持入口）。"""
        register_platform_event_contracts()
        declared = ApplicationFactory().event_consumer_records()

        assert len(declared) == len(subscribable_event_types())
        assert {record.consumer for record in declared} == {WEBHOOK_PUSH_GROUP}
        assert {record.event_type for record in declared} == set(subscribable_event_types())


class TestDefaultHelpers(OpenCase):
    """按配置懒建的进程级资源与默认会话开合。"""

    def test_registry_getter_is_cached(self) -> None:
        """引擎注册表懒建且进程内复用。"""
        _ = self.app
        self.monkeypatch.setattr(consumer_module, "_registry_cache", None)

        first = consumer_module._registry()  # pyright: ignore[reportPrivateUsage]
        second = consumer_module._registry()  # pyright: ignore[reportPrivateUsage]

        assert isinstance(first, EngineRegistry)
        assert first is second

    def test_lookup_getter_is_cached(self) -> None:
        """租户源懒建且进程内复用。"""
        _ = self.app
        self.monkeypatch.setattr(consumer_module, "_lookup_cache", None)

        first = consumer_module._lookup()  # pyright: ignore[reportPrivateUsage]
        second = consumer_module._lookup()  # pyright: ignore[reportPrivateUsage]

        assert first is second
        assert hasattr(first, "by_id")

    async def test_default_session_opener_opens_by_db_key(self) -> None:
        """默认开合口按租户库键开会话（路由到共享库真引擎）。"""
        from tests_support.shared_access import shared_engine, shared_tenant_url

        engine = shared_engine(shared_tenant_url())
        try:
            self.monkeypatch.setattr(consumer_module, "_registry_cache", ExistingEngineRouter(engine))

            async with consumer_module._default_session_opener(_tenant()) as session:  # pyright: ignore[reportPrivateUsage]
                assert session is not None
        finally:
            await engine.dispose()


class _DbCase(OpenDbCase):
    """数据库夹具：造订阅行与构造会话开合替身。"""

    def session_opener(self) -> Callable[[TenantContext], Any]:
        """返回产出当前用例会话的异步上下文管理器工厂。"""

        @asynccontextmanager
        async def _open(tenant: TenantContext) -> AsyncGenerator[DbSession]:
            del tenant
            yield self.session

        return _open

    async def _seed(
        self,
        suffix: str,
        *,
        events: str,
        status: str = "enabled",
        delete: bool = False,
    ) -> int:
        """落一条订阅行（可指定事件 / 状态 / 是否软删）并返回主键。"""
        row = SysWebhook(
            name=self.slug(suffix),
            url="https://cb.example.test/hook",
            events=events,
            secret="enc:v1:k1:token",
            status=status,
            fail_count=0,
        )
        self.session.add(row)
        await self.session.commit()
        row_id = row.id
        if delete:
            await SysWebhookRepository(self.session).soft_delete(row_id)
            await self.session.commit()
        return row_id


class TestMatcher(_DbCase):
    """订阅匹配器：租户库直查 + 启用状态 + 事件名精确匹配。"""

    async def test_matches_only_enabled_with_exact_event(self) -> None:
        """启用且事件精确匹配命中；未订阅 / 子串 / 停用 / 软删 / 非法事件列均不命中。"""
        _event_name = "identity.user.jit_created"
        matched = await self._seed("matched", events=f'["sys.user.updated", "{_event_name}"]')
        mismatch = await self._seed("mismatch", events='["sys.user.updated"]')
        substring = await self._seed("substring", events='["identity.user.jit_created2"]')
        disabled = await self._seed("disabled", events=f'["{_event_name}"]', status="disabled")
        removed = await self._seed("removed", events=f'["{_event_name}"]', delete=True)
        malformed = await self._seed("malformed", events='["identity.user.jit_created", 1')
        non_list = await self._seed("non-list", events=f'{{"x":"{_event_name}"}}')

        rows = await WebhookSubscriptionMatcher().match(self.session, _event_name)
        ids = {row.id for row in rows}

        assert matched in ids
        assert {mismatch, substring, disabled, removed, malformed, non_list}.isdisjoint(ids)


class TestMinimalConsumer(_DbCase):
    """最小消费处理器：租户解析、匹配调用与失败分支。"""

    async def test_consume_matches_and_returns(self) -> None:
        """已订阅事件消费成功并调用匹配器（不写推送记录）。"""
        row_id = await self._seed("consume", events='["tenant.purged"]')
        matcher = _RecordingMatcher()
        lookup = _FakeLookup()
        consumer = WebhookPushConsumer(
            "tenant.purged",
            tenant_lookup=cast("Any", lookup),
            session_opener=self.session_opener(),
            matcher=matcher,
        )

        await consumer.consume(_event("tenant.purged"))

        assert list(lookup.lookups) == ["1001"]
        assert list(matcher.events) == ["tenant.purged"]
        rows = await SysWebhookRepository(self.session).list_enabled()
        assert row_id in {row.id for row in rows}

    async def test_consume_unsubscribed_event_still_succeeds(self) -> None:
        """未订阅事件消费也成功返回（仅筛选，不抬错）。"""
        consumer = WebhookPushConsumer(
            "sys.user.created",
            tenant_lookup=cast("Any", _FakeLookup()),
            session_opener=self.session_opener(),
            matcher=WebhookSubscriptionMatcher(),
        )

        await consumer.consume(_event("sys.user.created"))

    async def test_consume_missing_or_unresolvable_tenant(self) -> None:
        """缺租户位 / 租户解析失败均 `EventConsumeError`。"""
        consumer = WebhookPushConsumer(
            "tenant.purged",
            tenant_lookup=cast("Any", _FakeLookup()),
            session_opener=self.session_opener(),
        )
        with pytest.raises(EventConsumeError, match="缺少租户位"):
            await consumer.consume(_event("tenant.purged", tenant_id=None))

        failing = WebhookPushConsumer(
            "tenant.purged",
            tenant_lookup=cast("Any", _FakeLookup(error=True)),
            session_opener=self.session_opener(),
        )
        with pytest.raises(EventConsumeError, match="租户不可解析"):
            await failing.consume(_event("tenant.purged"))

    async def test_consume_default_branches_paths(self) -> None:
        """构造替身缺省（matcher / session_opener / tenant_lookup）分支均可用。"""
        _ = self.app
        matcher = WebhookSubscriptionMatcher()
        consumer = WebhookPushConsumer(
            "tenant.purged",
            tenant_lookup=cast("Any", _FakeLookup()),
            session_opener=self.session_opener(),
            matcher=matcher,
        )
        self.monkeypatch.setattr(consumer_module, "WebhookSubscriptionMatcher", lambda: matcher)
        await consumer.consume(_event("tenant.purged"))

        self.monkeypatch.setattr(consumer_module, "_lookup", lambda: _FakeLookup())
        default_session_consumer = WebhookPushConsumer(
            "tenant.purged",
            tenant_lookup=None,
            session_opener=None,
            matcher=None,
        )
        from tests_support.shared_access import shared_engine, shared_tenant_url

        engine = shared_engine(shared_tenant_url())
        try:
            self.monkeypatch.setattr(consumer_module, "_registry_cache", ExistingEngineRouter(engine))
            await default_session_consumer.consume(_event("tenant.purged"))
        finally:
            await engine.dispose()


class TestConfigAndDocsConsistency(ServiceUnitCase):
    """配置节与文档回写口径一致（`[secret_cipher]` / `[open]` 放行开关 / 表文件 / 概要与基类清单）。"""

    def test_config_sections_present(self) -> None:
        """`config.toml` 含 `[secret_cipher]` 与部署级放行开关；dev 放行开关为 true。"""
        config = _CONFIG_PATH.read_text(encoding="utf-8")
        dev = _CONFIG_DEV_PATH.read_text(encoding="utf-8")

        assert "[secret_cipher]" in config
        assert 'provider = "aesgcm"' in config
        assert "[secret_cipher.keys]" in config
        assert "webhook_allow_private_hosts = false" in config
        assert "[open]" in dev
        assert "webhook_allow_private_hosts = true" in dev

    def test_docs_record_confirmed_contracts(self) -> None:
        """概要 / 表文件 / 后端基类清单记录密文格式、放行开关与 `secret_cipher` 能力。"""
        overview = _WEBHOOK_OVERVIEW.read_text(encoding="utf-8")
        table_doc = _SYS_WEBHOOK_DOC.read_text(encoding="utf-8")
        base_doc = _BACKEND_BASE_DOC.read_text(encoding="utf-8")

        assert "webhook_allow_private_hosts" in overview
        assert "enc:v1:" in table_doc
        assert "AES-256-GCM" in table_doc
        assert "BaseSecretCipher" in base_doc
        assert "secret_cipher" in base_doc

    def test_settings_type_exposes_new_fields(self) -> None:
        """配置模型含新增字段（类型检查不依赖具体运行环境）。"""
        fields = cast("Any", Settings).model_fields
        assert "secret_cipher" in fields
        assert "webhook_allow_private_hosts" in OpenSettings.model_fields
        assert "keys" in SecretCipherSettings.model_fields

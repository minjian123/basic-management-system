"""平台默认事件契约与产品扩展点（Kiwi 2656）：清单口径、关键载荷、幂等登记。

为什么这层要测：`PLATFORM_EVENT_CONTRACTS` 是平台对外承诺的事件面，改动即跨服务契约变更：
① 条数 / 命名 / 域登记错一条，启动校验拒启或事件发到未登记域、消费方订阅不到；
② 租户事件从 `tenant_code` 改 `tenant_id` 是**破坏性变更**（2.x），版本写错会让消费方按旧结构解析；
③ `tenant.deleted` 与 `tenant.purged` 语义不同（停写 vs 授权删数据），字段混用会导致产品提前删数据；
④ 登记必须幂等：装配与快照 CLI 都会调用，重复登记报错就等于随机拒启。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList, ConcurrentStableSet
from bms_core.events.contracts import (
    EVENT_TYPE_RE,
    EventContractRegistry,
    EventSubscription,
    default_event_contract_registry,
    validate_event_contract,
)
from bms_core.events.platform_events import (
    PLATFORM_EVENT_CONTRACTS,
    PLATFORM_EVENT_SUBSCRIPTIONS,
    TENANT_ID_PAYLOAD_KEY,
    register_platform_event_contracts,
)
from bms_core.events.product_events import (
    PRODUCT_EVENT_CONTRACTS,
    PRODUCT_EVENT_SUBSCRIPTIONS,
    register_product_event_contracts,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2656)

_PLATFORM_DOMAINS = ConcurrentStableSet({"sys", "wf", "file", "notification", "tenant", "identity", "open"})


def _contract(event_type: str):
    """按事件类型取平台契约。"""
    return next(item for item in PLATFORM_EVENT_CONTRACTS if item.event_type == event_type)


class TestPlatformCatalog(UnitCase):
    """平台契约清单的形态与命名。"""

    def test_contract_count(self) -> None:
        assert len(PLATFORM_EVENT_CONTRACTS) == 38

    def test_event_types_are_unique(self) -> None:
        types = [item.event_type for item in PLATFORM_EVENT_CONTRACTS]

        assert len(types) == len(set(types))

    def test_event_types_match_pattern(self) -> None:
        for contract in PLATFORM_EVENT_CONTRACTS:
            assert EVENT_TYPE_RE.fullmatch(contract.event_type), contract.event_type

    def test_all_contracts_validate(self) -> None:
        errors: ConcurrentStableList[str] = ConcurrentStableList()
        for contract in PLATFORM_EVENT_CONTRACTS:
            errors.update(validate_event_contract(contract, domains=_PLATFORM_DOMAINS))

        assert errors == []

    def test_subscriptions_are_empty(self) -> None:
        assert PLATFORM_EVENT_SUBSCRIPTIONS.to_list() == []


class TestVersionFamilies(UnitCase):
    """契约版本口径（破坏性变更必须体现在主版本上）。"""

    def test_tenant_family_version(self) -> None:
        for event_type in ("tenant.created", "tenant.suspended", "tenant.activated", "tenant.deleted"):
            assert _contract(event_type).version == "2.2.0"

    def test_tenant_purged_is_independent(self) -> None:
        assert _contract("tenant.purged").version == "1.0.0"

    def test_user_events_upgraded(self) -> None:
        for event_type in ("sys.user.created", "sys.user.updated", "sys.user.deleted"):
            assert _contract(event_type).version == "2.0.0"

    def test_notice_and_notification_versions(self) -> None:
        assert _contract("notification.requested").version == "1.1.0"
        assert _contract("sys.notice.published").version == "1.1.0"

    def test_workflow_event_family_versions_and_fields(self) -> None:
        assert _contract("wf.process.deployed").version == "1.0.0"
        for event_type in (
            "wf.instance.started",
            "wf.task.completed",
            "wf.instance.rejected",
            "wf.instance.finished",
        ):
            assert _contract(event_type).version == "1.1.0"
        assert _contract("wf.task.created").version == "1.0.0"
        assert _contract("wf.instance.withdrawn").version == "1.0.0"

    def test_workflow_task_created_and_withdrawn_fields(self) -> None:
        created = _contract("wf.task.created").fields
        assert {
            "instance_id",
            "task_id",
            "node_id",
            "approver",
            "definition_key",
            "version",
            "business_type",
            "business_id",
        } <= set(created.keys())
        assert created["task_id"].required is True
        assert created["node_name"].required is False
        withdrawn = _contract("wf.instance.withdrawn").fields
        assert {"instance_id", "operator", "definition_key", "version", "business_type", "business_id"} <= set(
            withdrawn.keys()
        )
        assert withdrawn["operator"].required is True
        assert withdrawn["comment"].required is False

    def test_workflow_existing_events_added_optional_fields(self) -> None:
        for event_type, expected in (
            (
                "wf.instance.started",
                {"definition_key", "version", "initiator", "node_id", "node_name"},
            ),
            (
                "wf.task.completed",
                {"node_id", "node_name", "definition_key", "version", "business_type", "business_id", "comment"},
            ),
            (
                "wf.instance.rejected",
                {
                    "comment",
                    "task_id",
                    "definition_key",
                    "version",
                    "business_type",
                    "business_id",
                    "action",
                    "approver",
                },
            ),
            (
                "wf.instance.finished",
                {"definition_key", "version", "business_type", "business_id"},
            ),
        ):
            fields = _contract(event_type).fields
            for name in expected:
                assert name in fields, f"{event_type}.{name}"
                assert fields[name].required is False
        # 既有核心必填字段保持必填
        assert _contract("wf.instance.started").fields["instance_id"].required is True
        assert _contract("wf.task.completed").fields["task_id"].required is True
        assert _contract("wf.instance.rejected").fields["node_id"].required is True
        assert _contract("wf.instance.finished").fields["result"].required is True
        # 升级新增字段必须可选（所有非原有核心字段均 required=False）
        assert _contract("wf.instance.started").fields["definition_key"].required is False
        assert _contract("wf.task.completed").fields["node_id"].required is False
        assert _contract("wf.instance.rejected").fields["task_id"].required is False
        assert _contract("wf.instance.finished").fields["definition_key"].required is False

    def test_default_version_for_rest(self) -> None:
        assert _contract("sys.dept.changed").version == "1.0.0"
        assert _contract("file.uploaded").version == "1.0.0"


class TestPayloadShape(UnitCase):
    """关键载荷：租户 / 用户 / 注销 / 物理清理 / 审计。"""

    def test_user_payload_has_no_dept(self) -> None:
        fields = _contract("sys.user.created").fields

        assert set(fields.keys()) == {"user_id", "username", "status"}
        assert "dept_id" not in fields

    def test_tenant_payload_fields(self) -> None:
        fields = _contract("tenant.created").fields

        assert set(fields.keys()) == {TENANT_ID_PAYLOAD_KEY, "db_key", "status", "version"}
        assert fields[TENANT_ID_PAYLOAD_KEY].required is True
        assert fields["version"].required is False

    def test_tenant_deleted_has_extra_optional_fields(self) -> None:
        fields = _contract("tenant.deleted").fields

        assert {"purge_at", "reason"} <= set(fields.keys())
        assert fields["purge_at"].required is False
        assert fields["reason"].required is False

    def test_tenant_purged_reports_cleanup_counts(self) -> None:
        fields = _contract("tenant.purged").fields

        assert {"dropped_services", "failed_services"} <= set(fields.keys())
        assert "purge_at" not in fields

    def test_audit_events_have_coordinates(self) -> None:
        operation = _contract("sys.operation.logged").fields
        login = _contract("sys.login.logged").fields
        changed = _contract("sys.data.changed").fields

        assert {"module", "action", "method", "path", "status"} <= set(operation.keys())
        assert {"username", "status"} <= set(login.keys())
        assert {"table", "field"} <= set(changed.keys())


class TestRegistration(UnitCase):
    """登记幂等与隔离。"""

    def test_register_into_custom_registry(self) -> None:
        registry = EventContractRegistry()

        register_platform_event_contracts(registry)
        register_platform_event_contracts(registry)

        assert len(registry.contracts()) == len(PLATFORM_EVENT_CONTRACTS)
        assert registry.subscriptions().to_list() == []

    def test_register_into_default_registry_is_idempotent(self) -> None:
        register_platform_event_contracts()
        before = len(default_event_contract_registry().contracts())

        register_platform_event_contracts()

        assert len(default_event_contract_registry().contracts()) == before
        assert default_event_contract_registry().contract("tenant.purged") is not None


class TestProductExtensionPoint(UnitCase):
    """产品事件契约登记扩展点（bms 侧本期为空）。"""

    def test_product_lists_are_empty(self) -> None:
        assert PRODUCT_EVENT_CONTRACTS.to_list() == []
        assert PRODUCT_EVENT_SUBSCRIPTIONS.to_list() == []

    def test_empty_registration_is_noop(self) -> None:
        registry = EventContractRegistry()

        register_product_event_contracts(registry=registry)

        assert registry.contracts().to_list() == []
        assert registry.subscriptions().to_list() == []

    def test_product_contracts_are_registered(self) -> None:
        registry = EventContractRegistry()
        contract = _contract("sys.user.created")
        subscription = EventSubscription(
            consumer="demo.consumer",
            event_type="sys.user.created",
            supported_majors=ConcurrentStableFrozenList((2,)),
        )

        register_product_event_contracts(
            ConcurrentStableList([contract]),
            subscriptions=ConcurrentStableList([subscription]),
            registry=registry,
        )

        assert registry.contract("sys.user.created") == contract
        assert registry.subscriptions().to_list() == [subscription]


class TestDefaultRegistryPath(UnitCase):
    """缺省目标注册表（不传 registry 时落进程级默认注册表）。"""

    def test_product_registration_defaults_to_process_registry(self) -> None:
        registry = default_event_contract_registry()
        before = len(registry.contracts())

        register_product_event_contracts()

        assert len(registry.contracts()) == before


class TestFieldNullability(UnitCase):
    """字段必填口径抽查（新增字段必须可选，避免破坏性变更）。"""

    def test_optional_fields_are_optional(self) -> None:
        assert _contract("file.upload.abandoned").fields["upload_id"].required is False
        assert _contract("wf.instance.rejected").fields["comment"].required is False
        assert _contract("sys.job.completed").fields["error"].required is False

    def test_required_fields_are_required(self) -> None:
        assert _contract("file.uploaded").fields["sha256"].required is True
        assert _contract("sys.notice.published").fields["is_top"].required is True
        assert _contract("sys.job.started").fields["attempt"].required is True

    def test_unknown_event_type_lookup_raises(self) -> None:
        with pytest.raises(StopIteration):
            _contract("sys.user.unknown")


class TestSubscriptionRegistration(UnitCase):
    """平台订阅清单非空时也要登记（当前为空，走 monkeypatch 覆盖登记分支）。"""

    def test_registers_subscriptions(self, monkeypatch: pytest.MonkeyPatch) -> None:
        registry = EventContractRegistry()
        subscription = EventSubscription(consumer="demo.consumer", event_type="sys.user.created")
        monkeypatch.setattr(
            "bms_core.events.platform_events.PLATFORM_EVENT_SUBSCRIPTIONS",
            ConcurrentStableList([subscription]),
        )

        register_platform_event_contracts(registry)

        assert registry.subscriptions().to_list() == [subscription]

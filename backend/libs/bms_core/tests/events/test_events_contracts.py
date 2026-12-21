"""事件契约（Kiwi 2654）：模型往返、注册表、命名与兼容校验、快照与订阅覆盖。

为什么这层要测：事件是**长期对外契约**，这里的判定就是「能不能安全发版」的闸门：
① 判宽：删字段 / 改类型 / 加必填直接发出去，老消费方在运行期炸，且事故不可回滚（消息已投递）；
② 判严：把「主版本内新增可选字段」也拦下，正常演进被迫升主版本，全量消费方都要改；
③ 快照不往返：零漂移门禁天天误报，最后被人为忽略，等于没有门禁；
④ 订阅覆盖漏判：主版本升级后仍有消费方按旧版本解析，毒消息堆积到死信才发现。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

import json
from typing import Any

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.exceptions import EventContractError
from bms_core.events.base import EventEnvelope
from bms_core.events.contracts import (
    DEFAULT_EVENT_VERSION,
    RESERVED_PAYLOAD_KEYS,
    EventContract,
    EventContractRegistry,
    EventFieldSpec,
    EventSubscription,
    check_event_compatibility,
    check_snapshot_compatibility,
    check_subscription_coverage,
    default_event_contract_registry,
    event_snapshot_payload,
    event_version_compatible,
    parse_event_snapshot,
    register_event_contract,
    register_event_subscription,
    render_event_snapshot,
    require_event_version_compatible,
    resolve_event_contract,
    resolve_event_version,
    validate_event_contract,
    validate_event_payload,
    validate_event_registry,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2654)


def _fields(**specs: object) -> ConcurrentStableFrozenDict[str, EventFieldSpec]:
    """按「字段名=类型」或「字段名=(类型, 必填)」造字段规格。"""
    built: ConcurrentStableDict[str, EventFieldSpec] = ConcurrentStableDict()
    for name, spec in specs.items():
        if isinstance(spec, tuple):
            field_type, required = spec
            built.set(name, EventFieldSpec(type=str(field_type), required=bool(required)))
        else:
            built.set(name, EventFieldSpec(type=str(spec)))
    return ConcurrentStableFrozenDict(built)


def _contract(
    event_type: str = "sys.user.created",
    version: str = "1.0.0",
    *,
    deprecated: bool = False,
    **fields: object,
) -> EventContract:
    """造一条事件契约（默认不含字段）。"""
    return EventContract(
        event_type=event_type,
        version=version,
        fields=_fields(**fields) if fields else ConcurrentStableFrozenDict(),
        deprecated=deprecated,
    )


def _subscription(
    consumer: str = "notification.inbox",
    event_type: str = "sys.user.created",
    majors: ConcurrentStableFrozenList[int] | None = None,
) -> EventSubscription:
    """造一条订阅声明。"""
    supported = ConcurrentStableFrozenList((1,)) if majors is None else ConcurrentStableFrozenList(majors)
    return EventSubscription(
        consumer=consumer,
        event_type=event_type,
        supported_majors=supported,
    )


class TestModels(UnitCase):
    """字段规格 / 契约 / 订阅的快照往返。"""

    def test_field_spec_snapshot_roundtrip(self) -> None:
        spec = EventFieldSpec(type="integer", required=True)

        snapshot = spec.to_snapshot()

        assert snapshot.to_list() == [("type", "integer"), ("required", True)]
        assert EventFieldSpec.from_snapshot(snapshot) == spec

    def test_field_spec_defaults(self) -> None:
        spec = EventFieldSpec.from_snapshot(ConcurrentStableDict())

        assert (spec.type, spec.required) == ("string", False)

    def test_contract_properties(self) -> None:
        contract = _contract(version="2.3.4", user_id="string")

        assert contract.domain == "sys"
        assert contract.major == 2

    def test_contract_invalid_version_has_no_major(self) -> None:
        assert _contract(version="2.3").major is None

    def test_contract_snapshot_sorts_fields(self) -> None:
        contract = _contract(version="1.1.0", zeta="string", alpha=("integer", True))

        snapshot = contract.to_snapshot()

        fields: Any = snapshot.get("fields")
        assert list(fields.keys()) == ["alpha", "zeta"]
        assert snapshot.get("version") == "1.1.0"
        assert snapshot.get("deprecated") is False

    def test_contract_snapshot_roundtrip(self) -> None:
        contract = _contract(version="1.2.0", user_id=("string", True), note="string")

        restored = EventContract.from_snapshot(contract.to_snapshot())

        assert restored == contract

    def test_subscription_accepts(self) -> None:
        subscription = _subscription(majors=(1, 2))

        assert subscription.accepts("2.0.0") is True
        assert subscription.accepts(None) is True
        assert subscription.accepts("3.0.0") is False
        assert subscription.accepts("bad") is False

    def test_subscription_snapshot_roundtrip(self) -> None:
        subscription = _subscription(majors=(1, 2))

        snapshot = subscription.to_snapshot()
        restored = EventSubscription.from_snapshot(snapshot)

        assert snapshot.get("supported_majors") == [1, 2]
        assert restored == subscription

    def test_subscription_snapshot_defaults(self) -> None:
        restored = EventSubscription.from_snapshot(
            ConcurrentStableDict({"consumer": "c", "event_type": "sys.user.created"})
        )

        assert restored.supported_majors.to_list() == []


class TestRegistry(UnitCase):
    """注册表登记、去重、排序与版本解析。"""

    def test_register_is_idempotent(self) -> None:
        registry = EventContractRegistry()
        contract = _contract()

        registry.register(contract)
        registry.register(contract)

        assert registry.contracts().to_list() == [contract]

    def test_register_rejects_conflict(self) -> None:
        registry = EventContractRegistry()
        registry.register(_contract())

        with pytest.raises(EventContractError) as caught:
            registry.register(_contract(version="2.0.0"))

        assert "重复登记" in str(caught.value)

    def test_subscription_is_idempotent_and_rejects_conflict(self) -> None:
        registry = EventContractRegistry()
        subscription = _subscription()
        registry.register_subscription(subscription)
        registry.register_subscription(subscription)

        with pytest.raises(EventContractError):
            registry.register_subscription(_subscription(majors=(1, 2)))

        assert registry.subscriptions().to_list() == [subscription]

    def test_contracts_and_subscriptions_sorted(self) -> None:
        registry = EventContractRegistry()
        registry.register(_contract("sys.user.updated"))
        registry.register(_contract("sys.user.created"))
        registry.register_subscription(_subscription(consumer="b"))
        registry.register_subscription(_subscription(consumer="a"))

        assert [item.event_type for item in registry.contracts()] == ["sys.user.created", "sys.user.updated"]
        assert [item.consumer for item in registry.subscriptions()] == ["a", "b"]

    def test_subscriptions_for_filters(self) -> None:
        registry = EventContractRegistry()
        registry.register_subscription(_subscription(consumer="a"))
        registry.register_subscription(_subscription(consumer="b", event_type="sys.user.updated"))

        assert [item.consumer for item in registry.subscriptions_for("sys.user.created")] == ["a"]

    def test_resolve_version_falls_back(self) -> None:
        registry = EventContractRegistry()
        registry.register(_contract(version="2.0.0"))

        assert registry.resolve_version("sys.user.created") == "2.0.0"
        assert registry.resolve_version("sys.user.unknown") == DEFAULT_EVENT_VERSION

    def test_module_level_helpers_use_custom_registry(self) -> None:
        registry = EventContractRegistry()
        contract = _contract(version="3.0.0")

        register_event_contract(contract, registry=registry)
        register_event_subscription(_subscription(), registry=registry)

        assert resolve_event_contract("sys.user.created", registry=registry) == contract
        assert resolve_event_version("sys.user.created", registry=registry) == "3.0.0"
        assert resolve_event_contract("nope", registry=registry) is None

    def test_default_registry_is_singleton(self) -> None:
        assert default_event_contract_registry() is default_event_contract_registry()


class TestContractValidation(UnitCase):
    """单契约校验：命名 / 域 / 版本 / 字段。"""

    def test_valid_contract_passes(self) -> None:
        errors = validate_event_contract(_contract(user_id="string"), domains=ConcurrentStableSet({"sys"}))

        assert errors == []

    def test_invalid_event_name(self) -> None:
        errors = validate_event_contract(_contract("Sys.User"), domains=None)

        assert any("事件名非法" in item for item in errors)

    def test_unregistered_domain(self) -> None:
        errors = validate_event_contract(_contract(), domains=ConcurrentStableSet({"identity"}))

        assert any("事件域未登记：sys" in item for item in errors)

    def test_invalid_version(self) -> None:
        errors = validate_event_contract(_contract(version="1.0"), domains=None)

        assert any("契约版本非法" in item for item in errors)

    def test_invalid_field_name(self) -> None:
        errors = validate_event_contract(_contract(UserId="string"), domains=None)

        assert any("字段名非法" in item for item in errors)

    def test_reserved_payload_key(self) -> None:
        reserved = RESERVED_PAYLOAD_KEYS[0]
        errors = validate_event_contract(_contract(**{reserved: "string"}), domains=None)

        assert any("保留键" in item for item in errors)

    def test_invalid_field_type(self) -> None:
        errors = validate_event_contract(_contract(user_id="uuid"), domains=None)

        assert any("字段类型非法" in item for item in errors)


class TestRegistryValidation(UnitCase):
    """注册表校验：契约逐条 + 订阅覆盖。"""

    def test_clean_registry_passes(self) -> None:
        registry = EventContractRegistry()
        registry.register(_contract())
        registry.register_subscription(_subscription())

        assert validate_event_registry(registry, domains=ConcurrentStableSet({"sys"})) == []

    def test_contract_errors_propagate(self) -> None:
        registry = EventContractRegistry()
        registry.register(_contract("sys.user.created", version="bad"))

        errors = validate_event_registry(registry, domains=None)

        assert any("契约版本非法" in item for item in errors)

    def test_subscription_without_contract(self) -> None:
        registry = EventContractRegistry()
        registry.register_subscription(_subscription(event_type="sys.user.unknown"))

        errors = validate_event_registry(registry, domains=None)

        assert any("订阅的事件未登记契约" in item for item in errors)

    def test_subscription_with_empty_majors(self) -> None:
        registry = EventContractRegistry()
        registry.register(_contract())
        registry.register_subscription(_subscription(majors=()))

        errors = validate_event_registry(registry, domains=None)

        assert any("支持主版本集合为空" in item for item in errors)

    def test_subscription_with_non_positive_major(self) -> None:
        registry = EventContractRegistry()
        registry.register(_contract())
        registry.register_subscription(_subscription(majors=(0,)))

        errors = validate_event_registry(registry, domains=None)

        assert any("支持主版本非法" in item for item in errors)

    def test_subscription_not_covering_current_major(self) -> None:
        registry = EventContractRegistry()
        registry.register(_contract(version="2.0.0"))
        registry.register_subscription(_subscription(majors=(1,)))

        errors = validate_event_registry(registry, domains=None)

        assert any("订阅未覆盖契约当前主版本 2" in item for item in errors)


class TestCompatibility(UnitCase):
    """主版本内演进与主版本升级的兼容判定。"""

    def test_identical_contract_is_compatible(self) -> None:
        assert check_event_compatibility(_contract(user_id="string"), _contract(user_id="string")) == []

    def test_event_type_mismatch(self) -> None:
        errors = check_event_compatibility(_contract(), _contract("sys.user.updated"))

        assert any("事件类型不一致" in item for item in errors)

    def test_invalid_version_pair(self) -> None:
        errors = check_event_compatibility(_contract(version="bad"), _contract())

        assert any("契约版本非法" in item for item in errors)

    def test_field_removed_without_major_bump(self) -> None:
        errors = check_event_compatibility(_contract(user_id="string"), _contract())

        assert any("字段只增不删" in item for item in errors)

    def test_field_removed_with_major_bump_is_allowed(self) -> None:
        errors = check_event_compatibility(
            _contract("sys.user.created", "1.0.0", user_id="string"), _contract("sys.user.created", "2.0.0")
        )

        assert errors == []

    def test_field_type_change_without_major_bump(self) -> None:
        errors = check_event_compatibility(_contract(user_id="string"), _contract(user_id="integer"))

        assert any("字段类型变更属破坏性" in item for item in errors)

    def test_field_required_change_without_major_bump(self) -> None:
        errors = check_event_compatibility(_contract(user_id="string"), _contract(user_id=("string", True)))

        assert any("字段必填性变更属破坏性" in item for item in errors)

    def test_new_required_field_without_major_bump(self) -> None:
        errors = check_event_compatibility(_contract(), _contract(age=("integer", True)))

        assert any("新增字段必须可选" in item for item in errors)

    def test_deprecated_cannot_roll_back(self) -> None:
        errors = check_event_compatibility(_contract(deprecated=True), _contract(deprecated=False))

        assert any("弃用标记不可回退" in item for item in errors)

    def test_version_cannot_roll_back(self) -> None:
        errors = check_event_compatibility(_contract(version="2.0.0"), _contract(version="1.9.0"))

        assert any("版本不得回退" in item for item in errors)

    def test_structural_change_requires_version_bump(self) -> None:
        errors = check_event_compatibility(_contract(user_id="string"), _contract(user_id="string", note="string"))

        assert any("结构变更必须升版本" in item for item in errors)

    def test_breaking_change_requires_major_bump(self) -> None:
        errors = check_event_compatibility(
            _contract("sys.user.created", "1.0.0", user_id="string"),
            _contract("sys.user.created", "1.1.0", user_id="integer"),
        )

        assert any("必须升主版本" in item for item in errors)

    def test_non_breaking_field_change_requires_minor_bump(self) -> None:
        errors = check_event_compatibility(
            _contract("sys.user.created", "1.1.0"),
            _contract("sys.user.created", "1.1.1", note="string"),
        )

        assert any("至少升次版本" in item for item in errors)

    def test_optional_field_added_with_minor_bump_is_allowed(self) -> None:
        errors = check_event_compatibility(
            _contract("sys.user.created", "1.1.0"),
            _contract("sys.user.created", "1.2.0", note="string"),
        )

        assert errors == []


class TestSubscriptionCoverage(UnitCase):
    """订阅覆盖：主版本升级必须已被消费方支持。"""

    def test_invalid_current_version(self) -> None:
        errors = check_subscription_coverage(None, _contract(version="bad"), ConcurrentStableList())

        assert any("契约版本非法" in item for item in errors)

    def test_no_major_upgrade_passes(self) -> None:
        errors = check_subscription_coverage(
            _contract(version="2.0.0"), _contract(version="2.1.0"), ConcurrentStableList([_subscription()])
        )

        assert errors == []

    def test_new_contract_without_coverage(self) -> None:
        errors = check_subscription_coverage(None, _contract(version="2.0.0"), ConcurrentStableList([_subscription()]))

        assert any("主版本升级未覆盖订阅" in item for item in errors)

    def test_upgrade_covered_by_consumer(self) -> None:
        errors = check_subscription_coverage(
            _contract(version="1.0.0"),
            _contract(version="2.0.0"),
            ConcurrentStableList([_subscription(majors=(1, 2))]),
        )

        assert errors == []


class TestSnapshot(UnitCase):
    """快照渲染、解析与快照 → 注册表兼容。"""

    def test_snapshot_payload_and_render(self) -> None:
        registry = EventContractRegistry()
        registry.register(_contract("sys.user.created", "1.1.0", user_id="string"))
        registry.register_subscription(_subscription())

        payload = event_snapshot_payload(registry)
        text = render_event_snapshot(registry)

        assert len(payload.get("contracts", [])) == 1
        assert text.endswith("\n")
        assert text == render_event_snapshot(registry)
        assert "sys.user.created" in text
        assert json.loads(text)["contracts"][0]["version"] == "1.1.0"

    def test_parse_roundtrip(self) -> None:
        registry = EventContractRegistry()
        registry.register(_contract("sys.user.created", "1.1.0", user_id="string"))
        registry.register_subscription(_subscription())

        contracts, subscriptions = parse_event_snapshot(json.loads(render_event_snapshot(registry)))

        assert list(contracts) == registry.contracts().to_list()
        assert list(subscriptions) == registry.subscriptions().to_list()

    def test_parse_rejects_non_object(self) -> None:
        with pytest.raises(EventContractError) as caught:
            parse_event_snapshot([])

        assert "结构非法" in str(caught.value)

    def test_parse_rejects_bad_entry(self) -> None:
        with pytest.raises(EventContractError) as caught:
            parse_event_snapshot({"contracts": [{"version": "1.0.0"}]})

        assert "解析失败" in str(caught.value)

    def test_snapshot_compatibility_detects_removed_type(self) -> None:
        registry = EventContractRegistry()
        registry.register(_contract("sys.user.updated"))

        errors = check_snapshot_compatibility(ConcurrentStableList([_contract("sys.user.created")]), registry)

        assert any("事件类型不得删除" in item for item in errors)

    def test_snapshot_compatibility_checks_fields(self) -> None:
        registry = EventContractRegistry()
        registry.register(_contract("sys.user.created", "1.0.0"))

        errors = check_snapshot_compatibility(
            ConcurrentStableList([_contract("sys.user.created", "1.0.0", user_id="string")]), registry
        )

        assert any("字段只增不删" in item for item in errors)

    def test_snapshot_compatibility_checks_subscription_coverage(self) -> None:
        registry = EventContractRegistry()
        registry.register(_contract("sys.user.created", "2.0.0"))
        registry.register_subscription(_subscription(majors=(1,)))

        errors = check_snapshot_compatibility(ConcurrentStableList([_contract("sys.user.created", "1.0.0")]), registry)

        assert any("主版本升级未覆盖订阅" in item for item in errors)


class TestRuntimeVersion(UnitCase):
    """运行期版本判定与消费方前置校验。"""

    def test_event_version_compatible(self) -> None:
        contract = _contract(version="2.0.0")

        assert event_version_compatible(contract, "2.9.9") is True
        assert event_version_compatible(contract, None) is False
        assert event_version_compatible(contract, "bad") is False

    def test_event_version_compatible_invalid_contract(self) -> None:
        assert event_version_compatible(_contract(version="bad"), "1.0.0") is False

    def test_require_version_compatible_passes(self) -> None:
        require_event_version_compatible(_subscription(majors=(1,)), EventEnvelope(event_type="sys.user.created"))

    def test_require_version_compatible_rejects(self) -> None:
        with pytest.raises(EventContractError) as caught:
            require_event_version_compatible(
                _subscription(majors=(1,)),
                EventEnvelope(event_type="sys.user.created", event_version="2.0.0"),
            )

        assert "不支持事件版本" in str(caught.value)


class TestFieldSpecSnapshotShape(UnitCase):
    """字段规格快照的键集合（契约对账依赖固定形态）。"""

    def test_snapshot_has_exactly_type_and_required(self) -> None:
        assert EventFieldSpec().to_snapshot().to_list() == [("type", "string"), ("required", False)]


class TestValidateEventPayload(UnitCase):
    """事件载荷契约校验（保留键 / 必填 / 未登记字段 / 类型规格，05_01）。"""

    def test_valid_payload_passes(self) -> None:
        contract = _contract(
            "wf.demo.created",
            name=("string", True),
            count=("integer", False),
            ratio=("number", False),
            flag=("boolean", False),
            occurred=("datetime", False),
            extra=("object", False),
            tags=("array", False),
        )
        payload = ConcurrentStableDict(
            {
                "name": "demo",
                "count": 1,
                "ratio": 1.5,
                "flag": True,
                "occurred": "2026-12-21T10:00:00Z",
                "extra": ConcurrentStableDict({"k": "v"}),
                "tags": ConcurrentStableList(["a"]),
            }
        )

        assert validate_event_payload(contract, payload) == []

    def test_required_missing_and_none(self) -> None:
        contract = _contract("wf.demo.created", name=("string", True))

        assert list(validate_event_payload(contract, ConcurrentStableDict())) == ["缺少必填字段：name"]
        assert list(validate_event_payload(contract, ConcurrentStableDict({"name": None}))) == ["缺少必填字段：name"]

    def test_reserved_and_unregistered_keys(self) -> None:
        contract = _contract("wf.demo.created", name=("string", True))
        payload = ConcurrentStableDict({"name": "demo", "event_id": "e1", "unknown": "x"})

        errors = validate_event_payload(contract, payload)

        assert list(errors) == ["载荷占用信封保留键：event_id", "未登记字段：unknown"]

    @pytest.mark.parametrize(
        ("field_type", "value", "expected"),
        [
            ("string", "ok", True),
            ("string", 1, False),
            ("integer", 2, True),
            ("integer", True, False),
            ("integer", "2", False),
            ("number", 2, True),
            ("number", 2.5, True),
            ("number", True, False),
            ("number", float("nan"), False),
            ("number", "2.5", False),
            ("boolean", False, True),
            ("boolean", "false", False),
            ("datetime", "2026-12-21T10:00:00", True),
            ("datetime", "2026-12-21T10:00:00Z", True),
            ("datetime", 123, False),
            ("datetime", "not-a-date", False),
            ("object", {"a": 1}, True),
            ("object", [1], False),
            ("array", [1, 2], True),
            ("array", "not-array", False),
            ("array", 1, False),
        ],
    )
    def test_field_type_matrix(self, field_type: str, value: object, expected: bool) -> None:
        contract = _contract("wf.demo.created", value=field_type)
        payload = ConcurrentStableDict({"value": value})

        assert (validate_event_payload(contract, payload) == []) is expected

    def test_unknown_field_type_spec(self) -> None:
        contract = _contract("wf.demo.created", value="any")
        payload = ConcurrentStableDict({"value": "x"})

        assert list(validate_event_payload(contract, payload)) == ["字段类型规格非法：value（any）"]


class TestMajorUpgradeAllowsBreakingChanges(UnitCase):
    """主版本严格升级：删字段 / 改类型 / 改必填 / 新增必填都合法。"""

    def test_breaking_field_changes_allowed_on_major_upgrade(self) -> None:
        previous = _contract("sys.user.created", "1.0.0", keep="string", mutate="string", tighten="string")
        current = _contract(
            "sys.user.created",
            "2.0.0",
            keep="string",
            mutate="integer",
            tighten=("string", True),
            added=("integer", True),
        )

        errors = check_event_compatibility(previous, current)

        assert errors == []

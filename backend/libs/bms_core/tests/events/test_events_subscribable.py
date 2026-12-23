"""事件契约可订阅元数据与对账（Kiwi 3631）：模型字段、快照解析、兼容判定、产品扩展、38 条对账与订阅校验。"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.exceptions import EventContractError, WebhookEventNotSubscribableError
from bms_core.events.contracts import (
    EventContract,
    EventContractRegistry,
    EventFieldSpec,
    check_event_compatibility,
    check_snapshot_compatibility,
    default_event_contract_registry,
    event_snapshot_payload,
    is_event_subscribable,
    parse_event_snapshot,
    render_event_snapshot,
    require_subscribable_events,
    subscribable_event_types,
    validate_event_registry,
    validate_subscribable_events,
)
from bms_core.events.platform_events import PLATFORM_EVENT_CONTRACTS, register_platform_event_contracts
from bms_core.events.product_events import register_product_event_contracts
from bms_core.testing.case import UnitCase
from ops.event_contracts import build_registry
from ops.event_contracts import check as event_check
from ops.event_contracts import export as event_export

pytestmark = pytest.mark.kiwi_id(3631)

REPO_ROOT = Path(__file__).resolve().parents[5]
"""仓库根（`bms/`）。"""

SUBSCRIBABLE_EVENTS: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(
    (
        "sys.user.created",
        "sys.user.updated",
        "sys.user.deleted",
        "sys.user.password_reset",
        "wf.process.deployed",
        "wf.instance.started",
        "wf.task.created",
        "wf.task.completed",
        "wf.instance.rejected",
        "wf.instance.finished",
        "wf.instance.withdrawn",
        "sys.notice.published",
        "tenant.created",
        "tenant.suspended",
        "tenant.activated",
        "tenant.deleted",
        "tenant.purged",
        "identity.user.jit_created",
    )
)
"""平台可订阅事件（18 条）。"""

NON_SUBSCRIBABLE_EVENTS: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(
    (
        "sys.dept.changed",
        "file.uploaded",
        "file.deleted",
        "file.upload.abandoned",
        "notification.requested",
        "notification.sent",
        "sys.form.updated",
        "sys.help.article.published",
        "sys.help.article.updated",
        "sys.help.article.deleted",
        "sys.task.completed",
        "sys.job.submitted",
        "sys.job.started",
        "sys.job.progress",
        "sys.job.completed",
        "sys.archive.completed",
        "sys.operation.logged",
        "sys.login.logged",
        "sys.data.changed",
        "open.call.logged",
    )
)
"""平台不可订阅事件（20 条）。"""


def _contract(
    event_type: str = "sys.user.created",
    *,
    subscribable: bool = False,
    version: str = "1.0.0",
    deprecated: bool = False,
) -> EventContract:
    """构造测试契约（默认带一个可选字段）。"""
    return EventContract(
        event_type=event_type,
        version=version,
        fields=ConcurrentStableFrozenDict({"name": EventFieldSpec(type="string")}),
        deprecated=deprecated,
        subscribable=subscribable,
    )


class TestSubscribableModel(UnitCase):
    """字段缺省、快照显式键、旧快照缺失与非法值。"""

    def test_default_is_not_subscribable(self) -> None:
        assert EventContract(event_type="sys.user.created").subscribable is False

    def test_snapshot_explicit_bool_and_roundtrip(self) -> None:
        contract = _contract("sys.user.created", subscribable=True)

        snapshot = contract.to_snapshot()

        assert snapshot.get("subscribable") is True
        assert EventContract.from_snapshot(snapshot) == contract
        assert _contract("sys.user.created").to_snapshot().get("subscribable") is False

    def test_old_snapshot_missing_key_defaults_false(self) -> None:
        restored = EventContract.from_snapshot(ConcurrentStableDict({"event_type": "sys.user.created"}))
        contracts, _ = parse_event_snapshot({"contracts": [{"event_type": "sys.user.created", "version": "1.0.0"}]})

        assert restored.subscribable is False
        assert contracts[0].subscribable is False

    @pytest.mark.parametrize("bad_value", ["true", 1, 0, None, [], {}])
    def test_snapshot_invalid_subscribable_raises(self, bad_value: object) -> None:
        entry = ConcurrentStableDict({"event_type": "sys.user.created", "subscribable": bad_value})

        with pytest.raises(EventContractError) as caught:
            EventContract.from_snapshot(entry)

        assert "subscribable" in str(caught.value)
        with pytest.raises(EventContractError):
            parse_event_snapshot({"contracts": [{"event_type": "sys.user.created", "subscribable": bad_value}]})

    def test_payload_and_render_explicit_key(self) -> None:
        registry = EventContractRegistry()
        registry.register(_contract("sys.user.created", subscribable=True))
        registry.register(_contract("file.uploaded", subscribable=False))

        payload = event_snapshot_payload(registry)
        rendered = json.loads(render_event_snapshot(registry))

        contracts = payload.get("contracts")
        assert isinstance(contracts, ConcurrentStableList)
        assert [entry.get("subscribable") for entry in contracts] == [False, True]
        assert [entry["subscribable"] for entry in rendered["contracts"]] == [False, True]
        assert render_event_snapshot(registry) == render_event_snapshot(registry)


class TestCompatibilityMetadata(UnitCase):
    """可订阅标记属元数据：不触发结构 / 破坏性版本规则。"""

    def test_toggle_same_version_is_compatible(self) -> None:
        previous = _contract("sys.user.created", subscribable=False)
        current = _contract("sys.user.created", subscribable=True)

        assert check_event_compatibility(previous, current) == []
        assert check_event_compatibility(current, previous) == []

    def test_old_snapshot_without_flag_compatible_with_true(self) -> None:
        old = EventContract.from_snapshot(
            ConcurrentStableDict(
                {
                    "event_type": "sys.user.created",
                    "fields": {"name": ConcurrentStableDict({"type": "string", "required": False})},
                }
            )
        )
        registry = EventContractRegistry()
        registry.register(_contract("sys.user.created", subscribable=True))

        assert check_snapshot_compatibility(ConcurrentStableList([old]), registry) == []

    def test_registry_validation_still_passes(self) -> None:
        registry = EventContractRegistry()
        registry.register(_contract("sys.user.created", subscribable=True))

        assert validate_event_registry(registry, domains=None) == []


class TestPlatformMarking(UnitCase):
    """38 条平台事件逐条显式标记与快照零漂移。"""

    def test_platform_count_and_explicit_marking(self) -> None:
        assert len(PLATFORM_EVENT_CONTRACTS) == 38
        true_events = ConcurrentStableList(c.event_type for c in PLATFORM_EVENT_CONTRACTS if c.subscribable)
        false_events = ConcurrentStableList(c.event_type for c in PLATFORM_EVENT_CONTRACTS if not c.subscribable)

        assert sorted(true_events) == sorted(SUBSCRIBABLE_EVENTS)
        assert sorted(false_events) == sorted(NON_SUBSCRIBABLE_EVENTS)
        assert len(true_events) == 18
        assert len(false_events) == 20
        by_type = {c.event_type: c for c in PLATFORM_EVENT_CONTRACTS}
        assert by_type["open.call.logged"].subscribable is False
        assert by_type["sys.dept.changed"].subscribable is False

    def test_snapshot_zero_drift_and_boolean_key(self) -> None:
        snapshot_file = REPO_ROOT / "deploy/events/contracts.json"
        text = snapshot_file.read_text(encoding="utf-8")
        data = json.loads(text)

        assert text == render_event_snapshot(build_registry())
        assert len(data["contracts"]) == 38
        for entry in data["contracts"]:
            assert isinstance(entry["subscribable"], bool)
        subscribable_keys = {entry["event_type"] for entry in data["contracts"] if entry["subscribable"]}
        assert subscribable_keys == set(SUBSCRIBABLE_EVENTS)
        assert event_check(REPO_ROOT) == 0


class TestProductExtension(UnitCase):
    """产品事件自持声明兼容：旧声明缺省不可订阅，新声明可显式订阅。"""

    def test_old_declaration_defaults_not_subscribable(self) -> None:
        registry = EventContractRegistry()
        old_contract = _contract("sys.product.old_created")

        register_product_event_contracts(ConcurrentStableList([old_contract]), registry=registry)

        assert registry.contract("sys.product.old_created") == old_contract
        assert is_event_subscribable("sys.product.old_created", registry=registry) is False

    def test_new_declaration_can_be_subscribable(self) -> None:
        registry = EventContractRegistry()
        new_contract = _contract("sys.product.new_created", subscribable=True)
        register_platform_event_contracts(registry)
        register_product_event_contracts(ConcurrentStableList([new_contract]), registry=registry)

        assert is_event_subscribable("sys.product.new_created", registry=registry) is True
        assert "sys.product.new_created" in subscribable_event_types(registry=registry)
        require_subscribable_events(ConcurrentStableList(("sys.product.new_created",)), registry=registry)

    def test_product_contracts_hook_and_snapshot_compat(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        module_name = f"tmp_product_events_{uuid.uuid4().hex}"
        module_file = tmp_path / f"{module_name}.py"
        module_file.write_text(
            "from bms_core.core.concurrent import ConcurrentStableList\n"
            "from bms_core.events.contracts import EventContract\n"
            "from bms_core.events.product_events import register_product_event_contracts as register\n"
            "def register_product_event_contracts(registry):\n"
            "    register(\n"
            "        ConcurrentStableList((\n"
            '            EventContract(event_type="sys.product.old_created"),\n'
            '            EventContract(event_type="sys.product.new_created", subscribable=True),\n'
            "        )),\n"
            "        registry=registry,\n"
            "    )\n",
            encoding="utf-8",
        )
        monkeypatch.syspath_prepend(str(tmp_path))
        import bms_core.events.contracts as contracts_module

        fresh = EventContractRegistry()
        monkeypatch.setattr(contracts_module, "_DEFAULT_REGISTRY", fresh)

        registry = build_registry(module_name)

        assert is_event_subscribable("sys.product.old_created", registry=registry) is False
        assert is_event_subscribable("sys.product.new_created", registry=registry) is True
        assert default_event_contract_registry() is fresh
        assert event_export(tmp_path, product_contracts=module_name) == 0
        assert event_check(tmp_path, product_contracts=module_name) == 0
        sys.modules.pop(module_name, None)


class TestSubscriptionValidation(UnitCase):
    """校验入口与 82104 错误口径。"""

    def _registry(self) -> EventContractRegistry:
        registry = EventContractRegistry()
        register_platform_event_contracts(registry)
        return registry

    def test_is_event_subscribable_three_states(self) -> None:
        registry = self._registry()

        assert is_event_subscribable("sys.user.created", registry=registry) is True
        assert is_event_subscribable("open.call.logged", registry=registry) is False
        assert is_event_subscribable("sys.unknown.created", registry=registry) is False

    def test_subscribable_event_types_sorted(self) -> None:
        registry = self._registry()

        assert subscribable_event_types(registry=registry).to_list() == sorted(SUBSCRIBABLE_EVENTS)

    def test_validate_subscribable_events_details_in_order(self) -> None:
        registry = self._registry()

        assert validate_subscribable_events(ConcurrentStableList(), registry=registry) == []
        assert validate_subscribable_events(ConcurrentStableList(SUBSCRIBABLE_EVENTS), registry=registry) == []
        errors = validate_subscribable_events(
            ConcurrentStableList(("sys.user.created", "open.call.logged", "sys.unknown.created", "open.call.logged")),
            registry=registry,
        )
        assert errors.to_list() == [
            "事件不可订阅：open.call.logged",
            "未登记事件类型：sys.unknown.created",
            "事件不可订阅：open.call.logged",
        ]

    def test_require_subscribable_events_passes(self) -> None:
        registry = self._registry()

        assert require_subscribable_events(ConcurrentStableList(SUBSCRIBABLE_EVENTS), registry=registry) is None

    def test_require_subscribable_events_raises_82104(self) -> None:
        registry = self._registry()

        with pytest.raises(WebhookEventNotSubscribableError) as caught:
            require_subscribable_events(
                ConcurrentStableList(("sys.user.created", "open.call.logged", "sys.unknown.created")),
                registry=registry,
            )

        error = caught.value
        assert error.code == 82104
        assert error.http_status == 400
        assert error.data == {"events": ["事件不可订阅：open.call.logged", "未登记事件类型：sys.unknown.created"]}
        assert "存在不可订阅事件" in str(error)


class TestDocumentationConsistency(UnitCase):
    """架构 09 §5、概要 21 §5.3 与后端开发规范口径一致。"""

    def _architecture_section(self) -> str:
        text = (REPO_ROOT / "bms文档/设计/架构设计/09_架构设计_接口与集成.md").read_text(encoding="utf-8")
        start = text.index("## 5. 事件模型清单")
        end = text.index("## 6. 开放接口管理模块")
        return text[start:end]

    def test_architecture_table_matches_38_contracts(self) -> None:
        section = self._architecture_section()
        rows: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        for line in section.splitlines():
            if not line.startswith("| ") or line.startswith("| ---") or line.startswith("| 事件 |"):
                continue
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            if len(cells) == 4:
                rows[cells[0]] = cells[3]

        by_type = {c.event_type: c for c in PLATFORM_EVENT_CONTRACTS}
        assert set(rows.keys()) == set(by_type.keys())
        for event_type, contract in by_type.items():
            cell = rows[event_type]
            expected_prefix = "是" if contract.subscribable else "否"
            assert cell.startswith(expected_prefix), event_type
        assert "mdm.dept.changed" not in section
        assert "mdm.post.changed" not in section
        assert "产品仓自持" in section
        assert "38" in section

    def test_summary_and_norm_reference_metadata(self) -> None:
        summary = (REPO_ROOT / "bms文档/设计/概要设计/21_概要设计_Webhook管理.md").read_text(encoding="utf-8")
        start = summary.index("### 5.3 发布事件")
        end = summary.index("## 6. 权限与配置")
        section = summary[start:end]
        norm = (REPO_ROOT / "bms文档/规范/后端开发规范.md").read_text(encoding="utf-8")

        assert "subscribable" in section
        assert "deploy/events/contracts.json" in section
        assert "82104" in section
        assert "purchase." not in section
        assert "payment." not in section
        assert "架构设计" in section
        assert "subscribable" in norm
        assert "require_subscribable_events" in norm
        assert "82104" in norm

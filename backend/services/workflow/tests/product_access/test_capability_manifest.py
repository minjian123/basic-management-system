"""工作流能力声明与内部能力授权（Kiwi 3605，05_03）。

覆盖：
- `deploy/registry/workflow.toml` 结构可解析并通过既有清单校验（业务域 / 五条能力 / 访问面契约定位 /
  契约版本 / 前端命名空间 / 默认消费方）；
- 五条能力名常量与工作流作为消费方的使用声明不回归；
- 能力分配鉴权：已授权产品服务身份（biz 且携带 workflow 域声明）放行；未授权消费方、未声明业务域、
  网关代发票据拒绝 30001；无凭证与用户令牌拒绝 20001。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.registry.products import inspect_product_manifests, load_product_manifest
from bms_workflow.capabilities import (
    CAPABILITY_WORKFLOW_EVENT_TRIGGER,
    CAPABILITY_WORKFLOW_INSTANCE_QUERY,
    CAPABILITY_WORKFLOW_INSTANCE_START,
    CAPABILITY_WORKFLOW_TEMPLATE_IMPORT,
    CAPABILITY_WORKFLOW_TODO_COUNT,
    WORKFLOW_CAPABILITY_USAGES,
)
from tests_support.service_cases import ServiceUnitCase, WorkflowCase
from tests_support.service_token import service_http

pytestmark = pytest.mark.kiwi_id(3605)

_BACKEND_ROOT = Path(__file__).resolve().parents[4]
_MANIFEST_PATH = _BACKEND_ROOT.parent / "deploy" / "registry" / "workflow.toml"
_CONTRACT_PATH = _BACKEND_ROOT.parent / "deploy" / "contracts" / "workflow.json"
_INTERNAL_INSTANCES = "/api/v1/wf/internal/instances"


def _assert_collaboration(records: Any, name: str, kind: str, path: str, consumer: str) -> None:
    """断言单条能力声明的全部要素。

    Args:
        records: 按能力名索引的声明映射。
        name: 能力名。
        kind: 访问面类别（read / write）。
        path: 访问面路径。
        consumer: 默认消费方。
    """
    record = records.get(name)
    assert record is not None, f"缺少能力声明：{name}"
    assert record.domain == "workflow"
    assert record.kind == kind
    assert record.path == path
    assert record.frontend_prefix == "workflow"
    assert record.contract_version == "0.1.0"
    assert list(record.default_consumers) == [consumer]


class TestWorkflowManifest(ServiceUnitCase):
    """工作流自持能力声明解析、清单校验与契约定位。"""

    async def test_manifest_declares_capabilities(self) -> None:
        """五条能力要素、默认消费方、契约定位与既有清单校验全部符合口径。"""
        manifest = load_product_manifest(_MANIFEST_PATH)
        assert manifest.product_key == "workflow"
        assert [entry.domain_key for entry in manifest.domains] == ["workflow"]
        assert [entry.service_key for entry in manifest.domains] == ["workflow"]
        assert list(manifest.domains[0].public_api) == ["bms_workflow.domains.workflow.public"]

        records = ConcurrentStableDict({record.name: record for record in manifest.collaborations})
        expected_names = [
            CAPABILITY_WORKFLOW_INSTANCE_START,
            CAPABILITY_WORKFLOW_INSTANCE_QUERY,
            CAPABILITY_WORKFLOW_TEMPLATE_IMPORT,
            CAPABILITY_WORKFLOW_EVENT_TRIGGER,
            CAPABILITY_WORKFLOW_TODO_COUNT,
        ]
        assert sorted(records) == sorted(expected_names)
        _assert_collaboration(
            records,
            CAPABILITY_WORKFLOW_INSTANCE_START,
            "write",
            "/api/v1/wf/internal/instances",
            "biz",
        )
        _assert_collaboration(
            records,
            CAPABILITY_WORKFLOW_INSTANCE_QUERY,
            "read",
            "/api/v1/wf/internal/instances",
            "biz",
        )
        _assert_collaboration(
            records,
            CAPABILITY_WORKFLOW_TEMPLATE_IMPORT,
            "write",
            "/api/v1/wf/internal/process-templates/import",
            "biz",
        )
        _assert_collaboration(
            records,
            CAPABILITY_WORKFLOW_EVENT_TRIGGER,
            "write",
            "/api/v1/wf/internal/events/trigger",
            "biz",
        )
        _assert_collaboration(
            records,
            CAPABILITY_WORKFLOW_TODO_COUNT,
            "read",
            "/api/v1/wf/internal/todo-count",
            "platform",
        )

        contract = cast("dict[str, Any]", json.loads(_CONTRACT_PATH.read_text(encoding="utf-8")))
        contract_paths = cast("dict[str, Any]", contract["paths"])
        for record in manifest.collaborations:
            assert record.path in contract_paths, f"访问面不在契约：{record.path}"

        inspection = inspect_product_manifests(ConcurrentStableList((_MANIFEST_PATH,)))
        assert list(inspection.errors) == []
        assert len(inspection.manifests) == 1
        assert len(inspection.manifests[0].collaborations) == 5

    async def test_consumer_usages_remain_intact(self) -> None:
        """工作流作为消费方的三条使用声明保持代码声明不变。"""
        assert [usage.name for usage in WORKFLOW_CAPABILITY_USAGES] == [
            "mdm.mdm.approver-resolve",
            "platform.user.query",
            "platform.platform_config.snapshot",
        ]
        assert [usage.degrade for usage in WORKFLOW_CAPABILITY_USAGES] == ["none", "none", "empty"]
        assert WORKFLOW_CAPABILITY_USAGES[2].reason


class TestCapabilityAuthorization(WorkflowCase):
    """真实系统宿主：能力分配与业务域声明两道判定（以内部反查读取面为探针）。"""

    async def test_only_authorized_consumer_with_domain_passes(self) -> None:
        """已授权消费方 + workflow 域声明放行；未授权 / 未声明域 / 网关 / 用户 / 无凭证拒绝。"""
        params = {"business_type": self.slug("cap_type"), "business_id": self.slug("cap_doc")}

        async with service_http("workflow", "biz", domains=("workflow",)) as client:
            allowed = await client.get(_INTERNAL_INSTANCES, params=params)
        self.assert_no_error(allowed)
        assert allowed.json()["data"]["total"] == 0  # premise: own-data 查询业务键由本用例命名空间派生

        async with service_http("workflow", "identity", domains=("workflow",)) as client:
            denied_consumer = await client.get(_INTERNAL_INSTANCES, params=params)
        assert denied_consumer.status_code == 403
        assert denied_consumer.json()["code"] == 30001

        async with service_http("workflow", "biz") as client:
            no_domain = await client.get(_INTERNAL_INSTANCES, params=params)
        assert no_domain.status_code == 403
        assert no_domain.json()["code"] == 30001

        async with service_http("workflow", "biz", domains=("user",)) as client:
            wrong_domain = await client.get(_INTERNAL_INSTANCES, params=params)
        assert wrong_domain.status_code == 403
        assert wrong_domain.json()["code"] == 30001

        async with service_http("workflow", "gateway", domains=("workflow",)) as client:
            gateway = await client.get(_INTERNAL_INSTANCES, params=params)
        assert gateway.status_code == 403
        assert gateway.json()["code"] == 30001

        async with service_http("workflow", "", domains=("workflow",)) as client:
            empty = await client.get(_INTERNAL_INSTANCES, params=params)
        assert empty.status_code == 401
        assert empty.json()["code"] == 20001

        no_token = await self.http.get(_INTERNAL_INSTANCES, params=params, headers={"Authorization": ""})
        assert no_token.status_code == 401
        user_token = await self.http.get(_INTERNAL_INSTANCES, params=params)
        assert user_token.status_code == 401

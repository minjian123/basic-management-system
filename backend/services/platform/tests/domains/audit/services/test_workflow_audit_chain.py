"""审计链写入与校验（05_02；Kiwi 3596）。

以 workflow 形状审计事件验证平台既有审计链路：`sys.operation.logged`（`module=wf`、权限码动作）
与 `sys.data.changed`（`table=wf_process`、`domain_key=workflow`）经 `AuditLogWriter` 写入分片、
重复幂等跳过；`AuditChainVerifier`（操作日志）、`DataChangeChainService` 与
`GET /api/v1/audit/chain/verify` 校验链路完整；操作日志 / 数据变更审计可经既有查询端点查到。
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from bms_core.audit.sha256 import Sha256HashChain
from bms_core.audit.verifier import AuditChainVerifier
from bms_core.core.concurrent import ConcurrentStableList
from bms_platform.domains.audit.services.data_change import DataChangeChainService
from bms_platform.domains.log.services.writer import AuditLogWriter
from tests_support.cases import PlatformSessionCase
from tests_support.log import current_month, data_audit_event, operation_event, utc_now

pytestmark = pytest.mark.kiwi_id(3596)

_AUDIT_LOG_API = "/api/v1/operation-logs"
_DATA_CHANGE_API = "/api/v1/audit/data-changes"
_CHAIN_API = "/api/v1/audit/chain/verify"


class TestWorkflowAuditChain(PlatformSessionCase):
    """workflow 形状审计事件入链、去重、可查询且链校验通过。"""

    async def test_workflow_shaped_audit_events_enter_chain_and_verify(self) -> None:
        """操作日志 + 数据变更入链幂等，查询可见，操作 / 数据变更链校验均通过。"""
        occurred = utc_now() - timedelta(minutes=1)
        window_start = (utc_now() - timedelta(hours=1)).isoformat()
        window_end = (utc_now() + timedelta(minutes=1)).isoformat()
        operation = operation_event(
            event_id=self.slug("op_wf"),
            tenant_id=self.user_id(),
            module="wf",
            action="wf:define",
            method="POST",
            path="/wf/processes",
            status=200,
            user_id=self.user_id(),
            username=self.slug("actor"),
            occurred_at=occurred,
            params='{"definition_key":"demo"}',
        )
        changed = data_audit_event(
            event_id=self.slug("data_wf"),
            tenant_id=self.user_id(),
            table="wf_process",
            field=self.slug("field"),
            model_id=self.user_id(),
            old_value="draft",
            new_value="published",
            operator_id=self.user_id(),
            domain_key="workflow",
            occurred_at=occurred,
        )
        writer = AuditLogWriter(self.session, Sha256HashChain())
        assert await writer.write(operation) is True
        assert await writer.write(operation) is False
        assert await writer.write(changed) is True
        assert await writer.write(changed) is False
        await self.session.commit()

        audit_service = DataChangeChainService(self.session, Sha256HashChain())
        data_outcome = await audit_service.verify(ConcurrentStableList((current_month(),)))
        assert data_outcome.valid is True
        assert list(data_outcome.checked_months) == [current_month()]
        assert data_outcome.checked_records >= 1
        assert data_outcome.broken_month is None
        assert data_outcome.broken_index is None

        op_outcome = await AuditChainVerifier(self.session, Sha256HashChain()).verify(
            "operation", ConcurrentStableList((current_month(),))
        )
        assert op_outcome.valid is True
        assert op_outcome.checked_records >= 1
        assert op_outcome.broken_month is None

        chain_response = await self.http.get(_CHAIN_API, params={"months": current_month()})
        assert chain_response.json()["code"] == 0
        assert chain_response.json()["data"]["valid"] is True

        operation_response = await self.http.get(
            _AUDIT_LOG_API,
            params={
                "module": "wf",
                "action": "wf:define",
                "user_id": self.user_id(),
                "occurred_from": window_start,
                "occurred_to": window_end,
                "size": 20,
            },
        )
        operation_body = operation_response.json()
        assert operation_body["code"] == 0
        assert operation_body["data"]["total"] >= 1
        assert any(row["event_id"] == self.slug("op_wf") for row in operation_body["data"]["list"])

        changed_response = await self.http.get(
            _DATA_CHANGE_API,
            params={
                "table_name": "wf_process",
                "field": self.slug("field"),
                "operator_id": self.user_id(),
                "occurred_from": window_start,
                "occurred_to": window_end,
                "size": 20,
            },
        )
        changed_body = changed_response.json()
        assert changed_body["code"] == 0
        assert changed_body["data"]["total"] >= 1
        assert changed_body["data"]["list"][0]["event_id"] == self.slug("data_wf")

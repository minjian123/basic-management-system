"""网络回调订阅管理面接口与校验安全测试（阶段十 04_01；Kiwi 用例 3632）。

覆盖（系统宿主真实 HTTP + 共享租户库）：
- 七类操作：创建（一次性明文密钥 / 事件去重保序）、列表（状态 / 事件筛选、无密钥字段）、更新（PUT 全量四项 /
  重新启用清零 `fail_count`）、删除（软删、子端点统一 `82101`）、重置密钥（新明文 / 新密文、旧密钥失效）、
  推送记录查询（状态 / 事件筛选、载荷原文 / 时间字段、父订阅不存在 `82101`）、手动重试（`failed` 且订阅启用才
  可重置为待重试；重复 / 错误状态 `82107`、跨订阅 / 不存在 `82106`、停用订阅 `82102`）；
- 参数校验：事件不可订阅 / 未知 `82104`、非法回调地址 `82103`、请求字段非法 `10001`、查询参数非法 `10001`；
- 路由权限依赖（`require_auth` + `open:view` / `open:manage`）、字段级审计掩码（`secret` → `***`）与敏感值零泄露；
- 契约快照 / 基线 / 前端类型与文档回写一致性。
"""

# pyright: reportPrivateUsage=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
# pyright: reportUnknownMemberType=false, reportAttributeAccessIssue=false
from __future__ import annotations

import inspect
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from sqlalchemy import select

from bms_core.api.base import require_auth
from bms_core.audit.events import DATA_CHANGED_EVENT
from bms_core.audit.field_capture import reset_capture_state
from bms_core.core.exceptions import AuthError
from bms_core.models.outbox import SysOutbox
from bms_open.api.router import api_router
from bms_open.domains.open.api import webhooks as webhooks_api
from bms_open.domains.open.api.open_gateway import open_api_router
from bms_open.domains.open.api.webhooks import router as webhooks_router
from bms_open.domains.open.models.webhook import SysWebhook, SysWebhookLog
from bms_open.main import ApplicationFactory
from tests_support.service_cases import OpenSessionCase

pytestmark = pytest.mark.kiwi_id(3632)

_BASE = "/api/v1/webhooks"
_BACKEND_ROOT = Path(__file__).resolve().parents[6]
_REPO_ROOT = _BACKEND_ROOT.parent
_CONTRACT_PATH = _REPO_ROOT / "deploy" / "contracts" / "open.json"
_BASELINE_PATH = _REPO_ROOT / "deploy" / "contracts" / "baseline" / "open.json"
_OPEN_TS_PATH = _REPO_ROOT / "frontend" / "packages" / "api_types" / "src" / "open.ts"
_OVERVIEW_DOC = _REPO_ROOT / "bms文档" / "设计" / "概要设计" / "21_概要设计_Webhook管理.md"
_WEBHOOK_TABLE_DOC = _REPO_ROOT / "bms文档" / "设计" / "数据库设计" / "数据表设计" / "sys_webhook.md"

_EVENT_A = "wf.task.completed"
_EVENT_B = "sys.user.updated"


def _utc_now() -> datetime:
    """当前 UTC naive 时间。"""
    return datetime.now(UTC).replace(tzinfo=None)


class _Case(OpenSessionCase):
    """本文件共用：请求构造、造数与数据读取助手。"""

    def payload(self, **overrides: Any) -> Any:
        """构造合法创建 / 更新请求体。"""
        values: Any = {
            "name": self.slug("hook"),
            "url": f"https://cb.example.test/{self.ns.prefix}/hook",
            "events": [_EVENT_A, _EVENT_B],
        }
        values.update(overrides)
        return values

    async def create_subscription(self, *, suffix: str = "sub", **overrides: Any) -> Any:
        """经管理面创建订阅并返回 `data`。"""
        payload = self.payload(**overrides)
        payload["name"] = self.slug(suffix)
        response = await self.http.post(_BASE, json=payload)
        self.assert_no_error(response)
        return response.json()["data"]

    async def load_row(self, webhook_id: str) -> SysWebhook:
        """按主键读订阅行（绕过身份映射缓存读取库内最新值）。"""
        row = (
            await self.session.execute(
                select(SysWebhook).where(SysWebhook.id == int(webhook_id)).execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        assert row is not None
        return row

    async def set_row(self, webhook_id: str, **values: object) -> None:
        """直接改库内订阅行字段并提交。"""
        await self.session.rollback()
        row = await self.session.get(SysWebhook, int(webhook_id))
        assert row is not None
        for key, value in values.items():
            setattr(row, key, value)
        await self.session.commit()

    async def add_log(self, webhook_id: str, **overrides: object) -> SysWebhookLog:
        """直接落一条推送记录并提交（返回行）。"""
        now = _utc_now()
        values: Any = {
            "webhook_id": int(webhook_id),
            "event_id": f"evt-{uuid4().hex[:16]}",
            "event": _EVENT_A,
            "payload": '{"order_id":"o-1","amount":12}',
            "url": "https://cb.example.test/hook",
            "status": "failed",
            "retry_count": 2,
            "next_retry_at": now - timedelta(seconds=10),
            "error_msg": "upstream timeout",
            "occurred_at": now,
        }
        values.update(overrides)
        row = SysWebhookLog(**values)
        self.session.add(row)
        await self.session.commit()
        return row


class TestCrudLifecycle(_Case):
    """创建 → 列表 → 更新 → 重置密钥 → 日志 → 删除全链路。"""

    async def test_create_read_update_reset_delete_lifecycle(self) -> None:
        """七类操作主路径与密钥不回显 / 软删后子端点 82101。"""
        created = await self.create_subscription(
            suffix="crud",
            events=[_EVENT_A, _EVENT_B, _EVENT_A],
        )

        webhook_id = created["id"]
        secret = created["secret"]
        assert isinstance(webhook_id, str) and webhook_id.isdigit()
        assert secret.startswith("whsec_")
        assert created["events"] == [_EVENT_A, _EVENT_B]
        assert (created["status"], created["fail_count"]) == ("enabled", 0)
        assert created["created_at"] and created["updated_at"]

        row = await self.load_row(webhook_id)
        old_cipher = row.secret
        assert old_cipher.startswith("enc:v1:")
        assert old_cipher != secret
        assert secret not in old_cipher

        listed = await self.http.get(_BASE, params={"event": _EVENT_A, "status": "enabled", "size": 200})
        self.assert_no_error(listed)
        page = listed.json()["data"]
        assert webhook_id in {item["id"] for item in page["list"]}
        item = next(entry for entry in page["list"] if entry["id"] == webhook_id)
        assert "secret" not in item
        assert item["events"] == [_EVENT_A, _EVENT_B]

        updated_url = f"https://cb.example.test/{self.ns.prefix}/updated"
        updated = await self.http.put(
            f"{_BASE}/{webhook_id}",
            json={
                "name": self.slug("crud-renamed"),
                "url": updated_url,
                "events": [_EVENT_B, _EVENT_B],
                "status": "disabled",
            },
        )
        self.assert_no_error(updated)
        updated_data = updated.json()["data"]
        assert "secret" not in updated_data
        assert (updated_data["url"], updated_data["events"], updated_data["status"]) == (
            updated_url,
            [_EVENT_B],
            "disabled",
        )

        await self.set_row(webhook_id, fail_count=6)
        still_disabled = await self.http.put(
            f"{_BASE}/{webhook_id}",
            json={
                "name": self.slug("crud-still-disabled"),
                "url": updated_url,
                "events": [_EVENT_B],
                "status": "disabled",
            },
        )
        self.assert_no_error(still_disabled)
        assert still_disabled.json()["data"]["fail_count"] == 6

        reenabled = await self.http.put(
            f"{_BASE}/{webhook_id}",
            json={
                "name": self.slug("crud-enabled"),
                "url": updated_url,
                "events": [_EVENT_B],
                "status": "enabled",
            },
        )
        self.assert_no_error(reenabled)
        assert reenabled.json()["data"]["fail_count"] == 0

        reset = await self.http.post(f"{_BASE}/{webhook_id}/reset-secret")
        self.assert_no_error(reset)
        reset_data = reset.json()["data"]
        assert reset_data["id"] == webhook_id
        assert reset_data["secret"].startswith("whsec_")
        assert reset_data["secret"] != secret
        reset_row = await self.load_row(webhook_id)
        assert reset_row.secret.startswith("enc:v1:")
        assert reset_data["secret"] not in reset_row.secret
        assert reset_row.secret != old_cipher

        log = await self.add_log(webhook_id, event=_EVENT_B, status="failed")
        log_id = str(log.id)
        logs_response = await self.http.get(f"{_BASE}/{webhook_id}/logs", params={"status": "failed"})
        self.assert_no_error(logs_response)
        logs_data = logs_response.json()["data"]
        assert log_id in {entry["id"] for entry in logs_data["list"]}
        log_item = next(entry for entry in logs_data["list"] if entry["id"] == log_id)
        assert log_item["payload"] == '{"order_id":"o-1","amount":12}'
        assert "secret" not in log_item

        deleted = await self.http.delete(f"{_BASE}/{webhook_id}")
        self.assert_no_error(deleted)
        assert deleted.json()["data"] == {"id": webhook_id, "deleted": True}

        missing_list = await self.http.get(_BASE, params={"event": _EVENT_B, "size": 200})
        self.assert_no_error(missing_list)
        assert webhook_id not in {item["id"] for item in missing_list.json()["data"]["list"]}
        for method, path, body in (
            ("PUT", f"{_BASE}/{webhook_id}", {**self.payload(), "status": "enabled"}),
            ("DELETE", f"{_BASE}/{webhook_id}", None),
            ("POST", f"{_BASE}/{webhook_id}/reset-secret", None),
            ("GET", f"{_BASE}/{webhook_id}/logs", None),
            ("POST", f"{_BASE}/{webhook_id}/logs/{log_id}/retry", None),
        ):
            response = await self.http.request(method, path, json=body)
            self.assert_error(response, code=82101, status=404)

    async def test_not_found_and_reset_conflict_not_affected(self) -> None:
        """不存在订阅的更新 / 删除 / 重置 / 日志 / 重试均 `82101/404`。"""
        missing_id = "999999999999999"
        for method, path, body in (
            ("PUT", f"{_BASE}/{missing_id}", {**self.payload(), "status": "enabled"}),
            ("DELETE", f"{_BASE}/{missing_id}", None),
            ("POST", f"{_BASE}/{missing_id}/reset-secret", None),
            ("GET", f"{_BASE}/{missing_id}/logs", None),
            ("POST", f"{_BASE}/{missing_id}/logs/1/retry", None),
        ):
            response = await self.http.request(method, path, json=body)
            self.assert_error(response, code=82101, status=404)


class TestValidationAndSecurity(_Case):
    """事件可订阅 / 回调地址 / 请求与查询参数校验，以及审计脱敏。"""

    async def test_event_subscribable_validation(self) -> None:
        """不可订阅 / 未知事件统一 `82104/400`，`data.events` 为违规明细（去重保序）。"""
        response = await self.http.post(
            _BASE,
            json=self.payload(events=[_EVENT_A, "open.call.logged", "unknown.event", "open.call.logged"]),
        )
        self.assert_error(response, code=82104, status=400)
        assert response.json()["data"] == {
            "events": ["事件不可订阅：open.call.logged", "未登记事件类型：unknown.event"]
        }

        valid = await self.create_subscription(suffix="event-ok", events=[_EVENT_A, _EVENT_A, _EVENT_B])
        bad_update = await self.http.put(
            f"{_BASE}/{valid['id']}",
            json=self.payload(events=["sys.dept.changed"], status="enabled"),
        )
        self.assert_error(bad_update, code=82104, status=400)

    async def test_callback_url_policy_rejections(self) -> None:
        """协议 / 内嵌凭据 / 本机 / 回环 / 内网 / 非法端口地址统一 `82103/400`。"""
        bad_urls = (
            "ftp://cb.example.test/hook",
            "https://user:pass@cb.example.test/hook",
            "http://localhost:8080/hook",
            "http://127.0.0.1:8080/hook",
            "http://10.0.0.5/hook",
            "https://cb.example.test:99999/hook",
        )
        for url in bad_urls:
            response = await self.http.post(_BASE, json=self.payload(url=url))
            self.assert_error(response, code=82103, status=400)

        valid = await self.create_subscription(suffix="url-ok")
        bad_update = await self.http.put(
            f"{_BASE}/{valid['id']}",
            json=self.payload(url="file:///etc/passwd", status="enabled"),
        )
        self.assert_error(bad_update, code=82103, status=400)

    async def test_request_and_query_param_validation(self) -> None:
        """请求字段 / 查询参数非法统一 `10001`（平台统一参数错误响应）。"""
        invalid_payloads: Any = (
            {"url": "https://cb.example.test/h", "events": [_EVENT_A]},
            self.payload(events=[]),
            self.payload(events=[_EVENT_A] * 201),
            self.payload(url=""),
            self.payload(name="x" * 129),
        )
        for payload in invalid_payloads:
            response = await self.http.post(_BASE, json=payload)
            self.assert_error(response, code=10001)

        created = await self.create_subscription(suffix="query")
        webhook_id = created["id"]
        bad_queries: Any = (
            (f"{_BASE}", {"status": "paused"}),
            (f"{_BASE}", {"page": 0}),
            (f"{_BASE}/{webhook_id}/logs", {"status": "unknown"}),
            (f"{_BASE}/{webhook_id}/logs", {"event": "x" * 129}),
        )
        for path, params in bad_queries:
            response = await self.http.get(path, params=params)
            self.assert_error(response, code=10001)

        bad_update = await self.http.put(
            f"{_BASE}/{webhook_id}",
            json=self.payload(status="paused"),
        )
        self.assert_error(bad_update, code=10001)

    async def test_field_audit_masks_secret_and_no_plaintext_leak(self) -> None:
        """字段级审计事件 `secret` 掩码为 `***`；响应与审计事件不出现明文 / 密文密钥。"""
        reset_capture_state()
        started = _utc_now() - timedelta(seconds=2)
        created = await self.create_subscription(suffix="audit")
        webhook_id = created["id"]
        secret = created["secret"]
        reset = await self.http.post(f"{_BASE}/{webhook_id}/reset-secret")
        self.assert_no_error(reset)
        new_secret = reset.json()["data"]["secret"]

        await self.session.rollback()
        rows = (
            (
                await self.session.execute(
                    select(SysOutbox)
                    .where(
                        SysOutbox.event_type == DATA_CHANGED_EVENT,
                        SysOutbox.tenant_id == 1001,
                        SysOutbox.occurred_at >= started,
                    )
                    .order_by(SysOutbox.id.desc())
                    .limit(200)
                )
            )
            .scalars()
            .all()
        )
        payloads = [dict(row.payload) for row in rows]
        await self.session.rollback()
        matched = [payload for payload in payloads if payload.get("table") == "sys_webhook"]
        assert any(
            payload.get("field") == "name" and payload.get("new_value") == created["name"] for payload in matched
        ), "未捕获本次创建订阅的字段级审计事件"
        secret_events = [payload for payload in matched if payload.get("field") == "secret"]
        assert secret_events, "未捕获 sys_webhook.secret 字段级审计事件"
        assert all(
            payload.get("new_value") == "***" and payload.get("old_value") in (None, "***") for payload in secret_events
        )
        assert any(payload.get("old_value") == "***" for payload in secret_events)
        serialized = json.dumps(matched, ensure_ascii=False, default=str)
        assert secret not in serialized
        assert new_secret not in serialized
        assert "enc:v1:" not in serialized

        listed = await self.http.get(_BASE, params={"event": _EVENT_A, "size": 200})
        self.assert_no_error(listed)
        assert secret not in listed.text
        assert "enc:v1:" not in listed.text


class TestLogsAndManualRetry(_Case):
    """推送记录查询与手动重试状态机（HTTP）。"""

    async def test_logs_query_filters_sort_and_payload(self) -> None:
        """推送记录查询：默认时间倒序、状态 / 事件筛选、载荷原文与字段完整、非法 / 不存在分支。"""
        created = await self.create_subscription(suffix="logs")
        webhook_id = created["id"]
        base_time = _utc_now()
        old = await self.add_log(
            webhook_id,
            event=_EVENT_B,
            status="success",
            retry_count=0,
            next_retry_at=None,
            error_msg=None,
            occurred_at=base_time - timedelta(minutes=3),
        )
        middle = await self.add_log(
            webhook_id,
            event=_EVENT_A,
            status="pending",
            retry_count=1,
            occurred_at=base_time - timedelta(minutes=2),
        )
        fresh = await self.add_log(
            webhook_id,
            event=_EVENT_A,
            status="failed",
            retry_count=2,
            occurred_at=base_time,
        )
        old_id, middle_id, fresh_id = str(old.id), str(middle.id), str(fresh.id)

        all_resp = await self.http.get(f"{_BASE}/{webhook_id}/logs")
        self.assert_no_error(all_resp)
        all_data = all_resp.json()["data"]
        assert all_data["total"] == 3
        assert [item["id"] for item in all_data["list"]] == [fresh_id, middle_id, old_id]
        fresh_item = all_data["list"][0]
        assert set(fresh_item) == {
            "id",
            "webhook_id",
            "event_id",
            "event",
            "payload",
            "url",
            "status",
            "retry_count",
            "next_retry_at",
            "error_msg",
            "occurred_at",
            "created_at",
        }
        assert fresh_item["payload"] == '{"order_id":"o-1","amount":12}'
        assert fresh_item["error_msg"] == "upstream timeout"
        assert fresh_item["status"] == "failed"

        failed = await self.http.get(f"{_BASE}/{webhook_id}/logs", params={"status": "failed"})
        self.assert_no_error(failed)
        assert [item["id"] for item in failed.json()["data"]["list"]] == [fresh_id]

        event_filtered = await self.http.get(f"{_BASE}/{webhook_id}/logs", params={"event": _EVENT_B})
        self.assert_no_error(event_filtered)
        assert [item["id"] for item in event_filtered.json()["data"]["list"]] == [old_id]

        paged = await self.http.get(
            f"{_BASE}/{webhook_id}/logs",
            params={"order_by": "occurred_at", "order": ["asc"], "page": 1, "size": 2},
        )
        self.assert_no_error(paged)
        assert (paged.json()["data"]["total"], [item["id"] for item in paged.json()["data"]["list"]]) == (
            3,
            [old_id, middle_id],
        )

    async def test_manual_retry_success_and_error_branches(self) -> None:
        """手动重试：仅 failed 且订阅启用可重置；重复 / 非 failed 82107、跨订阅 / 不存在 82106、停用 82102。"""
        created = await self.create_subscription(suffix="retry")
        webhook_id = created["id"]
        other = await self.create_subscription(suffix="retry-other")
        failed = await self.add_log(webhook_id, status="failed")
        failed_id = failed.id
        pending = await self.add_log(webhook_id, status="pending")
        pending_id = pending.id
        success = await self.add_log(webhook_id, status="success")
        success_id = success.id

        before = _utc_now()
        retried = await self.http.post(f"{_BASE}/{webhook_id}/logs/{failed_id}/retry")
        self.assert_no_error(retried)
        data = retried.json()["data"]
        assert data["status"] == "pending"
        assert data["retry_count"] == 0
        assert data["error_msg"] is None
        assert data["next_retry_at"] is not None
        assert before <= datetime.fromisoformat(data["next_retry_at"]) <= _utc_now() + timedelta(seconds=2)

        again = await self.http.post(f"{_BASE}/{webhook_id}/logs/{failed_id}/retry")
        self.assert_error(again, code=82107, status=409)
        for non_failed in (pending_id, success_id):
            response = await self.http.post(f"{_BASE}/{webhook_id}/logs/{non_failed}/retry")
            self.assert_error(response, code=82107, status=409)
        missing_log = await self.http.post(f"{_BASE}/{webhook_id}/logs/999999999999/retry")
        self.assert_error(missing_log, code=82106, status=404)
        cross_sub = await self.http.post(f"{_BASE}/{other['id']}/logs/{failed_id}/retry")
        self.assert_error(cross_sub, code=82106, status=404)

        disabled_failed = await self.add_log(webhook_id, status="failed")
        disabled_failed_id = disabled_failed.id
        await self.set_row(webhook_id, status="disabled")
        disabled = await self.http.post(f"{_BASE}/{webhook_id}/logs/{disabled_failed_id}/retry")
        self.assert_error(disabled, code=82102, status=409)


class TestRouterContractAndDocs(_Case):
    """路由权限依赖、契约快照 / 基线与前端类型、文档回写一致性。"""

    def test_router_paths_and_permissions(self) -> None:
        """七条路由注册、路由级 `require_auth`、端点权限码（view / manage）与入口挂载。"""
        assert webhooks_router.prefix == "/webhooks"
        router_deps = [dep.dependency for dep in webhooks_router.dependencies]
        assert require_auth in router_deps
        routes = list(webhooks_router.routes)
        assert len(routes) == 7
        expected = {
            ("GET", "/webhooks"): "open:view",
            ("POST", "/webhooks"): "open:manage",
            ("PUT", "/webhooks/{webhook_id}"): "open:manage",
            ("DELETE", "/webhooks/{webhook_id}"): "open:manage",
            ("POST", "/webhooks/{webhook_id}/reset-secret"): "open:manage",
            ("GET", "/webhooks/{webhook_id}/logs"): "open:view",
            ("POST", "/webhooks/{webhook_id}/logs/{log_id}/retry"): "open:manage",
        }
        for route in routes:
            route_paths = set(getattr(route, "methods", set()))
            matched = [
                code for (method, path), code in expected.items() if path == route.path and method in route_paths
            ]
            assert len(matched) == 1
            deps = [dep.dependency for dep in route.dependencies]
            permission_deps = [dep for dep in deps if dep is not require_auth and callable(dep)]
            assert len(permission_deps) == 1
            closure = inspect.getclosurevars(permission_deps[0])
            assert closure.nonlocals.get("code") == matched[0]

        app = FastAPI()
        app.include_router(api_router)
        paths = app.openapi()["paths"]
        assert "/api/v1/webhooks" in paths
        assert "/api/v1/webhooks/{webhook_id}" in paths
        assert "/api/v1/webhooks/{webhook_id}/reset-secret" in paths
        assert "/api/v1/webhooks/{webhook_id}/logs" in paths
        assert "/api/v1/webhooks/{webhook_id}/logs/{log_id}/retry" in paths
        assert open_api_router is not None
        assert ApplicationFactory().service_name == "open"

    def test_missing_tenant_helper_raises_auth_error(self) -> None:
        """端点租户防御：缺失租户上下文抛 `20001/401`。"""
        with pytest.raises(AuthError) as exc:
            webhooks_api._require_tenant(None)  # pyright: ignore[reportPrivateUsage]
        self.assert_error(exc.value, code=20001)
        assert exc.value.http_status == 401

    def test_contract_snapshot_baseline_and_frontend_types(self) -> None:
        """契约快照 / 基线与前端类型含七类接口路径与 schema / 类型（零漂移产物断言）。"""
        contract = json.loads(_CONTRACT_PATH.read_text(encoding="utf-8"))
        baseline = json.loads(_BASELINE_PATH.read_text(encoding="utf-8"))
        paths = contract["paths"]
        assert set(paths) >= {
            "/api/v1/webhooks",
            "/api/v1/webhooks/{webhook_id}",
            "/api/v1/webhooks/{webhook_id}/reset-secret",
            "/api/v1/webhooks/{webhook_id}/logs",
            "/api/v1/webhooks/{webhook_id}/logs/{log_id}/retry",
        }
        assert set(paths["/api/v1/webhooks"]) >= {"get", "post"}
        assert set(paths["/api/v1/webhooks/{webhook_id}"]) >= {"put", "delete"}
        assert "post" in paths["/api/v1/webhooks/{webhook_id}/reset-secret"]
        assert "get" in paths["/api/v1/webhooks/{webhook_id}/logs"]
        assert "post" in paths["/api/v1/webhooks/{webhook_id}/logs/{log_id}/retry"]
        assert set(baseline["paths"]) >= {
            "/api/v1/webhooks",
            "/api/v1/webhooks/{webhook_id}",
            "/api/v1/webhooks/{webhook_id}/reset-secret",
            "/api/v1/webhooks/{webhook_id}/logs",
            "/api/v1/webhooks/{webhook_id}/logs/{log_id}/retry",
        }
        schemas = contract["components"]["schemas"]
        for name in (
            "WebhookCreateRequest",
            "WebhookUpdateRequest",
            "WebhookItem",
            "WebhookCreated",
            "WebhookSecretReset",
            "WebhookDeleted",
            "WebhookLogItem",
            "ApiResponse_WebhookCreated_",
            "ApiResponse_WebhookItem_",
            "ApiResponse_WebhookSecretReset_",
            "ApiResponse_WebhookDeleted_",
            "ApiResponse_WebhookLogItem_",
            "ApiResponse_BasePageResponse_WebhookItem__",
            "ApiResponse_BasePageResponse_WebhookLogItem__",
        ):
            assert name in schemas, name
        assert "secret" in schemas["WebhookCreated"]["properties"]
        assert "secret" not in schemas["WebhookItem"]["properties"]
        assert "secret" not in schemas["WebhookLogItem"]["properties"]
        events_schema = schemas["WebhookCreateRequest"]["properties"]["events"]
        assert (events_schema["minItems"], events_schema["maxItems"]) == (1, 200)

        ts_text = _OPEN_TS_PATH.read_text(encoding="utf-8")
        for token in (
            "/api/v1/webhooks",
            "/api/v1/webhooks/{webhook_id}/reset-secret",
            "/api/v1/webhooks/{webhook_id}/logs/{log_id}/retry",
            "WebhookCreateRequest",
            "WebhookUpdateRequest",
            "WebhookItem",
            "WebhookCreated",
            "WebhookSecretReset",
            "WebhookDeleted",
            "WebhookLogItem",
        ):
            assert token in ts_text, token

    def test_docs_consistency(self) -> None:
        """概要 21 §6 记录放行开关；表文件记录密文格式（与实现一致）。"""
        overview = _OVERVIEW_DOC.read_text(encoding="utf-8")
        table_doc = _WEBHOOK_TABLE_DOC.read_text(encoding="utf-8")

        assert "webhook_allow_private_hosts" in overview
        assert "enc:v1:" in overview
        assert "AES-256-GCM" in overview
        assert "enc:v1:" in table_doc
        assert "AES-256-GCM" in table_doc

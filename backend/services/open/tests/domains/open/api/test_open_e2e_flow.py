"""开放接口外部调用端到端验收链路测试（阶段十 03_03；Kiwi 3630）。

覆盖（系统宿主真实 HTTP）：
- 客户端注册（管理面 `POST /api/v1/open/clients`）→ 换令牌（`POST /api/open/token`）→ 只读 / 写入示范端点成功；
- 未授予写 scope 拒绝 `81106/403`（不出回执、无副作用）；
- 撤销令牌后即时失效 `81104/401`；
- IP 白名单外拒绝 `81107/403`（直接改共享身份库白名单模拟外部系统更换来源 IP，不递增令牌版本）；
- 防重放拒绝 `81108/409`（同 nonce 重放与超窗时间戳）；
- 按应用限流 `81109/429` 与租户配额超限 `81110/429`（临时配置 / 配额行，退出恢复，按组串行）；
- 调用审计：读取平台库 `sys_outbox` 本用例 `open.call.logged` 事件、按事件契约校验并经真实
  `AuditLogWriter` 落 `sys_open_log` 后，经真实 `GET /api/v1/open/logs` 查询明细与统计；
  断言令牌、密钥、消息内容等敏感值不进入事件载荷、调用日志与查询响应；未登记路径 404 不审计。
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select

from bms_core.config.models import SysConfig
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.events.base import EventEnvelope
from bms_core.events.contracts import resolve_event_contract, validate_event_payload
from bms_core.events.platform_events import register_platform_event_contracts
from bms_core.models.identity.client import SysClient
from bms_core.models.outbox import SysOutbox
from bms_core.models.tenant.tenant_quota import SysTenantQuota
from tests_support.auth import auth_headers
from tests_support.open_log_archive import write_open_call_events
from tests_support.service_cases import IdentitySessionCase
from tests_support.shared_access import shared_platform_url, shared_session, shared_tenant_url

pytestmark = [pytest.mark.kiwi_id(3630), pytest.mark.xdist_group("open-e2e-flow")]

_TENANT_ID = "1001"
_READ_PATH = "/api/open/v1/demo/profile"
_WRITE_PATH = "/api/open/v1/demo/echo"
_EVENT = "open.call.logged"


@asynccontextmanager
async def _temporary_config(values: ConcurrentStableDict[str, str]) -> AsyncGenerator[None]:
    """临时写共享租户库 `sys_config` 并在退出恢复（平台参数源直读库，变更即时生效）。"""
    original: ConcurrentStableDict[str, tuple[str, bool] | None] = ConcurrentStableDict()
    async with shared_session(shared_tenant_url(), read_only=False) as session:
        for key, value in values.items():
            row = (
                (
                    await session.execute(
                        select(SysConfig).where(SysConfig.config_key == key, SysConfig.deleted_at.is_(None))
                    )
                )
                .scalars()
                .first()
            )
            if row is None:
                original.set(key, None)
                session.add(SysConfig(config_key=key, name=key, value=value, form_key="config", is_overridden=True))
            else:
                original.set(key, (str(row.value), bool(row.is_overridden)))
                row.value = value
                row.is_overridden = True
        await session.commit()
    try:
        yield
    finally:
        async with shared_session(shared_tenant_url(), read_only=False) as session:
            for key, saved in original.items():
                row = (
                    (
                        await session.execute(
                            select(SysConfig).where(SysConfig.config_key == key, SysConfig.deleted_at.is_(None))
                        )
                    )
                    .scalars()
                    .first()
                )
                if row is None:
                    continue
                if saved is None:
                    await session.delete(row)
                else:
                    row.value = saved[0]
                    row.is_overridden = saved[1]
            await session.commit()


@asynccontextmanager
async def _temporary_quota_limit(limit_value: int, used_value: int = 0) -> AsyncGenerator[None]:
    """临时修改租户 1001 `open_calls` 配额行并在退出恢复（无行时新建、退出删除）。"""
    row_id: int | None = None
    original: tuple[int, int] | None = None
    created = False
    async with shared_session(shared_platform_url(), read_only=False) as session:
        row = (
            (
                await session.execute(
                    select(SysTenantQuota).where(
                        SysTenantQuota.mid == int(_TENANT_ID),
                        SysTenantQuota.quota_key == "open_calls",
                        SysTenantQuota.deleted_at.is_(None),
                    )
                )
            )
            .scalars()
            .first()
        )
        if row is None:
            new_row = SysTenantQuota(
                mid=int(_TENANT_ID),
                quota_key="open_calls",
                limit_value=limit_value,
                used_value=used_value,
            )
            session.add(new_row)
            await session.flush()
            row_id = int(new_row.id)
            created = True
        else:
            row_id = int(row.id)
            original = (int(row.limit_value), int(row.used_value))
            row.limit_value = limit_value
            row.used_value = used_value
        await session.commit()
    try:
        yield
    finally:
        async with shared_session(shared_platform_url(), read_only=False) as session:
            row = await session.get(SysTenantQuota, row_id)
            if row is not None:
                if created:
                    await session.delete(row)
                elif original is not None:
                    row.limit_value = original[0]
                    row.used_value = original[1]
                await session.commit()


class TestOpenEndToEndFlow(IdentitySessionCase):
    """系统宿主真实 HTTP 端到端验收链路。"""

    async def _register_client(self, *, suffix: str, scopes: Any) -> Any:
        """经真实管理面注册 Client Credentials 客户端并返回响应 data。"""
        response = await self.http.post(
            "/api/v1/open/clients",
            json={
                "name": f"e2e-{suffix}-{uuid.uuid4().hex[:10]}",
                "redirect_uris": [],
                "grant_types": ["client_credentials"],
                "scopes": scopes,
                "ip_whitelist": [],
                "public": False,
            },
        )
        assert response.status_code == 200, response.status_code
        body = response.json()
        assert body["code"] == 0
        data = body["data"]
        assert data["client_id"]
        assert data["client_secret"]
        assert "client_secret_hash" not in data
        assert data["grant_types"] == ["client_credentials"]
        assert data["ip_whitelist"] == []
        return data

    async def _token(self, client: Any) -> str:
        """以客户端凭证换访问令牌（标准 OAuth2 顶层 JSON）。"""
        response = await self.http.post(
            "/api/open/token",
            data={
                "grant_type": "client_credentials",
                "client_id": client["client_id"],
                "client_secret": client["client_secret"],
            },
        )
        assert response.status_code == 200, response.status_code
        body = response.json()
        assert set(body) == {"access_token", "token_type", "expires_in", "scope"}
        assert body["token_type"] == "Bearer"
        assert isinstance(body["expires_in"], int) and body["expires_in"] > 0
        assert "no-store" in response.headers.get("cache-control", "")
        return str(body["access_token"])

    def _open_headers(
        self,
        token: str,
        *,
        nonce: Any = None,
        timestamp: Any = None,
    ) -> Any:
        """构造开放端点请求头（Bearer + 防重放时间戳 / 随机串）。"""
        return {
            "Authorization": f"Bearer {token}",
            "X-Nonce": nonce or f"n{uuid.uuid4().hex}",
            "X-Timestamp": str(int(time.time())) if timestamp is None else str(timestamp),
        }

    async def _call(
        self,
        method: str,
        path: str,
        token: str,
        *,
        nonce: Any = None,
        timestamp: Any = None,
        body: Any = None,
    ) -> Any:
        """经真实 HTTP 调用开放端点（每次新建请求头，便于重放 / 超窗测试定制）。"""
        headers = self._open_headers(token, nonce=nonce, timestamp=timestamp)
        async with self.new_http(service_key="open", headers=headers) as http:
            if body is None:
                return await http.request(method, path)
            return await http.request(method, path, json=body)

    async def _get_logs(self, params: Any) -> Any:
        """经真实管理面查询开放调用日志（管理员令牌 + `open:view`）。"""
        async with self.new_http(service_key="open", headers=auth_headers()) as http:
            return await http.get("/api/v1/open/logs", params=params)

    async def _outbox_rows(
        self,
        *,
        client_ids: Any,
        orphan_error_code: str = "",
        orphan_path: str = "",
        orphan_since: datetime | None = None,
    ) -> ConcurrentStableList[SysOutbox]:
        """取平台库本用例客户端的 `open.call.logged` 发件箱事件（可按错误码纳入无 client_id 记录）。"""
        async with shared_session(shared_platform_url(), read_only=False) as session:
            rows = (
                (
                    await session.execute(
                        select(SysOutbox)
                        .where(
                            SysOutbox.event_type == _EVENT,
                            SysOutbox.tenant_id == int(_TENANT_ID),
                        )
                        .order_by(SysOutbox.id.asc())
                    )
                )
                .scalars()
                .all()
            )
        wanted = ConcurrentStableSet(str(item) for item in client_ids)
        selected: ConcurrentStableList[SysOutbox] = ConcurrentStableList()
        for row in rows:
            payload = ConcurrentStableDict(row.payload)
            if str(payload.get("client_id") or "") in wanted or (
                orphan_error_code
                and orphan_since is not None
                and str(payload.get("error_code") or "") == orphan_error_code
                and str(payload.get("path") or "") == orphan_path
                and row.occurred_at >= orphan_since
            ):
                selected.add(row)
        return selected

    async def _flush_logs(self, rows: ConcurrentStableList[SysOutbox], *, secrets: Any = (), markers: Any = ()) -> int:
        """校验发件箱事件契约与脱敏后经真实写入器落 `sys_open_log`，返回实际写入条数。"""
        register_platform_event_contracts()
        contract = resolve_event_contract(_EVENT)
        assert contract is not None
        envelopes: ConcurrentStableList[EventEnvelope] = ConcurrentStableList()
        for row in rows:
            payload = ConcurrentStableDict(row.payload)
            assert validate_event_payload(contract, payload) == [], row.event_id
            serialized = json.dumps(dict(payload), ensure_ascii=False, default=str)
            for secret in secrets:
                assert str(secret) not in serialized
                assert str(secret) not in str(row.event_id)
            for marker in markers:
                assert str(marker) not in serialized
            envelopes.add(
                EventEnvelope(
                    event_type=str(row.event_type),
                    event_id=str(row.event_id),
                    event_version=str(row.event_version),
                    aggregate_key=str(row.aggregate_key) if row.aggregate_key is not None else None,
                    tenant_id=None if row.tenant_id is None else str(row.tenant_id),
                    trace_id=row.trace_id,
                    payload=payload,
                    occurred_at=row.occurred_at,
                )
            )
        async with shared_session(shared_platform_url(), read_only=False) as session:
            return await write_open_call_events(session, envelopes)

    async def test_register_token_read_write_and_logs_query(self) -> None:
        """注册 → 换令牌 → 只读 / 写入成功 → 未登记 404 不审计 → 调用日志可查且不泄露敏感值。"""
        client = await self._register_client(suffix="rw", scopes=["open:read", "open:write"])
        token = await self._token(client)
        marker = f"e2e-message-{uuid.uuid4().hex}"
        secret = str(client["client_secret"])

        profile = await self._call("GET", _READ_PATH, token)
        assert profile.status_code == 200, profile.text
        profile_data = profile.json()["data"]
        assert profile_data["service"] == "open"
        assert profile_data["contract_version"] == "0.1.0"
        assert len(profile_data["items"]) == 2

        echoed = await self._call("POST", _WRITE_PATH, token, body={"message": marker})
        assert echoed.status_code == 200
        echo_data = echoed.json()["data"]
        assert echo_data["received"] is True
        assert echo_data["message"] == marker
        assert echo_data["client_id"] == client["client_id"]
        assert datetime.fromisoformat(str(echo_data["received_at"])).year >= 2024

        absent = await self._call("GET", "/api/open/v1/demo/absent", token)
        assert absent.status_code == 404

        rows = await self._outbox_rows(client_ids=(client["client_id"],))
        assert rows
        assert not any(str(row.payload.get("path", "")).endswith("/absent") for row in rows)
        assert {str(row.payload.get("path")) for row in rows} >= {_READ_PATH, _WRITE_PATH, "/api/open/token"}
        assert all(str(row.payload.get("status")) == "200" for row in rows)
        written = await self._flush_logs(rows, secrets=(token, secret), markers=(marker,))
        assert written == len(rows)

        logs = await self._get_logs({"client_id": client["client_id"], "size": 100})
        assert logs.status_code == 200
        body = logs.json()
        assert body["code"] == 0
        data = body["data"]
        assert data["total"] == data["stats"]["total_calls"]
        assert data["stats"]["failed_calls"] == 0
        assert data["stats"]["failure_rate"] == 0.0
        assert data["stats"]["avg_cost_time_ms"] >= 0.0
        items = data["list"]
        assert {item["path"] for item in items} >= {_READ_PATH, _WRITE_PATH, "/api/open/token"}
        assert all(item["status"] == 200 for item in items)
        assert all(item["client_id"] == client["client_id"] for item in items)
        assert token not in logs.text
        assert secret not in logs.text
        assert marker not in logs.text

    async def test_write_scope_not_granted_rejects_without_receipt(self) -> None:
        """仅授予只读 scope 的客户端调用写端点：403/81106、无回执、日志可查失败记录。"""
        client = await self._register_client(suffix="ro", scopes=["open:read"])
        token = await self._token(client)
        marker = f"blocked-{uuid.uuid4().hex}"

        read = await self._call("GET", _READ_PATH, token)
        assert read.status_code == 200
        write = await self._call("POST", _WRITE_PATH, token, body={"message": marker})
        assert write.status_code == 403
        assert write.json()["code"] == 81106
        assert write.json()["data"] is None
        assert "received" not in write.text

        rows = await self._outbox_rows(client_ids=(client["client_id"],))
        assert any(
            str(row.payload.get("path")) == _WRITE_PATH
            and str(row.payload.get("status")) == "403"
            and str(row.payload.get("error_code")) == "81106"
            for row in rows
        )
        await self._flush_logs(rows, secrets=(token, str(client["client_secret"])), markers=(marker,))

        logs = await self._get_logs({"client_id": client["client_id"], "result": "failed", "size": 50})
        assert logs.status_code == 200
        data = logs.json()["data"]
        assert data["total"] >= 1
        assert data["stats"]["failed_calls"] >= 1
        assert 0.0 < data["stats"]["failure_rate"] <= 1.0
        failed = data["list"]
        assert any(
            item["path"] == _WRITE_PATH and item["status"] == 403 and item["error_code"] == "81106" for item in failed
        )
        assert marker not in logs.text
        assert token not in logs.text

    async def test_revoked_token_fails_immediately_and_logs_orphan_failure(self) -> None:
        """管理员撤销令牌后旧令牌即时失效：401/81104，且令牌校验失败记录仍落审计可查。"""
        client = await self._register_client(suffix="rev", scopes=["open:read", "open:write"])
        token = await self._token(client)
        started = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=2)

        before = await self._call("GET", _READ_PATH, token)
        assert before.status_code == 200
        listed = await self.http.get("/api/v1/open/clients", params={"name": client["name"], "size": 50})
        assert listed.status_code == 200
        rows = listed.json()["data"]["list"]
        row = next(item for item in rows if item["client_id"] == client["client_id"])
        revoked = await self.http.post(f"/api/v1/open/clients/{row['id']}/revoke-token")
        assert revoked.status_code == 200
        assert revoked.json()["code"] == 0
        revoke_data = revoked.json()["data"]
        assert revoke_data["client_id"] == client["client_id"]
        assert int(revoke_data["token_version"]) >= 1
        assert client["client_secret"] not in revoked.text

        after = await self._call("GET", _READ_PATH, token)
        assert after.status_code == 401
        assert after.json()["code"] == 81104
        assert after.json()["data"] is None

        rows = await self._outbox_rows(
            client_ids=(client["client_id"],),
            orphan_error_code="81104",
            orphan_path=_READ_PATH,
            orphan_since=started,
        )
        assert any(str(row.payload.get("error_code")) == "81104" for row in rows)
        await self._flush_logs(rows, secrets=(token, str(client["client_secret"])))

        logs = await self._get_logs({"path": _READ_PATH, "status": 401, "result": "failed", "size": 100})
        assert logs.status_code == 200
        items = logs.json()["data"]["list"]
        assert any(
            item["event_id"] in {str(row.event_id) for row in rows}
            and item["status"] == 401
            and item["error_code"] == "81104"
            for item in items
        )
        assert token not in logs.text

    async def test_ip_whitelist_rejects_outside_source_with_valid_token(self) -> None:
        """令牌有效但客户端白名单不含来源地址：403/81107（实时读取客户端配置）。"""
        client = await self._register_client(suffix="ip", scopes=["open:read"])
        token = await self._token(client)
        async with shared_session(shared_tenant_url(), read_only=False) as session:
            row = (
                (await session.execute(select(SysClient).where(SysClient.client_id == client["client_id"])))
                .scalars()
                .first()
            )
            assert row is not None
            row.ip_whitelist = json.dumps(["10.0.0.0/8"])
            await session.commit()

        blocked = await self._call("GET", _READ_PATH, token)
        assert blocked.status_code == 403
        assert blocked.json()["code"] == 81107
        assert blocked.json()["data"] is None

        rows = await self._outbox_rows(client_ids=(client["client_id"],))
        assert any(
            str(row.payload.get("path")) == _READ_PATH
            and str(row.payload.get("status")) == "403"
            and str(row.payload.get("error_code")) == "81107"
            for row in rows
        )
        await self._flush_logs(rows, secrets=(token, str(client["client_secret"])))

    async def test_replay_and_expired_timestamp_rejected(self) -> None:
        """同 nonce 重放与超时间窗时间戳统一 409/81108，且调用日志可查。"""
        client = await self._register_client(suffix="replay", scopes=["open:read"])
        token = await self._token(client)
        nonce = f"replay-{uuid.uuid4().hex}"
        timestamp = int(time.time())

        first = await self._call("GET", _READ_PATH, token, nonce=nonce, timestamp=timestamp)
        assert first.status_code == 200
        replayed = await self._call("GET", _READ_PATH, token, nonce=nonce, timestamp=timestamp)
        assert replayed.status_code == 409
        assert replayed.json()["code"] == 81108
        expired = await self._call("GET", _READ_PATH, token, timestamp=int(time.time()) - 360)
        assert expired.status_code == 409
        assert expired.json()["code"] == 81108

        rows = await self._outbox_rows(client_ids=(client["client_id"],))
        codes = [str(row.payload.get("error_code")) for row in rows]
        assert codes.count("81108") >= 2
        await self._flush_logs(rows, secrets=(token, str(client["client_secret"])))

        logs = await self._get_logs({"client_id": client["client_id"], "result": "failed", "size": 50})
        assert logs.status_code == 200
        assert logs.json()["data"]["stats"]["failed_calls"] >= 2
        assert any(item["error_code"] == "81108" and item["status"] == 409 for item in logs.json()["data"]["list"])

    async def test_rate_limit_rejects_excess_requests(self) -> None:
        """按应用限流档位临时下调为 1 后，第二次调用 429/81109；退出恢复配置。"""
        client = await self._register_client(suffix="rate", scopes=["open:read"])
        token = await self._token(client)
        values: ConcurrentStableDict[str, str] = ConcurrentStableDict(
            {
                "open.rate_limit.max_requests": "1",
                "open.rate_limit.window_seconds": "60",
            }
        )
        async with _temporary_config(values):
            first = await self._call("GET", _READ_PATH, token)
            assert first.status_code == 200
            limited = await self._call("GET", _READ_PATH, token)
            assert limited.status_code == 429
            assert limited.json()["code"] == 81109

        rows = await self._outbox_rows(client_ids=(client["client_id"],))
        assert any(
            str(row.payload.get("status")) == "429" and str(row.payload.get("error_code")) == "81109" for row in rows
        )
        await self._flush_logs(rows, secrets=(token, str(client["client_secret"])))

    async def test_quota_exceeded_rejects_excess_requests(self) -> None:
        """临时把租户 `open_calls` 配额设为 1：第一次成功，第二次 429/81110；退出恢复配额行。"""
        client = await self._register_client(suffix="quota", scopes=["open:read"])
        token = await self._token(client)
        async with _temporary_quota_limit(1, 0):
            first = await self._call("GET", _READ_PATH, token)
            assert first.status_code == 200
            exceeded = await self._call("GET", _READ_PATH, token)
            assert exceeded.status_code == 429
            assert exceeded.json()["code"] == 81110

        rows = await self._outbox_rows(client_ids=(client["client_id"],))
        assert any(
            str(row.payload.get("status")) == "429" and str(row.payload.get("error_code")) == "81110" for row in rows
        )
        await self._flush_logs(rows, secrets=(token, str(client["client_secret"])))

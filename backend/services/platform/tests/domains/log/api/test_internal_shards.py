"""分片表通用预创建内部端点（Kiwi 3644；任务 13/02_03）。

- `POST /api/v1/platform/internal/shards/precreate`：仅服务令牌，返回月份 / 类型 / 逻辑表 /
  新建 / 已存在 / 失败数与失败明细；部分失败仍 code 0 带失败明细；`months_ahead` 负数经
  请求校验转参数非法 10001；
- 既有 `POST /api/v1/platform/internal/audit/shards/ensure` 契约与幂等回归由
  `test_internal_audit.py` 承担；
- 端点部分失败映射在一次性临时库经路由函数直调验证（覆盖失败明细组装分支）。
"""

from __future__ import annotations

from typing import Any

import pytest

from bms_core.audit.shard_repository import LogShardRepository
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.sharding.registry import ShardTableRecord, register_shard_tables, reset_shard_tables
from bms_platform.domains.log.api.internal_shards import precreate_shards
from bms_platform.domains.log.schemas.shard_precreate import PrecreateShardsRequest
from tests_support.cases import PlatformSessionCase
from tests_support.init_channel import apply_temporary_schema, temporary_databases
from tests_support.log import current_month, month_pair
from tests_support.metrics import RecordingMetrics
from tests_support.open_log_archive import build_platform_metadata
from tests_support.service_cases import ServiceUnitCase
from tests_support.service_token import service_http
from tests_support.shared_access import shared_session

pytestmark = pytest.mark.kiwi_id(3644)

_API = "/api/v1/platform/internal/shards"
_AUDIT_API = "/api/v1/platform/internal/audit"


class TestInternalShardsApi(PlatformSessionCase):
    """服务令牌下的通用预创建端点与既有审计端点兼容。"""

    async def test_precreate_returns_summary_and_is_idempotent(self) -> None:
        """服务令牌：返回四类审计日志 / 当月 + 次月 / 计数；重跑零副作用。"""
        async with service_http("platform", "identity") as client:
            first = await client.post(f"{_API}/precreate", json={"months_ahead": 1})
            second = await client.post(f"{_API}/precreate", json={"months_ahead": 0})

        assert first.status_code == 200
        body = first.json()
        assert body["code"] == 0
        data = body["data"]
        assert list(data["months"]) == list(month_pair())
        assert data["types"] == ["operation", "login", "data_audit", "open"]
        assert data["logical_tables"] == ["sys_operation_log", "sys_login_log", "sys_data_audit_log", "sys_open_log"]
        assert data["created"] == 0
        assert data["existing"] == 8
        assert data["failed"] == 0
        assert data["failures"] == []
        second_data = second.json()["data"]
        assert list(second_data["months"]) == [current_month()]
        assert second_data["created"] == 0
        assert second_data["existing"] == 4
        assert second_data["failed"] == 0

    async def test_user_token_rejected(self) -> None:
        """用户票据被拒（内部端点只认服务令牌）。"""
        response = await self.http.post(f"{_API}/precreate", json={"months_ahead": 0})

        assert response.status_code in (401, 403)

    async def test_negative_months_ahead_rejected(self) -> None:
        """`months_ahead` 负数被契约校验拒（参数非法 10001）。"""
        async with service_http("platform", "identity") as client:
            response = await client.post(f"{_API}/precreate", json={"months_ahead": -1})

        assert response.json()["code"] == 10001

    async def test_audit_ensure_endpoint_unchanged(self) -> None:
        """既有审计分片预创建端点路径 / 响应结构不变（仅 months）。"""
        async with service_http("platform", "identity") as client:
            response = await client.post(f"{_AUDIT_API}/shards/ensure", json={"months_ahead": 0})

        data = response.json()["data"]
        assert list(data) == ["months"]
        assert list(data["months"]) == [current_month()]


class TestEndpointPartialFailure(ServiceUnitCase):
    """路由函数直调：单类型失败时响应仍 code 0 并带失败明细（含无执行器新增表）。"""

    async def test_partial_failure_maps_failures(self) -> None:
        """登录类型失败 + 新增未接入 enabled 表失败：报告含两类失败明细、审计其余成功。"""
        original = LogShardRepository.ensure_shard_outcome

        async def _flaky(self: LogShardRepository, log_type: str, month: str) -> Any:
            if log_type == "login":
                raise RuntimeError("模拟建表失败")
            return await original(self, log_type, month)

        self.monkeypatch.setattr(LogShardRepository, "ensure_shard_outcome", _flaky)
        reset_shard_tables()
        try:
            register_shard_tables(
                ConcurrentStableList(
                    (
                        # 不提供分片表记录以外的执行器：平台入口按无执行器记失败
                        ShardTableRecord(
                            logical_table="tmp_precreate_api_extra",
                            owner="ops",
                            domain="ops",
                            note="02_03 端点直调临时登记",
                        ),
                    )
                )
            )
            async with temporary_databases("shard_precreate_api", count=1) as urls:
                await apply_temporary_schema(urls[0], build_platform_metadata())
                async with shared_session(urls[0], read_only=False) as session:
                    response = await precreate_shards(
                        session, RecordingMetrics(), PrecreateShardsRequest(months_ahead=0)
                    )
        finally:
            reset_shard_tables()

        assert response.code == 0
        result = response.data
        assert result is not None
        assert result.created == 3
        assert result.failed == 2
        assert result.existing == 0
        assert result.types == [
            "operation",
            "login",
            "data_audit",
            "open",
            "tmp_precreate_api_extra",
        ]
        assert result.logical_tables == [
            "sys_operation_log",
            "sys_login_log",
            "sys_data_audit_log",
            "sys_open_log",
            "tmp_precreate_api_extra",
        ]
        failures = list(result.failures)
        assert [(item.type_key, item.logical_table) for item in failures] == [
            ("login", "sys_login_log"),
            ("tmp_precreate_api_extra", "tmp_precreate_api_extra"),
        ]
        assert failures[0].month == result.months[0]
        assert failures[0].error.startswith("RuntimeError: 模拟建表失败")
        assert failures[1].error.startswith("ConfigError: 分片表未提供预创建实现")

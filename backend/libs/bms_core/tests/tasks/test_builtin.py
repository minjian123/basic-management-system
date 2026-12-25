"""内置任务清单与提交型执行体（Kiwi 2885）。

为什么钉住：内置任务是「平台自己按日 / 按小时跑的清理与巡检」，执行体本身**不做真实动作**——
全部经服务间调用把活交给拥有数据的服务（基座不跨库删数据）。因此三处必须钉死：
① 清单是种子入库与 `--list` 的**唯一来源**，代码漏一条就少一个定时任务且无声；
② 每个执行体只提交 / 调用、不自己删数据——下游不可用时必须返回失败（不能报成功）；
③ 幂等键带日期（按日全局幂等）与租户位，多租户重复触发只落一条作业。

外部调用一律经业务端口替身（服务间客户端，`auto_register = False`），不连真实服务、不删任何数据。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.config import get_settings
from bms_core.core.exceptions import ConfigError, ServiceUnavailableError
from bms_core.seed.datafile import DataFileError, DataPackage, DataRow
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest, ServiceResponse
from bms_core.tasks import builtin as builtin_module
from bms_core.tasks.builtin import (
    AUDIT_LOG_TYPES,
    AUDIT_VERIFY_PATH,
    BUILTIN_TASK_SPECS,
    NOTICE_EXPIRE_PATH,
    SHARD_PRECREATE_PATH,
    build_builtin_task_specs,
    builtin_spec_of,
    load_builtin_task_specs,
    run_archive_audit_logs,
    run_cleanup_archive_files,
    run_cleanup_export_artifacts,
    run_cleanup_orphan_parts,
    run_cleanup_print_artifacts,
    run_expire_notices,
    run_precreate_shard_tables,
    run_purge_deleted_tenants,
    run_purge_soft_deleted,
    run_scan_workflow_events,
    run_scan_workflow_task_timeouts,
    run_verify_audit_chain,
)
from bms_core.tasks.spec import TaskContext, TaskRunSpec
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2885)

_Handler = Any
"""响应脚本签名：`async (request) -> ServiceResponse`。"""


def _response(payload: object, *, status_code: int = 200) -> ServiceResponse:
    """构造统一响应（JSON 体）。

    Args:
        payload: 响应体对象。
        status_code: HTTP 状态码。

    Returns:
        ServiceResponse: 响应实例。
    """
    return ServiceResponse(status_code=status_code, content=json.dumps(payload).encode("utf-8"))


def _ok(payload: object, *, status_code: int = 200) -> _Handler:
    """构造「固定响应」的调用脚本。

    Args:
        payload: 响应体对象。
        status_code: HTTP 状态码。

    Returns:
        _Handler: 异步脚本。
    """

    async def _handler(request: ServiceRequest) -> ServiceResponse:
        del request
        return _response(payload, status_code=status_code)

    return _handler


def _context(tenant_id: int | None = None) -> TaskContext:
    """构造任务执行上下文。

    Args:
        tenant_id: 租户主键（平台级任务为 None）。

    Returns:
        TaskContext: 执行上下文。
    """
    return TaskContext(
        run=TaskRunSpec(
            db_key="tenant:t59",
            task_id=11,
            log_id=22,
            run_id="run-1",
            code="cleanup",
            handler="bms_core.tasks.builtin:run_cleanup_orphan_parts",
            tenant_id=tenant_id,
        )
    )


def _body(request: ServiceRequest) -> ConcurrentStableDict[str, object]:
    """取请求 JSON 体（副本，便于断言）。

    Args:
        request: 调用请求。

    Returns:
        ConcurrentStableDict[str, object]: 请求体副本。
    """
    return ConcurrentStableDict(dict(request.json_body or ConcurrentStableDict[str, object]()))


def _today() -> str:
    """当前 UTC 日期（幂等键的日期位）。

    Returns:
        str: `YYYY-MM-DD`。
    """
    return datetime.now(UTC).date().isoformat()


class _RecordingServiceClient(BaseServiceClient):
    """业务端口替身：记录调用并按脚本返回响应（`auto_register = False`）。"""

    auto_register = False

    def __init__(self, handler: _Handler) -> None:
        """初始化。

        Args:
            handler: 每次调用的响应脚本。
        """
        self._handler = handler
        self.calls: ConcurrentStableList[ServiceRequest] = ConcurrentStableList()

    async def call(self, request: ServiceRequest) -> ServiceResponse:
        """记录并返回脚本响应。

        Args:
            request: 调用请求。

        Returns:
            ServiceResponse: 脚本响应。
        """
        self.calls.add(request)
        return await self._handler(request)


class _BuiltinCase(UnitCase):
    """公共前置：装业务端口替身。"""

    def install(self, handler: _Handler) -> _RecordingServiceClient:
        """把模块内的服务间客户端工厂换成替身。

        Args:
            handler: 响应脚本。

        Returns:
            _RecordingServiceClient: 替身客户端（用例可断言调用）。
        """
        client = _RecordingServiceClient(handler)
        self.monkeypatch.setattr(builtin_module, "build_service_client", lambda: client)
        return client


class TestCatalog(UnitCase):
    """内置清单：唯一来源、按代码取定义、执行体指向本模块。"""

    def test_catalog_is_complete_and_unique(self) -> None:
        """清单十四条、任务代码唯一。"""
        codes = [spec.code for spec in BUILTIN_TASK_SPECS]

        assert len(codes) == 14
        assert len(set(codes)) == len(codes)
        assert "scan_webhook_retries" in codes

    def test_each_spec_has_handler_in_own_module(self) -> None:
        """每条执行体都指向本模块（白名单前缀的唯一来源即本模块）。"""
        for spec in BUILTIN_TASK_SPECS:
            assert spec.handler.startswith("bms_core.tasks.builtin:run_")

    def test_spec_lookup(self) -> None:
        """按代码命中返回定义，未命中返回 None。"""
        hit = builtin_spec_of("cleanup_orphan_parts")

        assert hit is not None and hit.name == "孤儿分片清理"
        assert builtin_spec_of("not_exists") is None

    def test_audit_types_covered(self) -> None:
        """审计巡检覆盖操作 / 登录 / 字段级变更 / 开放接口四类。"""
        assert list(AUDIT_LOG_TYPES) == ["operation", "login", "data_audit", "open"]


class TestCatalogSource(UnitCase):
    """任务目录数据文件：投影与非法行拒绝。"""

    def _package(self, *rows: DataRow) -> DataPackage:
        return DataPackage(rows=ConcurrentStableFrozenList(rows))

    def _row(
        self,
        *,
        table: str = "sys_task",
        key: ConcurrentStableFrozenDict[str, object] | None = None,
        values: ConcurrentStableFrozenDict[str, object] | None = None,
    ) -> DataRow:
        return DataRow(
            table=table,
            key=key or ConcurrentStableFrozenDict(),
            values=values or ConcurrentStableFrozenDict(),
        )

    def test_projects_rows_and_owner_map(self) -> None:
        """数据行投影为任务定义；未登记归口时 owner 为空串；预创建任务归口为 13 通用口径。"""
        row = self._row(
            key=ConcurrentStableFrozenDict({"code": "custom_task"}),
            values=ConcurrentStableFrozenDict(
                {
                    "name": "自定义",
                    "cron": "0 * * * *",
                    "handler": "bms_core.tasks.builtin:run_expire_notices",
                    "remark": "说明",
                }
            ),
        )
        specs = build_builtin_task_specs(self._package(row))
        assert len(specs) == 1
        assert specs[0].code == "custom_task"
        assert specs[0].owner == ""
        assert specs[0].summary == "说明"
        precreate = builtin_spec_of("precreate_shard_tables")
        assert precreate is not None
        assert precreate.owner == "13（分片规则与租户演练；按分片注册表已启用项通用预创建，覆盖四类审计日志）"
        assert precreate.summary == "按分片注册表已启用项提前创建分片表（如 sys_operation_log_yyyyMM）"

    def test_rejects_bad_rows(self) -> None:
        """目标表 / 代码 / 执行体任一非法即拒。"""
        with pytest.raises(ConfigError, match="目标表非法"):
            build_builtin_task_specs(
                self._package(self._row(table="other", key=ConcurrentStableFrozenDict({"code": "x"})))
            )
        with pytest.raises(ConfigError, match="缺少任务代码"):
            build_builtin_task_specs(
                self._package(self._row(values=ConcurrentStableFrozenDict({"handler": "bms_core.tasks.builtin:run_x"})))
            )
        with pytest.raises(ConfigError, match="执行体越界"):
            build_builtin_task_specs(
                self._package(
                    self._row(
                        key=ConcurrentStableFrozenDict({"code": "x"}),
                        values=ConcurrentStableFrozenDict({"handler": "evil.module:run"}),
                    )
                )
            )

    def test_load_wraps_data_file_error(self) -> None:
        """数据文件缺失 / 解析失败统一转 ConfigError（拒启口径）。"""

        def boom(path: object) -> DataPackage:
            raise DataFileError("坏文件")

        self.monkeypatch.setattr(builtin_module, "load_data_file", boom)
        with pytest.raises(ConfigError, match="数据文件非法"):
            load_builtin_task_specs()


class TestSubmitCleanup(_BuiltinCase):
    """提交型执行体：向拥有数据的服务提交作业。"""

    async def test_orphan_cleanup_submits_job(self) -> None:
        """孤儿回收向 file 服务提交作业并回带作业标识。"""
        client = self.install(_ok({"code": 0, "data": {"job_id": "77"}}))

        result = await run_cleanup_orphan_parts(_context(tenant_id=9))

        assert result.status == "success"
        assert "77" in (result.output or "")
        request = client.calls[0]
        assert request.service == "file"
        assert request.path == "/api/v1/jobs/internal"
        body = _body(request)
        assert body.get("job_type") == "file.cleanup_orphans"
        assert str(body.get("idempotency_key", "")).endswith(f":9:{_today()}")

    async def test_export_cleanup_targets_platform(self) -> None:
        """导出产物清理向 platform 服务提交。"""
        client = self.install(_ok({"code": 0, "data": {"job_id": 1}}))

        result = await run_cleanup_export_artifacts(_context())

        assert result.status == "success"
        assert client.calls[0].service == "platform"
        assert _body(client.calls[0]).get("job_type") == "platform.export.cleanup"

    async def test_print_cleanup_targets_report(self) -> None:
        """打印产物清理向 report 服务提交。"""
        client = self.install(_ok({"code": 0, "data": {"job_id": 2}}))

        result = await run_cleanup_print_artifacts(_context())

        assert result.status == "success"
        assert client.calls[0].service == "report"

    async def test_tenant_purge_targets_tenant_service(self) -> None:
        """注销租户清理向 tenant 服务提交（基座不跨库删库）。"""
        client = self.install(_ok({"code": 0, "data": {"job_id": 3}}))

        result = await run_purge_deleted_tenants(_context())

        assert result.status == "success"
        assert client.calls[0].service == "tenant"
        assert _body(client.calls[0]).get("job_type") == "tenant.purge.scan"

    async def test_soft_delete_purge_targets_platform(self) -> None:
        """软删除残留清理向 platform 提交（按任务行租户库执行）。"""
        client = self.install(_ok({"code": 0, "data": {"job_id": 4}}))

        result = await run_purge_soft_deleted(_context(tenant_id=5))

        assert result.status == "success"
        assert _body(client.calls[0]).get("job_type") == "platform.recycle.purge"

    async def test_downstream_unavailable_is_failure(self) -> None:
        """下游不可用时返回失败（不能报成功，否则任务日志失真）。"""

        async def _fail(request: ServiceRequest) -> ServiceResponse:
            del request
            raise ServiceUnavailableError("服务间调用未启用")

        self.install(_fail)

        result = await run_cleanup_orphan_parts(_context())

        assert result.status == "failed"
        assert "作业提交失败" in result.message

    async def test_workflow_event_scan_submits_job(self) -> None:
        """流程定时事件扫描向 workflow 服务提交作业并按分钟窗口幂等（带租户位）。"""
        client = self.install(_ok({"code": 0, "data": {"job_id": 99}}))

        result = await run_scan_workflow_events(_context(tenant_id=9))

        assert result.status == "success"
        assert "99" in (result.output or "")
        request = client.calls[0]
        assert request.service == "workflow"
        assert request.path == "/api/v1/jobs/internal"
        body = _body(request)
        assert body.get("job_type") == "workflow.event.scan"
        key = str(body.get("idempotency_key", ""))
        assert key.startswith("workflow.event.scan:9:")
        assert len(key.rsplit(":", 1)[-1]) == 12

    async def test_workflow_event_scan_platform_scope_and_failure(self) -> None:
        """无租户时幂等键带 platform；下游不可用返回失败。"""
        client = self.install(_ok({"code": 0, "data": {"job_id": 100}}))
        ok = await run_scan_workflow_events(_context())
        assert ok.status == "success"
        assert str(_body(client.calls[0]).get("idempotency_key", "")).startswith("workflow.event.scan:platform:")

        async def _fail(request: ServiceRequest) -> ServiceResponse:
            del request
            raise ServiceUnavailableError("down")

        self.install(_fail)
        failed = await run_scan_workflow_events(_context())
        assert failed.status == "failed"
        assert "作业提交失败" in failed.message

    async def test_workflow_task_scan_submits_job(self) -> None:
        """待办超时扫描向 workflow 服务提交作业并按分钟窗口幂等（带租户位）。"""
        client = self.install(_ok({"code": 0, "data": {"job_id": 101}}))

        result = await run_scan_workflow_task_timeouts(_context(tenant_id=9))

        assert result.status == "success"
        assert "101" in (result.output or "")
        request = client.calls[0]
        assert request.service == "workflow"
        assert request.path == "/api/v1/jobs/internal"
        body = _body(request)
        assert body.get("job_type") == "workflow.task.scan"
        key = str(body.get("idempotency_key", ""))
        assert key.startswith("workflow.task.scan:9:")
        assert len(key.rsplit(":", 1)[-1]) == 12

    async def test_workflow_task_scan_platform_scope_and_failure(self) -> None:
        """无租户时幂等键带 platform；下游不可用返回失败。"""
        client = self.install(_ok({"code": 0, "data": {"job_id": 102}}))
        ok = await run_scan_workflow_task_timeouts(_context())
        assert ok.status == "success"
        assert str(_body(client.calls[0]).get("idempotency_key", "")).startswith("workflow.task.scan:platform:")

        async def _fail(request: ServiceRequest) -> ServiceResponse:
            del request
            raise ServiceUnavailableError("down")

        self.install(_fail)
        failed = await run_scan_workflow_task_timeouts(_context())
        assert failed.status == "failed"
        assert "作业提交失败" in failed.message

    async def test_missing_job_id_is_failure(self) -> None:
        """响应缺少 job_id 视为下游异常（按失败处理）。"""
        self.install(_ok({"code": 0, "data": {}}))

        result = await run_cleanup_orphan_parts(_context())

        assert result.status == "failed"


class TestArchiveTasks(_BuiltinCase):
    """归档两条提交型任务：平台级、按日全局幂等。"""

    async def test_archive_run_is_globally_idempotent(self) -> None:
        """归档作业幂等键按日全局（不带租户位）。"""
        client = self.install(_ok({"code": 0, "data": {"job_id": "88"}}))

        result = await run_archive_audit_logs(_context(tenant_id=3))

        assert result.status == "success"
        assert _body(client.calls[0]).get("idempotency_key") == f"platform.archive.run:global:{_today()}"

    async def test_archive_run_failure(self) -> None:
        """归档作业提交失败返回失败。"""

        async def _fail(request: ServiceRequest) -> ServiceResponse:
            del request
            raise ServiceUnavailableError("down")

        self.install(_fail)

        assert (await run_archive_audit_logs(_context())).status == "failed"

    async def test_archive_cleanup_is_globally_idempotent(self) -> None:
        """归档清理同样按日全局幂等。"""
        client = self.install(_ok({"code": 0, "data": {"job_id": 5}}))

        result = await run_cleanup_archive_files(_context())

        assert result.status == "success"
        assert _body(client.calls[0]).get("idempotency_key") == f"platform.archive.cleanup:global:{_today()}"

    async def test_archive_cleanup_failure(self) -> None:
        """归档清理提交失败返回失败。"""

        async def _fail(request: ServiceRequest) -> ServiceResponse:
            del request
            raise ServiceUnavailableError("down")

        self.install(_fail)

        assert (await run_cleanup_archive_files(_context())).status == "failed"


class TestEndpointTasks(_BuiltinCase):
    """触发型执行体：调内部端点并按响应判定。"""

    async def test_precreate_shard_tables_success(self) -> None:
        """分片表预创建成功：调通用端点、摘要含类型 / 月份 / 新建与已存在计数。"""
        client = self.install(
            _ok(
                {
                    "code": 0,
                    "data": {
                        "types": ["operation", "login", "data_audit", "open"],
                        "months": ["202612", "202701"],
                        "created": 8,
                        "existing": 0,
                        "failed": 0,
                        "failures": [],
                    },
                }
            )
        )

        result = await run_precreate_shard_tables(_context())

        assert result.status == "success"
        assert result.message == "分片表已预创建（新建 8 / 已存在 0）"
        assert result.output == (
            "types=operation,login,data_audit,open; months=202612,202701; created=8; existing=0; failed=0"
        )
        assert client.calls[0].path == SHARD_PRECREATE_PATH
        assert client.calls[0].service == "platform"
        assert int(str(_body(client.calls[0]).get("months_ahead"))) == get_settings().audit_log.precreate_months_ahead

    async def test_precreate_shard_tables_partial_failure(self) -> None:
        """部分类型失败：任务返回 failed，消息含失败类型 / 月份 / 错误摘要，output 保留计数。"""
        self.install(
            _ok(
                {
                    "code": 0,
                    "data": {
                        "types": ["operation", "login"],
                        "months": ["202612"],
                        "created": 1,
                        "existing": 0,
                        "failed": 1,
                        "failures": [
                            {
                                "type_key": "login",
                                "logical_table": "sys_login_log",
                                "month": "202612",
                                "error": "RuntimeError: 模拟建表失败",
                            }
                        ],
                    },
                }
            )
        )

        result = await run_precreate_shard_tables(_context())

        assert result.status == "failed"
        assert result.message == "分片表预创建失败：login@202612（RuntimeError: 模拟建表失败）"
        assert result.output == "types=operation,login; months=202612; created=1; existing=0; failed=1"

    async def test_precreate_shard_tables_failure_with_legacy_string_fields(self) -> None:
        """失败但缺失败明细 / 空失败列表回落计数；字符串 / 缺失字段解析兼容。"""
        self.install(
            _ok(
                {
                    "code": 0,
                    "data": {"types": None, "months": "2026-02", "created": 0, "existing": 0, "failed": 2},
                }
            )
        )

        result = await run_precreate_shard_tables(_context())

        assert result.status == "failed"
        assert result.message == "分片表预创建失败：2 个类型失败"
        assert result.output == "types=; months=2026-02; created=0; existing=0; failed=2"

    async def test_precreate_shard_tables_failure_with_empty_failures_list(self) -> None:
        """失败明细为空列表时回落计数文案（不拼空摘要）。"""
        self.install(_ok({"code": 0, "data": {"failures": [], "failed": 1}}))

        result = await run_precreate_shard_tables(_context())

        assert result.status == "failed"
        assert result.message == "分片表预创建失败：1 个类型失败"
        assert result.output == "types=; months=; created=0; existing=0; failed=1"

    async def test_precreate_shard_tables_failure(self) -> None:
        """分片预创建失败返回失败（含下游消息）。"""
        self.install(_ok({"code": 40001, "message": "分片不可建"}))

        result = await run_precreate_shard_tables(_context())

        assert result.status == "failed"
        assert "分片不可建" in result.message

    async def test_notice_expire_success(self) -> None:
        """公告下线成功带下线条数。"""
        client = self.install(_ok({"code": 0, "data": {"expired": 7}}))

        result = await run_expire_notices(_context(tenant_id=1))

        assert result.status == "success"
        assert "7" in (result.output or "")
        assert client.calls[0].service == "notification"
        assert client.calls[0].path == NOTICE_EXPIRE_PATH

    async def test_notice_expire_failure(self) -> None:
        """公告下线调用失败返回失败。"""
        self.install(_ok({"code": 10007, "message": "不可用"}))

        assert (await run_expire_notices(_context())).status == "failed"

    async def test_http_error_is_failure(self) -> None:
        """非 2xx 响应按失败处理（消息带 HTTP 状态）。"""
        self.install(_ok({"detail": "boom"}, status_code=500))

        result = await run_expire_notices(_context())

        assert result.status == "failed"
        assert "HTTP 500" in result.message

    async def test_non_object_payload_is_failure(self) -> None:
        """响应体不是 JSON 对象时按失败处理。"""
        self.install(_ok(["unexpected"]))

        result = await run_expire_notices(_context())

        assert result.status == "failed"
        assert "响应非法" in result.message

    async def test_data_not_object_is_success_with_empty_data(self) -> None:
        """业务码 0 但 data 非对象时视为成功、无数据（不报失败）。"""
        self.install(_ok({"code": 0, "data": 1}))

        result = await run_expire_notices(_context())

        assert result.status == "success"
        assert "0" in (result.output or "")

    async def test_transport_error_is_failure(self) -> None:
        """传输层异常（下游不可达）按失败处理。"""

        async def _fail(request: ServiceRequest) -> ServiceResponse:
            del request
            raise ServiceUnavailableError("connect failed")

        self.install(_fail)

        result = await run_expire_notices(_context())

        assert result.status == "failed"
        assert "调用失败" in result.message


class TestAuditChain(_BuiltinCase):
    """审计链巡检：逐类校验、断裂定位。"""

    async def test_all_types_pass(self) -> None:
        """三类日志全部通过时成功并列出各自校验条数。"""
        client = self.install(_ok({"code": 0, "data": {"valid": True, "checked_records": 12}}))

        result = await run_verify_audit_chain(_context())

        assert result.status == "success"
        assert len(client.calls) == len(AUDIT_LOG_TYPES)
        for index, call in enumerate(client.calls):
            assert call.path == AUDIT_VERIFY_PATH
            assert _body(call).get("log_type") == AUDIT_LOG_TYPES[index]
        assert result.output is not None and "operation:12" in result.output

    async def test_broken_chain_reports_position(self) -> None:
        """某类断裂时失败并带月份 / 序号 / 记录定位。"""

        async def _handler(request: ServiceRequest) -> ServiceResponse:
            if _body(request).get("log_type") == "login":
                return _response(
                    {
                        "code": 0,
                        "data": {"valid": False, "broken_month": "2026-01", "broken_index": 3, "broken_record_id": 42},
                    }
                )
            return _response({"code": 0, "data": {"valid": True, "checked_records": 1}})

        self.install(_handler)

        result = await run_verify_audit_chain(_context())

        assert result.status == "failed"
        assert "2026-01" in result.message
        assert "42" in result.message

    async def test_call_failure_returns_failed(self) -> None:
        """某一类调用失败即整体失败（不再继续后续类型）。"""

        async def _fail(request: ServiceRequest) -> ServiceResponse:
            del request
            raise ServiceUnavailableError("down")

        self.install(_fail)

        assert (await run_verify_audit_chain(_context())).status == "failed"

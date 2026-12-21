"""待办超时扫描作业、配置节与能力消费声明测试（Kiwi 3604，04_02）。

覆盖：
- `bms_workflow.jobs` 作业处理器 / 类型声明登记 `workflow.task.scan` 且与平台注册表口径一致；
- `WorkflowTaskScanJob` 摘要 output、成功与可重试失败分支、租户 / 无租户传参、默认服务工厂；
- `WorkflowSettings` 新增 `task_scan_batch_size` / `task_reminder_retention_days` 默认与校验；
- `WORKFLOW_CAPABILITY_USAGES` 声明 `platform.platform_config.snapshot` 降级 `empty`；
- 平台注册表 `[[jobs]]` / 能力消费方与内置任务种子、参数种子备注对账。
"""

# pyright: reportPrivateUsage=false, reportMissingTypeStubs=false

from __future__ import annotations

import contextlib
import tomllib
from collections.abc import AsyncGenerator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from pydantic import ValidationError

from bms_core.config.seed import PLATFORM_CONFIG_DEFAULTS
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import WorkflowSettings, get_settings
from bms_core.tasks.builtin import builtin_spec_of
from bms_workflow.capabilities import (
    CAPABILITY_PLATFORM_CONFIG_SNAPSHOT,
    WORKFLOW_CAPABILITY_USAGES,
)
from bms_workflow.domains.workflow.services.reminder.jobs import (
    WorkflowTaskScanJob,
    build_reminder_service_for_job,
)
from bms_workflow.domains.workflow.services.reminder.service import (
    TaskScanSummary,
    WorkflowTaskReminderService,
)
from bms_workflow.jobs import job_handlers, job_specs
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3604)

_BMS_ROOT = Path(__file__).resolve().parents[5]
"""bms 仓根（`backend/services/workflow/tests/reminders` 向上五级）。"""


class _FakeReminderService:
    """扫描服务替身：记录调用参数并返回预设摘要。"""

    auto_register = False

    def __init__(self, summary: TaskScanSummary) -> None:
        self.summary = summary
        self.calls: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()

    async def scan_due_tasks(
        self,
        *,
        job_ref: str = "",
        tenant_id: str | None = None,
        limit: int = 200,
        retention_days: int = 30,
    ) -> TaskScanSummary:
        """记录参数并返回摘要。"""
        self.calls.append(
            ConcurrentStableDict(
                {
                    "job_ref": job_ref,
                    "tenant_id": tenant_id,
                    "limit": limit,
                    "retention_days": retention_days,
                }
            )
        )
        return self.summary


class TestTaskScanJobDeclarations(ServiceUnitCase):
    """作业处理器与类型声明登记 `workflow.task.scan`，与平台注册表一致。"""

    def test_handlers_and_specs_include_task_scan(self) -> None:
        """处理器与类型声明包含事件扫描与待办扫描两类作业。"""
        handlers = job_handlers()
        specs = job_specs()
        assert list(handlers) == ["workflow.event.scan", "workflow.task.scan"]
        assert list(specs) == ["workflow.event.scan", "workflow.task.scan"]
        assert handlers["workflow.task.scan"].job_type == "workflow.task.scan"
        spec = specs["workflow.task.scan"]
        assert (spec.service_key, spec.domain_key, spec.concurrency) == ("workflow", "workflow", 1)
        assert (spec.timeout_seconds, spec.max_attempts, spec.backoff_seconds) == (600, 3, 30)
        assert spec.handler == "bms_workflow.domains.workflow.services.reminder.jobs:WorkflowTaskScanJob"
        assert spec.description == "扫描到期未处理待办并发送超时提醒（workflow 域）"

    def test_platform_registry_job_and_consumer_declared(self) -> None:
        """平台注册表 `[[jobs]]` 与 `platform.platform_config.snapshot` 消费方含 workflow。"""
        data = tomllib.loads((_BMS_ROOT / "deploy" / "registry" / "platform.toml").read_text(encoding="utf-8"))
        jobs = [item for item in data["jobs"] if cast("dict[str, Any]", item).get("job_type") == "workflow.task.scan"]
        assert len(jobs) == 1
        declared = cast("dict[str, Any]", jobs[0])
        spec = job_specs()["workflow.task.scan"]
        assert declared["service"] == spec.service_key
        assert declared["domain"] == spec.domain_key
        assert declared["handler"] == spec.handler
        assert declared["description"] == spec.description
        assert declared["timeout_seconds"] == spec.timeout_seconds
        assert declared["max_attempts"] == spec.max_attempts
        assert declared["backoff_seconds"] == spec.backoff_seconds
        assert declared["concurrency"] == spec.concurrency
        assert declared["status"] == "enabled"

        collaborations = [
            item
            for item in data["collaborations"]
            if cast("dict[str, Any]", item).get("name") == "platform.platform_config.snapshot"
        ]
        assert len(collaborations) == 1
        consumers = list(cast("dict[str, Any]", collaborations[0])["default_consumers"])
        assert "workflow" in consumers and "mdm" in consumers


class TestTaskScanJobRun(ServiceUnitCase):
    """作业处理器：摘要输出、成功 / 可重试失败分支与默认服务工厂。"""

    async def test_run_success_outputs_summary_and_passes_settings(self) -> None:
        """成功返回摘要 output，透传作业引用、租户主键与配置节批大小 / 保留期。"""
        fake = _FakeReminderService(TaskScanSummary(scanned=3, reminded=1, skipped=1, failed=0, cleaned=2))

        @contextlib.asynccontextmanager
        async def factory(_ctx: Any, _settings: Any) -> AsyncGenerator[Any]:
            yield fake

        job = WorkflowTaskScanJob(service_factory=cast("Any", factory))
        ctx = SimpleNamespace(job_id=91, tenant_id=1001)
        result = await job.run(cast("Any", ctx))

        assert result.status == "succeeded"
        assert result.output is not None
        assert result.output.get("scanned") == 3
        assert result.output.get("reminded") == 1
        assert result.output.get("skipped") == 1
        assert result.output.get("failed") == 0
        assert result.output.get("cleaned") == 2
        assert "扫描 3" in result.message and "提醒 1" in result.message
        settings = get_settings()
        assert fake.calls == [
            {
                "job_ref": "91",
                "tenant_id": "1001",
                "limit": settings.workflow_options.task_scan_batch_size,
                "retention_days": settings.workflow_options.task_reminder_retention_days,
            }
        ]

    async def test_run_failed_retryable_and_platform_scope(self) -> None:
        """存在失败项返回可重试失败并保留摘要；无租户主键传 None。"""
        fake = _FakeReminderService(TaskScanSummary(scanned=1, reminded=0, skipped=0, failed=1, cleaned=0))

        @contextlib.asynccontextmanager
        async def factory(_ctx: Any, _settings: Any) -> AsyncGenerator[Any]:
            yield fake

        job = WorkflowTaskScanJob(service_factory=cast("Any", factory))
        result = await job.run(cast("Any", SimpleNamespace(job_id=92, tenant_id=None)))

        assert result.status == "failed"
        assert result.retryable is True
        assert result.output is not None and result.output.get("failed") == 1
        assert fake.calls[0]["tenant_id"] is None

    async def test_default_service_factory_yields_reminder_service(self) -> None:
        """默认作业服务工厂产出提醒服务（会话开启器可打开会话，退出释放）。"""
        ctx = cast("Any", SimpleNamespace(job_id=93, db_key="tenant_workflow_demo"))
        base_settings = get_settings()
        settings = base_settings.model_copy(
            update={"app": base_settings.app.model_copy(update={"service": "workflow"})}
        )
        async with build_reminder_service_for_job(ctx, settings) as service:
            assert isinstance(service, WorkflowTaskReminderService)
            async with service._sessions() as session:
                assert session is not None


class TestTaskScanConfigAndDeclarations(ServiceUnitCase):
    """配置节字段、能力使用声明与种子对账。"""

    def test_workflow_settings_defaults_and_validation(self) -> None:
        """`WorkflowSettings` 新增两项默认值与 ge=1 校验。"""
        settings = WorkflowSettings()
        assert settings.event_scan_batch_size == 200
        assert settings.task_scan_batch_size == 200
        assert settings.task_reminder_retention_days == 30
        assert settings.event_retention_days == 30
        assert WorkflowSettings(task_scan_batch_size=1, task_reminder_retention_days=1).task_scan_batch_size == 1
        with pytest.raises(ValidationError):
            WorkflowSettings(task_scan_batch_size=0)
        with pytest.raises(ValidationError):
            WorkflowSettings(task_reminder_retention_days=0)

    def test_config_toml_binds_task_scan_fields(self) -> None:
        """应用配置 `[workflow]` 绑定新增两项（backend/config.toml 与默认值）。"""
        options = get_settings().workflow_options
        assert options.task_scan_batch_size == 200
        assert options.task_reminder_retention_days == 30

    def test_capability_usage_declares_config_snapshot_empty_degrade(self) -> None:
        """消费使用声明包含 `platform.platform_config.snapshot` 且降级 `empty`。"""
        assert CAPABILITY_PLATFORM_CONFIG_SNAPSHOT == "platform.platform_config.snapshot"
        usages = {usage.name: usage for usage in WORKFLOW_CAPABILITY_USAGES}
        assert set(usages) == {
            "mdm.mdm.approver-resolve",
            "platform.user.query",
            "platform.platform_config.snapshot",
        }
        assert usages["platform.platform_config.snapshot"].degrade == "empty"
        assert usages["platform.platform_config.snapshot"].reason

    def test_seed_task_and_config_declarations(self) -> None:
        """内置任务种子新增待办超时扫描且归属 04_02；参数种子备注为正式口径。"""
        spec = builtin_spec_of("scan_workflow_task_timeouts")
        assert spec is not None
        assert spec.name == "待办超时提醒扫描"
        assert spec.handler == "bms_core.tasks.builtin:run_scan_workflow_task_timeouts"
        assert spec.cron == "* * * * *"
        assert "04_02" in spec.owner
        item = next(item for item in PLATFORM_CONFIG_DEFAULTS if item.config_key == "wf.task_timeout_days")
        assert item.value == "0"
        assert item.remark == "待办超时提醒天数（0=不启用）"
        assert "细化" not in item.remark

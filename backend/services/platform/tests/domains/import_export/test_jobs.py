"""导入作业处理器（Kiwi 3272）：源文件读取 / 全量原子写入 / 取消 / 错误明细。

作业体只做三件事：取源文件 → 解析预检 → 整批写入；任一环节的失败语义必须分档：

- 源文件不可读 → `failed` 且**不可重试**（重试也不会变好）；
- 存在非法行 → `failed` 且不可重试，错误明细逐行落 `sys_job_error`；
- 写入期异常 → `failed` 且整批回滚（savepoint），错误明细记一条批次级；
- 批次边界命中取消 → `canceled`（不是失败）。
"""

from __future__ import annotations

# pyright: reportPrivateUsage=false
# 理由：导入作业的私有装配助手（`_service_client` / `_config_source` / `_hasher` / `_storage`）只能直调覆盖。
from collections.abc import Callable

import pytest

from bms_core.audit.null import NullAuditCapturer
from bms_core.config.null import NullConfigSource
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.exceptions import NotFoundError
from bms_core.jobs.base import JobContext
from bms_core.storage.local import LocalObjectStorage
from bms_core.transfer.definition import ImportDefinitionRegistry
from bms_core.transfer.limits import ImportLimits
from bms_core.transfer.openpyxl import OpenpyxlImporter
from bms_core.transfer.source import ObjectStorageImportSourceStore
from bms_platform.domains.import_export.jobs import ImportExecuteJob, reset_platform_registry
from bms_platform.domains.import_export.services.imports import JOB_TYPE
from tests_support.cases import PlatformTenantSessionCase
from tests_support.import_export import RecordingImportDefinition, build_import_file
from tests_support.job import job_context

pytestmark = pytest.mark.kiwi_id(3272)


def _definitions_factory(definition: RecordingImportDefinition) -> Callable[..., ImportDefinitionRegistry]:
    """构造返回固定注册表的工厂（`definitions_factory` 只被零参 / 带参调用一次）。"""

    def _build(**kwargs: object) -> ImportDefinitionRegistry:
        del kwargs
        registry = ImportDefinitionRegistry()
        registry.register(definition)
        return registry

    return _build


class TestImportExecuteJob(PlatformTenantSessionCase):
    """导入作业。"""

    def store(self) -> ObjectStorageImportSourceStore:
        """源文件存储（根目录落用例临时目录）。"""
        return ObjectStorageImportSourceStore(LocalObjectStorage(root=self.workdir))

    def job(self, definition: RecordingImportDefinition, *, limits: ImportLimits | None = None) -> ImportExecuteJob:
        """构造导入作业（定义 / 导入器 / 存储 / 参数注入）。"""
        return ImportExecuteJob(
            definitions_factory=_definitions_factory(definition),
            importer=OpenpyxlImporter(),
            source_store=self.store(),
            config=NullConfigSource(),
            audit=NullAuditCapturer(),
            limits=limits if limits is not None else ImportLimits(),
        )

    async def _seed_source(self, rows: ConcurrentStableList[tuple[object, object]]) -> str:
        """把导入文件放进临时目录存储，返回源文件 key。"""
        key = f"imports/{self.ns.prefix}/source.xlsx"
        await self.store().put(key, build_import_file(rows))
        return key

    def _ctx(self, source_key: str, *, cancel: bool = False) -> JobContext:
        """构造作业上下文（负载与作业类型按真实导入作业口径）。"""
        flags = ConcurrentStableList[bool]((True,)) if cancel else ConcurrentStableList[bool]()
        return job_context(
            self.session,
            job_id=self.user_id(),
            job_type=JOB_TYPE,
            db_key="tenant_demo",
            payload=ConcurrentStableDict[str, object](
                {
                    "biz": "recorded",
                    "source_key": source_key,
                    "file_name": "source.xlsx",
                    "actor": None,
                    "tenant_code": None,
                }
            ),
            cancel_flag=flags,
        )

    async def test_platform_scope_uses_job_session(self) -> None:
        """平台库作业（菜单导入）用作业库会话构造定义，不另开平台只读会话。"""
        key = await self._seed_source(ConcurrentStableList([("a1", "甲")]))
        ctx = job_context(
            self.session,
            job_id=self.user_id(),
            job_type=JOB_TYPE,
            db_key="platform",
            payload=ConcurrentStableDict[str, object](
                {
                    "biz": "recorded",
                    "source_key": key,
                    "file_name": "s.xlsx",
                    "actor": None,
                    "tenant_code": None,
                    "db_scope": "platform",
                }
            ),
        )

        result = await self.job(RecordingImportDefinition()).run(ctx)

        assert result.status == "succeeded"

    def test_reset_platform_registry(self) -> None:
        """懒建注册表可重置（测试隔离入口）。"""
        reset_platform_registry()

    async def test_missing_source_fails_without_retry(self) -> None:
        """源文件不存在即失败、不可重试。"""
        ctx = self._ctx(f"imports/{self.ns.prefix}/absent.xlsx")

        result = await self.job(RecordingImportDefinition()).run(ctx)

        assert result.status == "failed"
        assert result.retryable is False
        assert "源文件" in result.message

    async def test_success_deletes_source_and_reports_progress(self) -> None:
        """正常导入：成功汇总、源文件被删、进度上报一次。"""
        key = await self._seed_source(ConcurrentStableList([("a1", "甲"), ("a2", "乙")]))
        progress = ConcurrentStableList[tuple[int, int | None]]()
        ctx = job_context(
            self.session,
            job_id=self.user_id(),
            job_type=JOB_TYPE,
            db_key="tenant_demo",
            payload=ConcurrentStableDict[str, object](
                {"biz": "recorded", "source_key": key, "file_name": "s.xlsx", "actor": None, "tenant_code": None}
            ),
            progress=progress,
        )

        result = await self.job(RecordingImportDefinition()).run(ctx)

        assert result.status == "succeeded"
        assert result.output is not None
        assert result.output["success_count"] == 2
        assert result.output["committed"] is True
        assert list(progress) == [(2, 2)]
        with pytest.raises(NotFoundError):
            await self.store().get(key)

    async def test_invalid_rows_write_error_details(self) -> None:
        """存在非法行：整批未导入，错误明细逐行写入上下文。"""
        key = await self._seed_source(ConcurrentStableList([("a1", "甲"), ("a2", "乙")]))
        errors = ConcurrentStableList[tuple[str, int | None, str | None, str | None]]()
        ctx = job_context(
            self.session,
            job_id=self.user_id(),
            job_type=JOB_TYPE,
            db_key="tenant_demo",
            payload=ConcurrentStableDict[str, object](
                {"biz": "recorded", "source_key": key, "file_name": "s.xlsx", "actor": None, "tenant_code": None}
            ),
            errors=errors,
        )
        definition = RecordingImportDefinition(fail_rows=ConcurrentStableFrozenList((3,)))

        result = await self.job(definition).run(ctx)

        assert result.status == "failed"
        assert result.retryable is False
        assert result.output is not None
        assert result.output["fail_count"] == 1
        assert [item[1] for item in errors] == [3]

    async def test_write_failure_rolls_back_batch(self) -> None:
        """写入期异常：整批回滚并记一条批次级错误。"""
        key = await self._seed_source(ConcurrentStableList([("a1", "甲"), ("a2", "乙")]))
        errors = ConcurrentStableList[tuple[str, int | None, str | None, str | None]]()
        ctx = job_context(
            self.session,
            job_id=self.user_id(),
            job_type=JOB_TYPE,
            db_key="tenant_demo",
            payload=ConcurrentStableDict[str, object](
                {"biz": "recorded", "source_key": key, "file_name": "s.xlsx", "actor": None, "tenant_code": None}
            ),
            errors=errors,
        )
        definition = RecordingImportDefinition(fail_at_row=3)

        result = await self.job(definition).run(ctx)

        assert result.status == "failed"
        assert result.output is not None
        assert result.output["blocked_count"] == 2
        assert [item[3] for item in errors] == ["batch"]
        assert list(definition.written) == [2]

    async def test_assembly_helpers(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """按配置解析服务间客户端 / 参数源 / 口令哈希 / 对象存储。"""
        import bms_platform.domains.import_export.jobs as jobs_module
        from bms_core.config.null import NullConfigSource
        from bms_core.core.config import get_settings
        from bms_core.core.exceptions import ServiceUnavailableError

        settings = get_settings()
        client = jobs_module._service_client(settings)
        source = jobs_module._config_source(settings, client)

        def _raise() -> object:
            raise ServiceUnavailableError("未启用（用例注入）")

        monkeypatch.setattr(jobs_module, "build_service_client", _raise)
        degraded = jobs_module._config_source(settings, jobs_module._service_client(settings))

        assert source is not None
        assert isinstance(degraded, NullConfigSource)
        assert jobs_module._hasher(settings) is not None
        assert jobs_module._storage(settings) is not None

    async def test_platform_registry_reuses_cached_instance(self) -> None:
        """平台库注册表懒建一次即复用（第二次调用命中缓存分支）。"""
        import bms_platform.domains.import_export.jobs as jobs_module

        reset_platform_registry()
        first = jobs_module._platform_registry()
        second = jobs_module._platform_registry()

        assert second is first
        reset_platform_registry()

    async def test_cancel_at_batch_boundary(self) -> None:
        """批次边界命中取消转 `canceled`。"""
        key = await self._seed_source(ConcurrentStableList([("a1", "甲"), ("a2", "乙")]))

        result = await self.job(RecordingImportDefinition(), limits=ImportLimits(batch_size=1)).run(
            self._ctx(key, cancel=True)
        )

        assert result.status == "canceled"

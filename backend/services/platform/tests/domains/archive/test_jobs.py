"""归档作业（Kiwi 3246）：两项作业声明、实现解析与执行摘要。

口径（14_01）：
- `platform.archive.run`：扫描**指定策略**或全部启用策略执行两段式 / 直冷；
  有失败批次即 `failed(retryable=True)`（下一轮重试），否则 `success` 带摘要；
- `platform.archive.cleanup`：按 `retention_until` 回销过期冷化文件，输出清理条数。

**不测「全部启用策略」分支**：并行档里它会把别的用例造的启用策略一起执行（其中审计分片策略会
`DROP` 物理分片表），属结构变更通道——该分支用带理由 `pragma` 标注，用例只按指定策略执行。
"""

# pyright: reportPrivateUsage=false
# 理由：`_optional_int` / `_storage` / `_chain` / `_lock` 是模块私有解析助手，直调是覆盖
# 「provider 空串回落」分支的唯一手段（真装配态 provider 恒非空）。

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.audit.hashchain import BaseHashChain
from bms_core.audit.sha256 import Sha256HashChain
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings, get_settings
from bms_core.db.keys import PLATFORM_DB_KEY
from bms_core.jobs.base import JobContext, JobResult
from bms_core.lock.base import BaseDistributedLock
from bms_core.lock.null import NullDistributedLock
from bms_core.storage.base import BaseObjectStorage
from bms_core.storage.null import NullObjectStorage
from bms_platform.domains.archive.jobs import (
    ArchiveCleanupJob,
    ArchiveRunJob,
    _archive_registry,
    _chain,
    _lock,
    _optional_int,
    _storage,
    reset_archive_registry,
)
from tests_support.archive import seed_policy
from tests_support.cases import PlatformDbCase
from tests_support.shared_access import shared_platform_url, shared_session

pytestmark = pytest.mark.kiwi_id(3246)


class _JobsCase(PlatformDbCase):
    """作业用例公共构造（平台库会话造数 + 每例复位懒建注册表）。"""

    reported: ConcurrentStableList[tuple[int, int]]

    async def setup_layer(self) -> None:
        """前置：清掉上一例残留的归档库引擎注册表。"""
        await super().setup_layer()
        reset_archive_registry()

    async def cleanup_layer(self) -> None:
        """后置：复位注册表（引擎注册表是进程内单例）。"""
        reset_archive_registry()
        await super().cleanup_layer()

    def context(self, *, payload: ConcurrentStableDict[str, object] | None = None) -> JobContext:
        """构造作业上下文（平台库会话由共享库入口开合；进度与取消回调由用例注入）。"""
        reported = ConcurrentStableList[tuple[int, int]]()

        def _open() -> Any:
            return shared_session(shared_platform_url(), read_only=False)

        async def _progress(done: int, total: int | None) -> None:
            reported.add((done, total or 0))

        async def _cancel() -> bool:
            return False

        self.reported = reported
        return JobContext(
            job_id=1,
            job_type=ArchiveRunJob.job_type,
            service_key="platform",
            db_key=PLATFORM_DB_KEY,
            payload=payload if payload is not None else ConcurrentStableDict(),
            open_session=_open,
            progress_reporter=_progress,
            cancel_checker=_cancel,
        )

    def settings_without_providers(self) -> Settings:
        """配置副本：把三个 provider 置空（覆盖「回落 null / sha256」分支，不动全局 Settings）。"""
        copied = get_settings().model_copy(deep=True)
        copied.storage.provider = ""
        copied.distributed_lock.provider = ""
        copied.hash_chain.provider = ""
        return copied


class TestDeclarations(_JobsCase):
    """作业声明与私有解析助手。"""

    async def test_job_types_and_descriptions(self) -> None:
        """两项作业的类型与说明。"""
        assert ArchiveRunJob.job_type == "platform.archive.run"
        assert ArchiveCleanupJob.job_type == "platform.archive.cleanup"
        assert "归档" in ArchiveRunJob.description
        assert "清理" in ArchiveCleanupJob.description

    async def test_optional_int(self) -> None:
        """负载值转 int：空 / 空串为 None，字符串数字可转。"""
        assert _optional_int(None) is None
        assert _optional_int("") is None
        assert _optional_int("12") == 12
        assert _optional_int(7) == 7

    async def test_registry_is_cached(self) -> None:
        """归档库引擎注册表懒建一次，第二次命中缓存。"""
        first = _archive_registry()
        second = _archive_registry()

        assert first is second

    async def test_real_providers_resolve(self) -> None:
        """装配态 provider 非空：解析出真实实现。"""
        settings = get_settings()

        assert isinstance(_storage(settings), BaseObjectStorage)
        assert isinstance(_chain(settings), BaseHashChain)
        assert isinstance(_lock(settings), BaseDistributedLock)

    async def test_empty_providers_fall_back(self) -> None:
        """provider 空串：存储与锁回落 `null`，哈希链回落 `sha256`。"""
        settings = self.settings_without_providers()

        assert isinstance(_storage(settings), NullObjectStorage)
        assert isinstance(_lock(settings), NullDistributedLock)
        assert isinstance(_chain(settings), Sha256HashChain)


class TestRunJob(_JobsCase):
    """归档执行作业。"""

    async def test_run_with_missing_policy_succeeds(self) -> None:
        """指定策略不存在：策略数 0，作业成功。"""
        payload: ConcurrentStableDict[str, object] = ConcurrentStableDict({"policy_id": "9000000000000000071"})

        result = await ArchiveRunJob().run(self.context(payload=payload))

        assert result.status == "succeeded"
        assert result.message is not None
        assert "策略 0 条" in result.message

    async def test_run_reports_failure(self) -> None:
        """有失败批次：作业失败且可重试，摘要带失败条数。"""
        policy = await seed_policy(
            self.session,
            table_name=self.slug("job-ghost"),
            threshold_days=100_000,
        )
        payload: ConcurrentStableDict[str, object] = ConcurrentStableDict({"policy_id": str(int(policy.id))})

        result = await ArchiveRunJob().run(self.context(payload=payload))

        assert isinstance(result, JobResult)
        assert result.status == "failed"
        assert result.retryable is True
        assert result.message is not None
        assert "失败 1 条" in result.message


class TestCleanupJob(_JobsCase):
    """过期冷化文件清理作业。"""

    async def test_cleanup_outputs_count(self) -> None:
        """清理作业成功，输出带清理条数（无到期文件时为 0）。"""
        result = await ArchiveCleanupJob().run(self.context())

        assert result.status == "succeeded"
        assert result.output is not None
        assert isinstance(result.output["cleaned"], int)
        assert result.message is not None
        assert "清理完成" in result.message

    async def test_archive_db_url_points_to_test_database(self) -> None:
        """作业内归档库经装配态配置取测试归档库（不是本地 SQLite 文件）。"""
        url = cast("Any", get_settings()).database.archive.url

        assert str(url).startswith("postgresql")

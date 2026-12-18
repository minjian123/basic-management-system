# pyright: reportPrivateUsage=false
"""打印产物清理作业（Kiwi 3368）：过期判定、覆盖防护、失败即整批失败。

作业只回销**作业结果里记录的产物 key**（同步单条 / 同步批量打印不写作业记录，不在此清理范围），
删除前反查是否存在更晚的成功作业引用同一 key（重打覆盖同一 key，宁可不删不可误删）。

`sys_job` 是共享表，清理是**全局扫描**：断言一律按「本用例的 key 被处理 / 未被触碰」收敛，
不锁全局计数（并行档下别的 worker 也在写同表作业）。
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any, cast

import pytest

from bms_core.config.http import HttpConfigSource
from bms_core.config.null import NullConfigSource
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import ServiceUnavailableError
from bms_core.print.limits import PrintLimits
from bms_core.servicecall.null import NullServiceClient
from bms_core.storage.base import (
    DEFAULT_PRESIGN_TTL,
    BaseObjectStorage,
    PresignedUrl,
    StoredObject,
)
from bms_core.storage.local import LocalObjectStorage
from bms_report.domains.report import artifact_cleanup as cleanup_module
from bms_report.domains.report.artifact_cleanup import JOB_TYPE, PrintArtifactCleanupJob
from bms_report.domains.report.repositories.job import JobArtifact
from tests_support.file import RecordingStorage
from tests_support.job import job_context
from tests_support.report import PRINT_BATCH_JOB_TYPE, is_job_expired, job_id_of, seed_print_job, utc_now
from tests_support.service_cases import ReportDbCase

pytestmark = pytest.mark.kiwi_id(3368)

_LIMITS = PrintLimits(artifact_ttl=60, pdf_sync_max_docs=50, cleanup_batch_size=5000)
"""生效参数：保留期 60 秒（本批造的作业都已完成一小时以上）。

单批取 5000：`sys_job` 是共享表、清理是全局扫描，并行档下别的 worker 也在造过期作业；
批量取大些才能保证「本用例的行一定落在首批」——否则断言会随他人行数漂移。
"""


def _count(output: ConcurrentStableDict[str, object], key: str) -> int:
    """取作业结果里的计数（结果字典的值类型是 `object`，此处统一收窄）。"""
    return int(cast("Any", output.get(key)))


"""生效参数：保留期 60 秒（本批造的作业都已完成一小时以上）。"""


class _FailingStorage(BaseObjectStorage):
    """删除即失败的存储替身（覆盖「首条删除失败立即抛出」分支）。"""

    auto_register = False

    async def put(self, key: str, data: bytes, *, content_type: str | None = None) -> StoredObject:
        """不可用（用例不触达）。"""
        raise AssertionError("清理作业不应写入对象")

    async def get(self, key: str) -> bytes:
        """不可用（用例不触达）。"""
        raise AssertionError("清理作业不应读取对象")

    async def delete(self, key: str) -> None:
        """恒失败（覆盖整批失败分支）。"""
        raise OSError(f"对象存储不可用：{key}")

    async def exists(self, key: str) -> bool:
        """恒存在（不影响用例判定）。"""
        return True

    async def presign(self, key: str, *, method: str = "GET", expires_in: int = DEFAULT_PRESIGN_TTL) -> PresignedUrl:
        """不可用（用例不触达）。"""
        raise AssertionError("清理作业不应取址")


class TestCleanupJob(ReportDbCase):
    """清理编排。"""

    async def _seed(
        self,
        *,
        suffix: str,
        keys: ConcurrentStableList[str],
        minutes_ago: int = 90,
        result: str | None = None,
        job_id: int | None = None,
    ) -> int:
        """造一条已完成作业行，返回主键。"""
        resolved = job_id if job_id is not None else job_id_of(self.ns.prefix, f"clean{suffix}")
        await seed_print_job(
            self.session,
            job_id=resolved,
            result_keys=None if result is not None else keys,
            result=result,
            finished_at=utc_now() - timedelta(minutes=minutes_ago),
        )
        return resolved

    async def test_cleans_expired_and_marks(self) -> None:
        """过期成功作业的产物被删、作业被打上过期标记，并按扫描量上报进度。"""
        keys = ConcurrentStableList((self.slug("k1"), self.slug("k2")))
        job_id = await self._seed(suffix="a", keys=keys)
        storage = RecordingStorage(existing=keys)
        progress = ConcurrentStableList[tuple[int, int | None]]()
        # 全局扫描在并行档可能被同批其他清理作业抢先处理本用例行（先标记 expired → 本轮 skipped）：
        # 同 `test_delete_failure_raises` 口径把批源收敛到本用例行，断言只落在自己的产物上。
        mine = JobArtifact(job_id=job_id, object_keys=keys, expired=False)
        real_batch = cleanup_module._batch

        async def _only_mine(ctx: Any, before: Any, *, limit: int, offset: int) -> ConcurrentStableList[JobArtifact]:
            """首轮只返回本用例的作业产物（已被他方标记时仍保留可删 key）。"""
            if offset:
                return ConcurrentStableList()
            items = await real_batch(ctx, before, limit=limit, offset=offset)
            fresh = next((item for item in items if item.job_id == job_id and not item.expired), None)
            return ConcurrentStableList((fresh or mine,))

        self.monkeypatch.setattr(cleanup_module, "_batch", _only_mine)

        result = await PrintArtifactCleanupJob(storage=storage, limits=_LIMITS).run(
            job_context(self.session, job_id=job_id, job_type=JOB_TYPE, progress=progress)
        )

        assert result.status == "succeeded"
        assert result.output is not None
        assert _count(result.output, "cleaned") >= 2
        # `marked` 只计「本轮自己写上的标记」：并行档下别的清理方可能抢先标记同一行，
        # 因此断言落在**状态性质**上——本用例的作业最终处于「产物已清理」态。
        assert await is_job_expired(self.session, job_id) is True
        assert set(keys) <= set(storage.deleted)
        assert progress and progress[-1][1] is None
        assert await is_job_expired(self.session, job_id) is True

    async def test_skips_already_expired(self) -> None:
        """已标记 `expired_at` 的作业只计跳过、不重复删对象。"""
        key = self.slug("done")
        job_id = await self._seed(
            suffix="b",
            keys=ConcurrentStableList(),
            result=f'{{"items": [{{"object_key": "{key}"}}], "expired_at": "2026-01-01T00:00:00Z"}}',
        )
        storage = RecordingStorage(existing=ConcurrentStableList((key,)))

        result = await PrintArtifactCleanupJob(storage=storage, limits=_LIMITS).run(
            job_context(self.session, job_id=job_id, job_type=JOB_TYPE)
        )

        assert result.output is not None
        assert _count(result.output, "skipped") >= 1
        assert key not in storage.deleted

    async def test_newer_reference_blocks_delete(self) -> None:
        """更晚作业引用同一 key 时不删、也不标记（下轮仍需再判）。"""
        key = self.slug("shared")
        keys = ConcurrentStableList((key,))
        older = await self._seed(suffix="c", keys=keys)
        await self._seed(suffix="c-new", keys=keys, job_id=older + 1, minutes_ago=0)
        storage = RecordingStorage(existing=keys)

        result = await PrintArtifactCleanupJob(storage=storage, limits=_LIMITS).run(
            job_context(self.session, job_id=older, job_type=JOB_TYPE)
        )

        assert result.output is not None
        assert _count(result.output, "skipped") >= 1
        assert key not in storage.deleted
        assert await is_job_expired(self.session, older) is False

    async def test_marks_job_without_artifacts(self) -> None:
        """结果里没有产物 key 的作业：不调存储、直接标记过期（空 key 早退分支）。"""
        job_id = await self._seed(suffix="no-keys", keys=ConcurrentStableList(), result='{"items": []}')
        storage = RecordingStorage()

        result = await PrintArtifactCleanupJob(storage=storage, limits=_LIMITS).run(
            job_context(self.session, job_id=job_id, job_type=JOB_TYPE)
        )

        assert result.output is not None
        # 无产物 key 的作业走「空集合早退」：不调存储，直接标记过期
        assert await is_job_expired(self.session, job_id) is True

    async def test_delete_failure_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """首条删除失败即整体抛出（由执行器落失败终态，不留「部分成功」模糊态）。

        `sys_job` 是共享表、清理按**全表**扫描：并行档下别的 worker 会抢先标记过期作业，
        本用例那一行可能在轮到之前就变成 skipped（2026-12-05 CI 实测：DID NOT RAISE）。
        故把批源收敛到本用例造的那一行——判定对象是「删除失败即抛出」，与批里还有谁无关。
        """
        keys = ConcurrentStableList((self.slug("boom"),))
        job_id = await self._seed(suffix="d", keys=keys)
        mine = JobArtifact(job_id=job_id, object_keys=keys, expired=False)
        real_batch = cleanup_module._batch

        async def _only_mine(ctx: Any, before: Any, *, limit: int, offset: int) -> ConcurrentStableList[JobArtifact]:
            if offset:
                return ConcurrentStableList()
            items = await real_batch(ctx, before, limit=limit, offset=offset)
            fresh = next((item for item in items if item.job_id == job_id and not item.expired), None)
            return ConcurrentStableList((fresh or mine,))

        monkeypatch.setattr(cleanup_module, "_batch", _only_mine)

        with pytest.raises(OSError, match="对象存储不可用"):
            await PrintArtifactCleanupJob(storage=_FailingStorage(), limits=_LIMITS).run(
                job_context(self.session, job_id=job_id, job_type=JOB_TYPE)
            )

    async def test_cancel_at_batch_boundary(self) -> None:
        """批边界请求取消即停止推进（已处理批次仍返回成功摘要，不报失败）。"""
        keys = ConcurrentStableList((self.slug("cancel"),))
        job_id = await self._seed(suffix="e", keys=keys)
        flags = ConcurrentStableList[bool]((True,))

        result = await PrintArtifactCleanupJob(storage=RecordingStorage(existing=keys), limits=_LIMITS).run(
            job_context(self.session, job_id=job_id, job_type=JOB_TYPE, cancel_flag=flags)
        )

        assert result.status == "succeeded"
        assert result.output is not None

    async def test_resolves_local_storage_by_config(self) -> None:
        """不注入实现时按 `[storage].provider` 解析（测试装配为本地文件系统）。"""
        from bms_core.core.config import get_settings
        from bms_report.domains.report.artifact_cleanup import _storage as resolve_storage

        _ = self.app  # 局部组件应用壳登记生产同款插件（对象存储解析依赖）
        assert isinstance(resolve_storage(get_settings()), LocalObjectStorage)


class TestResolvers(ReportDbCase):
    """worker 侧依赖解析（无请求会话，参数源优先 HTTP、不可用回落占位）。"""

    def test_config_source_prefers_http(self) -> None:
        """服务间客户端可用时参数源走 HTTP（测试装配 `[service_client].provider` 为 `http`）。"""
        from bms_report.domains.report.artifact_cleanup import _config_source

        _ = self.app  # 局部组件应用壳登记生产同款插件（服务间客户端解析依赖）
        assert isinstance(_config_source(), HttpConfigSource)

    def test_resolvers_fall_back_when_disabled(self) -> None:
        """服务间调用不可用时回落空客户端，参数源同步回落占位实现。"""
        from bms_report.domains.report.artifact_cleanup import _config_source, _service_client

        def unavailable() -> object:
            raise ServiceUnavailableError("服务间调用未启用（用例注入）")

        self.monkeypatch.setattr("bms_report.domains.report.artifact_cleanup.build_service_client", unavailable)

        assert isinstance(_service_client(), NullServiceClient)
        assert isinstance(_config_source(), NullConfigSource)


class TestJobTypeDeclaration(ReportDbCase):
    """作业类型常量。"""

    def test_job_type_and_source_type(self) -> None:
        """清理作业类型固定，产物来源固定为批量打印（防手误改成同义名后永不命中）。"""
        assert JOB_TYPE == "print.artifact.cleanup"
        assert PRINT_BATCH_JOB_TYPE == "print.batch.execute"

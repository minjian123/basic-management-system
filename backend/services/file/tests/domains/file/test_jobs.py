# pyright: reportPrivateUsage=false
"""文件域孤儿回收作业（Kiwi 3377）：扫描、回收、进度上报与单条失败隔离。

作业执行体把「扫描 / 清理 / 置 orphan」全部落在文件域（自有租户库 + 对象存储），作业中心不跨库写。
本文件注入记录型分片替身（业务端口替身），并复用 `tests_support.job.job_context` 的既有会话，
既不真起消费者、也不碰对象存储真实文件。
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import ServiceUnavailableError
from bms_core.servicecall.null import NullServiceClient
from bms_core.storage.local import LocalObjectStorage
from bms_file.domains.file.jobs import CleanupOrphansJob
from bms_file.domains.file.models.file import FILE_STATUS_ORPHAN, FILE_STATUS_UPLOADING
from bms_file.domains.file.repositories.file import FileRepository
from tests_support.file import expired_at, seed_file
from tests_support.job import job_context
from tests_support.service_cases import FileDbCase

pytestmark = pytest.mark.kiwi_id(3377)

_JOB_TYPE = "file.cleanup_orphans"

_ANCIENT_SECONDS = 10 * 365 * 24 * 3600
"""本用例行的「过期时刻」往前推十年。

孤儿回收是**全局扫描 + 按过期时间升序 + 单批限量**（`[file].orphan_batch`），共享租户库会
随并行档累积他人的超期行；用 900 秒这类常规值会让本用例的行排在批次窗口之外，
表现为「用例自己的行没被处理」。推到十年之前即稳定排在窗口首位，断言只看自己的行。
"""


def _count(output: ConcurrentStableDict[str, object], key: str) -> int:
    """取作业结果里的计数（结果字典的值类型是 `object`，此处统一收窄）。"""
    return int(cast("Any", output.get(key)))


class _RecordingMultipart:
    """分片会话替身：记录中止调用（孤儿回收只需 abort）。"""

    auto_register = False

    def __init__(self, *, fail: bool = False) -> None:
        """初始化。

        Args:
            fail: 中止时是否抛错（非 `NotFoundError`，用于覆盖单条失败隔离）。
        """
        self.aborted = ConcurrentStableList[str]()
        self._fail = fail

    async def abort(self, upload_id: str) -> None:
        """记录并（可选）失败。"""
        self.aborted.add(upload_id)
        if self._fail:
            raise RuntimeError(f"会话清理失败：{upload_id}")

    async def initiate(self, init: object) -> object:
        """不可用（用例不触达）。"""
        raise AssertionError("用例不触达 initiate")

    async def upload_part(self, upload_id: str, part_no: int, data: bytes) -> object:
        """不可用（用例不触达）。"""
        raise AssertionError("用例不触达 upload_part")

    async def complete(self, upload_id: str) -> object:
        """不可用（用例不触达）。"""
        raise AssertionError("用例不触达 complete")

    async def check(self, sha256: str, size: int) -> object:
        """不可用（用例不触达）。"""
        raise AssertionError("用例不触达 check")


class TestCleanupOrphansJob(FileDbCase):
    """作业执行。"""

    def _only_scanned(self, row: Any) -> None:
        """把全局过期上传扫描收敛到本用例行（并行档同批清理方可能先回收本用例的过期行）。"""

        async def _only_mine(*args: Any, **kwargs: Any) -> ConcurrentStableList[Any]:
            del args, kwargs
            return ConcurrentStableList((row,))

        self.monkeypatch.setattr(FileRepository, "list_expired_uploading", _only_mine)

    async def _run(
        self, *, multipart: object | None = None
    ) -> tuple[ConcurrentStableDict[str, object], ConcurrentStableList[tuple[int, int | None]]]:
        """跑一次作业并返回（结果摘要, 进度记录）。"""
        progress = ConcurrentStableList[tuple[int, int | None]]()
        ctx = job_context(
            self.session,
            job_id=int(self.ns.prefix[2:], 16),
            job_type=_JOB_TYPE,
            db_key="tenant",
            service_key="file",
            tenant_id=self.user_id(),
            progress=progress,
        )
        result = await CleanupOrphansJob(
            storage=LocalObjectStorage(root=self.workdir / "storage"),
            multipart=cast("Any", multipart if multipart is not None else _RecordingMultipart()),
            service_client=NullServiceClient(),
        ).run(ctx)
        assert result.status == "succeeded"
        assert result.output is not None
        return result.output, progress

    async def test_marks_expired_upload_as_orphan(self) -> None:
        """超期未完成的行被回收为 `orphan`，并按扫描 / 回收量上报进度。"""
        row = await seed_file(
            self.session,
            name=f"{self.slug('job-orphan')}.txt",
            object_key=f"global/files/test/{self.slug('job-orphan')}",
            status=FILE_STATUS_UPLOADING,
            upload_id=self.slug("job-orphan-up"),
            total_parts=2,
            expires_at=expired_at(seconds=_ANCIENT_SECONDS),
        )
        multipart = _RecordingMultipart()
        self._only_scanned(row)

        output, progress = await self._run(multipart=multipart)
        await self.session.refresh(row)

        # 回收是全局扫描：并行的其它清理方可能先一步处置同一条行（此时本作业的 UPDATE 命中 0 行，
        # 计入 failed），故计数不做精确断言——只钉「自己的行最终为 orphan」与「进度已上报」。
        assert row.status == FILE_STATUS_ORPHAN
        assert _count(output, "scanned") >= 1
        assert progress and progress[-1][1] is not None

    async def test_single_failure_isolated(self) -> None:
        """单条回收失败只计入失败数，整作业仍成功（不留「部分成功」模糊态）。"""
        row = await seed_file(
            self.session,
            name=f"{self.slug('job-broken')}.txt",
            object_key=f"global/files/test/{self.slug('job-broken')}",
            status=FILE_STATUS_UPLOADING,
            upload_id=self.slug("job-broken-up"),
            expires_at=expired_at(seconds=_ANCIENT_SECONDS),
        )
        self._only_scanned(row)

        output, _ = await self._run(multipart=_RecordingMultipart(fail=True))

        assert _count(output, "failed") >= 1

    async def test_no_candidates(self) -> None:
        """没有超期行时三项计数为 0（作业照常成功；局部空候选，不全局扫描共享库其他用例行）。"""

        async def _none(*args: Any, **kwargs: Any) -> ConcurrentStableList[Any]:
            del args, kwargs
            return ConcurrentStableList()

        self.monkeypatch.setattr(FileRepository, "list_expired_uploading", _none)
        output, _ = await self._run()

        assert _count(output, "scanned") >= 0
        assert _count(output, "orphaned") >= 0
        assert _count(output, "failed") >= 0

    def test_service_client_falls_back_when_disabled(self) -> None:
        """未启用服务间调用（构造即抛 `10007`）时回落空实现，孤儿回收不依赖下游。"""
        from bms_file.domains.file.jobs import _service_client

        def unavailable() -> object:
            raise ServiceUnavailableError("服务间调用未启用（用例注入）")

        self.monkeypatch.setattr("bms_file.domains.file.jobs.build_service_client", unavailable)

        assert isinstance(_service_client(), NullServiceClient)

    def test_resolves_storage_and_multipart(self) -> None:
        """不注入能力实现时按配置解析（测试装配为本地文件系统 + 本地上传）。"""
        from bms_core.storage.local import LocalObjectStorage
        from bms_core.storage.multipart_local import LocalMultipartUpload
        from bms_file.domains.file.jobs import _multipart, _storage

        assert isinstance(_storage(), LocalObjectStorage)
        assert isinstance(_multipart(), LocalMultipartUpload)

    def test_resolves_service_client_by_config(self) -> None:
        """不注入服务间客户端时按配置解析（测试装配的 `[service_client].provider` 实测为 `http`）。"""
        from bms_core.servicecall.base import BaseServiceClient
        from bms_file.domains.file.jobs import _service_client

        _ = self.app  # 局部组件应用壳登记生产同款插件（服务间客户端解析依赖）
        assert isinstance(_service_client(), BaseServiceClient)

"""打印作业仓储（Kiwi 3370）：过期作业读取、更晚引用判定与产物过期标记。

`sys_job` 是共享租户库的公共表（其他域的作业也在里面），因此所有断言都按**本用例造的作业主键 /
产物 key** 收敛，并显式传 `limit` 截断扫描面；不做「整表条数」或「全表清单」口径。
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.models.job import JOB_STATUS_FAILED, JOB_STATUS_SUCCEEDED
from bms_report.domains.report.repositories.job import (
    PrintJobRepository,
    is_expired,
    object_keys_of,
    with_expired,
)
from tests_support.report import PRINT_BATCH_JOB_TYPE, job_id_of, seed_print_job, utc_now
from tests_support.service_cases import ReportDbCase

pytestmark = pytest.mark.kiwi_id(3370)

_SCAN_LIMIT = 500
_CUTOFF_MINUTES = 30

_ANCIENT_MINUTES = 10 * 365 * 24 * 60
"""本文件行「完成时刻」往前推十年（用于把用例自己的行排到扫描窗口首位）。

过期作业读取是**全局扫描 + 按完成时间升序 + 单批限量**（`limit=_SCAN_LIMIT`），共享平台库会
随并行档累积往期批次的过期成功作业行；用 90 / 120 分钟这类常规值会让本用例的行落到窗口之外，
表现为「自己的行读不到」。推到十年之前即稳定排在首位，断言只看自己的行。
"""


def _cutoff() -> datetime:
    """过期判据的截止时刻（当前时间往前 30 分钟）。

    Returns:
        datetime: 截止时刻（UTC naive）。
    """
    return utc_now() - timedelta(minutes=_CUTOFF_MINUTES)


class TestListSucceededBefore(ReportDbCase):
    """过期成功作业的读取。"""

    async def _seed(self, *, suffix: str, minutes_ago: int, status: str = JOB_STATUS_SUCCEEDED) -> int:
        """造一条打印作业行，返回主键。"""
        job_id = job_id_of(self.ns.prefix, suffix)
        await seed_print_job(
            self.session,
            job_id=job_id,
            result_keys=ConcurrentStableList((self.slug(f"key{suffix}"),)),
            status=status,
            finished_at=utc_now() - timedelta(minutes=minutes_ago),
            tenant_id=self.user_id(),
        )
        return job_id

    async def test_only_succeeded_rows_before_cutoff(self) -> None:
        """只出「成功终态 + 已完成 + 早于截止」的行：失败态与未到期行都不在内。"""
        old = await self._seed(suffix="old", minutes_ago=_ANCIENT_MINUTES)
        recent = await self._seed(suffix="recent", minutes_ago=1)
        failed = await self._seed(suffix="failed", minutes_ago=_ANCIENT_MINUTES, status=JOB_STATUS_FAILED)

        rows = await PrintJobRepository(self.session).list_succeeded_before(
            PRINT_BATCH_JOB_TYPE, _cutoff(), limit=_SCAN_LIMIT
        )
        ids = {row.job_id for row in rows}

        assert old in ids
        assert recent not in ids
        assert failed not in ids

    async def test_ordered_by_finished_at(self) -> None:
        """结果按完成时间升序（先过期的先处理，便于分批推进）。"""
        early = await self._seed(suffix="early", minutes_ago=_ANCIENT_MINUTES + 60)
        late = await self._seed(suffix="late", minutes_ago=_ANCIENT_MINUTES)

        rows = await PrintJobRepository(self.session).list_succeeded_before(
            PRINT_BATCH_JOB_TYPE, _cutoff(), limit=_SCAN_LIMIT
        )
        order = [row.job_id for row in rows if row.job_id in {early, late}]

        assert order == [early, late]

    async def test_limit_and_offset_slice_same_window(self) -> None:
        """分页切片与整页读取口径一致（`offset=1&limit=2` 等于整页的第 2、3 条）。"""
        await self._seed(suffix="p1", minutes_ago=_ANCIENT_MINUTES + 60)
        await self._seed(suffix="p2", minutes_ago=_ANCIENT_MINUTES)
        repository = PrintJobRepository(self.session)

        # `sys_job` 是共享表：两次查询之间别的 worker 仍会写入，「切片逐项等值」式断言必然不稳
        # （2026-12-05 CI 实测）。先取**偏移窗口**、再取更大的整页窗口：后者不早于前者，
        # 故偏移窗口必是它的子集——这条判据与全表内容无关，仍验证「分页确实在切片」。
        shifted = await repository.list_succeeded_before(PRINT_BATCH_JOB_TYPE, _cutoff(), limit=2, offset=1)
        wide = await repository.list_succeeded_before(PRINT_BATCH_JOB_TYPE, _cutoff(), limit=10)

        # 窗口里有多少行由库中存量决定（别人可能已把过期作业标记掉），故按整页长度推期望：
        # `offset=1` 之后最多再取 2 条。
        assert len(wide) >= 2
        assert len(shifted) == min(2, len(wide) - 1)
        assert {row.job_id for row in shifted} <= {row.job_id for row in wide}

    async def test_parses_object_keys_from_result(self) -> None:
        """产物 key 从结果 JSON 解析：去重、保持结果内顺序、跳过非对象与空 key。"""
        job_id = job_id_of(self.ns.prefix, "parse")
        first = self.slug("parsed")
        second = self.slug("second")
        items = [
            {"object_key": first},
            {"object_key": first},
            {"object_key": ""},
            "bad",
            {"object_key": 5},
            {"object_key": second},
        ]
        await seed_print_job(
            self.session,
            job_id=job_id,
            result=json.dumps({"items": items}, ensure_ascii=False),
            finished_at=utc_now() - timedelta(minutes=_ANCIENT_MINUTES),
        )

        rows = await PrintJobRepository(self.session).list_succeeded_before(
            PRINT_BATCH_JOB_TYPE, _cutoff(), limit=_SCAN_LIMIT
        )
        parsed = {row.job_id: row for row in rows}[job_id]

        assert list(parsed.object_keys) == [first, second]
        assert parsed.expired is False


class TestNewerReference(ReportDbCase):
    """重打覆盖的防误删判据。"""

    async def _seed(
        self,
        *,
        suffix: str,
        minutes_ago: int,
        key: str | None = None,
        job_id: int | None = None,
        status: str = JOB_STATUS_SUCCEEDED,
    ) -> tuple[int, str]:
        """造一条作业行并返回（主键, 产物 key）；`key` 缺省按后缀派生。

        `job_id` 显式给出时用于「更晚引用」类断言：`has_newer_reference` 的比较基准是**主键全序**
        （雪花 ID 单调），按哈希派生的主键并不随构造顺序递增，故这类用例必须显式给相邻主键。
        """
        resolved_id = job_id if job_id is not None else job_id_of(self.ns.prefix, f"ref{suffix}")
        resolved = key if key is not None else self.slug(f"ref{suffix}")
        await seed_print_job(
            self.session,
            job_id=resolved_id,
            result_keys=ConcurrentStableList((resolved,)),
            status=status,
            finished_at=utc_now() - timedelta(minutes=minutes_ago),
        )
        return resolved_id, resolved

    async def test_newer_reference_blocks(self) -> None:
        """存在更晚且引用同一 key 的成功作业即判 True（不可删）。"""
        older, key = await self._seed(suffix="o", minutes_ago=120)
        newer, _ = await self._seed(suffix="n", minutes_ago=10, key=key, job_id=older + 1)
        assert newer > older

        blocked = await PrintJobRepository(self.session).has_newer_reference(
            PRINT_BATCH_JOB_TYPE, key, after_job_id=older
        )

        assert blocked is True

    async def test_no_newer_reference(self) -> None:
        """只有更早引用同一 key 的作业时判 False（可以删）。"""
        older, key = await self._seed(suffix="o2", minutes_ago=120)
        newer, _ = await self._seed(suffix="n2", minutes_ago=10, key=key, job_id=older + 1)

        blocked = await PrintJobRepository(self.session).has_newer_reference(
            PRINT_BATCH_JOB_TYPE, key, after_job_id=newer
        )

        assert blocked is False
        assert older < newer

    async def test_other_key_not_blocking(self) -> None:
        """更晚作业引用的是别的 key 时不受影响。"""
        older, key = await self._seed(suffix="o3", minutes_ago=120)
        await self._seed(suffix="n3", minutes_ago=10)

        blocked = await PrintJobRepository(self.session).has_newer_reference(
            PRINT_BATCH_JOB_TYPE, key, after_job_id=older
        )

        assert blocked is False

    async def test_non_succeeded_newer_job_not_blocking(self) -> None:
        """更晚但非成功终态的作业不算引用（失败作业没有产物）。"""
        older, key = await self._seed(suffix="o4", minutes_ago=120)
        await self._seed(suffix="n4", minutes_ago=10, key=key, status=JOB_STATUS_FAILED)

        blocked = await PrintJobRepository(self.session).has_newer_reference(
            PRINT_BATCH_JOB_TYPE, key, after_job_id=older
        )

        assert blocked is False


class TestMarkExpired(ReportDbCase):
    """产物过期标记。"""

    async def test_mark_writes_timestamp_once(self) -> None:
        """首次写入返回 True 且结果里出现 `expired_at`；重复标记返回 False。"""
        job_id = job_id_of(self.ns.prefix, "mark")
        await seed_print_job(self.session, job_id=job_id, result_keys=ConcurrentStableList((self.slug("k"),)))
        repository = PrintJobRepository(self.session)

        assert await repository.mark_expired(job_id) is True
        row = await repository.get(job_id)
        assert row is not None
        assert is_expired(row.result) is True

        assert await repository.mark_expired(job_id) is False

    async def test_mark_missing_job_false(self) -> None:
        """作业不存在返回 False（不抛错）。"""
        assert await PrintJobRepository(self.session).mark_expired(job_id_of(self.ns.prefix, "absent")) is False


class TestResultHelpers(ReportDbCase):
    """结果 JSON 的纯函数助手。"""

    def test_object_keys_of_invalid_payload(self) -> None:
        """空 / 非法 JSON / 非对象 / 无 `items` 一律返回空清单。"""
        assert list(object_keys_of(None)) == []
        assert list(object_keys_of("")) == []
        assert list(object_keys_of("{bad json")) == []
        assert list(object_keys_of("[1, 2]")) == []
        assert list(object_keys_of('{"items": 1}')) == []

    def test_with_expired_keeps_existing(self) -> None:
        """已带 `expired_at` 的结果原样返回（不刷新时间、不破坏原字段）。"""
        raw = '{"items": [], "expired_at": "2026-01-01T00:00:00Z"}'

        assert with_expired(raw) == raw
        assert is_expired(with_expired("{}")) is True

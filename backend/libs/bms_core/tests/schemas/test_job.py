"""作业中心接口契约（Kiwi 2703）：内部提交 / 取消请求与本地作业详情。

为什么钉住：作业是「后台异步执行、前端轮询进度」的形态，契约里 `attempts` / `max_attempts` /
`progress_done` / `progress_total` 直接驱动进度条与「重试了几次」的提示；`max_attempts` 的下界若放宽到 0，
作业一进队就判定耗尽、永远不执行；`idempotency_key` 与 `payload_version` 的长度上限则是对外承诺的
存储边界。作业标识是雪花 ID，JSON 必须下发字符串，否则前端轮询时 ID 已被 JS 截断成另一个作业。
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_core.schemas.job import JobActionResponse, JobCancelRequest, JobInternalItem, JobSubmitRequest
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2703)


class TestSubmit(UnitCase):
    """内部提交请求：类型长度、负载缺省与重试上界。"""

    async def test_defaults(self) -> None:
        """负载缺省空对象、优先级 0、无幂等键（幂等由提交方按需给）。"""
        request = JobSubmitRequest(job_type="report.export")

        assert request.priority == 0
        assert request.idempotency_key is None
        assert request.payload_version is None
        assert dict(request.payload) == {}

    async def test_job_type_length_bounds(self) -> None:
        """作业类型 3 ~ 128 字符（太短是笔误、太长进不了登记表）。"""
        with pytest.raises(ValidationError):
            JobSubmitRequest(job_type="ab")
        with pytest.raises(ValidationError):
            JobSubmitRequest(job_type="a" * 129)

    async def test_max_attempts_must_be_positive(self) -> None:
        """最大执行次数 ≥ 1（0 会让作业一进队即判定耗尽）。"""
        with pytest.raises(ValidationError):
            JobSubmitRequest(job_type="report.export", max_attempts=0)

    async def test_payload_version_length(self) -> None:
        """负载版本 ≤ 16 字符（版本是短标记，不是说明文本）。"""
        with pytest.raises(ValidationError):
            JobSubmitRequest(job_type="report.export", payload_version="v" * 17)


class TestCancelAndAction(UnitCase):
    """取消请求与处理结果。"""

    async def test_reason_is_optional_and_bounded(self) -> None:
        """取消原因可空、≤ 256 字符（原因进审计，字段边界即审计表列宽）。"""
        assert JobCancelRequest().reason is None
        assert JobCancelRequest(reason="用户撤回").reason == "用户撤回"
        with pytest.raises(ValidationError):
            JobCancelRequest(reason="长" * 257)

    async def test_action_status_is_carried(self) -> None:
        """结果只回处理状态（取消 / 请求取消 / 已重试）。"""
        assert JobActionResponse(status="canceled").status == "canceled"


class TestInternalItem(UnitCase):
    """本地作业详情：必填进度字段与雪花 ID 下发口径。"""

    async def test_required_progress_fields(self) -> None:
        """作业标识 / 类型 / 状态 / 已完成量 / 尝试次数必填（缺一个进度条就无法渲染）。"""
        item = JobInternalItem(
            job_id=7, job_type="report.export", status="running", progress_done=3, attempts=1, max_attempts=3
        )

        assert item.progress_done == 3
        assert item.progress_total is None
        assert item.error is None

    async def test_job_id_is_stringified_in_json(self) -> None:
        """作业标识 JSON 下发字符串（126 位 ID 超出 JS 安全整数，截断后轮询会打错作业）。"""
        item = JobInternalItem(
            job_id=9007199254740993,
            job_type="report.export",
            status="running",
            progress_done=0,
            attempts=0,
            max_attempts=3,
        )

        assert '"job_id":"9007199254740993"' in item.model_dump_json()

    async def test_optional_timestamps(self) -> None:
        """三个时刻可空（未开始 / 未结束的作业用空值表达进度阶段）。"""
        item = JobInternalItem(
            job_id=7, job_type="report.export", status="queued", progress_done=0, attempts=0, max_attempts=1
        )

        assert (item.created_at, item.started_at, item.finished_at) == (None, None, None)

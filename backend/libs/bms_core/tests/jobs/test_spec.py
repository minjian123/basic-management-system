"""作业数据契约与负载编解码（Kiwi 2895）。

为什么钉住：负载是「提交方写、执行方读」的跨进程数据，编解码口径错一处就静默丢数据——
① 负载顶层必须是 JSON 对象（执行体按字典读键，数组会让它拿到不可预期形态）；
② 序列化必须**稳定键序**（同一负载两次落库字节一致，幂等比对与排障才成立）且保留中文
   （`ensure_ascii=True` 会把中文字段值写成转义串，日志与报文两头看不懂）；
③ 快照是跨会话传递的只读形态，缺省值错了会让执行体以为「没有租户 / 没有库键」。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.exceptions import JobPayloadInvalidError
from bms_core.jobs.spec import (
    JobSnapshot,
    JobSubmission,
    JobTypeSpec,
    dump_payload,
    now_utc,
    parse_job_payload,
    truncate_text,
)
from bms_core.models.job import DEFAULT_PAYLOAD_VERSION
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2895)


class TestParsePayload(UnitCase):
    """负载解析：空值、对象、非法与顶层非对象。"""

    def test_blank_payload_is_empty_mapping(self) -> None:
        """None / 空串 / 纯空白解析为空字典（不是 None，执行体可直接读）。"""
        for raw in (None, "", "   "):
            parsed = parse_job_payload(raw)

            assert isinstance(parsed, ConcurrentStableDict)
            assert not parsed

    def test_object_payload_is_parsed(self) -> None:
        """JSON 对象解析为插入序字典（嵌套值归一）。"""
        parsed = parse_job_payload('{"limit": 5, "ids": [1, 2]}')

        assert parsed.get("limit") == 5
        assert list(parsed.keys()) == ["limit", "ids"]

    def test_invalid_json_is_rejected(self) -> None:
        """非 JSON 报负载非法（71005）。"""
        with pytest.raises(JobPayloadInvalidError) as exc:
            parse_job_payload("{bad}")

        self.assert_error(exc.value, code=71005, message="不是合法 JSON")

    def test_non_object_top_level_is_rejected(self) -> None:
        """顶层为数组 / 标量一律拒绝。"""
        for raw in ("[1, 2]", "1", '"text"'):
            with pytest.raises(JobPayloadInvalidError) as exc:
                parse_job_payload(raw)

            self.assert_error(exc.value, code=71005, message="顶层须为 JSON 对象")


class TestDumpPayload(UnitCase):
    """负载序列化：稳定键序 + 保留中文 + 紧凑分隔符。"""

    def test_keys_are_sorted_and_chinese_kept(self) -> None:
        """键按字典序输出、中文不转义、分隔符紧凑。"""
        payload: ConcurrentStableDict[str, object] = ConcurrentStableDict({"b": "中文", "a": 1})

        assert dump_payload(payload) == '{"a":1,"b":"中文"}'

    def test_round_trip(self) -> None:
        """序列化后再解析得到等价负载（执行方读得到原值）。"""
        payload: ConcurrentStableDict[str, object] = ConcurrentStableDict({"ids": [1, 2], "name": "导出"})

        assert parse_job_payload(dump_payload(payload)) == payload


class TestTruncate(UnitCase):
    """文本截断：None 透传、未超限原样、超限补省略号。"""

    def test_none_passes_through(self) -> None:
        """None 进 None 出。"""
        assert truncate_text(None, 10) is None

    def test_short_text_is_unchanged(self) -> None:
        """未超限时不做任何改动（不补省略号）。"""
        assert truncate_text("abc", 3) == "abc"

    def test_long_text_is_truncated_with_ellipsis(self) -> None:
        """超限时截到上限并补省略号（总长等于上限）。"""
        truncated = truncate_text("abcdef", 4)

        assert truncated == "abc…"
        assert len(truncated) == 4

    def test_zero_limit_keeps_only_ellipsis(self) -> None:
        """上限为 0 时只剩省略号（不出现负下标异常）。"""
        assert truncate_text("abc", 0) == "…"


class TestContracts(UnitCase):
    """数据契约缺省值：提交规格、类型声明与快照。"""

    def test_submission_defaults(self) -> None:
        """提交规格缺省空负载、优先级 0、不去重、负载版本为缺省版本。"""
        submission = JobSubmission(job_type="demo")

        assert not submission.payload
        assert submission.priority == 0
        assert submission.idempotency_key is None
        assert submission.max_attempts is None
        assert submission.payload_version == DEFAULT_PAYLOAD_VERSION

    def test_type_spec_defaults(self) -> None:
        """类型声明缺省超时 / 次数 / 退避 / 并发与负载版本。"""
        spec = JobTypeSpec(job_type="demo", service_key="platform", domain_key="task")

        assert spec.timeout_seconds == 1800
        assert spec.max_attempts == 3
        assert spec.backoff_seconds == 30
        assert spec.concurrency == 4
        assert spec.handler == ""
        assert spec.payload_version == DEFAULT_PAYLOAD_VERSION

    def test_snapshot_defaults(self) -> None:
        """快照缺省无租户、无库键、未开始（抢占后由消费者补齐运行期字段）。"""
        snapshot = JobSnapshot(
            id=1,
            job_type="demo",
            service_key="platform",
            domain_key="task",
            status="queued",
            payload=ConcurrentStableDict(),
            payload_version=DEFAULT_PAYLOAD_VERSION,
        )

        assert snapshot.tenant_id is None
        assert snapshot.db_key == ""
        assert snapshot.lease_owner == ""
        assert snapshot.cancel_requested is False
        assert snapshot.progress_done == 0
        assert snapshot.started_at is None


class TestNow(UnitCase):
    """时钟工具：naive UTC（与表列同形）。"""

    def test_now_is_naive(self) -> None:
        """返回不带时区的时刻（避免与表列比较时抛错）。"""
        moment = now_utc()

        assert moment.tzinfo is None

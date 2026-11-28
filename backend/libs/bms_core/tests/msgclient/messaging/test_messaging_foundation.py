"""消息数据面基座（Kiwi 2674）：码表与动作、统一错误、进程内计数器。

为什么这层要测：数据面用 JSON 承载，错误体里只有 `code` / `message` / `data`——「这条能不能再发」
完全靠客户端自己的码表；表错一格的后果是「限流不重试」或「参数错狂重试」：

① 码表把 `transient` 一律当「原地退避」→ 写错 leader 的 `350033` 永远打同一节点；
② `350022`（存储水位）按类别判成「可退避恢复」→ 水位不降，退避再久也没用，必须人工清盘；
③ `350032`（提交超时）不给「结果未知」标记 → 调用方重试时不知道要自带去重，写两条；
④ 未登记码被当成可重试 → 未知故障被放大一轮；
⑤ 错误对象丢掉 `data` / `retry_after_ms` → 调用方拿不到 leader 地址与建议间隔。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenDict
from bms_core.msgclient.errors import ErrorCategory
from bms_core.msgclient.messaging.codes import rule_for_consume, rule_for_publish
from bms_core.msgclient.messaging.errors import CLIENT_ERROR_CODE, ClientAction, MsgClientError
from bms_core.msgclient.messaging.stats import ClientStats
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2674)


class TestPublishRules(UnitCase):
    """生产端码表：类别（码的性质）与动作（该怎么再发）两维独立。"""

    def test_fatal_rules(self) -> None:
        for code in (350001, 350010, 350011, 350012, 350027, 350028):
            rule = rule_for_publish(code)

            assert rule.action is ClientAction.FATAL, code
            assert rule.outcome_unknown is False, code

    def test_param_error_rules(self) -> None:
        for code in (350006, 10001):
            rule = rule_for_publish(code)

            assert (rule.category, rule.action) == (ErrorCategory.PARAM_ERROR, ClientAction.FATAL), code

    def test_retry_rules(self) -> None:
        for code in (350005, 350015, 350020, 350021, 10006, 10007):
            rule = rule_for_publish(code)

            assert (rule.category, rule.action) == (ErrorCategory.TRANSIENT, ClientAction.RETRY), code

    def test_storage_watermark_needs_human(self) -> None:
        rule = rule_for_publish(350022)

        # 类别是「瞬时」，动作却是「人工」：退避解决不了水位，必须有人去清盘。
        assert (rule.category, rule.action) == (ErrorCategory.TRANSIENT, ClientAction.FATAL)

    def test_commit_timeout_is_outcome_unknown(self) -> None:
        rule = rule_for_publish(350032)

        assert rule.outcome_unknown is True
        assert rule.action is ClientAction.FATAL

    def test_leader_change_refreshes_address(self) -> None:
        rule = rule_for_publish(350033)

        assert (rule.category, rule.action) == (ErrorCategory.TRANSIENT, ClientAction.REFRESH)

    def test_unregistered_code_falls_back_to_server_bug(self) -> None:
        rule = rule_for_publish(999999)

        assert (rule.category, rule.action, rule.outcome_unknown) == (
            ErrorCategory.SERVER_BUG,
            ClientAction.FATAL,
            False,
        )

    def test_rules_are_reused_not_rebuilt(self) -> None:
        # 码表是常量：同一码两次取到同一份规则对象（不在取用时造新值对象）。
        assert rule_for_publish(350005) is rule_for_publish(350005)


class TestConsumeRules(UnitCase):
    """消费端码表：与生产端共用类别口径，但多了位点 / 组 / 分区类错误。"""

    def test_offsets_and_groups_are_fatal(self) -> None:
        for code in (350002, 350003, 350007, 350009, 350013, 350026):
            rule = rule_for_consume(code)

            assert rule.action is ClientAction.FATAL, code

    def test_member_lost_refreshes(self) -> None:
        rule = rule_for_consume(350014)

        # 成员失效 / 分区易主：类别是业务拒绝（不是瞬时），但动作是「重新入组」。
        assert (rule.category, rule.action) == (ErrorCategory.BUSINESS_REJECT, ClientAction.REFRESH)

    def test_retry_rules(self) -> None:
        for code in (350005, 10006, 10007):
            assert rule_for_consume(code).action is ClientAction.RETRY, code

    def test_tables_differ(self) -> None:
        # 350002（位点非法）只在消费端登记：生产端按未登记码兜底，不能靠猜类别放行重试。
        assert rule_for_consume(350002).category is ErrorCategory.BUSINESS_REJECT
        assert rule_for_publish(350002).category is ErrorCategory.SERVER_BUG


class TestClientError(UnitCase):
    """统一错误：码 / 类别 / 动作 / 结果未知 / 建议间隔 / 可读串。"""

    def test_action_values(self) -> None:
        assert (ClientAction.RETRY, ClientAction.REFRESH, ClientAction.FATAL) == ("retry", "refresh", "fatal")

    def test_client_error_code_is_zero(self) -> None:
        # 客户端自造错误不占 35 段：伪装成产品码会让调用方按文档查不到。
        assert CLIENT_ERROR_CODE == 0

    def test_defaults(self) -> None:
        error = MsgClientError(
            code=CLIENT_ERROR_CODE,
            category=ErrorCategory.TRANSIENT,
            action=ClientAction.RETRY,
            message="连不上",
        )

        assert (error.code, error.category, error.action) == (0, ErrorCategory.TRANSIENT, ClientAction.RETRY)
        assert (error.outcome_unknown, error.retry_after_ms) == (False, None)
        assert error.data == ConcurrentStableFrozenDict()

    def test_http_status_is_500(self) -> None:
        error = MsgClientError(
            code=350005,
            category=ErrorCategory.TRANSIENT,
            action=ClientAction.RETRY,
            message="限流",
            retry_after_ms=200,
        )

        # 客户端传输层错误不属业务失败：HTTP 语义保持「未预期故障」。
        assert error.http_status == 500
        assert error.retry_after_ms == 200

    def test_readable_string_contains_verdict(self) -> None:
        error = MsgClientError(
            code=350033,
            category=ErrorCategory.TRANSIENT,
            action=ClientAction.REFRESH,
            message="非 leader",
        )

        assert str(error) == "350033 transient refresh: 非 leader"

    def test_data_is_kept(self) -> None:
        error = MsgClientError(
            code=350032,
            category=ErrorCategory.UNKNOWN,
            action=ClientAction.FATAL,
            message="提交超时",
            data=ConcurrentStableFrozenDict({"leader": "msg-2"}),
            outcome_unknown=True,
        )

        assert error.data == {"leader": "msg-2"}
        assert error.outcome_unknown is True


class TestClientStats(UnitCase):
    """进程内计数器：指标名 + 标签串即键。"""

    def test_incr_without_labels(self) -> None:
        stats = ClientStats()

        stats.incr("requests_total")
        stats.incr("requests_total")

        assert stats.snapshot() == {"requests_total": 2}

    def test_incr_with_labels(self) -> None:
        stats = ClientStats()

        stats.incr("requests_total", op="publish")
        stats.incr("requests_total", op="consume")
        stats.incr("requests_total", op="publish")

        assert stats.snapshot() == {
            "requests_total{op=publish}": 2,
            "requests_total{op=consume}": 1,
        }

    def test_label_order_is_stable(self) -> None:
        stats = ClientStats()

        stats.incr("retry_total", op="publish", reason="transient")

        assert list(stats.snapshot()) == ["retry_total{op=publish,reason=transient}"]

    def test_snapshot_is_isolated_from_later_incr(self) -> None:
        stats = ClientStats()
        stats.incr("a")
        first = stats.snapshot()

        stats.incr("a")

        assert first == {"a": 1}
        assert stats.snapshot() == {"a": 2}

    def test_empty_snapshot(self) -> None:
        assert ClientStats().snapshot() == {}

"""cron 表达式解析与下次触发计算（Kiwi 2881）。

为什么钉住：cron 是定时任务的唯一调度依据，四类错都只在运行期以「不触发 / 早触发」暴露——
① 日与周**同时受限取「或」**（标准 cron 口径），写成「与」会让每月 1 号与每周一的任务全部漏跑；
② 时区一律按 UTC 解释（不随服务器本地时区漂移），本地时区参与会让跨时区部署错开数小时；
③ 永不触发的表达式（`0 0 30 2 *`）必须在**建任务时**判非法并报 70002，不能留到调度期空转；
④ 周字段 `7` 归一为周日 `0`，否则周日任务永不命中。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from bms_core.core.exceptions import TaskCronInvalidError
from bms_core.tasks.cron import is_valid_cron, next_fire, parse_cron
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2881)


class TestParseFields(UnitCase):
    """字段解析：通配、单值、区间、步长与列表。"""

    def test_wildcard_covers_full_range(self) -> None:
        """`* * * * *` 每段取满值域（分 0-59 / 时 0-23 / 日 1-31 / 月 1-12 / 周 0-6）。"""
        spec = parse_cron("* * * * *")

        assert len(spec.minutes) == 60
        assert len(spec.hours) == 24
        assert len(spec.days) == 31
        assert len(spec.months) == 12
        assert list(spec.weekdays) == [0, 1, 2, 3, 4, 5, 6]
        assert spec.day_restricted is False
        assert spec.weekday_restricted is False

    def test_step_list_and_range(self) -> None:
        """`*/15` 步长、`1,31` 列表、`9-17` 区间各自展开。"""
        assert list(parse_cron("*/15 * * * *").minutes) == [0, 15, 30, 45]
        assert list(parse_cron("1,31 * * * *").minutes) == [1, 31]
        assert list(parse_cron("0 9-17 * * *").hours) == [9, 10, 11, 12, 13, 14, 15, 16, 17]

    def test_range_with_step_starts_from_range_low(self) -> None:
        """`0-30/10` 从区间下界起算（0 / 10 / 20 / 30）。"""
        assert list(parse_cron("0-30/10 * * * *").minutes) == [0, 10, 20, 30]

    def test_single_value_with_step_extends_to_upper_bound(self) -> None:
        """`5/20` 表示「自 5 起每 20」（5 / 25 / 45），不是「5 与 20」。"""
        assert list(parse_cron("5/20 * * * *").minutes) == [5, 25, 45]

    def test_empty_step_span_means_full_range(self) -> None:
        """`/15` 缺省区间为整段（与 `*/15` 等价）。"""
        assert list(parse_cron("/15 * * * *").minutes) == [0, 15, 30, 45]

    def test_star_step_span_means_full_range(self) -> None:
        """`*/7` 自值域下界起每 7。"""
        assert list(parse_cron("0 */7 * * *").hours) == [0, 7, 14, 21]

    def test_month_and_weekday_names_are_case_insensitive(self) -> None:
        """月份 / 周英文缩写大小写不敏感，多字母缩写按 token 整段替换。"""
        lower = parse_cron("0 0 1 jan mon")
        upper = parse_cron("0 0 1 JAN MON")

        assert list(lower.months) == [1]
        assert list(lower.weekdays) == [1]
        assert list(upper.months) == [1]
        assert list(upper.weekdays) == [1]

    def test_name_list_is_replaced_per_token(self) -> None:
        """月份 / 周的混合列表（`JAN,MAR`）逐个缩写替换。"""
        spec = parse_cron("0 0 * JAN,MAR *")

        assert list(spec.months) == [1, 3]

    def test_name_with_step_keeps_numeric_tokens(self) -> None:
        """名称 + 步长（`JAN/2`）时数字片段原样保留，按名称起点展开。"""
        spec = parse_cron("0 0 * JAN/2 *")

        assert list(spec.months) == [1, 3, 5, 7, 9, 11]

    def test_weekday_seven_is_normalized_to_sunday(self) -> None:
        """周 `7` 归一为周日 `0`（两种写法等价）。"""
        assert list(parse_cron("0 0 * * 7").weekdays) == [0]
        assert list(parse_cron("0 0 * * 0").weekdays) == [0]

    def test_restriction_flags(self) -> None:
        """日 / 周字段是否显式受限（决定「或」语义分支）。"""
        both = parse_cron("0 0 1 * MON")
        day_only = parse_cron("0 0 1 * *")
        weekday_only = parse_cron("0 0 * * MON")

        assert (both.day_restricted, both.weekday_restricted) == (True, True)
        assert (day_only.day_restricted, day_only.weekday_restricted) == (True, False)
        assert (weekday_only.day_restricted, weekday_only.weekday_restricted) == (False, True)

    def test_expression_is_echoed_trimmed(self) -> None:
        """解析结果回显去首尾空白后的原文（排障用）。"""
        assert parse_cron("  0 3 * * *  ").expression == "0 3 * * *"


class TestParseErrors(UnitCase):
    """语法 / 值域错误一律报 70002（建任务时即暴露）。"""

    def test_field_count_must_be_five(self) -> None:
        """段数不是 5 即非法。"""
        for expression in ("* * * *", "* * * * * *"):
            with pytest.raises(TaskCronInvalidError) as exc:
                parse_cron(expression)

            self.assert_error(exc.value, code=70002, message="须为 5 段")

    def test_empty_item_is_rejected(self) -> None:
        """列表中存在空项即非法。"""
        with pytest.raises(TaskCronInvalidError) as exc:
            parse_cron("1,,2 * * * *")

        self.assert_error(exc.value, code=70002, message="空项")

    def test_step_must_be_positive_integer(self) -> None:
        """步长为 0 或非数字即非法。"""
        for expression in ("*/0 * * * *", "*/x * * * *"):
            with pytest.raises(TaskCronInvalidError) as exc:
                parse_cron(expression)

            self.assert_error(exc.value, code=70002, message="步长非法")

    def test_out_of_range_is_rejected(self) -> None:
        """越界（分钟 60 / 小时 24 / 日 0 / 月 13）即非法。"""
        for expression in ("60 * * * *", "0 24 * * *", "0 0 0 * *", "0 0 * 13 *"):
            with pytest.raises(TaskCronInvalidError) as exc:
                parse_cron(expression)

            self.assert_error(exc.value, code=70002, message="越界")

    def test_reversed_range_is_rejected(self) -> None:
        """区间上界小于下界即非法。"""
        with pytest.raises(TaskCronInvalidError) as exc:
            parse_cron("10-5 * * * *")

        self.assert_error(exc.value, code=70002, message="越界")

    def test_non_numeric_token_is_rejected(self) -> None:
        """分钟段出现非数字即非法。"""
        with pytest.raises(TaskCronInvalidError) as exc:
            parse_cron("a * * * *")

        self.assert_error(exc.value, code=70002, message="非数字")

    def test_unknown_name_is_rejected(self) -> None:
        """月份出现未登记缩写即非法（不能静默跳过）。"""
        with pytest.raises(TaskCronInvalidError) as exc:
            parse_cron("0 0 * FOO *")

        self.assert_error(exc.value, code=70002, message="未登记缩写")


class TestNextFire(UnitCase):
    """下次触发：严格晚于基准、分钟粒度、跨小时 / 日 / 月 / 年推进。"""

    def test_daily_schedule_next_day(self) -> None:
        """每日 03:00，基准为当日 04:00 时顺延到次日。"""
        spec = parse_cron("0 3 * * *")

        assert next_fire(spec, datetime(2026, 1, 1, 4, 0)) == datetime(2026, 1, 2, 3, 0, tzinfo=UTC)

    def test_result_is_strictly_after_baseline(self) -> None:
        """基准正好落在触发分钟时结果严格晚一分钟（不返回基准本身）。"""
        spec = parse_cron("0 3 * * *")

        assert next_fire(spec, datetime(2026, 1, 2, 3, 0)) == datetime(2026, 1, 3, 3, 0, tzinfo=UTC)

    def test_seconds_and_microseconds_are_truncated(self) -> None:
        """基准的秒 / 微秒先截断到分钟，再 +1 分钟起找。"""
        spec = parse_cron("* * * * *")

        assert next_fire(spec, datetime(2026, 1, 1, 0, 0, 59, 999999)) == datetime(2026, 1, 1, 0, 1, tzinfo=UTC)

    def test_minute_step_advances_within_hour(self) -> None:
        """每 10 分钟，基准 00:03 时下一触发为 00:10。"""
        spec = parse_cron("*/10 * * * *")

        assert next_fire(spec, datetime(2026, 1, 1, 0, 3)) == datetime(2026, 1, 1, 0, 10, tzinfo=UTC)

    def test_hour_step_advances_to_next_allowed_hour(self) -> None:
        """仅 9 点触发，基准 10:00 时顺延到次日 09:00。"""
        spec = parse_cron("0 9 * * *")

        assert next_fire(spec, datetime(2026, 1, 1, 10, 0)) == datetime(2026, 1, 2, 9, 0, tzinfo=UTC)

    def test_day_of_month_skips_to_next_month(self) -> None:
        """每月 1 号，基准 1 月 15 日时顺延到 2 月 1 日。"""
        spec = parse_cron("0 0 1 * *")

        assert next_fire(spec, datetime(2026, 1, 15, 0, 0)) == datetime(2026, 2, 1, 0, 0, tzinfo=UTC)

    def test_month_restriction_skips_to_next_year_in_december(self) -> None:
        """仅 1 月触发，基准在 12 月时跳年（跨年分支）。"""
        spec = parse_cron("0 0 1 1 *")

        assert next_fire(spec, datetime(2026, 12, 15, 0, 0)) == datetime(2027, 1, 1, 0, 0, tzinfo=UTC)

    def test_month_restriction_skips_within_year(self) -> None:
        """仅 3 月触发，基准在 1 月时前进到当年 3 月（不跨年分支）。"""
        spec = parse_cron("0 0 1 3 *")

        assert next_fire(spec, datetime(2026, 1, 15, 0, 0)) == datetime(2026, 3, 1, 0, 0, tzinfo=UTC)

    def test_day_or_weekday_semantics(self) -> None:
        """日与周同时受限取「或」：1 号或周一，基准 1 月 1 日后命中最近周一。"""
        spec = parse_cron("0 0 1 * MON")

        assert next_fire(spec, datetime(2026, 1, 1, 0, 0)) == datetime(2026, 1, 5, 0, 0, tzinfo=UTC)

    def test_weekday_only_restriction(self) -> None:
        """仅限定周一时只按周判定（1 月 1 日为周四，下一周一为 1 月 5 日）。"""
        spec = parse_cron("0 0 * * MON")

        assert next_fire(spec, datetime(2026, 1, 1, 0, 0)) == datetime(2026, 1, 5, 0, 0, tzinfo=UTC)

    def test_aware_baseline_is_converted_to_utc(self) -> None:
        """带时区基准先换算为 UTC 再计算（不按本地时区偏移）。"""
        spec = parse_cron("0 3 * * *")
        baseline = datetime(2026, 1, 1, 11, 0, tzinfo=timezone(timedelta(hours=8)))

        assert next_fire(spec, baseline) == datetime(2026, 1, 2, 3, 0, tzinfo=UTC)

    def test_impossible_expression_is_rejected(self) -> None:
        """2 月 30 日永不触发，4 年搜索上界内无命中即报 70002。"""
        spec = parse_cron("0 0 30 2 *")

        with pytest.raises(TaskCronInvalidError) as exc:
            next_fire(spec, datetime(2026, 1, 1, 0, 0))

        self.assert_error(exc.value, code=70002, message="4 年内无触发时刻")


class TestIsValidCron(UnitCase):
    """合法性判定：不抛错，供接口校验使用。"""

    def test_valid_expression(self) -> None:
        """合法且可触发的表达式返回 True。"""
        assert is_valid_cron("0 3 * * *") is True

    def test_syntax_error_returns_false(self) -> None:
        """语法错误返回 False（不抛错）。"""
        assert is_valid_cron("* * *") is False

    def test_impossible_schedule_returns_false(self) -> None:
        """语法合法但永不触发同样返回 False（校验两层都过才算合法）。"""
        assert is_valid_cron("0 0 30 2 *") is False

"""日志事件解析与断言（Kiwi 2317）。

重写口径：属**纯单元**（字符串 / capsys / caplog），不碰共享库；断言落在解析出的事件序列与
失败信息是否可诊断上。
"""

from __future__ import annotations

import json
import logging

import pytest

from bms_core.testing import assert_logged, log_events

pytestmark = pytest.mark.kiwi_id(2317)


def test_log_events_keeps_only_event_objects_in_order(capsys: pytest.CaptureFixture[str]) -> None:
    """只收「带 `event` 的 JSON 对象」，其余（进度点 / 非 JSON / 列表 / 无 event）跳过，保序。"""
    print("pytest 进度点 ...")
    print(json.dumps({"event": "db.query", "level": "info", "table": "sys_user"}, ensure_ascii=False))
    print(json.dumps({"event": "cache.miss", "level": "warning"}, ensure_ascii=False))
    print("[not-json]")
    print("{bad json")
    print(json.dumps({"no_event": 1}))
    print(json.dumps([1, 2]))

    events = log_events(capsys)

    assert [str(event["event"]) for event in events] == ["db.query", "cache.miss"]
    assert events[0]["table"] == "sys_user"


def test_log_events_accepts_raw_text_and_caplog(caplog: pytest.LogCaptureFixture) -> None:
    """同一解析器兼容文本与 `caplog`：调用方不必关心日志被谁捕获。"""
    text = json.dumps({"event": "app.start", "level": "info"})
    assert [str(event["event"]) for event in log_events(text)] == ["app.start"]

    with caplog.at_level(logging.INFO):
        logging.getLogger("bms.test").info(json.dumps({"event": "legacy.event", "level": "info"}))

    assert [str(event["event"]) for event in log_events(caplog)] == ["legacy.event"]


def test_assert_logged_matches_event_level_case_insensitively(capsys: pytest.CaptureFixture[str]) -> None:
    """级别大小写不敏感；不传 level 即不断言级别。`capsys` 读取即消费，两次断言要重新产生输出。"""
    payload = json.dumps({"event": "audit.write", "level": "WARNING", "table": "sys_role"}, ensure_ascii=False)

    print(payload)
    assert_logged(capsys, event="audit.write", level="warning", table="sys_role")

    print(payload)
    assert_logged(capsys, event="audit.write")


def test_assert_logged_failure_lists_candidates(capsys: pytest.CaptureFixture[str]) -> None:
    """失败：无匹配事件时消息里列出候选事件名。"""
    print(json.dumps({"event": "other.event", "level": "info"}))

    with pytest.raises(AssertionError) as excinfo:
        assert_logged(capsys, event="missing.event")

    message = str(excinfo.value)
    assert "other.event" in message
    assert "missing.event" in message


def test_assert_logged_rejects_wrong_level_and_fields(capsys: pytest.CaptureFixture[str]) -> None:
    """级别不同、字段不同都判不匹配。"""
    print(json.dumps({"event": "audit.write", "level": "info", "table": "sys_user"}))

    with pytest.raises(AssertionError):
        assert_logged(capsys, event="audit.write", level="warning")

    print(json.dumps({"event": "audit.write", "level": "info", "table": "sys_user"}))
    with pytest.raises(AssertionError):
        assert_logged(capsys, event="audit.write", table="sys_role")

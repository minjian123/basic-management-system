"""日志事件解析与断言（Kiwi 2317）。

重写口径：属**纯单元**（字符串 / 捕获输出 / 记录列表），不碰共享库；断言落在解析出的
事件序列与失败信息是否可诊断上。`caplog` 分支用「带 `records` 的替身」覆盖——
驱动夹具只递 `capsys`，用例不自造夹具。
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from bms_core.testing import assert_logged, log_events
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2317)


class TestLogEvents(UnitCase):
    """事件解析：只认带 `event` 的 JSON 对象，保序。"""

    async def test_keeps_only_event_objects_in_order(self) -> None:
        """只收「带 `event` 的 JSON 对象」，其余（进度点 / 非 JSON / 列表 / 无 event）跳过，保序。"""
        print("pytest 进度点 ...")
        print(json.dumps({"event": "db.query", "level": "info", "table": "sys_user"}, ensure_ascii=False))
        print(json.dumps({"event": "cache.miss", "level": "warning"}, ensure_ascii=False))
        print("[not-json]")
        print("{bad json")
        print(json.dumps({"no_event": 1}))
        print(json.dumps([1, 2]))

        events = log_events(self.capsys)

        assert [str(event["event"]) for event in events] == ["db.query", "cache.miss"]
        assert events[0]["table"] == "sys_user"

    async def test_accepts_raw_text_and_record_lists(self) -> None:
        """同一解析器兼容文本与「带 `records` 的捕获对象」：调用方不必关心日志被谁捕获。"""
        text = json.dumps({"event": "app.start", "level": "info"})
        assert [str(event["event"]) for event in log_events(text)] == ["app.start"]

        records: Any = SimpleNamespace(records=[SimpleNamespace(msg=text)])
        assert [str(event["event"]) for event in log_events(records)] == ["app.start"]


class TestAssertLogged(UnitCase):
    """日志断言：级别大小写不敏感、字段子集匹配、失败带候选。"""

    async def test_matches_event_level_case_insensitively(self) -> None:
        """级别大小写不敏感；不传 level 即不断言级别。`capsys` 读取即消费，两次断言要重新产生输出。"""
        payload = json.dumps({"event": "audit.write", "level": "WARNING", "table": "sys_role"}, ensure_ascii=False)

        print(payload)
        assert_logged(self.capsys, event="audit.write", level="warning", table="sys_role")

        print(payload)
        assert_logged(self.capsys, event="audit.write")

    async def test_failure_lists_candidates(self) -> None:
        """失败：无匹配事件时消息里列出候选事件名。"""
        print(json.dumps({"event": "other.event", "level": "info"}))

        with pytest.raises(AssertionError) as excinfo:
            assert_logged(self.capsys, event="missing.event")

        message = str(excinfo.value)
        assert "other.event" in message
        assert "missing.event" in message

    async def test_rejects_wrong_level_and_fields(self) -> None:
        """级别不同、字段不同都判不匹配。"""
        print(json.dumps({"event": "audit.write", "level": "info", "table": "sys_user"}))

        with pytest.raises(AssertionError):
            assert_logged(self.capsys, event="audit.write", level="warning")

        print(json.dumps({"event": "audit.write", "level": "info", "table": "sys_user"}))
        with pytest.raises(AssertionError):
            assert_logged(self.capsys, event="audit.write", table="sys_role")

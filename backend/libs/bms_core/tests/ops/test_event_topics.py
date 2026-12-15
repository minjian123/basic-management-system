"""事件主题校验回归用例（Kiwi 3544）：校验侧跳过未启用命名空间，真实缺口仍报出。

为什么这层要测：`ops.event_topics --check` 作为主题供给门禁，必须与创建路径对
「命名空间未启用（350010）」采用同一判定——否则已启用的租户会被 `wf` 等未开通模块
误报成缺口；同时不能把异常响应吞成「已跳过」，否则真正的缺主题 / 分区不足会被漏掉。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.testing.case import UnitCase
from ops import event_topics

pytestmark = pytest.mark.kiwi_id(3544)


class _Response:
    """HTTP 响应替身（状态码 + 可解析体）。"""

    def __init__(self, *, status_code: int = 200, payload: object = None) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self) -> object:
        return self._payload


class _Client:
    """HTTP 客户端替身：按 URL 片段返回预设响应并记录调用地址。"""

    def __init__(self, routes: ConcurrentStableDict[str, _Response]) -> None:
        self.routes = routes
        self.urls: ConcurrentStableList[str] = ConcurrentStableList()

    def request(self, method: str, url: str, json: object = None, headers: object = None) -> _Response:
        del method, json, headers
        self.urls.add(url)
        for marker, response in self.routes.items():
            if marker in url:
                return response
        raise AssertionError(f"未预设该地址的响应：{url}")


def _body(code: int, data: object = None) -> object:
    """msg 统一响应体（普通字典，贴合 httpx `json()` 的真实返回形态）。"""
    return {"code": code, "message": "msg", "data": data}


def _topic_page(items: object, total: int = 1) -> object:
    """主题列表响应体（普通字典）。"""
    return _body(0, {"items": items, "total": total, "page": 1, "size": 50})


def _spec(topic: str, namespace: str) -> event_topics._TopicSpec:
    """主题规格替身。"""
    return event_topics._TopicSpec(
        namespace=namespace,
        topic=topic,
        event_types=ConcurrentStableList([f"{namespace}.task.completed"]),
    )


class TestEventTopicsCheck(UnitCase):
    """校验路径：未启用命名空间跳过、真实缺口保留、查询结果分类。"""

    def test_lookup_topic_distinguishes_namespace_disabled_and_missing(self) -> None:
        """350010 判命名空间未启用；非 200、缺 data、非数组 items 与无同名主题均按不存在/跳过分类。"""
        disabled = event_topics._lookup_topic(
            _Client(ConcurrentStableDict({"": _Response(status_code=400, payload=_body(350010))})),
            "http://msg",
            "demo",
            "wf",
            "bms-wf-task",
        )
        assert disabled.namespace_disabled is True and disabled.topic is None

        missing_cases: ConcurrentStableList[tuple[_Response, str]] = ConcurrentStableList(
            [
                (_Response(status_code=500, payload=_body(999)), "异常状态不误判为命名空间未启用"),
                (_Response(payload=_body(0, None)), "缺 data 非 list"),
                (_Response(payload=_body(0, {"items": "bad"})), "items 非 list"),
                (
                    _Response(payload=_topic_page(["bad", {"name": "other"}], total=2)),
                    "仅无同名主题",
                ),
            ]
        )
        for response, reason in missing_cases:
            lookup = event_topics._lookup_topic(
                _Client(ConcurrentStableDict({"": response})), "http://msg", "demo", "sys", "bms-sys-operation"
            )
            assert lookup.namespace_disabled is False, reason
            assert lookup.topic is None, reason

        found = event_topics._lookup_topic(
            _Client(
                ConcurrentStableDict(
                    {
                        "": _Response(
                            payload=_topic_page(
                                [
                                    "bad",
                                    {"name": "bms-sys-operation-other", "partition_count": 1},
                                    {"name": "bms-sys-operation", "partition_count": 4, "id": 9},
                                ],
                                total=3,
                            )
                        )
                    }
                )
            ),
            "http://msg",
            "demo",
            "sys",
            "bms-sys-operation",
        )
        assert found.namespace_disabled is False
        assert found.topic is not None and found.topic.get("partition_count") == 4

        assert (
            event_topics._find_topic(
                _Client(ConcurrentStableDict({"": _Response(payload=_body(0, None))})),
                "http://msg",
                "demo",
                "sys",
                "bms-sys-operation",
            )
            is None
        )

    def test_check_skips_disabled_namespace_with_warning(self) -> None:
        """校验：未启用命名空间按 350010 跳过并告警，不计缺口、退出码 0；启用主题正常通过。"""
        client = _Client(
            ConcurrentStableDict(
                {
                    "namespace=sys": _Response(
                        payload=_topic_page([{"name": "bms-sys-operation", "partition_count": 4}])
                    ),
                    "namespace=wf": _Response(status_code=400, payload=_body(350010)),
                }
            )
        )
        specs: ConcurrentStableList[event_topics._TopicSpec] = ConcurrentStableList(
            [_spec("bms-sys-operation", "sys"), _spec("bms-wf-task", "wf")]
        )

        code = event_topics._check(
            client,
            "http://msg",
            specs,
            ConcurrentStableList(["demo", "acme"]),
            audit=4,
            default=1,
            groups=ConcurrentStableDict(),
        )

        captured = self.capsys.readouterr()
        assert code == 0
        assert "[跳过] demo 命名空间未启用：wf（bms-wf-task）" in captured.out
        assert "[跳过] acme 命名空间未启用：wf（bms-wf-task）" in captured.out
        assert "主题校验通过：2 个租户 × 2 个主题" in captured.out
        assert "[缺口]" not in captured.err
        assert len(client.urls) == 4

    def test_check_reports_missing_partition_and_group_gaps(self) -> None:
        """校验：真实缺主题 / 分区不足 / 同组分区数不一致仍报缺口并退出码 1。"""
        client = _Client(
            ConcurrentStableDict(
                {
                    "keyword=bms-sys-operation": _Response(
                        payload=_topic_page([{"name": "bms-sys-operation", "partition_count": 2}])
                    ),
                    "keyword=bms-sys-login": _Response(
                        payload=_topic_page([{"name": "bms-sys-login", "partition_count": 4}])
                    ),
                    "keyword=bms-sys-user": _Response(status_code=500, payload=_body(999)),
                }
            )
        )
        specs: ConcurrentStableList[event_topics._TopicSpec] = ConcurrentStableList(
            [
                _spec("bms-sys-operation", "sys"),
                _spec("bms-sys-login", "sys"),
                _spec("bms-sys-user", "sys"),
            ]
        )
        groups: ConcurrentStableDict[str, ConcurrentStableList[str]] = ConcurrentStableDict(
            {"bms-audit-chain": ConcurrentStableList(["bms-sys-operation", "bms-sys-login"])}
        )

        code = event_topics._check(
            client,
            "http://msg",
            specs,
            ConcurrentStableList(["demo"]),
            audit=4,
            default=1,
            groups=groups,
        )

        captured = self.capsys.readouterr()
        assert code == 1
        assert "[缺口] demo sys/bms-sys-operation：分区 2 < 目标 4" in captured.err
        assert "[缺口] demo sys/bms-sys-user：主题不存在" in captured.err
        assert "demo 组 bms-audit-chain 的主题分区数不一致" in captured.err
        assert "[跳过]" not in captured.out

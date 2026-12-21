"""产品按业务单据反查实例契约（Kiwi 3606，05_03）。

覆盖 `GET /api/v1/wf/internal/instances`：
- 业务键 `business_type` / `business_id` 必填并精确过滤；状态逗号多值 IN（去重 / 闭集校验）、
  流程标识精确筛选、分页与默认 `started_at DESC, id DESC` 排序；
- 响应为 `BasePageResponse[ProcessInstanceSummary]`，不暴露变量 / 快照 / 审批记录 / 定义 XML；
- 参数错误 `10001`；无凭证 / 用户令牌 `401`；未授权消费方 / 网关票据 / 未声明业务域 `403 + 30001`。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

from typing import Any

import pytest

from tests_support.service_cases import WorkflowCase
from tests_support.service_token import service_http

pytestmark = pytest.mark.kiwi_id(3606)

_API = "/api/v1/wf"
_PROCESSES = _API + "/processes"
_INTERNAL = _API + "/internal/instances"
_HEAD = (
    '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:bms="http://bms.local/schema/bpmn" '
    'id="D1" targetNamespace="http://bms.local/bpmn">'
)
_TASK_ATTRS = ' bms:assigneeSource="user" bms:assigneeValue="1001" bms:multiRule="any"'
_BUSINESS_TYPE = "generic_document"


def _single_xml(name: str = "通用审批") -> str:
    """单用户任务通用流程（审批人为测试用户 1001）。"""
    return (
        _HEAD + f'<bpmn:process id="p_generic_query" name="{name}" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        f'<bpmn:userTask id="only" name="唯一审批"{_TASK_ATTRS}/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="only"/>'
        '<bpmn:sequenceFlow id="f2" sourceRef="only" targetRef="end"/>'
        "</bpmn:process></bpmn:definitions>"
    )


class TestBusinessInstanceQuery(WorkflowCase):
    """系统宿主真实服务：按业务单据反查过滤、排序、分页与鉴权。"""

    async def _publish(self, key: str) -> None:
        """保存并发布单节点流程。"""
        saved = await self.http.post(_PROCESSES, json={"definition_key": key, "bpmn_xml": _single_xml()})
        self.assert_no_error(saved)
        deployed = await self.http.post(f"{_PROCESSES}/{key}/deploy")
        self.assert_no_error(deployed)

    async def _start(self, key: str, business_id: str, idem_suffix: str) -> int:
        """管理端启动实例，返回实例主键。"""
        started = await self.http.post(
            _API + "/instances",
            json={"definition_key": key, "business_type": _BUSINESS_TYPE, "business_id": business_id},
            headers={"Idempotency-Key": self.slug(idem_suffix)},
        )
        self.assert_no_error(started)
        return int(started.json()["data"]["id"])

    async def _approve(self, business_id: str, idem_suffix: str) -> None:
        """审批当前业务单据的唯一待办（同意推进到结束）。"""
        todo = await self.http.get(
            _API + "/tasks/todo",
            params={"business_type": _BUSINESS_TYPE, "business_id": business_id},
        )
        self.assert_no_error(todo)
        items: Any = todo.json()["data"]["list"]
        assert len(items) == 1
        approved = await self.http.post(
            f"{_API}/tasks/{items[0]['id']}/approve",
            json={"action": "approve", "comment": "同意"},
            headers={"Idempotency-Key": self.slug(idem_suffix)},
        )
        self.assert_no_error(approved)
        assert approved.json()["data"]["status"] == "finished"

    async def test_query_filters_order_pagination_and_response_shape(self) -> None:
        """过滤 / 状态多值 / 分页 / 默认排序 / 响应字段 / 参数错误。"""
        key = self.slug("query_flow")
        await self._publish(key)
        doc_a = self.slug("doc_a")
        doc_b = self.slug("doc_b")
        instance_a1 = await self._start(key, doc_a, "st_a1")
        await self._approve(doc_a, "ap_a1")
        instance_a2 = await self._start(key, doc_a, "st_a2")
        instance_b1 = await self._start(key, doc_b, "st_b1")

        async with service_http("workflow", "biz", domains=("workflow",)) as client:
            both = await client.get(
                _INTERNAL,
                params={"business_type": _BUSINESS_TYPE, "business_id": doc_a},
            )
            self.assert_no_error(both)
            page: Any = both.json()["data"]
            assert page["total"] == 2
            assert [int(item["id"]) for item in page["list"]] == [instance_a2, instance_a1]
            first: Any = page["list"][0]
            assert first["business_type"] == _BUSINESS_TYPE and first["business_id"] == doc_a
            assert first["definition_key"] == key and first["definition_version"] == 1
            assert first["status"] == "running" and first["ended_at"] is None
            assert first["current_node_id"] == "only" and first["current_node_name"] == "唯一审批"
            assert first["initiator_id"] == "1001"
            assert "bpmn_xml" not in first
            assert "variables" not in first
            assert "engine_snapshot" not in first
            finished_item: Any = page["list"][1]
            assert finished_item["status"] == "finished" and finished_item["ended_at"] is not None

            only_b = await client.get(
                _INTERNAL,
                params={"business_type": _BUSINESS_TYPE, "business_id": doc_b},
            )
            self.assert_no_error(only_b)
            assert only_b.json()["data"]["total"] == 1
            assert int(only_b.json()["data"]["list"][0]["id"]) == instance_b1

            empty = await client.get(
                _INTERNAL,
                params={"business_type": _BUSINESS_TYPE, "business_id": self.slug("doc_missing")},
            )
            self.assert_no_error(empty)
            assert empty.json()["data"] == {"list": [], "total": 0, "page": 1, "size": 20}

            running = await client.get(
                _INTERNAL,
                params={"business_type": _BUSINESS_TYPE, "business_id": doc_a, "status": "running"},
            )
            self.assert_no_error(running)
            assert [int(item["id"]) for item in running.json()["data"]["list"]] == [instance_a2]

            finished = await client.get(
                _INTERNAL,
                params={"business_type": _BUSINESS_TYPE, "business_id": doc_a, "status": "finished"},
            )
            self.assert_no_error(finished)
            assert [int(item["id"]) for item in finished.json()["data"]["list"]] == [instance_a1]

            dedup = await client.get(
                _INTERNAL,
                params={
                    "business_type": _BUSINESS_TYPE,
                    "business_id": doc_a,
                    "status": "running, finished,running",
                },
            )
            self.assert_no_error(dedup)
            assert dedup.json()["data"]["total"] == 2

            rejected = await client.get(
                _INTERNAL,
                params={"business_type": _BUSINESS_TYPE, "business_id": doc_a, "status": "rejected"},
            )
            self.assert_no_error(rejected)
            assert rejected.json()["data"]["total"] == 0  # premise: own-data 按本用例命名空间派生 business_id 过滤

            by_key = await client.get(
                _INTERNAL,
                params={
                    "business_type": _BUSINESS_TYPE,
                    "business_id": doc_a,
                    "definition_key": key,
                },
            )
            self.assert_no_error(by_key)
            assert by_key.json()["data"]["total"] == 2

            other_key = await client.get(
                _INTERNAL,
                params={
                    "business_type": _BUSINESS_TYPE,
                    "business_id": doc_a,
                    "definition_key": self.slug("other_flow"),
                },
            )
            self.assert_no_error(other_key)
            assert other_key.json()["data"]["total"] == 0  # premise: own-data 按本用例命名空间派生 business_id 过滤

            page_one = await client.get(
                _INTERNAL,
                params={"business_type": _BUSINESS_TYPE, "business_id": doc_a, "page": 1, "size": 1},
            )
            self.assert_no_error(page_one)
            assert page_one.json()["data"]["total"] == 2
            assert [int(item["id"]) for item in page_one.json()["data"]["list"]] == [instance_a2]
            page_two = await client.get(
                _INTERNAL,
                params={"business_type": _BUSINESS_TYPE, "business_id": doc_a, "page": 2, "size": 1},
            )
            self.assert_no_error(page_two)
            assert [int(item["id"]) for item in page_two.json()["data"]["list"]] == [instance_a1]

            bad_status = await client.get(
                _INTERNAL,
                params={"business_type": _BUSINESS_TYPE, "business_id": doc_a, "status": "unknown"},
            )
            assert bad_status.json()["code"] == 10001
            blank_status = await client.get(
                _INTERNAL,
                params={"business_type": _BUSINESS_TYPE, "business_id": doc_a, "status": "  "},
            )
            assert blank_status.json()["code"] == 10001
            mixed_status = await client.get(
                _INTERNAL,
                params={"business_type": _BUSINESS_TYPE, "business_id": doc_a, "status": "running,bogus"},
            )
            assert mixed_status.json()["code"] == 10001
            bad_key = await client.get(
                _INTERNAL,
                params={
                    "business_type": _BUSINESS_TYPE,
                    "business_id": doc_a,
                    "definition_key": "BAD KEY!",
                },
            )
            assert bad_key.json()["code"] == 10001
            bad_page = await client.get(
                _INTERNAL,
                params={"business_type": _BUSINESS_TYPE, "business_id": doc_a, "page": 0},
            )
            assert bad_page.json()["code"] == 10001
            missing_type = await client.get(_INTERNAL, params={"business_id": doc_a})
            assert missing_type.json()["code"] == 10001
            missing_id = await client.get(_INTERNAL, params={"business_type": _BUSINESS_TYPE})
            assert missing_id.json()["code"] == 10001
            blank_type = await client.get(_INTERNAL, params={"business_type": "", "business_id": doc_a})
            assert blank_type.json()["code"] == 10001
            too_long = await client.get(
                _INTERNAL,
                params={"business_type": "t" * 65, "business_id": doc_a},
            )
            assert too_long.json()["code"] == 10001

    async def test_query_authentication_and_authorization(self) -> None:
        """无凭证 / 用户令牌 401；未授权消费方 / 网关 / 未声明业务域 403 + 30001。"""
        params = {"business_type": _BUSINESS_TYPE, "business_id": self.slug("doc_auth")}

        no_token = await self.http.get(_INTERNAL, params=params, headers={"Authorization": ""})
        assert no_token.status_code == 401
        user_token = await self.http.get(_INTERNAL, params=params)
        assert user_token.status_code == 401
        async with service_http("workflow", "gateway", domains=("workflow",)) as client:
            gateway = await client.get(_INTERNAL, params=params)
        assert gateway.status_code == 403 and gateway.json()["code"] == 30001
        async with service_http("workflow", "identity", domains=("workflow",)) as client:
            unauthorized = await client.get(_INTERNAL, params=params)
        assert unauthorized.status_code == 403 and unauthorized.json()["code"] == 30001
        async with service_http("workflow", "biz") as client:
            no_domain = await client.get(_INTERNAL, params=params)
        assert no_domain.status_code == 403 and no_domain.json()["code"] == 30001

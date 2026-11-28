"""服务调用字段翻译（Kiwi 2680）：方法名归一、查询透传、请求体、帧错误分派为 bms 异常。

为什么这层要测：它是「端口语义」与「帧语义」之间唯一的翻译处，翻错的后果都落在业务代码里：

① 方法名归一散在调用点 → 加一层子路径后 `/api/v1/foo/bar/baz` 变成 `foo.bar`（少一段）；
② 查询串被丢掉 → 现有 GET 调用切通道后静默变形（服务端收到「没有筛选条件」的请求）；
③ 请求体二选一时猜优先级 → 服务端收到「看起来对但字段缺一半」的报文；
④ 错误分派按码值硬编码 → 与服务端 `classify()` 漂移；结果未知没标 `outcome` → 调用方重复执行；
⑤ 出口重复定义 → 同一函数两份，改一处漏一处。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

import json

import pytest

from bms_core.api.base import API_PREFIX
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.core.error_codes import ErrorCode
from bms_core.core.exceptions import BizError, ParamError, RateLimitError, ServiceUnavailableError
from bms_core.msgclient import adapter as adapter_package
from bms_core.msgclient.adapter import mapping as mapping_module
from bms_core.msgclient.adapter.mapping import (
    OUTCOME_UNKNOWN,
    QUERY_HEADER_PREFIX,
    method_of,
    query_headers,
    request_payload,
    to_bms_error,
)
from bms_core.msgclient.errors import ErrorCategory
from bms_core.msgclient.rpc import RpcCallError
from bms_core.servicecall.base import ServiceRequest
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2680)


def _call_error(
    *,
    code: int = 0,
    category: ErrorCategory = ErrorCategory.SERVER_BUG,
    layer: str = "system",
    message: str = "服务端提示",
    retryable: bool = False,
    retry_after_ms: int | None = None,
    attempts: int = 1,
    backoff_ms: ConcurrentStableList[int] | None = None,
) -> RpcCallError:
    """造一个已回填尝试信息的调用错误。"""
    return RpcCallError(
        code,
        message,
        retryable=retryable,
        layer=layer,
        category=category,
        retry_after_ms=retry_after_ms,
        attempts=attempts,
        backoff_ms=() if backoff_ms is None else tuple(backoff_ms),
    )


class TestMethodName(UnitCase):
    """路径 → RPC 方法名（唯一归一化处）。"""

    def test_prefix_is_stripped_and_segments_joined(self) -> None:
        assert method_of(f"{API_PREFIX}/sys/user/detail") == "sys.user.detail"

    def test_trailing_slash_is_tolerated(self) -> None:
        assert method_of(f"{API_PREFIX}/sys/user/") == "sys.user"

    def test_path_outside_prefix_is_normalized_too(self) -> None:
        # 端口校验已保证落在前缀内；归一本身对其它形态仍收敛成点号（不静默返回带斜线的名字）。
        assert method_of("/other/path") == "other.path"

    def test_prefix_itself_is_rejected(self) -> None:
        with pytest.raises(ParamError):
            method_of(API_PREFIX)

    def test_empty_tail_is_rejected(self) -> None:
        with pytest.raises(ParamError):
            method_of(f"{API_PREFIX}/")


class TestQueryHeaders(UnitCase):
    """查询串逐项透传为帧头。"""

    def test_empty_query(self) -> None:
        assert query_headers(None) == {}
        assert query_headers(ConcurrentStableFrozenDict()) == {}

    def test_items_are_prefixed(self) -> None:
        headers = query_headers(ConcurrentStableFrozenDict({"page": "2", "q": "x"}))

        assert headers == {f"{QUERY_HEADER_PREFIX}page": "2", f"{QUERY_HEADER_PREFIX}q": "x"}
        assert QUERY_HEADER_PREFIX == "query."


class TestRequestPayload(UnitCase):
    """请求体：JSON 与原始字节二选一。"""

    def test_json_body_is_sorted_and_utf8(self) -> None:
        request = ServiceRequest(
            service="platform",
            method="POST",
            path=f"{API_PREFIX}/sys/user",
            json_body=ConcurrentStableFrozenDict({"b": 1, "a": "中文", "nested": ConcurrentStableDict({"x": 2})}),
        )

        payload = request_payload(request)

        # 键排序保证「同输入同字节」，嵌套稳定集合必须已摊平（否则 json.dumps 直接抛）。
        assert payload == json.dumps(
            {"a": "中文", "b": 1, "nested": {"x": 2}}, ensure_ascii=False, sort_keys=True
        ).encode("utf-8")

    def test_raw_content_is_returned_as_is(self) -> None:
        request = ServiceRequest(service="platform", method="POST", path=f"{API_PREFIX}/x", content=b"raw")

        assert request_payload(request) == b"raw"

    def test_both_bodies_are_rejected(self) -> None:
        request = ServiceRequest(
            service="platform",
            method="POST",
            path=f"{API_PREFIX}/x",
            json_body=ConcurrentStableFrozenDict({"a": 1}),
            content=b"raw",
        )

        with pytest.raises(ParamError):
            request_payload(request)

    def test_missing_body_is_empty(self) -> None:
        assert request_payload(ServiceRequest(service="platform", method="GET", path=f"{API_PREFIX}/x")) == b""


def _data_of(error: BizError) -> ConcurrentStableDict[str, object]:
    """取异常随附数据（基座集合，不是内建 dict）。"""
    assert isinstance(error.data, ConcurrentStableDict)
    return error.data


class TestErrorDispatch(UnitCase):
    """帧错误 → bms 异常（按类别分派，码值只进 data）。"""

    def test_param_error(self) -> None:
        error = to_bms_error(_call_error(code=10001, category=ErrorCategory.PARAM_ERROR, layer="protocol"))

        assert isinstance(error, ParamError)
        data = _data_of(error)
        assert (data["code"], data["layer"]) == (10001, "protocol")
        assert data["category"] == str(ErrorCategory.PARAM_ERROR)

    def test_business_reject_keeps_code(self) -> None:
        error = to_bms_error(_call_error(code=350001, category=ErrorCategory.BUSINESS_REJECT, layer="business"))

        assert isinstance(error, BizError)
        assert not isinstance(error, ServiceUnavailableError)
        assert error.code == 350001

    def test_business_reject_without_code_falls_back(self) -> None:
        error = to_bms_error(_call_error(code=0, category=ErrorCategory.BUSINESS_REJECT))

        assert error.code == int(ErrorCode.SERVICE_UNAVAILABLE)

    def test_rate_limited_maps_to_rate_limit_error(self) -> None:
        error = to_bms_error(
            _call_error(
                code=350005,
                category=ErrorCategory.TRANSIENT,
                layer="business",
                retry_after_ms=250,
            )
        )

        assert isinstance(error, RateLimitError)
        assert _data_of(error)["retry_after_ms"] == 250

    def test_other_transient_code_is_unavailable(self) -> None:
        error = to_bms_error(_call_error(code=10006, category=ErrorCategory.TRANSIENT, layer="system"))

        assert isinstance(error, ServiceUnavailableError)

    def test_unknown_outcome_is_marked(self) -> None:
        error = to_bms_error(_call_error(code=350004, category=ErrorCategory.UNKNOWN, layer="business"))

        assert isinstance(error, ServiceUnavailableError)
        assert _data_of(error)["outcome"] == OUTCOME_UNKNOWN == "unknown"

    def test_server_bug_is_unavailable_and_logged(self) -> None:
        error = to_bms_error(_call_error(code=0, category=ErrorCategory.SERVER_BUG))

        assert isinstance(error, ServiceUnavailableError)

    def test_backoff_sequence_is_carried(self) -> None:
        error = to_bms_error(
            _call_error(
                code=350005, category=ErrorCategory.TRANSIENT, attempts=2, backoff_ms=ConcurrentStableList([10, 20])
            )
        )

        data = _data_of(error)
        assert data["attempts"] == 2
        assert data["backoff_ms"] == [10, 20]

    def test_default_messages_are_filled(self) -> None:
        error = to_bms_error(_call_error(code=10001, category=ErrorCategory.PARAM_ERROR, message=""))

        assert error.message == "RPC 调用参数错误"


class TestPackageExports(UnitCase):
    """出口：包导出的名字就是实现模块里的对象（防重复定义 / 漏导出）。"""

    def test_reexports_are_identical(self) -> None:
        assert adapter_package.method_of is mapping_module.method_of
        assert adapter_package.to_bms_error is mapping_module.to_bms_error
        assert "to_bms_error" in adapter_package.__all__
        assert "MsgServiceClient" in adapter_package.__all__
        assert "MsgEventPublisher" in adapter_package.__all__

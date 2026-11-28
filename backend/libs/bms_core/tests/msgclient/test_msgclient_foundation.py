"""客户端基座（Kiwi 2661）：名称校验、值对象、header 编解码、消息体口径与协议异常。

为什么这层要测：这几个小件是 RPC 的「入口判据」，错一处就在最外层失真：
① 名称正则放宽 → 非法服务名进路由表，抓包时才发现两个服务撞名；
② header 解成非 Map / 非字符串键不拒 → 跨语言映射歧义，消费端拿不到键；
③ 内容类型做白名单拒绝 → 「新增格式必须先改 broker」，与透明转发原则直接冲突；
④ 压缩标记不自洽 → 消费端按「没压」解一段压缩字节，报错点离真正出错的地方很远。
"""

# pyright: reportMissingTypeStubs=false, reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

from typing import Any, cast

import msgpack
import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.exceptions import ParamError
from bms_core.msgclient.codec import decode_header, encode_header
from bms_core.msgclient.constants import (
    FRAME_INVALID_CODE,
    PAYLOAD_TOO_LARGE_CODE,
    RPC_METHOD_MAX_LENGTH,
    RPC_METHOD_PATTERN,
    RPC_SERVICE_MAX_LENGTH,
    RPC_SERVICE_PATTERN,
    VERSION_UNSUPPORTED_CODE,
)
from bms_core.msgclient.errors import (
    ErrorCategory,
    MsgError,
    MsgFrameInvalidError,
    MsgPayloadTooLargeError,
    MsgVersionUnsupportedError,
    Outcome,
)
from bms_core.msgclient.naming import ensure_rpc_name
from bms_core.msgclient.payload import (
    COMPRESSION_GZIP,
    COMPRESSION_NONE,
    CONTENT_TYPE_JSON,
    CONTENT_TYPE_MSGPACK,
    DEFAULT_CONTENT_TYPE,
    KNOWN_COMPRESSIONS,
    KNOWN_CONTENT_TYPES,
    STATUS_DEFAULT,
    ensure_compression_flag,
    normalize_compression,
    normalize_content_type,
    payload_contract,
    split_content_type,
)
from bms_core.msgclient.values import RpcCall, RpcReply
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2661)


class TestRpcName(UnitCase):
    """服务标识 / 方法名形态校验。"""

    def test_valid_names_pass(self) -> None:
        ensure_rpc_name("demo-service", "user.get_by_id")

    def test_invalid_service_rejected(self) -> None:
        with pytest.raises(ParamError) as caught:
            ensure_rpc_name("demo/service", "get")

        assert "RPC 服务标识形态非法" in str(caught.value)

    def test_invalid_method_rejected(self) -> None:
        with pytest.raises(ParamError) as caught:
            ensure_rpc_name("demo", "get user")

        assert "RPC 方法名形态非法" in str(caught.value)

    def test_length_boundaries(self) -> None:
        service = "s" * RPC_SERVICE_MAX_LENGTH
        method = "m" * RPC_METHOD_MAX_LENGTH

        ensure_rpc_name(service, method)
        assert RPC_SERVICE_PATTERN.match(service) is not None
        assert RPC_SERVICE_PATTERN.match(service + "s") is None
        assert RPC_METHOD_PATTERN.match(method + "m") is None


class TestValueObjects(UnitCase):
    """RpcCall / RpcReply 的数据形状。"""

    def test_rpc_call_defaults(self) -> None:
        call = RpcCall(
            service="demo",
            method="get",
            payload=b"{}",
            headers=ConcurrentStableDict({"h": "v"}),
            tenant="t1",
        )

        assert call.trace_id is None
        assert call.caller is None
        assert call.deadline_ms is None
        assert call.retry_budget is None
        assert call.idempotency_key is None

    def test_rpc_reply_defaults(self) -> None:
        reply = RpcReply()

        assert reply.payload == b""
        assert reply.headers.to_list() == []

    def test_rpc_reply_headers_are_independent(self) -> None:
        first = RpcReply()
        second = RpcReply()

        first.headers.set("k", "v")

        assert second.headers.to_list() == []


class TestHeaderCodec(UnitCase):
    """header 的 MessagePack 编解码。"""

    def test_roundtrip(self) -> None:
        raw = encode_header({"a": 1, "b": "中文", "c": [1, 2]})

        decoded = decode_header(raw)

        assert decoded.get("a") == 1
        assert decoded.get("b") == "中文"
        assert decoded.get("c") == [1, 2]

    def test_decode_accepts_memoryview(self) -> None:
        raw = encode_header({"a": 1})

        assert decode_header(memoryview(raw)).get("a") == 1

    def test_decode_rejects_broken_bytes(self) -> None:
        with pytest.raises(MsgFrameInvalidError) as caught:
            decode_header(b"\xc1")

        assert "不是合法的 MessagePack" in str(caught.value)

    def test_decode_rejects_non_map(self) -> None:
        with pytest.raises(MsgFrameInvalidError) as caught:
            decode_header(msgpack.packb([1, 2]))

        assert "必须是 MessagePack Map" in str(caught.value)

    def test_decode_rejects_non_string_key(self) -> None:
        raw = msgpack.packb({1: "v"})

        with pytest.raises(MsgFrameInvalidError) as caught:
            decode_header(raw)

        assert "header 键必须为字符串" in str(caught.value)

    def test_encode_rejects_non_string_key(self) -> None:
        header: Any = cast("Any", {1: "v"})

        with pytest.raises(MsgFrameInvalidError):
            encode_header(header)


class TestContentType(UnitCase):
    """内容类型：截参数、小写、语法校验与透传。"""

    def test_split_strips_parameters_and_lowercases(self) -> None:
        assert split_content_type("Application/JSON; charset=utf-8") == "application/json"

    def test_default_when_missing(self) -> None:
        assert normalize_content_type(None) == DEFAULT_CONTENT_TYPE
        assert normalize_content_type("  ") == DEFAULT_CONTENT_TYPE
        assert normalize_content_type(";charset=utf-8") == DEFAULT_CONTENT_TYPE

    def test_known_type_passes(self) -> None:
        assert normalize_content_type(CONTENT_TYPE_JSON) == CONTENT_TYPE_JSON
        assert normalize_content_type("TEXT/PLAIN") == "text/plain"

    def test_unknown_but_valid_type_passes(self) -> None:
        assert normalize_content_type("application/x-custom+json") == "application/x-custom+json"

    def test_invalid_shape_rejected(self) -> None:
        with pytest.raises(ParamError) as caught:
            normalize_content_type("application")

        assert "content_type 须为 type/subtype" in str(caught.value)

    def test_too_long_rejected(self) -> None:
        with pytest.raises(ParamError):
            normalize_content_type("a/" + "b" * 300)

    def test_known_types_table(self) -> None:
        assert KNOWN_CONTENT_TYPES[CONTENT_TYPE_MSGPACK] == STATUS_DEFAULT
        assert len(KNOWN_CONTENT_TYPES) == 5


class TestCompression(UnitCase):
    """压缩算法名与标记自洽。"""

    def test_default_none(self) -> None:
        assert normalize_compression(None) == COMPRESSION_NONE
        assert normalize_compression("  ") == COMPRESSION_NONE

    def test_known_algorithm_normalized(self) -> None:
        assert normalize_compression(" GZIP ") == COMPRESSION_GZIP

    def test_unknown_algorithm_rejected(self) -> None:
        with pytest.raises(ParamError) as caught:
            normalize_compression("brotli")

        assert "compression 不支持" in str(caught.value)

    def test_flag_and_algorithm_must_agree(self) -> None:
        ensure_compression_flag(compressed=True, compression=COMPRESSION_GZIP)
        ensure_compression_flag(compressed=False, compression=COMPRESSION_NONE)

        with pytest.raises(MsgFrameInvalidError) as caught:
            ensure_compression_flag(compressed=True, compression=COMPRESSION_NONE)
        assert "已置位但 header 未给" in str(caught.value)

        with pytest.raises(MsgFrameInvalidError) as caught:
            ensure_compression_flag(compressed=False, compression=COMPRESSION_GZIP)
        assert "却声明了 compression" in str(caught.value)

    def test_compression_whitelist(self) -> None:
        assert COMPRESSION_NONE in KNOWN_COMPRESSIONS
        assert len(KNOWN_COMPRESSIONS) == 5


class TestPayloadContract(UnitCase):
    """消息体契约片段。"""

    def test_contract_sections(self) -> None:
        contract = payload_contract()

        content_types: Any = contract.get("payload_content_types")
        rules: Any = contract.get("payload_rules")
        assert len(content_types) == 5
        assert contract.get("compressions") == list(KNOWN_COMPRESSIONS)
        assert rules.get("default_content_type") == CONTENT_TYPE_MSGPACK
        assert "transparent" not in str(rules)


class TestProtocolErrors(UnitCase):
    """协议异常码位与类别枚举。"""

    def test_error_categories(self) -> None:
        assert ErrorCategory.PARAM_ERROR == "param_error"
        assert ErrorCategory.TRANSIENT == "transient"
        assert ErrorCategory.SERVER_BUG == "server_bug"
        assert len(list(ErrorCategory)) == 5

    def test_outcome_values(self) -> None:
        assert Outcome.OK == "ok"
        assert Outcome.UNKNOWN == "unknown"
        assert Outcome.FAILED == "failed"

    def test_frame_invalid_error(self) -> None:
        error = MsgFrameInvalidError("坏帧")

        assert isinstance(error, MsgError)
        assert error.code == FRAME_INVALID_CODE
        assert error.http_status == 400
        assert str(error) == "坏帧"

    def test_payload_too_large_error(self) -> None:
        error = MsgPayloadTooLargeError()

        assert error.code == PAYLOAD_TOO_LARGE_CODE
        assert error.http_status == 413
        assert str(error) == f"error.{PAYLOAD_TOO_LARGE_CODE}"

    def test_version_unsupported_error(self) -> None:
        error = MsgVersionUnsupportedError("版本不支持")

        assert error.code == VERSION_UNSUPPORTED_CODE
        assert error.http_status == 400
        assert error.data is None

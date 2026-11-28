"""帧线格式（Kiwi 2665）：编解码、长度上限、版本、批量切帧与单帧约束。

为什么这层要测：帧是**唯一线格式**，解析错一次就意味着「这条连接上的后续字节全错位」：
① 先按声明长度读内容 → 一条「声明 4 GB 但只发 10 B」的帧就能打爆内存；
② 长度上限只在编码侧判 → 对端可以发超大 header，服务端照单全收；
③ 主版本不等却继续解 → 两套语义读同一串字节，错位无声扩散；
④ 批量切帧把不完整尾包当完整帧 → 半帧解出假 header，后面的帧全部错位。
"""

# pyright: reportMissingTypeStubs=false, reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

import struct
from typing import Any, cast

import msgpack
import pytest

from bms_core.msgclient.errors import MsgFrameInvalidError, MsgPayloadTooLargeError, MsgVersionUnsupportedError
from bms_core.msgclient.frame import (
    FRAME_HEADER_BYTES,
    FRAME_MAGIC,
    MAX_FRAME_BYTES,
    MAX_FRAME_HEADER_BYTES,
    MAX_FRAME_PAYLOAD_BYTES,
    PROTOCOL_MAJOR,
    PROTOCOL_MINOR,
    PROTOCOL_VERSION,
    FrameFlags,
    FrameType,
    decode_frame,
    decode_frames,
    encode_frame,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2665)

_HEADER = struct.Struct(">2sBBBHII")


def _raw_frame(
    *,
    magic: bytes = FRAME_MAGIC,
    major: int = PROTOCOL_MAJOR,
    minor: int = PROTOCOL_MINOR,
    frame_type: int = int(FrameType.RPC),
    flags: int = 0,
    header: bytes | None = None,
    header_len: int | None = None,
    payload_len: int = 0,
    payload: bytes = b"",
) -> bytes:
    """手工拼一帧（可声明与实际不一致，用于越界用例）。"""
    raw_header: bytes = cast("bytes", msgpack.packb({}) if header is None else header)
    declared_header = len(raw_header) if header_len is None else header_len
    prefix = _HEADER.pack(magic, major, minor, frame_type, flags, declared_header, payload_len)
    return prefix + raw_header + payload


class TestConstants(UnitCase):
    """协议常量与派生上限。"""

    def test_constants(self) -> None:
        assert FRAME_MAGIC == b"MS"
        assert FRAME_HEADER_BYTES == 15
        assert f"{PROTOCOL_MAJOR}.{PROTOCOL_MINOR}" == PROTOCOL_VERSION
        assert MAX_FRAME_BYTES == FRAME_HEADER_BYTES + MAX_FRAME_HEADER_BYTES + MAX_FRAME_PAYLOAD_BYTES

    def test_frame_type_groups(self) -> None:
        assert FrameType.PUBLISH == 1
        assert FrameType.ERROR == 16
        assert FrameType.RPC == 48


class TestEncode(UnitCase):
    """编码：往返、版本与上限。"""

    def test_roundtrip(self) -> None:
        raw = encode_frame(
            frame_type=int(FrameType.RPC),
            header={"request_id": "r-1"},
            flags=FrameFlags.RESPONSE,
            payload=b"body",
        )

        frame = decode_frame(raw)

        assert frame.frame_type == int(FrameType.RPC)
        assert frame.flags & FrameFlags.RESPONSE
        assert frame.version == (PROTOCOL_MAJOR, PROTOCOL_MINOR)
        assert frame.header.get("request_id") == "r-1"
        assert bytes(frame.payload) == b"body"

    def test_accepts_memoryview_payload(self) -> None:
        raw = encode_frame(frame_type=1, header={}, payload=memoryview(b"abc"))

        assert bytes(decode_frame(raw).payload) == b"abc"

    def test_version_out_of_byte_range(self) -> None:
        with pytest.raises(MsgFrameInvalidError) as caught:
            encode_frame(frame_type=1, header={}, version=(256, 0))

        assert "协议版本超出单字节范围" in str(caught.value)

    def test_header_too_large(self) -> None:
        with pytest.raises(MsgPayloadTooLargeError) as caught:
            encode_frame(frame_type=1, header={"big": "x" * (MAX_FRAME_HEADER_BYTES + 1)})

        assert "帧头超过上限" in str(caught.value)

    def test_payload_too_large(self) -> None:
        with pytest.raises(MsgPayloadTooLargeError) as caught:
            encode_frame(frame_type=1, header={}, payload=b"x" * (MAX_FRAME_PAYLOAD_BYTES + 1))

        assert "消息体超过上限" in str(caught.value)


class TestDecode(UnitCase):
    """解码：结构、版本、上限与批量切帧。"""

    def test_multiple_frames_and_partial_tail(self) -> None:
        first = encode_frame(frame_type=1, header={"i": 1})
        second = encode_frame(frame_type=2, header={"i": 2})
        partial = encode_frame(frame_type=3, header={"i": 3})[:-2]

        batch = decode_frames(first + second + partial)

        assert [frame.header.get("i") for frame in batch.frames] == [1, 2]
        assert batch.consumed == len(first) + len(second)

    def test_partial_only(self) -> None:
        batch = decode_frames(encode_frame(frame_type=1, header={})[:5])

        assert batch.frames.to_list() == []
        assert batch.consumed == 0

    def test_bad_magic(self) -> None:
        with pytest.raises(MsgFrameInvalidError) as caught:
            decode_frames(_raw_frame(magic=b"XX"))

        assert "magic 不符" in str(caught.value)

    def test_unsupported_major(self) -> None:
        with pytest.raises(MsgVersionUnsupportedError) as caught:
            decode_frames(_raw_frame(major=PROTOCOL_MAJOR + 1))

        assert "协议主版本不支持" in str(caught.value)

    def test_accepts_other_minor(self) -> None:
        frame = decode_frame(_raw_frame(minor=99))

        assert frame.version == (PROTOCOL_MAJOR, 99)

    def test_header_length_over_limit(self) -> None:
        with pytest.raises(MsgPayloadTooLargeError):
            decode_frames(_raw_frame(header_len=MAX_FRAME_HEADER_BYTES + 1))

    def test_payload_length_over_limit(self) -> None:
        with pytest.raises(MsgPayloadTooLargeError):
            decode_frames(_raw_frame(payload_len=MAX_FRAME_PAYLOAD_BYTES + 1))

    def test_declared_length_beyond_buffer_is_incomplete_not_allocated(self) -> None:
        batch = decode_frames(_raw_frame(header_len=1000, payload_len=1000))

        assert batch.frames.to_list() == []
        assert batch.consumed == 0

    def test_bad_header_bytes(self) -> None:
        with pytest.raises(MsgFrameInvalidError):
            decode_frames(_raw_frame(header=b"\xc1"))

    def test_unknown_type_is_preserved(self) -> None:
        frame = decode_frame(_raw_frame(frame_type=99))

        assert frame.frame_type == 99

    def test_flags_are_decoded(self) -> None:
        flags = int(FrameFlags.COMPRESSED | FrameFlags.END_OF_STREAM | FrameFlags.RESPONSE)

        frame = decode_frame(_raw_frame(flags=flags))

        assert frame.flags & FrameFlags.COMPRESSED
        assert frame.flags & FrameFlags.END_OF_STREAM
        assert frame.flags & FrameFlags.RESPONSE


class TestDecodeSingle(UnitCase):
    """单帧约束：恰好一帧、无多余字节。"""

    def test_exactly_one_frame(self) -> None:
        raw = encode_frame(frame_type=1, header={"a": 1})

        assert decode_frame(raw).header.get("a") == 1

    def test_empty_buffer_rejected(self) -> None:
        with pytest.raises(MsgFrameInvalidError) as caught:
            decode_frame(b"")

        assert "须恰好是一帧" in str(caught.value)

    def test_two_frames_rejected(self) -> None:
        raw = encode_frame(frame_type=1, header={}) + encode_frame(frame_type=2, header={})

        with pytest.raises(MsgFrameInvalidError):
            decode_frame(raw)

    def test_trailing_bytes_rejected(self) -> None:
        with pytest.raises(MsgFrameInvalidError):
            decode_frame(encode_frame(frame_type=1, header={}) + b"\x00")


class TestFramePayloadView(UnitCase):
    """payload 是对原缓冲的视图（零拷贝口径）。"""

    def test_payload_length_matches_declaration(self) -> None:
        raw = encode_frame(frame_type=1, header={}, payload=b"12345")

        frame: Any = decode_frame(raw)

        assert len(frame.payload) == 5
        assert bytes(frame.payload) == b"12345"

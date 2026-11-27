"""错误断言三形态（Kiwi 2317）。

重写口径：属**纯单元**（异常 / 响应 / 字典三种 target 的替身），不碰共享库。
重点覆盖「一次列出全部偏差」与「成功断言的反向」——这两条以前没测。
"""

from __future__ import annotations

from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.testing import assert_error, assert_no_error
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2317)


class _FakeError(Exception):
    """带业务码 / 状态码的异常替身。"""

    code = 30010
    status_code = 403
    message = "职责互斥"


class _FakeResponse:
    """HTTP 响应替身（只实现 `status_code` 与 `json`）。"""

    def __init__(self, status_code: int, payload: Any) -> None:
        """保存状态码与响应体。

        Args:
            status_code: HTTP 状态码。
            payload: 响应体。
        """
        self.status_code = status_code
        self._payload = payload

    def json(self) -> Any:
        """返回响应体。

        Returns:
            Any: 响应体。
        """
        return self._payload


class TestAssertError(UnitCase):
    """错误断言的三种 target 形态与偏差汇总。"""

    async def test_accepts_exception(self) -> None:
        """异常形态：按 `code` / `status_code` / `message` 断言。"""
        assert_error(_FakeError(), code=30010, status=403, message="职责")

    async def test_accepts_response(self) -> None:
        """响应形态：状态码取 `status_code`，业务码取 JSON。"""
        response = _FakeResponse(403, {"code": 30010, "message": "职责互斥"})

        assert_error(response, code=30010, status=403)

    async def test_accepts_mapping_and_string_digits(self) -> None:
        """字典形态：`status` / `status_code` 都认，数字字符串按整数比较。"""
        assert_error({"code": 10001, "status": 400}, code=10001, status=400)
        assert_error({"code": "10001", "status_code": "400"}, code=10001, status=400)

    async def test_reports_all_mismatches_at_once(self) -> None:
        """不匹配：一次列出 code / status / message 三类偏差（不让人一轮修一个）。"""
        with pytest.raises(AssertionError) as excinfo:
            assert_error(_FakeError(), code=1, status=500, message="不存在")

        message = str(excinfo.value)
        assert "code 期望 1" in message
        assert "status 期望 500" in message
        assert "message 期望包含" in message

    async def test_rejects_unknown_target(self) -> None:
        """无法识别的 target：抛 `TypeError`（防误用成「什么都没断言」）。"""
        with pytest.raises(TypeError):
            assert_error(object())

    async def test_bool_status_is_not_compared(self) -> None:
        """布尔值不是整数：归 None 后不参与比较（避免 `True == 1` 的误判）。"""
        assert_error({"code": 10001, "status": True}, code=10001)

    async def test_non_dict_payload_keeps_status_only(self) -> None:
        """`json()` 返回非字典：业务码无从取，只按 HTTP 状态断言。"""

        class _ListBody:
            status_code = 500

            def json(self) -> ConcurrentStableList[int]:
                return ConcurrentStableList()

        assert_error(_ListBody(), status=500)


class TestAssertNoError(UnitCase):
    """成功断言的正反两路。"""

    async def test_accepts_success_shapes(self) -> None:
        """成功断言：2xx / 业务码 0 / 无业务码都放行。"""
        assert_no_error(_FakeResponse(200, {"code": 0}))
        assert_no_error({"status": 204})
        assert_no_error({"code": 0, "status": 200})

    async def test_rejects_error_status_and_code(self) -> None:
        """成功断言的反向：4xx 以上或非 0 业务码都必须红，且消息带实际值。"""
        with pytest.raises(AssertionError, match="实际 status=500") as excinfo:
            assert_no_error({"status": 500})
        assert "500" in str(excinfo.value)

        with pytest.raises(AssertionError, match="实际 code=10001") as excinfo2:
            assert_no_error({"code": 10001})
        assert "10001" in str(excinfo2.value)

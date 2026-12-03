"""认证域 DTO：会话签发结果是不可变值对象（出口只交契约，不交实现）。

`IssuedSession` 是域外唯一能拿到的「签发结果」形态：cookie 下发只读 `refresh_token` /
`refresh_expires_in`，响应体只读 `access_token` / `access_expires_in` / `token_type`。不可变保证
消费方不会顺手改字段再把脏值传回。
"""

# 冻结语义用例必须真赋值一次以断言 `FrozenInstanceError`（只读属性正是被测行为）
# pyright: reportAttributeAccessIssue=false

from __future__ import annotations

import dataclasses
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_identity.domains.auth.dto import IssuedSession
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3450)


def _issued(**overrides: object) -> IssuedSession:
    """造一个签发结果（可按需覆盖字段）。

    Args:
        **overrides: 字段覆盖。

    Returns:
        IssuedSession: 签发结果。
    """
    values: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "access_token": "access-1",
            "refresh_token": "refresh-1",
            "access_expires_in": 1800,
            "refresh_expires_in": 1_209_600,
            "session_id": "7001",
        }
    )
    for key, value in overrides.items():
        values.set(key, value)
    return cast("Any", IssuedSession)(**values)


class TestIssuedSession(ServiceUnitCase):
    """值对象形态与默认值。"""

    async def test_is_frozen_dataclass(self) -> None:
        """冻结数据类：字段一改即 `FrozenInstanceError`。"""
        issued = _issued()

        assert dataclasses.is_dataclass(issued)
        with pytest.raises(dataclasses.FrozenInstanceError):
            issued.access_token = "tampered"

    async def test_defaults(self) -> None:
        """`remember_me` 缺省 True、`token_type` 缺省 Bearer。"""
        issued = _issued()

        assert issued.remember_me is True
        assert issued.token_type == "Bearer"

    async def test_session_id_is_shared_jti_semantics(self) -> None:
        """会话 id 与双 token 同值语义由字段承载（签发侧保证，DTO 只透传）。"""
        issued = _issued(session_id="9009")

        assert issued.session_id == "9009"

    async def test_equality_is_by_value(self) -> None:
        """同值即相等（便于断言整份签发结果）。"""
        assert _issued() == _issued()
        assert _issued(remember_me=False) != _issued()

    async def test_field_set_is_stable(self) -> None:
        """字段清单固定（增删字段属契约变更，须走契约版本）。"""
        names = [field.name for field in dataclasses.fields(IssuedSession)]

        assert names == [
            "access_token",
            "refresh_token",
            "access_expires_in",
            "refresh_expires_in",
            "session_id",
            "remember_me",
            "token_type",
        ]

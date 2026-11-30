"""通知类型常量（Kiwi 2928）。

为什么钉住：通知类型是生产方（业务请求事件）与消费方（通知落库 + 渲染分支）的共用闭集。
清单漏项会让合法业务请求被 `build_requested_envelope` 拒掉，多出未登记类型则消费侧没有渲染分支；
单值常量与清单必须同源，不能各写一份。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenList
from bms_core.notification.types import (
    NOTIFICATION_TYPE_ALERT,
    NOTIFICATION_TYPE_APPROVAL,
    NOTIFICATION_TYPE_IMPORT,
    NOTIFICATION_TYPE_SYSTEM,
    NOTIFICATION_TYPES,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2928)


class TestNotificationTypes(UnitCase):
    """通知类型：单值固定 + 清单插入序冻结。"""

    def test_single_values_are_stable(self) -> None:
        """四类取值是跨服务契约，不得改名。"""
        assert NOTIFICATION_TYPE_SYSTEM == "system"
        assert NOTIFICATION_TYPE_APPROVAL == "approval"
        assert NOTIFICATION_TYPE_ALERT == "alert"
        assert NOTIFICATION_TYPE_IMPORT == "import"

    def test_catalog_is_frozen_list_in_declared_order(self) -> None:
        """清单是冻结集合类，顺序与声明一致（消费侧按此顺序渲染）。"""
        assert isinstance(NOTIFICATION_TYPES, ConcurrentStableFrozenList)
        assert list(NOTIFICATION_TYPES) == ["system", "approval", "alert", "import"]

    def test_catalog_covers_every_single_value(self) -> None:
        """四个单值常量都在清单内且无重复（同源，不漏不多）。"""
        expected = {
            NOTIFICATION_TYPE_SYSTEM,
            NOTIFICATION_TYPE_APPROVAL,
            NOTIFICATION_TYPE_ALERT,
            NOTIFICATION_TYPE_IMPORT,
        }

        assert set(NOTIFICATION_TYPES) == expected
        assert len(list(NOTIFICATION_TYPES)) == len(expected)

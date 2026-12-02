"""作用域资源类型契约（Kiwi 3332）：两态字段、派生有效态与运营态变更边界。

口径：
- `status` 是产品声明态、`admin_status` 是平台运营态、`effective_status` 是派生值（两者都启用
  才 enabled），三者同时下发；
- 运营态变更请求只承载 `admin_status`（1~16 字符），不接受其它字段。
"""

# pyright: reportArgumentType=false, reportCallIssue=false
# 理由：契约用例刻意用越界长度 / 缺字段 / 多余字段构造入参，静态类型拒绝这些形态，
# 而它们正是运行期校验要拦的边界（口径同第 71 批契约用例）。

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_platform.domains.platform_registry.schemas.scope_resource import (
    ScopeResourceTypeResponse,
    ScopeResourceTypeStatusRequest,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3332)


class TestScopeResourceTypeResponse(PlatformUnitCase):
    """记录响应。"""

    def test_keeps_three_states_separate(self) -> None:
        """声明态 / 运营态 / 派生态三列同在下发。"""
        model = ScopeResourceTypeResponse(
            resource_type_key="msg.topic",
            name="主题",
            name_pattern="^[a-z][a-z0-9_]*$",
            max_length=64,
            retention_days=0,
            removal_policy="archive",
            product_key="platform",
            status="enabled",
            admin_status="disabled",
            effective_status="disabled",
            declaration_version=2,
        )

        payload = model.model_dump(mode="json")
        assert payload["status"] == "enabled"
        assert payload["admin_status"] == "disabled"
        assert payload["effective_status"] == "disabled"
        assert payload["declaration_version"] == 2

    def test_requires_all_fields(self) -> None:
        """十一项字段齐备（缺任一即拒）。"""
        with pytest.raises(ValidationError):
            ScopeResourceTypeResponse(
                resource_type_key="msg.topic",
                name="主题",
            )

    def test_extra_forbidden(self) -> None:
        """运营字段（操作人 / 停用时间）不在响应面。"""
        with pytest.raises(ValidationError):
            ScopeResourceTypeResponse(
                resource_type_key="msg.topic",
                name="主题",
                name_pattern=".*",
                max_length=64,
                retention_days=0,
                removal_policy="archive",
                product_key="platform",
                status="enabled",
                admin_status="enabled",
                effective_status="enabled",
                declaration_version=1,
                disabled_by=1001,
            )


class TestScopeResourceTypeStatusRequest(PlatformUnitCase):
    """运营态变更请求。"""

    def test_length_bounds(self) -> None:
        """运营态 1~16 字符，越界即拒。"""
        ScopeResourceTypeStatusRequest(admin_status="disabled")
        with pytest.raises(ValidationError):
            ScopeResourceTypeStatusRequest(admin_status="")
        with pytest.raises(ValidationError):
            ScopeResourceTypeStatusRequest(admin_status="x" * 17)

    def test_admin_status_required(self) -> None:
        """运营态必填。"""
        with pytest.raises(ValidationError):
            ScopeResourceTypeStatusRequest()

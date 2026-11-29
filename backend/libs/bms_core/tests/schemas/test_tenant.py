"""租户自助路由契约（Kiwi 2715）：摘要 / 概览、切换请求与结果、品牌信息响应。

为什么钉住：切换租户的响应用 `applied` / `mode` / `reissue_token` / `token` 四个字段表达
「换到哪个库、这次是否已生效、要不要重取令牌」——前端按 `reissue_token` 决定是否重发请求，
这一位写错会出现「已切到新租户但仍拿旧令牌」的错配，表现是跨租户 403 或读到上一个租户的数据。
品牌响应的 `primary_color` / `default_mode` 必填，`name` / `logo` 可为空由消费方回退。
"""

# pyright: reportArgumentType=false

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.schemas.tenant import (
    TenantBrandResponse,
    TenantSelfOverviewResponse,
    TenantSummaryResponse,
    TenantSwitchRequest,
    TenantSwitchResponse,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2715)


class TestSummary(UnitCase):
    """租户摘要与自助概览。"""

    async def test_summary_optional_fields(self) -> None:
        """摘要只要求标识与名称，编码 / Logo / 角色名可空（占位实现以租户编码充当标识）。"""
        summary = TenantSummaryResponse(id="t1", name="租户一")

        assert summary.code is None
        assert summary.logo is None
        assert summary.role_name is None

    async def test_overview_defaults(self) -> None:
        """概览缺省空集合、无当前租户、单租户（`multi_tenant=false`）。"""
        overview = TenantSelfOverviewResponse()

        assert isinstance(overview.tenants, ConcurrentStableList)
        assert len(overview.tenants) == 0
        assert overview.current_code is None
        assert overview.multi_tenant is False

    async def test_overview_nests_summaries(self) -> None:
        """租户列表逐条校验为摘要契约（不是裸映射）。"""
        overview = TenantSelfOverviewResponse(tenants=[{"id": "t1", "name": "一"}])

        assert isinstance(overview.tenants[0], TenantSummaryResponse)


class TestSwitch(UnitCase):
    """切换请求与结果。"""

    async def test_switch_request_requires_code(self) -> None:
        """目标租户编码必填非空（空编码切到哪是不确定的）。"""
        assert TenantSwitchRequest(code="t1").code == "t1"
        with pytest.raises(ValidationError):
            TenantSwitchRequest(code="")

    async def test_switch_result_defaults(self) -> None:
        """缺省已生效、按令牌切换、不要求重取令牌、无新令牌。"""
        result = TenantSwitchResponse(tenant_code="t1", db_key="tenant_t1")

        assert result.applied is True
        assert result.mode == "token"
        assert result.reissue_token is False
        assert result.token is None

    async def test_switch_result_reports_reissue(self) -> None:
        """要求重取令牌时明确下发（这一位写错会出现旧令牌配新租户的错配）。"""
        result = TenantSwitchResponse(
            tenant_code="t1", db_key="tenant_t1", mode="session", reissue_token=True, token="new"
        )

        assert (result.mode, result.reissue_token, result.token) == ("session", True, "new")


class TestBrand(UnitCase):
    """品牌信息：必填主题项与可空品牌项。"""

    async def test_optional_brand_items_default_empty(self) -> None:
        """名称 / Logo / favicon / 背景可空（消费方回退平台缺省）。"""
        brand = TenantBrandResponse(
            primary_color="#1677ff", default_mode="light", allow_user_accent=True, disable_dark=False
        )

        assert brand.name is None
        assert brand.login_bg is None
        assert brand.disable_dark is False

    async def test_theme_fields_are_required(self) -> None:
        """主色与默认主题模式必填（缺了前端无法确定首屏配色）。"""
        with pytest.raises(ValidationError):
            TenantBrandResponse.model_validate(
                {"default_mode": "light", "allow_user_accent": True, "disable_dark": False}
            )

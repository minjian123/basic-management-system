"""租户管理契约（Kiwi 3390）：19 个契约模型的字段、校验与序列化。

契约是接口与前端之间的稳定面：编码 / 域名形态、配额键、模块动作枚举写错会让写端点直接 500，
雪花主键是否字符串化决定前端是否精度丢失，故逐条钉住。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableList
from bms_tenant.domains.tenant.schemas.tenant_admin import (
    ModuleStatusResponse,
    QuotaConsumeRequest,
    QuotaReleaseRequest,
    QuotaResult,
    TenantCreateRequest,
    TenantDeleteRequest,
    TenantDetail,
    TenantList,
    TenantListItem,
    TenantModuleItem,
    TenantModuleItemList,
    TenantModuleOption,
    TenantModuleOptionList,
    TenantModuleUpdateRequest,
    TenantProvisionResult,
    TenantQuotaItem,
    TenantQuotaItemList,
    TenantQuotaUpdateItem,
    TenantQuotaUpdateRequest,
    TenantUpdateRequest,
)
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3390)

_NOW = datetime(2026, 12, 3, 8, 0, 0, tzinfo=UTC)


class TestCreateRequest(ServiceUnitCase):
    """开通请求：编码形态、名称必填、模块勾选清单缺省。"""

    def test_valid_minimal_request(self) -> None:
        """只给编码与名称即成立，域名与到期时间为空、模块清单为空集合。"""
        req = TenantCreateRequest(code="acme", name="示例租户")

        assert req.code == "acme"
        assert req.domain is None
        assert req.expire_at is None
        assert list(req.modules) == []

    @pytest.mark.parametrize("code", ["Acme", "a", "1acme", "acme-ltd", "a" * 33])
    def test_rejects_illegal_code(self, code: str) -> None:
        """编码须小写字母开头、仅小写字母数字下划线、长度 2~32（越界即拒）。"""
        with pytest.raises(ValidationError):
            TenantCreateRequest(code=code, name="示例租户")

    def test_rejects_blank_name(self) -> None:
        """名称不得为空串（开通时必须有人可读的租户名）。"""
        with pytest.raises(ValidationError):
            TenantCreateRequest(code="acme", name="")


class TestUpdateAndDeleteRequest(ServiceUnitCase):
    """修改 / 注销请求：域名形态与确认码。"""

    def test_update_allows_empty_body(self) -> None:
        """三个字段全空也成立（等价于不改任何字段，由服务层按 None 跳过）。"""
        req = TenantUpdateRequest()

        assert (req.name, req.domain, req.expire_at) == (None, None, None)

    @pytest.mark.parametrize("domain", ["acme", "acme..bms", "-acme.bms.com", "acme. bms.com"])
    def test_update_rejects_illegal_domain(self, domain: str) -> None:
        """域名须为点分小写标签（无协议、无空格、无空标签）。"""
        with pytest.raises(ValidationError):
            TenantUpdateRequest(domain=domain)

    def test_update_accepts_dotted_domain(self) -> None:
        """合规子域名通过（两级及以上标签）。"""
        req = TenantUpdateRequest(domain="acme.bms.example.com")

        assert req.domain == "acme.bms.example.com"

    def test_delete_requires_confirm_code(self) -> None:
        """确认码必填（空串拒收），原因可空。"""
        with pytest.raises(ValidationError):
            TenantDeleteRequest(confirm_code="")

        assert TenantDeleteRequest(confirm_code="acme").reason is None


class TestQuotaContracts(ServiceUnitCase):
    """配额契约：非负约束与维度项。"""

    def test_item_rejects_negative_values(self) -> None:
        """限额与已用量都不得为负（负数会让「used + amount <= limit」永假）。"""
        with pytest.raises(ValidationError):
            TenantQuotaItem(quota_key="user_count", limit_value=-1, used_value=0)
        with pytest.raises(ValidationError):
            TenantQuotaItem(quota_key="user_count", limit_value=1, used_value=-1)

    def test_update_request_keeps_item_order(self) -> None:
        """整组覆盖保留入参顺序（服务层按序 upsert）。"""
        items = ConcurrentStableList(
            [
                TenantQuotaUpdateItem(quota_key="user_count", limit_value=10),
                TenantQuotaUpdateItem(quota_key="open_calls", limit_value=100),
            ]
        )
        req = TenantQuotaUpdateRequest(items=items)

        assert [item.quota_key for item in req.items] == ["user_count", "open_calls"]

    def test_quota_result_limit_optional(self) -> None:
        """无配额行时限额为空（「不限制」与「限额 0」必须可区分）。"""
        result = QuotaResult(allowed=True, used_value=0)

        assert result.limit_value is None

    def test_consume_and_release_require_positive_amount(self) -> None:
        """占用 / 释放数量须为正（0 与负数无业务含义）。"""
        with pytest.raises(ValidationError):
            QuotaConsumeRequest(tenant_id=1001, quota_key="user_count", amount=0)
        with pytest.raises(ValidationError):
            QuotaReleaseRequest(tenant_id=1001, quota_key="user_count", amount=-1)


class TestModuleContracts(ServiceUnitCase):
    """模块契约：开关枚举与三态清单。"""

    def test_module_status_enum(self) -> None:
        """开关只接受 enabled / disabled（not_opened 不是可写入值）。"""
        assert TenantModuleUpdateRequest(status="disabled").status == "disabled"

        with pytest.raises(ValidationError):
            TenantModuleUpdateRequest(status=cast("Any", "not_opened"))

    def test_module_item_optional_flags(self) -> None:
        """模块项区分「可勾选」与「已开通时间」。"""
        item = TenantModuleItem(module_key="pur", name="采购", table_prefix="pur", optional=True, status="not_opened")

        assert item.opened_at is None
        assert item.errcode_segment is None

    def test_option_requires_catalog_status(self) -> None:
        """目录选项必须带目录状态与归属分组（前端按此渲染禁用态）。"""
        option = TenantModuleOption(
            module_key="pur",
            name="采购",
            table_prefix="pur",
            service_group="product",
            catalog_status="enabled",
            optional=True,
        )

        assert option.catalog_status == "enabled"

        with pytest.raises(ValidationError):
            TenantModuleOption(
                **cast("Any", {"module_key": "pur", "name": "采购", "table_prefix": "pur", "service_group": "product"})
            )

    def test_status_response_defaults_to_empty(self) -> None:
        """状态集的启用 / 停用清单缺省为空集合，版本号必填。"""
        response = ModuleStatusResponse(version=0)

        assert list(response.enabled) == []
        assert list(response.disabled) == []


class TestListAndDetail(ServiceUnitCase):
    """列表 / 详情 / 开通结果：雪花主键字符串化与集合缺省。"""

    def test_list_item_serializes_snowflake_as_string(self) -> None:
        """雪花主键经 `BaseSchema` 序列化为字符串（避免前端 2^53 精度丢失）。"""
        item = TenantListItem(
            id=7192837465123456789,
            code="acme",
            name="示例租户",
            status="active",
            created_at=_NOW,
            version=1,
        )
        payload = item.model_dump(mode="json")

        assert payload["id"] == "7192837465123456789"
        assert payload["modules"] == []
        assert payload["purge_at"] is None

    def test_list_wraps_items_and_totals(self) -> None:
        """分页列表带 items / total / page / size 四段（与统一分页契约一致）。"""
        page = TenantList(
            list=ConcurrentStableList(
                [TenantListItem(id=1, code="acme", name="示例租户", status="active", created_at=_NOW, version=1)]
            ),
            total=1,
            page=1,
            size=20,
        )

        assert page.total == 1
        assert [item.code for item in page.list] == ["acme"]

    def test_detail_defaults_collections(self) -> None:
        """详情未传配额 / 模块时缺省为空集合（不因缺字段而拒收）。"""
        detail = TenantDetail(
            id=1,
            code="acme",
            name="示例租户",
            status="active",
            created_at=_NOW,
            updated_at=_NOW,
            version=1,
        )

        assert list(detail.quotas) == []
        assert list(detail.modules) == []
        assert detail.deletion_requested_at is None

    def test_provision_result_requires_password(self) -> None:
        """开通结果必须带初始口令（仅本次返回，缺失即契约不完整）。"""
        detail = TenantDetail(
            id=1, code="acme", name="示例租户", status="active", created_at=_NOW, updated_at=_NOW, version=1
        )
        result = TenantProvisionResult(tenant=detail, admin_username="admin", initial_password="p@ss")

        assert result.tenant.code == "acme"
        assert result.initial_password == "p@ss"


class TestWrapperLists(ServiceUnitCase):
    """三个包装清单：items 缺省为空集合。"""

    def test_wrappers_default_to_empty(self) -> None:
        """选项 / 模块 / 配额三类包装清单未传 items 时为空集合。"""
        assert list(TenantModuleOptionList().items) == []
        assert list(TenantModuleItemList().items) == []
        assert list(TenantQuotaItemList().items) == []

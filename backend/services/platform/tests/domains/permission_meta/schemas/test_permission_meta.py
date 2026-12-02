"""权限元数据契约（Kiwi 3211）：键格式与多语言必填、组合请求、清单条目。

契约用例只校验模型口径（不涉库）。业务码 / 动作码是**全局唯一业务键**，创建后只读——故 `code` 的形态
（snake_case 小写）与多语言必填都在契约层拦死，写路径不必再做二次校验。
"""

# pyright: reportArgumentType=false, reportCallIssue=false
# 理由：契约用例刻意用「字面量映射 / 字符串化雪花主键 / 非法取值 / 缺必填参数」构造入参——静态类型拒绝这些形态，
# 而它们正是运行期校验要拦的边界（口径同第 70 批契约用例）。

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableList
from bms_platform.domains.permission_meta.schemas.permission_meta import (
    ActionCreateRequest,
    ActionItem,
    ActionList,
    ActionUpdateRequest,
    BusinessCreateRequest,
    BusinessItem,
    BusinessList,
    BusinessUpdateRequest,
    PermissionCreateRequest,
    PermissionGenerateRequest,
    PermissionGenerateResult,
    PermissionItem,
    PermissionList,
    PermissionUpdateRequest,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3211)

_NAMES = {"zh-CN": "测试业务"}


class TestBusinessContracts(PlatformUnitCase):
    """业务码请求与条目。"""

    async def test_create_requires_code_and_i18n(self) -> None:
        """键与多语言映射均必填。"""
        with pytest.raises(ValidationError):
            BusinessCreateRequest.model_validate({"i18n": _NAMES})
        with pytest.raises(ValidationError):
            BusinessCreateRequest.model_validate({"code": "biz"})

    async def test_create_code_must_be_snake_case(self) -> None:
        """键只接受小写字母开头、小写字母 / 数字 / 下划线（大写与连字符拒收）。"""
        assert BusinessCreateRequest(code="biz_order2", i18n=_NAMES).code == "biz_order2"
        for invalid in ("Biz", "biz-order", "2biz", "biz order"):
            with pytest.raises(ValidationError):
                BusinessCreateRequest(code=invalid, i18n=_NAMES)

    async def test_create_status_default_and_domain(self) -> None:
        """状态缺省 `enabled`，取值域只有两态。"""
        assert BusinessCreateRequest(code="biz", i18n=_NAMES).status == "enabled"
        with pytest.raises(ValidationError):
            BusinessCreateRequest(code="biz", i18n=_NAMES, status="frozen")

    async def test_create_code_length_bounded(self) -> None:
        """键最长 64 字符、最短 1 字符。"""
        assert BusinessCreateRequest(code="a" * 64, i18n=_NAMES).code == "a" * 64
        with pytest.raises(ValidationError):
            BusinessCreateRequest(code="a" * 65, i18n=_NAMES)
        with pytest.raises(ValidationError):
            BusinessCreateRequest(code="", i18n=_NAMES)

    async def test_update_has_no_code_field(self) -> None:
        """更新请求不含键字段（键创建后只读）。"""
        assert "code" not in BusinessUpdateRequest.model_fields
        assert BusinessUpdateRequest(i18n=_NAMES).status == "enabled"

    async def test_item_and_list_defaults(self) -> None:
        """条目带权限码数缺省 0；清单缺省空集合。"""
        item = BusinessItem(id="1", code="biz", name="业务", status="enabled", i18n=_NAMES)
        assert item.permission_count == 0
        assert not BusinessList().items


class TestActionContracts(PlatformUnitCase):
    """动作码请求与条目。"""

    async def test_help_key_optional_and_bounded(self) -> None:
        """帮助锚点可空、最长 255。"""
        assert ActionCreateRequest(code="query2", i18n=_NAMES).help_key is None
        assert ActionCreateRequest(code="query2", i18n=_NAMES, help_key="k" * 255).help_key == "k" * 255
        with pytest.raises(ValidationError):
            ActionCreateRequest(code="query2", i18n=_NAMES, help_key="k" * 256)

    async def test_create_code_pattern(self) -> None:
        """动作码与业务码同口径的 snake_case 形态。"""
        with pytest.raises(ValidationError):
            ActionCreateRequest(code="Query-All", i18n=_NAMES)

    async def test_update_keeps_help_key_writable(self) -> None:
        """更新请求可改帮助锚点（唯一可写业务字段）。"""
        assert ActionUpdateRequest(i18n=_NAMES, help_key="platform::::x").help_key == "platform::::x"

    async def test_item_and_list(self) -> None:
        """动作码条目带锚点字段；清单缺省空集合。"""
        item = ActionItem(id="1", code="query", name="查询", status="enabled", help_key=None, i18n=_NAMES)
        assert item.help_key is None
        assert not ActionList().items


class TestPermissionContracts(PlatformUnitCase):
    """权限码组合请求与条目。"""

    async def test_create_requires_positive_ids(self) -> None:
        """业务码与动作码主键均必填且为正（响应侧再字符串化，模型内为整型）。"""
        request = PermissionCreateRequest(business_id="1", action_id="2")
        assert request.business_id == 1
        with pytest.raises(ValidationError):
            PermissionCreateRequest(business_id="0", action_id="2")
        with pytest.raises(ValidationError):
            PermissionCreateRequest.model_validate({"business_id": "1"})

    async def test_generate_scope_defaults_empty(self) -> None:
        """补生成范围缺省为空集合（空 = 全部启用项，但服务侧仍可再限定）。"""
        request = PermissionGenerateRequest()

        assert isinstance(request.business_ids, ConcurrentStableList)
        assert not request.business_ids
        assert not request.action_ids
        assert request.include_disabled is False

    async def test_generate_result_counts(self) -> None:
        """补生成结果为三个计数（必填）。"""
        result = PermissionGenerateResult(created=1, restored=2, skipped=3)

        assert (result.created, result.restored, result.skipped) == (1, 2, 3)
        with pytest.raises(ValidationError):
            PermissionGenerateResult(created=1, restored=2)

    async def test_update_requires_status(self) -> None:
        """更新只允许改状态且状态必填（组合不可换绑）。"""
        assert PermissionUpdateRequest(status="disabled").status == "disabled"
        with pytest.raises(ValidationError):
            PermissionUpdateRequest.model_validate({})

    async def test_item_derived_fields(self) -> None:
        """条目带组合派生字段（权限码 / 名称 / 业务码 / 动作码），名称可空串。"""
        item = PermissionItem(
            id="1",
            code="biz:query",
            business_id="2",
            business_code="biz",
            action_id="3",
            action_code="query",
            status="enabled",
        )

        assert item.code == "biz:query"
        assert item.name == ""
        assert not PermissionList().items

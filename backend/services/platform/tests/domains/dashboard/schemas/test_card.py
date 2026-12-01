"""工作台卡片契约（Kiwi 3194）：宽高边界、双轨类型口径、多语言默认与主键字符串化。

契约用例只校验模型口径（不涉库）：元数据项是布局接口下发的渲染依据，新建请求只允许数据集卡字段，
编辑请求全可选，管理面行带多语言文案。
"""

from __future__ import annotations

# pyright: reportCallIssue=false
# 理由：负向契约用例故意少传必填字段（验证「缺参即拒收」），静态检查会把这类调用判为缺参数。
import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_platform.domains.dashboard.schemas.card import (
    DashboardCardCreate,
    DashboardCardDeleteResult,
    DashboardCardList,
    DashboardCardMeta,
    DashboardCardRow,
    DashboardCardUpdate,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3194)

_META = {
    "code": "ns_card",
    "name": "卡片",
    "card_type": "builtin",
    "default_width": 4,
    "default_height": 2,
    "mobile_supported": True,
    "sort": 1,
}


class TestCardMeta(PlatformUnitCase):
    """卡片元数据项。"""

    async def test_defaults(self) -> None:
        """渲染器标识 / 数据接口缺省空串，数据集与图表类型可空、样式覆盖可空。"""
        meta = DashboardCardMeta.model_validate(_META)

        assert (meta.render_key, meta.data_endpoint) == ("", "")
        assert (meta.dataset_id, meta.chart_type, meta.chart_config) == (None, None, None)

    async def test_size_bounds(self) -> None:
        """宽 2~12、高 2~6（越界拒收）。"""
        assert DashboardCardMeta.model_validate({**_META, "default_width": 12}).default_width == 12
        assert DashboardCardMeta.model_validate({**_META, "default_height": 6}).default_height == 6
        with pytest.raises(ValidationError):
            DashboardCardMeta.model_validate({**_META, "default_width": 13})
        with pytest.raises(ValidationError):
            DashboardCardMeta.model_validate({**_META, "default_height": 1})

    async def test_code_length_bounds(self) -> None:
        """标识 2~64、名称 1~128。"""
        assert DashboardCardMeta.model_validate({**_META, "code": "ab"}).code == "ab"
        with pytest.raises(ValidationError):
            DashboardCardMeta.model_validate({**_META, "code": "a"})
        with pytest.raises(ValidationError):
            DashboardCardMeta.model_validate({**_META, "name": "名" * 129})


class TestCardWriteContracts(PlatformUnitCase):
    """新建 / 编辑请求。"""

    async def test_create_defaults_to_dataset(self) -> None:
        """缺省按数据集卡、宽 4 高 2、参与移动端、启用。"""
        request = DashboardCardCreate(code="ns_card", name="卡片", dataset_id="ns_ds", chart_type="bar")

        assert (request.card_type, request.default_width, request.default_height) == ("dataset", 4, 2)
        assert (request.mobile_supported, request.status, request.sort) == (True, "enabled", 0)
        assert not request.i18n

    async def test_create_requires_dataset_and_chart(self) -> None:
        """数据集标识与图表类型必填（数据集卡没有数据集无处取数）。"""
        with pytest.raises(ValidationError):
            DashboardCardCreate(name="卡片", chart_type="bar")
        with pytest.raises(ValidationError):
            DashboardCardCreate(name="卡片", dataset_id="ns_ds")

    async def test_create_requires_identifier(self) -> None:
        """卡片标识必填且最短 2 位。"""
        with pytest.raises(ValidationError):
            DashboardCardCreate.model_validate({"name": "卡片", "dataset_id": "d", "chart_type": "bar"})
        with pytest.raises(ValidationError):
            DashboardCardCreate.model_validate({"code": "a", "name": "卡片", "dataset_id": "d", "chart_type": "bar"})

    async def test_update_all_optional(self) -> None:
        """编辑请求十项全可缺省（None 表示不改）。"""
        request = DashboardCardUpdate()

        assert (request.name, request.status, request.sort) == (None, None, None)
        assert request.model_fields_set == set()

    async def test_update_records_provided_keys(self) -> None:
        """`model_fields_set` 只含显式提供的键（服务层据此判「内置卡是否改定义」）。"""
        request = DashboardCardUpdate.model_validate({"status": "disabled"})

        assert request.model_fields_set == {"status"}


class TestCardRows(PlatformUnitCase):
    """管理面行与清单响应。"""

    async def test_row_stringifies_id_and_defaults_i18n(self) -> None:
        """雪花主键字符串化、多语言缺省空。"""
        row = DashboardCardRow.model_validate({**_META, "id": 1234567890123456789, "status": "enabled"})

        assert str(row.id) == "1234567890123456789"
        assert isinstance(row.i18n, ConcurrentStableDict)
        assert not row.i18n

    async def test_row_requires_status(self) -> None:
        """状态必填（管理面行区别于元数据项）。"""
        with pytest.raises(ValidationError):
            DashboardCardRow.model_validate({**_META, "id": 1})

    async def test_list_defaults_empty_and_total_required(self) -> None:
        """清单缺省空、总数必填且非负。"""
        listing = DashboardCardList(total=0)

        assert isinstance(listing.items, ConcurrentStableList)
        assert not listing.items
        with pytest.raises(ValidationError):
            DashboardCardList.model_validate({})
        with pytest.raises(ValidationError):
            DashboardCardList(total=-1)

    async def test_delete_result(self) -> None:
        """删除结果只带是否删到。"""
        assert DashboardCardDeleteResult(applied=True).applied is True

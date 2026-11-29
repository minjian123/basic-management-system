"""表单标识清单契约（Kiwi 2701）：登记记录字段、`is_dict` 派生标记与保序清单。

为什么钉住：`form_key` 是「保存后不变」的业务标识，前端按它取表单 / 字典页骨架、后端按它找实体表；
`is_dict` 与数据源清单同口径（由 `kind` 派生），两处若各写一套判定，字典页与单据页的骨架选择会不一致。
清单还必须是保序集合——构建期清单序 + 各项目注入序就是页面上看到的顺序。
"""

# pyright: reportArgumentType=false

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.registry.forms import FormKind, FormStatus
from bms_core.schemas.form import FormKeyListResponse, FormKeyResponse
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2701)


class TestRecord(UnitCase):
    """单条登记记录。"""

    async def test_defaults(self) -> None:
        """缺省状态启用、不绑定数据源。"""
        record = FormKeyResponse(form_key="bms.user", name="用户", kind=FormKind.FORM, table="sys_user")

        assert record.status is FormStatus.ENABLED
        assert record.data_source_key is None

    async def test_is_dict_derives_from_kind(self) -> None:
        """`is_dict` 由 `kind` 派生（与数据源清单同一判定口径）。"""
        dictionary = FormKeyResponse(form_key="bms.dict", name="字典", kind=FormKind.DICT, table="sys_dict")
        form = FormKeyResponse(form_key="bms.form", name="表单", kind=FormKind.FORM, table="biz_order")

        assert dictionary.is_dict is True
        assert form.is_dict is False
        assert '"is_dict":false' in form.model_dump_json()

    async def test_table_and_key_are_required(self) -> None:
        """标识与物理表名必填（缺表名就无从取数）。"""
        with pytest.raises(ValidationError):
            FormKeyResponse.model_validate({"name": "x", "kind": FormKind.FORM, "table": "sys_x"})


class TestList(UnitCase):
    """清单响应：保序与集合形态。"""

    async def test_items_keep_order(self) -> None:
        """清单保序（页面展示顺序即构建期清单序 + 注入序）。"""
        response = FormKeyListResponse(
            items=[
                FormKeyResponse(form_key="bms.b", name="B", kind=FormKind.FORM, table="b"),
                FormKeyResponse(form_key="bms.a", name="A", kind=FormKind.DICT, table="a"),
            ]
        )

        assert isinstance(response.items, ConcurrentStableList)
        assert [item.form_key for item in response.items] == ["bms.b", "bms.a"]

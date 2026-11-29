"""统一数据源登记响应契约（Kiwi 2699）：必填项、枚举落位、派生标记与默认集合。

为什么钉住：数据源清单是「数据权限左栏」的唯一数据来源，`is_dict` 是**后端派生的展示判定**——
前端靠它决定套「字典记录页」还是「单据页」骨架。若派生逻辑放前端各写一套，两个页面迟早不一致；
若 `allowlist` / `strategies` 默认值写错，数据源要么匹配不了任何字段（权限左栏空），
要么默认放开全部策略（越权可匹配）。`kind` 还带 `optionSetKey`，是选项集契约与前端下拉的绑定锚点。
"""

# pyright: reportArgumentType=false

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.datasource.registry import (
    DATA_SOURCE_KIND_DICT,
    DATA_SOURCE_KIND_FORM,
    DataSourceOrigin,
    DataSourceStatus,
    DataSourceStrategy,
)
from bms_core.schemas.datasource import DataSourceListResponse, DataSourceResponse
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2699)


def _record(kind: str = DATA_SOURCE_KIND_DICT, **overrides: object) -> DataSourceResponse:
    """构造一条数据源登记记录。

    Args:
        kind: 数据源类型。
        **overrides: 覆盖项。

    Returns:
        DataSourceResponse: 登记记录响应。
    """
    fields: ConcurrentStableDict[str, object] = ConcurrentStableDict[str, object](
        {
            "data_source_key": "bms.user",
            "name": "用户数据源",
            "kind": kind,
            "data_source": "user",
            "origin": DataSourceOrigin.PLATFORM,
        }
    )
    for key, value in overrides.items():
        fields.set(key, value)
    return DataSourceResponse.model_validate(dict(fields))


class TestRecord(UnitCase):
    """单条登记记录：默认值、派生标记与枚举落位。"""

    async def test_defaults(self) -> None:
        """缺省：无白名单、策略为 `select`、状态启用、非级联、无产品键。"""
        record = _record()

        assert len(record.allowlist) == 0
        assert list(record.strategies) == [DataSourceStrategy.SELECT]
        assert record.status is DataSourceStatus.ENABLED
        assert record.cascade is False
        assert record.product_key is None

    async def test_defaults_are_isolated_collection_instances(self) -> None:
        """缺省值即集合类实例且逐条独立（工厂而非共享缺省）：改一条不污染另一条。"""
        first = _record()
        second = _record()

        assert isinstance(first.allowlist, ConcurrentStableList)
        assert isinstance(first.strategies, ConcurrentStableList)
        first.allowlist.add("dept_id")
        assert len(second.allowlist) == 0

    async def test_explicit_values_become_collections(self) -> None:
        """显式给的列表 / 策略落插入序集合类（契约集合口径对传入值生效）。"""
        record = _record(
            allowlist=["name", "dept_id"], strategies=[DataSourceStrategy.SELECT, DataSourceStrategy.MATCH]
        )

        assert isinstance(record.allowlist, ConcurrentStableList)
        assert list(record.allowlist) == ["name", "dept_id"]
        assert isinstance(record.strategies, ConcurrentStableList)

    async def test_is_dict_derives_from_kind(self) -> None:
        """`is_dict` 由 `kind` 派生：字典类型为 True，表单类型为 False（前端骨架判定单点）。"""
        assert _record(DATA_SOURCE_KIND_DICT).is_dict is True
        assert _record(DATA_SOURCE_KIND_FORM).is_dict is False

    async def test_is_dict_is_emitted_in_payload(self) -> None:
        """派生字段随序列化下发（计算字段不是内部属性）。"""
        assert '"is_dict":true' in _record().model_dump_json()

    async def test_kind_carries_option_set_key(self) -> None:
        """`kind` 绑定选项集键，前端下拉按此取项（改键等于断开选项集）。"""
        schema = DataSourceResponse.model_json_schema()["properties"]["kind"]

        assert schema["optionSetKey"] == "bms.datasource.kind"

    async def test_product_origin_carries_product_key(self) -> None:
        """产品来源的数据源可带产品键与取数路径（平台内建则为空）。"""
        record = _record(origin=DataSourceOrigin.PRODUCT, product_key="biz", path="/api/v1/data")

        assert record.origin is DataSourceOrigin.PRODUCT
        assert record.product_key == "biz"
        assert record.path == "/api/v1/data"

    async def test_required_fields_are_enforced(self) -> None:
        """关键标识缺失即校验失败（没有键的登记项无法被权限引用）。"""
        with pytest.raises(ValidationError):
            DataSourceResponse.model_validate(
                {"name": "x", "kind": DATA_SOURCE_KIND_DICT, "data_source": "x", "origin": DataSourceOrigin.PLATFORM}
            )


class TestList(UnitCase):
    """清单响应：保序与集合形态。"""

    async def test_items_keep_order(self) -> None:
        """清单保序（构建期清单序 + 注入序，前端左栏顺序依赖它）。"""
        response = DataSourceListResponse(items=[_record(data_source_key="bms.b"), _record(data_source_key="bms.a")])

        assert isinstance(response.items, ConcurrentStableList)
        assert [item.data_source_key for item in response.items] == ["bms.b", "bms.a"]

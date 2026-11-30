"""主键清单解析（Kiwi 3077）：空白剔除、保序去重、非法项与单次上限。

`parse_id_list` 是平台各列表端点共用的形态解析，只做与业务无关的合法性判定。
"""

from __future__ import annotations

import pytest

from bms_core.core.exceptions import ParamError
from bms_platform.api.query import MAX_ID_FILTER, parse_id_list
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3077)


class TestParseIdList(PlatformUnitCase):
    """逗号分隔主键清单的解析口径。"""

    def test_absent_and_empty_mean_unspecified(self) -> None:
        """None / 空串 / 仅逗号与空白都视为未指定（返回空清单，不报错）。"""
        for raw in (None, "", "   ", ",", " , , "):
            assert not parse_id_list(raw)

    def test_keeps_order_and_drops_duplicates(self) -> None:
        """去空白、保插入序、去重。"""
        parsed = parse_id_list(" 3, 1,3,2 ")

        assert list(parsed) == [3, 1, 2]

    def test_rejects_non_positive_and_non_digit(self) -> None:
        """非整数 / 零 / 负数一律参数错误（不静默丢弃）。"""
        for raw in ("abc", "1,x", "0", "-1", "1.5"):
            with pytest.raises(ParamError):
                parse_id_list(raw)

    def test_limit_boundary(self) -> None:
        """单次上限边界：恰好 200 通过，201 拒绝（错误文案带参数名）。"""
        at_limit = ",".join(str(index) for index in range(1, MAX_ID_FILTER + 1))
        over_limit = ",".join(str(index) for index in range(1, MAX_ID_FILTER + 2))

        assert len(parse_id_list(at_limit)) == MAX_ID_FILTER
        with pytest.raises(ParamError, match="ids"):
            parse_id_list(over_limit)

    def test_field_name_used_in_message(self) -> None:
        """错误文案取传入的参数名（各端点给不同名字便于前端定位）。"""
        with pytest.raises(ParamError, match="user_ids"):
            parse_id_list("bad", field="user_ids")

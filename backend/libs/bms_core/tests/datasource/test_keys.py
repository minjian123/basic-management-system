"""平台内建数据源标识常量与清单一致性（Kiwi 3052）。

为什么钉住：标识是「唯一字面量落点」——枚举与登记清单多一个少一个即红，否则业务代码引用的
常量会指向不存在的登记项（运行期才发现取不到数）。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenList
from bms_core.datasource.keys import DataSourceKey, platform_data_source_keys
from bms_core.datasource.registry import DATA_SOURCE_CATALOG
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3052)

_EXPECTED_KEYS = (
    "action",
    "business",
    "client",
    "config",
    "i18n_locale",
    "i18n_message",
    "icon",
    "identity_provider",
    "module",
    "product",
    "role",
    "task",
    "tenant",
    "user",
)


class TestDataSourceKey(UnitCase):
    """标识枚举与平台清单。"""

    def test_enum_values_are_fixed(self) -> None:
        """十四个平台内建标识取值固定（声明序）。"""
        assert [item.value for item in DataSourceKey] == list(_EXPECTED_KEYS)

    def test_platform_keys_match_catalog(self) -> None:
        """枚举值须与登记清单键集合完全一致（多一个少一个即红）。"""
        enum_keys = set(platform_data_source_keys())
        catalog_keys = {record.data_source_key for record in DATA_SOURCE_CATALOG}

        assert enum_keys == catalog_keys
        assert len(enum_keys) == len(DATA_SOURCE_CATALOG)

    def test_platform_keys_preserve_declaration_order(self) -> None:
        """清单保持枚举声明序（供护栏与对账稳定比对）。"""
        assert list(platform_data_source_keys()) == list(_EXPECTED_KEYS)

    def test_platform_keys_are_frozen(self) -> None:
        """清单不可变（防止调用方就地增删污染全局常量）。"""
        keys = platform_data_source_keys()

        assert isinstance(keys, ConcurrentStableFrozenList)
        with pytest.raises(TypeError):
            keys.add("extra")

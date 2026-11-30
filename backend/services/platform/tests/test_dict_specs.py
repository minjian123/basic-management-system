"""平台内建字典规格表（Kiwi 3065）：条数、键、库域、多语言附表与取数方式。

规格表是「字典目录说有哪些数据源」之外的**唯一取数声明**：新增字典 = 目录加一条 + 本表加一行。
本文件同时守「目录与规格一致」，避免只改一侧。
"""

from __future__ import annotations

import pytest

from bms_core.datasource.keys import DataSourceKey
from bms_core.datasource.registry import DATA_SOURCE_CATALOG
from bms_core.dict.table import DictTableScope
from bms_platform.dict_specs import PLATFORM_DICT_SPECS, DictSourceMode, DictSourceSpec, platform_dict_specs
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3065)

_PLATFORM_SCOPE_KEYS = ("module", "product", "business", "action", "tenant")
"""平台库取数的五个字典（其余走当前租户库）。"""

_I18N_KEYS = ("module", "business", "action", "icon")
"""带多语言附表的四个字典。"""


class TestPlatformDictSpecs(PlatformUnitCase):
    """字典规格表与字典目录的一致性。"""

    def test_keys_match_catalog(self) -> None:
        """规格键集合与字典目录完全一致（只改一侧即红）。"""
        catalog_keys = {record.data_source_key for record in DATA_SOURCE_CATALOG}
        spec_keys = set(PLATFORM_DICT_SPECS)

        assert spec_keys == set(DataSourceKey)
        assert spec_keys
        assert spec_keys <= catalog_keys

    def test_each_spec_describes_itself(self) -> None:
        """每条规格的 `data_source_key` 与所在键一致，且指向真实物理表。"""
        for key, spec in PLATFORM_DICT_SPECS.items():
            assert isinstance(spec, DictSourceSpec)
            assert spec.data_source_key == key
            assert spec.table is not None
            assert spec.value_column == "code"
            assert spec.label_column == "name"

    def test_db_scope_split(self) -> None:
        """五个平台库字典 + 其余租户库字典，库域不可写错（写错会跨库取空）。"""
        platform_keys = {
            key for key, spec in PLATFORM_DICT_SPECS.items() if spec.db_scope == DictTableScope.PLATFORM.value
        }
        tenant_keys = {key for key, spec in PLATFORM_DICT_SPECS.items() if spec.db_scope == DictTableScope.TENANT.value}

        assert platform_keys == set(_PLATFORM_SCOPE_KEYS)
        assert platform_keys | tenant_keys == set(PLATFORM_DICT_SPECS)
        assert not platform_keys & tenant_keys

    def test_i18n_and_sort_columns(self) -> None:
        """多语言附表只挂在四个字典上，排序列只有身份源声明。"""
        i18n_keys = {key for key, spec in PLATFORM_DICT_SPECS.items() if spec.i18n is not None}
        sorted_keys = {key for key, spec in PLATFORM_DICT_SPECS.items() if spec.sort_column is not None}

        assert i18n_keys == set(_I18N_KEYS)
        for key in i18n_keys:
            spec = PLATFORM_DICT_SPECS[key]
            assert spec.i18n is not None
            assert spec.i18n.relation_column.endswith("_id")
        assert sorted_keys == {DataSourceKey.IDENTITY_PROVIDER.value}
        assert PLATFORM_DICT_SPECS[DataSourceKey.IDENTITY_PROVIDER.value].sort_column == "sort"

    def test_role_reads_through_port(self) -> None:
        """角色字典走域读面（租户库表源取不到角色类型语义），其余走表源。"""
        port_keys = {key for key, spec in PLATFORM_DICT_SPECS.items() if spec.mode == DictSourceMode.PORT.value}

        assert port_keys == {DataSourceKey.ROLE.value}
        for key, spec in PLATFORM_DICT_SPECS.items():
            if key not in port_keys:
                assert spec.mode == DictSourceMode.TABLE.value

    def test_copy_is_independent(self) -> None:
        """取副本后改动不影响全局常量（装配期注入的提供者各持一份）。"""
        first = platform_dict_specs()
        first.pop(DataSourceKey.USER.value)

        assert DataSourceKey.USER.value not in first
        assert DataSourceKey.USER.value in PLATFORM_DICT_SPECS
        assert platform_dict_specs() is not PLATFORM_DICT_SPECS

"""通用数据接口三层契约与批量取数（Kiwi 3051）。

为什么钉住：三层（基础通用 → 表单 / 字典）是「所有表共用一套取数语义」的骨架——基础层把版本
比对 / 批量取数的缺省实现写错，会让所有数据源在出口层被重复实现或口径不一。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.datasource.base import (
    DATA_SOURCE_CACHE_DOMAIN,
    BaseDictDataSource,
    BaseFormDataSource,
    BaseGenericDataSource,
    DataSourceItem,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3051)


class _MemorySource(BaseGenericDataSource):
    """按数据源标识返回预设行的基础通用数据接口实现。"""

    def __init__(self, rows: ConcurrentStableDict[str, ConcurrentStableList[DataSourceItem]]) -> None:
        """初始化。

        Args:
            rows: 数据源标识 → 启用行。
        """
        self._rows = rows

    @property
    def data_source(self) -> str:
        """数据出口标识。

        Returns:
            str: 固定 `demo`。
        """
        return "demo"

    async def load(self, data_source_key: str, locale: str) -> ConcurrentStableList[DataSourceItem]:
        """取某数据源的启用行。

        Args:
            data_source_key: 数据源标识。
            locale: 语言（本实现不区分）。

        Returns:
            ConcurrentStableList[DataSourceItem]: 启用行（未登记为空集）。
        """
        del locale
        return self._rows.get(data_source_key) or ConcurrentStableList()


class _VersionedSource(_MemorySource):
    """覆写缓存域与版本比对的数据接口实现。"""

    @property
    def cache_domain(self) -> str:
        """覆写缓存域。

        Returns:
            str: `dict`（字典提供者沿用字典域）。
        """
        return "dict"

    async def version(self, data_source_key: str) -> int:
        """按数据源标识给版本号。

        Args:
            data_source_key: 数据源标识。

        Returns:
            int: 版本号（`role` 为 7，其余 1）。
        """
        return 7 if data_source_key == "role" else 1


def _row(value: str) -> DataSourceItem:
    """构造一条通用数据条目。

    Args:
        value: 条目值。

    Returns:
        DataSourceItem: 条目。
    """
    return DataSourceItem(value=value, label=f"{value}-标签")


class TestDataSourceItem(UnitCase):
    """通用数据条目形状。"""

    def test_defaults(self) -> None:
        """未给的字段取缺省（主键 0 / 编码空 / 顶层 / 排序 0 / 启用 / 无语义色 / 空扩展列）。"""
        item = _row("v1")

        assert item.id == 0
        assert item.code == ""
        assert item.parent_id is None
        assert item.sort == 0
        assert item.status == "enabled"
        assert item.color is None
        assert not item.extra

    def test_extra_carries_dynamic_columns(self) -> None:
        """动态扩展列经 `extra` 承载（表单等非标准字段）。"""
        item = DataSourceItem(
            value="v1",
            label="标签",
            extra=ConcurrentStableDict({"dept": "研发"}),
        )

        assert dict(item.extra) == {"dept": "研发"}


class TestLayerContracts(UnitCase):
    """三层契约：抽象性与差异声明。"""

    def test_base_layer_cannot_be_instantiated(self) -> None:
        """三层都是抽象契约：缺实现即不可实例化。"""
        with pytest.raises(TypeError):
            BaseGenericDataSource()  # type: ignore[abstract]
        with pytest.raises(TypeError):
            BaseFormDataSource()  # type: ignore[abstract]
        with pytest.raises(TypeError):
            BaseDictDataSource()  # type: ignore[abstract]

    def test_form_layer_declares_form_key(self) -> None:
        """表单层只多声明 `form_key`（业务表单数据按表单标识取数）。"""

        class _FormSource(BaseFormDataSource):
            @property
            def form_key(self) -> str:
                return "demo_form"

            @property
            def data_source(self) -> str:
                return "demo"

            async def load(self, data_source_key: str, locale: str) -> ConcurrentStableList[DataSourceItem]:
                del data_source_key, locale
                return ConcurrentStableList()

        assert _FormSource().form_key == "demo_form"

    def test_dict_layer_declares_standard_fields(self) -> None:
        """字典层声明标准系统字段（可直用实现类按此映射）。"""
        assert list(BaseDictDataSource.DICT_FIELDS) == ["code", "name", "parent_id", "sort", "status"]


class TestGenericBehaviour(UnitCase):
    """基础层的版本比对、缓存域与批量取数缺省实现。"""

    async def test_version_defaults_to_zero(self) -> None:
        """版本缺省 0（不参与版本比对）。"""
        assert await _MemorySource(ConcurrentStableDict()).version("role") == 0

    async def test_version_can_be_overridden(self) -> None:
        """子类可覆写为真实版本号。"""
        source = _VersionedSource(ConcurrentStableDict())

        assert await source.version("role") == 7
        assert await source.version("user") == 1

    def test_cache_domain_defaults_and_override(self) -> None:
        """缓存域缺省 `data_source`，字典提供者可沿用字典域。"""
        assert DATA_SOURCE_CACHE_DOMAIN == "data_source"
        assert _MemorySource(ConcurrentStableDict()).cache_domain == "data_source"
        assert _VersionedSource(ConcurrentStableDict()).cache_domain == "dict"

    async def test_batch_merges_per_key_loads(self) -> None:
        """批量取数缺省逐键加载并按标识分组合并。"""
        rows: ConcurrentStableDict[str, ConcurrentStableList[DataSourceItem]] = ConcurrentStableDict()
        rows.set("role", ConcurrentStableList((_row("admin"), _row("user"))))
        source = _MemorySource(rows)

        result = await source.batch(ConcurrentStableList(("role", "dept")), "zh-CN")

        assert list(result) == ["role", "dept"]
        role_rows = result.get("role")
        assert role_rows is not None
        assert [item.value for item in role_rows] == ["admin", "user"]
        assert not result.get("dept")

    async def test_load_returns_empty_for_unknown_key(self) -> None:
        """未登记标识返回空集（不是异常）。"""
        assert not await _MemorySource(ConcurrentStableDict()).load("missing", "zh-CN")

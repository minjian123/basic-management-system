"""字段类型注册表契约与聚合模板（Kiwi 3015）。

为什么钉住：注册表的 `validate` / `column_type` 是「类型级校验与列类型映射」的唯一聚合点——解析失败若
静默返回空结果，脏值会进库、建列会写成错误的物理类型，两者都只能在数据出错后才发现。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.exceptions import NotFoundError
from bms_core.fieldtype import base as fieldtype_base
from bms_core.fieldtype.base import (
    COLUMN_TYPE_DIALECTS,
    NULL_COLUMN_TYPE,
    BaseFieldType,
    BaseFieldTypeRegistry,
    get_field_type_registry,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3015)


class _CaseFieldType(BaseFieldType):
    """用例内的字段类型提供者（只为验证聚合模板，不参与注册）。"""

    auto_register = False

    def __init__(self, key: str = "case_type") -> None:
        """初始化。

        Args:
            key: 类型标识。
        """
        self._key = key

    @property
    def key(self) -> str:
        """类型标识。

        Returns:
            str: 类型键。
        """
        return self._key

    def describe(self) -> str:
        """元信息描述。

        Returns:
            str: 固定说明。
        """
        return "用例字段类型"

    def validate(
        self, value: object, *, options: ConcurrentStableDict[str, object] | None = None
    ) -> ConcurrentStableList[str]:
        """固定通过（本类只用于覆盖聚合模板）。

        Args:
            value: 字段值。
            options: 字段选项。

        Returns:
            ConcurrentStableList[str]: 空违规清单。
        """
        del value, options

        return ConcurrentStableList(())

    def render_metadata(self) -> ConcurrentStableDict[str, object]:
        """渲染元数据。

        Returns:
            ConcurrentStableDict[str, object]: 固定元数据。
        """
        return ConcurrentStableDict({"widget": "case"})

    def column_type(self, dialect: str) -> str:
        """按方言返回列类型。

        Args:
            dialect: 方言。

        Returns:
            str: 固定列类型。
        """
        return f"case({dialect})"


class _CaseRegistry(BaseFieldTypeRegistry):
    """用例内的注册表（只为验证聚合模板）。"""

    auto_register = False

    @classmethod
    def _provider_key(cls, provider: BaseFieldType) -> str:
        """注册项键：字段类型 `key`。

        Args:
            provider: 字段类型提供者。

        Returns:
            str: 类型标识。
        """
        return provider.key

    def describe(self) -> str:
        """元信息描述。

        Returns:
            str: 固定说明。
        """
        return "用例注册表"


class TestConstants(UnitCase):
    """方言清单与占位列类型。"""

    def test_dialects_cover_four_databases(self) -> None:
        """四库方言清单按 MySQL / PostgreSQL / 达梦 / SQLite 排列。"""
        assert tuple(COLUMN_TYPE_DIALECTS) == ("mysql", "postgresql", "dm", "sqlite")
        assert NULL_COLUMN_TYPE == "varchar(255)"


class TestContract(UnitCase):
    """字段类型契约与注册表契约的抽象性。"""

    def test_field_type_is_abstract(self) -> None:
        """三入口未实现不可实例化。"""
        with pytest.raises(TypeError):
            cast("Any", BaseFieldType)()

    def test_registry_identity(self) -> None:
        """注册表键、插件键、缺省实现名与契约版本。"""
        assert BaseFieldTypeRegistry.key == "field_type_registry"
        assert BaseFieldTypeRegistry.plugin_key == "field_type_registry"
        assert BaseFieldTypeRegistry.plugin_name == "null"
        assert BaseFieldTypeRegistry.contract_version


class TestRegistryTemplate(UnitCase):
    """聚合模板：解析后委托，未命中抛未找到。"""

    def setUp_registry(self) -> _CaseRegistry:
        """构造只含一个用例类型的注册表。"""
        registry = _CaseRegistry()
        registry.register(_CaseFieldType())

        return registry

    def test_validate_delegates_to_provider(self) -> None:
        """命中类型时委托给提供者校验。"""
        registry = self.setUp_registry()

        assert list(registry.validate("case_type", {"any": 1})) == []

    def test_column_type_delegates_to_provider(self) -> None:
        """命中类型时委托给提供者做类型映射。"""
        registry = self.setUp_registry()

        assert registry.column_type("case_type", "dm") == "case(dm)"

    def test_validate_unknown_type_is_not_found(self) -> None:
        """未命中类型抛未找到（10002），不静默通过。"""
        registry = self.setUp_registry()

        with pytest.raises(NotFoundError) as exc:
            registry.validate("ghost", None)

        assert exc.value.code == 10002

    def test_column_type_unknown_type_is_not_found(self) -> None:
        """未命中类型抛未找到（10002）。"""
        registry = self.setUp_registry()

        with pytest.raises(NotFoundError) as exc:
            registry.column_type("ghost", "mysql")

        assert "字段类型不存在" in str(exc.value)


class TestProvider(UnitCase):
    """依赖注入提供者：按装配配置解析并按契约版本校验。"""

    def test_provider_resolves_with_contract_version(self) -> None:
        """取注册表参数为（插件键, 配置实现名, 契约版本）。"""
        sentinel = SimpleNamespace(name="registry")
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.add((plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(fieldtype_base, "resolve_plugin", _resolve)
        settings = Settings()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))

        assert get_field_type_registry(cast("Any", request)) is sentinel
        assert list(calls) == [
            ("field_type_registry", settings.field_type_registry.provider, BaseFieldTypeRegistry.contract_version)
        ]

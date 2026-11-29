"""选项集契约与注册表（Kiwi 2776）：标识校验、条目冲突、登记归属、解析与双向引用校验。

为什么钉住：选项集是「运行期只读的固定值域」，装载期校验是唯一防线——同 value 异义、
同 label 异值、产品覆盖基座这四类冲突一旦放过，前端下拉框会出现同名不同值或静默改值；
解析未命中必须 404 语义、引用未登记必须装载期致命，二者都不能降级成「空值域」。
"""
# pyright: reportArgumentType=false, reportAssignmentType=false, reportAttributeAccessIssue=false, reportCallIssue=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.exceptions import NotFoundError, PluginError
from bms_core.optionset import base as base_module
from bms_core.optionset.base import (
    OPTION_SET_ORIGIN_PLATFORM,
    OPTION_SET_ORIGIN_PRODUCT,
    PLATFORM_NAMESPACE,
    BaseOptionSet,
    BaseOptionSetRegistry,
    OptionItem,
    OptionSetInfo,
    check_registered_references,
    get_option_set_registry,
    unused_option_sets,
    validate_option_set_key,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2776)


class _Set(BaseOptionSet):
    """按声明清单的选项集（可注入非法条目以验证装载期校验）。"""

    auto_register = False

    def __init__(
        self,
        option_set_key: str,
        items: ConcurrentStableList[OptionItem],
        *,
        name: str = "",
        version: int = 1,
    ) -> None:
        self._key = option_set_key
        self._items = items
        self._name = name
        self._version = version

    @property
    def key(self) -> str:
        """选项集标识。"""
        return self._key

    def describe(self) -> str:
        """元信息描述。"""
        return f"选项集 {self._key}"

    def items(self) -> ConcurrentStableList[OptionItem]:
        """声明顺序的条目。"""
        return ConcurrentStableList(self._items)

    def get(self, value: str) -> OptionItem | None:
        """按值取条目。"""
        for item in self._items:
            if item.value == value:
                return item
        return None

    def validate_value(self, value: str) -> ConcurrentStableList[str]:
        """值域判定。"""
        return ConcurrentStableList() if self.get(value) is not None else ConcurrentStableList([f"不在值域：{value}"])

    @property
    def name(self) -> str:
        """名称（覆盖缺省取标识）。"""
        return self._name or self._key

    @property
    def version(self) -> int:
        """内容版本。"""
        return self._version


class _Registry(BaseOptionSetRegistry):
    """最小选项集注册表。"""

    auto_register = False

    @classmethod
    def _provider_key(cls, provider: BaseOptionSet) -> str:
        """注册项键取选项集标识。"""
        return provider.key


def _items(*pairs: tuple[str, str]) -> ConcurrentStableList[OptionItem]:
    """按 (value, label) 构造条目清单。

    Args:
        *pairs: 值 / 标签对。

    Returns:
        ConcurrentStableList[OptionItem]: 条目清单。
    """
    return ConcurrentStableList(OptionItem(value=value, label=label) for value, label in pairs)


class TestKeyValidation(UnitCase):
    """标识格式与命名空间。"""

    def test_accepts_dotted_lowercase_keys(self) -> None:
        """点分小写、至少两段即合法。"""
        validate_option_set_key("bms.user.status")
        validate_option_set_key("biz.order.state")

    def test_rejects_bad_format(self) -> None:
        """单段 / 大写 / 首字符非字母 / 下划线开头都不合法。"""
        for key in ("status", "Bms.User", "1bms.user", "_bms.user"):
            with pytest.raises(PluginError, match="格式非法"):
                validate_option_set_key(key)

    def test_namespace_must_be_registered(self) -> None:
        """给定命名空间清单时校验归属。"""
        validate_option_set_key("bms.user.status", namespaces=ConcurrentStableList(("bms",)))

        with pytest.raises(PluginError, match="命名空间未登记"):
            validate_option_set_key("biz.order.state", namespaces=ConcurrentStableList(("bms",)))


class TestInfo(UnitCase):
    """解析结果：排序、去重、名称与命名空间。"""

    async def test_info_sorts_and_dedupes(self) -> None:
        """按 `sort` 升序；同 value 只保留首个。"""
        option_set = _Set(
            "bms.user.status",
            ConcurrentStableList(
                (
                    OptionItem(value="b", label="乙", sort=20),
                    OptionItem(value="a", label="甲", sort=10),
                    OptionItem(value="a", label="甲重复", sort=30),
                )
            ),
            name="用户状态",
            version=3,
        )

        info = option_set.info()

        assert [item.value for item in info.items] == ["a", "b"]
        assert (info.option_set_key, info.name, info.namespace, info.version) == (
            "bms.user.status",
            "用户状态",
            "bms",
            3,
        )

    async def test_base_defaults(self) -> None:
        """基类缺省：名称取标识、版本 1、空清单。"""
        option_set = _Set("bms.empty", ConcurrentStableList(()))

        info: OptionSetInfo = option_set.info()

        assert (info.name, info.version) == ("bms.empty", 1)
        assert list(info.items) == []
        assert PLATFORM_NAMESPACE == "bms"


class TestRegisterValidation(UnitCase):
    """装载期校验：来源、命名空间、条目冲突与同标识合并。"""

    async def test_registers_platform_and_product(self) -> None:
        """基座与产品命名空间各自登记成功并记录来源。"""
        registry = _Registry()

        registry.register(_Set("bms.user.status", _items(("a", "甲"))))
        registry.register(_Set("biz.order.state", _items(("b", "乙"))), origin=OPTION_SET_ORIGIN_PRODUCT)

        assert registry.origin_of("bms.user.status") == OPTION_SET_ORIGIN_PLATFORM
        assert registry.origin_of("biz.order.state") == OPTION_SET_ORIGIN_PRODUCT
        assert registry.origin_of("bms.unknown") is None
        assert list(registry.keys()) == ["bms.user.status", "biz.order.state"]

    async def test_rejects_illegal_origin(self) -> None:
        """来源只接受 platform / product。"""
        with pytest.raises(PluginError, match="登记来源非法"):
            _Registry().register(_Set("bms.user.status", _items(("a", "甲"))), origin="other")

    async def test_product_cannot_use_platform_namespace(self) -> None:
        """产品不得登记基座命名空间。"""
        with pytest.raises(PluginError, match="不得登记基座命名空间"):
            _Registry().register(_Set("bms.user.status", _items(("a", "甲"))), origin=OPTION_SET_ORIGIN_PRODUCT)

    async def test_item_conflicts_are_rejected(self) -> None:
        """空 value / 缺展示文本 / 同 value 异义 / 同 label 异值都拒绝登记。"""
        registry = _Registry()

        with pytest.raises(PluginError, match="缺少 value"):
            registry.register(_Set("bms.user.status", _items(("", "甲"))))
        with pytest.raises(PluginError, match="缺少展示文本"):
            registry.register(_Set("bms.user.status", ConcurrentStableList((OptionItem(value="a"),))))
        with pytest.raises(PluginError, match="同 value 异义"):
            registry.register(_Set("bms.user.status", _items(("a", "甲"), ("a", "乙"))))
        with pytest.raises(PluginError, match="同 label 异值"):
            registry.register(_Set("bms.user.status", _items(("a", "甲"), ("b", "甲"))))

    async def test_item_with_label_key_only_is_accepted(self) -> None:
        """只有 i18n key 没有默认文案的条目同样合法（展示文本两选一）。"""
        registry = _Registry()

        registry.register(_Set("bms.user.status", ConcurrentStableList((OptionItem(value="a", label_key="label.a"),))))

        items = registry.resolve("bms.user.status").items
        assert [(item.value, item.label, item.label_key) for item in items] == [("a", "", "label.a")]

    async def test_duplicate_identical_items_are_collapsed(self) -> None:
        """同一次声明里完全相同的重复条目按一条归一（不报错、不重复下发）。"""
        registry = _Registry()

        registry.register(_Set("bms.user.status", _items(("a", "甲"), ("a", "甲"))))

        assert [item.value for item in registry.resolve("bms.user.status").items] == ["a"]

    async def test_same_items_are_merged(self) -> None:
        """同标识且条目一致时合并不报错（只登记一次）。"""
        registry = _Registry()
        registry.register(_Set("bms.user.status", _items(("a", "甲"))))

        registry.register(_Set("bms.user.status", _items(("a", "甲"))))

        assert list(registry.keys()) == ["bms.user.status"]

    async def test_same_key_different_items_rejected(self) -> None:
        """同标识但条目不同即拒绝。"""
        registry = _Registry()
        registry.register(_Set("bms.user.status", _items(("a", "甲"))))

        with pytest.raises(PluginError, match="同标识异义"):
            registry.register(_Set("bms.user.status", _items(("a", "甲"), ("b", "乙"))))

    async def test_product_cannot_override_platform_set(self) -> None:
        """产品不得覆盖基座已登记选项集（即便条目一致）。"""
        registry = _Registry()
        registry.register(_Set("biz.order.state", _items(("a", "甲"))))

        with pytest.raises(PluginError, match="禁止产品覆盖基座"):
            registry.register(_Set("biz.order.state", _items(("a", "甲"))), origin=OPTION_SET_ORIGIN_PRODUCT)


class TestResolveAndValidate(UnitCase):
    """解析与值域校验。"""

    async def test_resolve_hits(self) -> None:
        """已登记即可解析出快照。"""
        registry = _Registry()
        registry.register(_Set("bms.user.status", _items(("a", "甲"))))

        assert registry.resolve("bms.user.status").option_set_key == "bms.user.status"

    async def test_resolve_and_validate_miss_raise_not_found(self) -> None:
        """未登记解析与校验都按 404 语义抛错。"""
        registry = _Registry()

        with pytest.raises(NotFoundError, match="选项集不存在"):
            registry.resolve("bms.unknown")
        with pytest.raises(NotFoundError, match="选项集不存在"):
            registry.validate("a", option_set_key="bms.unknown")

    async def test_validate_delegates_to_provider(self) -> None:
        """合法值返回空违规元组，非法值返回原因。"""
        registry = _Registry()
        registry.register(_Set("bms.user.status", _items(("a", "甲"))))

        assert list(registry.validate("a", option_set_key="bms.user.status")) == []
        assert list(registry.validate("z", option_set_key="bms.user.status")) == ["不在值域：z"]


class TestReferences(UnitCase):
    """双向引用校验。"""

    async def test_check_references_rejects_unregistered(self) -> None:
        """引用未登记标识即失败（重复引用只报一次）。"""
        registry = _Registry()
        registry.register(_Set("bms.user.status", _items(("a", "甲"))))
        registry.check_references(ConcurrentStableList(("bms.user.status", "bms.user.status")))

        with pytest.raises(PluginError, match="引用未登记"):
            registry.check_references(ConcurrentStableList(("bms.user.status", "bms.unknown")))

    async def test_unused_sets_lists_dead_items(self) -> None:
        """已登记但未引用按登记顺序返回。"""
        registry = _Registry()
        registry.register(_Set("bms.user.status", _items(("a", "甲"))))
        registry.register(_Set("bms.order.state", _items(("b", "乙"))))

        assert list(registry.unused_sets(ConcurrentStableList(("bms.order.state",)))) == ["bms.user.status"]

    async def test_module_level_wrappers(self) -> None:
        """契约名薄封装等价于注册表方法。"""
        registry = _Registry()
        registry.register(_Set("bms.user.status", _items(("a", "甲"))))

        check_registered_references(registry, ConcurrentStableList(("bms.user.status",)))
        assert list(unused_option_sets(registry, ConcurrentStableList(("bms.user.status",)))) == []
        with pytest.raises(PluginError):
            check_registered_references(registry, ConcurrentStableList(("bms.unknown",)))


class TestProvider(UnitCase):
    """依赖注入提供者。"""

    def test_resolves_with_contract_version(self) -> None:
        """按 `option_set_registry.provider` 解析并校验契约版本。"""
        sentinel = SimpleNamespace()
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.append((plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(base_module, "resolve_plugin", _resolve)
        settings = Settings()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))

        assert get_option_set_registry(cast("Any", request)) is sentinel
        assert list(calls) == [
            ("option_set_registry", settings.option_set_registry.provider, BaseOptionSetRegistry.contract_version)
        ]

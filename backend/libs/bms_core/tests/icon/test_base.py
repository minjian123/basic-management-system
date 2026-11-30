"""图标注册表契约与图标键助手（Kiwi 2957）。

为什么钉住：图标键是前端落库到菜单 / 卡片配置的唯一业务标识，派生规则一旦漂移，
存量菜单会指向不存在的图标：
① `build_icon_key` 是 `{来源}:{图标键}` 的**唯一派生点**，前端不得自拼前缀；
② `is_valid_icon_code` 拦非法自建码（大写 / 连字符 / 首字符非字母 / 超长），上游图标名例外；
③ 三个数据契约的缺省值决定「新增即启用」与「未提供字段不变」；
④ 落库实现经请求级上下文注入（`set_icon_store` 返回复位令牌），提供者按配置解析。
"""

# pyright: reportPrivateUsage=false, reportAbstractUsage=false, reportArgumentType=false
# pyright: reportUnknownArgumentType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.icon import base as icon_base
from bms_core.icon.base import (
    DEFAULT_ICON_STATUS,
    ICON_CODE_MAX_LENGTH,
    ICON_CUSTOM_SOURCE,
    ICON_KEY_SEPARATOR,
    ICON_NAME_MAX_LENGTH,
    ICON_SOURCES,
    ICON_STATUSES,
    ICON_SVG_MAX_BYTES,
    NULL_ICON_ID_PREFIX,
    BaseIconRegistry,
    IconDraft,
    IconInfo,
    IconPatch,
    build_icon_key,
    current_icon_store,
    get_icon_registry,
    is_valid_icon_code,
    set_icon_store,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2957)


def _request(settings: Settings | None = None) -> Any:
    """构造只读装配配置的请求载体。

    Args:
        settings: 配置对象；None 用缺省配置。

    Returns:
        Any: 请求载体。
    """
    resolved = settings or Settings()
    return cast("Any", SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=resolved))))


class TestIconConstants(UnitCase):
    """取值集合与口径常量。"""

    def test_sources_statuses_and_separator(self) -> None:
        """来源四值 / 状态二值 / 分隔符与缺省状态固定。"""
        assert list(ICON_SOURCES) == ["el", "biz", "custom", "van"]
        assert list(ICON_STATUSES) == ["active", "disabled"]
        assert ICON_CUSTOM_SOURCE == "custom"
        assert ICON_KEY_SEPARATOR == ":"
        assert DEFAULT_ICON_STATUS == "active"

    def test_limits_are_pinned(self) -> None:
        """图标键 / 名称长度上限与 SVG 字节上限是校验边界。"""
        assert ICON_CODE_MAX_LENGTH == 64
        assert ICON_NAME_MAX_LENGTH == 128
        assert ICON_SVG_MAX_BYTES == 102400
        assert NULL_ICON_ID_PREFIX == "null-"


class TestIconKeyHelpers(UnitCase):
    """图标键派生与自建码校验。"""

    def test_build_icon_key_defaults_to_custom_source(self) -> None:
        """缺省来源是租户自定义，派生 `custom:{码}`。"""
        assert build_icon_key("purchase_order") == "custom:purchase_order"

    def test_build_icon_key_honours_explicit_source(self) -> None:
        """来源可显式指定（上游图标复用同一派生规则）。"""
        assert build_icon_key("user", source="el") == "el:user"

    def test_valid_code_accepts_lowercase_snake_case(self) -> None:
        """小写字母开头、仅小写字母 / 数字 / 下划线即合法。"""
        assert is_valid_icon_code("purchase_order2") is True
        assert is_valid_icon_code("a") is True

    def test_empty_code_is_invalid(self) -> None:
        """空串直接判非法（不做正则匹配）。"""
        assert is_valid_icon_code("") is False

    def test_over_length_code_is_invalid(self) -> None:
        """超长自建码判非法。"""
        assert is_valid_icon_code("a" * (ICON_CODE_MAX_LENGTH + 1)) is False

    def test_bad_shape_codes_are_invalid(self) -> None:
        """大写 / 连字符 / 首字符非字母 / 中文都不合法。"""
        for code in ("Purchase", "purchase-order", "2purchase", "采购"):
            assert is_valid_icon_code(code) is False


class TestIconSchemas(UnitCase):
    """数据契约的缺省值。"""

    def test_draft_defaults_to_empty_tags_and_i18n(self) -> None:
        """新增入参缺省空标签与空多语言映射。"""
        draft = IconDraft(code="purchase_order", name="采购单", category="biz", svg="<svg/>")

        assert not draft.tags
        assert not draft.i18n

    def test_patch_defaults_to_all_none(self) -> None:
        """更新入参全字段可选，缺省表示不变。"""
        patch = IconPatch()

        assert patch.name is None
        assert patch.category is None
        assert patch.tags is None
        assert patch.svg is None
        assert patch.status is None
        assert patch.i18n is None

    def test_info_defaults_to_active_without_references(self) -> None:
        """图标定义缺省启用、无引用、空标签与多语言。"""
        info = IconInfo(
            id="1",
            code="purchase_order",
            name="采购单",
            category="biz",
            svg="<svg/>",
            icon_key="custom:purchase_order",
        )

        assert info.status == "active"
        assert info.reference_count == 0
        assert not info.tags
        assert not info.i18n

    def test_info_keeps_tags_and_i18n_pairs(self) -> None:
        """标签与多语言映射按插入序保留。"""
        info = IconInfo(
            id="1",
            code="purchase_order",
            name="采购单",
            category="biz",
            svg="<svg/>",
            icon_key="custom:purchase_order",
            tags=ConcurrentStableList(("采购", "单据")),
            i18n=ConcurrentStableDict({"en-US": "Purchase order"}),
        )

        assert list(info.tags) == ["采购", "单据"]
        assert dict(info.i18n) == {"en-US": "Purchase order"}


class TestIconStoreContext(UnitCase):
    """请求级落库实现的注入与复位。"""

    def test_set_and_reset_store_restores_previous_value(self) -> None:
        """设置后读取可见，复位令牌后回到未设置态。"""
        store = cast("Any", object())

        token = set_icon_store(store)

        assert current_icon_store.get() is store
        current_icon_store.reset(token)
        assert current_icon_store.get() is None

    def test_set_none_clears_store(self) -> None:
        """显式传 None 解除注入。"""
        token = set_icon_store(cast("Any", object()))

        set_icon_store(None)

        assert current_icon_store.get() is None
        current_icon_store.reset(token)


class TestIconRegistryContract(UnitCase):
    """插件端口的键、版本与抽象性。"""

    def test_contract_declares_plugin_key_and_version(self) -> None:
        """插件键与契约版本是装配期解析依据。"""
        assert BaseIconRegistry.key == "icon_registry"
        assert BaseIconRegistry.plugin_key == "icon_registry"
        assert BaseIconRegistry.plugin_name == "null"
        assert BaseIconRegistry.contract_version == "0.1.0"

    def test_contract_is_abstract(self) -> None:
        """契约不能直接实例化（五个方法均为抽象）。"""
        with pytest.raises(TypeError):
            BaseIconRegistry()


class TestIconProvider(UnitCase):
    """依赖注入提供者按配置解析实现。"""

    def test_provider_uses_configured_implementation(self) -> None:
        """按 `[icon_registry].provider` 解析并校验契约版本。"""
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.add((plugin_key, provider, expected_version))
            return "registry"

        self.monkeypatch.setattr(icon_base, "resolve_plugin", _resolve)
        settings = Settings.model_validate({"icon_registry": {"provider": "db"}})

        assert get_icon_registry(_request(settings)) == "registry"
        assert list(calls) == [("icon_registry", "db", BaseIconRegistry.contract_version)]

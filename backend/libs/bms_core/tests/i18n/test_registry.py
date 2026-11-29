"""语言清单契约与进程内快照（Kiwi 2908）。

为什么钉住：`resolve_locale` / 请求语言依赖 / 字典失效遍历都在**同步路径**上取清单，不能为取清单
引入 IO——所以契约把「异步回源」与「同步读快照」分开。四处口径错了会静默出错：
① 快照为空一律回退**种子清单**，不抛错（无库环境也要能解析语言）；
② 快照替换必须按 `sort` 排序、补 `status`、并重算默认语言（`is_default` → 首个非停用 → 种子默认）；
③ 语言解析只取**启用**语言；清单里一条启用都没有时回落种子清单（不能退化成「谁都不匹配」）；
④ `ensure_supported` 对未登记 / 已停用语言一律回落默认语言，不抛错。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.i18n import registry as registry_module
from bms_core.i18n.base import SUPPORTED_LOCALES
from bms_core.i18n.locale import LOCALE_DISABLED, LOCALE_ENABLED, LocaleInfo
from bms_core.i18n.null import NullLocaleRegistry
from bms_core.i18n.registry import (
    SEED_DEFAULT_LOCALE,
    SEED_LOCALES,
    BaseLocaleRegistry,
    get_locale_registry,
    seed_locale_infos,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2908)


class _SnapshotRegistry(BaseLocaleRegistry):
    """最小实现：清单由用例直接给定，`refresh` 只记次数（不碰库）。

    `auto_register = False`：业务侧替身，不进插件注册表（避免污染真实装配）。
    """

    auto_register = False

    def __init__(self) -> None:
        """初始化：空快照 + 可观测的调用记录。"""
        super().__init__()
        self.available: ConcurrentStableList[LocaleInfo] = ConcurrentStableList()
        self.refresh_calls = 0

    async def list_locales(self, *, enabled_only: bool = False) -> ConcurrentStableList[LocaleInfo]:
        """按给定清单返回（可选只取启用）。

        Args:
            enabled_only: 是否只返回启用语言。

        Returns:
            ConcurrentStableList[LocaleInfo]: 清单条目。
        """
        items = ConcurrentStableList(self.available)
        if enabled_only:
            return ConcurrentStableList(item for item in items if item.enabled)
        return items

    async def refresh(self) -> None:
        """记一次刷新（不替换快照：替换由 `_replace_snapshot` 显式驱动）。"""
        self.refresh_calls += 1


def _request() -> Any:
    """构造只读装配配置的请求对象。

    Returns:
        Any: 轻量请求替身。
    """
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=Settings())))


class TestSeedLocales(UnitCase):
    """种子清单：出厂兜底的唯一来源。"""

    def test_seed_has_two_locales(self) -> None:
        """种子两语言，简体中文为默认、英文排序在后。"""
        assert [code for code, _name, _rtl, _default, _sort in SEED_LOCALES] == ["zh-CN", "en-US"]
        assert SEED_DEFAULT_LOCALE == "zh-CN"

    def test_seed_locale_infos_are_new_instances(self) -> None:
        """每次返回新清单实例（供快照原子替换，不共享可变对象）。"""
        first = seed_locale_infos()
        second = seed_locale_infos()

        assert first is not second
        assert [(item.code, item.enabled, item.is_default) for item in first] == [
            ("zh-CN", True, True),
            ("en-US", True, False),
        ]


class TestEmptySnapshot(UnitCase):
    """空快照：回退种子清单与种子默认语言。"""

    def test_snapshot_falls_back_to_seed(self) -> None:
        """未刷新前同步读清单拿到种子条目。"""
        registry = _SnapshotRegistry()

        assert [item.code for item in registry.snapshot()] == ["zh-CN", "en-US"]

    def test_default_locale_is_seed_default(self) -> None:
        """未刷新前默认语言为种子默认。"""
        assert _SnapshotRegistry().default_locale() == SEED_DEFAULT_LOCALE

    def test_resolve_locale_uses_enabled_seed(self) -> None:
        """空快照下仍能按 Accept-Language 命中种子语言。"""
        registry = _SnapshotRegistry()

        assert registry.resolve_locale("en-US") == "en-US"
        assert registry.resolve_locale("ja-JP") == "zh-CN"


class TestSnapshotReplacement(UnitCase):
    """快照替换：排序、状态补齐、默认语言推导。"""

    def test_sorted_by_sort_then_code(self) -> None:
        """按 `sort` 升序，同 sort 按 code 小写升序。"""
        registry = _SnapshotRegistry()
        registry._replace_snapshot(
            ConcurrentStableList(
                (
                    LocaleInfo(code="en-US", sort=20),
                    LocaleInfo(code="zh-CN", sort=10),
                    LocaleInfo(code="ar-SA", sort=10),
                )
            )
        )

        assert [item.code for item in registry.snapshot()] == ["ar-SA", "zh-CN", "en-US"]

    def test_blank_status_defaults_to_enabled(self) -> None:
        """状态为空按启用补（库内 NULL 不等于停用）。"""
        registry = _SnapshotRegistry()
        registry._replace_snapshot(ConcurrentStableList((LocaleInfo(code="zh-CN", status=""),)))

        assert registry.snapshot()[0].status == LOCALE_ENABLED

    def test_default_locale_prefers_is_default_flag(self) -> None:
        """有 `is_default` 标记时以它为准（不取排序首位）。"""
        registry = _SnapshotRegistry()
        registry._replace_snapshot(
            ConcurrentStableList(
                (
                    LocaleInfo(code="en-US", sort=0),
                    LocaleInfo(code="zh-CN", sort=10, is_default=True),
                )
            )
        )

        assert registry.default_locale() == "zh-CN"

    def test_default_locale_falls_back_to_first_enabled(self) -> None:
        """无 `is_default` 标记时取首个非停用语言。"""
        registry = _SnapshotRegistry()
        registry._replace_snapshot(
            ConcurrentStableList(
                (
                    LocaleInfo(code="zh-CN", sort=0, status=LOCALE_DISABLED),
                    LocaleInfo(code="en-US", sort=10),
                )
            )
        )

        assert registry.default_locale() == "en-US"

    def test_default_locale_falls_back_to_seed_when_all_disabled(self) -> None:
        """全部停用时回落种子默认语言（不返回空串）。"""
        registry = _SnapshotRegistry()
        registry._replace_snapshot(ConcurrentStableList((LocaleInfo(code="zh-CN", sort=0, status=LOCALE_DISABLED),)))

        assert registry.default_locale() == SEED_DEFAULT_LOCALE


class TestRtl(UnitCase):
    """RTL 判定：按快照，未知语言按非 RTL。"""

    def test_matches_case_insensitively(self) -> None:
        """大小写不敏感命中。"""
        registry = _SnapshotRegistry()
        registry._replace_snapshot(ConcurrentStableList((LocaleInfo(code="ar-SA", rtl=True),)))

        assert registry.is_rtl("ar-sa") is True
        assert registry.is_rtl(" AR-SA ") is True

    def test_unknown_or_blank_is_not_rtl(self) -> None:
        """未知 / 空语言按非 RTL。"""
        registry = _SnapshotRegistry()
        registry._replace_snapshot(ConcurrentStableList((LocaleInfo(code="zh-CN", rtl=False),)))

        assert registry.is_rtl("fr-FR") is False
        assert registry.is_rtl("") is False


class TestResolveLocale(UnitCase):
    """同步语言解析：只取启用语言，无启用时回落种子清单。"""

    def test_disabled_locale_is_not_matched(self) -> None:
        """停用语言不参与匹配（回落默认语言）。"""
        registry = _SnapshotRegistry()
        registry._replace_snapshot(
            ConcurrentStableList(
                (
                    LocaleInfo(code="zh-CN", sort=0, is_default=True),
                    LocaleInfo(code="en-US", sort=10, status=LOCALE_DISABLED),
                )
            )
        )

        assert registry.resolve_locale("en-US") == "zh-CN"

    def test_no_enabled_locale_falls_back_to_supported(self) -> None:
        """清单全停用时回落种子语言清单（仍能匹配英文）。"""
        registry = _SnapshotRegistry()
        registry._replace_snapshot(ConcurrentStableList((LocaleInfo(code="zh-CN", sort=0, status=LOCALE_DISABLED),)))

        assert registry.resolve_locale("en-US") == "en-US"
        assert list(SUPPORTED_LOCALES) == ["zh-CN", "en-US"]


class TestEnsureSupported(UnitCase):
    """语言归一：未登记 / 停用回落默认语言。"""

    async def test_known_enabled_locale_kept_in_list_form(self) -> None:
        """已登记且启用的语言返回清单原始形态。"""
        registry = _SnapshotRegistry()
        registry.available = ConcurrentStableList((LocaleInfo(code="zh-CN", is_default=True), LocaleInfo(code="en-US")))

        assert await registry.ensure_supported("en-us") == "en-US"

    async def test_unknown_locale_falls_back(self) -> None:
        """未登记语言回落默认语言。"""
        registry = _SnapshotRegistry()
        registry.available = ConcurrentStableList((LocaleInfo(code="zh-CN", is_default=True),))

        assert await registry.ensure_supported("ja-JP") == "zh-CN"

    async def test_disabled_locale_falls_back(self) -> None:
        """停用语言回落默认语言（停用项不在启用清单里）。"""
        registry = _SnapshotRegistry()
        registry.available = ConcurrentStableList(
            (LocaleInfo(code="zh-CN", is_default=True), LocaleInfo(code="en-US", status=LOCALE_DISABLED))
        )

        assert await registry.ensure_supported("en-US") == "zh-CN"

    async def test_none_falls_back(self) -> None:
        """未提供语言回落默认语言。"""
        registry = _SnapshotRegistry()
        registry.available = ConcurrentStableList((LocaleInfo(code="zh-CN", is_default=True),))

        assert await registry.ensure_supported(None) == "zh-CN"
        assert await registry.ensure_supported("") == "zh-CN"


class TestContractAndProvider(UnitCase):
    """契约键与依赖注入提供者。"""

    def test_contract_keys(self) -> None:
        """能力域键与缺省实现名固定。"""
        assert (BaseLocaleRegistry.key, BaseLocaleRegistry.plugin_key) == ("locale_registry", "locale_registry")
        assert BaseLocaleRegistry.plugin_name == "null"
        assert BaseLocaleRegistry.contract_version

    def test_null_implementation_satisfies_contract(self) -> None:
        """缺省实现满足契约。"""
        assert isinstance(NullLocaleRegistry(), BaseLocaleRegistry)

    def test_provider_passes_provider_and_version(self) -> None:
        """提供者把配置实现名与契约版本交给解析器。"""
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()
        sentinel = NullLocaleRegistry()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.add((plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(registry_module, "resolve_plugin", _resolve)

        assert get_locale_registry(_request()) is sentinel
        assert list(calls) == [
            ("locale_registry", Settings().locale_registry.provider, BaseLocaleRegistry.contract_version)
        ]

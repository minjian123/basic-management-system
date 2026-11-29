"""数据脱敏契约与字段登记（Kiwi 2864）。

为什么钉住：脱敏基座是「哪些字段算敏感、用哪条策略、谁能看明文」的唯一登记处。登记项快照若不稳定，
序列化层每次输出字段顺序都可能变；自定义策略名若允许占用内置名或非法字符，内置策略会被悄悄顶替；
明文凭据只走 `check_plain` 单点判定——调用方一旦自己判权限，脱敏就有了第二个实现。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import Request

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.context import get_current_masker
from bms_core.core.exceptions import PluginError
from bms_core.masking import base as base_module
from bms_core.masking.base import (
    MASK_STRATEGIES,
    PLAIN_PERMISSION,
    BaseMasker,
    MaskRule,
    get_masker,
)
from bms_core.masking.null import NullMasker
from bms_core.permission.base import BasePermissionChecker
from bms_core.permission.null import NullPermissionChecker
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2864)


class _AllowingChecker(BasePermissionChecker):
    """权限检查器替身：按构造值恒定回答（业务端口，不参与插件自动登记）。"""

    auto_register = False

    def __init__(self, *, allow: bool) -> None:
        """初始化。

        Args:
            allow: 是否持权限码。
        """
        super().__init__()
        self._allow = allow

    def check(self, code: str) -> bool:
        """恒定回答。

        Args:
            code: 权限码。

        Returns:
            bool: 构造时给定的结果。
        """
        return self._allow


def _request(settings: Settings) -> Request:
    """构造带配置的请求对象。

    Args:
        settings: 应用配置。

    Returns:
        Request: 请求对象。
    """
    scope: dict[str, Any] = {  # bare-collections:allow - ASGI scope 由框架强制为内置 dict
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/",
        "raw_path": b"/",
        "query_string": b"",
        "root_path": "",
        "headers": [],
        "client": ("127.0.0.1", 4321),
        "server": ("testserver", 80),
        "state": ConcurrentStableDict(),
        "app": SimpleNamespace(state=SimpleNamespace(settings=settings)),
    }
    return Request(scope)


def _masker(*, allow_plain: bool = False) -> NullMasker:
    """构造占位掩码器（干跑用；不参与真实掩码逻辑）。

    Args:
        allow_plain: 权限检查器是否持明文权限。

    Returns:
        NullMasker: 掩码器。
    """
    return NullMasker(checker=_AllowingChecker(allow=allow_plain))


class TestContractShape(UnitCase):
    """契约形状：策略表 / 权限码 / 登记项默认值。"""

    def test_candidate_strategies(self) -> None:
        """候选策略表固定七项，`custom` 恒居末位（兜底语义）。"""
        assert list(MASK_STRATEGIES) == ["phone", "id_card", "email", "bank_card", "name", "address", "custom"]
        assert PLAIN_PERMISSION == "data:plain"
        assert (BaseMasker.key, BaseMasker.plugin_key) == ("masking", "masking")
        assert BaseMasker.plugin_name == "null"

    def test_mask_rule_defaults_to_custom(self) -> None:
        """未给策略时登记为 `custom`（全掩码兜底）。"""
        rule = MaskRule(field="secret")

        assert (rule.field, rule.strategy) == ("secret", "custom")


class TestFieldRegistration(UnitCase):
    """字段登记：重复以最后一次为准，快照按字段名排序。"""

    def test_register_returns_rule_and_tracks_fields(self) -> None:
        """登记返回登记项，字段集合与登记项快照同步。"""
        masker = _masker()

        rule = masker.register("phone")

        assert rule == MaskRule(field="phone", strategy="custom")
        assert set(masker.masked_fields) == {"phone"}
        assert list(masker.rules()) == [rule]

    def test_duplicate_registration_takes_last(self) -> None:
        """同字段重复登记以最后一次为准（装配期后注册不叠加）。"""
        masker = _masker()

        masker.register("phone", "phone")
        masker.register("phone", "custom")

        assert len(list(masker.rules())) == 1
        assert next(iter(masker.rules())).strategy == "custom"

    def test_rules_are_sorted_by_field(self) -> None:
        """登记项快照按字段名排序（输出稳定，便于比对与断点）。"""
        masker = _masker()

        for field in ("user_email", "bank_card", "phone"):
            masker.register(field, "custom")

        assert [rule.field for rule in masker.rules()] == ["bank_card", "phone", "user_email"]


class TestStrategyRegistration(UnitCase):
    """自定义策略登记：内置名不可占用、名称须 snake_case。"""

    def test_builtin_names_are_reserved(self) -> None:
        """与内置策略同名即拒（不允许顶替内置规则）。"""
        masker = _masker()

        with pytest.raises(PluginError) as exc:
            masker.register_strategy("phone", lambda value, char: value)

        self.assert_error(exc.value, code=40002, message="内置策略同名")

    def test_name_format_is_validated(self) -> None:
        """非小写 snake_case 的名字即拒。"""
        masker = _masker()

        for name in ("Bad", "1abc", "with-dash", ""):
            with pytest.raises(PluginError) as exc:
                masker.register_strategy(name, lambda value, char: value)

            self.assert_error(exc.value, code=40002, message="格式非法")

    def test_custom_strategy_is_sorted_and_kept(self) -> None:
        """合法自定义策略按名排序可查（同名覆盖为最后一次）。"""
        masker = _masker()

        masker.register_strategy("second_one", lambda value, char: f"{value}{char}")
        masker.register_strategy("first_one", lambda value, char: char)
        masker.register_strategy("first_one", lambda value, char: value)

        assert list(masker.strategies()) == ["first_one", "second_one"]


class TestPlainPermission(UnitCase):
    """明文判定：单点走权限检查器。"""

    def test_check_plain_follows_checker(self) -> None:
        """持码为 True、不持码为 False。"""
        assert _masker(allow_plain=True).check_plain() is True
        assert _masker(allow_plain=False).check_plain() is False

    def test_check_plain_uses_plain_permission_code(self) -> None:
        """判定用的权限码恒为 `data:plain`。"""
        seen: ConcurrentStableList[str] = ConcurrentStableList()

        class _Recorder(_AllowingChecker):
            """记录被问询的权限码。"""

            def check(self, code: str) -> bool:
                seen.add(code)
                return True

        masker = NullMasker(checker=_Recorder(allow=True))

        masker.check_plain()

        assert list(seen) == [PLAIN_PERMISSION]

    def test_placeholder_checker_still_reports_true_in_base(self) -> None:
        """基座不做 fail-closed 判断（占位检查器恒定允许即视为持码；真实实现对占位另有收敛）。"""
        assert NullMasker(checker=NullPermissionChecker()).check_plain() is True


class TestProvider(UnitCase):
    """提供者：取掩码器并写入请求上下文，请求结束复位。"""

    async def test_injects_and_resets_request_masker(self) -> None:
        """生成器内上下文可用，关闭生成器即复位。"""
        settings = Settings.model_validate({"masking": {"provider": "default"}})
        recorded: ConcurrentStableList[tuple[str, str, str]] = ConcurrentStableList()
        masker = _masker()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            recorded.add((plugin_key, provider or "", expected_version or ""))
            return masker

        self.monkeypatch.setattr(base_module, "resolve_plugin", _resolve)
        generator = cast("AsyncGenerator[BaseMasker]", get_masker(_request(settings)))

        injected = await anext(generator)

        assert injected is masker
        assert get_current_masker() is masker
        assert list(recorded) == [("masking", "default", BaseMasker.contract_version)]

        await generator.aclose()

        assert get_current_masker() is None

"""降级动作契约与提供者（Kiwi 2972）。

为什么钉住：降级矩阵的口径是「基座只给动作、不接管调用链」，契约面必须把四类动作表达完整：
① 依赖清单是降级矩阵行，`circuit` 域**单向复用**本常量（新增依赖必须两处同源）；
② 四种动作（不降级 / 默认值 / 跳过 / 降级通道）互斥且语义明确，调用方按动作自行处理；
③ 契约按依赖 + 可选异常给出动作，允许实现按异常类型细分；
④ 提供者按 `[fallback].provider` 解析并带契约版本校验。
"""

# pyright: reportPrivateUsage=false, reportAbstractUsage=false, reportArgumentType=false
# pyright: reportUnknownArgumentType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

import inspect
from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.fallback import base as fallback_base
from bms_core.fallback.base import (
    DEPENDENCIES,
    BaseFallbackPolicy,
    FallbackAction,
    get_fallback_policy,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2972)


def _request(settings: Settings | None = None) -> Any:
    """构造只读装配配置的请求载体。

    Args:
        settings: 配置对象；None 用缺省配置。

    Returns:
        Any: 请求载体。
    """
    resolved = settings or Settings()
    return cast("Any", SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=resolved))))


class TestFallbackConstants(UnitCase):
    """依赖清单与动作枚举。"""

    def test_dependencies_match_degradation_matrix(self) -> None:
        """七类依赖与《架构设计 · 性能与安全》降级矩阵行一致。"""
        assert list(DEPENDENCIES) == [
            "redis",
            "database",
            "msg",
            "elasticsearch",
            "minio",
            "mail_sms",
            "external_api",
        ]

    def test_actions_are_four_exclusive_values(self) -> None:
        """四类动作取值固定（字符串值即对外契约）。"""
        assert [action.value for action in FallbackAction] == ["raise", "default", "skip", "degrade"]

    def test_action_is_string_enum_for_serialization(self) -> None:
        """动作是字符串枚举，可直接写日志 / 指标标签。"""
        assert FallbackAction.RAISE == "raise"
        assert isinstance(FallbackAction.DEGRADE, str)


class TestFallbackContract(UnitCase):
    """插件端口的键、版本、抽象性与签名。"""

    def test_contract_declares_plugin_key_and_version(self) -> None:
        """插件键与契约版本是装配期解析依据。"""
        assert BaseFallbackPolicy.key == "fallback"
        assert BaseFallbackPolicy.plugin_key == "fallback"
        assert BaseFallbackPolicy.plugin_name == "null"
        assert BaseFallbackPolicy.contract_version == "0.1.0"

    def test_contract_is_abstract(self) -> None:
        """契约不能直接实例化。"""
        with pytest.raises(TypeError):
            BaseFallbackPolicy()

    def test_resolve_takes_dependency_and_optional_exception(self) -> None:
        """解析入参是「依赖 + 可选异常」（异常供实现按类型细分）。"""
        signature = inspect.signature(BaseFallbackPolicy.resolve)

        assert list(signature.parameters) == ["self", "dependency", "exc"]


class TestFallbackProvider(UnitCase):
    """依赖注入提供者按配置解析实现。"""

    def test_provider_uses_configured_implementation(self) -> None:
        """按 `[fallback].provider` 解析并校验契约版本。"""
        calls: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            calls.add((plugin_key, provider, expected_version))
            return "policy"

        self.monkeypatch.setattr(fallback_base, "resolve_plugin", _resolve)
        settings = Settings.model_validate({"fallback": {"provider": "matrix"}})

        assert get_fallback_policy(_request(settings)) == "policy"
        assert list(calls) == [("fallback", "matrix", BaseFallbackPolicy.contract_version)]

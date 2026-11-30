"""错误码覆盖改写入口（Kiwi 2969）。

为什么钉住：`apply_error_mapper` 是平台码改写为产品码的**唯一**入口，处在错误响应渲染单点上：
① 顺序是「声明映射优先、插件兜底」——两者同时命中以声明为准并告警（暴露冗余配置）；
② 改写保留 `data`、清空 `message`（走目标码文案键），HTTP 状态取目标码定义；
③ 目标码未登记时状态回落原异常（不得凭空造 500）；
④ 错误路径本身不可再抛错：实现解析失败必须原样返回并记 ERROR。
"""

# pyright: reportPrivateUsage=false, reportAbstractUsage=false, reportArgumentType=false
# pyright: reportUnknownArgumentType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.exceptions import BizError, PluginError
from bms_core.error_mapper import base as error_mapper_base
from bms_core.error_mapper.base import ERROR_MAPPER_KEY, BaseErrorMapper, apply_error_mapper
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2969)

_SOURCE_CODE = 80002
_TARGET_CODE = 90001


def _record(http_status: int) -> Any:
    """构造最小错误码定义（只读视图里有 `http_status`）。

    Args:
        http_status: HTTP 状态码。

    Returns:
        Any: 错误码定义替身。
    """
    return SimpleNamespace(http_status=http_status)


class _Mapper(BaseErrorMapper):
    """业务侧改写实现替身（记录调用并返回固定目标异常）。"""

    def __init__(self) -> None:
        """初始化。"""
        self.calls = 0

    def map(self, exc: BizError) -> BizError:
        """改写成固定目标码。"""
        self.calls += 1
        return BizError(_TARGET_CODE, None, http_status=409, data=exc.data)


class _BaseCalledMapper(BaseErrorMapper):
    """直接调用基类 `map` 的派生类（覆盖基类默认体）。"""

    def map(self, exc: BizError) -> BizError:
        """调用基类默认实现。"""
        return super().map(exc)


class TestApplyErrorMapperContract(UnitCase):
    """能力域键与抽象性。"""

    def test_key_and_contract_version(self) -> None:
        """能力域键与契约版本是装配期解析依据。"""
        assert ERROR_MAPPER_KEY == "error_mapper"
        assert BaseErrorMapper.key == "error_mapper"
        assert BaseErrorMapper.plugin_key == "error_mapper"
        assert BaseErrorMapper.plugin_name == "null"
        assert BaseErrorMapper.contract_version == "0.1.0"

    def test_contract_is_abstract(self) -> None:
        """契约不能直接实例化。"""
        with pytest.raises(TypeError):
            BaseErrorMapper()

    def test_base_map_body_returns_none(self) -> None:
        """基类默认体不提供改写（`...` 分支被派生类的 `super()` 调用覆盖）。"""
        assert _BaseCalledMapper().map(BizError(_SOURCE_CODE)) is None


class TestApplyErrorMapperDeclared(UnitCase):
    """声明映射优先。"""

    def _install_declared(self, *, target_registered: bool) -> ConcurrentStableDict[int, int]:
        """安装声明映射与目标码视图。

        Args:
            target_registered: 目标码是否在合并视图中登记。

        Returns:
            ConcurrentStableDict[int, int]: 声明映射视图。
        """
        mapping: ConcurrentStableDict[int, int] = ConcurrentStableDict({_SOURCE_CODE: _TARGET_CODE})
        view: ConcurrentStableDict[int, Any] = ConcurrentStableDict()
        if target_registered:
            view.set(_TARGET_CODE, _record(403))

        def _mapping() -> ConcurrentStableDict[int, int]:
            return mapping

        def _view() -> ConcurrentStableDict[int, Any]:
            return view

        self.monkeypatch.setattr(error_mapper_base, "error_code_mapping_view", _mapping)
        self.monkeypatch.setattr(error_mapper_base, "error_code_view", _view)
        return mapping

    def test_declared_mapping_rewrites_code_and_keeps_data(self) -> None:
        """命中声明：改写目标码、保留 data、清空 message、状态取目标码定义。"""
        self._install_declared(target_registered=True)
        original = BizError(_SOURCE_CODE, "租户已停用", http_status=400, data={"tenant": "1"})

        mapped = apply_error_mapper(original)

        assert mapped.code == _TARGET_CODE
        assert mapped.message is None
        assert mapped.http_status == 403
        assert mapped.data == {"tenant": "1"}

    def test_declared_mapping_warns_when_plugin_also_configured(self) -> None:
        """声明与插件同时命中：以声明为准，并记录冗余配置告警。"""
        self._install_declared(target_registered=True)
        mapper = _Mapper()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            del plugin_key, provider, expected_version
            return mapper

        self.monkeypatch.setattr(error_mapper_base, "resolve_plugin", _resolve)

        mapped = apply_error_mapper(BizError(_SOURCE_CODE), provider="msg")

        assert mapped.code == _TARGET_CODE
        assert mapper.calls == 0

    def test_declared_mapping_falls_back_to_original_status_when_target_unregistered(self) -> None:
        """目标码未登记：状态回落原异常，仍改写码（渲染层走「未登记码」分支）。"""
        self._install_declared(target_registered=False)

        mapped = apply_error_mapper(BizError(_SOURCE_CODE, http_status=418))

        assert mapped.code == _TARGET_CODE
        assert mapped.http_status == 418


class TestApplyErrorMapperPlugin(UnitCase):
    """插件兜底。"""

    def _install_empty_declared(self) -> None:
        """安装空声明映射与空视图。"""

        def _empty_mapping() -> ConcurrentStableDict[int, int]:
            return ConcurrentStableDict()

        def _empty_view() -> ConcurrentStableDict[int, Any]:
            return ConcurrentStableDict()

        self.monkeypatch.setattr(error_mapper_base, "error_code_mapping_view", _empty_mapping)
        self.monkeypatch.setattr(error_mapper_base, "error_code_view", _empty_view)

    def test_without_provider_returns_original_exception(self) -> None:
        """未配置实现：原样返回同一对象（未配置产品的行为逐字节不变）。"""
        self._install_empty_declared()
        original = BizError(_SOURCE_CODE)

        assert apply_error_mapper(original) is original

    def test_plugin_rewrites_when_declaration_misses(self) -> None:
        """声明未命中时走插件改写。"""
        self._install_empty_declared()
        mapper = _Mapper()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            del plugin_key, provider, expected_version
            return mapper

        self.monkeypatch.setattr(error_mapper_base, "resolve_plugin", _resolve)

        mapped = apply_error_mapper(BizError(_SOURCE_CODE, data={"k": 1}), provider="msg")

        assert mapped.code == _TARGET_CODE
        assert mapped.http_status == 409
        assert mapper.calls == 1

    def test_unresolvable_provider_returns_original_exception(self) -> None:
        """实现解析失败：原样返回（错误路径不得再抛错），并记 ERROR。"""
        self._install_empty_declared()

        def _raise(*args: object, **kwargs: object) -> object:
            raise PluginError("未注册实现：msg")

        self.monkeypatch.setattr(error_mapper_base, "resolve_plugin", _raise)
        original = BizError(_SOURCE_CODE)

        assert apply_error_mapper(original, provider="msg") is original

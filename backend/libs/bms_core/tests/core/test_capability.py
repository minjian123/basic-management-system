"""能力域中间层（Kiwi 2563）：占位 / 空实现 / 未实现 / 能力域 / 异步资源。

这几类决定「没接真实实现时会不会静默通过」：占位必须可识别（`placeholder`），
未实现必须抛错（不能返回 None 让调用方继续），异步资源必须能 `async with` 自动释放。
"""

from __future__ import annotations

import pytest

from bms_core.core.capability import (
    BaseAsyncResource,
    BaseCapability,
    BaseNullObject,
    BasePlaceholder,
    BaseStub,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2563)


class _NullProvider(BaseNullObject):
    """空实现样例：实现契约但无副作用。"""


class _PendingStub(BaseStub):
    """未实现样例：统一走 `_not_implemented()`。"""


class _Resource(BaseAsyncResource):
    """异步资源样例：记录释放次数。"""

    def __init__(self) -> None:
        """初始化为未释放。"""
        self.closed = 0

    async def aclose(self) -> None:
        """累加释放次数。"""
        self.closed += 1


class TestPlaceholder(UnitCase):
    """占位与空实现。"""

    async def test_placeholder_is_marked_and_described(self) -> None:
        """占位标记可判定，描述文案点明「待回补」——启动校验据此拦未接线的实现。"""
        provider = _NullProvider()

        assert provider.placeholder is True
        assert isinstance(provider, BasePlaceholder)
        assert "占位实现" in provider.describe()
        assert "待回补真实实现" in provider.describe()

    async def test_null_object_implements_contract_without_side_effects(self) -> None:
        """空实现继承占位语义但自身不额外抛错（Null Object 模式）。"""
        assert isinstance(_NullProvider(), BaseNullObject)


class TestStub(UnitCase):
    """未实现占位。"""

    async def test_not_implemented_mentions_class_and_feature(self) -> None:
        """异常文案带类名与功能点（排查时直接看出「哪个类的哪个功能没做」）。"""
        error = _PendingStub()._not_implemented("批量导入")  # pyright: ignore[reportPrivateUsage]

        assert isinstance(error, NotImplementedError)
        assert "_PendingStub" in str(error)
        assert "批量导入" in str(error)

    async def test_not_implemented_without_feature(self) -> None:
        """不传功能点时不留悬空冒号。"""
        message = str(_PendingStub()._not_implemented())  # pyright: ignore[reportPrivateUsage]

        assert message == "_PendingStub 尚未实现"


class TestCapabilityKey(UnitCase):
    """能力域标识。"""

    async def test_default_key_and_override(self) -> None:
        """缺省 `capability`；子类覆写后供注册与依赖注入取用。"""

        class _Search(BaseCapability):
            key = "search"

        assert BaseCapability.key == "capability"
        assert _Search.key == "search"


class TestAsyncResource(UnitCase):
    """异步资源生命周期。"""

    async def test_async_context_closes_on_exit(self) -> None:
        """`async with` 退出即释放（不依赖调用方手写 try/finally）。"""
        resource = _Resource()

        async with resource as entered:
            assert entered is resource
            assert resource.closed == 0

        assert resource.closed == 1

    async def test_abstract_requires_aclose(self) -> None:
        """未实现 `aclose` 不能实例化：避免「忘了释放」的资源混进登记表。"""
        with pytest.raises(TypeError):
            BaseAsyncResource()  # pyright: ignore[reportAbstractUsage]

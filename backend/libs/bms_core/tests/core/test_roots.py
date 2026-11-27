"""三个体系根（Kiwi 2558）：值对象 frozen、数据契约可变、框架对象标识与默认释放。

体系根的分工是硬约定（《后端基类清单》）：值对象必须不可变（否则哈希与缓存键失效），
数据契约必须可变（ORM / Pydantic 要能赋值），框架对象不参与值语义但要有 `aclose` 钩子位。
"""

from __future__ import annotations

import dataclasses

import pytest

from bms_core.core.roots import (
    FRAMEWORK_OBJECT_KIND,
    BaseDataContract,
    BaseFrameworkObject,
    BaseValueObject,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2558)


@dataclasses.dataclass(frozen=True)
class _Money(BaseValueObject):
    """值对象样例：金额 + 币种（frozen）。"""

    amount: int
    currency: str


@dataclasses.dataclass
class _Draft(BaseDataContract):
    """数据契约样例：可变的草稿行。"""

    title: str


class _PlainFramework(BaseFrameworkObject):
    """框架对象样例：只继承体系根，不覆写任何东西。"""


class TestValueObjectRoot(UnitCase):
    """值对象体系：不可变 + 相等 + 哈希由 dataclass 生成。"""

    async def test_frozen_blocks_assignment(self) -> None:
        """赋值必须抛 `FrozenInstanceError`：不可变是缓存键与集合元素的前提。"""
        money = _Money(100, "CNY")

        with pytest.raises(dataclasses.FrozenInstanceError):
            money.amount = 200  # pyright: ignore[reportAttributeAccessIssue]

    async def test_equality_and_hash_follow_fields(self) -> None:
        """同字段相等且同哈希（可直接作字典键）。"""
        assert _Money(100, "CNY") == _Money(100, "CNY")
        assert hash(_Money(100, "CNY")) == hash(_Money(100, "CNY"))
        assert _Money(100, "CNY") != _Money(100, "USD")


class TestDataContractRoot(UnitCase):
    """数据契约体系：可变（供 ORM / Pydantic 赋值），默认按身份比较。"""

    async def test_mutable_fields(self) -> None:
        """字段可改：契约是「传参载体」，不是值对象。"""
        draft = _Draft("a")

        draft.title = "b"

        assert draft.title == "b"

    async def test_default_equality_is_identity_for_plain_dataclass(self) -> None:
        """`@dataclass` 生成按字段比较；未加 eq 语义由子类决定，这里只钉「同字段相等」。"""
        assert _Draft("a") == _Draft("a")


class TestFrameworkObjectRoot(UnitCase):
    """框架对象体系：统一标识 + 默认空释放。"""

    async def test_default_kind_and_aclose(self) -> None:
        """缺省 `object_kind=framework`，`aclose` 是空操作（不需要释放的对象无需覆写）。"""
        item = _PlainFramework()

        assert item.object_kind == FRAMEWORK_OBJECT_KIND == "framework"
        await item.aclose()

    async def test_kind_is_class_level(self) -> None:
        """标识是类属性：注册表按类登记，不依赖实例状态。"""
        assert _PlainFramework.object_kind == "framework"

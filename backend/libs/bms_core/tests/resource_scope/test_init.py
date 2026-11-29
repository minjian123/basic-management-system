"""作用域能力域对外导出面（Kiwi 2749）：统一从包根导入。

为什么钉住：各服务与产品一律 `from bms_core.resource_scope import ...`，包根就是这一层的公开契约面。
导出面若有名字漏挂或指向别的对象，调用方会在导入期或运行期拿到不同实现（典型是「同一个类两个身份」，
`isinstance` 判定随之失效）。这里逐名核对：`__all__` 里每个名字都能取到实体、且与所属子模块是同一对象。
"""

from __future__ import annotations

import pytest

import bms_core.resource_scope as package
from bms_core.resource_scope import acl as acl_module
from bms_core.resource_scope import base as base_module
from bms_core.resource_scope import null as null_module
from bms_core.resource_scope import resolver as resolver_module
from bms_core.resource_scope import rules as rules_module
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2749)


class TestExports(UnitCase):
    """导出面：完备性与同一性。"""

    async def test_every_name_is_importable(self) -> None:
        """`__all__` 中每个名字都能从包根取到。"""
        missing = [name for name in package.__all__ if not hasattr(package, name)]

        assert missing == []

    async def test_names_are_the_same_objects_as_submodules(self) -> None:
        """导出对象与所属子模块是同一对象（不复制、不二次包装）。"""
        assert package.ResourceScopeKey is base_module.ResourceScopeKey
        assert package.ScopeResourceTypeRecord is base_module.ScopeResourceTypeRecord
        assert package.BaseScopeResolver is resolver_module.BaseScopeResolver
        assert package.ResolvedScope is resolver_module.ResolvedScope
        assert package.BaseScopeRule is rules_module.BaseScopeRule
        assert package.BaseResourceAcl is acl_module.BaseResourceAcl
        assert package.NullScopeResolver is null_module.NullScopeResolver

    async def test_all_has_no_duplicates(self) -> None:
        """导出清单无重复名（重复会让 `__all__` 失去审计意义）。"""
        assert len(package.__all__) == len(set(package.__all__))

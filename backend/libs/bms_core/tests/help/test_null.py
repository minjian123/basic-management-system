"""帮助内容缺省实现（Kiwi 2921）。

为什么钉住：内容表归帮助内容维护任务，在此之前解析链仍要能完整运行——占位实现必须
「恒定未命中 + 不查库 + 无副作用」，命中判据自然落到「未命中 + 分类为空」，
前端据此隐藏帮助按钮（不出现「点了没反应」）。若它开始查库或抛出「未实现」，
没有内容表的部署会在每次页面帮助请求上报错。
"""

from __future__ import annotations

import pytest

from bms_core.core.capability import BaseNullObject
from bms_core.core.concurrent import ConcurrentStableFrozenList
from bms_core.help.content import (
    BaseHelpContentResolver,
    HelpAnchorCandidate,
    HelpContentQuery,
    HelpLevel,
)
from bms_core.help.null import NullHelpContentResolver
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2921)


class TestNullHelpContentResolver(UnitCase):
    """占位内容解析：任何候选都返回空结果。"""

    async def test_returns_empty_result(self) -> None:
        """恒定未命中（空结果不是错误）。"""
        resolver = NullHelpContentResolver()
        query = HelpContentQuery(
            locale="zh-CN",
            candidates=ConcurrentStableFrozenList(
                (
                    HelpAnchorCandidate(level=HelpLevel.FIELD, help_key="platform:user:form:name:"),
                    HelpAnchorCandidate(level=HelpLevel.GLOBAL, help_key=None),
                )
            ),
        )

        result = await resolver.resolve(query)

        assert result.matched is False
        assert (result.level, result.help_key, result.article) == (None, None, None)
        assert not result.related
        assert not result.categories

    async def test_ignores_request_argument(self) -> None:
        """请求参数被忽略（占位实现不读装配态、不查库）。"""
        resolver = NullHelpContentResolver()
        query = HelpContentQuery(
            locale="en-US",
            candidates=ConcurrentStableFrozenList((HelpAnchorCandidate(level=HelpLevel.GLOBAL, help_key=None),)),
        )

        assert (await resolver.resolve(query, request=None)).matched is False
        assert (await resolver.resolve(query)).matched is False

    def test_satisfies_contract_and_is_null_object(self) -> None:
        """满足内容解析契约且标记为占位实现（装配期可解析、启动检查可见）。"""
        resolver = NullHelpContentResolver()

        assert isinstance(resolver, BaseHelpContentResolver)
        assert isinstance(resolver, BaseNullObject)
        assert resolver.plugin_name == "null"

    async def test_empty_candidates_still_empty_result(self) -> None:
        """空候选链也返回空结果（不抛错）。"""
        resolver = NullHelpContentResolver()
        query = HelpContentQuery(locale="zh-CN", candidates=ConcurrentStableFrozenList())

        assert (await resolver.resolve(query)).matched is False

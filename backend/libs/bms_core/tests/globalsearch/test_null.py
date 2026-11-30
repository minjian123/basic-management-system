"""全局检索占位实现（Kiwi 2955）。

为什么钉住：未接入全文检索阶段时三个端口全走占位，占位行为即线上行为：
① 三类检索固定空结果，但**必须显式置 `degraded=True`** 并给出降级原因与替代入口，
   前端据此提示「检索暂不可用，改用列表页兜底」，而不是把空结果当「没有数据」；
② 可检索域恒空——占位不臆造权限并集；
③ 不连 ES，任何入参都不改变结果形态。
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.globalsearch.null import NullAuditSearch, NullFileContentSearch, NullGlobalSearch
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2955)


class TestNullGlobalSearch(UnitCase):
    """占位多域检索。"""

    async def test_domains_are_empty(self) -> None:
        """可检索域恒空（不臆造权限并集）。"""
        domains = await NullGlobalSearch().domains()

        assert not domains

    async def test_search_returns_degraded_empty_result(self) -> None:
        """空分组 + 降级标记 + 降级原因 + 替代入口。"""
        result = await NullGlobalSearch().search("订单", types=ConcurrentStableList(("user",)), page=2, size=5)

        assert not result.groups
        assert result.total == 0
        assert result.degraded is True
        assert result.degrade_reason == "unavailable"
        assert result.alternative == "db_fuzzy"


class TestNullAuditSearch(UnitCase):
    """占位审计检索。"""

    async def test_audit_logs_returns_degraded_empty_result(self) -> None:
        """空命中 + 降级标记（时间范围与类型过滤都被忽略）。"""
        moment = datetime(2026, 11, 30, tzinfo=UTC)

        result = await NullAuditSearch().audit_logs(
            "登录失败",
            log_type="login",
            start_time=moment,
            end_time=moment,
            page=3,
            size=10,
        )

        assert not result.hits
        assert result.total == 0
        assert result.degraded is True
        assert result.degrade_reason == "unavailable"
        assert result.alternative == "db_fuzzy"


class TestNullFileContentSearch(UnitCase):
    """占位文件内容检索。"""

    async def test_file_content_returns_degraded_empty_result(self) -> None:
        """空命中 + 降级标记（文件类型过滤被忽略）。"""
        result = await NullFileContentSearch().file_content("合同", file_type="pdf", page=1, size=20)

        assert not result.hits
        assert result.total == 0
        assert result.degraded is True
        assert result.degrade_reason == "unavailable"
        assert result.alternative == "db_fuzzy"

    def test_null_implementations_register_as_null_plugins(self) -> None:
        """三个占位实现都挂 `null` 插件名。"""
        implementations = (NullGlobalSearch(), NullAuditSearch(), NullFileContentSearch())

        assert [item.plugin_name for item in implementations] == ["null", "null", "null"]

"""检索服务三端点（Kiwi 3360）：多域聚合 / 审计日志 / 文件内容。

三端点当前都委托基座 `globalsearch` 能力域，而测试装配把实现选择置空（回落 `Null*` 占位）——
因此本文件断言的是**契约映射与占位语义**：分组为空、`degraded=True`、降级原因与替代入口固定，
以及参数映射（域限定 / 分页 / 时间范围）与参数校验。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from tests_support.service_cases import SearchCase

pytestmark = pytest.mark.kiwi_id(3360)

_GLOBAL = "/api/v1/search/global"
_LOGS = "/api/v1/search/logs"
_FILES = "/api/v1/search/files"

_NULL_REASON = "unavailable"
_NULL_ALTERNATIVE = "db_fuzzy"


def _window(*, hours: int = 1) -> ConcurrentStableDict[str, str]:
    """构造审计检索的时间窗查询参数（ISO 8601）。

    Args:
        hours: 时间窗长度（小时）。

    Returns:
        ConcurrentStableDict[str, str]: `start_time` / `end_time` 查询参数。
    """
    end = datetime.now(UTC)
    return ConcurrentStableDict({"start_time": (end - timedelta(hours=hours)).isoformat(), "end_time": end.isoformat()})


class TestGlobalSearch(SearchCase):
    """多域聚合检索。"""

    async def test_placeholder_returns_degraded_empty_groups(self) -> None:
        """占位实现返回空分组 + 降级标记（不连搜索引擎）。"""
        response = await self.http.get(_GLOBAL, params={"q": self.slug("kw")})

        assert response.status_code == 200
        body = response.json()
        assert body["code"] == 0
        assert body["data"]["groups"] == []
        assert body["data"]["total"] == 0  # premise: own-data 占位实现恒返回 0，与库内业务数据无关
        assert body["data"]["degraded"] is True
        assert body["data"]["degrade_reason"] == _NULL_REASON
        assert body["data"]["alternative"] == _NULL_ALTERNATIVE

    async def test_types_and_paging_are_accepted(self) -> None:
        """域限定（多值）与分页参数直接透传（占位实现忽略但仍须通过映射）。"""
        response = await self.http.get(
            _GLOBAL,
            params=[("q", self.slug("kw")), ("types", "user"), ("types", "role"), ("page", "2"), ("size", "5")],
        )

        assert response.json()["code"] == 0
        assert response.json()["data"]["groups"] == []

    async def test_missing_query_is_param_error(self) -> None:
        """缺必填关键词即参数错误（10001，HTTP 200 的统一响应口径）。"""
        response = await self.http.get(_GLOBAL)

        assert response.status_code == 200
        assert response.json()["code"] == 10001

    async def test_page_and_size_bounds(self) -> None:
        """页码 1~100、条数 1~200 是硬边界，越界即参数错误。"""
        broken = (
            {"q": "x", "page": "0"},
            {"q": "x", "page": "101"},
            {"q": "x", "size": "0"},
            {"q": "x", "size": "201"},
        )
        for params in broken:
            response = await self.http.get(_GLOBAL, params=params)

            assert response.json()["code"] == 10001, params


class TestAuditSearch(SearchCase):
    """审计日志检索。"""

    async def test_placeholder_returns_degraded_hits(self) -> None:
        """占位实现返回空命中 + 降级标记（时间窗与类型过滤均透传）。"""
        params = _window()
        params["q"] = self.slug("kw")
        params["log_type"] = "operation"

        response = await self.http.get(_LOGS, params=params)

        body = response.json()
        assert body["code"] == 0
        assert body["data"]["hits"] == []
        assert body["data"]["total"] == 0  # premise: own-data 占位实现恒返回 0，与库内业务数据无关
        assert body["data"]["degraded"] is True
        assert body["data"]["degrade_reason"] == _NULL_REASON

    async def test_time_range_required(self) -> None:
        """起止时间必填（缺一端即参数错误）。"""
        started = await self.http.get(_LOGS, params={"q": "x"})
        only_start = await self.http.get(_LOGS, params={"q": "x", "start_time": datetime.now(UTC).isoformat()})

        assert started.json()["code"] == 10001
        assert only_start.json()["code"] == 10001

    async def test_invalid_time_format_is_param_error(self) -> None:
        """时间格式非法即参数错误（不是 500）。"""
        response = await self.http.get(_LOGS, params={"q": "x", "start_time": "not-a-time", "end_time": "x"})

        assert response.json()["code"] == 10001


class TestFileContentSearch(SearchCase):
    """文件内容检索。"""

    async def test_placeholder_returns_degraded_hits(self) -> None:
        """占位实现返回空命中 + 降级标记。"""
        response = await self.http.get(_FILES, params={"q": self.slug("kw"), "file_type": "pdf"})

        body = response.json()
        assert body["code"] == 0
        assert body["data"]["hits"] == []
        assert body["data"]["degraded"] is True
        assert body["data"]["alternative"] == _NULL_ALTERNATIVE

    async def test_missing_query_is_param_error(self) -> None:
        """缺必填关键词即参数错误。"""
        response = await self.http.get(_FILES)

        assert response.json()["code"] == 10001

    async def test_paging_bounds(self) -> None:
        """分页越界即参数错误。"""
        response = await self.http.get(_FILES, params={"q": "x", "page": "101"})

        assert response.json()["code"] == 10001

"""路由聚合登记：七个模块路由统一挂到 `/api/v1`，方法与路径不重复。

聚合漏挂一个模块 = 那组端点 404，且**不会**被覆盖率发现（模块本身仍被导入）。本文件按
「路径前缀 + 方法 + 代表路径」锁定登记面，端点语义由各端点用例覆盖。

聚合结果是 FastAPI 的 `_IncludedRouter`（一个挂载点 + 内部模块路由），因此路径要
「挂载前缀 + 模块内路径」两段拼出来。
"""

# 本文件遍历 FastAPI 的 `_IncludedRouter` 内部结构（框架私有形状），故放开成员与变量类型判定。
# pyright: reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownParameterType=false

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList, ConcurrentStableSet
from bms_notification.api.router import api_router
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3414)

_PREFIX = "/api/v1"
_REPRESENTATIVE = (
    ("GET", "/api/v1/notifications"),
    ("GET", "/api/v1/notifications/unread-count"),
    ("POST", "/api/v1/notifications/read"),
    ("GET", "/api/v1/notifications/internal/unread-count"),
    ("GET", "/api/v1/notices"),
    ("GET", "/api/v1/notices/published"),
    ("POST", "/api/v1/notices/internal/expire"),
    ("GET", "/api/v1/mail/templates"),
    ("POST", "/api/v1/mail/internal/send"),
    ("GET", "/api/v1/sms/templates"),
    ("POST", "/api/v1/sms/send"),
)


def _pairs() -> ConcurrentStableList[tuple[str, str]]:
    """聚合路由登记的全部（方法, 路径）组合（保持登记序）。

    Returns:
        ConcurrentStableList[tuple[str, str]]: 组合清单。
    """
    pairs: ConcurrentStableList[tuple[str, str]] = ConcurrentStableList()
    for included in api_router.routes:
        prefix = str(included.include_context.prefix)  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType]
        for route in included.original_router.routes:  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType]
            for method in sorted(getattr(route, "methods", ()) or ()):
                pairs.add((str(method), prefix + str(route.path)))
    return pairs


class TestAggregation(ServiceUnitCase):
    """聚合结果的结构。"""

    def test_every_path_under_versioned_prefix(self) -> None:
        """所有业务路径都在 `/api/v1` 下（探针由基座单独挂载，不在此登记）。"""
        pairs = _pairs()
        paths = ConcurrentStableList(path for _, path in pairs)

        assert pairs
        assert all(path.startswith(_PREFIX) for path in paths)
        assert "/healthz" not in paths

    def test_representative_endpoints_registered(self) -> None:
        """七组模块的代表路径都在（漏挂一个模块即在此暴露）。"""
        pairs = _pairs()

        for method, path in _REPRESENTATIVE:
            assert (method, path) in pairs

    def test_no_duplicate_method_path(self) -> None:
        """方法与路径组合不重复（重复登记会被后注册者覆盖，行为静默漂移）。"""
        pairs = _pairs()

        assert len(pairs) == len(ConcurrentStableSet(pairs))

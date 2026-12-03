"""事务服务路由聚合：前缀、端点登记与唯一性。

聚合走服务级登记表（`mount_service_routers`）：结果是 FastAPI 的 `_IncludedRouter`（一个挂载点 +
内部模块路由），因此路径要「挂载前缀 + 模块内路径」两段拼出来。聚合漏挂 = 端点 404，且不会被
覆盖率发现（模块本身仍被导入），故此处按「前缀 + 方法 + 代表路径」锁定登记面。
"""

# 本文件遍历 FastAPI 的 `_IncludedRouter` 内部结构（框架私有形状），故放开成员与变量类型判定。
# pyright: reportAttributeAccessIssue=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownParameterType=false

from __future__ import annotations

import pytest

from bms_core.api.base import API_PREFIX
from bms_core.core.concurrent import ConcurrentStableList, ConcurrentStableSet
from bms_txn.api.router import api_router
from bms_txn.domains.txn.api import ledger
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3488)

_EXPECTED = (
    ("POST", f"{API_PREFIX}/txn/global"),
    ("POST", f"{API_PREFIX}/txn/global/{{global_txn_id}}/commit"),
    ("DELETE", f"{API_PREFIX}/txn/global/{{global_txn_id}}"),
    ("GET", f"{API_PREFIX}/txn/global/{{global_txn_id}}"),
)


def _pairs() -> ConcurrentStableList[tuple[str, str]]:
    """聚合路由登记的全部（方法, 路径）组合（保持登记序）。

    Returns:
        ConcurrentStableList[tuple[str, str]]: 组合清单。
    """
    pairs: ConcurrentStableList[tuple[str, str]] = ConcurrentStableList()
    for included in api_router.routes:
        prefix = str(included.include_context.prefix)
        for route in included.original_router.routes:
            for method in sorted(getattr(route, "methods", ()) or ()):
                pairs.add((str(method), prefix + str(route.path)))
    return pairs


class TestTxnRouter(ServiceUnitCase):
    """路由聚合的四条端点。"""

    async def test_paths_are_mounted_under_api_prefix(self) -> None:
        """全部业务路径统一挂到 `/api/v1` 下，且不含探针路径。"""
        pairs = _pairs()
        paths = ConcurrentStableList(path for _, path in pairs)

        assert pairs
        assert all(path.startswith(API_PREFIX) for path in paths)
        assert "/healthz" not in paths
        assert "/readyz" not in paths

    async def test_expected_endpoints_registered(self) -> None:
        """开启 / 提交 / 回滚 / 查询四条端点齐全，方法与路径与契约一致。"""
        pairs = _pairs()

        for method, path in _EXPECTED:
            assert (method, path) in pairs

    async def test_method_path_pairs_unique(self) -> None:
        """同一「方法 + 路径」不得重复登记（重复会被后注册者覆盖，行为静默漂移）。"""
        pairs = _pairs()

        assert len(pairs) == len(ConcurrentStableSet(pairs))

    async def test_ledger_router_key_and_scope(self) -> None:
        """账本模块路由 key 唯一、前缀与分组标签固定（服务级登记表按 key 拒重）。"""
        assert ledger.router.key == "txn_global"
        assert ledger.router.prefix == "/txn/global"
        assert list(ledger.router.tags) == ["txn"]

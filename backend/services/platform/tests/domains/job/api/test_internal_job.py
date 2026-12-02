"""作业中心服务内部面路由（Kiwi 3264）：四端点与鉴权依赖。

`internal_job.py` 只有一行装配（`build_job_internal_router(runner_factory=build_runner)`），
但它的产物是**跨服务提交 / 取消 / 重试的唯一入口**——路径、方法与鉴权依赖挂错都会在
别的服务调用时直接 404 / 401，而本服务自己的用例不会走到。故按路由表逐条锁定。
"""

from __future__ import annotations

import pytest
from fastapi.routing import APIRoute

from bms_platform.domains.job.api.internal_job import router
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3264)

_EXPECTED = {
    ("POST", "/jobs/internal"),
    ("GET", "/jobs/internal/{job_id}"),
    ("POST", "/jobs/internal/{job_id}/cancel"),
    ("POST", "/jobs/internal/{job_id}/retry"),
}


class TestInternalJobRouter(PlatformUnitCase):
    """内部路由表。"""

    async def test_router_shape(self) -> None:
        """前缀、标签与鉴权依赖齐全。"""
        assert router.prefix == "/jobs/internal"
        assert router.tags == ["job"]
        assert len(router.dependencies) == 1

    async def test_exposes_four_endpoints(self) -> None:
        """四条端点的方法 + 完整路径与声明一致。"""
        routes = [route for route in router.routes if isinstance(route, APIRoute)]
        actual = {(method, route.path) for route in routes for method in route.methods or ()}

        assert actual == _EXPECTED

    async def test_every_endpoint_requires_auth(self) -> None:
        """每条端点都继承路由级依赖（鉴权链只在路由级声明一处）。"""
        for route in router.routes:
            if not isinstance(route, APIRoute):
                continue

            assert route.dependant.dependencies, route.path

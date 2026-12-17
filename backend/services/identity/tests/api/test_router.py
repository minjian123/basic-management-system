"""路由聚合：模块路由经服务级登记表统一挂到 `/api/v1`，路径与方法不得重复登记。

聚合漏挂一个模块路由的后果是整域端点 404，而端点用例只验自己那条——故本文件按「代表路径逐一
在册 + 前缀统一 + 每个路径都有方法」三条断言兜住聚合本身（以 OpenAPI 视图为准，等价于网关实际
能看到的路径集）。
"""

from __future__ import annotations

from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_identity.api.router import api_router
from tests_support.service_cases import IdentityCase

pytestmark = pytest.mark.kiwi_id(3444)

_REPRESENTATIVE_PATHS = ConcurrentStableList(
    (
        "/api/v1/auth/introspect",
        "/api/v1/auth/login",
        "/api/v1/auth/refresh",
        "/api/v1/auth/logout",
        "/api/v1/auth/change-password",
        "/api/v1/auth/platform-tenant",
        "/api/v1/auth/me",
        "/api/v1/auth/forgot-password",
        "/api/v1/auth/reset-password",
        "/api/v1/sessions",
        "/api/v1/sessions/{session_id}",
        "/api/v1/sessions/{session_id}/kick",
        "/api/v1/identity/internal/sessions/revoke-user",
        "/api/v1/identity/internal/sessions/revoke-tenant",
        "/api/v1/captcha/challenges",
        "/api/v1/captcha/sms",
        "/api/v1/captcha/verify",
        "/api/v1/captcha/scenes/{scene}/policy",
        "/.well-known/jwks.json",
    )
)
"""代表路径（auth / 会话 / 内部 / 验证码 / JWKS 各至少一条；联邦域端点由第 82 批用例兜底）。"""


class TestApiRouter(IdentityCase):
    """聚合路由的结构性质（局部自建 FastAPI 壳读取聚合路由 OpenAPI）。"""

    def _paths(self) -> Any:
        """经基类局部 FastAPI 壳取 OpenAPI 路径表。"""

        from bms_identity.domains.auth.api.wellknown import router as wellknown_router

        return self.openapi_paths(api_router, wellknown_router)

    async def test_all_business_paths_prefixed(self) -> None:
        """业务路径统一带 `/api/v1` 前缀；JWKS 公开端点不带（网关豁免）。"""
        paths = ConcurrentStableList(self._paths())

        business = ConcurrentStableList(path for path in paths if path.startswith("/api/"))
        assert business
        for path in business:
            assert path.startswith("/api/v1/"), path
        assert "/.well-known/jwks.json" in paths

    async def test_representative_paths_registered(self) -> None:
        """auth / 会话 / 内部 / 验证码 / JWKS 的代表路径均在册。"""
        paths = self._paths()

        for path in _REPRESENTATIVE_PATHS:
            assert path in paths, path

    async def test_every_path_has_method(self) -> None:
        """每个路径至少登记一个 HTTP 方法（空方法集等于挂了个 405 死路径）。"""
        for path, operations in self._paths().items():
            methods = [method for method in operations if method in ("get", "post", "put", "patch", "delete")]
            assert methods, path

    async def test_module_routers_all_mounted(self) -> None:
        """十个模块路由都挂上了（路径总数不少于 25 条；漏挂会让某个模块整片 404）。"""
        paths = self._paths()

        assert len(paths) >= 25
        assert len(api_router.routes) > 0

    async def test_router_keys_unique(self) -> None:
        """十个模块路由的 `key` 互不相同（服务级登记表按 key 查重）。"""
        from bms_identity.domains.auth.api import auth as auth_api
        from bms_identity.domains.auth.api import captcha as captcha_api
        from bms_identity.domains.auth.api import internal_sessions as internal_api
        from bms_identity.domains.auth.api import password_reset as reset_api
        from bms_identity.domains.auth.api import session as session_api
        from bms_identity.domains.identity_federation.api import clients as clients_api
        from bms_identity.domains.identity_federation.api import identity_providers as idp_api
        from bms_identity.domains.identity_federation.api import oidc as oidc_api
        from bms_identity.domains.identity_federation.api import sso as sso_api
        from bms_identity.domains.identity_federation.api import users as users_api

        keys = ConcurrentStableList(
            router.key
            for router in (
                auth_api.router,
                reset_api.router,
                session_api.router,
                internal_api.router,
                captcha_api.router,
                sso_api.router,
                idp_api.router,
                users_api.router,
                oidc_api.router,
                clients_api.router,
            )
        )

        assert len(set(keys)) == len(keys) == 10

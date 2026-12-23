"""边缘身份头契约常量与剥除清单（Kiwi 2872）。

为什么钉住：这份常量是**网关与后端两端口径的唯一来源**——网关按它注入、后端按它信任、两边都按它剥除
客户端伪造头。任何一侧把某个头漏进剥除清单，客户端就能自带 `X-User-Id` 冒充任意用户；把网关标记头
放进「信任清单」而漏了剥除，等于给伪造留了正门。
"""

from __future__ import annotations

import pytest

from bms_core.edge.headers import (
    DEFAULT_EDGE_EXEMPT_PATHS,
    GATEWAY_IDENTITY_HEADER,
    GATEWAY_IDENTITY_VALUE,
    IDENTITY_HEADERS,
    SERVICE_IDENTITY_HEADER,
    SESSION_ID_HEADER,
    STRIPPED_HEADERS,
    TENANT_ID_HEADER,
    USER_ID_HEADER,
    USER_SCOPES_HEADER,
    USER_SUBJECT_HEADER,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2872)


class TestHeaderConstants(UnitCase):
    """头名常量：与网关配置同字面量。"""

    def test_header_names(self) -> None:
        """六个身份头与一个网关标记头的字面量。"""
        assert GATEWAY_IDENTITY_HEADER == "X-Gateway-Identity"
        assert GATEWAY_IDENTITY_VALUE == "bms-edge"
        assert USER_ID_HEADER == "X-User-Id"
        assert USER_SUBJECT_HEADER == "X-User-Subject"
        assert TENANT_ID_HEADER == "X-Tenant-Id"
        assert USER_SCOPES_HEADER == "X-User-Scopes"
        assert SERVICE_IDENTITY_HEADER == "X-Service-Identity"
        assert SESSION_ID_HEADER == "X-Session-Id"


class TestHeaderSets(UnitCase):
    """头集合关系：剥除清单必须覆盖全部身份头 + 标记头。"""

    def test_identity_headers(self) -> None:
        """身份头清单六项，顺序稳定（配置生成逐条使用）。"""
        assert list(IDENTITY_HEADERS) == [
            USER_ID_HEADER,
            USER_SUBJECT_HEADER,
            TENANT_ID_HEADER,
            USER_SCOPES_HEADER,
            SERVICE_IDENTITY_HEADER,
            SESSION_ID_HEADER,
        ]

    def test_stripped_headers_cover_identity_and_marker(self) -> None:
        """剥除清单 = 标记头 + 全部身份头（客户端伪造一律丢弃）。"""
        assert list(STRIPPED_HEADERS) == [GATEWAY_IDENTITY_HEADER, *IDENTITY_HEADERS]

    def test_identity_headers_are_all_stripped(self) -> None:
        """每个身份头都在剥除清单里（漏一个即伪造入口）。"""
        missing = [header for header in IDENTITY_HEADERS if header not in STRIPPED_HEADERS]

        assert not missing

    def test_exempt_paths(self) -> None:
        """边缘旁路豁免路径：探针 / 指标 / 文档可达，业务路径不豁免。"""
        assert list(DEFAULT_EDGE_EXEMPT_PATHS) == [
            "/",
            "/docs",
            "/redoc",
            "/openapi.json",
            "/healthz",
            "/readyz",
            "/metrics",
            "/api/open/token",
        ]
        assert "/api/v1/users" not in DEFAULT_EDGE_EXEMPT_PATHS

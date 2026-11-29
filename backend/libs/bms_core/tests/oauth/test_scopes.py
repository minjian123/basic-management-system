"""开放接口 scope 登记（Kiwi 2794）：平台基础 / OIDC 标准 / 产品自动派生 / 登记集合校验。

为什么钉住：这是「第三方应用能访问什么」的**单一来源**。产品 scope 不自动派生，每个新产品都要手写登记、
漏一个就接入不了；写接口 scope 不区分 `write`，只读凭证就能调写接口；`validate_scopes` 不返回未登记明细，
`sys_client` 注册就会静默接受「声称拥有未登记 scope」的客户端。
"""

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.oauth.scopes import (
    OIDC_SCOPES,
    OPEN_SCOPES,
    PLATFORM_OPEN_SCOPES,
    SCOPE_ACTION_READ,
    SCOPE_ACTION_WRITE,
    SCOPE_SEPARATOR,
    known_scopes,
    open_scopes,
    product_scopes,
    validate_scopes,
)
from bms_core.services.module_registry import PRODUCT_CATALOG, ProductRecord
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2794)


def _products(*keys: str) -> ConcurrentStableList[ProductRecord]:
    """按产品键拼产品档案清单（显式入参，不读运行期合并视图）。"""
    return ConcurrentStableList(ProductRecord(product_key=key, name=key) for key in keys)


class TestStaticRegistry(UnitCase):
    """静态登记：平台基础 scope 与 OIDC 标准 scope。"""

    def test_separator_and_actions(self) -> None:
        """scope 形如 `{域}:{动作}`，动作只有读 / 写两种。"""
        assert SCOPE_SEPARATOR == ":"
        assert (SCOPE_ACTION_READ, SCOPE_ACTION_WRITE) == ("read", "write")

    def test_platform_scopes_mark_write(self) -> None:
        """平台基础两项：`open:read` 非写、`open:write` 标记为写（写接口需显式授予）。"""
        scopes = {record.scope: record for record in PLATFORM_OPEN_SCOPES}

        assert list(scopes) == ["open:read", "open:write"]
        assert scopes["open:read"].write is False
        assert scopes["open:write"].write is True
        assert all(record.description for record in PLATFORM_OPEN_SCOPES)

    def test_oidc_scopes_cover_standard_three(self) -> None:
        """OIDC 标准 scope 三项（BMS 兼作 IdP 的授权码客户端必备）。"""
        assert [record.scope for record in OIDC_SCOPES] == ["openid", "profile", "email"]
        assert all(record.write is False for record in OIDC_SCOPES)

    def test_static_baseline_order_is_platform_then_oidc_then_product(self) -> None:
        """静态基线按「平台基础 → OIDC → 内建产品」插入序拼装（前端按序展示）。"""
        scopes = [record.scope for record in OPEN_SCOPES]

        assert scopes[:5] == ["open:read", "open:write", "openid", "profile", "email"]
        for record in PRODUCT_CATALOG:
            assert f"{record.product_key}{SCOPE_SEPARATOR}{SCOPE_ACTION_READ}" in scopes
            assert f"{record.product_key}{SCOPE_SEPARATOR}{SCOPE_ACTION_WRITE}" in scopes
        assert len(scopes) == 5 + 2 * len(PRODUCT_CATALOG)


class TestProductScopes(UnitCase):
    """产品 scope 派生：只读在前、写入标记、说明带产品键。"""

    def test_product_scopes_are_derived_from_key(self) -> None:
        """按产品键派生出只读 + 写入两项（顺序固定，写入带标记）。"""
        scopes = product_scopes("biz")

        assert [record.scope for record in scopes] == ["biz:read", "biz:write"]
        assert (scopes[0].write, scopes[1].write) == (False, True)
        assert all("biz" in record.description for record in scopes)

    def test_open_scopes_accepts_explicit_products(self) -> None:
        """显式给产品清单时结果确定（不依赖运行期装载状态）。"""
        scopes = [record.scope for record in open_scopes(_products("biz", "cw"))]

        assert scopes == [
            "open:read",
            "open:write",
            "openid",
            "profile",
            "email",
            "biz:read",
            "biz:write",
            "cw:read",
            "cw:write",
        ]

    def test_open_scopes_defaults_to_live_view(self) -> None:
        """缺省取运行期合并视图（至少包含内建产品，不因装载而丢 scope）。"""
        scopes = [record.scope for record in open_scopes()]

        for record in PRODUCT_CATALOG:
            assert f"{record.product_key}{SCOPE_SEPARATOR}{SCOPE_ACTION_READ}" in scopes


class TestValidation(UnitCase):
    """登记集合校验：未登记 scope 明细逐条回。"""

    def test_known_scopes_contains_registered(self) -> None:
        """登记集合含平台基础、OIDC 标准与产品 scope。"""
        known = known_scopes(_products("biz"))

        assert {"open:read", "open:write", "openid", "biz:read", "biz:write"} <= set(cast("Any", known))

    def test_validate_passes_for_registered_scopes(self) -> None:
        """全部已登记时返回空明细（通过）。"""
        unknown = validate_scopes(ConcurrentStableList(["open:read", "biz:write"]), _products("biz"))

        assert list(unknown) == []

    def test_validate_returns_unknown_in_input_order(self) -> None:
        """未登记 scope 按输入序回明细（调用方据此回显给管理面）。"""
        unknown = validate_scopes(
            ConcurrentStableList(["open:read", "biz:delete", "ghost:read"]),
            _products("biz"),
        )

        assert list(unknown) == ["biz:delete", "ghost:read"]

    def test_product_scope_of_unregistered_product_is_rejected(self) -> None:
        """未装载产品的 scope 不认（防「产品先接入、登记后补」的空窗期越权）。"""
        unknown = validate_scopes(ConcurrentStableList(["cw:read"]), _products("biz"))

        assert list(unknown) == ["cw:read"]

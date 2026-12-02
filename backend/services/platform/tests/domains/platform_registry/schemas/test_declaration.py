"""产品声明注册契约（Kiwi 3331）：三项必填与 extra 拒收。

口径：
- 上报请求只承载「产品键 / 服务键 / 清单文本」三件，清单结构由同一解析器判定（契约层不做
  段校验，避免与解析器各改各的）；
- 契约模型 `extra="forbid"`，未声明字段即拒。
"""

# pyright: reportCallIssue=false
# 理由：契约用例刻意缺字段 / 传未声明字段，静态类型拒绝这些形态，而它们正是运行期校验要拦的边界。

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_platform.domains.platform_registry.schemas.declaration import DeclarationSubmitRequest
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3331)


class TestDeclarationSubmitRequest(PlatformUnitCase):
    """全量上报请求。"""

    def test_accepts_three_fields(self) -> None:
        """三件齐备即可构造（文本按契约基座归一：首尾空白剥离）。"""
        request = DeclarationSubmitRequest(
            product_key="demo",
            service_key="demo",
            manifest_toml='product_key = "demo"\n',
        )

        assert request.product_key == "demo"
        assert request.service_key == "demo"
        assert request.manifest_toml == 'product_key = "demo"', "首尾空白由契约基座剥离"

    def test_requires_all_fields(self) -> None:
        """任一必填缺失即拒。"""
        with pytest.raises(ValidationError):
            DeclarationSubmitRequest(service_key="demo", manifest_toml="")
        with pytest.raises(ValidationError):
            DeclarationSubmitRequest(product_key="demo", manifest_toml="")
        with pytest.raises(ValidationError):
            DeclarationSubmitRequest(product_key="demo", service_key="demo")

    def test_extra_forbidden(self) -> None:
        """未声明字段拒收（请求面固定）。"""
        with pytest.raises(ValidationError):
            DeclarationSubmitRequest(
                product_key="demo",
                service_key="demo",
                manifest_toml="",
                declarations={},
            )

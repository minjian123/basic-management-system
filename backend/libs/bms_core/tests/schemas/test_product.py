"""产品档案响应契约（Kiwi 2711）：产品键、名称、前端包来源与状态。

为什么钉住：产品档案是「产品自持、装载注册」口径下的对外只读面——平台按这份契约回答
「有哪些产品、前端从哪个包加载」。字段集刻意与 `sys_product` 一一对应且**不含密钥 / 敏感项**；
`frontend_package_source` 可空（纯后端产品没有前端包），不能因为为空就被过滤掉，
否则宿主会把这个产品的页面当成「不存在」。
"""

# pyright: reportArgumentType=false

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_core.schemas.product import ProductResponse
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2711)


class TestProduct(UnitCase):
    """产品档案字段与空值口径。"""

    async def test_frontend_source_may_be_empty(self) -> None:
        """纯后端产品的前端包来源为空（仍要出现在清单里）。"""
        product = ProductResponse(product_key="mdm", name="主数据", frontend_package_source=None, status="enabled")

        assert product.frontend_package_source is None
        assert product.status == "enabled"

    async def test_required_identity_fields(self) -> None:
        """产品键与名称必填（缺键的产品无法被装载索引）。"""
        with pytest.raises(ValidationError):
            ProductResponse.model_validate({"name": "主数据", "frontend_package_source": None, "status": "enabled"})

    async def test_no_sensitive_fields_in_contract(self) -> None:
        """契约不含密钥 / 敏感项（对外只读面不得带出部署细节）。"""
        properties = ProductResponse.model_json_schema()["properties"]

        assert set(properties) == {"product_key", "name", "frontend_package_source", "status"}

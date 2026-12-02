"""系统参数契约（Kiwi 3221）：条目派生字段、新增与修改请求边界。

契约用例只校验模型口径（不涉库）。对外统一暴露 `config_key`（DB 列名是 `code`），并附三个派生字段
（`group` / `source` / `is_sensitive`）；`source` 由 `is_overridden` 反推，`version` 是乐观锁版本。
"""

# pyright: reportArgumentType=false
# 理由：分页响应契约的 `list` 字段声明为插入序集合类，用例按 pydantic 默认接受的内置 list 构造（落库侧由契约
# 集合注解规整），两者运行期等价。

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableFrozenDict
from bms_platform.domains.platform_config.schemas.config import (
    ConfigCreateRequest,
    ConfigItem,
    ConfigPage,
    ConfigUpdateRequest,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3221)


_ITEM_BASE: ConcurrentStableFrozenDict[str, object] = ConcurrentStableFrozenDict(
    {
        "id": 1,
        "config_key": "password.max_age_days",
        "name": "密码有效期",
        "value": "90",
        "status": "enabled",
        "group": "password",
        "source": "platform",
        "is_sensitive": True,
        "version": 1,
    }
)
"""条目必备字段（构造合法条目用）。"""


def _item(**overrides: object) -> ConfigItem:
    """构造一个合法条目（缺省覆盖常用字段）。"""
    return ConfigItem.model_validate({**_ITEM_BASE, **overrides})


class TestConfigItem(PlatformUnitCase):
    """条目字段与默认值。"""

    async def test_defaults(self) -> None:
        """备注 / 时间戳 / 软删时间可缺省。"""
        item = _item()

        assert item.remark is None
        assert item.updated_at is None
        assert item.deleted_at is None

    async def test_accepts_timestamps(self) -> None:
        """回收站视图会带软删时间（可空时间字段）。"""
        deleted_at = datetime(2026, 1, 1, tzinfo=UTC)
        item = _item(deleted_at=deleted_at)

        assert item.deleted_at == deleted_at

    async def test_requires_core_fields(self) -> None:
        """键 / 值 / 状态 / 版本必填。"""
        for missing in ("config_key", "value", "status", "version"):
            payload = {key: value for key, value in _ITEM_BASE.items() if key != missing}
            with pytest.raises(ValidationError):
                ConfigItem.model_validate(payload)

    async def test_page_shape(self) -> None:
        """分页响应含 `list` / `total` / `page` / `size`。"""
        page = ConfigPage(list=[_item()], total=1, page=1, size=10)

        assert [item.config_key for item in page.list] == ["password.max_age_days"]
        assert page.total == 1


class TestConfigRequests(PlatformUnitCase):
    """新增与修改请求的边界。"""

    async def test_create_defaults(self) -> None:
        """状态缺省启用、名称缺省可空（服务侧回落键）。"""
        request = ConfigCreateRequest(config_key="a.b", value="v")

        assert request.status == "enabled"
        assert request.name is None
        assert request.remark is None

    async def test_create_key_and_value_bounded(self) -> None:
        """键最长 128、值最长 20000。"""
        assert ConfigCreateRequest(config_key="a" * 128, value="v").config_key == "a" * 128
        with pytest.raises(ValidationError):
            ConfigCreateRequest(config_key="a" * 129, value="v")
        with pytest.raises(ValidationError):
            ConfigCreateRequest(config_key="a.b", value="v" * 20001)

    async def test_create_does_not_validate_key_shape(self) -> None:
        """键形态由服务层判（契约只限长度）：非法键在端点层转 40503，而不是 10001。"""
        request = ConfigCreateRequest(config_key="Bad-Key", value="v")

        assert request.config_key == "Bad-Key"

    async def test_update_requires_version(self) -> None:
        """修改必须回传乐观锁版本。"""
        assert ConfigUpdateRequest(version=3).value is None
        with pytest.raises(ValidationError):
            ConfigUpdateRequest.model_validate({})
        with pytest.raises(ValidationError):
            ConfigUpdateRequest(version=0)

    async def test_update_all_fields_optional(self) -> None:
        """值 / 名称 / 备注 / 状态都可缺省（只改提供了的字段）。"""
        request = ConfigUpdateRequest(version=2, remark="备注")

        assert request.remark == "备注"
        assert request.value is None
        assert request.status is None

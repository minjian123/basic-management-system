"""选项集清单记录与运行时适配（Kiwi 2779）：TOML 声明 → 只读提供者。

为什么钉住：静态值域的唯一来源是各仓 `deploy/registry/<仓>.toml` 的 `[[option_sets]]`；这层把声明
翻成提供者，`contract_name` / `extensible` 决定契约导出的形状（闭集 vs 可增长），错一位就是
前端类型口径变化。运行期只读：加值只改配置，不提供写入口。
"""
# pyright: reportArgumentType=false, reportAssignmentType=false, reportCallIssue=false, reportUnknownArgumentType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenList
from bms_core.optionset.base import OptionItem
from bms_core.optionset.manifest import ManifestOptionSet, OptionSetRecord
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2779)


def _record(*, extensible: bool = False, contract_name: str | None = None) -> OptionSetRecord:
    """构造清单声明。

    Args:
        extensible: 是否可增长。
        contract_name: 契约组件名。

    Returns:
        OptionSetRecord: 清单记录。
    """
    return OptionSetRecord(
        option_set_key="bms.tenant.status",
        name="租户状态",
        contract_name=contract_name,
        extensible=extensible,
        items=ConcurrentStableFrozenList(
            (OptionItem(value="active", label="启用"), OptionItem(value="suspended", label="停用"))
        ),
    )


class TestRecord(UnitCase):
    """清单记录值对象。"""

    async def test_defaults(self) -> None:
        """缺省无契约组件名、闭集、空条目。"""
        record = OptionSetRecord(option_set_key="bms.tenant.status", name="租户状态")

        assert (record.contract_name, record.extensible) == (None, False)
        assert list(record.items) == []


class TestManifestOptionSet(UnitCase):
    """清单声明的提供者行为。"""

    async def test_exposes_identity_and_metadata(self) -> None:
        """标识 / 名称 / 契约名 / 可增长标记按声明透出。"""
        option_set = ManifestOptionSet(_record(extensible=True, contract_name="TenantStatusEnum"))

        assert (option_set.key, option_set.name) == ("bms.tenant.status", "租户状态")
        assert (option_set.contract_name, option_set.extensible) == ("TenantStatusEnum", True)
        assert "清单声明" in option_set.describe()
        assert option_set.namespace == "bms"

    async def test_items_get_and_validate(self) -> None:
        """条目按声明顺序；按值取条目；值域校验给出原因。"""
        option_set = ManifestOptionSet(_record())

        assert [item.value for item in option_set.items()] == ["active", "suspended"]
        assert option_set.get("active") is not None
        assert option_set.get("nope") is None
        assert list(option_set.validate_value("active")) == []
        assert list(option_set.validate_value("nope")) == ["取值不在选项集 bms.tenant.status 内：'nope'"]

    async def test_info_snapshot(self) -> None:
        """解析快照带标识 / 名称 / 命名空间与版本 1。"""
        info = ManifestOptionSet(_record()).info()

        assert (info.option_set_key, info.name, info.namespace, info.version) == (
            "bms.tenant.status",
            "租户状态",
            "bms",
            1,
        )

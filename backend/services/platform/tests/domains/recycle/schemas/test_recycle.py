"""回收站接口契约（Kiwi 3286）：十个模型的字段口径。

三条口径必须锁住：计数非负（前端按 0 画空态）、雪花主键字符串进出、恢复请求的表名长度边界
（超 64 位直接 10001，不进业务层）。
"""

# pyright: reportArgumentType=false
# 理由：契约用例按「字符串进」的真实口径传雪花主键（模型内转 int）。

from __future__ import annotations

from datetime import datetime

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_platform.domains.recycle.schemas.recycle import (
    RecycleCleanupItem,
    RecycleCleanupPage,
    RecycleDetailResponse,
    RecycleItem,
    RecycleItemPage,
    RecycleModuleItem,
    RecycleModulesResponse,
    RecycleRestoreRequest,
    RecycleRestoreResult,
    RecycleTableItem,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3286)

_NOW = datetime(2026, 1, 1)


class TestModuleModels(PlatformUnitCase):
    """模块与表计数。"""

    async def test_table_and_module_counts(self) -> None:
        """计数非负、表清单保序、模块汇总等于各表之和（由调用方保证，契约只锁形状）。"""
        table = RecycleTableItem(table="sys_role", label="角色", deleted_count=2)
        module = RecycleModuleItem(
            module_key="role",
            module_label="角色与授权",
            deleted_count=2,
            tables=ConcurrentStableList((table,)),
        )
        response = RecycleModulesResponse(items=ConcurrentStableList((module,)))

        assert response.items[0].tables[0].table == "sys_role"
        with pytest.raises(ValidationError):
            RecycleTableItem(table="sys_role", label="角色", deleted_count=-1)


class TestItemModels(PlatformUnitCase):
    """软删除列表 / 详情。"""

    async def test_item_snowflake_id(self) -> None:
        """主键字符串进整型；删除人可空。"""
        item = RecycleItem.model_validate(
            {"table": "sys_role", "id": "9000000000000000001", "title": "角色", "deleted_at": _NOW}
        )
        page = RecycleItemPage(list=ConcurrentStableList((item,)), total=1, page=1, size=20)

        assert item.id == 9_000_000_000_000_000_001
        assert item.deleted_by is None
        assert page.list[0].title == "角色"

    async def test_detail_fields(self) -> None:
        """详情必带展示列映射与三个时间。"""
        detail = RecycleDetailResponse(
            table="sys_role",
            id=7,
            title="角色",
            deleted_at=_NOW,
            created_at=_NOW,
            updated_at=_NOW,
            fields=ConcurrentStableDict({"角色名": "甲"}),
        )

        assert detail.fields["角色名"] == "甲"
        assert detail.created_at == _NOW


class TestRestoreModels(PlatformUnitCase):
    """恢复请求与结果。"""

    async def test_request_bounds(self) -> None:
        """表名 1~64 位、主键字符串化。"""
        request = RecycleRestoreRequest.model_validate({"table": "sys_role", "id": "5"})

        assert request.id == 5
        with pytest.raises(ValidationError):
            RecycleRestoreRequest(table="", id="5")
        with pytest.raises(ValidationError):
            RecycleRestoreRequest(table="x" * 65, id="5")

    async def test_result_cascaded(self) -> None:
        """恢复结果带级联计数映射。"""
        result = RecycleRestoreResult(
            table="sys_icon",
            id=6,
            title="图标",
            restored=True,
            cascaded=ConcurrentStableDict({"sys_icon_i18n": 2}),
        )

        assert result.restored is True
        assert result.cascaded["sys_icon_i18n"] == 2


class TestCleanupModels(PlatformUnitCase):
    """清理批次。"""

    async def test_cleanup_item(self) -> None:
        """批次行从 ORM 取值、耗时与失败摘要可空。"""
        row = RecycleCleanupItem.model_validate(
            {
                "id": "9000000000000000002",
                "batch_key": "recycle:20260101000000:abcd",
                "table_name": "sys_role",
                "status": "success",
                "retention_days": 30,
                "cutoff_at": _NOW,
                "deleted_count": 3,
                "started_at": _NOW,
            }
        )
        page = RecycleCleanupPage(list=ConcurrentStableList((row,)), total=1, page=1, size=10)

        assert row.deleted_count == 3
        assert row.cost_time is None
        assert row.error_msg is None
        assert page.total == 1

    async def test_cleanup_rejects_negative_count(self) -> None:
        """删除条数非负。"""
        with pytest.raises(ValidationError):
            RecycleCleanupItem.model_validate(
                {
                    "id": "1",
                    "batch_key": "b",
                    "table_name": "t",
                    "status": "success",
                    "retention_days": 30,
                    "cutoff_at": _NOW,
                    "deleted_count": -1,
                    "started_at": _NOW,
                }
            )

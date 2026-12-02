"""导入报告助手（Kiwi 3281）：错误项映射、结果解析、token 键与文件名。

四个纯函数都在错误明细链路上：`parse_job_result` 解析失败必须回落空映射（否则状态端点整条 500），
`report_key` 必须带租户段（跨租户拿到同一 token 也取不到别人的明细）。
"""

from __future__ import annotations

import pytest

from bms_core.cache.memory import MemoryCacheRegion
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.models.job import SysJobError
from bms_platform.domains.import_export.services.report import (
    build_error_items,
    parse_job_result,
    report_filename,
    report_key,
    token_payload,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3281)


def _error(row_no: int | None, column: str | None, message: str) -> SysJobError:
    """构造一条未落库的错误明细。"""
    return SysJobError(job_id=1, row_no=row_no, column_key=column, message=message)


class TestBuildErrorItems(PlatformUnitCase):
    """错误项映射。"""

    async def test_maps_and_keeps_order(self) -> None:
        """行号空值按 0、字段键原样、保持输入序。"""
        items = build_error_items(ConcurrentStableList((_error(3, "account", "甲"), _error(None, None, "乙"))))

        assert [item.row for item in items] == [3, 0]
        assert items[0].column == "account"
        assert items[1].column is None
        assert items[1].message == "乙"

    async def test_empty_input(self) -> None:
        """空输入返回空集合。"""
        assert list(build_error_items(ConcurrentStableList())) == []


class TestParseJobResult(PlatformUnitCase):
    """作业结果解析。"""

    async def test_four_states(self) -> None:
        """空串 / 非法 JSON / 非对象都回落空映射，正常对象原样解析。"""
        assert dict(parse_job_result(None)) == {}
        assert dict(parse_job_result("")) == {}
        assert dict(parse_job_result("{bad")) == {}
        assert dict(parse_job_result("[1, 2]")) == {}
        assert dict(parse_job_result('{"total": 3, "committed": true}')) == {
            "total": 3,
            "committed": True,
        }


class TestReportKeys(PlatformUnitCase):
    """token 键与文件名。"""

    async def test_report_key_carries_tenant(self) -> None:
        """缓存键带租户段与 token。"""
        cache = MemoryCacheRegion()

        with_tenant = report_key(cache, "1001", "tok")
        without_tenant = report_key(cache, None, "tok")

        assert "tok" in with_tenant
        assert "1001" in with_tenant
        assert with_tenant != without_tenant

    async def test_token_payload(self) -> None:
        """token → 作业映射字段。"""
        payload = token_payload(7, "users")

        assert dict(payload) == {"job_id": 7, "biz": "users"}
        assert isinstance(payload, ConcurrentStableDict)

    async def test_report_filename(self) -> None:
        """文件名带业务名与 xlsx 后缀。"""
        name = report_filename("用户")

        assert name.startswith("用户-导入错误明细-")
        assert name.endswith(".xlsx")

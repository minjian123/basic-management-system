"""归档接口契约（Kiwi 3247）：十四项模型、雪花两态、边界与载荷集合形态。

契约用例只校验模型口径（不涉库）。三条值得记住：
- **雪花主键**：入参接受字符串、模型内是整型、JSON 导出又是字符串；
- **载荷**：`ArchiveDataItem.payload` 是插入序并发映射（`ConcurrentStableDict`），不是裸 `dict`；
- **口径差值**：`ArchivePolicyUpdateRequest` 全字段可空但 `version` 必填（乐观锁），
  而 `ArchivePolicyCreateRequest` 的 `batch_size` 缺省 `None`（由 `[archive].batch_size_default` 补齐）。
"""

# pyright: reportArgumentType=false
# 理由：契约用例刻意用「字面量映射 / 字符串化雪花主键 / 非法取值 / 越界长度」构造入参——静态类型拒绝
# 这些形态，而它们正是运行期校验要拦的边界（口径同第 71 批契约用例）。

from __future__ import annotations

from datetime import datetime

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_platform.domains.archive.schemas.archive import (
    ArchiveDataDestroyRequest,
    ArchiveDataItem,
    ArchiveDataPage,
    ArchiveDataQuery,
    ArchiveDeleteResult,
    ArchiveLogDestroyRequest,
    ArchiveLogItem,
    ArchiveLogPage,
    ArchivePolicyCreateRequest,
    ArchivePolicyItem,
    ArchivePolicyPage,
    ArchivePolicyUpdateRequest,
    ArchiveTriggerResult,
    PresignedDownload,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3247)

_NOW = datetime(2026, 12, 2, 3, 4, 5)

_POLICY_ITEM = {
    "id": 1,
    "table_name": "sys_release_manifest_domain",
    "time_field": "created_at",
    "threshold_days": 90,
    "retention_days": 180,
    "target": "archive_db",
    "batch_size": 1000,
    "status": "enabled",
    "require_chain": False,
    "version": 1,
}

_LOG_ITEM = {
    "id": 2,
    "table_name": "sys_release_manifest_domain",
    "target": "archive_db",
    "archived_count": 3,
    "status": "success",
    "started_at": _NOW,
}

_DATA_ITEM = {
    "id": 3,
    "source_table": "sys_release_manifest_domain",
    "source_id": "1800000000000000001",
    "policy_id": 1,
    "batch_id": 2,
    "archived_at": _NOW,
    "payload": {"name": "旧数据"},
}


class TestPolicyContracts(PlatformUnitCase):
    """策略条目与增改请求。"""

    async def test_item_defaults_and_required(self) -> None:
        """备注可缺省；其余字段必填。"""
        item = ArchivePolicyItem.model_validate(_POLICY_ITEM)

        assert item.remark is None
        required = ("id", "table_name", "time_field", "threshold_days", "target", "batch_size", "status", "version")
        for missing in required:
            payload = {key: value for key, value in _POLICY_ITEM.items() if key != missing}
            with pytest.raises(ValidationError):
                ArchivePolicyItem.model_validate(payload)

    async def test_create_defaults(self) -> None:
        """新增缺省：阈值 90 / 保留 180 / 目标 archive_db / 启用 / 不强校验链 / 批次由配置补齐。"""
        request = ArchivePolicyCreateRequest(table_name="sys_audit_shard", time_field="occurred_at")

        assert request.threshold_days == 90
        assert request.retention_days == 180
        assert request.target == "archive_db"
        assert request.status == "enabled"
        assert request.require_chain is False
        assert request.batch_size is None

    async def test_create_bounds(self) -> None:
        """表名与时间字段 1~64；阈值 / 保留天数不得为负；批次 ≥ 1；备注 ≤ 256。"""
        with pytest.raises(ValidationError):
            ArchivePolicyCreateRequest(table_name="", time_field="created_at")
        with pytest.raises(ValidationError):
            ArchivePolicyCreateRequest(table_name="t", time_field="x" * 65)
        with pytest.raises(ValidationError):
            ArchivePolicyCreateRequest(table_name="t", time_field="created_at", threshold_days=-1)
        with pytest.raises(ValidationError):
            ArchivePolicyCreateRequest(table_name="t", time_field="created_at", batch_size=0)
        with pytest.raises(ValidationError):
            ArchivePolicyCreateRequest(table_name="t", time_field="created_at", remark="r" * 257)

    async def test_update_requires_version(self) -> None:
        """修改请求全字段可空，版本必填且 ≥ 1。"""
        update = ArchivePolicyUpdateRequest(version=3)

        assert update.time_field is None
        assert update.require_chain is None
        with pytest.raises(ValidationError):
            ArchivePolicyUpdateRequest.model_validate({})
        with pytest.raises(ValidationError):
            ArchivePolicyUpdateRequest(version=0)

    async def test_policy_page_shape(self) -> None:
        """分页响应四字段。"""
        page = ArchivePolicyPage(
            list=ConcurrentStableList([ArchivePolicyItem.model_validate(_POLICY_ITEM)]),
            total=1,
            page=1,
            size=20,
        )

        assert page.total == 1
        assert page.list[0].table_name == "sys_release_manifest_domain"


class TestLogContracts(PlatformUnitCase):
    """执行记录条目。"""

    async def test_item_defaults_and_snowflake_export(self) -> None:
        """可空字段缺省为空；主键 JSON 导出为字符串。"""
        item = ArchiveLogItem.model_validate({**_LOG_ITEM, "id": "1800000000000000002", "policy_id": "9"})

        assert item.id == 1800000000000000002
        assert item.policy_id == 9
        assert item.finished_at is None
        assert item.file_key is None
        assert item.retention_until is None
        assert item.dispose_type is None
        dumped = item.model_dump(mode="json")
        assert dumped["id"] == "1800000000000000002"
        assert dumped["policy_id"] == "9"

    async def test_item_requires_started_at_and_status(self) -> None:
        """源表 / 目标 / 条数 / 状态 / 开始时间必填。"""
        for missing in ("table_name", "target", "archived_count", "status", "started_at"):
            payload = {key: value for key, value in _LOG_ITEM.items() if key != missing}
            with pytest.raises(ValidationError):
                ArchiveLogItem.model_validate(payload)

    async def test_log_page_shape(self) -> None:
        """分页响应同构。"""
        page = ArchiveLogPage(
            list=ConcurrentStableList([ArchiveLogItem.model_validate(_LOG_ITEM)]),
            total=1,
            page=2,
            size=10,
        )

        assert page.page == 2
        assert page.list[0].status == "success"


class TestDataContracts(PlatformUnitCase):
    """归档数据查询与条目。"""

    async def test_query_all_optional_and_bounds(self) -> None:
        """筛选条件全可空；月份必须 6 位。"""
        query = ArchiveDataQuery()

        assert query.source_table is None
        assert query.source_month is None
        with pytest.raises(ValidationError):
            ArchiveDataQuery(source_month="2026")
        with pytest.raises(ValidationError):
            ArchiveDataQuery(source_table="t" * 65)

    async def test_item_payload_is_stable_mapping(self) -> None:
        """载荷是插入序并发映射（不是裸 dict）；缺省字段可空。"""
        item = ArchiveDataItem.model_validate(_DATA_ITEM)

        assert isinstance(item.payload, ConcurrentStableDict)
        assert dict(item.payload) == {"name": "旧数据"}
        assert item.tenant_id is None
        assert item.source_month is None

    async def test_item_requires_core_fields(self) -> None:
        """源表 / 源主键 / 策略 / 批次 / 归档时刻 / 载荷必填。"""
        for missing in ("source_table", "source_id", "policy_id", "batch_id", "archived_at", "payload"):
            payload = {key: value for key, value in _DATA_ITEM.items() if key != missing}
            with pytest.raises(ValidationError):
                ArchiveDataItem.model_validate(payload)

    async def test_data_page_shape(self) -> None:
        """分页响应四字段。"""
        page = ArchiveDataPage(
            list=ConcurrentStableList([ArchiveDataItem.model_validate(_DATA_ITEM)]),
            total=1,
            page=1,
            size=5,
        )

        assert page.size == 5
        assert str(page.list[0].source_id) == "1800000000000000001"


class TestActionContracts(PlatformUnitCase):
    """触发 / 删除 / 销毁 / 下载四类动作契约。"""

    async def test_trigger_and_delete_results(self) -> None:
        """触发结果带作业与策略主键；删除结果带是否已删。"""
        trigger = ArchiveTriggerResult(job_id=7, policy_id=1)
        deleted = ArchiveDeleteResult(id=1, deleted=True)

        assert trigger.model_dump(mode="json")["job_id"] == "7"
        assert deleted.deleted is True

    async def test_destroy_requests_require_confirm_false_by_default(self) -> None:
        """二次确认缺省 false（端点按 93006 拒绝）。"""
        log_request = ArchiveLogDestroyRequest()
        data_request = ArchiveDataDestroyRequest(source_table="sys_release_manifest_domain", source_id="1")

        assert log_request.confirm is False
        assert data_request.confirm is False
        with pytest.raises(ValidationError):
            ArchiveDataDestroyRequest(source_table="", source_id="1")

    async def test_presigned_download_shape(self) -> None:
        """预签名下载四字段。"""
        presigned = PresignedDownload(url="file:///tmp/x", expires_in=300, method="GET", file_key="archive/1")

        assert presigned.expires_in == 300
        assert presigned.method == "GET"

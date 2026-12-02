"""导出契约（Kiwi 3277）：产物 / 异步受理 / 空结果 / PDF 结果 / 作业状态。

`async` 是 Python 关键字，契约用 `alias` 承载：入参可用 `async`、序列化也回 `async`，
模型属性名是 `async_mode`。三条恒值字段（受理恒 true、空结果恒 true、PDF 结果恒 false）必须锁住，
前端按它们判分支。
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_platform.domains.import_export.schemas.exports import (
    ExportArtifact,
    ExportAsyncAccepted,
    ExportEmptyResult,
    ExportJobStatus,
    ExportListPdfResult,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3277)


class TestExportArtifact(PlatformUnitCase):
    """导出产物。"""

    async def test_defaults_and_boundaries(self) -> None:
        """取址可空、有效期默认 0、字节数非负。"""
        artifact = ExportArtifact(object_key="exports/a.xlsx", file_name="a.xlsx", size=0, content_type="x")

        assert artifact.url is None
        assert artifact.expires_in == 0

        with pytest.raises(ValidationError):
            ExportArtifact(object_key="k", file_name="f", size=-1, content_type="x")
        with pytest.raises(ValidationError):
            ExportArtifact(object_key="k", file_name="f", size=1, content_type="x", expires_in=-1)

    async def test_rejects_unknown_field(self) -> None:
        """`extra="forbid"`：多余字段直接拒收。"""
        with pytest.raises(ValidationError):
            ExportArtifact(object_key="k", file_name="f", size=1, content_type="x", ghost=1)  # type: ignore[call-arg]


class TestExportAsyncAccepted(PlatformUnitCase):
    """异步受理。"""

    async def test_async_alias_and_job_id(self) -> None:
        """`async` 别名进出、作业标识字符串化、`async_mode` 恒 true。"""
        accepted = ExportAsyncAccepted.model_validate(
            {"async": True, "job_id": "9000000000000000001", "total": 6000, "status_url": "/s", "message": "m"}
        )

        assert accepted.async_mode is True
        assert accepted.job_id == 9_000_000_000_000_000_001
        assert accepted.model_dump(by_alias=True)["async"] is True


class TestExportEmptyResult(PlatformUnitCase):
    """空结果。"""

    async def test_empty_is_always_true(self) -> None:
        """`empty` 恒 true。"""
        result = ExportEmptyResult(message="当前筛选无数据可导出")

        assert result.empty is True
        assert result.message == "当前筛选无数据可导出"


class TestExportListPdfResult(PlatformUnitCase):
    """列表 PDF 结果。"""

    async def test_async_mode_is_false_and_artifact_optional(self) -> None:
        """`async` 恒 false，产物可空。"""
        result = ExportListPdfResult(total=0)

        assert result.async_mode is False
        assert result.artifact is None
        assert result.model_dump(by_alias=True)["async"] is False


class TestExportJobStatus(PlatformUnitCase):
    """异步作业状态。"""

    async def test_defaults(self) -> None:
        """进度与产物默认零 / 空，提示可空。"""
        status = ExportJobStatus.model_validate(
            {"job_id": "9000000000000000002", "status": "running", "kind": "excel", "biz": "users"}
        )

        assert status.total == 0
        assert status.done == 0
        assert status.artifact is None
        assert status.message is None

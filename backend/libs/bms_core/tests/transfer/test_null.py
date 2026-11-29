"""导入导出占位实现（Kiwi 2842）：空流 / 空行 / 空结果，无副作用。

为什么钉住：未接入真实实现时装配必须仍可启动——占位若返回 None 或抛错，装配后的服务会在
「导出 / 导入」入口直接崩；占位语义是「空结果」而不是「异常」。
"""

from __future__ import annotations

import pytest

from bms_core.core.capability import BaseNullObject
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.testing.case import UnitCase
from bms_core.transfer.base import ColumnSpec
from bms_core.transfer.null import NullExporter, NullImporter

pytestmark = pytest.mark.kiwi_id(2842)

_COLUMNS: ConcurrentStableList[ColumnSpec] = ConcurrentStableList((ColumnSpec(key="name", title="姓名"),))
"""列定义（占位实现忽略）。"""


class TestNullExporter(UnitCase):
    """占位导出器：空异步流。"""

    async def test_exports_no_chunk(self) -> None:
        """导出立即结束且不产出任何分块。"""
        exporter = NullExporter()

        chunks = [chunk async for chunk in exporter.export(ConcurrentStableList(), columns=_COLUMNS)]

        assert chunks == []
        assert isinstance(exporter, BaseNullObject)


class TestNullImporter(UnitCase):
    """占位导入器：空行 / 空结果。"""

    async def test_parse_returns_empty_rows(self) -> None:
        """解析返回空行集合（不读写文件）。"""
        importer = NullImporter()

        assert list(await importer.parse_rows(b"ignored", columns=_COLUMNS)) == []
        assert isinstance(importer, BaseNullObject)

    async def test_validate_returns_empty_result(self) -> None:
        """校验返回空有效行与空错误回执（旧 / 新两套口径都为空）。"""
        result = await NullImporter().validate_rows(ConcurrentStableList(), columns=_COLUMNS)

        assert list(result.rows) == []
        assert list(result.valid_rows) == []
        assert list(result.errors) == []

    async def test_legacy_parse_and_validate_delegate(self) -> None:
        """旧口径入口同样给空结果（占位实现无行号语义）。"""
        importer = NullImporter()

        assert list(await importer.parse(b"ignored", columns=_COLUMNS)) == []
        validated = await importer.validate(
            ConcurrentStableList((ConcurrentStableDict[str, object]({"name": "张三"}),)), columns=_COLUMNS
        )
        assert list(validated.valid_rows) == []

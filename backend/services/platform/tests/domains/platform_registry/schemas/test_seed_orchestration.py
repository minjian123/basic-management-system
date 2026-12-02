"""种子编排端点契约（Kiwi 3334）：请求默认值、集合形态与结果默认值。

口径：
- 请求集合字段（only / skip / require）缺省为插入序空集合，`tenant` 空串表示取平台租户编码；
- 超时缺省 300 秒、`dry_run` 缺省 False（正式执行）；
- 结果四类明细（reports / errors / conflicts / warnings）缺省皆为空集合。
"""

# pyright: reportArgumentType=false, reportCallIssue=false
# 理由：契约用例刻意用字面量集合与未声明字段构造入参，静态类型要求并发集合类，
# 运行期由 pydantic 归一 / 拒收。

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableList
from bms_platform.domains.platform_registry.schemas.seed_orchestration import (
    SeedOrchestrationRequestSchema,
    SeedOrchestrationResultSchema,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3334)


class TestSeedOrchestrationRequest(PlatformUnitCase):
    """编排请求。"""

    def test_defaults(self) -> None:
        """缺省：空租户、三类筛选空集合、非试运行、300 秒超时。"""
        request = SeedOrchestrationRequestSchema()

        assert request.tenant == ""
        assert request.dry_run is False
        assert request.timeout_seconds == 300.0
        assert isinstance(request.only, ConcurrentStableList)
        assert request.only.to_list() == []
        assert request.skip.to_list() == []
        assert request.require.to_list() == []

    def test_collections_accept_literals(self) -> None:
        """字面量列表按插入序归一为集合声明。"""
        request = SeedOrchestrationRequestSchema(only=["seed-module"], skip=["seed-i18n"], require=["seed-tenant"])

        assert isinstance(request.only, ConcurrentStableList)
        assert request.only.to_list() == ["seed-module"]
        assert request.skip.to_list() == ["seed-i18n"]

    def test_extra_forbidden(self) -> None:
        """未声明字段拒收。"""
        with pytest.raises(ValidationError):
            SeedOrchestrationRequestSchema(only=["a"], extra_field=True)


class TestSeedOrchestrationResult(PlatformUnitCase):
    """编排结果。"""

    def test_defaults_are_empty(self) -> None:
        """缺省退出码 0、四类明细为空集合。"""
        result = SeedOrchestrationResultSchema()

        assert result.exitCode == 0
        assert result.reports.to_list() == []
        assert result.errors.to_list() == []
        assert result.conflicts.to_list() == []
        assert result.warnings.to_list() == []

    def test_reports_are_insertion_ordered(self) -> None:
        """逐项报告保持编排顺序（插入序集合）。"""
        result = SeedOrchestrationResultSchema(
            reports=[{"name": "seed-module", "status": "planned"}, {"name": "seed-i18n", "status": "planned"}],
        )

        assert [report["name"] for report in result.reports] == ["seed-module", "seed-i18n"]
        payload = result.model_dump(mode="json")
        assert payload["exitCode"] == 0
        assert len(payload["reports"]) == 2

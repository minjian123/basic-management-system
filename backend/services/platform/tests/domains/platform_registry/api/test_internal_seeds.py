"""种子编排内部端点（Kiwi 3327）：试运行规划、筛选引用与跳过。

口径：
- 试运行（`dry_run`）只做装载 + 排序 + 冲突预检，**不开事务、不写库、不做结构变更**；
- 报告逐项给出 `status=planned`（正式执行才是 ok / skipped）；
- 参数引用不存在的种子时按「前置错误」返回退出码 3，不抛 5xx。
"""

from __future__ import annotations

import pytest

from tests_support.cases import PlatformCase

pytestmark = pytest.mark.kiwi_id(3327)

_API = "/api/v1/platform/internal/seeds/orchestrate"


class TestSeedOrchestrationApi(PlatformCase):
    """编排端点（试运行档）。"""

    async def test_dry_run_plans_all(self) -> None:
        """试运行返回逐项计划（全部 planned，不执行）。"""
        response = await self.http.post(_API, json={"dry_run": True})

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["exitCode"] == 0
        assert data["reports"]
        assert all(report["status"] == "planned" for report in data["reports"])

    async def test_dry_run_rejects_unknown_only(self) -> None:
        """`only` 引用未登记种子按参数非法拒绝（10001），不进入规划。"""
        response = await self.http.post(_API, json={"dry_run": True, "only": [f"absent-{self.ns.prefix}"]})

        assert response.status_code == 200
        assert response.json()["code"] == 10001

    async def test_dry_run_skip_breaks_dependency_precheck(self) -> None:
        """跳过被依赖的种子时前置失败（退出码 3 + 错误明细，不改任何状态）。"""
        response = await self.http.post(_API, json={"dry_run": True, "skip": ["seed-module"]})

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["exitCode"] == 3
        assert data["errors"]

    async def test_dry_run_reports_source_and_counts(self) -> None:
        """每项报告带来源与三类计数（便于运维核对）。"""
        response = await self.http.post(_API, json={"dry_run": True})

        data = response.json()["data"]
        first = data["reports"][0]
        assert set(first) == {"name", "source", "status", "created", "updated", "skipped", "conflicts", "note"}
        assert isinstance(first["created"], int)

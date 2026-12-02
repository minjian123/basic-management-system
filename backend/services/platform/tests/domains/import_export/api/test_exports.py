"""导出端点（Kiwi 3274）：三端点、鉴权、参数前置校验与落存储分支。

端点分两路验：

- **真 HTTP**：鉴权（401）、空结果（不落存储）、参数非法（`10001` 前置拒绝）——这几条不需要写
  对象存储，走真实请求链；
- **直调端点**（显式传依赖）：同步文件流 / 同步 PDF / 异步作业状态——装配态对象存储根目录指向
  仓库内 `var/storage`，直调时把产物根换成用例临时目录，避免仓内残留（第 72 批拍板）。
"""

# pyright: reportUnknownArgumentType=false, reportUnknownMemberType=false, reportUnknownVariableType=false
# 理由：端点接收的依赖是轻量壳（`SimpleNamespace`），且 openpyxl / 打印导出替身无完整类型。

import json
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi.routing import APIRoute

import bms_platform.domains.import_export.api.exports as api_exports
from bms_core.audit.null import NullAuditCapturer
from bms_core.config.base import BaseConfigSource
from bms_core.config.null import NullConfigSource
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableList,
)
from bms_core.core.config import get_settings
from bms_core.masking.base import BaseMasker
from bms_core.models.job import JOB_STATUS_SUCCEEDED, SysJob
from bms_core.print.base import BasePrintExporter, PrintBatchResult, PrintDocument, PrintExportResult, PrintOptions
from bms_core.ratelimit.null import NullRateLimiter
from bms_core.storage.local import LocalObjectStorage
from bms_core.transfer.base import ColumnSpec
from bms_core.transfer.export_limits import ExportLimits
from bms_core.transfer.openpyxl_exporter import OpenpyxlExporter
from bms_platform.domains.import_export.api.exports import build_export_router
from bms_platform.domains.import_export.services.exports import build_export_masker
from bms_platform.exports import build_export_definitions
from bms_platform.jobs import build_runner
from tests_support.cases import PlatformTenantSessionCase

pytestmark = pytest.mark.kiwi_id(3274)

_API = "/api/v1/exports"


class RecordingPrintExporter(BasePrintExporter):
    """打印导出替身：返回固定产物（不渲染 PDF）。"""

    auto_register = False
    """非插件实现（仅用例内注入）。"""

    async def export_pdf(
        self, template_key: str, document: PrintDocument, *, options: PrintOptions | None = None
    ) -> PrintExportResult:
        """未使用。"""
        del template_key, document, options
        raise NotImplementedError("列表导出用例不覆盖单据打印")

    async def batch_print(
        self,
        keys: ConcurrentStableList[str],
        *,
        template_key: str,
        mode: str = "separate",
        options: PrintOptions | None = None,
        documents: ConcurrentStableList[PrintDocument] | None = None,
    ) -> PrintBatchResult:
        """未使用。"""
        del keys, template_key, mode, options, documents
        raise NotImplementedError("列表导出用例不覆盖批量打印")

    async def export_list(
        self,
        title: str,
        columns: ConcurrentStableList[ColumnSpec],
        rows: ConcurrentStableList[ConcurrentStableDict[str, object]],
        *,
        options: PrintOptions | None = None,
    ) -> PrintExportResult:
        """返回固定产物。"""
        del columns, rows, options
        return PrintExportResult(
            object_key=f"exports/{title}.pdf",
            file_name=f"{title}.pdf",
            size=10,
            content_type="application/pdf",
            url="file:///tmp/x.pdf",
            expires_in=60,
        )


def _router():
    """构造导出路由（定义与提交器都用生产装配面）。"""
    return build_export_router(definitions_factory=build_export_definitions, runner_factory=build_runner)


def _endpoint(path: str, method: str = "GET") -> Callable[..., Awaitable[Any]]:
    """按完整路径取端点函数（直调用）。"""
    for route in _router().routes:
        if isinstance(route, APIRoute) and route.path == path and method in (route.methods or set()):
            return cast("Callable[..., Awaitable[Any]]", route.endpoint)
    raise AssertionError(f"未找到端点：{method} {path}")


class _ZeroSyncLimits(ExportLimits):
    """限值替身：Excel 同步阈值为 0（强制走异步受理分支）。"""

    @classmethod
    async def load(cls, source: BaseConfigSource | None) -> _ZeroSyncLimits:
        """返回同步阈值为 0 的限值。"""
        del source
        return cls(sync_max_rows=0)


class _ZeroPdfLimits(ExportLimits):
    """限值替身：PDF 同步份数阈值为 0（强制走异步受理分支）。"""

    @classmethod
    async def load(cls, source: BaseConfigSource | None) -> _ZeroPdfLimits:
        """返回 PDF 同步阈值为 0 的限值。"""
        del source
        return cls(pdf_sync_max_docs=0)


class TestExportRouterShape(PlatformTenantSessionCase):
    """路由表。"""

    async def test_three_endpoints(self) -> None:
        """三条端点：作业状态 / 列表 Excel / 列表 PDF。"""
        router = _router()
        paths = {
            (method, route.path)
            for route in router.routes
            if isinstance(route, APIRoute)
            for method in route.methods or ()
        }

        assert router.prefix == "/exports"
        assert paths == {
            ("GET", "/exports/jobs/{job_id}"),
            ("GET", "/exports/{biz}"),
            ("GET", "/exports/{biz}/pdf"),
        }


class TestExportApiHttp(PlatformTenantSessionCase):
    """真 HTTP 分支。"""

    async def test_requires_login(self) -> None:
        """未带令牌 401。"""
        response = await self.http.get(f"{_API}/users", headers={"Authorization": ""})

        assert response.status_code == 401

    async def test_empty_result_returns_json(self) -> None:
        """选中集合不存在 ⇒ 0 行回空结果（不建作业、不落存储）。"""
        response = await self.http.get(f"{_API}/users", params={"ids": "9000000000000000009"})

        assert response.status_code == 200
        assert response.json()["data"]["empty"] is True

    async def test_invalid_paper_rejected_before_query(self) -> None:
        """非法纸张前置拒绝（`10001`），不因空结果被吞。"""
        response = await self.http.get(f"{_API}/users/pdf", params={"paper": "B5", "ids": "1"})

        assert response.json()["code"] == 10001


class TestExportApiDirect(PlatformTenantSessionCase):
    """直调端点（显式传依赖，产物落用例临时目录）。"""

    def deps(self) -> SimpleNamespace:
        """构造请求依赖集合（存储根指向用例临时目录）。"""
        return SimpleNamespace(
            uow=self.uow,
            config=NullConfigSource(),
            storage=LocalObjectStorage(root=self.workdir),
            exporter=OpenpyxlExporter(),
            print_exporter=RecordingPrintExporter(),
            audit=NullAuditCapturer(),
            limiter=NullRateLimiter(),
            definitions_factory=build_export_definitions,
            runner_factory=build_runner,
        )

    async def test_excel_streams_file(self) -> None:
        """同步 Excel：回 xlsx 字节与 RFC 5987 的文件名头。"""
        user = await self.create_user(suffix="exp", name="导出用户")
        endpoint = _endpoint("/exports/{biz}")

        response = await endpoint(
            biz="users",
            deps=self.deps(),
            masker=self._masker(),
            kw=None,
            status=None,
            ids=str(int(user.id)),
            order_by=None,
            order="asc",
        )
        await self.session.rollback()

        assert response.status_code == 200
        assert response.body[:2] == b"PK"
        assert response.headers["content-disposition"].startswith("attachment; filename*=UTF-8''")

    async def test_pdf_returns_artifact(self) -> None:
        """同步 PDF：回产物限时取址。"""
        user = await self.create_user(suffix="exp-pdf")
        endpoint = _endpoint("/exports/{biz}/pdf")

        response = await endpoint(
            biz="users",
            deps=self.deps(),
            masker=self._masker(),
            kw=None,
            status=None,
            ids=str(int(user.id)),
            order_by=None,
            order="asc",
            paper="A4",
            orientation="portrait",
            watermark="",
            title="",
        )
        await self.session.rollback()
        body = json.loads(response.body)

        assert response.status_code == 200
        assert body["data"]["total"] == 1
        assert body["data"]["artifact"]["object_key"].endswith(".pdf")

    async def test_job_status_returns_artifact(self) -> None:
        """异步状态端点：回状态与产物取址。"""
        job = SysJob(
            job_type="platform.export.execute",
            service_key="platform",
            domain_key="import_export",
            status=JOB_STATUS_SUCCEEDED,
            payload=json.dumps({"biz": "users", "kind": "excel"}),
            result=json.dumps({"object_key": "exports/status.xlsx", "file_name": "s.xlsx", "size": 1}),
            progress_done=1,
            progress_total=1,
        )
        self.session.add(job)
        await self.session.commit()
        endpoint = _endpoint("/exports/jobs/{job_id}")

        response = await endpoint(job_id=int(job.id), deps=self.deps())
        await self.session.rollback()

        assert response.data is not None
        assert response.data.status == JOB_STATUS_SUCCEEDED
        assert response.data.artifact is not None

    async def test_excel_async_when_over_threshold(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """超同步阈值时转异步受理（负载带总数与状态地址）。"""
        user = await self.create_user(suffix="exp-async")
        endpoint = _endpoint("/exports/{biz}")
        monkeypatch.setattr(api_exports, "ExportLimits", _ZeroSyncLimits)
        deps = self.deps()

        response = await endpoint(
            biz="users",
            deps=deps,
            masker=self._masker(),
            kw=None,
            status=None,
            ids=str(int(user.id)),
            order_by=None,
            order="asc",
        )
        await self.session.rollback()
        body = json.loads(response.body)

        assert body["data"]["async"] is True
        assert body["data"]["total"] == 1
        assert body["data"]["status_url"].startswith("/api/v1/exports/jobs/")

    async def test_pdf_empty_and_async(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """PDF 空结果回提示；超份数阈值转异步。"""
        endpoint = _endpoint("/exports/{biz}/pdf")
        monkeypatch.setattr(api_exports, "ExportLimits", _ZeroPdfLimits)

        empty = await endpoint(
            biz="users",
            deps=self.deps(),
            masker=self._masker(),
            kw=None,
            status=None,
            ids="9000000000000000010",
            order_by=None,
            order="asc",
            paper="A4",
            orientation="portrait",
            watermark="",
            title="",
        )
        await self.session.rollback()

        user = await self.create_user(suffix="exp-pdf-async")
        deps = self.deps()
        accepted = await endpoint(
            biz="users",
            deps=deps,
            masker=self._masker(),
            kw=None,
            status=None,
            ids=str(int(user.id)),
            order_by=None,
            order="asc",
            paper="A4",
            orientation="portrait",
            watermark="",
            title="",
        )
        await self.session.rollback()

        assert json.loads(empty.body)["data"]["empty"] is True
        assert json.loads(accepted.body)["data"]["async"] is True

    async def test_excel_filters_by_keyword_status_and_order(self) -> None:
        """关键字 / 状态 / 排序三参数进导出意图（同步分支）。"""
        await self.create_user(suffix="exp-filter", name=self.slug("exp-filter-name"))
        endpoint = _endpoint("/exports/{biz}")

        response = await endpoint(
            biz="users",
            deps=self.deps(),
            masker=self._masker(),
            kw=self.slug("exp-filter-name"),
            status="enabled",
            ids=None,
            order_by="username",
            order="desc",
        )
        await self.session.rollback()

        assert response.status_code == 200
        assert response.body[:2] == b"PK"

    def _masker(self) -> BaseMasker:
        """构造请求期掩码器（不带明文权限）。"""
        return build_export_masker(get_settings(), False)

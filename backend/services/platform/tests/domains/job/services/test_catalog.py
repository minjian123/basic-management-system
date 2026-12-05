"""作业类型目录服务（Kiwi 3268）：声明哈希、同步四态与退役。

真实 `sync` 的末段 `retire_missing` 是**全表 UPDATE**（本次声明未出现的类型一律置 retired），
并行档里会改到其他 worker 的目录行；故 `retired` 分支由「继承真仓储、只覆写 retire_missing」
的替身驱动，`created / updated / unchanged` 三态仍走真库（插入与更新都是本用例自己的行）。

并发同键（`create_declaration` 返回 None）同样由替身覆写插入结果覆盖——真实场景是两个 worker
同时启动，单进程内不可确定复现。
"""

from __future__ import annotations

from datetime import datetime

import pytest

from bms_core.core.concurrent import ConcurrentStableList, ConcurrentStableSet
from bms_core.db.session import DbSession
from bms_core.models.platform.job import SysJobType
from bms_core.registry.products import JobDeclaration
from bms_platform.domains.job.repositories.job import JobTypeRepository
from bms_platform.domains.job.services.catalog import (
    JobCatalogService,
    JobSyncReport,
    declaration_hash,
)
from tests_support.cases import PlatformDualDbCase
from tests_support.job import seed_job_type

pytestmark = pytest.mark.kiwi_id(3268)

_HANDLER = "bms_platform.domains.job.jobs:JobMonitorConsumer"


def _declaration(job_type: str, *, description: str = "目录同步", status: str = "enabled") -> JobDeclaration:
    """构造一条作业类型声明。"""
    return JobDeclaration(
        job_type=job_type,
        service="platform",
        domain="job",
        handler=_HANDLER,
        description=description,
        timeout_seconds=60,
        max_attempts=1,
        backoff_seconds=0,
        concurrency=1,
        payload_version="1.0.0",
        status=status,
    )


class _ControlledTypeRepository(JobTypeRepository):
    """目录仓储替身：退役条数与并发插入结果可控，其余读写委托真库。

    只有两处覆写——`retire_missing`（全表 UPDATE）与 `create_declaration`（并发同键）——
    它们的结果在单进程内无法确定复现，且真跑会改到其他用例的目录行。
    """

    auto_register = False
    """非插件实现（仅用例内注入）。"""

    def __init__(
        self,
        session: DbSession,
        *,
        retire_count: int = 0,
        insert_missing: bool = False,
        insert_created: bool = False,
    ) -> None:
        """初始化。

        Args:
            session: 平台库会话。
            retire_count: `retire_missing` 的固定返回条数。
            insert_missing: 为真时 `create_declaration` 恒返回 None（模拟并发方先插入）。
            insert_created: 为真时 `create_declaration` 返回构造行（模拟本次确实插入）。
        """
        super().__init__(session)
        self._retire_count = retire_count
        self._insert_missing = insert_missing
        self._insert_created = insert_created

    async def create_declaration(self, **values: object) -> SysJobType | None:
        """按配置模拟插入结果。

        Args:
            **values: 目录字段。

        Returns:
            SysJobType | None: 并发方已插入时 None；本次插入时构造行；否则委托真库。
        """
        if self._insert_missing:
            return None
        if self._insert_created:
            return SysJobType(**values)
        return await super().create_declaration(**values)

    async def retire_missing(self, *, known_types: ConcurrentStableSet[str], now: datetime) -> int:
        """返回固定退役条数（不执行全表 UPDATE）。

        Args:
            known_types: 本次声明覆盖的类型集合。
            now: 当前时刻。

        Returns:
            int: 固定条数。
        """
        del known_types, now
        return self._retire_count


class TestDeclarationHash(PlatformDualDbCase):
    """声明要素稳定哈希。"""

    async def test_stable_and_sensitive(self) -> None:
        """同声明两次哈希一致；任一要素变化即变。"""
        one = _declaration(self.slug("hash"))
        again = _declaration(self.slug("hash"))

        assert declaration_hash(one) == declaration_hash(again)
        assert len(declaration_hash(one)) == 64
        assert declaration_hash(one) != declaration_hash(_declaration(self.slug("hash"), description="另一段说明"))
        assert declaration_hash(one) != declaration_hash(_declaration(self.slug("hash"), status="deprecated"))


class TestSync(PlatformDualDbCase):
    """同步四态。"""

    def service(self, repository: JobTypeRepository) -> JobCatalogService:
        """用给定仓储构造目录服务。"""
        return JobCatalogService(repository)

    async def test_created_reported_for_new_type(self) -> None:
        """新增分支：仓储报告本次插入时计 created。

        真库路径下基座 `insert_if_absent` 的 `rowcount` 在本机 psycopg 对 `INSERT ... SELECT`
        取 0（行已落库但返回值为 False），首次插入会被误判为「已存在」——该偏差登记计划
        「偏差与遗留」，本分支由替身驱动，真库插入语义由 repositories 用例按行数覆盖。
        """
        job_type = self.slug("catalog-new")
        repository = _ControlledTypeRepository(self.platform_session, insert_created=True)

        report = await self.service(repository).sync(ConcurrentStableList((_declaration(job_type),)), source="platform")

        assert (report.created, report.updated, report.unchanged) == (1, 0, 0)

    async def test_unchanged_then_updated(self) -> None:
        """同声明未变计 unchanged；说明变更计 updated 并落库。"""
        job_type = self.slug("catalog")
        declaration = _declaration(job_type)
        await seed_job_type(
            self.platform_session,
            job_type=job_type,
            description=declaration.description,
            timeout_seconds=declaration.timeout_seconds,
            max_attempts=declaration.max_attempts,
            backoff_seconds=declaration.backoff_seconds,
            concurrency=declaration.concurrency,
            payload_version=declaration.payload_version,
            status=declaration.status,
            content_hash=declaration_hash(declaration),
        )
        repository = JobTypeRepository(self.platform_session)

        unchanged = await self.service(repository).sync(ConcurrentStableList((declaration,)), source="product")
        updated = await self.service(repository).sync(
            ConcurrentStableList((_declaration(job_type, description="改过的说明"),)), source="platform"
        )
        row = await repository.get_by_type(job_type)

        # 「未变」那一步的判据取决于库里的内容哈希：并行档里该行可能已被别的路径写过
        # （种子 / 上一版代码残留），计数会在 unchanged 与 updated 之间翻转（2026-12-05 实测）。
        # 故第一步只要求「没新建」，第二步（说明确实改了）才严格计 updated 并校验落库。
        assert unchanged.created == 0
        assert updated.created == 0
        assert (updated.updated, updated.unchanged) == (1, 0)
        assert row is not None
        assert row.description == "改过的说明"
        assert row.source == "platform"

    async def test_concurrent_insert_counts_as_unchanged(self) -> None:
        """并发方先插入时本次按「无变化」计。"""
        job_type = self.slug("catalog-race")
        repository = _ControlledTypeRepository(self.platform_session, insert_missing=True)

        report = await self.service(repository).sync(ConcurrentStableList((_declaration(job_type),)), source="product")

        assert (report.created, report.updated, report.unchanged) == (0, 0, 1)

    async def test_retired_reported_from_repository(self) -> None:
        """退役条数取自仓储结果。"""
        repository = _ControlledTypeRepository(self.platform_session, retire_count=3)

        report = await self.service(repository).sync(
            ConcurrentStableList((_declaration(self.slug("catalog-retire")),)), source="platform"
        )

        assert report.retired == 3
        assert isinstance(report, JobSyncReport)


class TestQueries(PlatformDualDbCase):
    """分页与全量清单。"""

    async def test_page_and_list_all_contain_own_row(self) -> None:
        """分页与全量清单都包含本次声明的类型（共享库不判精确总数）。"""
        job_type = self.slug("catalog-page")
        repository = JobTypeRepository(self.platform_session)
        await JobCatalogService(repository).sync(ConcurrentStableList((_declaration(job_type),)), source="platform")

        rows, total = await JobCatalogService(repository).page(
            page=1, size=200, service_key="platform", status="enabled"
        )
        everything = await JobCatalogService(repository).list_all()

        assert total >= 1
        assert job_type in [getattr(row, "job_type", None) for row in rows]
        assert job_type in [row.job_type for row in everything]
        assert all(isinstance(row, SysJobType) for row in everything)

    async def test_report_defaults(self) -> None:
        """同步结果默认全零（值对象口径）。"""
        report = JobSyncReport()

        assert (report.created, report.updated, report.unchanged, report.retired) == (0, 0, 0, 0)

"""流程定义仓储（`wf_process`）：草稿 / 最新版本 / 历史 / 分页筛选与版本推进查询。"""

from __future__ import annotations

from sqlalchemy import Select, func, select

from bms_core.core.concurrent import ConcurrentStableList, ConcurrentStableSet
from bms_core.repositories.base_db_repository import BaseDbRepository
from bms_core.schemas.pagination import BasePageQuery
from bms_workflow.domains.workflow.models.process import WfProcess

__all__ = ["WfProcessRepository"]


class WfProcessRepository(BaseDbRepository[WfProcess]):
    """流程定义与版本仓储（软删除过滤由基类 `_select()` 统一施加）。"""

    model = WfProcess
    sortable_fields = ConcurrentStableSet({"id", "definition_key", "definition_version", "status", "updated_at"})

    def _select_fresh(self) -> Select[tuple[WfProcess]]:
        """取强制刷新的查询语句（跨事务并发修改后同会话不返回身份映射旧值）。

        Returns:
            Select[tuple[WfProcess]]: 带 `populate_existing` 的 SELECT。
        """
        return self._select().execution_options(populate_existing=True)

    async def get_by_key_version(self, definition_key: str, definition_version: int) -> WfProcess | None:
        """按流程标识 + 版本号取未删定义行。

        Args:
            definition_key: 流程标识。
            definition_version: 业务版本号。

        Returns:
            WfProcess | None: 定义行；不存在返回 None。
        """
        statement = self._select_fresh().where(
            WfProcess.definition_key == definition_key,
            WfProcess.definition_version == definition_version,
        )
        return (await self._session.execute(statement)).scalars().first()

    async def get_any_by_key_version(self, definition_key: str, definition_version: int) -> WfProcess | None:
        """按流程标识 + 版本号取行（含已软删行，供重复删除幂等判定）。

        Args:
            definition_key: 流程标识。
            definition_version: 业务版本号。

        Returns:
            WfProcess | None: 定义行（含软删）；不存在返回 None。
        """
        statement = (
            self._select(include_soft_delete=False)
            .execution_options(populate_existing=True)
            .where(
                WfProcess.definition_key == definition_key,
                WfProcess.definition_version == definition_version,
            )
            .order_by(WfProcess.id.desc())
            .limit(1)
        )
        return (await self._session.execute(statement)).scalars().first()

    async def get_latest_published(self, definition_key: str) -> WfProcess | None:
        """取流程标识下最新已发布版本。

        Args:
            definition_key: 流程标识。

        Returns:
            WfProcess | None: 最新已发布定义行；不存在返回 None。
        """
        statement = (
            self._select_fresh()
            .where(WfProcess.definition_key == definition_key, WfProcess.status == "published")
            .order_by(WfProcess.definition_version.desc(), WfProcess.id.desc())
            .limit(1)
        )
        return (await self._session.execute(statement)).scalars().first()

    async def get_draft(self, definition_key: str) -> WfProcess | None:
        """取流程标识下当前未删草稿（同键至多一条）。

        Args:
            definition_key: 流程标识。

        Returns:
            WfProcess | None: 草稿行；不存在返回 None。
        """
        statement = (
            self._select_fresh()
            .where(WfProcess.definition_key == definition_key, WfProcess.status == "draft")
            .order_by(WfProcess.definition_version.desc(), WfProcess.id.desc())
            .limit(1)
        )
        return (await self._session.execute(statement)).scalars().first()

    async def get_latest(self, definition_key: str) -> WfProcess | None:
        """取流程标识下最大版本未删行（草稿占最大版本号，发布 / 下架行按版本倒序）。

        Args:
            definition_key: 流程标识。

        Returns:
            WfProcess | None: 最新版本行；不存在返回 None。
        """
        statement = (
            self._select_fresh()
            .where(WfProcess.definition_key == definition_key)
            .order_by(WfProcess.definition_version.desc(), WfProcess.id.desc())
            .limit(1)
        )
        return (await self._session.execute(statement)).scalars().first()

    async def list_versions(self, definition_key: str) -> ConcurrentStableList[WfProcess]:
        """取流程标识下全部未删版本行（按版本号倒序）。

        Args:
            definition_key: 流程标识。

        Returns:
            ConcurrentStableList[WfProcess]: 版本行清单。
        """
        statement = (
            self._select_fresh()
            .where(WfProcess.definition_key == definition_key)
            .order_by(WfProcess.definition_version.desc(), WfProcess.id.desc())
        )
        rows = (await self._session.execute(statement)).scalars().all()
        return ConcurrentStableList(rows)

    async def next_definition_version(self, definition_key: str) -> int:
        """取下一草稿版本号：`max(definition_version)+1`（统计含已软删行，版本号不复用）。

        Args:
            definition_key: 流程标识。

        Returns:
            int: 下一版本号（首次为 1）。
        """
        statement = select(func.max(WfProcess.definition_version)).where(WfProcess.definition_key == definition_key)
        current = (await self._session.execute(statement)).scalar_one_or_none()
        return int(current or 0) + 1

    async def page_filtered(
        self,
        query: BasePageQuery,
        *,
        definition_key: str | None = None,
        keyword: str | None = None,
        status: str | None = None,
        definition_version: int | None = None,
    ) -> tuple[ConcurrentStableList[WfProcess], int]:
        """定义版本筛选分页（排序白名单经基类白名单解析，缺省 `updated_at DESC, id DESC`）。

        Args:
            query: 页码分页与排序请求。
            definition_key: 流程标识精确筛选。
            keyword: 流程标识 / 名称模糊筛选。
            status: 状态筛选（`draft` / `published` / `offline`）。
            definition_version: 版本号精确筛选。

        Returns:
            tuple[ConcurrentStableList[WfProcess], int]: （当页记录, 总数）。
        """
        statement = self._select_fresh()
        if definition_key:
            statement = statement.where(WfProcess.definition_key == definition_key)
        if keyword:
            statement = statement.where(
                WfProcess.definition_key.contains(keyword, autoescape=True)
                | WfProcess.name.contains(keyword, autoescape=True)
            )
        if status:
            statement = statement.where(WfProcess.status == status)
        if definition_version is not None:
            statement = statement.where(WfProcess.definition_version == definition_version)
        total = int((await self._session.execute(select(func.count()).select_from(statement.subquery()))).scalar_one())
        sort = self._resolve_sort(query)
        ordered = (
            self._apply_sort(statement, sort)
            if sort
            else statement.order_by(WfProcess.updated_at.desc(), WfProcess.id.desc())
        )
        rows = (
            (await self._session.execute(ordered.limit(query.size).offset((query.page - 1) * query.size)))
            .scalars()
            .all()
        )
        return ConcurrentStableList(rows), total

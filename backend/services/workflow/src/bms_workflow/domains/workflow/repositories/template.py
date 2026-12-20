"""业务流程模板登记仓储（`wf_process_template`）：幂等查询、映射查询与筛选分页。"""

from __future__ import annotations

from sqlalchemy import Select, func, select

from bms_core.core.concurrent import ConcurrentStableList, ConcurrentStableSet
from bms_core.repositories.base_db_repository import BaseDbRepository
from bms_core.schemas.pagination import BasePageQuery
from bms_workflow.domains.workflow.models.process import WfProcessTemplate

__all__ = ["WfProcessTemplateRepository"]


class WfProcessTemplateRepository(BaseDbRepository[WfProcessTemplate]):
    """业务流程模板登记仓储（软删除过滤由基类 `_select()` 统一施加）。"""

    model = WfProcessTemplate
    sortable_fields = ConcurrentStableSet(
        {"id", "template_key", "template_version", "definition_key", "imported_at", "created_at", "updated_at"}
    )

    def _select_fresh(self) -> Select[tuple[WfProcessTemplate]]:
        """取强制刷新的查询语句（避免同会话身份映射返回旧值）。

        Returns:
            Select[tuple[WfProcessTemplate]]: 带 `populate_existing` 的 SELECT。
        """
        return self._select().execution_options(populate_existing=True)

    async def get_by_key(
        self,
        product_key: str,
        template_key: str,
        template_version: str,
    ) -> WfProcessTemplate | None:
        """按产品 + 模板键 + 版本取未删登记行。

        Args:
            product_key: 来源产品键。
            template_key: 模板键。
            template_version: 模板版本。

        Returns:
            WfProcessTemplate | None: 登记行；不存在返回 None。
        """
        statement = (
            self._select_fresh()
            .where(
                WfProcessTemplate.product_key == product_key,
                WfProcessTemplate.template_key == template_key,
                WfProcessTemplate.template_version == template_version,
            )
            .order_by(WfProcessTemplate.id.desc())
            .limit(1)
        )
        return (await self._session.execute(statement)).scalars().first()

    async def get_by_id(self, template_id: int) -> WfProcessTemplate | None:
        """按主键取未删登记行。

        Args:
            template_id: 登记行主键。

        Returns:
            WfProcessTemplate | None: 登记行；不存在或已软删返回 None。
        """
        statement = self._select_fresh().where(WfProcessTemplate.id == template_id).limit(1)
        return (await self._session.execute(statement)).scalars().first()

    async def list_definition_keys(self, product_key: str, template_key: str) -> ConcurrentStableList[str]:
        """取同产品同模板键全部未删登记行涉及的定义标识（去重升序）。

        Args:
            product_key: 来源产品键。
            template_key: 模板键。

        Returns:
            ConcurrentStableList[str]: 定义标识清单。
        """
        statement = (
            select(WfProcessTemplate.definition_key)
            .where(
                WfProcessTemplate.product_key == product_key,
                WfProcessTemplate.template_key == template_key,
                WfProcessTemplate.deleted_at.is_(None),
            )
            .distinct()
            .order_by(WfProcessTemplate.definition_key)
        )
        rows = (await self._session.execute(statement)).scalars().all()
        return ConcurrentStableList(str(item) for item in rows)

    async def page_filtered(
        self,
        query: BasePageQuery,
        *,
        product_key: str | None = None,
        template_key: str | None = None,
        definition_key: str | None = None,
        template_version: str | None = None,
        import_status: str | None = None,
    ) -> tuple[ConcurrentStableList[WfProcessTemplate], int]:
        """模板登记记录筛选分页（白名单排序，缺省 `updated_at DESC, id DESC`）。

        Args:
            query: 页码分页与排序请求。
            product_key: 来源产品键精确筛选。
            template_key: 模板键精确筛选。
            definition_key: 流程定义标识精确筛选。
            template_version: 模板版本精确筛选。
            import_status: 导入状态精确筛选。

        Returns:
            tuple[ConcurrentStableList[WfProcessTemplate], int]: （当页记录, 总数）。
        """
        statement = self._select_fresh()
        if product_key:
            statement = statement.where(WfProcessTemplate.product_key == product_key)
        if template_key:
            statement = statement.where(WfProcessTemplate.template_key == template_key)
        if definition_key:
            statement = statement.where(WfProcessTemplate.definition_key == definition_key)
        if template_version:
            statement = statement.where(WfProcessTemplate.template_version == template_version)
        if import_status:
            statement = statement.where(WfProcessTemplate.import_status == import_status)
        total = int((await self._session.execute(select(func.count()).select_from(statement.subquery()))).scalar_one())
        sort = self._resolve_sort(query)
        ordered = (
            self._apply_sort(statement, sort)
            if sort
            else statement.order_by(WfProcessTemplate.updated_at.desc(), WfProcessTemplate.id.desc())
        )
        rows = (
            (await self._session.execute(ordered.limit(query.size).offset((query.page - 1) * query.size)))
            .scalars()
            .all()
        )
        return ConcurrentStableList(rows), total

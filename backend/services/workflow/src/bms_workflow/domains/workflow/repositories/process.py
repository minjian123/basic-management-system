"""流程定义仓储（`wf_process`）：按流程标识查草稿 / 最新已发布版本与幂等落库支撑。"""

from __future__ import annotations

from bms_core.repositories.base_db_repository import BaseDbRepository
from bms_workflow.domains.workflow.models.process import WfProcess

__all__ = ["WfProcessRepository"]


class WfProcessRepository(BaseDbRepository[WfProcess]):
    """流程定义与版本仓储（软删除过滤由基类 `_select()` 统一施加）。"""

    model = WfProcess

    async def get_by_key_version(self, definition_key: str, definition_version: int) -> WfProcess | None:
        """按流程标识 + 版本号取定义行。

        Args:
            definition_key: 流程标识。
            definition_version: 业务版本号。

        Returns:
            WfProcess | None: 定义行；不存在返回 None。
        """
        statement = self._select().where(
            WfProcess.definition_key == definition_key,
            WfProcess.definition_version == definition_version,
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
            self._select()
            .where(WfProcess.definition_key == definition_key, WfProcess.status == "published")
            .order_by(WfProcess.definition_version.desc(), WfProcess.id.desc())
            .limit(1)
        )
        return (await self._session.execute(statement)).scalars().first()

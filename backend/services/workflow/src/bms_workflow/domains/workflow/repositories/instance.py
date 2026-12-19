"""流程实例与节点仓储（`wf_instance` / `wf_instance_node`）：查重、CAS 更新与节点序列读取。"""

from __future__ import annotations

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.repositories.base_db_repository import BaseDbRepository
from bms_workflow.domains.workflow.models.instance import WfInstance, WfInstanceNode

__all__ = ["WfInstanceNodeRepository", "WfInstanceRepository"]


class WfInstanceRepository(BaseDbRepository[WfInstance]):
    """流程实例仓储（租户库，业务事实权威）。"""

    model = WfInstance

    async def exists_running_business(self, business_type: str, business_id: str) -> bool:
        """同业务键是否已有运行中实例。

        Args:
            business_type: 业务类型。
            business_id: 业务单据标识。

        Returns:
            bool: 存在运行中实例返回 True。
        """
        statement = (
            self._select()
            .where(
                WfInstance.business_type == business_type,
                WfInstance.business_id == business_id,
                WfInstance.status == "running",
            )
            .limit(1)
        )
        return (await self._session.execute(statement)).scalars().first() is not None

    async def exists_for_process(self, process_id: int) -> bool:
        """是否存在引用指定流程定义版本行的未删实例（任意实例状态均算引用）。

        Args:
            process_id: 流程定义版本行主键。

        Returns:
            bool: 存在引用返回 True。
        """
        statement = self._select().where(WfInstance.process_id == process_id).limit(1)
        return (await self._session.execute(statement)).scalars().first() is not None

    async def cas_update(
        self,
        instance_id: int,
        expected_version: int,
        values: ConcurrentStableDict[str, object],
    ) -> bool:
        """按预期乐观锁版本原子条件更新（并发冲突返回 False，不覆盖他人写）。

        Args:
            instance_id: 实例主键。
            expected_version: 读取时实例 `version`。
            values: 业务字段更新值（不含系统保留列）。

        Returns:
            bool: 命中并更新一行返回 True；版本已变更 / 实例不存在返回 False。
        """
        match = ConcurrentStableList(
            (
                WfInstance.id == instance_id,
                WfInstance.version == expected_version,
            )
        )
        matched = await self.update_where(match, values=values)
        return matched == 1


class WfInstanceNodeRepository(BaseDbRepository[WfInstanceNode]):
    """节点实例仓储（用户任务最小节点行与完整序列归 03_03 扩展）。"""

    model = WfInstanceNode

    async def list_for_instance(self, instance_id: int) -> ConcurrentStableList[WfInstanceNode]:
        """取实例全部节点行（按进入序列号 / 主键升序）。

        Args:
            instance_id: 实例主键。

        Returns:
            ConcurrentStableList[WfInstanceNode]: 节点行清单。
        """
        statement = (
            self._select()
            .where(WfInstanceNode.instance_id == instance_id)
            .order_by(WfInstanceNode.sequence_no.asc(), WfInstanceNode.id.asc())
        )
        rows = (await self._session.execute(statement)).scalars().all()
        return ConcurrentStableList(rows)

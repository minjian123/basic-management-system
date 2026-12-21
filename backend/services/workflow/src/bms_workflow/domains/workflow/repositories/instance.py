"""流程实例与节点仓储（`wf_instance` / `wf_instance_node`）：查重、CAS 更新与节点序列读取。"""

from __future__ import annotations

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.repositories.base_db_repository import BaseDbRepository
from bms_workflow.domains.workflow.models.instance import WfInstance, WfInstanceNode

__all__ = ["WfInstanceNodeRepository", "WfInstanceRepository"]


class WfInstanceRepository(BaseDbRepository[WfInstance]):
    """流程实例仓储（租户库，业务事实权威）。"""

    model = WfInstance

    async def create_with_id(self, instance_id: int, **values: object) -> WfInstance:
        """按预分配雪花 ID 创建实例（启动前预分配 ID 供内置上下文注入）。

        Args:
            instance_id: 预分配的实例主键（雪花 ID）。
            **values: 实例业务字段值（不含系统保留列）。

        Returns:
            WfInstance: 新建实例行（已 flush，审计字段由 ORM 事件填充）。
        """
        payload = self._write_values(ConcurrentStableDict(values), creating=True)
        item = WfInstance(id=instance_id, **payload)
        self._session.add(item)
        await self._session.flush()
        return item

    async def has_active_business(self, business_type: str, business_id: str) -> bool:
        """同业务键是否存在活跃（运行中或异常）未删实例。

        Args:
            business_type: 业务类型。
            business_id: 业务单据标识。

        Returns:
            bool: 存在活跃实例返回 True。
        """
        statement = (
            self._select()
            .where(
                WfInstance.business_type == business_type,
                WfInstance.business_id == business_id,
                WfInstance.status.in_(("running", "abnormal")),
            )
            .limit(1)
        )
        return (await self._session.execute(statement)).scalars().first() is not None

    async def get_active_business(self, business_type: str, business_id: str) -> WfInstance | None:
        """取同业务键的首个活跃（运行中或异常）未删实例。

        Args:
            business_type: 业务类型。
            business_id: 业务单据标识。

        Returns:
            WfInstance | None: 活跃实例；不存在返回 None。
        """
        statement = (
            self._select()
            .where(
                WfInstance.business_type == business_type,
                WfInstance.business_id == business_id,
                WfInstance.status.in_(("running", "abnormal")),
            )
            .order_by(WfInstance.created_at.desc(), WfInstance.id.desc())
            .limit(1)
        )
        return (await self._session.execute(statement)).scalars().first()

    async def list_by_business(self, business_type: str, business_id: str) -> ConcurrentStableList[WfInstance]:
        """按业务键反查实例列表（按创建时间 / 主键倒序）。

        Args:
            business_type: 业务类型。
            business_id: 业务单据标识。

        Returns:
            ConcurrentStableList[WfInstance]: 实例清单。
        """
        statement = (
            self._select()
            .where(
                WfInstance.business_type == business_type,
                WfInstance.business_id == business_id,
            )
            .order_by(WfInstance.created_at.desc(), WfInstance.id.desc())
        )
        rows = (await self._session.execute(statement)).scalars().all()
        return ConcurrentStableList(rows)

    async def get_by_idempotency_key(self, idempotency_key: str) -> WfInstance | None:
        """按启动幂等键取未删实例（唯一约束冲突 / 幂等复核兜底）。

        Args:
            idempotency_key: 启动幂等键。

        Returns:
            WfInstance | None: 实例行；不存在返回 None。
        """
        statement = (
            self._select().where(WfInstance.idempotency_key == idempotency_key).order_by(WfInstance.id.desc()).limit(1)
        )
        return (await self._session.execute(statement)).scalars().first()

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

    async def update_if_active(self, node_id: int, *, values: ConcurrentStableDict[str, object]) -> bool:
        """仅当节点仍为活动态时原子更新（写事务内并发条件更新兜底）。

        Args:
            node_id: 节点实例主键。
            values: 待更新业务字段（不含系统保留列）。

        Returns:
            bool: 命中并更新一行返回 True；节点已非活动态 / 不存在返回 False。
        """
        match = ConcurrentStableList((WfInstanceNode.id == node_id, WfInstanceNode.status == "active"))
        return await self.update_where(match, values=values) == 1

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

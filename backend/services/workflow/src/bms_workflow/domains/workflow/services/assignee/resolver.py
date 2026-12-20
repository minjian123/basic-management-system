"""五类审批人来源解析编排（主体链 / 指定用户 / 指定部门 / 发起人主管 / 表单字段人员）。

解析流程（03_02 详细设计 §6.2）：
1. 节点配置两属性均缺失时走兼容占位（当前用户 / 发起人，不调用跨服务、不校验用户）；
2. 按来源解析候选用户 ID（组织类经 mdm 能力，`subject-chain` 角色并集平台直接角色）；
3. 候选去重、上限保护、经平台用户只读查询按启用状态过滤并回带展示名；
4. 结果按用户主键升序去重为 `TaskAssignee` 列表。
"""

from __future__ import annotations

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.roots import BaseFrameworkObject
from bms_workflow.domains.workflow.services.assignee.clients import (
    AssigneeCapabilityGateway,
    PlatformUser,
)
from bms_workflow.domains.workflow.services.assignee.config import NodeConfig
from bms_workflow.domains.workflow.services.assignee.errors import (
    ASSIGNEE_REASON_INVALID_CONFIG,
    ASSIGNEE_REASON_LIMIT_EXCEEDED,
    ASSIGNEE_REASON_MISSING,
    ASSIGNEE_REASON_SOURCE_UNAVAILABLE,
    AssigneeResolutionError,
)
from bms_workflow.domains.workflow.services.assignee.parser import (
    extract_form_field_candidate_ids,
    parse_dept_value,
    parse_form_field_path,
    parse_initiator_mode,
    parse_subject_chain,
    parse_user_ids,
)
from bms_workflow.domains.workflow.services.engine.assignee import (
    AssignmentContext,
    CurrentUserAssigneeResolver,
    TaskAssignee,
)

__all__ = ["MAX_APPROVERS", "WorkflowAssigneeResolver"]

MAX_APPROVERS = 200
"""单节点审批人上限（候选用户 / 平台查询每批上限一致；超限失败不截断）。"""


def _unique_sorted(ids: ConcurrentStableList[int]) -> ConcurrentStableList[int]:
    """候选 ID 去重并按主键升序排列。

    Args:
        ids: 候选用户 ID。

    Returns:
        ConcurrentStableList[int]: 去重升序清单。
    """
    seen: ConcurrentStableSet[int] = ConcurrentStableSet()
    for item in ids:
        seen.add(item)
    return ConcurrentStableList(sorted(seen))


class WorkflowAssigneeResolver(BaseFrameworkObject):
    """五类审批人来源解析器（服务层在写事务外调用）。"""

    def __init__(
        self,
        *,
        gateway: AssigneeCapabilityGateway | None = None,
        max_approvers: int = MAX_APPROVERS,
    ) -> None:
        """初始化解析器。

        Args:
            gateway: 跨服务能力客户端（缺省 None，仅兼容占位路径可用）。
            max_approvers: 单节点候选 / 结果上限（缺省 200）。
        """
        self._gateway = gateway
        self._max_approvers = max_approvers

    async def resolve(self, context: AssignmentContext) -> ConcurrentStableList[TaskAssignee]:
        """按节点配置解析审批人候选（去重升序、启用过滤、回带展示名）。

        Args:
            context: 解析上下文（节点配置 / 任务变量 / 发起人）。

        Returns:
            ConcurrentStableList[TaskAssignee]: 审批人清单（空清单由服务层映射缺失）。

        Raises:
            AssigneeResolutionError: 配置非法 / 结果缺失 / 超限 / 跨服务不可用。
        """
        config = context.config if context.config is not None else NodeConfig()
        if config.multi_rule not in ("any", "all"):
            raise AssigneeResolutionError(ASSIGNEE_REASON_INVALID_CONFIG, f"会签 / 或签规则非法：{config.multi_rule!r}")
        source = config.assignee_source.strip()
        value = config.assignee_value.strip()
        if not source and not value:
            return await CurrentUserAssigneeResolver().resolve(context)
        if not source or not value:
            raise AssigneeResolutionError(ASSIGNEE_REASON_INVALID_CONFIG, "审批人来源与取值须同时配置")
        if source == "user":
            return await self._resolve_user(value)
        if source == "form-field":
            return await self._resolve_form_field(context, value)
        if source == "subject-chain":
            return await self._resolve_subject_chain(value)
        if source == "dept":
            return await self._resolve_dept(value)
        if source == "initiator-manager":
            return await self._resolve_initiator_manager(context, value)
        raise AssigneeResolutionError(ASSIGNEE_REASON_INVALID_CONFIG, f"审批人来源非法：{source!r}")

    async def _resolve_user(self, value: str) -> ConcurrentStableList[TaskAssignee]:
        """指定用户来源：逗号分隔用户 ID 校验启用并回带展示名。"""
        ids = parse_user_ids(value)
        self._ensure_limit(len(ids))
        return await self._enabled_assignees(ids)

    async def _resolve_form_field(self, context: AssignmentContext, value: str) -> ConcurrentStableList[TaskAssignee]:
        """表单字段人员来源：按变量路径取值解析用户 ID 并校验启用。"""
        path = parse_form_field_path(value)
        ids = extract_form_field_candidate_ids(context.variables, path)
        if not ids:
            raise AssigneeResolutionError(ASSIGNEE_REASON_MISSING, f"表单字段无审批人：{value}")
        self._ensure_limit(len(ids))
        return await self._enabled_assignees(ids)

    async def _resolve_subject_chain(self, value: str) -> ConcurrentStableList[TaskAssignee]:
        """主体链来源：mdm 组织解析；角色另并集平台直接角色用户。"""
        kind, key = parse_subject_chain(value)
        gateway = self._require_gateway()
        ids = await gateway.resolve_organization(kind=kind, key=key)
        if kind == "role":
            direct_page = await gateway.query_users(
                role_id=int(key),
                page=1,
                size=self._max_approvers,
            )
            if direct_page.total > self._max_approvers:
                raise AssigneeResolutionError(
                    ASSIGNEE_REASON_LIMIT_EXCEEDED,
                    f"角色直接分配用户超过上限：{direct_page.total}",
                )
            for user in direct_page.users:
                ids.add(user.user_id)
        unique = _unique_sorted(ids)
        if not unique:
            raise AssigneeResolutionError(ASSIGNEE_REASON_MISSING, f"主体链未解析到审批人：{value}")
        self._ensure_limit(len(unique))
        return await self._enabled_assignees(unique)

    async def _resolve_dept(self, value: str) -> ConcurrentStableList[TaskAssignee]:
        """指定部门来源：mdm 按部门直属 / 启用子树成员解析。"""
        key, include_children = parse_dept_value(value)
        gateway = self._require_gateway()
        ids = await gateway.resolve_organization(kind="dept", key=key, include_children=include_children)
        unique = _unique_sorted(ids)
        if not unique:
            raise AssigneeResolutionError(ASSIGNEE_REASON_MISSING, f"部门未解析到审批人：{value}")
        self._ensure_limit(len(unique))
        return await self._enabled_assignees(unique)

    async def _resolve_initiator_manager(
        self, context: AssignmentContext, value: str
    ) -> ConcurrentStableList[TaskAssignee]:
        """发起人主管来源：mdm 按发起人 ID 与策略（primary / all）解析。"""
        mode = parse_initiator_mode(value)
        if context.initiator_id is None:
            raise AssigneeResolutionError(ASSIGNEE_REASON_INVALID_CONFIG, "缺少发起人标识，无法解析发起人主管")
        gateway = self._require_gateway()
        ids = await gateway.resolve_organization(
            kind="initiator-manager",
            key=str(context.initiator_id),
            mode=mode,
        )
        unique = _unique_sorted(ids)
        if not unique:
            raise AssigneeResolutionError(ASSIGNEE_REASON_MISSING, f"发起人主管未解析到审批人：{value}")
        self._ensure_limit(len(unique))
        return await self._enabled_assignees(unique)

    def _require_gateway(self) -> AssigneeCapabilityGateway:
        """取跨服务能力客户端（未注入时按来源不可用失败）。

        Returns:
            AssigneeCapabilityGateway: 能力客户端。

        Raises:
            AssigneeResolutionError: 未注入客户端（`assignee_source_unavailable`）。
        """
        if self._gateway is None:
            raise AssigneeResolutionError(ASSIGNEE_REASON_SOURCE_UNAVAILABLE, "审批人解析跨服务客户端未装配")
        return self._gateway

    def _ensure_limit(self, count: int) -> None:
        """校验候选 / 结果数量不超过单节点上限。

        Args:
            count: 候选数量。

        Raises:
            AssigneeResolutionError: 超过上限（`assignee_limit_exceeded`）。
        """
        if count > self._max_approvers:
            raise AssigneeResolutionError(
                ASSIGNEE_REASON_LIMIT_EXCEEDED,
                f"审批人数量超过上限：{count} > {self._max_approvers}",
            )

    async def _enabled_assignees(self, candidates: ConcurrentStableList[int]) -> ConcurrentStableList[TaskAssignee]:
        """经平台用户只读查询校验候选用户存在且启用，并按主键升序回带展示名。"""
        gateway = self._require_gateway()
        ids = _unique_sorted(candidates)
        page = await gateway.query_users(
            ids=ids,
            status="enabled",
            page=1,
            size=self._max_approvers,
        )
        if page.total > self._max_approvers:
            raise AssigneeResolutionError(
                ASSIGNEE_REASON_LIMIT_EXCEEDED,
                f"平台用户查询命中超过上限：{page.total}",
            )
        allowed: ConcurrentStableSet[int] = ConcurrentStableSet()
        for item in ids:
            allowed.add(item)
        by_id: ConcurrentStableDict[int, PlatformUser] = ConcurrentStableDict()
        for user in page.users:
            if user.user_id not in allowed or user.status != "enabled":
                continue
            if user.user_id not in by_id:
                by_id.set(user.user_id, user)
        if not by_id:
            raise AssigneeResolutionError(ASSIGNEE_REASON_MISSING, "候选审批人均不存在或已停用")
        result: ConcurrentStableList[TaskAssignee] = ConcurrentStableList()
        for user_id in sorted(by_id):
            user = by_id.get(user_id)
            if user is None:  # pragma: no cover - 由上面循环写入，不失效
                continue
            result.add(TaskAssignee(user_id=user.user_id, name=user.name))
        self._ensure_limit(len(result))
        return result

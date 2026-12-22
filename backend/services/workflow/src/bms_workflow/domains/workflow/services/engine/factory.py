"""真实工作流引擎插件提供者（`BaseWorkflowEngine` × `spiff`）与工厂登记。

- `SpiffWorkflowEngine`：能力域契约实现，三方法委托 `WorkflowEngineService`，`setup` / `aclose`
  管理专用线程池生命周期；
- `SpiffWorkflowEngineFactory`：从 `[workflow_engine].options` 构造选项、运行时、快照编解码器、
  专用线程池与编排服务（会话开启器读取应用 `engine_registry`，指标取 `app.state.metrics`）；
- `register_spiff_workflow_engine`：在服务 `configure_plugins` 钩子（注册表构建之前）登记工厂，
  同键重登记替换旧应用工厂（多应用同进程 / 注册表复位后重新绑定当前应用）。
"""

from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from typing import Any, cast

from fastapi import FastAPI

from bms_core.config.base import BaseConfigSource
from bms_core.config.http import HttpConfigSource
from bms_core.config.null import NullConfigSource
from bms_core.core.config import Settings
from bms_core.core.factory import BasePluginFactory
from bms_core.core.logging import get_logger
from bms_core.core.plugin import register_plugin, resolve_plugin
from bms_core.db.registry import EngineRegistry
from bms_core.db.session import DbSession, SessionFactory, session_scope
from bms_core.idempotency.base import IdempotencyStore
from bms_core.lock.base import BaseDistributedLock
from bms_core.metrics.base import BaseMetrics
from bms_core.outbox.base import BaseOutboxStore
from bms_core.servicecall.base import BaseServiceClient
from bms_core.workflow.base import (
    BaseWorkflowEngine,
    ProcessDefinition,
    ProcessInstance,
    WorkflowAction,
    WorkflowEventTriggerResultValue,
)
from bms_workflow.domains.workflow.services.assignee.clients import AssigneeCapabilityGateway
from bms_workflow.domains.workflow.services.engine.engine_service import (
    SessionOpener,
    WorkflowEngineService,
)
from bms_workflow.domains.workflow.services.engine.executor import AsyncThreadRunner
from bms_workflow.domains.workflow.services.engine.options import WorkflowEngineOptions
from bms_workflow.domains.workflow.services.engine.snapshot import SnapshotCodec
from bms_workflow.domains.workflow.services.engine.spiff_runtime import SpiffRuntime
from bms_workflow.domains.workflow.services.engine.timeout import WorkflowTimeoutPolicy
from bms_workflow.domains.workflow.services.event.service import WorkflowEventService
from bms_workflow.domains.workflow.services.service_task.builtin import default_service_task_registry
from bms_workflow.domains.workflow.services.service_task.executor import ServiceTaskExecutor

__all__ = [
    "SPIFF_PROVIDER_NAME",
    "SpiffWorkflowEngine",
    "SpiffWorkflowEngineFactory",
    "register_spiff_workflow_engine",
]

SPIFF_PROVIDER_NAME = "spiff"
"""真实工作流引擎插件实现名（`[workflow_engine].provider`）。"""

_LOGGER = get_logger("bms.workflow.engine")


def _session_opener(app: FastAPI) -> SessionOpener:
    """构造租户库会话开启器（每次调用按当前租户上下文打开新会话）。

    Args:
        app: 应用实例（运行期读取 `engine_registry` 与 `session_factory`）。

    Returns:
        SessionOpener: 会话开启器（异步上下文管理器）。
    """

    def open_session() -> AbstractAsyncContextManager[DbSession]:
        registry = cast("EngineRegistry", app.state.engine_registry)
        factory = cast("SessionFactory | None", getattr(app.state, "session_factory", None))
        return session_scope(registry, factory=factory)

    return open_session


class SpiffWorkflowEngine(BaseWorkflowEngine):
    """SpiffWorkflow 真实引擎提供者（同步引擎经专用线程池 + 超时运行）。"""

    plugin_name: str = SPIFF_PROVIDER_NAME

    def __init__(
        self,
        *,
        service: WorkflowEngineService,
        runner: AsyncThreadRunner,
        event_service: WorkflowEventService | None = None,
    ) -> None:
        """初始化提供者。

        Args:
            service: 工作流引擎编排服务。
            runner: 专用线程池执行器（生命周期随提供者 `setup` / `aclose`）。
            event_service: 事件驱动编排服务（缺省按编排服务构造无 Redis 回执实例）。
        """
        self._service = service
        self._runner = runner
        self._event_service = event_service if event_service is not None else WorkflowEventService(engine=service)

    async def setup(self) -> None:
        """创建专用线程池（插件装配期调用，幂等）。"""
        await self._runner.setup()

    async def aclose(self) -> None:
        """关闭专用线程池（资源回收期调用，幂等）。"""
        await self._runner.aclose()

    async def deploy(self, definition: ProcessDefinition) -> None:
        """部署流程定义（落 `wf_process`，不发事件）。

        Args:
            definition: 流程定义契约。
        """
        await self._service.deploy(definition)

    async def start(
        self,
        definition_key: str,
        *,
        business_type: str,
        business_id: str,
        variables: Any = None,
        idempotency_key: str | None = None,
        initiator_id: int | None = None,
        initiator_name: str | None = None,
    ) -> ProcessInstance:
        """启动流程实例。

        Args:
            definition_key: 流程标识。
            business_type: 业务类型。
            business_id: 业务单据标识。
            variables: 启动流程变量（可选）。
            idempotency_key: 启动幂等键（可选）。
            initiator_id: 发起人用户标识（可选）。
            initiator_name: 发起人展示名（可选）。

        Returns:
            ProcessInstance: 新实例契约投影。
        """
        return await self._service.start(
            definition_key,
            business_type=business_type,
            business_id=business_id,
            variables=variables,
            idempotency_key=idempotency_key,
            initiator_id=initiator_id,
            initiator_name=initiator_name,
        )

    async def complete_task(
        self,
        task_id: str,
        *,
        action: WorkflowAction,
        variables: Any = None,
        comment: str | None = None,
        attachments: Any = None,
        reject_mode: str | None = None,
        target_node_id: str | None = None,
        operator_id: int | None = None,
        idempotency_key: str | None = None,
    ) -> ProcessInstance:
        """完成审批任务（同意 / 驳回 / 评论 / 撤回兼容）。

        Args:
            task_id: 任务主键字符串。
            action: 审批动作。
            variables: 动作携带变量（可选）。
            comment: 审批意见 / 评论原文（可选）。
            attachments: 审批附件对象列表（可选）。
            reject_mode: 驳回去向（可选，缺省上一节点）。
            target_node_id: 驳回目标节点 ID（可选）。
            operator_id: 操作人用户标识（可选）。
            idempotency_key: 写接口幂等键（可选）。

        Returns:
            ProcessInstance: 操作后的实例契约投影。
        """
        return await self._service.complete_task(
            task_id,
            action=action,
            variables=variables,
            comment=comment,
            attachments=attachments,
            reject_mode=reject_mode,
            target_node_id=target_node_id,
            operator_id=operator_id,
            idempotency_key=idempotency_key,
        )

    async def withdraw_instance(
        self,
        instance_id: str,
        *,
        operator_id: int | None = None,
        comment: str | None = None,
        attachments: Any = None,
        idempotency_key: str | None = None,
    ) -> ProcessInstance:
        """撤回流程实例（仅发起人且实例运行中）。

        Args:
            instance_id: 实例主键字符串。
            operator_id: 操作人用户标识（可选）。
            comment: 撤回意见（可选）。
            attachments: 附件对象列表（可选）。
            idempotency_key: 写接口幂等键（可选）。

        Returns:
            ProcessInstance: 撤回后的实例契约投影。
        """
        return await self._service.withdraw_instance(
            instance_id,
            operator_id=operator_id,
            comment=comment,
            attachments=attachments,
            idempotency_key=idempotency_key,
        )

    async def transfer_task(
        self,
        task_id: str,
        *,
        target_user_id: int,
        comment: str | None = None,
        operator_id: int | None = None,
        idempotency_key: str | None = None,
    ) -> ProcessInstance:
        """转办待办任务（旧任务取消、同节点新建目标任务并留痕）。

        Args:
            task_id: 原任务主键字符串。
            target_user_id: 目标审批人用户标识。
            comment: 转办意见（可选）。
            operator_id: 操作人用户标识（可选）。
            idempotency_key: 写接口幂等键（可选）。

        Returns:
            ProcessInstance: 实例契约投影（不推进引擎）。
        """
        return await self._service.transfer_task(
            task_id,
            target_user_id=target_user_id,
            comment=comment,
            operator_id=operator_id,
            idempotency_key=idempotency_key,
        )

    async def abort_instance(
        self,
        instance_id: str,
        *,
        operator_id: int | None = None,
        comment: str | None = None,
        idempotency_key: str | None = None,
    ) -> ProcessInstance:
        """人工中止异常流程实例。

        Args:
            instance_id: 实例主键字符串。
            operator_id: 操作人用户标识（可选）。
            comment: 管理操作意见（可选）。
            idempotency_key: 写接口幂等键（可选）。

        Returns:
            ProcessInstance: 中止后的实例契约投影（`status="rejected"`）。
        """
        return await self._service.abort_instance(
            instance_id,
            operator_id=operator_id,
            comment=comment,
            idempotency_key=idempotency_key,
        )

    async def resume_instance(
        self,
        instance_id: str,
        *,
        operator_id: int | None = None,
        comment: str | None = None,
        idempotency_key: str | None = None,
    ) -> ProcessInstance:
        """人工恢复异常流程实例。

        Args:
            instance_id: 实例主键字符串。
            operator_id: 操作人用户标识（可选）。
            comment: 管理操作意见（可选）。
            idempotency_key: 写接口幂等键（可选）。

        Returns:
            ProcessInstance: 恢复后的实例契约投影（`status="running"` / `"finished"`）。
        """
        return await self._service.resume_instance(
            instance_id,
            operator_id=operator_id,
            comment=comment,
            idempotency_key=idempotency_key,
        )

    async def trigger_event(
        self,
        event_type: str,
        event_name: str,
        *,
        correlation_key: str | None = None,
        business_type: str | None = None,
        business_id: str | None = None,
        payload: Any = None,
        trigger_ref: str | None = None,
        idempotency_key: str | None = None,
    ) -> WorkflowEventTriggerResultValue:
        """内部事件触发（消息定向匹配 / 信号广播唤醒等待中的捕获事件）。

        Args:
            event_type: 事件类型（`message` / `signal`）。
            event_name: 事件名（BPMN 顶层消息 / 信号声明 name）。
            correlation_key: 关联键（消息自定义 / 业务关联键；可空）。
            business_type: 业务类型（与 business_id 成对时按业务绑定匹配消息）。
            business_id: 业务单据标识（与 business_type 成对时按业务绑定匹配消息）。
            payload: 事件负载（JSON 对象；可空）。
            trigger_ref: 外部触发引用（可空）。
            idempotency_key: 幂等键（可选）。

        Returns:
            WorkflowEventTriggerResultValue: 逐等待行结果摘要。
        """
        return await self._event_service.trigger_event(
            event_type,
            event_name,
            correlation_key=correlation_key,
            business_type=business_type,
            business_id=business_id,
            payload=payload,
            trigger_ref=trigger_ref,
            idempotency_key=idempotency_key,
        )


def _resolve_config_source(settings: Settings, service_client: BaseServiceClient) -> BaseConfigSource:
    """解析系统参数来源（供待办超时阈值读取）。

    provider 为空时回落 `HttpConfigSource`（平台配置内部契约）；插件解析失败回落 `NullConfigSource`
    （不启用超时，不阻断装配）；`HttpConfigSource` 自身不可达已降级空映射。

    Args:
        settings: 应用配置（取 `[config_source].provider`）。
        service_client: 服务间调用客户端。

    Returns:
        BaseConfigSource: 系统参数取数源。
    """
    provider = settings.config_source.provider
    if not provider:
        return HttpConfigSource(client=service_client)
    try:
        return cast(
            "BaseConfigSource",
            resolve_plugin(
                "config_source",
                provider,
                expected_version=BaseConfigSource.contract_version,
            ),
        )
    except Exception:
        _LOGGER.warning("workflow_config_source_unavailable", provider=provider)
        return NullConfigSource()


class SpiffWorkflowEngineFactory(BasePluginFactory[SpiffWorkflowEngine]):
    """真实工作流引擎插件工厂（`workflow_engine` × `spiff`）。"""

    plugin_key: str = "workflow_engine"
    plugin_name: str = SPIFF_PROVIDER_NAME

    def __init__(self, settings: Settings, app: FastAPI) -> None:
        """初始化工厂。

        Args:
            settings: 应用配置（读 `[workflow_engine].options`）。
            app: 应用实例（会话开启器与指标读取）。
        """
        self._settings = settings
        self._app = app

    def create(self, options: None = None) -> SpiffWorkflowEngine:
        """构造提供者实例。

        Args:
            options: 未使用（零参口径）。

        Returns:
            SpiffWorkflowEngine: 真实引擎提供者。
        """
        del options
        engine_options = WorkflowEngineOptions.from_selection(self._settings.workflow_engine.options)
        runner = AsyncThreadRunner(max_workers=engine_options.max_workers)
        metrics = cast("BaseMetrics | None", getattr(self._app.state, "metrics", None))
        outbox = cast(
            "BaseOutboxStore",
            resolve_plugin(
                "outbox_store",
                self._settings.outbox_store.provider,
                expected_version=BaseOutboxStore.contract_version,
            ),
        )
        idempotency = cast(
            "IdempotencyStore",
            resolve_plugin(
                "idempotency",
                self._settings.idempotency.provider,
                expected_version=IdempotencyStore.contract_version,
            ),
        )
        lock = cast(
            "BaseDistributedLock",
            resolve_plugin(
                "distributed_lock",
                self._settings.distributed_lock.provider,
                expected_version=BaseDistributedLock.contract_version,
            ),
        )
        service_client = cast(
            "BaseServiceClient",
            resolve_plugin(
                "service_client",
                self._settings.service_client.provider,
                expected_version=BaseServiceClient.contract_version,
            ),
        )
        from bms_workflow.domains.workflow.services.assignee.resolver import WorkflowAssigneeResolver

        gateway = AssigneeCapabilityGateway(client=service_client)
        service_tasks = ServiceTaskExecutor(
            registry=default_service_task_registry(),
            client=service_client,
            metrics=metrics,
        )
        timeout_policy = WorkflowTimeoutPolicy(_resolve_config_source(self._settings, service_client))
        service = WorkflowEngineService(
            sessions=_session_opener(self._app),
            runtime=SpiffRuntime(),
            codec=SnapshotCodec(),
            runner=runner,
            timeout_seconds=engine_options.timeout_seconds,
            assignee_resolver=WorkflowAssigneeResolver(gateway=gateway),
            capability_gateway=gateway,
            metrics=metrics,
            outbox=outbox,
            idempotency=idempotency,
            lock=lock,
            service_tasks=service_tasks,
            timeout_policy=timeout_policy,
        )
        event_service = WorkflowEventService(
            engine=service,
            idempotency=idempotency,
            max_matches=self._settings.workflow_options.event_trigger_max_matches,
        )
        return SpiffWorkflowEngine(service=service, runner=runner, event_service=event_service)


def register_spiff_workflow_engine(settings: Settings, app: FastAPI) -> None:
    """登记真实引擎提供者工厂到默认插件注册表（须在注册表构建前调用）。

    Args:
        settings: 应用配置。
        app: 应用实例。
    """
    register_plugin("workflow_engine", SPIFF_PROVIDER_NAME, SpiffWorkflowEngineFactory(settings, app))
    _LOGGER.info("workflow_engine_registered", provider=SPIFF_PROVIDER_NAME, service=settings.app.service)

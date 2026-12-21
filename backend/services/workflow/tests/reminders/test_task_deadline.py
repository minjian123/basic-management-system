"""待办截止时间计算与参数覆盖测试（Kiwi 3602，04_02）。

覆盖：
- 超时策略纯逻辑：节点 `day` / `hour` 优先、全局 `wf.task_timeout_days` 兜底、非法 / 缺失 / 不可用回落 0、
  30 秒进程内缓存与过期重读、`invalidate`、空来源；
- 配置来源解析：`provider` 为空回落 `HttpConfigSource`、解析失败回落 `NullConfigSource`、成功原样返回；
- 引擎物化：节点优先于全局、全局兜底与不启用、默认无策略不启用、转办沿用原 deadline、
  同意 / 驳回退回 / 恢复重建 / 事件推进新建按当时配置与全局阈值计算；
- 查询与详情下发：我的待办条目与实例详情节点 `deadline`（含未进入节点为空）；
- 系统档 HTTP 链路：平台默认全局 0 不启用、节点超时优先与查询 / 详情下发
  （全局非 0 与配置源策略由局部引擎与策略用例覆盖）。
"""

# pyright: reportPrivateUsage=false, reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.config.base import BaseConfigSource
from bms_core.config.http import HttpConfigSource
from bms_core.config.null import NullConfigSource
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.context import (
    reset_current_tenant_id,
    reset_current_user_id,
    set_current_tenant_id,
    set_current_user_id,
)
from bms_core.core.id import id_generator
from bms_core.core.roots import BaseFrameworkObject
from bms_core.db.session import DbSession
from bms_core.lock.null import NullDistributedLock
from bms_core.models.base import utc_now
from bms_core.outbox.store import SqlOutboxStore
from bms_core.workflow.base import ProcessDefinition, WorkflowAction
from bms_workflow.domains.workflow.models.instance import WfEventWait, WfInstanceNode
from bms_workflow.domains.workflow.models.task import WfTask
from bms_workflow.domains.workflow.repositories.event import WfEventWaitRepository
from bms_workflow.domains.workflow.repositories.instance import WfInstanceRepository
from bms_workflow.domains.workflow.repositories.task import WfTaskRepository
from bms_workflow.domains.workflow.schemas.instance import InstanceNodeItem
from bms_workflow.domains.workflow.services.assignee.clients import PlatformUser, PlatformUserPage
from bms_workflow.domains.workflow.services.assignee.config import NodeConfig
from bms_workflow.domains.workflow.services.engine import factory as factory_module
from bms_workflow.domains.workflow.services.engine.assignee import TaskAssignee
from bms_workflow.domains.workflow.services.engine.engine_service import WorkflowEngineService
from bms_workflow.domains.workflow.services.engine.executor import AsyncThreadRunner
from bms_workflow.domains.workflow.services.engine.snapshot import SnapshotCodec
from bms_workflow.domains.workflow.services.engine.spiff_runtime import SpiffRuntime
from bms_workflow.domains.workflow.services.engine.timeout import (
    TIMEOUT_DEFAULT_TTL_SECONDS,
    WorkflowTimeoutPolicy,
    compute_task_deadline,
)
from bms_workflow.domains.workflow.services.event.service import WorkflowEventService
from bms_workflow.domains.workflow.services.sequence.graph import parse_sequence_graph
from bms_workflow.domains.workflow.services.sequence.nodes import build_instance_nodes
from tests_support.service_cases import ServiceUnitCase, WorkflowCase, WorkflowDbCase
from tests_support.shared_access import shared_session, shared_tenant_url

pytestmark = [pytest.mark.kiwi_id(3602), pytest.mark.xdist_group("wf-task-timeout-config")]

_API = "/api/v1/wf"
_PROCESSES = _API + "/processes"
_HEAD = (
    '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:bms="http://bms.local/schema/bpmn" '
    'id="D1" targetNamespace="http://bms.local/bpmn">'
)


def _task_attrs(assignee: int | str = 1001, *, timeout_value: str | None = None, unit: str | None = None) -> str:
    """用户任务扩展属性（可选节点超时）。"""
    attrs = f' bms:assigneeSource="user" bms:assigneeValue="{assignee}" bms:multiRule="any"'
    if timeout_value is not None and unit is not None:
        attrs += f' bms:timeoutValue="{timeout_value}" bms:timeoutUnit="{unit}"'
    return attrs


def _single_xml(
    name: str = "截止时间单节点",
    *,
    assignee: int | str = 1001,
    timeout_value: str | None = None,
    unit: str | None = None,
) -> str:
    """单用户任务流程。"""
    return (
        _HEAD + f'<bpmn:process id="p_deadline_single" name="{name}" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        f'<bpmn:userTask id="only" name="唯一审批"{_task_attrs(assignee, timeout_value=timeout_value, unit=unit)}/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="only"/>'
        '<bpmn:sequenceFlow id="f2" sourceRef="only" targetRef="end"/>'
        "</bpmn:process></bpmn:definitions>"
    )


def _two_step_xml(
    name: str = "截止时间两步",
    *,
    assignee: int | str = 1001,
    first_timeout: tuple[str, str] | None = None,
    second_timeout: tuple[str, str] | None = None,
) -> str:
    """两用户任务顺序流程（可选各自节点超时）。"""
    first_attrs = _task_attrs(
        assignee,
        timeout_value=first_timeout[0] if first_timeout is not None else None,
        unit=first_timeout[1] if first_timeout is not None else None,
    )
    second_attrs = _task_attrs(
        assignee,
        timeout_value=second_timeout[0] if second_timeout is not None else None,
        unit=second_timeout[1] if second_timeout is not None else None,
    )
    return (
        _HEAD + f'<bpmn:process id="p_deadline_two" name="{name}" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        f'<bpmn:userTask id="first" name="第一步"{first_attrs}/>'
        f'<bpmn:userTask id="second" name="第二步"{second_attrs}/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="first"/>'
        '<bpmn:sequenceFlow id="f2" sourceRef="first" targetRef="second"/>'
        '<bpmn:sequenceFlow id="f3" sourceRef="second" targetRef="end"/>'
        "</bpmn:process></bpmn:definitions>"
    )


def _timer_xml(assignee: int | str = 1001) -> str:
    """用户任务 → 到期定时中间捕获 → 带节点超时的后续审批。"""
    timer = (
        '<bpmn:timerEventDefinition><bpmn:timeDate>"2099-01-01T00:00:00Z"</bpmn:timeDate></bpmn:timerEventDefinition>'
    )
    return (
        _HEAD + '<bpmn:process id="p_deadline_timer" name="定时后审批" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        f'<bpmn:userTask id="apply" name="申请"{_task_attrs(assignee)}/>'
        f'<bpmn:intermediateCatchEvent id="wait_timer" name="等待定时">{timer}</bpmn:intermediateCatchEvent>'
        f'<bpmn:userTask id="after" name="定时后审批"{_task_attrs(assignee, timeout_value="8", unit="hour")}/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="apply"/>'
        '<bpmn:sequenceFlow id="f2" sourceRef="apply" targetRef="wait_timer"/>'
        '<bpmn:sequenceFlow id="f3" sourceRef="wait_timer" targetRef="after"/>'
        '<bpmn:sequenceFlow id="f4" sourceRef="after" targetRef="end"/>'
        "</bpmn:process></bpmn:definitions>"
    )


def _parse_dt(value: str) -> datetime:
    """解析接口返回的 ISO 时间文本为 naive UTC。"""
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is not None:
        return parsed.astimezone(UTC).replace(tzinfo=None)
    return parsed


def _close(actual: datetime, *, base: datetime, delta: timedelta) -> bool:
    """断言时间差在容差内（允许秒级时钟漂移与序列化截断）。"""
    return abs((actual - base) - delta) <= timedelta(seconds=15)


class _MapSource(BaseConfigSource):
    """可配置值 / 异常的系统参数取数替身（记录调用次数）。"""

    auto_register = False

    def __init__(
        self,
        values: ConcurrentStableDict[str, str] | None = None,
        *,
        error: Exception | None = None,
    ) -> None:
        self.values = values if values is not None else ConcurrentStableDict()
        self.error = error
        self.calls = 0

    async def get_many(self, keys: ConcurrentStableList[str]) -> ConcurrentStableDict[str, str]:
        """按 key 命中返回；配置了异常则抛出。"""
        self.calls += 1
        if self.error is not None:
            raise self.error
        return ConcurrentStableDict({key: self.values[key] for key in keys if key in self.values})


class _Clock(BaseFrameworkObject):
    """可推进 UTC 时钟替身。"""

    def __init__(self, start: datetime | None = None) -> None:
        self.now = start if start is not None else utc_now()

    def __call__(self) -> datetime:
        return self.now


class _FixedAssigneeResolver(BaseFrameworkObject):
    """固定审批人解析器替身。"""

    def __init__(self, user_id: int) -> None:
        self.user_id = user_id

    async def resolve(self, context: Any) -> ConcurrentStableList[TaskAssignee]:
        del context
        return ConcurrentStableList((TaskAssignee(user_id=self.user_id, name="审批人"),))


class _Gateway(BaseFrameworkObject):
    """用户查询能力替身（转办目标校验用）。"""

    def __init__(self, user_id: int, name: str = "目标审批人") -> None:
        self.user_id = user_id
        self.name = name

    async def query_users(self, **kwargs: Any) -> PlatformUserPage:
        del kwargs
        return PlatformUserPage(
            users=ConcurrentStableList((PlatformUser(user_id=self.user_id, name=self.name),)), total=1
        )


@contextlib.asynccontextmanager
async def _open_session() -> AsyncGenerator[DbSession]:
    """测试用服务会话开启器：按共享租户库开新连接。"""
    async with shared_session(shared_tenant_url(), read_only=False) as session:
        yield cast("DbSession", session)


class TestTimeoutPolicyPure(ServiceUnitCase):
    """超时策略纯逻辑：截止时间计算、参数解析、缓存与配置来源解析。"""

    def test_compute_task_deadline_node_priority_and_global_fallback(self) -> None:
        """节点 day / hour 优先；无节点用全局天数；非法节点原文回落全局；均无则不启用。"""
        now = datetime(2026, 12, 21, 8, 0, 0)
        hour_node = NodeConfig(timeout_value="2", timeout_unit="hour")
        day_node = NodeConfig(timeout_value="3", timeout_unit="day")
        no_node = NodeConfig()
        bad_value = NodeConfig(timeout_value="abc", timeout_unit="day")
        zero_value = NodeConfig(timeout_value="0", timeout_unit="day")
        bad_unit = NodeConfig(timeout_value="2", timeout_unit="week")

        assert compute_task_deadline(hour_node, now=now, global_timeout_days=5) == now + timedelta(hours=2)
        assert compute_task_deadline(day_node, now=now, global_timeout_days=5) == now + timedelta(days=3)
        assert compute_task_deadline(no_node, now=now, global_timeout_days=4) == now + timedelta(days=4)
        assert compute_task_deadline(no_node, now=now, global_timeout_days=0) is None
        assert compute_task_deadline(bad_value, now=now, global_timeout_days=2) == now + timedelta(days=2)
        assert compute_task_deadline(zero_value, now=now, global_timeout_days=2) == now + timedelta(days=2)
        assert compute_task_deadline(bad_unit, now=now, global_timeout_days=2) == now + timedelta(days=2)
        assert compute_task_deadline(no_node, now=now, global_timeout_days=-1) is None

    async def test_policy_parse_cache_expiry_and_degrade(self) -> None:
        """策略：正整数解析、0 / 非法 / 空白 / 负数回落 0、缓存命中与过期重读、异常降级、空源与失效。"""
        clock = _Clock(datetime(2026, 12, 21, 8, 0, 0))
        source = _MapSource(ConcurrentStableDict({"wf.task_timeout_days": "3"}))
        policy = WorkflowTimeoutPolicy(source, clock=clock)
        assert TIMEOUT_DEFAULT_TTL_SECONDS == 30
        assert await policy.global_timeout_days() == 3
        assert source.calls == 1
        clock.now = clock.now + timedelta(seconds=29)
        assert await policy.global_timeout_days() == 3
        assert source.calls == 1
        source.values.set("wf.task_timeout_days", "0")
        clock.now = clock.now + timedelta(seconds=2)
        assert await policy.global_timeout_days() == 0
        assert source.calls == 2
        policy.invalidate()
        source.values.set("wf.task_timeout_days", " 7 ")
        assert await policy.global_timeout_days() == 7
        assert source.calls == 3

        for raw in ("", "abc", "-2", "0", "1.5"):
            source.values.set("wf.task_timeout_days", raw)
            policy.invalidate()
            assert await policy.global_timeout_days() == 0

        failing = WorkflowTimeoutPolicy(_MapSource(error=RuntimeError("config down")), ttl_seconds=0)
        assert await failing.global_timeout_days() == 0
        assert await WorkflowTimeoutPolicy(None).global_timeout_days() == 0
        no_cache = _MapSource(ConcurrentStableDict({"wf.task_timeout_days": "2"}))
        zero_ttl = WorkflowTimeoutPolicy(no_cache, ttl_seconds=0)
        assert await zero_ttl.global_timeout_days() == 2
        assert await zero_ttl.global_timeout_days() == 2
        assert no_cache.calls == 2

    def test_resolve_config_source_branches(self) -> None:
        """配置来源解析：provider 空回落 Http、成功原样返回、失败回落 Null。"""
        client = cast("Any", SimpleNamespace())
        empty_settings = cast("Any", SimpleNamespace(config_source=SimpleNamespace(provider="")))
        assert isinstance(factory_module._resolve_config_source(empty_settings, client), HttpConfigSource)

        sentinel = cast("Any", SimpleNamespace(provider="sentinel"))
        custom_settings = cast("Any", SimpleNamespace(config_source=SimpleNamespace(provider="sql")))

        def _resolved(*args: Any, **kwargs: Any) -> Any:
            del args, kwargs
            return sentinel

        self.monkeypatch.setattr(factory_module, "resolve_plugin", _resolved)
        assert factory_module._resolve_config_source(custom_settings, client) is sentinel

        def _broken(*args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("plugin missing")

        self.monkeypatch.setattr(factory_module, "resolve_plugin", _broken)
        assert isinstance(factory_module._resolve_config_source(custom_settings, client), NullConfigSource)


class TestBuildInstanceNodesDeadline(ServiceUnitCase):
    """节点序列带截止时间：已进入节点、未进入节点与定义未覆盖人工节点。"""

    def test_nodes_deadline_mapping_and_default(self) -> None:
        """提供映射时进入节点 / 遗留节点带 deadline，未进入节点为空；不提供映射恒为空。"""
        graph = parse_sequence_graph(_two_step_xml())
        entered_id = id_generator.next_id()
        leftover_id = id_generator.next_id()
        instance_id = id_generator.next_id()
        now = datetime(2026, 12, 21, 8, 0, 0)
        deadline = now + timedelta(hours=4)
        other_deadline = now + timedelta(days=1)
        entered = WfInstanceNode(
            id=entered_id,
            instance_id=instance_id,
            node_id="first",
            node_name="第一步",
            node_type="userTask",
            occurrence=1,
            sequence_no=1,
            status="active",
            sign_type="any",
            signed_total=1,
            signed_done=0,
            assignees=ConcurrentStableList(),
            rejected_target_node_id=None,
            entered_at=now,
            completed_at=None,
        )
        leftover = WfInstanceNode(
            id=leftover_id,
            instance_id=instance_id,
            node_id="extra",
            node_name="遗留人工节点",
            node_type="manualTask",
            occurrence=1,
            sequence_no=2,
            status="done",
            sign_type="any",
            signed_total=0,
            signed_done=0,
            assignees=ConcurrentStableList(),
            rejected_target_node_id=None,
            entered_at=now,
            completed_at=now,
        )
        rows = ConcurrentStableList((entered, leftover))
        deadlines: ConcurrentStableDict[int, datetime] = ConcurrentStableDict()
        deadlines.set(entered_id, deadline)
        deadlines.set(leftover_id, other_deadline)
        items = build_instance_nodes(graph, rows, ConcurrentStableDict(), task_deadlines=deadlines)
        by_node: ConcurrentStableDict[str, InstanceNodeItem] = ConcurrentStableDict(
            (item.node_id, item) for item in items
        )
        assert by_node["first"].deadline == deadline
        assert by_node["second"].status == "pending" and by_node["second"].deadline is None
        assert by_node["extra"].deadline == other_deadline

        plain = build_instance_nodes(graph, rows, ConcurrentStableDict())
        plain_by_node: ConcurrentStableDict[str, InstanceNodeItem] = ConcurrentStableDict(
            (item.node_id, item) for item in plain
        )
        assert plain_by_node["first"].deadline is None and plain_by_node["extra"].deadline is None


class _EngineCase(WorkflowDbCase):
    """引擎物化用例基类：固定用户 / 租户上下文与引擎构造助手。"""

    async def setup_layer(self) -> None:
        await super().setup_layer()
        self._runners: ConcurrentStableList[AsyncThreadRunner] = ConcurrentStableList()
        self._user_token = set_current_user_id(self.user_id())
        self._tenant_token = set_current_tenant_id("1001")

    async def cleanup_layer(self) -> None:
        reset_current_user_id(self._user_token)
        reset_current_tenant_id(self._tenant_token)
        for runner in self._runners.to_list():
            await runner.aclose()
        await super().cleanup_layer()

    def _engine(
        self,
        *,
        policy: WorkflowTimeoutPolicy | None = None,
        gateway: Any = None,
    ) -> WorkflowEngineService:
        runner = AsyncThreadRunner(max_workers=2)
        self._runners.add(runner)
        return WorkflowEngineService(
            sessions=_open_session,
            runtime=SpiffRuntime(),
            codec=SnapshotCodec(),
            runner=runner,
            timeout_seconds=10.0,
            assignee_resolver=cast("Any", _FixedAssigneeResolver(self.user_id())),
            capability_gateway=gateway,
            outbox=SqlOutboxStore(),
            lock=NullDistributedLock(),
            timeout_policy=policy,
        )

    def _policy(self, raw: str | None = "3", *, ttl: int = 30) -> WorkflowTimeoutPolicy:
        values: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        if raw is not None:
            values.set("wf.task_timeout_days", raw)
        return WorkflowTimeoutPolicy(_MapSource(values), ttl_seconds=ttl)

    async def _deploy(self, service: WorkflowEngineService, suffix: str, xml: str) -> str:
        key = self.slug(suffix)
        await service.deploy(ProcessDefinition(definition_key=key, bpmn_xml=xml))
        return key

    async def _start(self, service: WorkflowEngineService, key: str, suffix: str) -> int:
        started = await service.start(key, business_type="apply", business_id=self.slug(suffix))
        return int(started.process_id)

    async def _pending(self, instance_id: int) -> ConcurrentStableList[WfTask]:
        async with _open_session() as session:
            return ConcurrentStableList(await WfTaskRepository(session).list_pending_for_instance(instance_id))


class TestDeadlineMaterialization(_EngineCase):
    """引擎物化截止时间：节点优先、全局兜底、不启用、转办沿用与重建计算。"""

    async def test_node_timeout_priority_over_global_days(self) -> None:
        """节点小时 / 天优先于全局天数；无节点超时走全局天数；0 / 非法 / 源异常不启用。"""
        uid = self.user_id()
        engine = self._engine(policy=self._policy("5"))
        key_hour = await self._deploy(
            engine, "dl_hour", _single_xml("小时节点", assignee=uid, timeout_value="2", unit="hour")
        )
        hour_instance = await self._start(engine, key_hour, "biz_hour")
        hour_task = (await self._pending(hour_instance))[0]
        assert hour_task.deadline is not None and hour_task.created_at is not None
        assert abs((hour_task.deadline - hour_task.created_at) - timedelta(hours=2)) <= timedelta(seconds=10)

        key_day = await self._deploy(
            engine, "dl_day", _single_xml("天节点", assignee=uid, timeout_value="1", unit="day")
        )
        day_instance = await self._start(engine, key_day, "biz_day")
        day_task = (await self._pending(day_instance))[0]
        assert day_task.deadline is not None and day_task.created_at is not None
        assert abs((day_task.deadline - day_task.created_at) - timedelta(days=1)) <= timedelta(seconds=10)

        key_global = await self._deploy(engine, "dl_global", _single_xml("全局兜底", assignee=uid))
        global_instance = await self._start(engine, key_global, "biz_global")
        global_task = (await self._pending(global_instance))[0]
        assert global_task.deadline is not None and global_task.created_at is not None
        assert abs((global_task.deadline - global_task.created_at) - timedelta(days=5)) <= timedelta(seconds=10)

        zero_engine = self._engine(policy=self._policy("0", ttl=0))
        key_node = await self._deploy(
            zero_engine,
            "dl_hour_zero_global",
            _single_xml("零值节点优先", assignee=uid, timeout_value="2", unit="hour"),
        )
        node_instance = await self._start(zero_engine, key_node, "biz_hour_zero_global")
        node_task = (await self._pending(node_instance))[0]
        assert node_task.deadline is not None and node_task.created_at is not None
        assert abs((node_task.deadline - node_task.created_at) - timedelta(hours=2)) <= timedelta(seconds=10)

        for suffix, policy in (
            ("zero", self._policy("0", ttl=0)),
            ("bad", self._policy("abc", ttl=0)),
            ("missing", self._policy(None, ttl=0)),
            ("error", WorkflowTimeoutPolicy(_MapSource(error=RuntimeError("down")), ttl_seconds=0)),
            ("none", None),
        ):
            disabled = self._engine(policy=policy)
            key = await self._deploy(disabled, f"dl_off_{suffix}", _single_xml(f"不启用{suffix}", assignee=uid))
            instance_id = await self._start(disabled, key, f"biz_off_{suffix}")
            assert (await self._pending(instance_id))[0].deadline is None

    async def test_policy_default_none_resolves_zero(self) -> None:
        """未注入策略时 `resolve_global_timeout_days` 返回 0（不启用）；注入后返回策略值。"""
        engine = self._engine(policy=None)
        assert await engine.resolve_global_timeout_days() == 0
        with_policy = self._engine(policy=self._policy("4", ttl=0))
        assert await with_policy.resolve_global_timeout_days() == 4

    async def test_transfer_reuses_original_deadline(self) -> None:
        """转办新任务沿用原任务 deadline（不按目标或当前参数重算）。"""
        uid = self.user_id()
        target = uid + 1
        gateway = _Gateway(target)
        engine = self._engine(policy=self._policy("5"), gateway=cast("Any", gateway))
        key = await self._deploy(
            engine, "dl_transfer", _single_xml("转办沿用", assignee=uid, timeout_value="2", unit="hour")
        )
        instance_id = await self._start(engine, key, "biz_transfer")
        original = (await self._pending(instance_id))[0]
        assert original.deadline is not None
        await engine.transfer_task(str(int(original.id)), target_user_id=target, operator_id=uid)
        pending = await self._pending(instance_id)
        assert len(pending) == 1
        transferred = pending[0]
        assert int(transferred.assignee_id) == target
        assert transferred.deadline == original.deadline

    async def test_approve_reject_and_resume_rebuild_deadline(self) -> None:
        """同意推进 / 驳回退回 / 恢复重建新建待办按当时节点配置与全局参数计算。"""
        uid = self.user_id()
        engine = self._engine(policy=self._policy("3"))
        key = await self._deploy(
            engine,
            "dl_two",
            _two_step_xml("两步重算", assignee=uid, first_timeout=("1", "day"), second_timeout=None),
        )
        instance_id = await self._start(engine, key, "biz_two")
        first_task = (await self._pending(instance_id))[0]
        assert first_task.deadline is not None and first_task.created_at is not None
        assert abs((first_task.deadline - first_task.created_at) - timedelta(days=1)) <= timedelta(seconds=10)

        await engine.complete_task(str(int(first_task.id)), action=WorkflowAction.APPROVE, operator_id=uid)
        second_task = (await self._pending(instance_id))[0]
        assert second_task.id != first_task.id
        assert second_task.deadline is not None and second_task.created_at is not None
        assert abs((second_task.deadline - second_task.created_at) - timedelta(days=3)) <= timedelta(seconds=10)

        await engine.complete_task(
            str(int(second_task.id)),
            action=WorkflowAction.REJECT,
            reject_mode="node",
            target_node_id="first",
            comment="退回第一步",
            operator_id=uid,
        )
        rebuilt = (await self._pending(instance_id))[0]
        assert rebuilt.id != second_task.id
        assert rebuilt.deadline is not None and rebuilt.created_at is not None
        assert abs((rebuilt.deadline - rebuilt.created_at) - timedelta(days=1)) <= timedelta(seconds=10)

        async with _open_session() as session, session.begin():
            await WfInstanceRepository(session).update(
                instance_id, status="abnormal", abnormal_reason="engine_error: test"
            )
            await WfTaskRepository(session).update_if_pending(
                int(rebuilt.id), values=ConcurrentStableDict({"status": "canceled"})
            )
        await engine.resume_instance(str(instance_id), operator_id=uid)
        resumed = (await self._pending(instance_id))[0]
        assert resumed.id != rebuilt.id
        assert resumed.deadline is not None and resumed.created_at is not None
        assert abs((resumed.deadline - resumed.created_at) - timedelta(days=1)) <= timedelta(seconds=10)

    async def test_event_advance_new_task_gets_deadline(self) -> None:
        """事件推进新建待办按节点配置计算 deadline（定时等待触发后续审批节点）。"""
        uid = self.user_id()
        tracked: ConcurrentStableSet[int] = ConcurrentStableSet()
        original_due = WfEventWaitRepository.list_due_timers
        original_terminal = WfEventWaitRepository.list_terminal_before

        async def scoped_due(repo: WfEventWaitRepository, now: datetime, *, limit: int) -> ConcurrentStableList[Any]:
            if not tracked:
                return ConcurrentStableList()
            rows = await original_due(repo, now, limit=max(100_000, limit))
            scoped: ConcurrentStableList[Any] = ConcurrentStableList()
            for row in rows:
                if int(row.instance_id) in tracked:
                    scoped.add(row)
                    if len(scoped) >= limit:
                        break
            return scoped

        async def scoped_terminal(
            repo: WfEventWaitRepository, cutoff: datetime, *, limit: int
        ) -> ConcurrentStableList[Any]:
            if not tracked:
                return ConcurrentStableList()
            rows = await original_terminal(repo, cutoff, limit=max(100_000, limit))
            scoped: ConcurrentStableList[Any] = ConcurrentStableList()
            for row in rows:
                if int(row.instance_id) in tracked:
                    scoped.add(row)
                    if len(scoped) >= limit:
                        break
            return scoped

        self.monkeypatch.setattr(WfEventWaitRepository, "list_due_timers", scoped_due)
        self.monkeypatch.setattr(WfEventWaitRepository, "list_terminal_before", scoped_terminal)
        engine = self._engine(policy=self._policy("2"))
        key = await self._deploy(engine, "dl_timer", _timer_xml(uid))
        instance_id = await self._start(engine, key, "biz_timer")
        tracked.add(instance_id)
        apply_task = (await self._pending(instance_id))[0]
        await engine.complete_task(str(int(apply_task.id)), action=WorkflowAction.APPROVE, operator_id=uid)
        assert len(await self._pending(instance_id)) == 0
        async with _open_session() as session, session.begin():
            wait_repo = WfEventWaitRepository(session)
            waits = await wait_repo.list_waiting_for_instance(instance_id)
            assert len(waits) == 1
            updated = await wait_repo.update_where(
                ConcurrentStableList((WfEventWait.id == int(waits[0].id), WfEventWait.status == "waiting")),
                values=ConcurrentStableDict({"due_at": utc_now() - timedelta(minutes=1)}),
            )
            assert updated == 1
        events = WorkflowEventService(engine=engine, max_matches=200)
        summary = await events.scan_due_timers(job_ref=self.slug("scan"), limit=50, retention_days=30)
        assert summary.triggered >= 1
        after_tasks = await self._pending(instance_id)
        assert len(after_tasks) == 1
        after_task = after_tasks[0]
        assert after_task.node_id == "after"
        assert after_task.deadline is not None and after_task.created_at is not None
        assert abs((after_task.deadline - after_task.created_at) - timedelta(hours=8)) <= timedelta(seconds=10)

    async def test_deadlines_by_node_instance_aggregation(self) -> None:
        """仓储聚合：按节点实例取非空 deadline。"""
        uid = self.user_id()
        engine = self._engine(policy=self._policy("1"))
        key = await self._deploy(engine, "dl_agg", _single_xml("聚合", assignee=uid, timeout_value="4", unit="hour"))
        instance_id = await self._start(engine, key, "biz_agg")
        task = (await self._pending(instance_id))[0]
        async with _open_session() as session:
            mapping = await WfTaskRepository(session).deadlines_by_node_instance(instance_id)
        assert mapping.get(int(task.node_instance_id)) == task.deadline


class TestDeadlineHttp(WorkflowCase):
    """系统档 HTTP：默认全局 0 不启用；节点超时优先；待办与详情节点下发 deadline，未进入节点为空。"""

    async def _post(self, path: str, *, idem: str, **kwargs: Any) -> Any:
        kwargs["headers"] = {"Idempotency-Key": idem}
        return await self.http.post(path, **kwargs)

    async def _publish(self, key: str, xml: str) -> None:
        saved = await self._post(_PROCESSES, idem=f"save-{key}", json={"definition_key": key, "bpmn_xml": xml})
        self.assert_no_error(saved)
        deployed = await self._post(f"{_PROCESSES}/{key}/deploy", idem=f"deploy-{key}")
        self.assert_no_error(deployed)

    async def _start(self, key: str, biz: str, *, business_type: str) -> int:
        started = await self._post(
            _API + "/instances",
            idem=f"start-{biz}",
            json={
                "definition_key": key,
                "business_type": business_type,
                "business_id": biz,
                "initiator_name": "截止时间发起人",
            },
        )
        self.assert_no_error(started)
        return int(started.json()["data"]["id"])

    async def _todo(self, btype: str) -> ConcurrentStableList[ConcurrentStableDict[str, Any]]:
        response = await self.http.get(f"{_API}/tasks/todo", params={"business_type": btype})
        self.assert_no_error(response)
        rows = cast("list[dict[str, Any]]", response.json()["data"]["list"])
        return ConcurrentStableList(ConcurrentStableDict(row) for row in rows)

    async def test_node_deadline_on_todo_and_detail_with_disabled_global(self) -> None:
        """默认全局 0 不启用；节点 3 小时 / 1 天优先计算；待办与详情节点下发 deadline，未进入节点为空。"""
        btype = self.slug("dl_type")
        key_off = self.slug("dl_http_off")
        await self._publish(key_off, _two_step_xml("默认不启用"))
        off_instance = await self._start(key_off, self.slug("dl_biz_off"), business_type=btype)
        off_items = [item for item in await self._todo(btype) if int(item["instance_id"]) == off_instance]
        assert len(off_items) == 1 and off_items[0]["deadline"] is None
        off_detail = await self.http.get(f"{_API}/instances/{off_instance}")
        self.assert_no_error(off_detail)
        off_nodes = cast("list[dict[str, Any]]", off_detail.json()["data"]["nodes"])
        assert all(node["deadline"] is None for node in off_nodes)

        key_two = self.slug("dl_http_two")
        await self._publish(key_two, _two_step_xml("节点小时两步", first_timeout=("3", "hour"), second_timeout=None))
        two_instance = await self._start(key_two, self.slug("dl_biz_two"), business_type=btype)
        items = [item for item in await self._todo(btype) if int(item["instance_id"]) == two_instance]
        assert len(items) == 1
        item = items[0]
        assert item["deadline"] is not None and item["created_at"]
        deadline = _parse_dt(str(item["deadline"]))
        created = _parse_dt(str(item["created_at"]))
        assert _close(deadline, base=created, delta=timedelta(hours=3))

        detail = await self.http.get(f"{_API}/instances/{two_instance}")
        self.assert_no_error(detail)
        nodes = cast("list[dict[str, Any]]", detail.json()["data"]["nodes"])
        first_node = next(node for node in nodes if node["node_id"] == "first")
        second_node = next(node for node in nodes if node["node_id"] == "second")
        assert first_node["deadline"] is not None and _parse_dt(str(first_node["deadline"])) == deadline
        assert second_node["status"] == "pending" and second_node["deadline"] is None

        key_day = self.slug("dl_http_day")
        await self._publish(key_day, _single_xml("节点天", timeout_value="1", unit="day"))
        day_instance = await self._start(key_day, self.slug("dl_biz_day"), business_type=btype)
        day_item = next(item for item in await self._todo(btype) if int(item["instance_id"]) == day_instance)
        assert day_item["deadline"] is not None and day_item["created_at"]
        day_deadline = _parse_dt(str(day_item["deadline"]))
        day_created = _parse_dt(str(day_item["created_at"]))
        assert _close(day_deadline, base=day_created, delta=timedelta(days=1))

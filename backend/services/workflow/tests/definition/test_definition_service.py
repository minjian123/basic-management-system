"""流程定义草稿保存、发布与版本保护服务语义（Kiwi 3569）。

覆盖：
- 草稿保存（同键单草稿覆盖不增版本、`max+1` 含软删不复用、名称 / 备注归一）；
- 保存 / 发布预解析校验（空 / 超 60000 字节 / 解析失败 60006、超时 60009、不写库）；
- 发布（原地 `draft → published`、同事务 `wf.process.deployed` 发件箱事件、无草稿已发布幂等、
  下架无草稿状态冲突、再次发布预解析、名称回填）；
- 详情 / 历史只读查询与列表筛选分页排序；
- 下架（幂等、草稿不可下架、不改实例与快照）；
- 删除保护（被任意状态未删实例引用 60007、未引用任意状态软删、重复删除幂等、版本号不复用）；
- 并发冲突（锁拒绝、草稿版本变化、条件更新 0 行、唯一约束异常）统一 60010 回滚；
- 校验器装配资源、选项复用、超时映射与 `configure_service` 注入。
"""

# pyright: reportPrivateUsage=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

import contextlib
import threading
from collections.abc import AsyncGenerator, Awaitable, Callable
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.context import reset_current_user_id, set_current_user_id
from bms_core.core.exceptions import ConcurrentConflictError, ParamError
from bms_core.core.resources import ResourceManager
from bms_core.core.roots import BaseFrameworkObject
from bms_core.db.session import DbSession
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.lock.null import NullDistributedLock
from bms_core.models.base import utc_now
from bms_core.models.outbox import SysOutbox
from bms_core.outbox.base import BaseOutboxStore
from bms_core.outbox.store import SqlOutboxStore
from bms_core.schemas.pagination import BasePageQuery
from bms_core.workflow.errors import (
    WorkflowDefinitionInvalidError,
    WorkflowDefinitionNotFoundError,
    WorkflowDefinitionReferencedError,
    WorkflowDefinitionStateError,
    WorkflowEngineError,
)
from bms_workflow.domains.workflow.models.process import WfProcess
from bms_workflow.domains.workflow.repositories.instance import WfInstanceRepository
from bms_workflow.domains.workflow.repositories.process import WfProcessRepository
from bms_workflow.domains.workflow.schemas.process import ProcessDefinitionSaveRequest
from bms_workflow.domains.workflow.services.definition.service import ProcessDefinitionService
from bms_workflow.domains.workflow.services.definition.validator import (
    MAX_BPMN_XML_BYTES,
    DefinitionValidationResource,
    DefinitionValidator,
    get_definition_validator,
)
from bms_workflow.domains.workflow.services.engine.executor import AsyncThreadRunner
from bms_workflow.domains.workflow.services.engine.spiff_runtime import ParsedDefinition, SpiffRuntime
from bms_workflow.main import ApplicationFactory
from tests_support.service_cases import ServiceUnitCase, WorkflowDbCase
from tests_support.shared_access import shared_session, shared_tenant_url

pytestmark = pytest.mark.kiwi_id(3569)

_BPMN_HEAD = (
    '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:bms="http://bms.local/schema/bpmn" '
    'id="D1" targetNamespace="http://bms.local/bpmn">'
)
_BMS_USER_TASK_ATTRS = ' bms:assigneeSource="subject-chain" bms:assigneeValue="dept-manager" bms:multiRule="any"'
_BPMN_TAIL = "</bpmn:definitions>"


def _seq_xml(name: str = "请假审批") -> str:
    """顺序两用户任务流程 XML。"""
    return (
        _BPMN_HEAD + f'<bpmn:process id="p_seq" name="{name}" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        f'<bpmn:userTask id="first" name="第一步"{_BMS_USER_TASK_ATTRS}/>'
        f'<bpmn:userTask id="second" name="第二步"{_BMS_USER_TASK_ATTRS}/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="first"/>'
        '<bpmn:sequenceFlow id="f2" sourceRef="first" targetRef="second"/>'
        '<bpmn:sequenceFlow id="f3" sourceRef="second" targetRef="end"/>'
        "</bpmn:process>" + _BPMN_TAIL
    )


def _other_xml(name: str = "报销审批") -> str:
    """另一份顺序流程 XML（节点标识不同，便于断言版本内容）。"""
    return (
        _BPMN_HEAD + f'<bpmn:process id="p_other" name="{name}" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        f'<bpmn:userTask id="only" name="财务审批"{_BMS_USER_TASK_ATTRS}/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="g1" sourceRef="start" targetRef="only"/>'
        '<bpmn:sequenceFlow id="g2" sourceRef="only" targetRef="end"/>'
        "</bpmn:process>" + _BPMN_TAIL
    )


class _StaticValidator(BaseFrameworkObject):
    """固定返回解析结果的校验器替身（可按需先执行异步钩子）。"""

    def __init__(
        self,
        parsed: ParsedDefinition,
        hook: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        self._parsed = parsed
        self._hook = hook

    async def validate(
        self,
        bpmn_xml: str,
        *,
        definition_key: str | None = None,
        definition_version: int | None = None,
    ) -> ParsedDefinition:
        """忽略入参返回固定解析结果（有钩子则先执行）。"""
        del bpmn_xml, definition_key, definition_version
        if self._hook is not None:
            await self._hook()
        return self._parsed


class _DenyLock(NullDistributedLock):
    """恒拒绝获取的分布式锁替身（覆盖锁冲突映射）。"""

    auto_register = False

    async def acquire(self, key: str, *, ttl: int = 30, wait: float = 0.0) -> str | None:
        """恒返回 None（未取到锁）。"""
        del key, ttl, wait
        return None


class _SlowRuntime(BaseFrameworkObject):
    """慢解析运行时代替（触发线程池超时映射 60009）。"""

    def parse_definition(self, bpmn_xml: str) -> ParsedDefinition:
        """阻塞线程后返回（测试只关注超时）。"""
        del bpmn_xml
        threading.Event().wait(0.08)
        return ParsedDefinition(process_id="slow", name="慢解析")


@contextlib.asynccontextmanager
async def _open_tenant_session() -> AsyncGenerator[Any]:
    """按共享租户库开启独立会话（并发钩子模拟另一连接写入）。"""
    async with shared_session(shared_tenant_url(), read_only=False) as session:
        yield session


class _DefinitionCase(WorkflowDbCase):
    """流程定义服务用例基类：固定用户上下文、真实校验器与线程池回收。"""

    async def setup_layer(self) -> None:
        await super().setup_layer()
        self._runners: ConcurrentStableList[AsyncThreadRunner] = ConcurrentStableList()
        self._token = set_current_user_id(self.user_id())

    async def cleanup_layer(self) -> None:
        reset_current_user_id(self._token)
        for runner in self._runners.to_list():
            await runner.aclose()
        await super().cleanup_layer()

    def _validator(self, *, timeout_seconds: float = 10.0) -> DefinitionValidator:
        runner = AsyncThreadRunner(max_workers=2)
        self._runners.add(runner)
        return DefinitionValidator(runtime=SpiffRuntime(), runner=runner, timeout_seconds=timeout_seconds)

    def _service(
        self,
        *,
        validator: DefinitionValidator | None = None,
        lock: NullDistributedLock | None = None,
        outbox: BaseOutboxStore | None = None,
    ) -> ProcessDefinitionService:
        return ProcessDefinitionService(
            uow=DbUnitOfWork(self.session),
            validator=validator or self._validator(),
            outbox=outbox or SqlOutboxStore(),
            lock=lock or NullDistributedLock(),
            tenant="demo",
        )

    def _req(
        self,
        key: str,
        xml: str | None = None,
        *,
        name: str | None = None,
        remark: str | None = None,
    ) -> ProcessDefinitionSaveRequest:
        return ProcessDefinitionSaveRequest(
            definition_key=key,
            name=name,
            bpmn_xml=xml if xml is not None else _seq_xml(),
            remark=remark,
        )

    async def _rows(self, key: str) -> ConcurrentStableList[WfProcess]:
        async with _open_tenant_session() as session, session.begin():
            return await WfProcessRepository(cast("DbSession", session)).list_versions(key)

    async def _events(self, key: str) -> ConcurrentStableList[SysOutbox]:
        async with _open_tenant_session() as session, session.begin():
            rows = (await session.execute(select(SysOutbox).where(SysOutbox.aggregate_key == key))).scalars().all()
            return ConcurrentStableList(rows)

    async def _create_draft_direct(self, key: str, *, name: str = "直写草稿", xml: str | None = None) -> int:
        """绕过校验直接写草稿行（用于覆盖发布前复核分支）。"""
        async with _open_tenant_session() as session, session.begin():
            repo = WfProcessRepository(cast("DbSession", session))
            next_version = await repo.next_definition_version(key)
            row = await repo.create(
                definition_key=key,
                name=name,
                bpmn_xml=xml if xml is not None else _seq_xml(name),
                definition_version=next_version,
                status="draft",
                published_at=None,
                offline_at=None,
                remark=None,
            )
            return int(row.id)

    async def _reference(self, process_id: int, *, suffix: str, status: str = "finished") -> int:
        """造一条引用指定定义版本行的流程实例（含终态）。"""
        now = utc_now()
        async with _open_tenant_session() as session, session.begin():
            row = await WfInstanceRepository(cast("DbSession", session)).create(
                process_id=process_id,
                definition_key=self.slug("ref"),
                definition_version=1,
                business_type="test_bill",
                business_id=self.slug(suffix),
                initiator_id=self.user_id(),
                initiator_name="",
                current_node_id="",
                current_node_name="",
                status=status,
                snapshot_version=1,
                engine_snapshot=ConcurrentStableDict(),
                abnormal_reason=None,
                idempotency_key=self.slug(f"idem_{suffix}"),
                started_at=now,
                ended_at=now if status != "running" else None,
            )
            return int(row.id)


class TestSaveDraft(_DefinitionCase):
    """保存草稿：新建 / 覆盖 / 名称回落 / 校验与冲突。"""

    async def test_save_new_and_overwrite_single_draft(self) -> None:
        """首次保存创建 v1 草稿（解析名称回落）；再次保存覆盖同一草稿行不增版本。"""
        service = self._service()
        key = self.slug("save")
        first = await service.save_draft(self._req(key))

        assert first.definition_key == key
        assert first.definition_version == 1
        assert first.status == "draft"
        assert first.name == "请假审批"
        assert first.remark is None
        assert first.published_at is None and first.offline_at is None
        first_id = first.id

        second = await service.save_draft(
            self._req(key, _other_xml("报销审批"), name=" 二版流程 ", remark=" 版本说明 ")
        )
        assert second.id == first_id
        assert second.definition_version == 1
        assert second.name == "二版流程"
        assert second.remark == "版本说明"
        assert "报销审批" in second.bpmn_xml
        assert len(await self._rows(key)) == 1

        third = await service.save_draft(self._req(key, _seq_xml("三版"), name="   ", remark="   "))
        assert third.id == first_id
        assert third.name == "三版"
        assert third.remark is None

    async def test_save_name_fallback_to_key_when_parsed_name_empty(self) -> None:
        """显式名称空白且解析流程名为空时回落流程标识。"""
        key = self.slug("fallback")
        validator = cast("DefinitionValidator", _StaticValidator(ParsedDefinition(process_id="p", name="")))
        service = self._service(validator=validator)
        detail = await service.save_draft(self._req(key, "<xml/>", name="   "))
        assert detail.name == key

    async def test_save_invalid_xml_rejected_without_rows(self) -> None:
        """空 / 超 60000 字节 / 解析失败均 60006 且不写库。"""
        service = self._service()
        key_empty = self.slug("empty")
        key_large = self.slug("large")
        key_bad = self.slug("bad")
        with pytest.raises(WorkflowDefinitionInvalidError) as empty_err:
            await service.save_draft(self._req(key_empty, "   "))
        assert empty_err.value.code == 60006
        assert empty_err.value.data is not None
        assert cast("ConcurrentStableDict[str, object]", empty_err.value.data).get("reason") == "empty"
        assert await self._rows(key_empty) == []

        with pytest.raises(WorkflowDefinitionInvalidError) as large_err:
            await service.save_draft(self._req(key_large, "x" * (MAX_BPMN_XML_BYTES + 1)))
        assert large_err.value.code == 60006
        large_data = cast("ConcurrentStableDict[str, object]", large_err.value.data)
        assert large_data.get("reason") == "too_large"
        assert large_data.get("size") == MAX_BPMN_XML_BYTES + 1
        assert large_data.get("limit") == MAX_BPMN_XML_BYTES
        assert await self._rows(key_large) == []

        with pytest.raises(WorkflowDefinitionInvalidError) as bad_err:
            await service.save_draft(self._req(key_bad, "<not-bpmn"))
        assert bad_err.value.code == 60006
        bad_data = cast("ConcurrentStableDict[str, object]", bad_err.value.data)
        assert bad_data.get("reason") == "parse_error"
        assert bad_data.get("detail")
        assert await self._rows(key_bad) == []

    async def test_save_lock_conflict_maps_60010_and_writes_nothing(self) -> None:
        """分布式锁未取到映射 60010 并发冲突且不写库。"""
        service = self._service(lock=_DenyLock())
        key = self.slug("deny")
        with pytest.raises(WorkflowDefinitionStateError) as caught:
            await service.save_draft(self._req(key))
        assert caught.value.code == 60010
        assert cast("ConcurrentStableDict[str, object]", caught.value.data).get("reason") == "concurrent_conflict"
        assert await self._rows(key) == []

    async def test_save_integrity_error_maps_60010(self) -> None:
        """唯一约束异常映射 60010 并回滚。"""
        service = self._service()
        key = self.slug("integrity")

        async def _boom(_self: object, **_values: object) -> WfProcess:
            raise IntegrityError("INSERT", {}, Exception("duplicate"))

        self.monkeypatch.setattr(WfProcessRepository, "create", _boom)
        with pytest.raises(WorkflowDefinitionStateError) as caught:
            await service.save_draft(self._req(key))
        assert caught.value.code == 60010
        assert cast("ConcurrentStableDict[str, object]", caught.value.data).get("reason") == "concurrent_conflict"

    async def test_save_update_missing_row_maps_60010(self) -> None:
        """更新草稿时行并发消失映射 60010 state_not_allowed。"""
        service = self._service()
        key = self.slug("missingrow")
        await service.save_draft(self._req(key))

        async def _missing(_self: WfProcessRepository, _item_id: int, **_values: object) -> None:
            return None

        self.monkeypatch.setattr(WfProcessRepository, "update", _missing)
        with pytest.raises(WorkflowDefinitionStateError) as caught:
            await service.save_draft(self._req(key, _seq_xml("新名称")))
        assert caught.value.code == 60010
        assert cast("ConcurrentStableDict[str, object]", caught.value.data).get("reason") == "state_not_allowed"


class TestDeploy(_DefinitionCase):
    """发布：原地发布 + 事件 + 幂等 + 并发 + 复核。"""

    async def test_deploy_publishes_draft_and_writes_event(self) -> None:
        """发布草稿原地置已发布，同事务写 wf.process.deployed 发件箱事件。"""
        service = self._service()
        key = self.slug("deploy")
        saved = await service.save_draft(self._req(key))
        deployed = await service.deploy(key)

        assert deployed.id == saved.id
        assert deployed.status == "published"
        assert deployed.definition_version == 1
        assert deployed.published_at is not None
        assert deployed.offline_at is None
        events = await self._events(key)
        assert len(events) == 1
        event = events[0]
        assert event.event_type == "wf.process.deployed"
        assert event.event_version == "1.0.0"
        assert dict(event.payload) == {"definition_key": key, "version": "1"}
        assert event.aggregate_key == key

    async def test_deploy_idempotent_when_no_draft_and_already_published(self) -> None:
        """无草稿且最新为已发布时重复发布幂等返回，不重复写事件、不改发布时间。"""
        service = self._service()
        key = self.slug("idempotent")
        await service.save_draft(self._req(key))
        first = await service.deploy(key)
        events_before = await self._events(key)
        first_published = first.published_at

        second = await service.deploy(key)

        assert second.id == first.id
        assert second.status == "published"
        assert second.published_at == first_published
        assert len(await self._events(key)) == len(events_before) == 1

    async def test_new_version_and_history_remains_readonly(self) -> None:
        """保存新草稿占用 version+1；发布 v2 后 v1 历史内容不变、新草稿之前详情缺省为草稿。"""
        service = self._service()
        key = self.slug("history")
        await service.save_draft(self._req(key, _seq_xml("第一版")))
        v1 = await service.deploy(key)
        v1_id = v1.id

        draft_v2 = await service.save_draft(self._req(key, _other_xml("第二版")))
        assert draft_v2.definition_version == 2
        assert draft_v2.id != v1_id
        default_during_draft = await service.get_definition(key)
        assert default_during_draft.definition_version == 2
        assert default_during_draft.status == "draft"

        v2 = await service.deploy(key)
        assert v2.definition_version == 2
        assert v2.status == "published"
        assert "第二版" in v2.bpmn_xml
        history = await service.list_versions(key)
        assert [item.definition_version for item in history] == [2, 1]
        assert [item.status for item in history] == ["published", "published"]
        old = await service.get_definition(key, 1)
        assert old.id == v1_id
        assert old.name == "第一版"
        assert "第一版" in old.bpmn_xml
        assert old.published_at == v1.published_at

    async def test_deploy_missing_and_offline_no_draft(self) -> None:
        """无任何定义发布 60001；最新已下架无草稿发布 60010 no_draft。"""
        service = self._service()
        missing_key = self.slug("missing")
        with pytest.raises(WorkflowDefinitionNotFoundError) as not_found:
            await service.deploy(missing_key)
        assert not_found.value.code == 60001

        key = self.slug("offline")
        await service.save_draft(self._req(key))
        await service.deploy(key)
        await service.offline(key, 1)
        with pytest.raises(WorkflowDefinitionStateError) as state_err:
            await service.deploy(key)
        assert state_err.value.code == 60010
        assert cast("ConcurrentStableDict[str, object]", state_err.value.data).get("reason") == "no_draft"
        assert len(await self._events(key)) == 1

    async def test_deploy_revalidates_invalid_draft_and_backfills_name(self) -> None:
        """发布前重新预解析非法草稿 60006 不改变状态；名称为空时回填解析流程名。"""
        service = self._service()
        bad_key = self.slug("baddeploy")
        await self._create_draft_direct(bad_key, xml="<not-bpmn")
        with pytest.raises(WorkflowDefinitionInvalidError) as caught:
            await service.deploy(bad_key)
        assert caught.value.code == 60006
        bad_rows = await self._rows(bad_key)
        assert len(bad_rows) == 1 and bad_rows[0].status == "draft"

        blank_key = self.slug("blankname")
        await self._create_draft_direct(blank_key, name="", xml=_seq_xml("回填流程"))
        published = await service.deploy(blank_key)
        assert published.name == "回填流程"

    async def test_deploy_concurrent_draft_modified_conflict(self) -> None:
        """预解析期间草稿被并发保存（版本变化）→ 60010 concurrent_conflict 且不发布。"""
        key = self.slug("concurrentsave")
        created = await self._service().save_draft(self._req(key))
        draft_id = created.id

        async def _hook() -> None:
            async with _open_tenant_session() as session, session.begin():
                repo = WfProcessRepository(cast("DbSession", session))
                row = await repo.get(draft_id)
                assert row is not None
                await repo.update(draft_id, bpmn_xml=_other_xml("并发修改"))

        validator = cast(
            "DefinitionValidator",
            _StaticValidator(ParsedDefinition(process_id="p", name="并发流程"), hook=_hook),
        )
        service = self._service(validator=validator)
        with pytest.raises(WorkflowDefinitionStateError) as caught:
            await service.deploy(key)
        assert caught.value.code == 60010
        assert cast("ConcurrentStableDict[str, object]", caught.value.data).get("reason") == "concurrent_conflict"
        rows = await self._rows(key)
        assert len(rows) == 1 and rows[0].status == "draft"
        assert await self._events(key) == []

    async def test_deploy_concurrent_publish_returns_idempotent(self) -> None:
        """预解析期间草稿被另一请求发布 → 锁内复核无草稿，幂等返回已发布版本。"""
        key = self.slug("concurrentpub")
        created = await self._service().save_draft(self._req(key))
        draft_id = created.id

        async def _hook() -> None:
            async with _open_tenant_session() as session, session.begin():
                repo = WfProcessRepository(cast("DbSession", session))
                updated = await repo.update(
                    draft_id,
                    status="published",
                    published_at=utc_now(),
                    offline_at=None,
                )
                assert updated is not None

        validator = cast(
            "DefinitionValidator",
            _StaticValidator(ParsedDefinition(process_id="p", name="并发发布"), hook=_hook),
        )
        service = self._service(validator=validator)
        detail = await service.deploy(key)
        assert detail.status == "published"
        assert detail.id == draft_id
        assert await self._events(key) == []

    async def test_deploy_optimistic_conflict_maps_60010(self) -> None:
        """发布持久化乐观锁冲突映射 60010 concurrent_conflict 并回滚。"""
        service = self._service()
        key = self.slug("optimistic")
        await service.save_draft(self._req(key))

        async def _conflict(*_args: object, **_kwargs: object) -> WfProcess:
            raise ConcurrentConflictError("stale")

        self.monkeypatch.setattr(WfProcessRepository, "update", _conflict)
        with pytest.raises(WorkflowDefinitionStateError) as caught:
            await service.deploy(key)
        assert caught.value.code == 60010
        assert cast("ConcurrentStableDict[str, object]", caught.value.data).get("reason") == "concurrent_conflict"


class TestReadAndOffline(_DefinitionCase):
    """详情 / 历史 / 列表查询与下架语义。"""

    async def test_detail_and_versions_not_found_and_specified(self) -> None:
        """不存在详情 / 历史返回 60001；指定历史版本只读可取。"""
        service = self._service()
        missing_key = self.slug("noread")
        with pytest.raises(WorkflowDefinitionNotFoundError) as detail_err:
            await service.get_definition(missing_key)
        assert detail_err.value.code == 60001
        with pytest.raises(WorkflowDefinitionNotFoundError) as detail_ver_err:
            await service.get_definition(missing_key, 1)
        assert detail_ver_err.value.code == 60001
        with pytest.raises(WorkflowDefinitionNotFoundError) as versions_err:
            await service.list_versions(missing_key)
        assert versions_err.value.code == 60001

        key = self.slug("read")
        await service.save_draft(self._req(key, _seq_xml("读取版")))
        await service.deploy(key)
        default = await service.get_definition(key)
        specified = await service.get_definition(key, 1)
        assert default.definition_version == 1 and specified.id == default.id
        with pytest.raises(WorkflowDefinitionNotFoundError):
            await service.get_definition(key, 9)

    async def test_list_filters_sort_and_invalid_status(self) -> None:
        """列表筛选 / 分页 / 排序白名单与非法状态 10001。"""
        service = self._service()
        keyword = self.slug("kwlist")
        alpha = self.slug("alpha")
        beta = self.slug("beta")
        await service.save_draft(self._req(alpha, _seq_xml(f"{keyword}甲")))
        await service.deploy(alpha)
        await service.save_draft(self._req(alpha, _other_xml(f"{keyword}甲二")))
        await service.save_draft(self._req(beta, _seq_xml(f"{keyword}乙")))

        page_one = await service.list_definitions(BasePageQuery(page=1, size=20), keyword=keyword)
        assert page_one.total == 3
        assert len(page_one.list) == 3

        by_key = await service.list_definitions(BasePageQuery(), definition_key=alpha)
        assert by_key.total == 2

        drafts = await service.list_definitions(BasePageQuery(), keyword=keyword, status="draft")
        assert drafts.total == 2
        published = await service.list_definitions(BasePageQuery(), keyword=keyword, status="published")
        assert published.total == 1

        versioned = await service.list_definitions(BasePageQuery(), keyword=keyword, definition_version=2)
        assert versioned.total == 1 and versioned.list[0].definition_version == 2

        sorted_page = await service.list_definitions(
            BasePageQuery(page=1, size=20, order_by="definition_version", order=ConcurrentStableList(("asc",))),
            keyword=keyword,
        )
        assert [item.definition_version for item in sorted_page.list] == [1, 1, 2]

        paged = await service.list_definitions(BasePageQuery(page=2, size=1), keyword=keyword)
        assert paged.total == 3 and len(paged.list) == 1

        with pytest.raises(ParamError) as caught:
            await service.list_definitions(BasePageQuery(), status="unknown")
        assert caught.value.code == 10001

    async def test_offline_idempotent_draft_conflict_and_instances_untouched(self) -> None:
        """下架已发布 / 重复下架幂等 / 草稿 60010 / 不存在 60001；不改实例与快照。"""
        service = self._service()
        key = self.slug("offline")
        saved = await service.save_draft(self._req(key))
        with pytest.raises(WorkflowDefinitionStateError) as draft_err:
            await service.offline(key, 1)
        assert draft_err.value.code == 60010
        assert cast("ConcurrentStableDict[str, object]", draft_err.value.data).get("reason") == "state_not_allowed"

        await service.deploy(key)
        instance_id = await self._reference(saved.id, suffix="offline_ref", status="running")
        first = await service.offline(key, 1)
        assert first.status == "offline"
        assert first.offline_at is not None
        first_offline_at = first.offline_at

        repeated = await service.offline(key, 1)
        assert repeated.status == "offline"
        assert repeated.offline_at == first_offline_at

        with pytest.raises(WorkflowDefinitionNotFoundError) as not_found:
            await service.offline(key, 9)
        assert not_found.value.code == 60001

        async with _open_tenant_session() as session, session.begin():
            instance = await WfInstanceRepository(cast("DbSession", session)).get(instance_id)
            assert instance is not None
            assert instance.status == "running"
            assert int(instance.process_id) == saved.id
            assert instance.definition_version == 1
        readonly_old = await service.get_definition(key, 1)
        assert readonly_old.status == "offline" and readonly_old.bpmn_xml

    async def test_offline_optimistic_conflict_maps_60010(self) -> None:
        """下架持久化乐观锁冲突映射 60010 concurrent_conflict。"""
        service = self._service()
        key = self.slug("offzero")
        await service.save_draft(self._req(key))
        await service.deploy(key)

        async def _conflict(*_args: object, **_kwargs: object) -> WfProcess:
            raise ConcurrentConflictError("stale")

        self.monkeypatch.setattr(WfProcessRepository, "update", _conflict)
        with pytest.raises(WorkflowDefinitionStateError) as caught:
            await service.offline(key, 1)
        assert caught.value.code == 60010
        assert cast("ConcurrentStableDict[str, object]", caught.value.data).get("reason") == "concurrent_conflict"


class TestDelete(_DefinitionCase):
    """删除保护、软删与版本号不复用。"""

    async def test_delete_referenced_definition_returns_60007(self) -> None:
        """被未删实例引用（含终态）拒绝删除并保留版本行。"""
        service = self._service()
        key = self.slug("referenced")
        saved = await service.save_draft(self._req(key))
        await service.deploy(key)
        instance_id = await self._reference(saved.id, suffix="ref_del", status="finished")

        with pytest.raises(WorkflowDefinitionReferencedError) as caught:
            await service.delete(key, 1)
        assert caught.value.code == 60007
        data = cast("ConcurrentStableDict[str, object]", caught.value.data)
        assert data.get("process_id") == saved.id
        assert data.get("definition_key") == key
        assert data.get("definition_version") == 1
        assert len(await self._rows(key)) == 1

        await service.offline(key, 1)
        with pytest.raises(WorkflowDefinitionReferencedError):
            await service.delete(key, 1)
        assert instance_id > 0

    async def test_delete_unreferenced_and_idempotent_versions_not_reused(self) -> None:
        """未引用版本可软删；重复删除幂等；删除后下一草稿版本号不复用。"""
        service = self._service()
        key = self.slug("delete")
        saved = await service.save_draft(self._req(key))
        assert await service.delete(key, 1) is None
        assert await self._rows(key) == []
        assert await service.delete(key, 1) is None

        next_draft = await service.save_draft(self._req(key, _other_xml("删除后新草稿")))
        assert next_draft.definition_version == 2
        assert next_draft.id != saved.id

        await service.deploy(key)
        assert await service.delete(key, 2) is None
        with pytest.raises(WorkflowDefinitionNotFoundError):
            await service.get_definition(key, 2)

        never_key = self.slug("never")
        with pytest.raises(WorkflowDefinitionNotFoundError) as not_found:
            await service.delete(never_key, 1)
        assert not_found.value.code == 60001

    async def test_delete_missing_row_maps_60010(self) -> None:
        """软删时行并发消失映射 60010 concurrent_conflict。"""
        service = self._service()
        key = self.slug("delzero")
        await service.save_draft(self._req(key))

        async def _missing(_self: object, _item_id: int) -> bool:
            return False

        self.monkeypatch.setattr(WfProcessRepository, "soft_delete", _missing)
        with pytest.raises(WorkflowDefinitionStateError) as caught:
            await service.delete(key, 1)
        assert caught.value.code == 60010
        assert cast("ConcurrentStableDict[str, object]", caught.value.data).get("reason") == "concurrent_conflict"


class _FakeRuntime(BaseFrameworkObject):
    """用于直测校验器空/非法路径的最小运行时（不参与成功解析）。"""

    def parse_definition(self, bpmn_xml: str) -> ParsedDefinition:  # pragma: no cover - 不被非法输入到达
        """不应被空 / 超长输入触达。"""
        raise AssertionError(f"不应解析：{bpmn_xml[:10]}")


class TestValidatorAndAssembly(ServiceUnitCase):
    """定义校验器、资源装配与 `configure_service` 注入。"""

    async def test_validate_success_invalid_and_error_data(self) -> None:
        """预解析成功返回入口信息；空 / 超长 / 解析失败 60006，错误数据带标识。"""
        runner = AsyncThreadRunner(max_workers=2)
        validator = DefinitionValidator(runtime=SpiffRuntime(), runner=runner, timeout_seconds=5.0)
        try:
            parsed = await validator.validate(_seq_xml("校验流程"))
            assert parsed.process_id == "p_seq"
            assert parsed.name == "校验流程"

            with pytest.raises(WorkflowDefinitionInvalidError) as empty_err:
                await validator.validate("")
            empty_data = cast("ConcurrentStableDict[str, object]", empty_err.value.data)
            assert empty_data.get("reason") == "empty"
            assert "definition_key" not in empty_data
            assert "definition_version" not in empty_data

            with pytest.raises(WorkflowDefinitionInvalidError) as large_err:
                await validator.validate(
                    "x" * (MAX_BPMN_XML_BYTES + 1),
                    definition_key="k",
                    definition_version=1,
                )
            large_data = cast("ConcurrentStableDict[str, object]", large_err.value.data)
            assert large_data.get("reason") == "too_large"
            assert large_data.get("definition_key") == "k"
            assert large_data.get("definition_version") == 1

            with pytest.raises(WorkflowDefinitionInvalidError) as parse_err:
                await validator.validate("<bad", definition_key="k2", definition_version=2)
            parse_data = cast("ConcurrentStableDict[str, object]", parse_err.value.data)
            assert parse_data.get("reason") == "parse_error"
            assert parse_data.get("definition_key") == "k2"
            assert parse_data.get("definition_version") == 2
            assert parse_data.get("detail")
        finally:
            await runner.aclose()

    async def test_validate_timeout_maps_60009(self) -> None:
        """解析线程池超时映射 60009 timeout。"""
        runner = AsyncThreadRunner(max_workers=1)
        validator = DefinitionValidator(
            runtime=cast("SpiffRuntime", _SlowRuntime()),
            runner=runner,
            timeout_seconds=0.001,
        )
        try:
            with pytest.raises(WorkflowEngineError) as caught:
                await validator.validate(_seq_xml(), definition_key="slow", definition_version=1)
            assert caught.value.code == 60009
            data = cast("ConcurrentStableDict[str, object]", caught.value.data)
            assert data.get("reason") == "timeout"
            assert data.get("definition_key") == "slow"
            assert data.get("definition_version") == 1
        finally:
            await runner.aclose()

    async def test_validate_uses_fake_runtime_for_empty_checks(self) -> None:
        """空输入在触达运行时前即被拒绝。"""
        runner = AsyncThreadRunner(max_workers=1)
        validator = DefinitionValidator(
            runtime=cast("SpiffRuntime", _FakeRuntime()),
            runner=runner,
            timeout_seconds=1.0,
        )
        try:
            with pytest.raises(WorkflowDefinitionInvalidError):
                await validator.validate("   ")
        finally:
            await runner.aclose()

    async def test_resource_from_settings_and_provider_dependency(self) -> None:
        """`from_settings` 构造校验器资源并可释放；提供者从应用状态取实例。"""
        settings = Settings.model_validate(
            {"workflow_engine": {"provider": "spiff", "options": {"timeout_seconds": 3, "max_workers": 2}}}
        )
        resource = DefinitionValidationResource.from_settings(settings)
        assert isinstance(resource.validator, DefinitionValidator)
        request = cast(
            "Any",
            SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(definition_validator=resource.validator))),
        )
        assert get_definition_validator(request) is resource.validator
        await resource.aclose()

        missing_request = cast("Any", SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace())))
        with pytest.raises(RuntimeError, match="未装配"):
            get_definition_validator(missing_request)

    async def test_configure_service_injects_validator_resource(self) -> None:
        """应用工厂把定义校验器注入 state 并登记资源随生命周期回收。"""
        resources = ResourceManager()
        app = SimpleNamespace(state=SimpleNamespace(resources=resources))
        ApplicationFactory().configure_service(cast("Any", app), Settings.model_validate({}))
        assert isinstance(app.state.definition_validator, DefinitionValidator)
        await resources.aclose()

    async def test_configure_plugins_skips_registration_when_provider_not_spiff(self) -> None:
        """显式 null provider 不登记真实 spiff 引擎插件工厂。"""
        app = SimpleNamespace(state=SimpleNamespace())
        ApplicationFactory().configure_plugins(
            cast("Any", app),
            Settings.model_validate({"workflow_engine": {"provider": "null"}}),
        )

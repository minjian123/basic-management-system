"""业务流程模板登记与导入服务语义测试（Kiwi 3573）。

覆盖：导入发布/草稿、名称与备注、幂等跳过、摘要/映射/草稿冲突、版本升级与在途固定、
失败落 failed 可重试、并发锁/唯一约束/更新消失回滚、查询筛选分页与详情、错误码映射。
"""

# pyright: reportPrivateUsage=false, reportUnknownArgumentType=false, reportUnknownVariableType=false

from __future__ import annotations

import contextlib
import hashlib
from collections.abc import AsyncGenerator
from typing import Any, cast

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.context import reset_current_user_id, set_current_user_id
from bms_core.core.exceptions import ParamError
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
    WorkflowDefinitionStateError,
    WorkflowEngineError,
)
from bms_workflow.domains.workflow.models.process import WfProcess, WfProcessTemplate
from bms_workflow.domains.workflow.repositories.instance import WfInstanceRepository
from bms_workflow.domains.workflow.repositories.process import WfProcessRepository
from bms_workflow.domains.workflow.repositories.template import WfProcessTemplateRepository
from bms_workflow.domains.workflow.schemas.template import (
    PROCESS_TEMPLATE_OUTCOME_IMPORTED,
    PROCESS_TEMPLATE_OUTCOME_SKIPPED,
    PROCESS_TEMPLATE_STATUS_FAILED,
    PROCESS_TEMPLATE_STATUS_IMPORTED,
    ProcessTemplateImportRequest,
)
from bms_workflow.domains.workflow.services.definition.validator import DefinitionValidator
from bms_workflow.domains.workflow.services.engine.executor import AsyncThreadRunner
from bms_workflow.domains.workflow.services.engine.spiff_runtime import ParsedDefinition, SpiffRuntime
from bms_workflow.domains.workflow.services.template.service import ProcessTemplateService
from tests_support.service_cases import WorkflowDbCase
from tests_support.shared_access import shared_session, shared_tenant_url

pytestmark = pytest.mark.kiwi_id(3573)

_BPMN_HEAD = (
    '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" '
    'xmlns:bms="http://bms.local/schema/bpmn" '
    'id="D1" targetNamespace="http://bms.local/bpmn">'
)
_BMS_USER_TASK_ATTRS = ' bms:assigneeSource="subject-chain" bms:assigneeValue="dept-manager" bms:multiRule="any"'


def _sample_xml(name: str = "通用样例流程", process_id: str = "p_sample") -> str:
    """通用无业务含义样例流程 XML（两个用户任务顺序审批）。"""
    return (
        _BPMN_HEAD + f'<bpmn:process id="{process_id}" name="{name}" isExecutable="true">'
        '<bpmn:startEvent id="start"/>'
        f'<bpmn:userTask id="first" name="步骤一"{_BMS_USER_TASK_ATTRS}/>'
        f'<bpmn:userTask id="second" name="步骤二"{_BMS_USER_TASK_ATTRS}/>'
        '<bpmn:endEvent id="end"/>'
        '<bpmn:sequenceFlow id="f1" sourceRef="start" targetRef="first"/>'
        '<bpmn:sequenceFlow id="f2" sourceRef="first" targetRef="second"/>'
        '<bpmn:sequenceFlow id="f3" sourceRef="second" targetRef="end"/>'
        "</bpmn:process></bpmn:definitions>"
    )


def _sha256(text: str) -> str:
    """测试侧内容摘要计算。"""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class _StaticValidator(BaseFrameworkObject):
    """固定返回解析结果的校验器替身。"""

    def __init__(self, parsed: ParsedDefinition) -> None:
        self._parsed = parsed

    async def validate(
        self,
        bpmn_xml: str,
        *,
        definition_key: str | None = None,
        definition_version: int | None = None,
    ) -> ParsedDefinition:
        del bpmn_xml, definition_key, definition_version
        return self._parsed


class _FailValidator(BaseFrameworkObject):
    """恒抛 60009 的校验器替身。"""

    async def validate(
        self,
        bpmn_xml: str,
        *,
        definition_key: str | None = None,
        definition_version: int | None = None,
    ) -> ParsedDefinition:
        del bpmn_xml, definition_key, definition_version
        raise WorkflowEngineError("预解析超时")


class _FlakyValidator(BaseFrameworkObject):
    """首次抛 60009（无 data）、之后返回解析结果的校验器替身。"""

    def __init__(self, parsed: ParsedDefinition) -> None:
        self._parsed = parsed
        self.calls = 0

    async def validate(
        self,
        bpmn_xml: str,
        *,
        definition_key: str | None = None,
        definition_version: int | None = None,
    ) -> ParsedDefinition:
        del bpmn_xml, definition_key, definition_version
        self.calls += 1
        if self.calls == 1:
            raise WorkflowEngineError("预解析超时")
        return self._parsed


class _DenyLock(NullDistributedLock):
    """恒拒绝获取的分布式锁替身（覆盖锁冲突映射）。"""

    auto_register = False

    async def acquire(self, key: str, *, ttl: int = 30, wait: float = 0.0) -> str | None:
        del key, ttl, wait
        return None


@contextlib.asynccontextmanager
async def _open_tenant_session() -> AsyncGenerator[Any]:
    """按共享租户库开启独立会话（断言 / 造数用）。"""
    async with shared_session(shared_tenant_url(), read_only=False) as session:
        yield session


class _TemplateCase(WorkflowDbCase):
    """模板服务用例基类：固定用户上下文、真实校验器与线程池回收。"""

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
        clock: Any = utc_now,
    ) -> ProcessTemplateService:
        return ProcessTemplateService(
            uow=DbUnitOfWork(self.session),
            validator=validator or self._validator(),
            outbox=outbox or SqlOutboxStore(),
            lock=lock or NullDistributedLock(),
            tenant="demo",
            clock=clock,
        )

    def _req(
        self,
        template_key: str,
        version: str = "1.0.0",
        *,
        xml: str | None = None,
        definition_key: str | None = None,
        name: str | None = None,
        remark: str | None = None,
        publish: bool = True,
    ) -> ProcessTemplateImportRequest:
        return ProcessTemplateImportRequest(
            template_key=template_key,
            template_version=version,
            definition_key=definition_key,
            name=name,
            remark=remark,
            bpmn_xml=xml if xml is not None else _sample_xml(),
            publish=publish,
        )

    async def _template_rows(self, product_key: str, template_key: str) -> ConcurrentStableList[WfProcessTemplate]:
        async with _open_tenant_session() as session, session.begin():
            rows = (
                (
                    await session.execute(
                        select(WfProcessTemplate)
                        .where(
                            WfProcessTemplate.product_key == product_key,
                            WfProcessTemplate.template_key == template_key,
                        )
                        .order_by(WfProcessTemplate.id.asc())
                    )
                )
                .scalars()
                .all()
            )
            return ConcurrentStableList(rows)

    async def _process_rows(self, definition_key: str) -> ConcurrentStableList[WfProcess]:
        async with _open_tenant_session() as session, session.begin():
            return await WfProcessRepository(cast("DbSession", session)).list_versions(definition_key)

    async def _events(self, definition_key: str) -> ConcurrentStableList[SysOutbox]:
        async with _open_tenant_session() as session, session.begin():
            rows = (
                (
                    await session.execute(
                        select(SysOutbox).where(SysOutbox.aggregate_key == definition_key).order_by(SysOutbox.id.asc())
                    )
                )
                .scalars()
                .all()
            )
            return ConcurrentStableList(rows)

    async def _reference(self, process_id: int, *, suffix: str, status: str = "running") -> int:
        now = utc_now()
        async with _open_tenant_session() as session, session.begin():
            row = await WfInstanceRepository(cast("DbSession", session)).create(
                process_id=process_id,
                definition_key=self.slug("ref"),
                definition_version=1,
                business_type="generic_bill",
                business_id=self.slug(suffix),
                initiator_id=self.user_id(),
                initiator_name="",
                current_node_id="first",
                current_node_name="步骤一",
                status=status,
                snapshot_version=1,
                engine_snapshot=ConcurrentStableDict(),
                abnormal_reason=None,
                idempotency_key=self.slug(f"idem_{suffix}"),
                started_at=now,
                ended_at=None,
            )
            return int(row.id)

    async def _instance(self, instance_id: int) -> Any:
        async with _open_tenant_session() as session, session.begin():
            return await WfInstanceRepository(cast("DbSession", session)).get(instance_id)


class TestImportSuccess(_TemplateCase):
    """导入成功路径：发布 / 草稿 / 名称与备注回落。"""

    async def test_import_publish_creates_published_definition_and_event(self) -> None:
        """默认发布：发布版本 1、同事务写部署事件、登记记录字段完整。"""
        service = self._service()
        product = self.slug("provider")
        key = self.slug("tpl")
        xml = _sample_xml("通用样例流程")
        result = await service.import_template(product, self._req(key, xml=xml))

        assert result.outcome == PROCESS_TEMPLATE_OUTCOME_IMPORTED
        assert result.product_key == product
        assert result.template_key == key
        assert result.template_version == "1.0.0"
        assert result.definition_key == key
        assert result.name == "通用样例流程"
        assert result.content_hash == _sha256(xml)
        assert result.import_status == PROCESS_TEMPLATE_STATUS_IMPORTED
        assert result.process_id is not None
        assert result.imported_version == 1
        assert result.error_message is None
        assert result.imported_at is not None
        assert result.created_at is not None and result.updated_at is not None

        processes = await self._process_rows(key)
        assert len(processes) == 1
        process = processes[0]
        assert int(process.id) == result.process_id
        assert process.status == "published"
        assert process.definition_version == 1
        assert process.name == "通用样例流程"
        assert process.bpmn_xml == xml
        assert process.remark is None
        assert process.published_at is not None and process.offline_at is None

        events = await self._events(key)
        assert len(events) == 1
        event = events[0]
        assert event.event_type == "wf.process.deployed"
        assert dict(event.payload) == {"definition_key": key, "version": "1"}

    async def test_import_draft_with_explicit_definition_key_name_remark(self) -> None:
        """publish=false 落草稿不发事件；显式 definition_key / name / remark 生效。"""
        service = self._service()
        product = self.slug("provider")
        template_key = self.slug("tpl")
        definition_key = self.slug("defkey")
        result = await service.import_template(
            product,
            self._req(
                template_key,
                xml=_sample_xml("草稿样例"),
                definition_key=definition_key,
                name="  模板二版  ",
                remark="  版本备注  ",
                publish=False,
            ),
        )

        assert result.outcome == PROCESS_TEMPLATE_OUTCOME_IMPORTED
        assert result.definition_key == definition_key
        assert result.name == "模板二版"
        assert result.import_status == PROCESS_TEMPLATE_STATUS_IMPORTED
        processes = await self._process_rows(definition_key)
        assert len(processes) == 1
        assert processes[0].status == "draft"
        assert processes[0].published_at is None
        assert processes[0].name == "模板二版"
        assert processes[0].remark == "版本备注"
        assert await self._events(definition_key) == []

    async def test_import_name_fallback_and_blank_remark(self) -> None:
        """显式名称空白 / 解析流程名为空回落定义标识；空白备注归一为空。"""
        validator = cast(
            "DefinitionValidator",
            _StaticValidator(ParsedDefinition(process_id="p", name="")),
        )
        service = self._service(validator=validator)
        product = self.slug("provider")
        key = self.slug("fallback")
        result = await service.import_template(
            product,
            self._req(key, xml="<xml/>", name="   ", remark="   ", publish=False),
        )
        assert result.name == key
        processes = await self._process_rows(key)
        assert len(processes) == 1
        assert processes[0].name == key
        assert processes[0].remark is None


class TestImportUpgradeAndConflicts(_TemplateCase):
    """幂等跳过、版本升级、历史 / 在途固定与冲突分支。"""

    async def test_idempotent_skip_upgrade_history_and_inflight_unchanged(self) -> None:
        """同键同摘要跳过；新版本保留历史且不改在途实例；草稿不参与最新已发布。"""
        service = self._service()
        product = self.slug("provider")
        key = self.slug("tpl")
        v1_xml = _sample_xml("通用样例一版", "p_v1")
        v1 = await service.import_template(product, self._req(key, "1.0.0", xml=v1_xml))
        v1_process_id = int(v1.process_id or 0)
        instance_id = await self._reference(v1_process_id, suffix="inflight")
        instance_before = await self._instance(instance_id)
        assert instance_before is not None
        before_snapshot = (
            int(instance_before.process_id),
            int(instance_before.definition_version),
            str(instance_before.status),
        )

        events_before = await self._events(key)
        v1_row = (await self._process_rows(key))[0]
        v1_published_at = v1_row.published_at
        skipped = await service.import_template(product, self._req(key, "1.0.0", xml=v1_xml))
        assert skipped.outcome == PROCESS_TEMPLATE_OUTCOME_SKIPPED
        assert skipped.id == v1.id
        assert skipped.imported_at == v1.imported_at
        assert len(await self._events(key)) == len(events_before) == 1
        assert len(await self._template_rows(product, key)) == 1

        v2_xml = _sample_xml("通用样例二版", "p_v2")
        v2 = await service.import_template(product, self._req(key, "2.0.0", xml=v2_xml))
        assert v2.outcome == PROCESS_TEMPLATE_OUTCOME_IMPORTED
        assert v2.imported_version == 2
        assert v2.process_id != v1.process_id
        rows = await self._process_rows(key)
        assert [int(row.definition_version) for row in rows] == [2, 1]
        old_row = rows[1]
        assert int(old_row.id) == v1_process_id
        assert old_row.bpmn_xml == v1_xml
        assert old_row.name == "通用样例一版"
        assert old_row.published_at == v1_published_at
        events = await self._events(key)
        assert len(events) == 2
        assert dict(events[1].payload) == {"definition_key": key, "version": "2"}
        instance_after = await self._instance(instance_id)
        assert instance_after is not None
        assert (
            int(instance_after.process_id),
            int(instance_after.definition_version),
            str(instance_after.status),
        ) == before_snapshot

        v3_xml = _sample_xml("通用样例三版", "p_v3")
        v3 = await service.import_template(product, self._req(key, "3.0.0", xml=v3_xml, publish=False))
        assert v3.imported_version == 3
        assert len(await self._events(key)) == 2
        rows = await self._process_rows(key)
        assert [row.status for row in rows] == ["draft", "published", "published"]
        async with _open_tenant_session() as session, session.begin():
            latest = await WfProcessRepository(cast("DbSession", session)).get_latest_published(key)
            assert latest is not None
            assert int(latest.definition_version) == 2
        skipped_draft = await service.import_template(product, self._req(key, "3.0.0", xml=v3_xml, publish=False))
        assert skipped_draft.outcome == PROCESS_TEMPLATE_OUTCOME_SKIPPED
        assert len(await self._events(key)) == 2

    async def test_hash_conflict_and_mapping_conflict(self) -> None:
        """同键异摘要拒绝 template_hash_conflict；同模板改映射拒绝 template_mapping_conflict。"""
        service = self._service()
        product = self.slug("provider")
        key = self.slug("tpl")
        v1_xml = _sample_xml("通用样例一版", "p_conflict")
        await service.import_template(product, self._req(key, "1.0.0", xml=v1_xml))

        changed_xml = _sample_xml("修改内容", "p_conflict_changed")
        with pytest.raises(WorkflowDefinitionStateError) as hash_err:
            await service.import_template(product, self._req(key, "1.0.0", xml=changed_xml))
        assert hash_err.value.code == 60010
        hash_data = cast("ConcurrentStableDict[str, object]", hash_err.value.data)
        assert hash_data.get("reason") == "template_hash_conflict"
        assert hash_data.get("existing_content_hash") == _sha256(v1_xml)
        assert hash_data.get("content_hash") == _sha256(changed_xml)
        assert len(await self._template_rows(product, key)) == 1
        assert len(await self._process_rows(key)) == 1
        assert len(await self._events(key)) == 1

        other_key = self.slug("other")
        with pytest.raises(WorkflowDefinitionStateError) as map_err:
            await service.import_template(
                product,
                self._req(key, "2.0.0", xml=_sample_xml("通用样例二版", "p_v2"), definition_key=other_key),
            )
        assert map_err.value.code == 60010
        map_data = cast("ConcurrentStableDict[str, object]", map_err.value.data)
        assert map_data.get("reason") == "template_mapping_conflict"
        assert len(await self._template_rows(product, key)) == 1
        assert await self._process_rows(other_key) == []

    async def test_import_new_version_when_draft_exists(self) -> None:
        """目标定义存在未发布草稿时新模板版本拒绝 draft_conflict 且不写不改。"""
        service = self._service()
        product = self.slug("provider")
        key = self.slug("tpl")
        draft_xml = _sample_xml("草稿版本", "p_d1")
        await service.import_template(product, self._req(key, "1.0.0", xml=draft_xml, publish=False))
        with pytest.raises(WorkflowDefinitionStateError) as caught:
            await service.import_template(
                product,
                self._req(key, "2.0.0", xml=_sample_xml("升级版本", "p_d2"), publish=True),
            )
        assert caught.value.code == 60010
        data = cast("ConcurrentStableDict[str, object]", caught.value.data)
        assert data.get("reason") == "draft_conflict"
        assert data.get("draft_definition_version") == 1
        assert len(await self._template_rows(product, key)) == 1
        rows = await self._process_rows(key)
        assert len(rows) == 1 and rows[0].status == "draft"
        assert await self._events(key) == []


class TestImportFailureAndConcurrency(_TemplateCase):
    """校验失败落 failed 行、重试恢复与并发 / 回滚分支。"""

    async def test_invalid_xml_records_failed_and_repeat_updates_same_row(self) -> None:
        """非法 XML 落 failed 行不碰 wf_process；同键同摘要重复提交复用该行。"""
        service = self._service()
        product = self.slug("provider")
        key = self.slug("bad")
        req = self._req(key, xml="<not-bpmn")
        with pytest.raises(WorkflowDefinitionInvalidError) as first_err:
            await service.import_template(product, req)
        assert first_err.value.code == 60006
        data = cast("ConcurrentStableDict[str, object]", first_err.value.data)
        assert data.get("reason") == "parse_error"
        assert data.get("errors")
        assert data.get("product_key") == product
        assert data.get("template_key") == key
        assert data.get("template_version") == "1.0.0"
        assert data.get("definition_key") == key
        assert data.get("content_hash") == _sha256("<not-bpmn")
        assert data.get("import_status") == PROCESS_TEMPLATE_STATUS_FAILED
        assert await self._process_rows(key) == []

        rows = await self._template_rows(product, key)
        assert len(rows) == 1
        row = rows[0]
        row_id = int(row.id)
        assert row.import_status == PROCESS_TEMPLATE_STATUS_FAILED
        assert row.process_id is None and row.imported_version is None
        assert row.error_message is not None and len(row.error_message) <= 512
        assert row.imported_at is not None
        assert row.name == key

        with pytest.raises(WorkflowDefinitionInvalidError) as second_err:
            await service.import_template(product, req)
        assert second_err.value.code == 60006
        rows_after = await self._template_rows(product, key)
        assert len(rows_after) == 1
        assert int(rows_after[0].id) == row_id
        assert rows_after[0].import_status == PROCESS_TEMPLATE_STATUS_FAILED
        assert await self._process_rows(key) == []

    async def test_validation_failure_then_same_hash_retry_succeeds(self) -> None:
        """首次校验超时（data 为空）落 failed，同键同摘要重试成功转 imported 并发事件。"""
        validator = cast(
            "DefinitionValidator",
            _FlakyValidator(ParsedDefinition(process_id="p", name="重试成功流程")),
        )
        service = self._service(validator=validator)
        product = self.slug("provider")
        key = self.slug("retry")
        req = self._req(key, xml=_sample_xml("重试样例"))
        with pytest.raises(WorkflowEngineError) as first_err:
            await service.import_template(product, req)
        assert first_err.value.code == 60009
        error_data = cast("ConcurrentStableDict[str, object]", first_err.value.data)
        assert error_data.get("import_status") == PROCESS_TEMPLATE_STATUS_FAILED
        assert await self._process_rows(key) == []
        failed_rows = await self._template_rows(product, key)
        assert len(failed_rows) == 1
        failed_id = int(failed_rows[0].id)
        assert failed_rows[0].import_status == PROCESS_TEMPLATE_STATUS_FAILED

        result = await service.import_template(product, req)
        assert result.outcome == PROCESS_TEMPLATE_OUTCOME_IMPORTED
        assert int(result.id) == failed_id
        assert result.import_status == PROCESS_TEMPLATE_STATUS_IMPORTED
        assert result.process_id is not None
        assert result.imported_version == 1
        assert result.error_message is None
        assert result.name == "重试成功流程"
        processes = await self._process_rows(key)
        assert len(processes) == 1 and processes[0].status == "published"
        events = await self._events(key)
        assert len(events) == 1 and dict(events[0].payload) == {"definition_key": key, "version": "1"}

    async def test_stale_read_in_lock_skip_and_conflict(self) -> None:
        """锁外短读为空后，锁内复核同键同摘要跳过 / 同键异摘要冲突。"""
        service = self._service()
        product = self.slug("provider")
        key = self.slug("stale")
        xml = _sample_xml("并发样例")
        await service.import_template(product, self._req(key, xml=xml))

        stale_skip_service = self._service()

        async def _none_find(*_args: object, **_kwargs: object) -> None:
            return None

        self.monkeypatch.setattr(stale_skip_service, "_find_template", _none_find)
        skipped = await stale_skip_service.import_template(product, self._req(key, xml=xml))
        assert skipped.outcome == PROCESS_TEMPLATE_OUTCOME_SKIPPED
        assert len(await self._process_rows(key)) == 1
        assert len(await self._events(key)) == 1

        stale_conflict_service = self._service()
        self.monkeypatch.setattr(stale_conflict_service, "_find_template", _none_find)
        with pytest.raises(WorkflowDefinitionStateError) as caught:
            await stale_conflict_service.import_template(
                product,
                self._req(key, xml=_sample_xml("并发异内容", "p_stale_other")),
            )
        assert caught.value.code == 60010
        assert cast("ConcurrentStableDict[str, object]", caught.value.data).get("reason") == ("template_hash_conflict")

    async def test_record_failure_stale_recheck_imported_and_hash_conflict(self) -> None:
        """校验失败后锁内复核：已并发导入同摘要返回 skipped；异摘要拒绝冲突。"""
        service = self._service()
        product = self.slug("provider")
        key = self.slug("recheck")
        xml = _sample_xml("复核样例")
        await service.import_template(product, self._req(key, xml=xml))

        async def _none_find(*_args: object, **_kwargs: object) -> None:
            return None

        skip_service = self._service(validator=cast("DefinitionValidator", _FailValidator()))
        self.monkeypatch.setattr(skip_service, "_find_template", _none_find)
        skipped = await skip_service.import_template(product, self._req(key, xml=xml))
        assert skipped.outcome == PROCESS_TEMPLATE_OUTCOME_SKIPPED
        assert len(await self._process_rows(key)) == 1
        assert len(await self._events(key)) == 1

        conflict_service = self._service(validator=cast("DefinitionValidator", _FailValidator()))
        self.monkeypatch.setattr(conflict_service, "_find_template", _none_find)
        changed_xml = _sample_xml("复核异内容", "p_recheck_other")
        with pytest.raises(WorkflowDefinitionStateError) as caught:
            await conflict_service.import_template(product, self._req(key, xml=changed_xml))
        assert caught.value.code == 60010
        assert cast("ConcurrentStableDict[str, object]", caught.value.data).get("reason") == ("template_hash_conflict")

    async def test_lock_integrity_error_and_update_missing_rollback(self) -> None:
        """锁拒绝 / 唯一约束冲突映射 60010 并回滚；登记行更新消失映射 60010。"""
        product = self.slug("provider")
        lock_key = self.slug("lock")
        denied = self._service(lock=_DenyLock())
        with pytest.raises(WorkflowDefinitionStateError) as lock_err:
            await denied.import_template(product, self._req(lock_key))
        assert lock_err.value.code == 60010
        assert cast("ConcurrentStableDict[str, object]", lock_err.value.data).get("reason") == ("concurrent_conflict")
        assert await self._template_rows(product, lock_key) == []
        assert await self._process_rows(lock_key) == []

        integrity_key = self.slug("integrity")
        integrity_service = self._service()

        async def _boom(_self: object, **_values: object) -> WfProcessTemplate:
            raise IntegrityError("INSERT", {}, Exception("duplicate"))

        self.monkeypatch.setattr(WfProcessTemplateRepository, "create", _boom)
        with pytest.raises(WorkflowDefinitionStateError) as integrity_err:
            await integrity_service.import_template(product, self._req(integrity_key))
        assert integrity_err.value.code == 60010
        assert cast("ConcurrentStableDict[str, object]", integrity_err.value.data).get("reason") == (
            "concurrent_conflict"
        )
        assert await self._template_rows(product, integrity_key) == []
        assert await self._process_rows(integrity_key) == []
        assert await self._events(integrity_key) == []

        self.monkeypatch.undo()
        update_key = self.slug("update")
        update_service = self._service()
        bad_req = self._req(update_key, xml="<not-bpmn")
        with pytest.raises(WorkflowDefinitionInvalidError):
            await update_service.import_template(product, bad_req)
        rows_before = await self._template_rows(product, update_key)
        assert len(rows_before) == 1
        original_id = int(rows_before[0].id)

        async def _missing(_self: object, _item_id: int, **_values: object) -> None:
            return None

        self.monkeypatch.setattr(WfProcessTemplateRepository, "update", _missing)
        with pytest.raises(WorkflowDefinitionStateError) as update_err:
            await update_service.import_template(product, bad_req)
        assert update_err.value.code == 60010
        assert cast("ConcurrentStableDict[str, object]", update_err.value.data).get("reason") == ("concurrent_conflict")
        rows_after = await self._template_rows(product, update_key)
        assert len(rows_after) == 1 and int(rows_after[0].id) == original_id
        assert rows_after[0].import_status == PROCESS_TEMPLATE_STATUS_FAILED


class TestImportQuery(_TemplateCase):
    """管理端点查询服务语义：筛选、分页、排序、详情与参数非法。"""

    async def test_list_filters_pagination_and_detail(self) -> None:
        """多条件筛选 / 分页 / 排序 / 详情；不存在 60001；状态非法 10001。"""
        service = self._service()
        product_a = self.slug("pa")
        product_b = self.slug("pb")
        key_a = self.slug("keya")
        key_b = self.slug("keyb")
        imported = await service.import_template(product_a, self._req(key_a, "1.0.0", xml=_sample_xml("流程A")))
        with pytest.raises(WorkflowDefinitionInvalidError):
            await service.import_template(product_a, self._req(key_a, "2.0.0", xml="<not-bpmn"))
        await service.import_template(product_b, self._req(key_b, "1.0.0", xml=_sample_xml("流程B")))

        all_page = await service.list_templates(BasePageQuery())
        assert all_page.total >= 3
        assert len(all_page.list) >= 3
        assert all_page.page == 1 and all_page.size == 20

        by_template = await service.list_templates(BasePageQuery(), template_key=key_a)
        assert by_template.total == 2
        by_product = await service.list_templates(BasePageQuery(), product_key=product_a)
        assert by_product.total == 2
        by_definition = await service.list_templates(BasePageQuery(), definition_key=key_a)
        assert by_definition.total == 2
        by_version = await service.list_templates(BasePageQuery(), product_key=product_a, template_version="2.0.0")
        assert by_version.total == 1
        failed = await service.list_templates(
            BasePageQuery(),
            product_key=product_a,
            template_version="2.0.0",
            import_status="failed",
        )
        assert failed.total == 1
        assert failed.list[0].import_status == PROCESS_TEMPLATE_STATUS_FAILED
        imported_only = await service.list_templates(
            BasePageQuery(),
            product_key=product_a,
            template_key=key_a,
            definition_key=key_a,
            template_version="1.0.0",
            import_status="imported",
        )
        assert imported_only.total == 1 and imported_only.list[0].id == imported.id

        page = await service.list_templates(
            BasePageQuery(page=2, size=1, order_by="id", order=ConcurrentStableList(("asc",))),
            product_key=product_a,
        )
        assert page.total == 2
        assert len(page.list) == 1 and page.page == 2 and page.size == 1

        detail = await service.get_template(int(imported.id))
        assert detail.id == imported.id
        assert detail.product_key == product_a and detail.definition_key == key_a
        assert detail.content_hash == imported.content_hash

        with pytest.raises(WorkflowDefinitionNotFoundError) as missing:
            await service.get_template(999999999)
        assert missing.value.code == 60001
        assert cast("ConcurrentStableDict[str, object]", missing.value.data).get("reason") == ("template_not_found")
        with pytest.raises(ParamError) as bad_status:
            await service.list_templates(BasePageQuery(), import_status="unknown")
        assert bad_status.value.code == 10001

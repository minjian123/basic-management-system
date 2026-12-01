"""租户自建字段服务（Kiwi 3179）：登记校验、建列编排三态、编辑与重试。

DDL 执行器是构造入参，本用例以**记录型执行器替身**驱动 `active` / `failed` 两条分支
（真实 `ALTER TABLE` 属初始化通道，绝不在此执行）；建列关闭态（测试 / 生产缺省）只落 `pending`。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import cast

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.exceptions import (
    FormFieldKeyConflictError,
    FormFieldTypeInvalidError,
    FormNotCustomizableError,
    NotFoundError,
    ParamError,
)
from bms_core.db.session import DbSession
from bms_core.events.base import EventEnvelope
from bms_core.lock.base import BaseDistributedLock
from bms_core.models.platform.form_design import (
    DDL_STATUS_ACTIVE,
    DDL_STATUS_FAILED,
    DDL_STATUS_PENDING,
    SysFieldExt,
)
from bms_core.optionset.base import OptionItem
from bms_core.optionset.local import LocalOptionSetRegistry
from bms_core.optionset.manifest import ManifestOptionSet, OptionSetRecord
from bms_core.outbox.base import BaseOutboxStore
from bms_platform.domains.form_design.ports import FormMetadataPort
from bms_platform.domains.form_design.repositories.adapters import OptionSetAdapter
from bms_platform.domains.form_design.repositories.field_ext_i18n import FieldExtI18nRepository
from bms_platform.domains.form_design.repositories.layout import FieldExtRepository
from bms_platform.domains.form_design.services.ddl import DdlOutcome, FormDdlExecutor
from bms_platform.domains.form_design.services.field_ext import EXT_FIELD_EVENT, ExtFieldService
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3179)

_OPTION_SET_KEY = "bms.form_design.ext.status"
"""本用例独占的选项集标识。"""


@dataclass(frozen=True)
class _Snapshot:
    """表单元数据快照替身（服务只读表名与表单标识）。"""

    form_code: str
    form_id: int = 1
    table_name: str | None = "sys_role"
    fields: ConcurrentStableFrozenList[object] = field(default_factory=lambda: ConcurrentStableFrozenList[object]())


class _MetadataPort:
    """元数据读面替身：按构造快照回带（None 表示业务码不可定制）。"""

    def __init__(self, *, table_name: str | None = "sys_role", exists: bool = True) -> None:
        """初始化。

        Args:
            table_name: 快照里的物理表名（None 表示清单解析不到）。
            exists: 业务码是否存在。
        """
        self._table_name = table_name
        self._exists = exists

    async def load(self, form_code: str) -> _Snapshot | None:
        """回带构造时给定的快照。

        Args:
            form_code: 表单标识。

        Returns:
            _Snapshot | None: 快照。
        """
        if not self._exists:
            return None
        return _Snapshot(form_code=form_code, table_name=self._table_name)


class _DdlExecutor:
    """DDL 执行器替身：成功版回执行结果、失败版抛建列失败（不执行任何语句）。"""

    def __init__(self, *, fail: bool = False) -> None:
        """初始化。

        Args:
            fail: 是否模拟建列失败。
        """
        self._fail = fail
        self.calls: ConcurrentStableList[str] = ConcurrentStableList()

    async def add_column(self, field: SysFieldExt, *, comment: str) -> DdlOutcome:
        """记录调用并返回结果（或抛错）。

        Args:
            field: 自建字段行。
            comment: 列注释。

        Returns:
            DdlOutcome: 执行结果。

        Raises:
            FormDdlFailedError: 模拟建列失败。
        """
        del comment
        from bms_core.core.exceptions import FormDdlFailedError

        self.calls.add(field.field_key)
        if self._fail:
            raise FormDdlFailedError("模拟建列失败")
        return DdlOutcome(column_name=field.column_name, created=True)


class _OutboxStore:
    """发件箱替身：只记录入队信封（不落库）。"""

    def __init__(self) -> None:
        """初始化空信封清单。"""
        self.events: ConcurrentStableList[EventEnvelope] = ConcurrentStableList()

    async def enqueue(self, session: DbSession, envelope: EventEnvelope) -> None:
        """记录信封。

        Args:
            session: 会话（替身忽略）。
            envelope: 事件信封。
        """
        del session
        self.events.add(envelope)


class _NoopLock:
    """分布式锁替身：DDL 关闭态下不会被调用，仅满足构造。"""


def _option_sets() -> OptionSetAdapter:
    """登记本用例的选项集并包成端口。

    Returns:
        OptionSetAdapter: 选项集端口。
    """
    registry = LocalOptionSetRegistry()
    registry.register(
        ManifestOptionSet(
            OptionSetRecord(
                option_set_key=_OPTION_SET_KEY,
                name="测试状态",
                items=ConcurrentStableFrozenList(
                    (OptionItem(value="enabled", label="启用"), OptionItem(value="disabled", label="停用"))
                ),
            )
        )
    )
    return OptionSetAdapter(registry)


class TestFieldExtService(PlatformTenantDbCase):
    """自建字段服务：读、写、重试三条链路。"""

    def _service(
        self,
        *,
        metadata: _MetadataPort | None = None,
        ddl: _DdlExecutor | None = None,
        allow_runtime_ddl: bool = False,
        outbox: _OutboxStore | None = None,
    ) -> ExtFieldService:
        """构造自建字段服务（依赖全部走真仓储 + 端口替身）。

        Args:
            metadata: 元数据读面替身（None 用默认可定制快照）。
            ddl: DDL 执行器替身（None 用成功版）。
            allow_runtime_ddl: 是否允许请求路径建列。
            outbox: 发件箱替身（None 新建）。

        Returns:
            ExtFieldService: 服务实例。
        """
        return ExtFieldService(
            session=self.session,
            uow=self.uow,
            fields=FieldExtRepository(self.session),
            i18n=FieldExtI18nRepository(self.session),
            metadata=cast("FormMetadataPort", metadata or _MetadataPort()),
            option_sets=_option_sets(),
            outbox=cast("BaseOutboxStore", outbox or _OutboxStore()),
            lock=cast("BaseDistributedLock", _NoopLock()),
            ddl_executor=cast("FormDdlExecutor", ddl or _DdlExecutor()),
            tenant="ns_tenant",
            invalidate=self._record_invalidation,
            allow_runtime_ddl=allow_runtime_ddl,
        )

    async def _record_invalidation(self, form_code: str) -> None:
        """记录缓存失效回调（服务写后必调）。

        Args:
            form_code: 表单标识。
        """
        self.__dict__.setdefault("_invalidated", ConcurrentStableList()).add(form_code)

    async def test_list_fields_requires_customizable_form(self) -> None:
        """业务码不可定制时拒（40401）。"""
        with pytest.raises(FormNotCustomizableError):
            await self._service(metadata=_MetadataPort(exists=False)).list_fields(self.slug("absent"))

    async def test_list_fields_returns_rows(self) -> None:
        """列出该表单的自建字段（按 sort 升序）。"""
        form_code = self.slug("list")
        await self.create_ext_field(form_code=form_code, suffix="b", sort=2)
        await self.create_ext_field(form_code=form_code, suffix="a", sort=1)

        rows = await self._service().list_fields(form_code)

        assert [row.field_key for row in rows] == [self.slug("a"), self.slug("b")]

    async def test_names_returns_i18n_text(self) -> None:
        """按语言优先级取自建字段名（多语言附表优先）。"""
        form_code = self.slug("names")
        row = await self.create_ext_field(form_code=form_code, suffix="n", name="主表名")
        await self.create_ext_field_i18n(field_id=int(row.id), names=ConcurrentStableFrozenDict({"zh-CN": "中文名"}))
        service = self._service()

        names = await service.names(ConcurrentStableList((row,)), locales=ConcurrentStableList(("zh-CN",)))

        assert dict(names) == {int(row.id): "中文名"}

    async def test_create_rejects_bad_field_key(self) -> None:
        """字段键形态非法（10001）。"""
        with pytest.raises(ParamError):
            await self._service().create_field(
                form_code=self.slug("bad"),
                field_key="Bad Key",
                name="名",
                field_type="text",
                option_set_key=None,
            )

    async def test_create_rejects_unknown_type(self) -> None:
        """类型不在白名单（40404）。"""
        with pytest.raises(FormFieldTypeInvalidError):
            await self._service().create_field(
                form_code=self.slug("bad2"),
                field_key=self.slug("f"),
                name="名",
                field_type="rich_text",
                option_set_key=None,
            )

    async def test_create_requires_option_set_for_enum(self) -> None:
        """枚举类型缺选项集标识（40404）。"""
        with pytest.raises(FormFieldTypeInvalidError):
            await self._service().create_field(
                form_code=self.slug("bad3"),
                field_key=self.slug("f"),
                name="名",
                field_type="option",
                option_set_key=None,
            )

    async def test_create_rejects_unregistered_option_set(self) -> None:
        """选项集未登记（40404）。"""
        with pytest.raises(FormFieldTypeInvalidError):
            await self._service().create_field(
                form_code=self.slug("bad4"),
                field_key=self.slug("f"),
                name="名",
                field_type="option",
                option_set_key="bms.not.registered",
            )

    async def test_create_accepts_registered_option_set(self) -> None:
        """枚举字段指定**已登记**选项集可建（落 pending，等初始化建列）。"""
        row = await self._service().create_field(
            form_code=self.slug("opt"),
            field_key=self.slug("f"),
            name="枚举字段",
            field_type="option",
            option_set_key=_OPTION_SET_KEY,
        )

        assert (row.option_set_key, row.ddl_status) == (_OPTION_SET_KEY, DDL_STATUS_PENDING)

    async def test_create_rejects_option_set_for_plain_type(self) -> None:
        """非枚举类型不得指定选项集（40404）。"""
        with pytest.raises(FormFieldTypeInvalidError):
            await self._service().create_field(
                form_code=self.slug("bad5"),
                field_key=self.slug("f"),
                name="名",
                field_type="text",
                option_set_key=_OPTION_SET_KEY,
            )

    async def test_create_requires_customizable_form(self) -> None:
        """业务码不可定制（40401）。"""
        with pytest.raises(FormNotCustomizableError):
            await self._service(metadata=_MetadataPort(exists=False)).create_field(
                form_code=self.slug("bad6"),
                field_key=self.slug("f"),
                name="名",
                field_type="text",
                option_set_key=None,
            )

    async def test_create_requires_resolvable_table(self) -> None:
        """物理表不可解析（40401）。"""
        with pytest.raises(FormNotCustomizableError):
            await self._service(metadata=_MetadataPort(table_name=None)).create_field(
                form_code=self.slug("bad7"),
                field_key=self.slug("f"),
                name="名",
                field_type="text",
                option_set_key=None,
            )

    async def test_create_rejects_enabled_duplicate(self) -> None:
        """同键启用字段已存在（40402）。"""
        form_code = self.slug("dup")
        await self.create_ext_field(form_code=form_code, suffix="f")

        with pytest.raises(FormFieldKeyConflictError):
            await self._service().create_field(
                form_code=form_code,
                field_key=self.slug("f"),
                name="名",
                field_type="text",
                option_set_key=None,
            )

    async def test_create_revives_disabled_field(self) -> None:
        """同键停用字段可恢复（复用同一列，不新增行）。"""
        form_code = self.slug("revive")
        existing = await self.create_ext_field(form_code=form_code, suffix="f", status="disabled")

        row = await self._service().create_field(
            form_code=form_code,
            field_key=self.slug("f"),
            name="  恢复名  ",
            field_type="text",
            option_set_key=None,
        )

        assert row.id == existing.id
        assert (row.status, row.ddl_status, row.name) == ("enabled", DDL_STATUS_PENDING, "恢复名")

    async def test_create_keeps_pending_when_runtime_ddl_disabled(self) -> None:
        """建列关闭态只落 `pending`（等初始化通道补列），不发建列调用。"""
        form_code = self.slug("pending")
        ddl = _DdlExecutor()

        row = await self._service(ddl=ddl).create_field(
            form_code=form_code,
            field_key=self.slug("f"),
            name="名",
            field_type="text",
            option_set_key=None,
        )

        assert row.ddl_status == DDL_STATUS_PENDING
        assert not ddl.calls

    async def test_create_marks_active_when_ddl_succeeds(self) -> None:
        """建列成功置 `active`（执行器替身回结果，不执行语句）。"""
        form_code = self.slug("active")
        ddl = _DdlExecutor()
        outbox = _OutboxStore()

        row = await self._service(ddl=ddl, allow_runtime_ddl=True, outbox=outbox).create_field(
            form_code=form_code,
            field_key=self.slug("f"),
            name="名",
            field_type="text",
            option_set_key=None,
        )

        assert row.ddl_status == DDL_STATUS_ACTIVE
        assert list(ddl.calls) == [self.slug("f")]
        assert [event.event_type for event in outbox.events] == [EXT_FIELD_EVENT]

    async def test_create_marks_failed_when_ddl_raises(self) -> None:
        """建列失败置 `failed` 且不抛（失败信息随行下发，可重试）。"""
        form_code = self.slug("failed")

        row = await self._service(ddl=_DdlExecutor(fail=True), allow_runtime_ddl=True).create_field(
            form_code=form_code,
            field_key=self.slug("f"),
            name="名",
            field_type="text",
            option_set_key=None,
        )

        assert row.ddl_status == DDL_STATUS_FAILED

    async def test_create_invalidates_cache(self) -> None:
        """写后失效该表单的布局与字段缓存。"""
        form_code = self.slug("invalidate")

        await self._service().create_field(
            form_code=form_code,
            field_key=self.slug("f"),
            name="名",
            field_type="text",
            option_set_key=None,
        )

        assert form_code in cast("ConcurrentStableList[str]", self.__dict__["_invalidated"])

    async def test_update_missing_field(self) -> None:
        """字段不存在（10002）。"""
        with pytest.raises(NotFoundError):
            await self._service().update_field(
                field_id=9_000_000_000_000_000_001,
                name="名",
                status=None,
                option_set_key=None,
                sort=None,
            )

    async def test_update_rejects_bad_status(self) -> None:
        """状态非法（40404）。"""
        form_code = self.slug("upd1")
        row = await self.create_ext_field(form_code=form_code, suffix="f")

        with pytest.raises(FormFieldTypeInvalidError):
            await self._service().update_field(
                field_id=int(row.id), name=None, status="frozen", option_set_key=None, sort=None
            )

    async def test_update_rejects_unregistered_option_set(self) -> None:
        """改选项集但未登记（40404）。"""
        form_code = self.slug("upd2")
        row = await self.create_ext_field(form_code=form_code, suffix="f", field_type="option")

        with pytest.raises(FormFieldTypeInvalidError):
            await self._service().update_field(
                field_id=int(row.id), name=None, status=None, option_set_key="bms.not.registered", sort=None
            )

    async def test_update_rejects_option_set_for_plain_field(self) -> None:
        """非枚举字段不得指定选项集（40404）。"""
        form_code = self.slug("upd3")
        row = await self.create_ext_field(form_code=form_code, suffix="f", field_type="text")

        with pytest.raises(FormFieldTypeInvalidError):
            await self._service().update_field(
                field_id=int(row.id), name=None, status=None, option_set_key=_OPTION_SET_KEY, sort=None
            )

    async def test_update_renames_and_disables(self) -> None:
        """改名 + 停用：行状态与多语言名同步、发事件、不删列。"""
        form_code = self.slug("upd4")
        row = await self.create_ext_field(form_code=form_code, suffix="f")
        outbox = _OutboxStore()

        updated = await self._service(outbox=outbox).update_field(
            field_id=int(row.id), name="  新名  ", status="disabled", option_set_key=None, sort=3
        )

        assert (updated.name, updated.status, updated.sort) == ("新名", "disabled", 3)
        assert [event.event_type for event in outbox.events] == [EXT_FIELD_EVENT]
        i18n = await FieldExtI18nRepository(self.session).load_names(
            ConcurrentStableList((int(row.id),)), locales=ConcurrentStableList(("zh-CN",))
        )
        assert dict(i18n) == {int(row.id): "新名"}

    async def test_retry_missing_field(self) -> None:
        """重试时字段不存在（10002）。"""
        with pytest.raises(NotFoundError):
            await self._service().retry_field(field_id=9_000_000_000_000_000_002)

    async def test_retry_resets_to_pending_when_runtime_ddl_disabled(self) -> None:
        """建列关闭态重试只把行置回 `pending`。"""
        form_code = self.slug("retry1")
        row = await self.create_ext_field(form_code=form_code, suffix="f", ddl_status=DDL_STATUS_FAILED)

        retried = await self._service().retry_field(field_id=int(row.id))

        assert retried.ddl_status == DDL_STATUS_PENDING

    async def test_retry_marks_active_when_ddl_succeeds(self) -> None:
        """建列打开态重试成功置 `active`。"""
        form_code = self.slug("retry2")
        row = await self.create_ext_field(form_code=form_code, suffix="f", ddl_status=DDL_STATUS_FAILED)

        retried = await self._service(ddl=_DdlExecutor(), allow_runtime_ddl=True).retry_field(field_id=int(row.id))

        assert retried.ddl_status == DDL_STATUS_ACTIVE

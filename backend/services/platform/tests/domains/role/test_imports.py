# pyright: reportPrivateUsage=false
"""角色导入定义（Kiwi 3147）：预取、四类行校验与写行留痕。

`imports.py` 只导入角色主数据（角色码 / 名称 / 状态），恒为 `custom`，不开放 `role_type`、不做
权限分配。文件头关掉 `reportPrivateUsage`：预取结果 `_RolePreload` 是模块私有值对象，用例须
读取它的 `existing` / `duplicates` 两字段才能断言预取口径。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import cast

import pytest

from bms_core.audit.base import AuditCapturer, FieldChange
from bms_core.audit.null import NullAuditCapturer
from bms_core.config.base import BaseConfigSource
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableList,
)
from bms_core.db.session import DbSession
from bms_core.db.unit_of_work import UnitOfWork
from bms_core.events.base import EventEnvelope
from bms_core.models.platform.role import ROLE_TYPE_CUSTOM, SysRole
from bms_core.transfer.definition import ImportRowContext
from bms_core.transfer.importer import ParsedRow
from bms_platform.domains.role.imports import RoleImportDefinition
from bms_platform.domains.role.repositories.role import RoleRepository, UserRoleRepository
from bms_platform.domains.role.services.role import RoleService
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3147)

_ServiceFactory = Callable[[DbSession, UnitOfWork], RoleService]
"""服务工厂签名（与 `RoleImportDefinition` 的入参一致）。"""


class _RoleConfigProbe(BaseConfigSource):
    """系统参数取数替身：按需回带 `role.code_pattern`（None = 不返回，走代码缺省）。"""

    auto_register = False

    def __init__(self, pattern: str | None = None) -> None:
        """初始化。

        Args:
            pattern: 角色码格式（None 表示参数未配置）。
        """
        self._pattern = pattern

    async def get_many(self, keys: ConcurrentStableList[str]) -> ConcurrentStableDict[str, str]:
        """按请求键回带固定值。

        Args:
            keys: 参数键序列。

        Returns:
            ConcurrentStableDict[str, str]: 键值表（未配置时为空）。
        """
        del keys
        if self._pattern is None:
            return ConcurrentStableDict()
        return ConcurrentStableDict({"role.code_pattern": self._pattern})


class _RecordingAudit(NullAuditCapturer):
    """记录型审计捕获器：保留每次 capture 的表名 / 主键 / 字段，供留痕断言。"""

    auto_register = False

    def __init__(self) -> None:
        """初始化空记录清单。"""
        self.calls: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()

    def capture(
        self,
        *,
        table: str,
        model_id: int,
        changes: ConcurrentStableList[FieldChange],
        actor: int | None = None,
    ) -> EventEnvelope:
        """记录一次捕获并走占位实现（不落库）。

        Args:
            table: 逻辑表名。
            model_id: 记录主键。
            changes: 字段变更列表。
            actor: 操作人。

        Returns:
            EventEnvelope: 占位信封。
        """
        fields: ConcurrentStableList[str] = ConcurrentStableList()
        for change in changes:
            fields.add(change.field)
        self.calls.add(ConcurrentStableDict({"table": table, "model_id": model_id, "fields": fields, "actor": actor}))
        return super().capture(table=table, model_id=model_id, changes=changes, actor=actor)


def _factory(pattern: str | None = None) -> _ServiceFactory:
    """构造服务工厂（按会话 / 工作单元创建 `RoleService`）。

    Args:
        pattern: 角色码格式参数。

    Returns:
        _ServiceFactory: 服务工厂。
    """
    config = _RoleConfigProbe(pattern)

    def build(session: DbSession, uow: UnitOfWork) -> RoleService:
        return RoleService(RoleRepository(session), UserRoleRepository(session), uow, config)

    return build


def _row(row_no: int, *, code: object, name: object = "导入角色", status: object = "enabled") -> ParsedRow:
    """构造一条解析行。

    Args:
        row_no: Excel 数据行号。
        code: 角色码原值。
        name: 角色名称原值。
        status: 状态原值。

    Returns:
        ParsedRow: 解析行值对象。
    """
    return ParsedRow(
        row_no=row_no,
        values=ConcurrentStableFrozenDict({"code": code, "name": name, "status": status}),
    )


async def _load_by_code(session: DbSession, code: str) -> SysRole | None:
    """按角色码回读记录。

    Args:
        session: 租户库会话。
        code: 角色码。

    Returns:
        SysRole | None: 角色记录。
    """
    return await RoleRepository(session).get_by_code(code)


class TestRoleImportShape(PlatformTenantDbCase):
    """列集与定义元数据。"""

    async def test_columns_are_fixed_three(self) -> None:
        """三列固定：角色码必填 64、名称必填 128、状态四选一且非必填。"""
        definition = RoleImportDefinition(service_factory=_factory())

        columns = list(definition.columns)
        assert [column.key for column in columns] == ["code", "name", "status"]
        assert [column.required for column in columns] == [True, True, False]
        assert [column.max_length for column in columns] == [64, 128, 16]
        assert list(columns[2].choices) == ["enabled", "disabled", "启用", "禁用"]

    async def test_definition_metadata(self) -> None:
        """业务标识 / 标题 / 写权限为角色新建（复用 `role:create`）。"""
        definition = RoleImportDefinition(service_factory=_factory())

        assert definition.biz == "roles"
        assert definition.title == "角色"
        assert definition.write_permission == "role:create"


class TestRoleImportPreload(PlatformTenantDbCase):
    """预取：库内已存在码 + 文件内重复码。"""

    async def test_collects_existing_and_duplicates(self) -> None:
        """库内已存在的码进入 `existing`，文件内重复的码进入 `duplicates`。"""
        await self.create_role(suffix="exists")
        definition = RoleImportDefinition(service_factory=_factory())
        rows = ConcurrentStableList(
            (
                _row(2, code=self.ns.code("exists")),
                _row(3, code=self.ns.code("dup")),
                _row(4, code=self.ns.code("dup")),
                _row(5, code=self.ns.code("fresh")),
            )
        )

        preload = await definition.preload(self.session, rows)

        assert list(preload.existing) == [self.ns.code("exists")]
        assert list(preload.duplicates) == [self.ns.code("dup")]

    async def test_skips_non_string_and_blank_codes(self) -> None:
        """非字符串与空白角色码不参与统计（也不进查询集合）。"""
        definition = RoleImportDefinition(service_factory=_factory())
        rows = ConcurrentStableList(
            (
                _row(2, code=None),
                _row(3, code="   "),
                _row(4, code=12345),
                _row(5, code=self.ns.code("only")),
            )
        )

        preload = await definition.preload(self.session, rows)

        assert not preload.existing
        assert not preload.duplicates


class TestRoleImportValidateRow(PlatformTenantDbCase):
    """行校验：格式 / 已存在 / 文件内重复 / 状态四类。"""

    async def test_valid_row_passes(self) -> None:
        """格式合法且未冲突的行无错误。"""
        definition = RoleImportDefinition(service_factory=_factory())
        rows = ConcurrentStableList((_row(2, code=self.ns.code("good")),))
        preload = await definition.preload(self.session, rows)

        errors = await definition.validate_row(rows[0], preload, config=None)

        assert not errors

    async def test_invalid_code_reports_format(self) -> None:
        """不合缺省格式的角色码报「角色码格式非法」。"""
        definition = RoleImportDefinition(service_factory=_factory())
        rows = ConcurrentStableList((_row(2, code="Bad Code"),))
        preload = await definition.preload(self.session, rows)

        errors = await definition.validate_row(rows[0], preload, config=None)

        assert [error.field for error in errors] == ["code"]
        assert errors[0].message == "角色码格式非法"

    async def test_custom_pattern_from_config(self) -> None:
        """配置了更严格的 `role.code_pattern` 时按参数判定（缺省格式可过、参数格式不过）。"""
        definition = RoleImportDefinition(service_factory=_factory())
        rows = ConcurrentStableList((_row(2, code=self.ns.code("cfg")),))
        preload = await definition.preload(self.session, rows)

        errors = await definition.validate_row(rows[0], preload, config=_RoleConfigProbe(r"^only_[a-z]+$"))

        assert [error.message for error in errors] == ["角色码格式非法"]

    async def test_existing_code_reports(self) -> None:
        """库内已存在的码报「角色码已存在」。"""
        await self.create_role(suffix="taken")
        definition = RoleImportDefinition(service_factory=_factory())
        rows = ConcurrentStableList((_row(2, code=self.ns.code("taken")),))
        preload = await definition.preload(self.session, rows)

        errors = await definition.validate_row(rows[0], preload, config=None)

        assert [error.message for error in errors] == ["角色码已存在"]

    async def test_duplicate_in_file_reports(self) -> None:
        """文件内重复的码报「角色码在文件内重复」。"""
        definition = RoleImportDefinition(service_factory=_factory())
        rows = ConcurrentStableList((_row(2, code=self.ns.code("same")), _row(3, code=self.ns.code("same"))))
        preload = await definition.preload(self.session, rows)

        errors = await definition.validate_row(rows[0], preload, config=None)

        assert [error.message for error in errors] == ["角色码在文件内重复"]

    async def test_invalid_status_reports(self) -> None:
        """状态取值非法报「状态取值非法」。"""
        definition = RoleImportDefinition(service_factory=_factory())
        rows = ConcurrentStableList((_row(2, code=self.ns.code("bad-status"), status="weird"),))
        preload = await definition.preload(self.session, rows)

        errors = await definition.validate_row(rows[0], preload, config=None)

        assert [error.field for error in errors] == ["status"]

    async def test_multiple_errors_are_accumulated(self) -> None:
        """同一行的多个问题一次性给全（不在第一个错误处短路）。"""
        await self.create_role(suffix="multi")
        definition = RoleImportDefinition(service_factory=_factory())
        rows = ConcurrentStableList(
            (_row(2, code=self.ns.code("multi"), status="nope"), _row(3, code=self.ns.code("multi")))
        )
        preload = await definition.preload(self.session, rows)

        errors = await definition.validate_row(rows[0], preload, config=None)

        assert {error.message for error in errors} == {"角色码在文件内重复", "角色码已存在", "状态取值非法"}


class TestRoleImportWriteRow(PlatformTenantDbCase):
    """写单行：恒为自定义角色、复用 `RoleService.create_role`、可选审计留痕。"""

    async def test_write_row_creates_custom_role(self) -> None:
        """写行落库并回报自定义角色（中文状态标签归一为库值）。"""
        definition = RoleImportDefinition(service_factory=_factory())
        row = _row(2, code=self.ns.code("written"), name="导入角色名", status="启用")

        await definition.write_row(row, self._context())

        created = await _load_by_code(self.session, self.ns.code("written"))
        assert created is not None
        assert created.role_type == ROLE_TYPE_CUSTOM
        assert created.status == "enabled"
        assert created.name == "导入角色名"

    async def test_write_row_defaults_status_to_enabled(self) -> None:
        """状态留空按启用写入（`or \"enabled\"` 与标签表回落两条路径）。"""
        definition = RoleImportDefinition(service_factory=_factory())
        row = _row(2, code=self.ns.code("blank-status"), status="   ")

        await definition.write_row(row, self._context())

        created = await _load_by_code(self.session, self.ns.code("blank-status"))
        assert created is not None
        assert created.status == "enabled"

    async def test_write_row_captures_audit(self) -> None:
        """注入捕获器时留痕 `sys_role` 三字段（角色码 / 名称 / 状态）。"""
        audit = _RecordingAudit()
        definition = RoleImportDefinition(service_factory=_factory(), audit=audit)
        row = _row(2, code=self.ns.code("audited"), name="审计角色", status="disabled")

        await definition.write_row(row, self._context(audit=audit))

        assert len(audit.calls) == 1
        call = dict(audit.calls[0])
        assert call["table"] == "sys_role"
        fields = cast("ConcurrentStableList[str]", call["fields"])
        assert list(fields) == ["code", "name", "status"]
        assert call["actor"] is None

    async def test_write_row_without_audit_skips_capture(self) -> None:
        """未注入捕获器时不产生审计调用（`audit is None` 分支）。"""
        definition = RoleImportDefinition(service_factory=_factory())
        row = _row(2, code=self.ns.code("silent"))

        await definition.write_row(row, self._context())

        created = await _load_by_code(self.session, self.ns.code("silent"))
        assert created is not None

    def _context(self, *, audit: AuditCapturer | None = None) -> ImportRowContext:
        """构造写行上下文。

        Args:
            audit: 审计捕获器（None = 不记录）。

        Returns:
            ImportRowContext: 执行上下文。
        """
        return ImportRowContext(
            session=self.session,
            uow=self.uow,
            actor=None,
            tenant_id=None,
            tenant_code=None,
            audit=audit,
        )

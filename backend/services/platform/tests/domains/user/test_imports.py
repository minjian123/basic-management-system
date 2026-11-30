"""用户导入定义（Kiwi 3115）：列集与布局派生 / 预检去重 / 行校验 / 写行与审计。"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import cast

import pytest

from bms_core.audit.base import AuditCapturer, FieldChange
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.db.session import DbSession
from bms_core.db.unit_of_work import UnitOfWork
from bms_core.formdesign import import_columns
from bms_core.password.base import BasePasswordPolicy
from bms_core.password.null import NullPasswordPolicy
from bms_core.transfer.base import ColumnSpec
from bms_core.transfer.definition import ImportRowContext
from bms_core.transfer.importer import ParsedRow
from bms_platform.domains.user.imports import UserImportDefinition
from bms_platform.domains.user.services.users_admin import UserAdminService
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3115)

_RESOLVER_EMPTY = ConcurrentStableList()
"""空解析器注册表（模拟装配面未登记布局回调）。"""


class _Row:
    """写行结果的最小用户投影（定义只读这几列）。"""

    auto_register = False

    def __init__(
        self, *, ident: int, username: str, name: str, email: str | None, phone: str | None, status: str
    ) -> None:
        self.id = ident
        self.username = username
        self.name = name
        self.email = email
        self.phone = phone
        self.status = status


class _AdminProbe:
    """`UserAdminService` 替身：只记录调用参数并回带固定行（不落库）。"""

    auto_register = False

    def __init__(self) -> None:
        self.calls: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()
        self.next_id = 1

    async def create_user(
        self,
        *,
        username: str,
        name: str,
        password: str | None,
        pwd_reset_required: bool,
        email: str | None,
        phone: str | None,
        status: str,
    ) -> tuple[_Row, None]:
        """记录建号参数并回带一行。

        Args:
            username: 登录账号。
            name: 显示名。
            password: 口令（空表示后端生成）。
            pwd_reset_required: 是否强制改密。
            email: 邮箱。
            phone: 手机号。
            status: 状态。

        Returns:
            tuple[_Row, None]: 行与（未生成的）初始密码。
        """
        self.calls.add(
            ConcurrentStableDict(
                {
                    "username": username,
                    "name": name,
                    "password": password,
                    "pwd_reset_required": pwd_reset_required,
                    "email": email,
                    "phone": phone,
                    "status": status,
                }
            )
        )
        row = _Row(
            ident=self.next_id,
            username=username,
            name=name,
            email=email,
            phone=phone,
            status=status,
        )
        self.next_id += 1
        return row, None


class _ViolatingPolicy(BasePasswordPolicy):
    """恒定返回违规的密码策略替身（覆盖「初始密码不合规」分支）。"""

    auto_register = False

    async def validate(self, password: str, *, username: str | None = None) -> ConcurrentStableList[str]:
        """恒定返回一条违规。

        Args:
            password: 密码明文。
            username: 账号名。

        Returns:
            ConcurrentStableList[str]: 违规原因码。
        """
        del password, username
        return ConcurrentStableList(("too_short",))

    async def expired(self, pwd_changed_at: datetime, *, now: datetime | None = None) -> bool:
        """恒定未过期。

        Args:
            pwd_changed_at: 改密时间。
            now: 当前时间。

        Returns:
            bool: False。
        """
        del pwd_changed_at, now
        return False

    async def reused(self, password: str, *, history: ConcurrentStableList[str]) -> bool:
        """恒定不重复。

        Args:
            password: 密码明文。
            history: 历史密码。

        Returns:
            bool: False。
        """
        del password, history
        return False


class _AuditProbe:
    """审计捕获替身：记录 `(表, 主键, 字段变更, 操作人)`。"""

    auto_register = False

    def __init__(self) -> None:
        self.records: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()

    def capture(
        self,
        *,
        table: str,
        model_id: int,
        changes: ConcurrentStableList[FieldChange] | ConcurrentStableFrozenList[FieldChange],
        actor: int | None = None,
    ) -> None:
        """记录一次留痕。

        Args:
            table: 表名。
            model_id: 行主键。
            changes: 字段变更。
            actor: 操作人。
        """
        self.records.add(
            ConcurrentStableDict(
                {
                    "table": table,
                    "model_id": model_id,
                    "fields": [item.field for item in changes],
                    "actor": actor,
                }
            )
        )


def _row(row_no: int, **values: object) -> ParsedRow:
    """构造解析行。

    Args:
        row_no: Excel 行号。
        **values: 字段值。

    Returns:
        ParsedRow: 解析行。
    """
    return ParsedRow(row_no=row_no, values=ConcurrentStableFrozenDict(cast("Mapping[str, object]", values)))


def _definition(
    policy: BasePasswordPolicy | None = None, audit: object | None = None
) -> tuple[UserImportDefinition, _AdminProbe]:
    """构造导入定义与记录型服务替身。

    Args:
        policy: 密码策略（缺省恒定通过）。
        audit: 审计捕获器（缺省不记录）。

    Returns:
        tuple[UserImportDefinition, _AdminProbe]: 定义与替身。
    """
    probe = _AdminProbe()

    def factory(session: DbSession, uow: UnitOfWork) -> UserAdminService:
        """返回记录型服务替身（不使用会话，只记录参数）。

        Args:
            session: 当前会话。
            uow: 工作单元。

        Returns:
            UserAdminService: 替身（类型上按契约返回）。
        """
        del session, uow
        return cast("UserAdminService", probe)

    definition = UserImportDefinition(
        service_factory=factory,
        policy=policy or NullPasswordPolicy(),
        audit=cast("AuditCapturer", audit) if audit is not None else None,
    )
    return definition, probe


class TestUserImportDefinition(PlatformTenantDbCase):
    """导入定义的列集、预检、行校验与写行。"""

    async def test_baseline_columns(self) -> None:
        """基线列集：六列固定列序，仅账号与姓名为必填，状态为四选一枚举。"""
        definition, _ = _definition()

        columns = definition.columns

        assert [spec.key for spec in columns] == ["username", "name", "email", "phone", "status", "password"]
        assert [spec.key for spec in columns if spec.required] == ["username", "name"]
        status_spec = next(spec for spec in columns if spec.key == "status")
        assert status_spec.choices is not None
        assert list(status_spec.choices) == ["enabled", "disabled", "启用", "禁用"]
        assert definition.biz == "users"
        assert definition.write_permission == "user:create"
        assert definition.quota_key == "user_count"

    async def test_columns_for_without_resolver_returns_baseline(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """未登记布局回调时派生结果等于基线列集。"""
        monkeypatch.setattr(import_columns, "_RESOLVER", ConcurrentStableList())
        definition, _ = _definition()

        columns = await definition.columns_for(self.session)

        assert [spec.key for spec in columns] == [spec.key for spec in definition.columns]

    async def test_columns_for_puts_layout_fields_first(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """登记回调后：布局引用键在前，未引用的基线列保序追加。"""
        ext_spec = ColumnSpec(key="ext_note", title="自建备注")

        async def resolver(
            *, form_code: str, session: DbSession
        ) -> tuple[ConcurrentStableFrozenList[str], ConcurrentStableDict[str, ColumnSpec]]:
            """返回一条自建列的布局。

            Args:
                form_code: 表单标识。
                session: 当前会话。

            Returns:
                tuple: （布局键序, 自建列规格）。
            """
            del session
            assert form_code == "user"
            return (
                ConcurrentStableFrozenList(("ext_note", "name")),
                ConcurrentStableDict({"ext_note": ext_spec}),
            )

        monkeypatch.setattr(import_columns, "_RESOLVER", ConcurrentStableList((resolver,)))
        definition, _ = _definition()

        columns = await definition.columns_for(self.session)

        assert [spec.key for spec in columns][:2] == ["ext_note", "name"]
        assert columns[0] is ext_spec
        assert [spec.key for spec in columns][2:] == ["username", "email", "phone", "status", "password"]

    async def test_preload_reports_existing_and_duplicated(self) -> None:
        """预取报告库内已存在账号与文件内重复账号（空白值跳过）。"""
        existing = await self.create_user(suffix="import-existing")
        fresh = self.ns.code("import-fresh")
        definition, _ = _definition()
        rows = ConcurrentStableList(
            (
                _row(2, username=existing.username, name="已存在"),
                _row(3, username=fresh, name="新账号"),
                _row(4, username=fresh, name="重复"),
                _row(5, username="  ", name="空白"),
                _row(6, username=123, name="非文本"),
            )
        )

        preloaded = await definition.preload(self.session, rows)

        assert list(preloaded.existing) == [existing.username]
        assert list(preloaded.duplicates) == [fresh]

    async def test_validate_row_reports_existing_duplicate_and_status(self) -> None:
        """行校验四类问题：已存在、文件重复、状态非法、密码不合规。"""
        existing = await self.create_user(suffix="import-dup")
        duplicated = self.ns.code("import-dup-file")
        definition, _ = _definition(_ViolatingPolicy())
        preloaded = await definition.preload(
            self.session,
            ConcurrentStableList(
                (
                    _row(2, username=existing.username, name="a"),
                    _row(3, username=duplicated, name="b"),
                    _row(4, username=duplicated, name="c"),
                )
            ),
        )

        errors = await definition.validate_row(_row(2, username=existing.username, name="a"), preloaded, config=None)
        duplicate_errors = await definition.validate_row(_row(4, username=duplicated, name="c"), preloaded, config=None)
        status_errors = await definition.validate_row(
            _row(7, username=self.ns.code("import-status"), name="d", status="unknown"),
            preloaded,
            config=None,
        )
        password_errors = await definition.validate_row(
            _row(8, username=self.ns.code("import-pwd"), name="e", password="short"),
            preloaded,
            config=None,
        )

        assert [error.field for error in errors] == ["username"]
        assert [error.message for error in duplicate_errors] == ["登录账号在文件内重复"]
        assert [error.field for error in status_errors] == ["status"]
        assert [error.field for error in password_errors] == ["password"]
        assert password_errors[0].message == "初始密码too_short"

    async def test_validate_row_passes_clean_row(self) -> None:
        """干净行无错误（状态缺省按启用、密码留空不校验复杂度）。"""
        definition, _ = _definition(_ViolatingPolicy())
        preloaded = await definition.preload(
            self.session, ConcurrentStableList((_row(2, username=self.ns.code("import-clean"), name="a"),))
        )

        errors = await definition.validate_row(
            _row(2, username=self.ns.code("import-clean"), name="a"), preloaded, config=None
        )

        assert not errors

    async def test_write_row_maps_values_and_captures_audit(self) -> None:
        """写行按列值清洗后交给服务，并留痕五个业务字段（不含口令）。"""
        audit = _AuditProbe()
        definition, probe = _definition(audit=audit)
        context = ImportRowContext(
            session=self.session,
            uow=self.uow,
            actor=None,
            tenant_id=None,
            tenant_code=None,
        )
        username = self.ns.code("import-write")

        await definition.write_row(
            _row(
                2,
                username=f" {username} ",
                name=" 张三 ",
                email=" z@example.com ",
                phone="",
                status="禁用",
                password=" Passw0rd! ",
            ),
            context,
        )

        assert len(probe.calls) == 1
        call = probe.calls[0]
        assert call["username"] == username
        assert call["name"] == "张三"
        assert call["email"] == "z@example.com"
        assert call["phone"] is None
        assert call["status"] == "disabled"
        assert call["password"] == "Passw0rd!"
        assert call["pwd_reset_required"] is True
        assert len(audit.records) == 1
        record = audit.records[0]
        assert record["table"] == "sys_user"
        assert record["fields"] == ["username", "name", "email", "phone", "status"]
        assert record["actor"] is None

    async def test_write_row_without_audit_skips_capture(self) -> None:
        """未注入审计时写行照常，只是不留痕。"""
        definition, probe = _definition()
        context = ImportRowContext(
            session=self.session,
            uow=self.uow,
            actor=7,
            tenant_id=None,
            tenant_code=None,
        )

        await definition.write_row(_row(2, username=self.ns.code("import-noaudit"), name="李四"), context)

        assert len(probe.calls) == 1
        assert probe.calls[0]["status"] == "enabled"

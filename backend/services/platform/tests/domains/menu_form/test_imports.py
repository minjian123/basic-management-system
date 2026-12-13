"""菜单导入定义（16-5）：父路径行序 / 路径重复 / 锚点校验与 upsert（i18n 合并）。"""

# pyright: reportPrivateUsage=false
# 理由：直接读 `MenuRepository.list_i18n_all` 验证「其它语言保留」是最短断言路径，服务未另开只读出口。

from __future__ import annotations

from typing import cast

import pytest

from bms_core.audit.null import NullAuditCapturer
from bms_core.cache.memory import MemoryCacheRegion
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.i18n.base import get_default_locale
from bms_core.models.platform.permission_meta import SysAction, SysActionI18n, SysBusiness, SysPermission
from bms_core.outbox.store import SqlOutboxStore
from bms_core.transfer.definition import ImportBatchUnitOfWork, ImportDefinitionRegistry
from bms_core.transfer.importer import ParsedRow
from bms_core.transfer.limits import ImportLimits
from bms_core.transfer.openpyxl import OpenpyxlImporter
from bms_platform.domains.import_export.services.imports import ImportExecutor
from bms_platform.domains.menu_form import imports as menu_imports
from bms_platform.domains.menu_form.imports import MenuImportDefinition
from bms_platform.domains.menu_form.repositories.menu import (
    ButtonRepository,
    FormRepository,
    MenuFormRepository,
    MenuRepository,
)
from bms_platform.domains.menu_form.services.menu import MenuFormService
from bms_platform.domains.permission_meta.repositories.business import ActionRepository
from bms_platform.wiring import build_menu_service
from tests_support.cases import PlatformDualDbCase

pytestmark = pytest.mark.kiwi_id(3537)


def _row(row_no: int, **values: object) -> ParsedRow:
    """构造解析行（字段键 → 值）。"""
    return ParsedRow(row_no=row_no, values=ConcurrentStableFrozenDict[str, object](values))


class _MenuCase(PlatformDualDbCase):
    """菜单定义用例共用装配（平台库）。"""

    @property
    def actor(self) -> int:
        """导入人（命名空间前缀派生的测试用户主键）。"""
        return int(self.ns.prefix[1:], 16) + 1

    def definition(self) -> MenuImportDefinition:
        """菜单定义（真实平台库服务）。"""
        return MenuImportDefinition(
            service_factory=lambda session, uow: build_menu_service(
                uow=uow,
                outbox=SqlOutboxStore(),
                cache=MemoryCacheRegion(),
                audit=NullAuditCapturer(),
            )
        )

    def service(self) -> MenuFormService:
        """菜单服务（平台库会话）。"""
        return build_menu_service(
            uow=DbUnitOfWork(self.platform_session),
            outbox=SqlOutboxStore(),
            cache=MemoryCacheRegion(),
            audit=NullAuditCapturer(),
        )

    def executor(self, definition: MenuImportDefinition) -> ImportExecutor:
        """构造执行核心（只登记本定义）。"""
        registry = ImportDefinitionRegistry()
        registry.register(definition)
        return ImportExecutor(
            definitions=registry,
            importer=OpenpyxlImporter(),
            limits=ImportLimits(),
            config=None,
            audit=NullAuditCapturer(),
            quota=None,
        )

    async def validate(
        self, definition: MenuImportDefinition, rows: ConcurrentStableList[ParsedRow]
    ) -> ConcurrentStableList[str]:
        """跑 preload + 逐行 validate，返回错误消息。"""
        state = await definition.preload(self.platform_session, rows)
        messages: ConcurrentStableList[str] = ConcurrentStableList()
        for row in rows:
            for error in await definition.validate_row(row, state, config=None):
                messages.add(error.message)
        return messages

    async def write(self, definition: MenuImportDefinition, rows: ConcurrentStableList[ParsedRow]) -> None:
        """按批次语义写行（先预检再写，平台库会话持有事务）。"""
        messages = await self.validate(definition, rows)
        assert not messages
        await self.executor(definition).write(
            definition,
            rows,
            session=self.platform_session,
            uow=ImportBatchUnitOfWork(self.platform_session),
            actor=self.actor,
            tenant_id=None,
            tenant_code=None,
        )
        await self.platform_session.flush()

    async def menu_by_path(self, path: str):
        """按路径取菜单行。"""
        return await MenuRepository(self.platform_session).get_by_path(path)


class TestMenuValidation(_MenuCase):
    """菜单行校验（父路径行序 / 重复 / 锚点）。"""

    async def test_missing_parent_and_out_of_order_parent(self) -> None:
        """父不存在 / 父写在后行均逐行报错。"""
        definition = self.definition()
        ghost = f"/{self.ns.code('ghost')}"
        parent = f"/{self.ns.code('parent')}"
        child = f"/{self.ns.code('child')}"
        rows = ConcurrentStableList(
            (
                _row(2, path=child, name="子", parent_path=ghost),
                _row(3, path=child, name="子", parent_path=parent),
                _row(4, path=parent, name="父"),
            )
        )

        messages = await self.validate(definition, rows)

        assert any("父菜单不存在" in message for message in messages)
        assert any("父菜单须写在本行之前" in message for message in messages)
        assert any("菜单路径在文件内重复" in message for message in messages)

    async def test_parent_in_earlier_row_is_valid(self) -> None:
        """父在前行即通过（行序增量）。"""
        definition = self.definition()
        parent = f"/{self.ns.code('parent')}"
        child = f"/{self.ns.code('child')}"
        rows = ConcurrentStableList(
            (
                _row(2, path=parent, name="父"),
                _row(3, path=child, name="子", parent_path=parent),
            )
        )

        assert not await self.validate(definition, rows)

    async def test_invalid_help_key_is_reported(self) -> None:
        """锚点形态非法即行级错误。"""
        definition = self.definition()
        rows = ConcurrentStableList((_row(2, path=f"/{self.ns.code('menu')}", name="菜单", help_key="bad-key"),))

        messages = await self.validate(definition, rows)

        assert any("help_key" in message for message in messages)

    async def test_preload_tolerates_empty_path_and_help_key(self) -> None:
        """空路径 / 空锚点的行不参与重复统计（防御分支）。"""
        definition = self.definition()
        state = await definition.preload(self.platform_session, ConcurrentStableList((_row(2, path="", help_key=""),)))

        assert len(state.first_rows) == 0
        assert len(state.help_key_first_rows) == 0


class _FakeActionRepo:
    """动作码仓储替身：默认语言名为空，触发回退分支。"""

    async def list_i18n_all(
        self, ids: ConcurrentStableList[int]
    ) -> ConcurrentStableDict[int, ConcurrentStableDict[str, str]]:
        """返回默认语言空串的文案映射。"""
        del ids
        return ConcurrentStableDict({1: ConcurrentStableDict({get_default_locale(): ""})})


class TestMenuImportHelpers(_MenuCase):
    """菜单导入的模块级助手。"""

    async def test_action_name_falls_back_when_default_locale_empty(self) -> None:
        """默认语言名为空时回落动作码。"""
        name = await menu_imports._action_name(cast("ActionRepository", _FakeActionRepo()), 1, "fallback")

        assert name == "fallback"


class TestMenuWrite(_MenuCase):
    """菜单写：父先落库、i18n 合并、重复导入幂等。"""

    async def test_creates_parent_and_child_in_order(self) -> None:
        """父子一次导入即落库，父 ID 正确、默认语言与英文名写入。"""
        definition = self.definition()
        parent = f"/{self.ns.code('parent')}"
        child = f"/{self.ns.code('child')}"
        rows = ConcurrentStableList(
            (
                _row(2, path=parent, name="父菜单", name_en="Parent"),
                _row(3, path=child, name="子菜单", parent_path=parent),
            )
        )

        await self.write(definition, rows)

        parent_row = await self.menu_by_path(parent)
        child_row = await self.menu_by_path(child)
        assert parent_row is not None and child_row is not None
        assert int(child_row.parent_id) == int(parent_row.id)
        texts = await MenuRepository(self.platform_session).list_i18n_all(ConcurrentStableList((int(parent_row.id),)))
        assert texts[int(parent_row.id)].get("en-US") == "Parent"

    async def test_business_code_attaches_form_and_buttons(self) -> None:
        """业务码 / 动作码存在时复用表单、挂菜单入口并按动作码建按钮（幂等）。"""
        business = SysBusiness(form_key="business", code=f"{self.ns.prefix}_biz", name="业务", status="enabled")
        self.platform_session.add(business)
        await self.platform_session.flush()
        action = SysAction(form_key="action", code=f"{self.ns.prefix}_act", name="动作", status="enabled")
        self.platform_session.add(action)
        await self.platform_session.flush()
        permission = SysPermission(business_id=int(business.id), action_id=int(action.id), status="enabled")
        self.platform_session.add(permission)
        await self.platform_session.flush()
        self.platform_session.add(SysActionI18n(mid=int(action.id), locale=get_default_locale(), name="新建"))
        await self.platform_session.flush()
        second_action = SysAction(form_key="action", code=f"{self.ns.prefix}_act3", name="导出", status="enabled")
        self.platform_session.add(second_action)
        await self.platform_session.flush()
        self.platform_session.add(
            SysPermission(business_id=int(business.id), action_id=int(second_action.id), status="enabled")
        )
        await self.platform_session.flush()
        definition = self.definition()
        path = f"/{self.ns.code('biz')}"
        second = f"/{self.ns.code('biz2')}"
        rows = ConcurrentStableList(
            (
                _row(
                    2,
                    path=path,
                    name="业务菜单",
                    component="demo/biz",
                    icon="AppstoreOutlined",
                    business_code=business.code,
                    action_codes=f"{action.code},{second_action.code}",
                ),
                _row(
                    3,
                    path=second,
                    name="业务菜单二",
                    business_code=business.code,
                    action_codes=action.code,
                ),
            )
        )

        await self.write(definition, rows)

        menu = await self.menu_by_path(path)
        assert menu is not None
        form = await FormRepository(self.platform_session).get_by_business(int(business.id))
        assert form is not None
        assert await MenuFormRepository(self.platform_session).get_by_menu_form(int(menu.id), int(form.id)) is not None
        second_menu = await self.menu_by_path(second)
        assert second_menu is not None
        assert (
            await MenuFormRepository(self.platform_session).get_by_menu_form(int(second_menu.id), int(form.id))
            is not None
        )
        buttons = await ButtonRepository(self.platform_session).list_by_form(int(form.id))
        assert len(buttons) == 2
        assert {button.name for button in buttons} == {"新建", second_action.code}

    async def test_help_key_occupied_and_duplicated(self) -> None:
        """库内已占用的锚点与文件内重复锚点均按行报错。"""
        repo = MenuRepository(self.platform_session)
        existing = await repo.create(
            parent_id=0,
            name="既有菜单",
            path=f"/{self.ns.code('occ')}",
            component=None,
            icon=None,
            sort=0,
            hidden=False,
            status="enabled",
            help_key=f"platform:{self.ns.prefix}:::",
        )
        await self.platform_session.flush()
        definition = self.definition()
        rows = ConcurrentStableList(
            (
                _row(2, path=f"/{self.ns.code('a')}", name="A", help_key=str(existing.help_key)),
                _row(3, path=f"/{self.ns.code('b')}", name="B", help_key=f"platform:{self.ns.prefix}b:::"),
                _row(4, path=f"/{self.ns.code('c')}", name="C", help_key=f"platform:{self.ns.prefix}b:::"),
            )
        )

        messages = await self.validate(definition, rows)

        assert any("帮助锚点已被占用" in message for message in messages)
        assert any("帮助锚点在文件内重复" in message for message in messages)

    async def test_business_code_problems_are_reported(self) -> None:
        """动作码缺业务码 / 业务码不存在 / 权限组合不存在均按行报错。"""
        business = SysBusiness(form_key="business", code=f"{self.ns.prefix}_biz2", name="业务", status="enabled")
        self.platform_session.add(business)
        await self.platform_session.flush()
        action = SysAction(form_key="action", code=f"{self.ns.prefix}_act2", name="动作", status="enabled")
        self.platform_session.add(action)
        await self.platform_session.flush()
        definition = self.definition()
        rows = ConcurrentStableList(
            (
                _row(2, path=f"/{self.ns.code('d1')}", name="D1", action_codes=action.code),
                _row(3, path=f"/{self.ns.code('d2')}", name="D2", business_code=f"{self.ns.prefix}_none"),
                _row(
                    4,
                    path=f"/{self.ns.code('d3')}",
                    name="D3",
                    business_code=business.code,
                    action_codes=action.code,
                ),
            )
        )

        messages = await self.validate(definition, rows)

        assert any("必须填写业务码" in message for message in messages)
        assert any("业务码不存在" in message for message in messages)
        assert any("权限组合不存在" in message for message in messages)

    async def test_parent_from_library_is_resolved(self) -> None:
        """父菜单只存在于库内时按预取映射解析（不要求同文件）。"""
        repo = MenuRepository(self.platform_session)
        parent_path = f"/{self.ns.code('libp')}"
        parent = await repo.create(
            parent_id=0,
            name="库内父",
            path=parent_path,
            component=None,
            icon=None,
            sort=0,
            hidden=False,
            status="enabled",
            help_key=None,
        )
        await self.platform_session.flush()
        definition = self.definition()
        child_path = f"/{self.ns.code('libc')}"

        await self.write(
            definition, ConcurrentStableList((_row(2, path=child_path, name="子", parent_path=parent_path),))
        )

        child = await self.menu_by_path(child_path)
        assert child is not None
        assert int(child.parent_id) == int(parent.id)

    async def test_update_merges_i18n_and_keeps_other_locales(self) -> None:
        """重复导入更新文案时保留其它语言（不整体替换）。"""
        repo = MenuRepository(self.platform_session)
        path = f"/{self.ns.code('menu')}"
        existing = await repo.create(
            parent_id=0,
            name="旧名",
            path=path,
            component=None,
            icon=None,
            sort=0,
            hidden=False,
            status="enabled",
            help_key=None,
        )
        await repo.replace_i18n(int(existing.id), ConcurrentStableDict({"ja-JP": "既存名"}))
        await self.platform_session.flush()
        definition = self.definition()

        await self.write(
            definition,
            ConcurrentStableList((_row(2, path=path, name="新名", name_en="New"),)),
        )

        row = await self.menu_by_path(path)
        assert row is not None
        assert row.name == "新名"
        texts = await repo.list_i18n_all(ConcurrentStableList((int(existing.id),)))
        assert texts[int(existing.id)].get("ja-JP") == "既存名"
        assert texts[int(existing.id)].get("en-US") == "New"

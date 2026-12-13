"""系统参数导入定义（16-5）：键 / 值 / 状态 / 重复 / 依赖校验与写入口径。"""

# pyright: reportPrivateUsage=false
# 理由：`_dependency_errors` 是定义内联的纯逻辑，直接构造 `_ConfigPreload` 验证比走整条编排更短。

from __future__ import annotations

import pytest
from sqlalchemy import select

from bms_core.audit.null import NullAuditCapturer
from bms_core.config.cache import MemoryConfigCacheRegion
from bms_core.config.models import SysConfig
from bms_core.config.null import NullConfigSource
from bms_core.core.concurrent import ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.core.context import current_user_id
from bms_core.transfer.definition import ImportBatchUnitOfWork, ImportDefinitionRegistry
from bms_core.transfer.importer import ParsedRow
from bms_core.transfer.limits import ImportLimits
from bms_core.transfer.openpyxl import OpenpyxlImporter
from bms_platform.domains.import_export.services.imports import ImportExecutor
from bms_platform.domains.platform_config.imports import ConfigImportDefinition
from bms_platform.domains.platform_config.repositories.config import ConfigRepository
from bms_platform.domains.platform_config.services.config import ConfigAdminService
from tests_support.cases import PlatformDualDbCase

pytestmark = pytest.mark.kiwi_id(3537)


def _row(row_no: int, **values: object) -> ParsedRow:
    """构造解析行（字段键 → 值）。"""
    return ParsedRow(row_no=row_no, values=ConcurrentStableFrozenDict[str, object](values))


class _ConfigCase(PlatformDualDbCase):
    """参数定义用例共用装配。"""

    @property
    def actor(self) -> int:
        """导入人（命名空间前缀派生的测试用户主键）。"""
        return int(self.ns.prefix[1:], 16) + 1

    def definition(self) -> ConfigImportDefinition:
        """参数定义（真实域服务）。"""
        return ConfigImportDefinition(
            service_factory=lambda session, uow: ConfigAdminService(
                ConfigRepository(session),
                uow,
                cache=MemoryConfigCacheRegion(),
                audit=NullAuditCapturer(),
            )
        )

    def executor(self, definition: ConfigImportDefinition) -> ImportExecutor:
        """构造执行核心（只登记本定义）。"""
        registry = ImportDefinitionRegistry()
        registry.register(definition)
        return ImportExecutor(
            definitions=registry,
            importer=OpenpyxlImporter(),
            limits=ImportLimits(),
            config=NullConfigSource(),
            audit=NullAuditCapturer(),
            quota=None,
        )

    async def seed_config(self, key: str, value: str, *, overridden: bool) -> SysConfig:
        """造一条库内参数行（命名空间键由调用方给出）。"""
        row = SysConfig(
            config_key=key,
            name="既有参数",
            value=value,
            status="enabled",
            is_overridden=overridden,
            form_key="config",
        )
        self.session.add(row)
        await self.session.flush()
        return row

    async def fetch(self, key: str) -> SysConfig | None:
        """按键取参数行。"""
        return (await self.session.execute(select(SysConfig).where(SysConfig.config_key == key))).scalars().first()

    async def validate(
        self, definition: ConfigImportDefinition, rows: ConcurrentStableList[ParsedRow]
    ) -> ConcurrentStableList[str]:
        """跑 preload + 逐行 validate，返回错误消息。"""
        state = await definition.preload(self.session, rows)
        messages: ConcurrentStableList[str] = ConcurrentStableList()
        for row in rows:
            for error in await definition.validate_row(row, state, config=None):
                messages.add(error.message)
        return messages

    async def write(self, definition: ConfigImportDefinition, rows: ConcurrentStableList[ParsedRow]) -> None:
        """按批次语义写行（外层事务由测试会话持有）。"""
        await self.executor(definition).write(
            definition,
            rows,
            session=self.session,
            uow=ImportBatchUnitOfWork(self.session),
            actor=self.actor,
            tenant_id=None,
            tenant_code=None,
        )
        await self.session.flush()


class TestConfigValidation(_ConfigCase):
    """参数行校验。"""

    async def test_rejects_bad_key_duplicate_and_status(self) -> None:
        """键格式 / 文件内重复 / 状态非法逐行报错。"""
        definition = self.definition()
        rows = ConcurrentStableList(
            (
                _row(2, config_key="Bad-Key", value="1", status="enabled"),
                _row(3, config_key="import.precheck.error_limit", value="100", status="enabled"),
                _row(4, config_key="import.precheck.error_limit", value="101", status="enabled"),
                _row(5, config_key="import.precheck.error_limit", value="1", status="未知"),
            )
        )

        messages = await self.validate(definition, rows)

        assert "参数键格式非法" in messages
        assert "参数键在文件内重复" in messages
        assert "状态取值非法" in messages

    async def test_rejects_value_type_mismatch(self) -> None:
        """已知布尔默认值的参数填非布尔文本即报错。"""
        definition = self.definition()
        rows = ConcurrentStableList((_row(2, config_key="captcha.scene.login.required", value="maybe"),))

        messages = await self.validate(definition, rows)

        assert "参数值与平台默认值类型不符" in messages

    async def test_dependency_must_be_earlier_or_in_db(self) -> None:
        """依赖参数不在库内且写在后行即报错；写在前行即通过。"""
        definition = self.definition()
        bad = ConcurrentStableList(
            (
                _row(2, config_key="ai.auto_approve", value="true"),
                _row(3, config_key="ai.auto_execute", value="true"),
            )
        )
        messages = await self.validate(definition, bad)
        assert any("依赖参数须写在本行之前" in message for message in messages)

        good = ConcurrentStableList(
            (
                _row(2, config_key="ai.auto_execute", value="true"),
                _row(3, config_key="ai.auto_approve", value="true"),
            )
        )
        assert not await self.validate(definition, good)

    async def test_preload_skips_missing_and_blank_keys(self) -> None:
        """预取跳过缺键与空键行（缺键不视为字符串）。"""
        definition = self.definition()
        rows = ConcurrentStableList((_row(2), _row(3, config_key="")))

        state = await definition.preload(self.session, rows)

        assert dict(state.first_rows) == {}

    async def test_dependency_not_in_file_uses_db_value(self) -> None:
        """依赖键不在文件时取库内值：库内缺失即报依赖不满足。"""
        definition = self.definition()
        rows = ConcurrentStableList((_row(2, config_key="ai.auto_approve", value="true"),))

        messages = await self.validate(definition, rows)

        assert any("参数依赖不满足" in message for message in messages)


class TestConfigWrite(_ConfigCase):
    """参数写入口径（is_overridden 与重复导入）。"""

    async def test_new_config_is_overridden_and_updates_on_reimport(self) -> None:
        """新建置覆盖态；重复导入按键更新值，仍为覆盖态。"""
        definition = self.definition()
        key = f"{self.ns.prefix}.cfg"
        rows = ConcurrentStableList((_row(2, config_key=key, name="新参数", value="one", status="enabled"),))
        token = current_user_id.set(self.actor)
        try:
            await self.write(definition, rows)
            created = await self.fetch(key)
            assert created is not None
            assert created.value == "one"
            assert created.is_overridden is True
            assert created.created_by == self.actor

            await self.write(definition, ConcurrentStableList((_row(2, config_key=key, value="two"),)))
            updated = await self.fetch(key)
            assert updated is not None
            assert updated.value == "two"
            assert updated.is_overridden is True
            assert updated.updated_by == self.actor
        finally:
            current_user_id.reset(token)

    async def test_same_value_keeps_platform_default_flag(self) -> None:
        """库内未覆盖项导入同值时保持 `is_overridden=false`（种子仍可回写）。"""
        definition = self.definition()
        key = f"{self.ns.prefix}.cfg"
        await self.seed_config(key, "same", overridden=False)

        await self.write(definition, ConcurrentStableList((_row(2, config_key=key, value="same"),)))

        row = await self.fetch(key)
        assert row is not None
        assert row.is_overridden is False

    async def test_changed_value_turns_override(self) -> None:
        """库内未覆盖项导入不同值即转覆盖态（导入值受保护）。"""
        definition = self.definition()
        key = f"{self.ns.prefix}.cfg"
        await self.seed_config(key, "old", overridden=False)

        await self.write(definition, ConcurrentStableList((_row(2, config_key=key, value="new"),)))

        row = await self.fetch(key)
        assert row is not None
        assert row.value == "new"
        assert row.is_overridden is True

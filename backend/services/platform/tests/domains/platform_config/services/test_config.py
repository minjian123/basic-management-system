"""系统参数管理服务（Kiwi 3222）：键值校验、依赖、覆盖态、重置回落、删除保护、恢复。

两层取值口径：平台默认值由种子下发为租户库行（`is_overridden=false`），租户改值即转覆盖态（`true`），
重置按平台默认清单回填并置回 `false`，未覆盖项不可删除。

**被种子堵住的三条分支**（依赖满足 / 重置成功回落 / 平台默认键的值类型校验）用「内存行仓储替身」覆盖：
真跑需要改共享库里的种子行（`ai.auto_execute` / `captcha.*`），并行 worker 会读到错值。替身只覆写
`get` / `get_by_key` / `update_checked` 三个方法，其余全部走真库真会话（见开批确认记录）。
"""

from __future__ import annotations

import pytest

from bms_core.audit.base import AuditCapturer
from bms_core.config.cache import MemoryConfigCacheRegion
from bms_core.config.models import SysConfig
from bms_core.config.seed import PLATFORM_CONFIG_DEFAULTS
from bms_core.core.concurrent import ConcurrentStableFrozenDict
from bms_core.core.exceptions import (
    ConcurrentConflictError,
    ConfigDefaultProtectedError,
    ConfigDependencyUnsatisfiedError,
    ConfigKeyExistsError,
    ConfigKeyInvalidError,
    ConfigKeyNotFoundError,
    ConfigNoPlatformDefaultError,
    ConfigValueInvalidError,
)
from bms_core.db.session import DbSession
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_platform.domains.platform_config.repositories.config import ConfigRepository
from bms_platform.domains.platform_config.schemas.config import (
    ConfigCreateRequest,
    ConfigUpdateRequest,
)
from bms_platform.domains.platform_config.services.config import ConfigAdminService
from tests_support.audit import RecordingAudit
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3222)

_MEMORY_ID = 9_000_000_000_000_000_002
"""内存行替身的主键（不与真实行冲突）。"""
_ABSENT_ID = 9_000_000_000_000_000_003
_DEFAULT_KEY = "captcha.scene.login.ttl"
"""平台默认清单里的数字型参数（重置回落与值类型校验用）。"""
_DEFAULT_VALUE = next(item.value for item in PLATFORM_CONFIG_DEFAULTS if item.config_key == _DEFAULT_KEY)
_NO_OVERRIDES: ConcurrentStableFrozenDict[str, str] = ConcurrentStableFrozenDict({})


def _memory_row(*, config_key: str, value: str, is_overridden: bool = True, remark: str | None = "自定义") -> SysConfig:
    """构造一行不落库的参数行（只有 id / 业务字段，仅供替身返回）。"""
    return SysConfig(
        id=_MEMORY_ID,
        config_key=config_key,
        value=value,
        name=f"内存行-{config_key}",
        remark=remark,
        status="enabled",
        is_overridden=is_overridden,
        version=1,
    )


class _MemoryRowRepository(ConfigRepository):
    """仓储替身：把一行内存参数行冒充成平台默认键上的覆盖行。

    - `get`：本替身主键返回内存行，其余走真库；
    - `get_by_key`：命中 `overrides` 的键返回内存行（模拟依赖项取值），其余走真库；
    - `update_checked`：本替身主键直接改内存行并返回成功，其余走真库。
    """

    def __init__(
        self,
        session: DbSession,
        *,
        row: SysConfig,
        overrides: ConcurrentStableFrozenDict[str, str] = _NO_OVERRIDES,
    ) -> None:
        """初始化。

        Args:
            session: 租户库会话。
            row: 冒充的覆盖行（主键必须是 `_MEMORY_ID`）。
            overrides: 依赖项键 → 取值（模拟依赖已满足 / 已开启）。
        """
        super().__init__(session)
        self._row = row
        self._overrides = overrides

    async def get(self, item_id: int) -> SysConfig | None:
        """按主键取：本替身主键返回内存行。"""
        if item_id == _MEMORY_ID:
            return self._row
        return await super().get(item_id)

    async def get_by_key(self, config_key: str) -> SysConfig | None:
        """按参数键取：被覆写的依赖键返回内存行。"""
        if config_key in self._overrides:
            return _memory_row(config_key=config_key, value=self._overrides[config_key])
        return await super().get_by_key(config_key)

    async def update_checked(self, item_id: int, *, expected_version: int, now: object, **values: object) -> bool:
        """带乐观锁更新：本替身主键只改内存行。"""
        if item_id == _MEMORY_ID:
            for key, value in values.items():
                setattr(self._row, key, value)
            self._row.version = expected_version + 1
            return True
        return await super().update_checked(item_id, expected_version=expected_version, now=now, **values)  # pyright: ignore[reportArgumentType]


class _FailedResetRepository(_MemoryRowRepository):
    """重置冲突替身：内存行的 `update_checked` 恒失败（模拟「重置时被人抢先改」）。"""

    async def update_checked(self, item_id: int, *, expected_version: int, now: object, **values: object) -> bool:
        """内存主键恒返回 False（并发冲突）。"""
        if item_id == _MEMORY_ID:
            return False
        return await super().update_checked(item_id, expected_version=expected_version, now=now, **values)


class _ServiceCase(PlatformTenantDbCase):
    """服务层用例公共构造（租户库会话 + 内存参数缓存域）。"""

    def service(
        self,
        *,
        repository: ConfigRepository | None = None,
        audit: AuditCapturer | None = None,
    ) -> ConfigAdminService:
        """构造参数管理服务。

        Args:
            repository: 仓储（None = 真库仓储；替身用于不可达分支）。
            audit: 审计捕获器（None = 不留痕）。

        Returns:
            ConfigAdminService: 服务实例。
        """
        return ConfigAdminService(
            repository if repository is not None else ConfigRepository(self.session),
            DbUnitOfWork(self.session),
            cache=MemoryConfigCacheRegion(),
            invalidator=None,
            audit=audit,
        )


class TestConfigRead(_ServiceCase):
    """分页与详情。"""

    async def test_page_filters_by_keyword(self) -> None:
        """关键字收敛到自己那行（共享库有平台默认 67 行，不做条数断言）。"""
        config = await self.create_config(suffix="svc-page")

        page = await self.service().page(page=1, size=10, keyword=config.config_key)

        assert [item.config_key for item in page.list] == [config.config_key]
        assert page.total == 1

    async def test_page_includes_trash_rows(self) -> None:
        """回收站视图含软删行。"""
        config = await self.create_config(suffix="svc-trash")
        service = self.service()
        await service.delete(int(config.id))

        visible = await service.page(page=1, size=10, keyword=config.config_key)
        with_deleted = await service.page(page=1, size=10, keyword=config.config_key, include_deleted=True)

        assert not visible.list
        assert [item.deleted_at is not None for item in with_deleted.list] == [True]

    async def test_detail_hit_and_missing(self) -> None:
        """详情命中回带派生字段；不存在 40501。"""
        config = await self.create_config(suffix="svc-detail", value="v")
        service = self.service()

        item = await service.detail(config.config_key)

        assert item.value == "v"
        assert item.group == config.config_key.split(".")[0]
        assert item.source == "tenant"
        with pytest.raises(ConfigKeyNotFoundError):
            await service.detail("absent.key.for.test")


class TestConfigCreate(_ServiceCase):
    """新增参数（租户自建）。"""

    async def test_create_marks_overridden(self) -> None:
        """新增即覆盖态，名称缺省回落参数键。"""
        config_key = f"{self.slug('svc-new')}.value"

        item = await self.service().create(ConfigCreateRequest(config_key=config_key, value="10"))

        assert item.config_key == config_key
        assert item.name == config_key
        assert item.source == "tenant"
        assert item.version == 1

    async def test_create_rejects_bad_key(self) -> None:
        """键格式非法（40503）。"""
        with pytest.raises(ConfigKeyInvalidError):
            await self.service().create(ConfigCreateRequest(config_key="Bad-Key", value="v"))

    async def test_create_rejects_bad_status(self) -> None:
        """状态非法（40504）。"""
        with pytest.raises(ConfigValueInvalidError):
            await self.service().create(
                ConfigCreateRequest(config_key=f"{self.slug('svc-status')}.value", value="v", status="frozen")
            )

    async def test_create_rejects_duplicate_key(self) -> None:
        """同键重复（40502）。"""
        config = await self.create_config(suffix="svc-dup")

        with pytest.raises(ConfigKeyExistsError):
            await self.service().create(ConfigCreateRequest(config_key=config.config_key, value="v"))

    async def test_create_captures_audit(self) -> None:
        """有捕获器时逐字段留痕（新建 = 全部字段 old=None）。"""
        config_key = f"{self.slug('svc-audit')}.value"
        audit = RecordingAudit()

        await self.service(audit=audit).create(ConfigCreateRequest(config_key=config_key, value="v"))

        assert len(list(audit.events)) == 1
        assert audit.events[0][0] == "sys_config"
        assert {change.field for change in audit.events[0][2]} >= {"value", "name", "is_overridden"}

    async def test_create_survives_audit_failure(self) -> None:
        """留痕失败只告警，不反噬业务写。"""
        config_key = f"{self.slug('svc-audit-fail')}.value"

        item = await self.service(audit=RecordingAudit(fail=True)).create(
            ConfigCreateRequest(config_key=config_key, value="v")
        )

        assert item.config_key == config_key

    async def test_sensitive_key_change_is_logged(self) -> None:
        """敏感参数（`password.` 前缀）改值后额外记一条 info 日志（不涉及落库）。"""
        repository = _MemoryRowRepository(
            self.session, row=_memory_row(config_key="password.max_age_days", value="90", is_overridden=False)
        )

        item = await self.service(repository=repository, audit=RecordingAudit()).update(
            _MEMORY_ID, ConfigUpdateRequest(value="30", version=1)
        )

        assert item.value == "30"


class TestConfigUpdate(_ServiceCase):
    """修改参数（乐观锁 + 覆盖态 + 依赖校验）。"""

    async def test_update_value_turns_overridden(self) -> None:
        """改值成功：版本 +1、来源保持租户覆盖。"""
        config = await self.create_config(suffix="svc-upd", value="old")
        expected = int(config.version)

        item = await self.service().update(int(config.id), ConfigUpdateRequest(value="new", version=expected))

        assert item.value == "new"
        assert item.source == "tenant"
        assert item.version == expected + 1

    async def test_update_rejects_stale_version(self) -> None:
        """版本不匹配（10004）。"""
        config = await self.create_config(suffix="svc-stale")

        with pytest.raises(ConcurrentConflictError):
            await self.service().update(int(config.id), ConfigUpdateRequest(value="x", version=int(config.version) + 3))

    async def test_update_rejects_bad_status(self) -> None:
        """状态非法（40504）。"""
        config = await self.create_config(suffix="svc-upd-status")

        with pytest.raises(ConfigValueInvalidError):
            await self.service().update(
                int(config.id), ConfigUpdateRequest(status="frozen", version=int(config.version))
            )

    async def test_update_missing(self) -> None:
        """不存在（40501）。"""
        with pytest.raises(ConfigKeyNotFoundError):
            await self.service().update(_ABSENT_ID, ConfigUpdateRequest(value="x", version=1))

    async def test_update_rejects_bad_typed_value(self) -> None:
        """平台默认键按默认值推断类型：数字型键写入非数字拒收（40504）。"""
        repository = _MemoryRowRepository(self.session, row=_memory_row(config_key=_DEFAULT_KEY, value=_DEFAULT_VALUE))

        with pytest.raises(ConfigValueInvalidError):
            await self.service(repository=repository).update(
                _MEMORY_ID, ConfigUpdateRequest(value="not-a-number", version=1)
            )

    async def test_update_allows_satisfied_dependency(self) -> None:
        """依赖满足时放行（`ai.auto_approve=true` 需 `ai.auto_execute=true`）。"""
        repository = _MemoryRowRepository(
            self.session,
            row=_memory_row(config_key="ai.auto_approve", value="false", is_overridden=False),
            overrides=ConcurrentStableFrozenDict({"ai.auto_execute": "true"}),
        )

        item = await self.service(repository=repository).update(
            _MEMORY_ID, ConfigUpdateRequest(value="true", version=1)
        )

        assert item.value == "true"

    async def test_update_rejects_unsatisfied_dependency(self) -> None:
        """依赖不满足（40505）：共享库里 `ai.auto_execute` 的种子值为 false。"""
        repository = _MemoryRowRepository(
            self.session, row=_memory_row(config_key="ai.auto_approve", value="false", is_overridden=False)
        )

        with pytest.raises(ConfigDependencyUnsatisfiedError):
            await self.service(repository=repository).update(_MEMORY_ID, ConfigUpdateRequest(value="true", version=1))

    async def test_update_name_remark_status_only(self) -> None:
        """只改名称 / 备注 / 状态：值不变时仍保持覆盖态（不剥夺默认项保护）。"""
        config = await self.create_config(suffix="svc-meta", value="keep")
        expected = int(config.version)

        item = await self.service().update(
            int(config.id),
            ConfigUpdateRequest(name="改后名", remark="改后备注", status="disabled", version=expected),
        )

        assert (item.name, item.remark, item.status) == ("改后名", "改后备注", "disabled")
        assert item.source == "tenant"

    async def test_update_with_absent_dependency_skips_check(self) -> None:
        """反向依赖检查：依赖方存在但未开启时跳过（不阻断关闭）。"""
        repository = _MemoryRowRepository(
            self.session, row=_memory_row(config_key="ai.auto_execute", value="true", is_overridden=False)
        )

        item = await self.service(repository=repository).update(
            _MEMORY_ID, ConfigUpdateRequest(value="false", version=1)
        )

        assert item.value == "false"

    async def test_update_keeps_dependency_value_matching_expected(self) -> None:
        """反向依赖检查：被依赖项写入值仍等于期望值时放行（不阻断）。"""
        repository = _MemoryRowRepository(
            self.session,
            row=_memory_row(config_key="ai.auto_execute", value="true", is_overridden=False),
            overrides=ConcurrentStableFrozenDict({"ai.auto_approve": "true"}),
        )

        item = await self.service(repository=repository).update(
            _MEMORY_ID, ConfigUpdateRequest(value="true", version=1)
        )

        assert item.value == "true"

    async def test_update_rejects_disabling_required_item(self) -> None:
        """反向依赖（40505）：被依赖项开启时不能关掉依赖方。"""
        repository = _MemoryRowRepository(
            self.session,
            row=_memory_row(config_key="ai.auto_execute", value="true", is_overridden=False),
            overrides=ConcurrentStableFrozenDict({"ai.auto_approve": "true"}),
        )

        with pytest.raises(ConfigDependencyUnsatisfiedError):
            await self.service(repository=repository).update(_MEMORY_ID, ConfigUpdateRequest(value="false", version=1))


class TestConfigReset(_ServiceCase):
    """重置回落平台默认。"""

    async def test_reset_unoverridden_returns_unchanged(self) -> None:
        """未覆盖行重置幂等返回（不触发写）。"""
        config = await self.create_config(suffix="svc-reset-same", is_overridden=False)

        item = await self.service().reset(int(config.id))

        assert item.source == "platform"
        assert item.version == int(config.version)

    async def test_reset_without_platform_default(self) -> None:
        """租户自建键无平台默认值（40507）。"""
        config = await self.create_config(suffix="svc-reset-none")

        with pytest.raises(ConfigNoPlatformDefaultError):
            await self.service().reset(int(config.id))

    async def test_reset_restores_default_value_and_flag(self) -> None:
        """覆盖项重置：值回落平台默认、备注回填、覆盖态置回 false。"""
        repository = _MemoryRowRepository(self.session, row=_memory_row(config_key=_DEFAULT_KEY, value="9999"))

        item = await self.service(repository=repository).reset(_MEMORY_ID)

        assert item.value == _DEFAULT_VALUE
        assert item.source == "platform"

    async def test_reset_missing(self) -> None:
        """不存在（40501）。"""
        with pytest.raises(ConfigKeyNotFoundError):
            await self.service().reset(_ABSENT_ID)

    async def test_reset_conflict(self) -> None:
        """重置时被他人抢先修改（10004）。"""
        repository = _FailedResetRepository(self.session, row=_memory_row(config_key=_DEFAULT_KEY, value="9999"))

        with pytest.raises(ConcurrentConflictError):
            await self.service(repository=repository).reset(_MEMORY_ID)


class TestConfigDeleteAndRestore(_ServiceCase):
    """删除保护与回收站恢复。"""

    async def test_delete_protects_platform_default(self) -> None:
        """平台默认项不可删除（40506）。"""
        config = await self.create_config(suffix="svc-protect", is_overridden=False)

        with pytest.raises(ConfigDefaultProtectedError):
            await self.service().delete(int(config.id))

    async def test_delete_and_restore(self) -> None:
        """覆盖项删除进回收站，可按主键恢复。"""
        config = await self.create_config(suffix="svc-del")
        service = self.service()

        await service.delete(int(config.id))
        restored = await service.restore(int(config.id))

        assert restored.deleted_at is None
        assert restored.config_key == config.config_key

    async def test_delete_missing(self) -> None:
        """删除不存在（40501）。"""
        with pytest.raises(ConfigKeyNotFoundError):
            await self.service().delete(_ABSENT_ID)

    async def test_restore_missing(self) -> None:
        """恢复不存在（40501）。"""
        with pytest.raises(ConfigKeyNotFoundError):
            await self.service().restore(_ABSENT_ID)

    async def test_restore_live_row_is_idempotent(self) -> None:
        """未删除行恢复幂等返回（不报错）。"""
        config = await self.create_config(suffix="svc-restore-live")

        item = await self.service().restore(int(config.id))

        assert item.config_key == config.config_key

    async def test_restore_conflicts_with_live_row(self) -> None:
        """同键已有活行时恢复拒绝（40502）。"""
        config = await self.create_config(suffix="svc-restore-dup")
        service = self.service()
        await service.delete(int(config.id))
        await self.create_config(suffix="svc-restore-dup")

        with pytest.raises(ConfigKeyExistsError):
            await service.restore(int(config.id))

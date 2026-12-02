"""语言清单管理服务（Kiwi 3230）：默认语言唯一与保护、连带失效、字段级审计。

口径：平台默认语言行由种子下发（`is_overridden=false`），租户改值 / 新增即 `true`；切默认先清其它行标记再置本条；
默认语言不可停用 / 不可删除 / 标记不可取消；停用或删除后必须仍有启用语言。

**被种子堵住的两条分支**用仓储替身覆盖：
- 「设为默认」会 `clear_default` 掉共享库里种子的默认标记 → 替身把该动作变为空操作；
- 「最后一条启用语言」的计数是全表口径（种子恒两条启用）→ 替身让 `count_enabled` 返回 1。
替身只覆写一个方法，其余走真库真会话。
"""

from __future__ import annotations

from datetime import datetime

import pytest

from bms_core.audit.base import AuditCapturer
from bms_core.core.exceptions import (
    ConcurrentConflictError,
    I18nMessageKeyInvalidError,
    LocaleCodeExistsError,
    LocaleDefaultConflictError,
    LocaleDefaultProtectedError,
    LocaleHasMessagesError,
    LocaleLastEnabledError,
    LocaleNotFoundError,
)
from bms_core.db.session import DbSession
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.i18n.cache import MemoryI18nCacheRegion
from bms_core.i18n.invalidate import I18nInvalidator
from bms_core.i18n.registry import BaseLocaleRegistry
from bms_core.i18n.registry_sql import SqlLocaleRegistry
from bms_core.models.platform.i18n import SysI18nLocale
from bms_platform.domains.i18n.repositories.locale import LocaleRepository
from bms_platform.domains.i18n.schemas.i18n import LocaleCreateRequest, LocaleUpdateRequest
from bms_platform.domains.i18n.services.locale import LocaleAdminService
from tests_support.audit import RecordingAudit
from tests_support.cases import PlatformTenantSessionCase

pytestmark = pytest.mark.kiwi_id(3230)

_DEFAULT_LOCALE = "zh-CN"
_MEMORY_LOCALE_ID = 9_000_000_000_000_000_006
"""内存行替身的主键（不与真实行冲突）。"""


class _MemoryDefaultRepository(LocaleRepository):
    """「设为默认」的内存行替身：整条链路只碰一行内存数据。

    为什么不能用真库：`clear_default` 会清掉所有人（含种子 `zh-CN`）的默认标记，而「置本条为默认」是**真写**——
    并行窗口内其它 worker 会把这条测试语言当成系统默认语言（第 71 批实测踩过）。故 `get_by_code` / `create` /
    `update_checked` 全部收敛到内存行，`clear_default` 变空操作（真实现由仓储用例覆盖）。
    """

    def __init__(self, session: DbSession, *, code: str, existing: bool = False) -> None:
        """初始化。

        Args:
            session: 租户库会话（其余查询仍走真会话）。
            code: 内存行的语言标识。
            existing: 内存行是否「已存在」（新增用例初始不存在，改默认用例初始已存在）。
        """
        super().__init__(session)
        self._row = SysI18nLocale(
            id=_MEMORY_LOCALE_ID,
            code=code,
            name="内存语言",
            status="enabled",
            rtl=False,
            is_default=False,
            sort=0,
            is_overridden=False,
            version=1,
        )
        self._existing = existing

    async def get_by_code(self, code: str) -> SysI18nLocale | None:
        """按标识取：目标码在内存行「已存在」时返回它，否则走真库。"""
        if code.strip().lower() == self._row.code.lower():
            return self._row if self._existing else None
        return await super().get_by_code(code)

    async def create(self, **values: object) -> SysI18nLocale:
        """新增：只改内存行（不落库），之后该码视为已存在。"""
        for key, value in values.items():
            setattr(self._row, key, value)
        self._existing = True
        return self._row

    async def update_checked(self, item_id: int, *, expected_version: int, now: datetime, **values: object) -> bool:
        """带乐观锁更新：内存行直接改。"""
        if item_id == _MEMORY_LOCALE_ID:
            for key, value in values.items():
                setattr(self._row, key, value)
            self._row.version = expected_version + 1
            return True
        return await super().update_checked(item_id, expected_version=expected_version, now=now, **values)

    async def clear_default(self, *, exclude_id: int | None, now: datetime) -> None:
        """空操作（真实现见 `LocaleRepository.clear_default`，由仓储用例覆盖）。"""
        del exclude_id, now


class _SingleEnabledRepository(LocaleRepository):
    """启用计数替身：共享库恒有两条启用语言，「最后一条启用」分支只能靠替身。"""

    async def count_enabled(self) -> int:
        """恒返回 1（模拟「只剩这一条启用」）。"""
        return 1


class _ServiceCase(PlatformTenantSessionCase):
    """服务层用例公共构造（租户库会话 + 真实 SQL 语言清单 + 进程内缓存域）。"""

    def registry(self) -> BaseLocaleRegistry:
        """每次新建语言清单实现（无共享缓存，读到的就是库里当前状态）。"""
        return SqlLocaleRegistry(engines=self.app.state.engine_registry, cache=MemoryI18nCacheRegion())

    def service(
        self,
        *,
        repository: LocaleRepository | None = None,
        with_invalidator: bool = False,
        audit: AuditCapturer | None = None,
    ) -> LocaleAdminService:
        """构造语言清单管理服务。

        Args:
            repository: 仓储（None = 真库仓储；替身用于不可达分支）。
            with_invalidator: 是否注入真实的缓存失效器（False 走 `invalidator=None` 分支）。
            audit: 审计捕获器（None = 不留痕）。

        Returns:
            LocaleAdminService: 服务实例。
        """
        cache = MemoryI18nCacheRegion()
        registry = self.registry()
        return LocaleAdminService(
            repository if repository is not None else LocaleRepository(self.session),
            DbUnitOfWork(self.session),
            registry=registry,
            invalidator=I18nInvalidator(cache, registry) if with_invalidator else None,
            audit=audit,
        )


class TestLocaleRead(_ServiceCase):
    """分页与启用清单。"""

    async def test_page_filters_by_keyword(self) -> None:
        """关键字收敛到自己那行。"""
        locale = await self.create_locale(suffix="svc-page")

        page = await self.service().page(page=1, size=10, keyword=locale.code)

        assert [item.code for item in page.list] == [locale.code]

    async def test_list_enabled_contains_own_locale(self) -> None:
        """启用清单：包含自造启用语言，且按 sort 升序。"""
        locale = await self.create_locale(suffix="svc-enabled", sort=42)

        items = await self.service().list_enabled()

        codes = [item.code for item in items]
        assert locale.code in codes
        assert [item.sort for item in items] == sorted(item.sort for item in items)


class TestLocaleCreate(_ServiceCase):
    """新增语言。"""

    async def test_create_normalizes_code(self) -> None:
        """标识归一为标准形态（大小写不敏感比较一致），默认文案去空白。"""
        code = self.locale_code("svc-norm")

        item = await self.service().create(LocaleCreateRequest(code=code.upper(), name="  测试语言  "))

        assert item.code.lower() == code.lower()
        assert item.name == "测试语言"
        assert item.is_overridden is True

    async def test_create_rejects_duplicate(self) -> None:
        """同标识（大小写不计）重复（44001）。"""
        locale = await self.create_locale(suffix="svc-dup")

        with pytest.raises(LocaleCodeExistsError):
            await self.service().create(LocaleCreateRequest(code=locale.code.upper(), name="重复"))

    async def test_create_rejects_bad_code(self) -> None:
        """标识不符合 IETF 形态（44003）。"""
        with pytest.raises(I18nMessageKeyInvalidError):
            await self.service().create(LocaleCreateRequest(code="123", name="非法"))

    async def test_create_rejects_disabled_default(self) -> None:
        """默认语言必须为启用状态（44003）。"""
        with pytest.raises(I18nMessageKeyInvalidError):
            await self.service().create(
                LocaleCreateRequest(code=self.locale_code("svc-def"), name="x", status="disabled", is_default=True)
            )

    async def test_create_as_default_keeps_single_default(self) -> None:
        """设为默认：清其它行标记后置本条（整条链路走内存行，不动共享库的默认标记）。"""
        code = self.locale_code("svc-asdef")
        service = self.service(repository=_MemoryDefaultRepository(self.session, code=code))

        item = await service.create(LocaleCreateRequest(code=code, name="新默认", is_default=True))

        assert item.is_default is True

    async def test_create_with_invalidator(self) -> None:
        """注入失效器时写后连带失效清单与语言包（不报错）。"""
        item = await self.service(with_invalidator=True).create(
            LocaleCreateRequest(code=self.locale_code("svc-inv"), name="失效")
        )

        assert item.code == self.locale_code("svc-inv")


class TestLocaleUpdate(_ServiceCase):
    """修改语言（乐观锁与默认语言保护）。"""

    async def test_update_fields(self) -> None:
        """改名 / RTL / 排序：只改传入字段、版本 +1、转覆盖态。"""
        locale = await self.create_locale(suffix="svc-upd")
        expected = int(locale.version)

        item = await self.service().update(
            locale.code,
            LocaleUpdateRequest(name="改后名", rtl=True, sort=9, version=expected),
        )

        assert item.name == "改后名"
        assert item.rtl is True
        assert item.sort == 9
        assert item.version == expected + 1

    async def test_update_missing(self) -> None:
        """语言不存在（44007）。"""
        with pytest.raises(LocaleNotFoundError):
            await self.service().update(self.locale_code("svc-absent"), LocaleUpdateRequest(name="无", version=1))

    async def test_update_rejects_conflict(self) -> None:
        """版本不匹配（10004）。"""
        locale = await self.create_locale(suffix="svc-stale")

        with pytest.raises(ConcurrentConflictError):
            await self.service().update(locale.code, LocaleUpdateRequest(name="并发", version=int(locale.version) + 5))

    async def test_update_rejects_bad_status(self) -> None:
        """状态非法（44003）。"""
        locale = await self.create_locale(suffix="svc-badstatus")

        with pytest.raises(I18nMessageKeyInvalidError):
            await self.service().update(locale.code, LocaleUpdateRequest(status="frozen", version=int(locale.version)))

    async def test_update_protects_default_locale(self) -> None:
        """默认语言不可停用（44005）、默认标记不可取消（44006）。"""
        detail = await self.service().page(page=1, size=10, keyword=_DEFAULT_LOCALE)
        version = detail.list[0].version
        # 只读方法会开启隐式事务，紧接写方法前必须结束它（否则 begin 报「已有事务」）
        await self.session.commit()

        with pytest.raises(LocaleDefaultProtectedError):
            await self.service().update(_DEFAULT_LOCALE, LocaleUpdateRequest(status="disabled", version=version))
        with pytest.raises(LocaleDefaultConflictError):
            await self.service().update(_DEFAULT_LOCALE, LocaleUpdateRequest(is_default=False, version=version))

    async def test_update_disable_non_default(self) -> None:
        """停用非默认语言：还有其它启用语言时放行。"""
        locale = await self.create_locale(suffix="svc-disable")

        item = await self.service().update(
            locale.code, LocaleUpdateRequest(status="disabled", version=int(locale.version))
        )

        assert item.status == "disabled"

    async def test_update_rejects_last_enabled(self) -> None:
        """停用后无启用语言（44004，替身让计数为 1）。"""
        locale = await self.create_locale(suffix="svc-last")

        with pytest.raises(LocaleLastEnabledError):
            await self.service(repository=_SingleEnabledRepository(self.session)).update(
                locale.code, LocaleUpdateRequest(status="disabled", version=int(locale.version))
            )

    async def test_update_sets_default(self) -> None:
        """设自身为默认：要求本行启用，清其它标记后置位（内存行，不动共享库的默认标记）。"""
        code = self.locale_code("svc-setdef")
        service = self.service(repository=_MemoryDefaultRepository(self.session, code=code, existing=True))

        item = await service.update(code, LocaleUpdateRequest(is_default=True, version=1))

        assert item.is_default is True

    async def test_update_default_requires_enabled_row(self) -> None:
        """停用行不可设为默认（44003）。"""
        locale = await self.create_locale(suffix="svc-defoff", status="disabled")

        with pytest.raises(I18nMessageKeyInvalidError):
            await self.service().update(locale.code, LocaleUpdateRequest(is_default=True, version=int(locale.version)))


class TestLocaleDelete(_ServiceCase):
    """删除语言（三类保护）。"""

    async def test_delete_missing(self) -> None:
        """语言不存在（44007）。"""
        with pytest.raises(LocaleNotFoundError):
            await self.service().delete(self.locale_code("svc-absent"))

    async def test_delete_protects_default(self) -> None:
        """默认语言不可删除（44005）。"""
        with pytest.raises(LocaleDefaultProtectedError):
            await self.service().delete(_DEFAULT_LOCALE)

    async def test_delete_blocked_by_messages(self) -> None:
        """仍有语言包数据（44002）。"""
        locale = await self.create_locale(suffix="svc-hasmsg")
        await self.create_message(msg_key=f"{self.slug('svc-loc')}.page.title", locale=locale.code)

        with pytest.raises(LocaleHasMessagesError):
            await self.service().delete(locale.code)

    async def test_delete_rejects_last_enabled(self) -> None:
        """删除后无启用语言（44004，替身让计数为 1）。"""
        locale = await self.create_locale(suffix="svc-del-last")

        with pytest.raises(LocaleLastEnabledError):
            await self.service(repository=_SingleEnabledRepository(self.session)).delete(locale.code)

    async def test_delete_soft_deletes(self) -> None:
        """删除成功：清单里不再出现（软删）。"""
        locale = await self.create_locale(suffix="svc-del")
        service = self.service()

        await service.delete(locale.code)
        page = await service.page(page=1, size=10, keyword=locale.code)

        assert not page.list


class TestLocaleAudit(_ServiceCase):
    """字段级审计（新增 / 修改 / 删除三种变更形态）。"""

    async def test_capture_shapes(self) -> None:
        """新增留全字段（old=None）、修改留差异、删除留全字段（new=None）。"""
        audit = RecordingAudit()
        service = self.service(audit=audit)
        code = self.locale_code("svc-audit")

        created = await service.create(LocaleCreateRequest(code=code, name="审计语言"))
        await service.update(code, LocaleUpdateRequest(name="改名", version=created.version))
        await service.delete(code)

        assert len(list(audit.events)) == 3
        assert audit.events[0][0] == "sys_i18n_locale"
        assert all(change.old is None for change in audit.events[0][2])
        assert {change.field for change in audit.events[1][2]} == {"name"}
        assert all(change.new is None for change in audit.events[2][2])

    async def test_capture_failure_does_not_break_write(self) -> None:
        """留痕失败只告警，不反噬业务写。"""
        item = await self.service(audit=RecordingAudit(fail=True)).create(
            LocaleCreateRequest(code=self.locale_code("svc-audit-fail"), name="留痕失败")
        )

        assert item.code == self.locale_code("svc-audit-fail")

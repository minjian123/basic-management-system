"""语言包管理服务（Kiwi 3231）：下发合并、三段保存、覆盖标记、幂等、缓存失效、审计。

口径：默认语言包打底、请求语言覆盖（前端不配 `fallbackLocale` 也看不到 key 原文）；`adds` 命中已存在
`(key, locale)` 转更新；`deletes` 只允许删租户自建行（平台默认行 44008）；写后按受影响语言失效缓存，
失效失败只告警（`degraded=true`）。

翻译器与语言清单都用**真实实现**（`DbTranslator` / `SqlLocaleRegistry`，各自新建缓存域），故下发断言看的是
真实合并结果；「幂等命中」在装配态是 Redis 实现，本文件用幂等存储替身覆盖「已存在则复用首次结果」分支。
"""

# pyright: reportArgumentType=false, reportPrivateUsage=false
# 理由：请求契约的主键字段在入参侧是「字符串化雪花主键」，用例按前端同形传字符串 / 字符串集合（服务端再转整型）；
# 另直调三个私有纯函数（幂等摘要 / 覆盖标记 / 载荷数值归一）——它们没有公开入口，脏值只能直调验证。

from __future__ import annotations

import pytest

from bms_core.audit.base import AuditCapturer
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import (
    ConcurrentConflictError,
    I18nMessageKeyInvalidError,
    I18nMessageNotFoundError,
)
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.i18n.cache import I18nCacheRegion, MemoryI18nCacheRegion
from bms_core.i18n.db import DbTranslator
from bms_core.i18n.invalidate import I18nInvalidator
from bms_core.i18n.registry import BaseLocaleRegistry
from bms_core.i18n.registry_sql import SqlLocaleRegistry
from bms_core.idempotency.base import IdempotencyStore
from bms_platform.domains.i18n.repositories.locale import LocaleRepository
from bms_platform.domains.i18n.repositories.message import MessageRepository
from bms_platform.domains.i18n.schemas.i18n import (
    MessageAddItem,
    MessageSaveRequest,
    MessageUpdateItem,
)
from bms_platform.domains.i18n.services.message import MessageAdminService, _as_int, _digest, _overridden
from tests_support.audit import RecordingAudit
from tests_support.cases import PlatformTenantSessionCase, PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3231)

_DEFAULT_LOCALE = "zh-CN"
_OTHER_LOCALE = "en-US"


class _CachedIdempotency(IdempotencyStore):
    """幂等存储替身：`begin` 恒假（键已占用）、`load` 回带首次结果（覆盖「重复提交复用」分支）。"""

    auto_register: bool = False

    def __init__(  # bare-collections:allow - 幂等契约载荷是内置 dict
        self, payload: dict[str, object]
    ) -> None:
        """初始化。

        Args:
            payload: 首次结果载荷（键 → 值）。
        """
        self._payload = payload
        self.saved: ConcurrentStableList[tuple[str, ConcurrentStableDict[str, object]]] = ConcurrentStableList()

    async def begin(self, key: str, *, ttl: int = 60) -> bool:
        """恒返回 False（表示键已被首次请求占用）。"""
        del key, ttl
        return False

    async def load(self, key: str) -> dict[str, object] | None:  # bare-collections:allow - 幂等契约载荷是内置 dict
        """回带首次结果。"""
        del key
        return dict(self._payload)

    async def save(  # bare-collections:allow - 幂等契约载荷是内置 dict
        self, key: str, payload: dict[str, object], *, ttl: int = 60
    ) -> None:
        """记录写入（替身实际不会被调用，保留以备断言）。"""
        del ttl
        self.saved.add((key, ConcurrentStableDict(payload)))


class _FirstRunIdempotency(IdempotencyStore):
    """幂等存储替身：`begin` 恒真（首次占用）、`load` 恒空、`save` 记录写入。"""

    auto_register: bool = False

    def __init__(self) -> None:
        """初始化。"""
        self.saved: ConcurrentStableList[tuple[str, ConcurrentStableDict[str, object]]] = ConcurrentStableList()

    async def begin(self, key: str, *, ttl: int = 60) -> bool:
        """恒返回 True（首次占用）。"""
        del key, ttl
        return True

    async def load(self, key: str) -> dict[str, object] | None:  # bare-collections:allow - 幂等契约载荷是内置 dict
        """恒返回 None（首次请求还没有结果）。"""
        del key
        return None

    async def save(  # bare-collections:allow - 幂等契约载荷是内置 dict
        self, key: str, payload: dict[str, object], *, ttl: int = 60
    ) -> None:
        """记录写入。"""
        del ttl
        self.saved.add((key, ConcurrentStableDict(payload)))


class _MissIdempotency(IdempotencyStore):
    """幂等存储替身：`begin` 恒假（键被占）但 `load` 取不到结果（覆盖「继续执行」分支）。"""

    auto_register: bool = False

    async def begin(self, key: str, *, ttl: int = 60) -> bool:
        """恒返回 False（键已被占用）。"""
        del key, ttl
        return False

    async def load(self, key: str) -> dict[str, object] | None:  # bare-collections:allow - 幂等契约载荷是内置 dict
        """恒返回 None（首次结果已过期 / 丢失）。"""
        del key
        return None

    async def save(  # bare-collections:allow - 幂等契约载荷是内置 dict
        self, key: str, payload: dict[str, object], *, ttl: int = 60
    ) -> None:
        """空实现（命中分支不会调用）。"""
        del key, payload, ttl


class _FailedUpdateMessageRepository(MessageRepository):
    """转更新冲突替身：`update_checked` 恒失败（模拟「新增命中已存在行但被抢先改」）。"""

    async def update_checked(self, item_id: int, *, expected_version: int, now: object, **values: object) -> bool:
        """恒返回 False（并发冲突）。"""
        del item_id, expected_version, now, values
        return False


class _ServiceCase(PlatformTenantSessionCase):
    """服务层用例公共构造（真实翻译器 / 语言清单 + 进程内缓存域）。"""

    def registry(self) -> BaseLocaleRegistry:
        """每次新建语言清单实现（无共享缓存，读到库内当前状态）。"""
        return SqlLocaleRegistry(engines=self.app.state.engine_registry, cache=MemoryI18nCacheRegion())

    def service(
        self,
        *,
        repository: MessageRepository | None = None,
        cache: I18nCacheRegion | None = None,
        with_invalidator: bool = False,
        audit: AuditCapturer | None = None,
        idempotency: IdempotencyStore | None = None,
    ) -> MessageAdminService:
        """构造语言包管理服务。

        Args:
            repository: 语言包仓储（None = 真库仓储；替身用于不可达分支）。
            cache: 国际化缓存域（None = 新建进程内实现）。
            with_invalidator: 是否注入真实失效器（False 走 `invalidator=None` 分支）。
            audit: 审计捕获器（None = 不留痕）。
            idempotency: 幂等存储（None = 不做幂等）。

        Returns:
            MessageAdminService: 服务实例。
        """
        region = cache if cache is not None else MemoryI18nCacheRegion()
        registry = self.registry()
        return MessageAdminService(
            repository if repository is not None else MessageRepository(self.session),
            LocaleRepository(self.session),
            DbUnitOfWork(self.session),
            translator=DbTranslator(engines=self.app.state.engine_registry, registry=registry, cache=region),
            registry=registry,
            cache=region,
            invalidator=I18nInvalidator(region, registry) if with_invalidator else None,
            audit=audit,
            idempotency=idempotency,
        )


class TestMessagePage(_ServiceCase):
    """维护列表（模块前缀 / 只看缺失）。"""

    async def test_page_filters_by_module(self) -> None:
        """模块前缀收敛到自造行。"""
        module = self.slug("svc-page")
        await self.create_message(msg_key=f"{module}.page.title", value="标题")

        page = await self.service().page(page=1, size=10, module=module)

        assert [item.msg_key for item in page.list] == [f"{module}.page.title"]
        assert page.list[0].module == module

    async def test_page_missing_only(self) -> None:
        """只看缺失：空白文案。"""
        module = self.slug("svc-missing")
        await self.create_message(msg_key=f"{module}.page.blank", value="  ")

        page = await self.service().page(page=1, size=10, module=module, missing_only=True)

        assert [item.msg_key for item in page.list] == [f"{module}.page.blank"]


class TestMessagePayload(_ServiceCase):
    """运行时下发（默认打底 + 请求语言覆盖 + 回退标记）。"""

    async def test_payload_overrides_default_with_target_locale(self) -> None:
        """请求语言文案覆盖默认语言同名 key，其余 key 仍来自默认语言包。"""
        module = self.slug("svc-payload")
        msg_key = f"{module}.page.title"
        await self.create_message(msg_key=msg_key, locale=_DEFAULT_LOCALE, value="中文标题")
        await self.create_message(msg_key=msg_key, locale=_OTHER_LOCALE, value="English title")

        payload = await self.service().payload(locale=_OTHER_LOCALE)

        assert payload.locale == _OTHER_LOCALE
        assert payload.fallback is False
        assert payload.messages[msg_key] == "English title"

    async def test_payload_falls_back_for_unknown_locale(self) -> None:
        """未登记语言回退默认语言并标记回退。"""
        payload = await self.service().payload(locale=self.locale_code("svc-unknown"))

        assert payload.locale == _DEFAULT_LOCALE
        assert payload.fallback is True

    async def test_payload_resolves_accept_language(self) -> None:
        """未显式指定时的语言由 `Accept-Language` 解析。"""
        payload = await self.service().payload(accept_language="en-US,en;q=0.9")

        assert payload.locale == _OTHER_LOCALE
        assert payload.fallback is False


class TestMessageSave(_ServiceCase):
    """批量保存（三段差异 + 覆盖标记 + 乐观锁 + 只删自建行）。"""

    async def test_adds_creates_with_overridden_flag(self) -> None:
        """新增行按「是否等于种子值」派生覆盖标记（自造 key 不在种子里 → 覆盖态）。"""
        msg_key = f"{self.slug('svc-add')}.page.title"
        service = self.service()

        result = await service.save(
            MessageSaveRequest(
                adds=ConcurrentStableList([MessageAddItem(msg_key=msg_key, locale=_DEFAULT_LOCALE, value="新文案")])
            )
        )
        page = await service.page(page=1, size=10, keyword=msg_key)

        assert result.created == 1
        assert page.list[0].is_overridden is True

    async def test_adds_existing_becomes_update(self) -> None:
        """`adds` 命中已存在组合转更新（幂等 upsert）。"""
        msg_key = f"{self.slug('svc-upsert')}.page.title"
        await self.create_message(msg_key=msg_key, locale=_DEFAULT_LOCALE, value="第一版")
        service = self.service()

        result = await service.save(
            MessageSaveRequest(
                adds=ConcurrentStableList([MessageAddItem(msg_key=msg_key, locale=_DEFAULT_LOCALE, value="第二版")])
            )
        )
        page = await service.page(page=1, size=10, keyword=msg_key)

        assert (result.created, result.updated) == (0, 1)
        assert page.list[0].value == "第二版"

    async def test_updates_reject_stale_version(self) -> None:
        """`updates` 行版本不匹配（10004）。"""
        msg_key = f"{self.slug('svc-stale')}.page.title"
        message = await self.create_message(msg_key=msg_key, value="旧")

        with pytest.raises(ConcurrentConflictError):
            await self.service().save(
                MessageSaveRequest(
                    updates=ConcurrentStableList(
                        [MessageUpdateItem(id=int(message.id), value="新", version=int(message.version) + 5)]
                    )
                )
            )

    async def test_updates_missing_row(self) -> None:
        """`updates` 目标不存在（44008）。"""
        with pytest.raises(I18nMessageNotFoundError):
            await self.service().save(
                MessageSaveRequest(
                    updates=ConcurrentStableList([MessageUpdateItem(id=9_000_000_000_000_000_005, version=1)])
                )
            )

    async def test_deletes_rejects_platform_default(self) -> None:
        """平台默认文案不可删除（44008）。"""
        service = self.service()
        page = await service.page(page=1, size=20, module="common")
        seed_row = next(item for item in page.list if item.is_overridden is False)
        # 只读方法会开启隐式事务，紧接写方法前必须结束它（否则 begin 报「已有事务」）
        await self.session.commit()

        with pytest.raises(I18nMessageNotFoundError):
            await service.save(MessageSaveRequest(deletes=ConcurrentStableList([seed_row.id])))

    async def test_deletes_own_row(self) -> None:
        """租户自建行可删（软删后列表看不到）。"""
        msg_key = f"{self.slug('svc-del')}.page.title"
        message = await self.create_message(msg_key=msg_key, value="待删")
        service = self.service()

        result = await service.save(MessageSaveRequest(deletes=ConcurrentStableList([int(message.id)])))
        page = await service.page(page=1, size=10, keyword=msg_key)

        assert result.deleted == 1
        assert not page.list

    async def test_rejects_bad_key_and_unknown_locale(self) -> None:
        """文案 key 形态非法与语言未登记都是 44003。"""
        service = self.service()

        with pytest.raises(I18nMessageKeyInvalidError):
            await service.save(
                MessageSaveRequest(
                    adds=ConcurrentStableList([MessageAddItem(msg_key="NotAKey", locale=_DEFAULT_LOCALE)])
                )
            )
        with pytest.raises(I18nMessageKeyInvalidError):
            await service.save(
                MessageSaveRequest(
                    adds=ConcurrentStableList(
                        [
                            MessageAddItem(
                                msg_key=f"{self.slug('svc-noloc')}.page.title", locale=self.locale_code("svc-noloc")
                            )
                        ]
                    )
                )
            )

    async def test_invalidator_reports_version(self) -> None:
        """注入失效器时保存返回失效后的版本号（≥0）。"""
        msg_key = f"{self.slug('svc-inv')}.page.title"

        result = await self.service(with_invalidator=True).save(
            MessageSaveRequest(
                adds=ConcurrentStableList([MessageAddItem(msg_key=msg_key, locale=_DEFAULT_LOCALE, value="x")])
            )
        )

        assert result.version >= 0

    async def test_idempotency_reuses_first_result(self) -> None:
        """幂等键已占用时直接复用首次结果（不重复落库）。"""
        store = _CachedIdempotency({"created": 2, "updated": 1, "deleted": 0, "version": 7})
        service = self.service(idempotency=store)

        result = await service.save(
            MessageSaveRequest(
                adds=ConcurrentStableList(
                    [MessageAddItem(msg_key=f"{self.slug('svc-idem')}.page.title", locale=_DEFAULT_LOCALE)]
                )
            ),
            idempotency_key="dup-key",
        )

        assert (result.created, result.updated, result.deleted, result.version) == (2, 1, 0, 7)
        assert not store.saved

    async def test_adds_existing_same_value_keeps_row(self) -> None:
        """`adds` 命中已存在且值相同：不转更新（created / updated 都为 0）。"""
        msg_key = f"{self.slug('svc-same')}.page.title"
        await self.create_message(msg_key=msg_key, locale=_DEFAULT_LOCALE, value="不变")

        result = await self.service().save(
            MessageSaveRequest(
                adds=ConcurrentStableList([MessageAddItem(msg_key=msg_key, locale=_DEFAULT_LOCALE, value="不变")])
            )
        )

        assert (result.created, result.updated) == (0, 0)

    async def test_updates_same_value_skips_change_record(self) -> None:
        """`updates` 值未变：仍算更新一次，但不产生字段级变更。"""
        msg_key = f"{self.slug('svc-same-upd')}.page.title"
        message = await self.create_message(msg_key=msg_key, locale=_DEFAULT_LOCALE, value="同值")
        audit = RecordingAudit()

        result = await self.service(audit=audit).save(
            MessageSaveRequest(
                updates=ConcurrentStableList(
                    [MessageUpdateItem(id=int(message.id), value="同值", version=int(message.version))]
                )
            )
        )

        assert result.updated == 1
        assert not audit.events

    async def test_idempotency_first_run_saves_result(self) -> None:
        """幂等键首次占用：照常保存并写回首次结果。"""
        store = _FirstRunIdempotency()
        msg_key = f"{self.slug('svc-idem-first')}.page.title"

        result = await self.service(idempotency=store).save(
            MessageSaveRequest(
                adds=ConcurrentStableList([MessageAddItem(msg_key=msg_key, locale=_DEFAULT_LOCALE, value="首发")])
            ),
            idempotency_key="first-run",
        )

        assert result.created == 1
        assert len(store.saved) == 1

    async def test_idempotency_miss_continues(self) -> None:
        """幂等键被占但取不到结果：继续执行保存（不返回空结果）。"""
        msg_key = f"{self.slug('svc-idem-miss')}.page.title"

        result = await self.service(idempotency=_MissIdempotency()).save(
            MessageSaveRequest(
                adds=ConcurrentStableList([MessageAddItem(msg_key=msg_key, locale=_DEFAULT_LOCALE, value="继续")])
            ),
            idempotency_key="miss-run",
        )

        assert result.created == 1

    async def test_adds_existing_update_conflict(self) -> None:
        """`adds` 命中已存在行但转更新时版本冲突（10004）。"""
        msg_key = f"{self.slug('svc-upsert-conflict')}.page.title"
        await self.create_message(msg_key=msg_key, locale=_DEFAULT_LOCALE, value="旧")

        with pytest.raises(ConcurrentConflictError):
            await self.service(repository=_FailedUpdateMessageRepository(self.session)).save(
                MessageSaveRequest(
                    adds=ConcurrentStableList([MessageAddItem(msg_key=msg_key, locale=_DEFAULT_LOCALE, value="新")])
                )
            )

    async def test_updates_changed_value_records_audit(self) -> None:
        """`updates` 值变化：记一条字段级变更。"""
        msg_key = f"{self.slug('svc-changed')}.page.title"
        message = await self.create_message(msg_key=msg_key, locale=_DEFAULT_LOCALE, value="旧值")
        audit = RecordingAudit()

        result = await self.service(audit=audit).save(
            MessageSaveRequest(
                updates=ConcurrentStableList(
                    [MessageUpdateItem(id=int(message.id), value="新值", version=int(message.version))]
                )
            )
        )

        assert result.updated == 1
        assert audit.events[0][2][0].new == "新值"

    async def test_deletes_missing_row(self) -> None:
        """删除不存在的行（44008）。"""
        with pytest.raises(I18nMessageNotFoundError):
            await self.service().save(MessageSaveRequest(deletes=ConcurrentStableList([9_000_000_000_000_000_007])))

    async def test_save_survives_audit_failure(self) -> None:
        """留痕失败只告警，不反噬业务写。"""
        msg_key = f"{self.slug('svc-audit-fail')}.page.title"

        result = await self.service(audit=RecordingAudit(fail=True)).save(
            MessageSaveRequest(
                adds=ConcurrentStableList([MessageAddItem(msg_key=msg_key, locale=_DEFAULT_LOCALE, value="留痕失败")])
            )
        )

        assert result.created == 1

    async def test_audit_captures_add_and_delete(self) -> None:
        """新增与删除都留字段级变更（新增 old=None，删除 new=None）。"""
        audit = RecordingAudit()
        service = self.service(audit=audit)
        msg_key = f"{self.slug('svc-audit')}.page.title"

        await service.save(
            MessageSaveRequest(
                adds=ConcurrentStableList([MessageAddItem(msg_key=msg_key, locale=_DEFAULT_LOCALE, value="留痕")])
            )
        )
        page = await service.page(page=1, size=10, keyword=msg_key)
        # 只读方法会开启隐式事务，紧接写方法前必须结束它（否则 begin 报「已有事务」）
        await self.session.commit()
        await service.save(MessageSaveRequest(deletes=ConcurrentStableList([page.list[0].id])))

        assert len(list(audit.events)) == 2
        assert audit.events[0][0] == "sys_i18n_message"
        assert audit.events[0][2][0].old is None
        assert audit.events[1][2][0].new is None


class TestMessageInvalidate(_ServiceCase):
    """缓存主动失效（无失效器时降级）。"""

    async def test_invalidate_without_invalidator_degrades(self) -> None:
        """未注入失效器：版本 0 且标记降级（不抛错）。"""
        result = await self.service().invalidate_cache()

        assert result.version == 0
        assert result.degraded is True

    async def test_invalidate_with_invalidator(self) -> None:
        """注入真实失效器：返回版本号（大于 0）且不降级。"""
        result = await self.service(with_invalidator=True).invalidate_cache()

        assert result.version > 0
        assert result.degraded is False


class TestMessageHelpers(PlatformUnitCase):
    """内部纯函数（幂等摘要 / 覆盖标记 / 载荷数值归一）。"""

    async def test_digest_is_stable_per_request(self) -> None:
        """同一变更集摘要稳定，不同变更集不同。"""
        first = MessageSaveRequest(
            adds=ConcurrentStableList([MessageAddItem(msg_key="a.bc", locale=_DEFAULT_LOCALE, value="x")])
        )
        second = MessageSaveRequest(
            adds=ConcurrentStableList([MessageAddItem(msg_key="a.bc", locale=_DEFAULT_LOCALE, value="y")])
        )

        assert _digest(first) == _digest(first)
        assert _digest(first) != _digest(second)
        assert len(_digest(first)) == 32

    async def test_overridden_compares_with_seed_value(self) -> None:
        """覆盖标记按「是否等于种子值」判定（不存在的 key 一律视为覆盖）。"""
        assert _overridden("absent.key.for.test", _DEFAULT_LOCALE, "任意") is True

    async def test_as_int_tolerates_dirty_payload(self) -> None:
        """幂等载荷数值归一：布尔 / 整数 / 数字串按值，其余按 0。"""
        assert _as_int(True) == 1
        assert _as_int(5) == 5
        assert _as_int("7") == 7
        assert _as_int("abc") == 0
        assert _as_int(None) == 0

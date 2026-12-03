"""公告业务服务：状态机 / 可见性 / 多语言 / 富文本清洗 / 事件 / 已读统计 / 过期下线。

公告是本域唯一带**状态机**的对象：草稿→发布中→已下线，且「已下线不可再编辑」「发布中不可撤回草稿」
是硬约束；可见性（发布中 + 时间窗口）在服务层与仓储层各判一次（读面实时、扫描收敛状态）。
用例逐例用命名空间派生的标题与语言键，只断言自己的行。
"""

# 本文件直调公告服务的私有纯函数（可见性 / 清洗 / 语言优先级）作为防线覆盖，
# 并读契约的可选字段，故放开私有使用与可选成员判定。
# pyright: reportPrivateUsage=false, reportOptionalMemberAccess=false, reportArgumentType=false

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.context import reset_current_user_id, set_current_user_id
from bms_core.core.exceptions import (
    NoticeContentInvalidError,
    NoticeNotFoundError,
    NoticeNotVisibleError,
    NoticeStatusConflictError,
    NoticeTimeInvalidError,
    ParamError,
)
from bms_notification.domains.notification.schemas.notice import (
    NoticeCreateRequest,
    NoticeTextInput,
    NoticeUpdateRequest,
)
from bms_notification.domains.notification.services.notice import MAX_I18N_LOCALES, NoticeService
from tests_support.notification import RecordingOutbox, seed_notice, seed_notice_i18n, seed_notice_read, utc_now
from tests_support.service_cases import NotificationDbCase

pytestmark = pytest.mark.kiwi_id(3433)

_LOCALE = "zh-CN"


class _OptionSets:
    """选项集注册表替身（业务端口）：默认无违规，可按需让某次校验报违规。"""

    def __init__(self, violations: ConcurrentStableList[str] | None = None) -> None:
        """初始化。

        Args:
            violations: 每次 `validate` 要回的违规项（None 表示合法）。
        """
        self.violations: ConcurrentStableList[str] = violations if violations is not None else ConcurrentStableList()

    def validate(self, value: str, *, option_set_key: str) -> ConcurrentStableList[str]:
        """回固定违规清单。

        Args:
            value: 选项值。
            option_set_key: 选项集标识。

        Returns:
            ConcurrentStableList[str]: 违规项。
        """
        del value, option_set_key
        return self.violations


class _Audience:
    """应读人数读取器替身（业务端口）。"""

    def __init__(self, count: int = 3) -> None:
        """初始化。

        Args:
            count: 要回的应读人数。
        """
        self.count = count

    async def count_enabled(self) -> int:
        """回应读人数。

        Returns:
            int: 应读人数。
        """
        return self.count


class _NoticeCase(NotificationDbCase):
    """公告服务用例共用：用户上下文、服务工厂与入参构造。"""

    uid: int
    outbox: RecordingOutbox

    async def setup_layer(self) -> None:
        """开会话、派生用户主键并置当前用户（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        self.uid = self.user_id()
        self.outbox = RecordingOutbox()
        self._user_token = set_current_user_id(self.uid)

    async def cleanup_layer(self) -> None:
        """复位当前用户上下文（**必须** `await super().cleanup_layer()`）。"""
        reset_current_user_id(self._user_token)
        await super().cleanup_layer()

    @asynccontextmanager
    async def as_user(self) -> AsyncGenerator[None]:
        """重复置位当前用户（保留给需要显式作用域的用例）。

        Yields:
            None: 上下文生效期。
        """
        token = set_current_user_id(self.uid)
        try:
            yield
        finally:
            reset_current_user_id(token)

    def service(self, *, option_sets: _OptionSets | None = None) -> NoticeService:
        """构造公告服务（注入发件箱替身）。

        Args:
            option_sets: 选项集替身（缺省无违规）。

        Returns:
            NoticeService: 服务实例。
        """
        return NoticeService(
            self.session,
            option_sets=option_sets or _OptionSets(),  # pyright: ignore[reportArgumentType]
            outbox=self.outbox,
        )

    def texts(
        self, title: str, content: str = "<p>正文</p>", *, locale: str = _LOCALE
    ) -> ConcurrentStableDict[str, NoticeTextInput]:
        """构造单语言文案映射。

        Args:
            title: 标题。
            content: 正文 HTML。
            locale: 语言标识。

        Returns:
            ConcurrentStableDict[str, NoticeTextInput]: 语言 → 文案。
        """
        inner: ConcurrentStableDict[str, NoticeTextInput] = ConcurrentStableDict(
            {locale: NoticeTextInput(title=title, content=content)}
        )
        return inner

    def create_request(self, title: str, **changes: object) -> NoticeCreateRequest:
        """构造新建请求。

        Args:
            title: 标题。
            **changes: 覆盖字段。

        Returns:
            NoticeCreateRequest: 请求契约。
        """
        payload = ConcurrentStableDict({"i18n": self.texts(title), "publish": True})
        payload.update(changes)
        return NoticeCreateRequest(**payload)  # pyright: ignore[reportArgumentType]

    async def create(self, title: str, **changes: object):
        """新建一条公告（发布态缺省）。

        Args:
            title: 标题。
            **changes: 覆盖字段。

        Returns:
            NoticeDetail: 详情。
        """
        return await self.service().create(
            self.create_request(title, **changes),
            now=utc_now(),
            request_locale=_LOCALE,
            tenant_id="1001",
        )


class TestCreate(_NoticeCase):
    """新建（草稿 / 发布 / 内容与时间校验 / 多语言归一）。"""

    async def test_publish_writes_row_i18n_and_event(self) -> None:
        """发布态：状态 published、附表落一条、事件 published 同事务入发件箱。"""
        title = self.ns.code("pub")

        detail = await self.create(title)

        assert (detail.status, detail.title) == ("published", title)
        assert detail.type == "system"
        assert detail.priority == "normal"
        assert self.outbox.types() == ["sys.notice.published"]
        assert self.outbox.last().payload["action"] == "published"
        assert self.outbox.last().aggregate_key == f"notice:{detail.id}"

    async def test_draft_does_not_emit(self) -> None:
        """草稿不发事件（事件只在进入发布态时产生）。"""
        detail = await self.create(self.ns.code("draft"), publish=False)

        assert detail.status == "draft"
        assert self.outbox.events == ConcurrentStableList()

    async def test_publish_requires_readable_content(self) -> None:
        """发布时正文去标签后为空即 70205。"""
        with pytest.raises(NoticeContentInvalidError) as exc:
            await self.create(self.ns.code("empty"), i18n=self.texts(self.ns.code("empty"), "<p> </p>"))

        assert exc.value.code == 70205

    async def test_title_bound_rejected_by_contract(self) -> None:
        """标题超 256 字符由请求契约先拦下（服务层的清洗校验只能被直调覆盖）。"""
        with pytest.raises(ValidationError):
            self.create_request("标" * 257)

    async def test_content_byte_bound_rejected(self) -> None:
        """正文按**字节**判超限（中文三字节，21000 字即超 60000 字节）。"""
        with pytest.raises(NoticeContentInvalidError):
            await self.create(self.ns.code("big"), i18n=self.texts(self.ns.code("big"), "<p>" + "汉" * 21000 + "</p>"))

    async def test_time_window_validation(self) -> None:
        """过期时间须晚于发布时间，且发布时不得已过期（70203）。"""
        now = utc_now()
        with pytest.raises(NoticeTimeInvalidError) as earlier:
            await self.create(
                self.ns.code("t1"),
                publish_at=now - timedelta(hours=1),
                expire_at=now - timedelta(hours=2),
            )
        with pytest.raises(NoticeTimeInvalidError) as expired:
            await self.create(self.ns.code("t2"), expire_at=now - timedelta(minutes=1))

        assert earlier.value.code == 70203
        assert expired.value.code == 70203

    async def test_timezone_aware_input_normalized(self) -> None:
        """带时区的发布时间按 UTC naive 入库。"""
        aware = datetime.now(UTC) + timedelta(hours=1)

        detail = await self.create(self.ns.code("tz"), publish_at=aware)

        assert detail.publish_at == aware.astimezone(UTC).replace(tzinfo=None)

    async def test_i18n_validation(self) -> None:
        """空映射 / 语言数超限 / 非法语言标识 / 缺必填语言标题一律 10001。"""
        service = self.service()
        base = ConcurrentStableDict({"i18n": self.texts(self.ns.code("x")), "publish": True})

        empty = ConcurrentStableDict(base)
        empty.set("i18n", ConcurrentStableDict())
        too_many: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {
                "i18n": ConcurrentStableDict(
                    {f"l{index}": NoticeTextInput(title="t") for index in range(MAX_I18N_LOCALES + 1)}
                ),
                "publish": True,
            }
        )
        bad_locale = ConcurrentStableDict(base)
        bad_locale.set("i18n", self.texts("t", locale="zh CN"))
        missing_required = ConcurrentStableDict(base)
        missing_required.set("i18n", self.texts("t", locale="en-US"))

        for payload in (empty, too_many, bad_locale, missing_required):
            with pytest.raises(ParamError):
                await service.create(
                    NoticeCreateRequest(**payload),  # pyright: ignore[reportArgumentType]
                    now=utc_now(),
                    request_locale=_LOCALE,
                    tenant_id="1001",
                )

    async def test_option_set_violation_rejected(self) -> None:
        """类型 / 优先级不在值域内按 10001（选项集是运行时唯一判定点）。"""
        service = self.service(option_sets=_OptionSets(ConcurrentStableList(["bad"])))

        with pytest.raises(ParamError):
            await service.create(
                self.create_request(self.ns.code("opt")),
                now=utc_now(),
                request_locale=_LOCALE,
                tenant_id="1001",
            )

    async def test_content_is_sanitized(self) -> None:
        """正文按白名单清洗（脚本标签与其内容被剔除）。"""
        detail = await self.create(
            self.ns.code("xss"),
            i18n=self.texts(self.ns.code("xss"), '<p>安全</p><script>alert("x")</script>'),
        )

        assert "安全" in detail.content
        assert "<script" not in detail.content
        assert "alert" not in detail.content

    async def test_publish_without_tenant_rejected(self) -> None:
        """发布态事件必须有租户位（缺上下文按 10001，不写无主事件）。"""
        with pytest.raises(ParamError):
            await self.service().create(
                self.create_request(self.ns.code("notenant")),
                now=utc_now(),
                request_locale=_LOCALE,
                tenant_id=None,
            )


class TestUpdate(_NoticeCase):
    """编辑（状态机冲突 / 置顶 / 时间窗 / 文案替换 / 事件动作）。"""

    async def test_offline_notice_rejected(self) -> None:
        """已下线不可再编辑（70204）。"""
        row = await seed_notice(self.session, title=self.ns.code("off"), status="offline")
        await self.session.commit()

        with pytest.raises(NoticeStatusConflictError) as exc:
            await self.service().update(
                int(row.id),
                NoticeUpdateRequest(is_top=True),
                now=utc_now(),
                request_locale=_LOCALE,
                tenant_id="1001",
                can_manage=True,
            )

        assert exc.value.code == 70204

    async def test_withdraw_to_draft_rejected(self) -> None:
        """发布中不可撤回草稿（70204）。"""
        row = await seed_notice(self.session, title=self.ns.code("wd"))
        await self.session.commit()

        with pytest.raises(NoticeStatusConflictError):
            await self.service().update(
                int(row.id),
                NoticeUpdateRequest(publish=False),
                now=utc_now(),
                request_locale=_LOCALE,
                tenant_id="1001",
                can_manage=True,
            )

    async def test_missing_returns_70201(self) -> None:
        """不存在按 70201。"""
        with pytest.raises(NoticeNotFoundError) as exc:
            await self.service().update(
                self.uid + 900_000,
                NoticeUpdateRequest(is_top=True),
                now=utc_now(),
                request_locale=_LOCALE,
                tenant_id="1001",
                can_manage=True,
            )

        assert exc.value.code == 70201

    async def test_updates_fields_and_republishes_event(self) -> None:
        """置顶 / 类型 / 时间窗更新，已发布再编辑发 `updated` 事件。"""
        row = await seed_notice(self.session, title=self.ns.code("upd"))
        await self.session.commit()
        now = utc_now()

        detail = await self.service().update(
            int(row.id),
            NoticeUpdateRequest(is_top=True, publish_at=now, expire_at=now + timedelta(days=1)),
            now=now,
            request_locale=_LOCALE,
            tenant_id="1001",
            can_manage=True,
        )

        assert detail.is_top is True
        assert detail.expire_at is not None
        assert self.outbox.last().payload["action"] == "updated"

    async def test_clear_expire_at(self) -> None:
        """显式 `expire_at=null` 清除过期时间（永不过期）。"""
        row = await seed_notice(self.session, title=self.ns.code("clear"), expire_at=utc_now() + timedelta(days=1))
        await self.session.commit()

        detail = await self.service().update(
            int(row.id),
            NoticeUpdateRequest(expire_at=None),
            now=utc_now(),
            request_locale=_LOCALE,
            tenant_id="1001",
            can_manage=True,
        )

        assert detail.expire_at is None

    async def test_replace_texts_and_publish_draft(self) -> None:
        """草稿替换文案并发布：状态转发布中并发 `published` 事件。"""
        row = await seed_notice(self.session, title=self.ns.code("dr"), status="draft")
        await self.session.commit()
        new_title = self.ns.code("dr_new")

        detail = await self.service().update(
            int(row.id),
            NoticeUpdateRequest(i18n=self.texts(new_title), publish=True),
            now=utc_now(),
            request_locale=_LOCALE,
            tenant_id="1001",
            can_manage=True,
        )

        assert detail.status == "published"
        assert detail.title == new_title
        assert self.outbox.last().payload["action"] == "published"

    async def test_draft_update_without_publish(self) -> None:
        """草稿只改字段不发事件（保持草稿）。"""
        row = await seed_notice(self.session, title=self.ns.code("donly"), status="draft")
        await self.session.commit()

        detail = await self.service().update(
            int(row.id),
            NoticeUpdateRequest(is_top=True),
            now=utc_now(),
            request_locale=_LOCALE,
            tenant_id="1001",
            can_manage=True,
        )

        assert detail.status == "draft"
        assert self.outbox.events == ConcurrentStableList()

    async def test_publishing_requires_content(self) -> None:
        """发布中编辑后正文为空即 70205。"""
        row = await seed_notice(self.session, title=self.ns.code("pc"))
        await self.session.commit()

        with pytest.raises(NoticeContentInvalidError):
            await self.service().update(
                int(row.id),
                NoticeUpdateRequest(i18n=self.texts(self.ns.code("pc"), "<p></p>")),
                now=utc_now(),
                request_locale=_LOCALE,
                tenant_id="1001",
                can_manage=True,
            )


class TestList(_NoticeCase):
    """管理 / 全员列表。"""

    async def test_rejects_unknown_status_and_type(self) -> None:
        """状态不在闭集 / 类型不在选项集均 10001。"""
        with pytest.raises(ParamError):
            await self.service().list_manage(
                page=1,
                size=20,
                now=utc_now(),
                locale=_LOCALE,
                keyword=None,
                status="archived",
                notice_type=None,
                can_manage=True,
            )

        with pytest.raises(ParamError):
            await self.service(option_sets=_OptionSets(ConcurrentStableList(["bad"]))).list_manage(
                page=1,
                size=20,
                now=utc_now(),
                locale=_LOCALE,
                keyword=None,
                status=None,
                notice_type="policy",
                can_manage=True,
            )

    async def test_read_flags_and_localized_title(self) -> None:
        """管理列表带当前用户已读标记与请求语言标题。"""
        code = self.ns.code("lm")
        row = await seed_notice(self.session, title=code)
        await seed_notice_i18n(self.session, mid=int(row.id), locale="en-US", title=f"{code} en")
        await seed_notice_read(self.session, notice_id=int(row.id), user_id=self.uid)
        await self.session.commit()

        async with self.as_user():
            response = await self.service().list_manage(
                page=1,
                size=20,
                now=utc_now(),
                locale="en-US",
                keyword=code,
                status=None,
                notice_type=None,
                can_manage=True,
            )

        assert response.total == 1
        assert response.list[0].title == f"{code} en"
        assert response.list[0].is_read is True

    async def test_non_manager_sees_visible_only(self) -> None:
        """无管理态只看发布中：草稿不进列表。"""
        code = self.ns.code("nm")
        await seed_notice(self.session, title=f"{code} 草稿", status="draft")
        await seed_notice(self.session, title=f"{code} 发布")
        await self.session.commit()

        async with self.as_user():
            response = await self.service().list_manage(
                page=1,
                size=20,
                now=utc_now(),
                locale=_LOCALE,
                keyword=code,
                status=None,
                notice_type=None,
                can_manage=False,
            )

        assert [item.title for item in response.list] == [f"{code} 发布"]

    async def test_published_list_visible_only(self) -> None:
        """全员列表只回发布中且窗口内的公告。"""
        code = self.ns.code("pl")
        await seed_notice(self.session, title=f"{code} 可见")
        await seed_notice(self.session, title=f"{code} 草稿", status="draft")
        await self.session.commit()

        async with self.as_user():
            response = await self.service().list_published(page=1, size=200, now=utc_now(), locale=_LOCALE)

        titles = [item.title for item in response.list if item.title.startswith(code)]
        assert titles == [f"{code} 可见"]


class TestDetail(_NoticeCase):
    """详情可见性与管理态多语言回显。"""

    async def test_non_manager_cannot_see_draft(self) -> None:
        """普通用户按不存在处理（70201），不泄露草稿存在性。"""
        row = await seed_notice(self.session, title=self.ns.code("hid"), status="draft")
        await self.session.commit()

        async with self.as_user():
            with pytest.raises(NoticeNotFoundError):
                await self.service().detail(int(row.id), now=utc_now(), locale=_LOCALE, can_manage=False)

    async def test_manager_sees_draft_with_full_i18n(self) -> None:
        """管理态可见草稿并回完整多语言映射与已读状态。"""
        code = self.ns.code("mg")
        row = await seed_notice(self.session, title=code, status="draft")
        await seed_notice_i18n(self.session, mid=int(row.id), locale="en-US", title=f"{code} en")
        await seed_notice_read(self.session, notice_id=int(row.id), user_id=self.uid)
        await self.session.commit()

        async with self.as_user():
            detail = await self.service().detail(int(row.id), now=utc_now(), locale=_LOCALE, can_manage=True)

        assert detail.status == "draft"
        assert detail.is_read is True
        assert detail.i18n is not None
        assert set(detail.i18n) == {"en-US"}


class TestMarkRead(_NoticeCase):
    """已读回执（幂等 / 不可见拒绝）。"""

    async def test_writes_then_reuses_receipt(self) -> None:
        """首次写回执，重复阅读回首次时间。"""
        row = await seed_notice(self.session, title=self.ns.code("rd"))
        await self.session.commit()

        async with self.as_user():
            first = await self.service().mark_read(int(row.id), now=utc_now())
            await self.session.commit()
            second = await self.service().mark_read(int(row.id), now=utc_now() + timedelta(hours=1))

        assert first.read_at == second.read_at

    async def test_rejects_invisible_and_missing(self) -> None:
        """草稿不可写回执（70202）；不存在 70201。"""
        draft = await seed_notice(self.session, title=self.ns.code("rdf"), status="draft")
        await self.session.commit()

        async with self.as_user():
            with pytest.raises(NoticeNotVisibleError) as exc:
                await self.service().mark_read(int(draft.id), now=utc_now())
            with pytest.raises(NoticeNotFoundError):
                await self.service().mark_read(int(draft.id) + 100_000, now=utc_now())

        assert exc.value.code == 70202


class TestStats(_NoticeCase):
    """已读统计（去重 / 未读夹零）。"""

    async def test_counts_and_floors_unread(self) -> None:
        """已读去重、未读按 max(应读 - 已读, 0) 夹到 0。"""
        row = await seed_notice(self.session, title=self.ns.code("st"))
        await seed_notice_read(self.session, notice_id=int(row.id), user_id=self.uid)
        await seed_notice_read(self.session, notice_id=int(row.id), user_id=self.uid + 1)
        await self.session.commit()

        stats = await self.service().read_stats(int(row.id), audience_reader=_Audience(1))  # pyright: ignore[reportArgumentType]

        assert (stats.read_count, stats.audience_count, stats.unread_count) == (2, 1, 0)

    async def test_missing_returns_70201(self) -> None:
        """不存在按 70201（不去问应读人数）。"""
        with pytest.raises(NoticeNotFoundError):
            await self.service().read_stats(self.uid + 700_000, audience_reader=_Audience())  # pyright: ignore[reportArgumentType]


class TestExpire(_NoticeCase):
    """过期下线（逐条乐观更新 + 事件 / 无进展即停）。"""

    async def test_offlines_due_notices_and_emits(self) -> None:
        """到期公告置下线并发 `offline` 事件。"""
        row = await seed_notice(
            self.session,
            title=self.ns.code("exp"),
            publish_at=utc_now() - timedelta(days=2),
            expire_at=utc_now() - timedelta(hours=1),
        )
        await self.session.commit()

        await self.service().expire(now=utc_now(), limit=200, tenant_id="1001")
        await self.session.commit()
        await self.session.refresh(row)

        # 全局扫描：只断言「自己这一条被处置」，不做精确计数（并行档会与他人用例互相抢先处置）
        assert row.status == "offline"
        assert "sys.notice.published" in self.outbox.types()

    async def test_stops_when_no_progress(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """乐观锁全部失败（无进展）即退出，不计入处理数。"""
        await seed_notice(
            self.session,
            title=self.ns.code("stall"),
            publish_at=utc_now() - timedelta(days=2),
            expire_at=utc_now() - timedelta(hours=1),
        )
        await self.session.commit()
        service = self.service()

        async def _never(row: object) -> bool:
            del row
            return False

        monkeypatch.setattr(service._repository, "mark_offline", _never)  # pyright: ignore[reportPrivateUsage]

        assert await service.expire(now=utc_now(), limit=200, tenant_id="1001") == 0

    async def test_respects_limit(self) -> None:
        """单批上限生效（limit=1 只处理一条）。"""
        for index in range(2):
            await seed_notice(
                self.session,
                title=f"{self.ns.code('lim')} {index}",
                publish_at=utc_now() - timedelta(days=2),
                expire_at=utc_now() - timedelta(hours=1),
            )
        await self.session.commit()

        processed = await self.service().expire(now=utc_now(), limit=1, tenant_id="1001")

        # 上限口径：单批至多处置 1 条（共享库中可能已被他人抢先处置，故只断言上限）
        assert 0 <= processed <= 1


class TestHelpers(_NoticeCase):
    """私有纯函数口径（可见性 / 时区归一 / 语言优先级）。"""

    def test_visibility(self) -> None:
        """发布中且在窗口内才可见（三态各一例）。"""
        now = utc_now()
        visible = SimpleNamespace(status="published", publish_at=now - timedelta(minutes=1), expire_at=None)
        draft = SimpleNamespace(status="draft", publish_at=now - timedelta(minutes=1), expire_at=None)
        future = SimpleNamespace(status="published", publish_at=now + timedelta(hours=1), expire_at=None)

        assert NoticeService._is_visible(visible, now) is True  # pyright: ignore[reportArgumentType]
        assert NoticeService._is_visible(draft, now) is False  # pyright: ignore[reportArgumentType]
        assert NoticeService._is_visible(future, now) is False  # pyright: ignore[reportArgumentType]

    def test_title_clean_rejects_over_length(self) -> None:
        """直调清洗函数：标题超 256 字符按 70205（端点侧先被契约拦下）。"""
        with pytest.raises(NoticeContentInvalidError):
            self.service()._clean_title("标" * 257)  # pyright: ignore[reportPrivateUsage]

    def test_locale_priority_dedupes(self) -> None:
        """语言优先级去重（请求语言与默认语言相同时只留一个）。"""
        from bms_core.i18n.base import get_default_locale

        priority = NoticeService._locale_priority(get_default_locale())

        assert len(priority) == 1
        assert NoticeService._to_utc_naive(datetime(2026, 1, 1)) == datetime(2026, 1, 1)


class TestCoverageEdges(_NoticeCase):
    """覆盖率补点：状态字段更新 / 冲突回执 / 边界入参与私有防线。"""

    async def test_update_type_and_priority(self) -> None:
        """编辑类型与优先级（选项集校验后落库）。"""
        row = await seed_notice(self.session, title=self.ns.code("tp"))
        await self.session.commit()

        detail = await self.service().update(
            int(row.id),
            NoticeUpdateRequest(type="policy", priority="high"),
            now=utc_now(),
            request_locale=_LOCALE,
            tenant_id="1001",
            can_manage=True,
        )
        await self.session.refresh(row)

        assert (detail.type, detail.priority) == ("policy", "high")
        assert (row.type, row.priority) == ("policy", "high")

    async def test_expire_after_publish_but_before_now(self) -> None:
        """发布时间在过去、过期时间也过去但晚于发布：按「发布中已过期」拒绝（70203）。"""
        now = utc_now()

        with pytest.raises(NoticeTimeInvalidError):
            await self.create(
                self.ns.code("late"),
                publish_at=now - timedelta(days=2),
                expire_at=now - timedelta(days=1),
            )

    async def test_empty_list_returns_empty_page(self) -> None:
        """关键字零命中时不报错（本地化装载直接短路）。"""
        response = await self.service().list_manage(
            page=1,
            size=20,
            now=utc_now(),
            locale=_LOCALE,
            keyword=f"{self.ns.code('none')}-absent",
            status=None,
            notice_type=None,
            can_manage=True,
        )

        assert response.total == 0

    async def test_integrity_conflict_reuses_existing_receipt(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """并发下唯一约束冲突：保存点回滚后回既有回执（重复阅读不变成失败）。"""
        row = await seed_notice(self.session, title=self.ns.code("race"))
        await self.session.commit()
        service = self.service()
        existing = SimpleNamespace(read_at=utc_now())
        calls: ConcurrentStableList[int] = ConcurrentStableList()

        async def _get_receipt(notice_id: int, user_id: int) -> object:
            del notice_id, user_id
            calls.append(1)
            return None if len(calls) == 1 else existing

        async def _conflict(notice_id: int, user_id: int, *, read_at: object) -> None:
            del notice_id, user_id, read_at
            raise IntegrityError("uq_sys_notice_read_notice_user_deleted_at", None, Exception("duplicate"))

        monkeypatch.setattr(service._repository, "get_receipt", _get_receipt)  # pyright: ignore[reportPrivateUsage]
        monkeypatch.setattr(service._repository, "add_receipt", _conflict)  # pyright: ignore[reportPrivateUsage]

        receipt = await service.mark_read(int(row.id), now=utc_now())

        assert receipt.read_at == existing.read_at
        assert len(calls) == 2

    async def test_zero_limit_returns_immediately(self) -> None:
        """单批上限为 0 时直接返回 0（不进扫描）。"""
        assert await self.service().expire(now=utc_now(), limit=0, tenant_id="1001") == 0

    def test_normalize_skips_blank_locale_buckets(self) -> None:
        """整条语言文案为空时跳过；全部跳过即按「文案不得为空」拒绝。"""
        blank = NoticeTextInput.model_construct(title="", content="")

        with pytest.raises(ParamError):
            self.service()._normalize_i18n(  # pyright: ignore[reportPrivateUsage]
                ConcurrentStableDict({_LOCALE: blank}), required_locale=_LOCALE
            )

    def test_derive_main_handles_absent_buckets(self) -> None:
        """缺语言的桶被跳过；全部无标题即 70205。"""
        service = self.service()
        absent: ConcurrentStableDict[str, ConcurrentStableDict[str, str]] = ConcurrentStableDict(
            {"ja-JP": ConcurrentStableDict({"title": "", "content": ""})}
        )

        with pytest.raises(NoticeContentInvalidError):
            service._derive_main(absent, required_locale=_LOCALE)  # pyright: ignore[reportPrivateUsage]

    def test_current_user_required(self) -> None:
        """无登录上下文按 10001（读详情 / 列表的前置）。"""
        token = set_current_user_id(None)
        try:
            with pytest.raises(ParamError):
                self.service()._current_user_id()  # pyright: ignore[reportPrivateUsage]
        finally:
            reset_current_user_id(token)
            set_current_user_id(self.uid)

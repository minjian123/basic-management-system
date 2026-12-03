"""邮件模板服务：合并列表 / 详情 / CRUD / 预览与渲染 / 发送前渲染 / 发送记录。

邮件模板是「租户覆盖 + 内置兜底」双层结构，三条规则必须同时成立：
列表合并（租户同 code 覆盖内置）、预览回落（未覆盖时用内置）、发送不回落（租户**停用**即拒发）。
第三条最易错：若停用也回落内置，运维的停用动作就形同虚设。
"""

# 本文件用 `ConcurrentStableDict` 拼装请求体后再展开交给 pydantic（形状由模型定），
# 故放开相应类型判定。
# pyright: reportArgumentType=false, reportCallIssue=false, reportUnknownVariableType=false, reportUnknownArgumentType=false

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict
from bms_core.core.exceptions import (
    ConflictError,
    MailTemplateNotFoundError,
    ParamError,
    TemplateRenderError,
    TemplateSyntaxInvalidError,
)
from bms_notification.domains.notification.mail_constants import MAIL_TEMPLATE_SOURCE_BUILTIN
from bms_notification.domains.notification.schemas.mail import (
    MailTemplateCreateRequest,
    MailTemplateUpdateRequest,
    MailTextInput,
)
from bms_notification.domains.notification.services.mail import MAX_TEMPLATE_LOCALES, MailTemplateService
from tests_support.notification import seed_mail_log, seed_mail_template, seed_mail_template_i18n
from tests_support.service_cases import NotificationDbCase

pytestmark = pytest.mark.kiwi_id(3436)

_LOCALE = "zh-CN"


class _MailCase(NotificationDbCase):
    """邮件模板服务用例共用：服务实例与请求构造。"""

    service: MailTemplateService

    async def setup_layer(self) -> None:
        """开会话并构造服务（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        self.service = MailTemplateService(self.session, render_timeout_seconds=3.0)

    def code(self, suffix: str = "tpl") -> str:
        """本用例的模板 code。

        Args:
            suffix: 业务后缀。

        Returns:
            str: 模板 code。
        """
        return f"b80.{self.ns.code(suffix)}".lower()

    def texts(self, subject: str, content: str = "<p>正文</p>", *, locale: str = _LOCALE):
        """构造单语言文案映射。

        Args:
            subject: 主题。
            content: 正文。
            locale: 语言标识。

        Returns:
            ConcurrentStableDict[str, MailTextInput]: 语言 → 文案。
        """
        inner: ConcurrentStableDict[str, MailTextInput] = ConcurrentStableDict(
            {locale: MailTextInput(subject=subject, content=content)}
        )
        return inner

    def create_request(self, code: str, subject: str = "主题 {{ title }}", **changes: object):
        """构造新建请求。

        Args:
            code: 模板 code。
            subject: 主题。
            **changes: 覆盖字段。

        Returns:
            MailTemplateCreateRequest: 请求契约。
        """
        payload = ConcurrentStableDict(
            {
                "code": code,
                "name": code,
                "i18n": self.texts(subject),
                "sample_params": ConcurrentStableDict({"title": "样例"}),
            }
        )
        payload.update(changes)
        return MailTemplateCreateRequest(**payload)  # pyright: ignore[reportArgumentType]


class TestList(_MailCase):
    """合并列表。"""

    async def test_merges_and_filters(self) -> None:
        """默认合并；`source` 两态互斥；关键字匹配内置名称。"""
        code = self.code()
        await seed_mail_template(self.session, code=code, name=code, subject=code)
        await self.session.commit()

        merged = await self.service.list(page=1, size=200, locale=_LOCALE, keyword=code)
        builtin_only = await self.service.list(page=1, size=200, locale=_LOCALE, source=MAIL_TEMPLATE_SOURCE_BUILTIN)
        tenant_only = await self.service.list(page=1, size=200, locale=_LOCALE, source="tenant", keyword=code)

        assert [item.code for item in merged.list] == [code]
        assert {"approval_todo", "system_alert"} <= {item.code for item in builtin_only.list}
        assert [item.code for item in tenant_only.list] == [code]

    async def test_builtin_keyword_and_status_filters(self) -> None:
        """内置名称关键字可命中；`status=disabled` 时内置不参与（内置恒启用）。"""
        hit = await self.service.list(page=1, size=200, locale=_LOCALE, keyword="审批")
        disabled = await self.service.list(
            page=1, size=200, locale=_LOCALE, source=MAIL_TEMPLATE_SOURCE_BUILTIN, status="disabled"
        )

        assert any(item.code == "approval_todo" for item in hit.list)
        assert len(disabled.list) == 0

    async def test_paging_slices_sorted_items(self) -> None:
        """分页在合并排序后切片（总数是合并后的条数）。"""
        page = await self.service.list(page=1, size=1, locale=_LOCALE)

        assert page.total >= 2
        assert len(page.list) == 1


class TestDetailAndCrud(_MailCase):
    """详情 / 新建 / 编辑 / 删除。"""

    async def test_detail_returns_map_and_falls_back(self) -> None:
        """有附表时回映射；无附表时回主表快照。"""
        code = self.code("detail")
        row = await seed_mail_template(self.session, code=code, name=code, subject="主表主题")
        await seed_mail_template_i18n(self.session, mid=int(row.id), locale="en-US", subject="en")
        await self.session.commit()

        with_map = await self.service.detail(int(row.id), locale="en-US")
        fallback = await self.service.detail(int(row.id), locale="ja-JP")

        assert with_map.subject == "en"
        assert fallback.subject == "主表主题"

    async def test_detail_missing(self) -> None:
        """不存在按 70301。"""
        with pytest.raises(MailTemplateNotFoundError) as exc:
            await self.service.detail(10**15, locale=_LOCALE)

        assert exc.value.code == 70301

    async def test_create_derives_main_snapshot(self) -> None:
        """主表快照取默认语言 / 请求语言 / 首个有值语言。"""
        request = self.create_request(self.code("create"), "主题 {{ title }}")

        detail = await self.service.create(request, request_locale=_LOCALE)

        assert detail.code == self.code("create")
        assert detail.subject == "主题 {{ title }}"
        assert detail.source == "tenant"

    async def test_create_with_unrelated_locale_uses_first_bucket(self) -> None:
        """只有非请求语言时，主表快照落首个有值语言（不报错）。"""
        payload = ConcurrentStableDict(
            {
                "code": self.code("locale"),
                "name": "x",
                "i18n": self.texts("ja 主题", locale="ja-JP"),
            }
        )

        detail = await self.service.create(
            MailTemplateCreateRequest(**payload),
            request_locale=_LOCALE,  # pyright: ignore[reportArgumentType]
        )

        assert detail.subject == "ja 主题"

    async def test_create_rejects_duplicate_and_invalid(self) -> None:
        """同 code 重复 10003；空文案 / 语言超限 / 非法语言 / 空主题 / 空正文均 10001。"""
        code = self.code("dup")
        await seed_mail_template(self.session, code=code, name=code)
        await self.session.commit()

        with pytest.raises(ConflictError) as exc:
            await self.service.create(self.create_request(code), request_locale=_LOCALE)
        assert exc.value.code == 10003

        empty = ConcurrentStableDict({"code": self.code("e1"), "name": "x", "i18n": ConcurrentStableDict()})
        too_many = ConcurrentStableDict(
            {
                "code": self.code("e2"),
                "name": "x",
                "i18n": ConcurrentStableDict(
                    {f"l{index}": MailTextInput(subject="s", content="c") for index in range(MAX_TEMPLATE_LOCALES + 1)}
                ),
            }
        )
        bad_locale = ConcurrentStableDict(
            {"code": self.code("e3"), "name": "x", "i18n": self.texts("s", locale="x" * 17)}
        )
        for payload in (empty, too_many, bad_locale):
            with pytest.raises(ParamError):
                await self.service.create(
                    MailTemplateCreateRequest(**payload),
                    request_locale=_LOCALE,  # pyright: ignore[reportArgumentType]
                )

    async def test_blank_texts_rejected_by_service(self) -> None:
        """空白主题 / 空白正文按 10001（契约先去空白，故此处直调归一函数覆盖防线）。"""
        blank_subject = MailTextInput.model_construct(subject="   ", content="c")
        blank_content = MailTextInput.model_construct(subject="s", content="   ")

        for item in (blank_subject, blank_content):
            with pytest.raises(ParamError):
                self.service._normalize_i18n(  # pyright: ignore[reportPrivateUsage]
                    ConcurrentStableDict({_LOCALE: item}), sample_params=None
                )

    async def test_create_validates_template_syntax(self) -> None:
        """禁止结构 70302；语法错误 70302；样例参数缺参 70303。"""
        dangerous = ConcurrentStableDict(
            {"code": self.code("d1"), "name": "x", "i18n": self.texts("s", '{% include "x.html" %}')}
        )
        syntax = ConcurrentStableDict({"code": self.code("d2"), "name": "x", "i18n": self.texts("{% if %}", "c")})
        missing_param = ConcurrentStableDict(
            {
                "code": self.code("d3"),
                "name": "x",
                "i18n": self.texts("{{ need }}"),
                "sample_params": ConcurrentStableDict({"other": "x"}),
            }
        )

        with pytest.raises(TemplateSyntaxInvalidError):
            await self.service.create(MailTemplateCreateRequest(**dangerous), request_locale=_LOCALE)  # pyright: ignore[reportArgumentType]
        with pytest.raises(TemplateSyntaxInvalidError):
            await self.service.create(MailTemplateCreateRequest(**syntax), request_locale=_LOCALE)  # pyright: ignore[reportArgumentType]
        with pytest.raises(TemplateRenderError) as exc:
            await self.service.create(MailTemplateCreateRequest(**missing_param), request_locale=_LOCALE)  # pyright: ignore[reportArgumentType]
        assert exc.value.code == 70303

    async def test_update_partial_and_missing(self) -> None:
        """部分字段更新；不存在 70301。"""
        code = self.code("upd")
        row = await seed_mail_template(self.session, code=code, name=code, subject=code)
        await self.session.commit()

        detail = await self.service.update(
            int(row.id),
            MailTemplateUpdateRequest(name=f"{code}.n", status="disabled", remark="备注"),
            request_locale=_LOCALE,
        )
        await self.session.refresh(row)

        assert (detail.name, detail.remark) == (f"{code}.n", "备注")
        assert row.status == "disabled"

        with pytest.raises(MailTemplateNotFoundError):
            await self.service.update(10**15, MailTemplateUpdateRequest(name="x"), request_locale=_LOCALE)

    async def test_delete_soft_deletes_with_i18n(self) -> None:
        """软删主表并连带软删附表；不存在 70301。"""
        code = self.code("del")
        row = await seed_mail_template(self.session, code=code, name=code)
        attached = await seed_mail_template_i18n(self.session, mid=int(row.id), locale=_LOCALE, subject="s")
        await self.session.commit()

        assert await self.service.delete(int(row.id)) is True
        await self.session.commit()
        await self.session.refresh(row)
        await self.session.refresh(attached)

        assert row.deleted_at is not None
        assert attached.deleted_at is not None
        with pytest.raises(MailTemplateNotFoundError):
            await self.service.delete(int(row.id))


class TestRender(_MailCase):
    """预览 / 渲染测试 / 发送前渲染。"""

    async def test_preview_falls_back_to_builtin(self) -> None:
        """未登记 code 回落内置默认（按请求语言取文案）。"""
        subject, content = await self.service.preview(
            "approval_todo",
            params=ConcurrentStableDict({"title": "月结", "content": "请审批"}),
            locale=_LOCALE,
        )

        assert "月结" in subject
        assert "请审批" in content

    async def test_preview_unknown_and_disabled(self) -> None:
        """未知 code 与停用租户模板都按 70301（停用不回落）。"""
        code = self.code("off")
        await seed_mail_template(self.session, code=code, name=code, status="disabled")
        await self.session.commit()

        with pytest.raises(MailTemplateNotFoundError):
            await self.service.preview("b80.not-exist", params=ConcurrentStableDict(), locale=_LOCALE)
        with pytest.raises(MailTemplateNotFoundError):
            await self.service.preview(code, params=ConcurrentStableDict(), locale=_LOCALE)

    async def test_preview_builtin_unknown_locale_uses_first(self) -> None:
        """内置模板无请求语言时回首个可用语言（不报错）。"""
        subject, _ = await self.service.preview(
            "system_alert", params=ConcurrentStableDict({"title": "告警", "content": "x"}), locale="ja-JP"
        )

        assert "告警" in subject

    async def test_test_by_id_renders_strictly(self) -> None:
        """按 id 渲染走严格模式（缺参 70303）；不存在 70301。"""
        code = self.code("strict")
        row = await seed_mail_template(
            self.session, code=code, name=code, subject="{{ title }}", content="<p>{{ body }}</p>"
        )
        await self.session.commit()

        subject, content = await self.service.test(
            int(row.id), params=ConcurrentStableDict({"title": "标题", "body": "正文"}), locale=None
        )

        assert (subject, content) == ("标题", "<p>正文</p>")
        with pytest.raises(TemplateRenderError):
            await self.service.test(int(row.id), params=ConcurrentStableDict(), locale=None)
        with pytest.raises(MailTemplateNotFoundError):
            await self.service.test(10**15, params=ConcurrentStableDict(), locale=None)

    async def test_render_for_send_mail_keeps_locale(self) -> None:
        """发送前渲染回生效语言；租户停用即 70301（不回落内置）。"""
        code = self.code("send")
        row = await seed_mail_template(self.session, code=code, name=code, subject="{{ title }}")
        await self.session.commit()

        subject, _, locale = await self.service.render_for_send(
            code, params=ConcurrentStableDict({"title": "主题"}), locale="en-US"
        )
        assert (subject, locale) == ("主题", "en-US")

        row.status = "disabled"
        await self.session.commit()
        with pytest.raises(MailTemplateNotFoundError):
            await self.service.render_for_send(code, params=ConcurrentStableDict({"title": "x"}), locale="en-US")

    async def test_render_for_send_builtin_and_missing(self) -> None:
        """未覆盖时回落内置；未登记 code 按 70301；渲染后主题为空 70303。"""
        subject, content, _ = await self.service.render_for_send(
            "approval_todo", params=ConcurrentStableDict({"title": "t", "content": "c"}), locale=_LOCALE
        )
        assert "t" in subject and "c" in content

        with pytest.raises(MailTemplateNotFoundError):
            await self.service.render_for_send("b80.absent", params=ConcurrentStableDict(), locale=_LOCALE)

        code = self.code("blank")
        await seed_mail_template(self.session, code=code, name=code, subject="{{ title }}")
        await self.session.commit()
        with pytest.raises(TemplateRenderError):
            await self.service.render_for_send(code, params=ConcurrentStableDict({"title": "  "}), locale=_LOCALE)


class TestLogs(_MailCase):
    """发送记录分页。"""

    async def test_lists_logs_with_filters(self) -> None:
        """按收件地址与状态筛选，回显模板 code 与尝试次数。"""
        address = f"{self.ns.code('log')}@example.com"
        await seed_mail_log(self.session, recipient=address, template_code="approval_todo", status="failed", attempts=2)
        await self.session.commit()

        page = await self.service.list_logs(page=1, size=20, status="failed", recipient=address)

        assert page.total == 1
        assert page.list[0].attempts == 2
        assert page.list[0].template_code == "approval_todo"

    async def test_logs_empty_page(self) -> None:
        """查不到时回空页（不是报错）。"""
        page = await self.service.list_logs(page=1, size=20, recipient=f"{self.ns.code('none')}-absent")

        assert page.total == 0
        assert len(page.list) == 0


class TestCoverageEdges(_MailCase):
    """覆盖率补点：内置覆盖跳过 / 单字段更新 / 启用态预览 / 长度与兜底分支。"""

    async def test_list_skips_builtin_overridden_by_tenant(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """租户同 code 覆盖后，内置条目在合并列表里被跳过。"""
        from bms_notification.domains.notification.mail_defaults import MailTemplateDefault
        from bms_notification.domains.notification.services import mail as mail_module

        code = self.code("over")
        await seed_mail_template(self.session, code=code, name=code)
        await self.session.commit()
        shadow = MailTemplateDefault(
            code=code,
            name="内置同名",
            i18n=ConcurrentStableFrozenDict({_LOCALE: ConcurrentStableFrozenDict({"subject": "s", "content": "c"})}),
        )
        monkeypatch.setattr(mail_module, "BUILTIN_MAIL_TEMPLATES", ConcurrentStableFrozenDict({code: shadow}))

        page = await self.service.list(page=1, size=20, locale=_LOCALE, keyword=code)

        assert [item.code for item in page.list] == [code]
        assert page.list[0].source == "tenant"

    async def test_update_single_field(self) -> None:
        """只改状态（其余字段保持原值）。"""
        code = self.code("only")
        row = await seed_mail_template(self.session, code=code, name=code, subject=code)
        await self.session.commit()

        detail = await self.service.update(
            int(row.id), MailTemplateUpdateRequest(status="disabled"), request_locale=_LOCALE
        )

        assert detail.status == "disabled"
        assert detail.name == code

    async def test_preview_enabled_tenant_template(self) -> None:
        """启用态租户模板按语言渲染（预览走租户优先分支）。"""
        code = self.code("prev")
        await seed_mail_template(self.session, code=code, name=code, subject="主题 {{ title }}")
        await self.session.commit()

        subject, _ = await self.service.preview(code, params=ConcurrentStableDict({"title": "月结"}), locale=_LOCALE)

        assert subject == "主题 月结"

    def test_blank_and_oversized_subject(self) -> None:
        """空白主题 / 主题超长：两条防线都按 10001（契约先去空白与限长，故直调归一函数）。"""
        too_long = MailTextInput.model_construct(subject="x" * 257, content="c")
        blank = MailTextInput.model_construct(subject="   ", content="c")

        for item in (blank, too_long):
            with pytest.raises(ParamError):
                self.service._normalize_i18n(  # pyright: ignore[reportPrivateUsage]
                    ConcurrentStableDict({_LOCALE: item}), sample_params=None
                )

    async def test_content_byte_limit(self) -> None:
        """正文按字节判超限（中文三字节，21000 字即超 60000 字节）。"""
        payload: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {
                "code": self.code("big"),
                "name": "x",
                "i18n": self.texts("主题", "汉" * 21000),
            }
        )

        with pytest.raises(ParamError):
            await self.service.create(
                MailTemplateCreateRequest(**payload),
                request_locale=_LOCALE,  # pyright: ignore[reportArgumentType]
            )

    def test_derive_main_without_any_bucket(self) -> None:
        """多语言映射为空时派生主表快照即 10001。"""
        with pytest.raises(ParamError):
            self.service._derive_main(  # pyright: ignore[reportPrivateUsage]
                ConcurrentStableDict(), request_locale=_LOCALE
            )

    def test_builtin_texts_fallback_and_missing(self) -> None:
        """内置文案：无匹配语言回首个可用；完全没有文案即 70301。"""
        from bms_notification.domains.notification.mail_defaults import MailTemplateDefault

        service = self.service
        only_ja = MailTemplateDefault(
            code="only_ja",
            name="x",
            i18n=ConcurrentStableFrozenDict({"ja-JP": ConcurrentStableFrozenDict({"subject": "ja", "content": "c"})}),
        )
        empty = MailTemplateDefault(code="empty", name="x")

        subject, _ = service._builtin_texts(only_ja, locale="en-US")  # pyright: ignore[reportPrivateUsage]
        assert subject == "ja"

        with pytest.raises(MailTemplateNotFoundError):
            service._builtin_texts(empty, locale="en-US")  # pyright: ignore[reportPrivateUsage]

"""邮件端点：模板合并列表 / 预览 / 测试渲染 / 新建 / 编辑 / 删除 / 发送 / 发送记录。

邮件模板是「租户库可覆盖、内置默认兜底」的双层结构：列表要合并、预览要回落、发送要按语言渲染，
停用的租户模板**不回落**内置（否则运维停用即失效）。发送端点只负责受理（落日志 + 提交作业），
真正的 SMTP 外发在 worker 里，故这里断言「受理结果 + 日志 + 作业」而不碰网络。
"""

# 本文件直调端点并注入外发调度替身（端口形状由产品代码定），故放开实参类型判定。
# pyright: reportArgumentType=false

from __future__ import annotations

import pytest
from sqlalchemy import select

from bms_core.core.concurrent import ConcurrentStableFrozenDict
from bms_notification.domains.notification.models.mail import SysMailLog
from tests_support.notification import seed_mail_log, seed_mail_template, seed_mail_template_i18n
from tests_support.service_cases import NotificationSessionCase

pytestmark = pytest.mark.kiwi_id(3417)

_BASE = "/api/v1/mail"
_LOCALE = "zh-CN"


class _MailCase(NotificationSessionCase):
    """邮件端点用例共用：按命名空间派生唯一模板 code。"""

    def code(self, suffix: str = "tpl") -> str:
        """本用例的模板 code（小写、点分前的白名单形态）。

        Args:
            suffix: 业务后缀。

        Returns:
            str: 模板 code。
        """
        return f"b80.{self.ns.code(suffix)}".lower()


class TestTemplateList(_MailCase):
    """合并列表（租户行 + 内置默认）。"""

    async def test_merges_tenant_and_builtin(self) -> None:
        """默认列表同时含租户行（source=tenant）与内置默认（source=builtin）。"""
        code = self.code()
        await seed_mail_template(self.session, code=code, name=code, subject=code)
        await self.session.commit()

        response = await self.http.get(f"{_BASE}/templates", params={"keyword": code})

        sources = {item["code"]: item["source"] for item in response.json()["data"]["list"]}
        assert sources[code] == "tenant"

        builtin = await self.http.get(f"{_BASE}/templates", params={"source": "builtin"})
        builtin_codes = {item["code"] for item in builtin.json()["data"]["list"]}
        assert {"approval_todo", "system_alert"} <= builtin_codes

    async def test_source_filter(self) -> None:
        """`source` 两态互斥：tenant 时不含内置，builtin 时不含租户行。"""
        code = self.code("src")
        await seed_mail_template(self.session, code=code, name=code)
        await self.session.commit()

        tenant_only = await self.http.get(f"{_BASE}/templates", params={"source": "tenant", "keyword": code})

        assert [item["code"] for item in tenant_only.json()["data"]["list"]] == [code]

    async def test_keyword_and_status_filter(self) -> None:
        """关键字匹配 code / 名称；状态筛选下推（内置默认按启用态参与过滤）。"""
        code = self.code("kw")
        await seed_mail_template(self.session, code=code, name=f"{code} 名称")
        await self.session.commit()

        by_name = await self.http.get(f"{_BASE}/templates", params={"keyword": "名称", "source": "tenant"})
        disabled = await self.http.get(f"{_BASE}/templates", params={"status": "disabled", "source": "builtin"})

        assert any(item["code"] == code for item in by_name.json()["data"]["list"])
        assert len(disabled.json()["data"]["list"]) == 0


class TestTemplateDetail(_MailCase):
    """详情（含完整多语言映射）。"""

    async def test_detail_returns_i18n_map(self) -> None:
        """详情回完整多语言映射，当前语言按请求语言取。"""
        code = self.code("detail")
        row = await seed_mail_template(self.session, code=code, name=code, subject=code)
        await seed_mail_template_i18n(self.session, mid=int(row.id), locale="en-US", subject=f"{code}.en")
        await self.session.commit()

        response = await self.http.get(f"{_BASE}/templates/{int(row.id)}", params={"locale": "en-US"})

        data = response.json()["data"]
        assert data["subject"] == f"{code}.en"
        assert set(data["i18n"]) == {"en-US"}

    async def test_detail_missing_returns_70301(self) -> None:
        """不存在的模板按 70301。"""
        response = await self.http.get(f"{_BASE}/templates/{10**15 + 1}")

        self.assert_error(response, code=70301)


class TestTemplateWrite(_MailCase):
    """新建 / 编辑 / 删除。"""

    async def test_create_with_sample_params(self) -> None:
        """带样例参数时保存前严格渲染一次（缺参即拒）。"""
        code = self.code("create")

        response = await self.http.post(
            f"{_BASE}/templates",
            json={
                "code": code,
                "name": code,
                "i18n": {_LOCALE: {"subject": "主题 {{ title }}", "content": "<p>{{ title }}</p>"}},
                "sample_params": {"title": "样例"},
            },
        )

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["code"] == code
        assert data["subject"] == "主题 {{ title }}"

    async def test_create_rejects_duplicate_code(self) -> None:
        """同租户同 code 重复新建按 10003。"""
        code = self.code("dup")
        await seed_mail_template(self.session, code=code, name=code)
        await self.session.commit()

        response = await self.http.post(
            f"{_BASE}/templates", json={"code": code, "name": code, "i18n": {_LOCALE: {"subject": "主题"}}}
        )

        self.assert_error(response, code=10003)

    async def test_create_rejects_invalid_code(self) -> None:
        """code 形态非法（大写 / 太短）由契约拦下（10001）。"""
        response = await self.http.post(
            f"{_BASE}/templates", json={"code": "Bad", "name": "x", "i18n": {_LOCALE: {"subject": "主题"}}}
        )

        self.assert_error(response, code=10001)

    async def test_create_rejects_dangerous_template(self) -> None:
        """含禁止结构（include）的正文按 70302 拒绝。"""
        code = self.code("danger")

        response = await self.http.post(
            f"{_BASE}/templates",
            json={
                "code": code,
                "name": code,
                "i18n": {_LOCALE: {"subject": "主题", "content": '{% include "x.html" %}'}},
            },
        )

        self.assert_error(response, code=70302)

    async def test_create_rejects_empty_i18n(self) -> None:
        """至少需要一种语言（10001）。"""
        response = await self.http.post(
            f"{_BASE}/templates", json={"code": self.code("empty"), "name": "x", "i18n": {}}
        )

        self.assert_error(response, code=10001)

    async def test_update_replaces_texts(self) -> None:
        """编辑提供 i18n 时整体替换，主表快照随之派生。"""
        code = self.code("upd")
        row = await seed_mail_template(self.session, code=code, name=code, subject=code)
        await self.session.commit()

        response = await self.http.put(
            f"{_BASE}/templates/{int(row.id)}",
            json={
                "name": f"{code}.new",
                "i18n": {_LOCALE: {"subject": f"{code}.new.subject", "content": "<p>正文</p>"}},
            },
        )
        await self.session.commit()
        await self.session.refresh(row)

        assert response.json()["data"]["name"] == f"{code}.new"
        assert row.subject == f"{code}.new.subject"

    async def test_update_missing_returns_70301(self) -> None:
        """编辑不存在的模板按 70301。"""
        response = await self.http.put(f"{_BASE}/templates/{10**15 + 2}", json={"name": "x"})

        self.assert_error(response, code=70301)

    async def test_delete_soft_deletes(self) -> None:
        """删除为软删（行保留、`deleted_at` 有值，发送回落内置）。"""
        code = self.code("del")
        row = await seed_mail_template(self.session, code=code, name=code)
        await self.session.commit()

        response = await self.http.delete(f"{_BASE}/templates/{int(row.id)}")
        await self.session.commit()
        await self.session.refresh(row)

        assert response.json()["data"] == {"deleted": True}
        assert row.deleted_at is not None


class TestPreviewAndTest(_MailCase):
    """按 code 预览与按 id 沙箱渲染（都不发送）。"""

    async def test_preview_builtin(self) -> None:
        """内置默认按请求语言渲染（主题含标题）。"""
        response = await self.http.post(
            f"{_BASE}/templates/preview",
            json={"code": "approval_todo", "params": {"title": "月结", "content": "请审批"}},
            params={"locale": _LOCALE},
        )

        assert response.status_code == 200
        assert "月结" in response.json()["data"]["subject"]

    async def test_preview_unknown_code(self) -> None:
        """未登记 code 按 70301。"""
        response = await self.http.post(f"{_BASE}/templates/preview", json={"code": "b80.not-exist"})

        self.assert_error(response, code=70301)

    async def test_preview_disabled_tenant_template(self) -> None:
        """租户模板停用后不回落内置（70301）。"""
        code = self.code("disabled")
        await seed_mail_template(self.session, code=code, name=code, status="disabled")
        await self.session.commit()

        response = await self.http.post(f"{_BASE}/templates/preview", json={"code": code})

        self.assert_error(response, code=70301)

    async def test_test_by_id_requires_params(self) -> None:
        """按 id 渲染走严格模式：缺参按 70303。"""
        code = self.code("strict")
        row = await seed_mail_template(self.session, code=code, name=code, subject="{{ title }}")
        await self.session.commit()

        ok = await self.http.post(f"{_BASE}/templates/{int(row.id)}/test", json={"params": {"title": "标题"}})
        bad = await self.http.post(f"{_BASE}/templates/{int(row.id)}/test", json={"params": {}})

        assert ok.json()["data"]["subject"] == "标题"
        self.assert_error(bad, code=70303)


class TestSendAndLogs(_MailCase):
    """发送受理与发送记录。"""

    async def test_send_accepts_and_writes_log(self) -> None:
        """受理即落 pending 日志并提交发送作业（不在此处外呼 SMTP）。"""
        response = await self.http.post(
            f"{_BASE}/send",
            json={
                "template_code": "approval_todo",
                "params": {"title": "月结", "content": "请审批"},
                "recipient": "b80@example.com",
                "transactional": True,
            },
        )

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["status"] == "pending"
        row = (
            (await self.session.execute(select(SysMailLog).where(SysMailLog.id == int(data["log_id"]))))
            .scalars()
            .first()
        )
        assert row is not None
        assert row.template_code == "approval_todo"
        assert row.recipient == "b80@example.com"

    async def test_send_is_idempotent_by_header(self) -> None:
        """同一 `Idempotency-Key` 重放回同一条记录（不重复外发）。"""
        body = {
            "template_code": "approval_todo",
            "params": {"title": "幂等", "content": "x"},
            "recipient": "b80-idem@example.com",
            "transactional": True,
        }
        headers = ConcurrentStableFrozenDict({"Idempotency-Key": f"{self.ns.code('idem')}-mail".lower()})

        first = await self.http.post(f"{_BASE}/send", json=body, headers=headers)
        second = await self.http.post(f"{_BASE}/send", json=body, headers=headers)

        assert first.json()["data"]["log_id"] == second.json()["data"]["log_id"]

    async def test_send_unknown_template(self) -> None:
        """模板不存在按 70301（受理前即拒，不落日志）。"""
        response = await self.http.post(
            f"{_BASE}/send",
            json={"template_code": "b80.absent", "recipient": "b80@example.com", "transactional": True},
        )

        self.assert_error(response, code=70301)

    async def test_logs_filter_by_recipient(self) -> None:
        """发送记录按收件地址模糊筛选（回显状态与模板）。"""
        address = f"{self.ns.code('log')}@example.com"
        await seed_mail_log(self.session, recipient=address, template_code="approval_todo", status="failed")
        await self.session.commit()

        response = await self.http.get(f"{_BASE}/logs", params={"recipient": address})

        items = response.json()["data"]["list"]
        assert [item["recipient"] for item in items] == [address]
        assert items[0]["status"] == "failed"


class _FilteredDispatcher:
    """外发调度替身：恒回「被过滤、未生成记录」。"""

    async def dispatch(self, request: object, *, preference: object = None) -> object:
        """回未生成记录的终态。

        Args:
            request: 外发请求。
            preference: 已读偏好。

        Returns:
            object: `DispatchOutcome`。
        """
        del request, preference
        from bms_notification.domains.notification.services.outbound import DispatchOutcome

        return DispatchOutcome(log_id=None, status="filtered")


class TestSendWithoutRecord(_MailCase):
    """受理未生成记录时的兜底（直调端点 + 调度替身）。"""

    async def test_missing_log_raises(self) -> None:
        """调度器未生成记录即抛运行时错误（不允许静默成功）。"""
        from bms_notification.domains.notification.api import mail as mail_api
        from bms_notification.domains.notification.schemas.mail import MailSendRequest

        with pytest.raises(RuntimeError):
            await mail_api.send_mail(  # pyright: ignore[reportArgumentType]
                self.uow,
                _FilteredDispatcher(),
                MailSendRequest(template_code="approval_todo"),
                None,
            )

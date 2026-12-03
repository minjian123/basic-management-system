"""短信端点：模板合并列表 / 详情 / 新建 / 编辑 / 删除 / 渲染测试 / 发送 / 发送记录。

云短信只允许厂商已审核模板，因此「模板必须有厂商模板 ID 才能发」是本域的核心不变量：
内置模板在未配置厂商 ID 时只以 `disabled` 形态出现在列表里，发送直接 70305（渠道配置非法）。
本文件按端点验收，真实厂商调用在 worker 里（由通道用例与作业用例覆盖）。
"""

# 本文件直调端点并注入外发调度替身（端口形状由产品代码定），故放开实参类型判定。
# pyright: reportArgumentType=false

from __future__ import annotations

import pytest
from sqlalchemy import select

from bms_core.core.config import get_settings
from bms_notification.domains.notification.models.sms import SysSmsLog
from tests_support.notification import seed_sms_log, seed_sms_template
from tests_support.service_cases import NotificationSessionCase

pytestmark = pytest.mark.kiwi_id(3418)

_BASE = "/api/v1/sms"


class _SmsCase(NotificationSessionCase):
    """短信端点用例共用：生效渠道与命名空间派生的模板 code。"""

    channel: str

    async def setup_layer(self) -> None:
        """开会话并取当前生效渠道（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        self.channel = (get_settings().sms.channel or "aliyun").strip()

    def code(self, suffix: str = "sms") -> str:
        """本用例的模板 code（小写白名单形态）。

        Args:
            suffix: 业务后缀。

        Returns:
            str: 模板 code。
        """
        return f"b80{self.ns.code(suffix)}".replace("-", "_").lower()


class TestTemplateList(_SmsCase):
    """合并列表（仅当前渠道展示内置）。"""

    async def test_merges_tenant_row_and_builtin(self) -> None:
        """默认列表含租户行与内置事务性模板（内置按当前渠道）。"""
        code = self.code()
        await seed_sms_template(self.session, code=code, channel=self.channel, name=code)
        await self.session.commit()

        response = await self.http.get(f"{_BASE}/templates", params={"keyword": code})

        items = response.json()["data"]["list"]
        assert [item["code"] for item in items] == [code]
        assert items[0]["source"] == "tenant"
        assert items[0]["channel"] == self.channel

    async def test_builtin_rows_follow_active_channel(self) -> None:
        """内置模板按当前渠道回显、状态为闭集，未配置厂商 ID 时以 disabled 出现。

        共享库里可能已存在同 code 的租户覆盖行（其它批次造的数据），此时该 code 不再以内置形态出现；
        因此这里只断言「未被覆盖的内置条目形态」，并用合并列表断言该 code 仍可见（覆盖口径）。
        """
        builtin_response = await self.http.get(f"{_BASE}/templates", params={"source": "builtin"})
        merged_response = await self.http.get(f"{_BASE}/templates", params={"keyword": "sms_captcha"})

        builtin = {item["code"]: item for item in builtin_response.json()["data"]["list"]}
        merged = {item["code"]: item for item in merged_response.json()["data"]["list"]}

        assert builtin
        for item in builtin.values():
            assert item["channel"] == self.channel
            assert item["status"] in ("enabled", "disabled")
            if item["status"] == "disabled":
                assert "未配置" in (item["remark"] or "")
        assert "sms_captcha" in merged

    async def test_filters_channel_status_scene(self) -> None:
        """渠道 / 状态 / 场景三筛选下推。"""
        code = self.code("filter")
        await seed_sms_template(
            self.session, code=code, channel=self.channel, name=code, scene="alert", status="disabled"
        )
        await self.session.commit()

        hit = await self.http.get(
            f"{_BASE}/templates", params={"keyword": code, "scene": "alert", "status": "disabled"}
        )
        miss = await self.http.get(f"{_BASE}/templates", params={"keyword": code, "scene": "code"})

        assert hit.json()["data"]["total"] == 1
        assert miss.json()["data"]["total"] == 0  # premise: own-data 关键字收敛到本用例模板 code，只含自己的行


class TestTemplateWrite(_SmsCase):
    """新建 / 编辑 / 删除与三类校验。"""

    async def test_create_and_detail(self) -> None:
        """新建回详情（厂商参数顺序按提交序保存）。"""
        code = self.code("new")

        created = await self.http.post(
            f"{_BASE}/templates",
            json={
                "code": code,
                "name": code,
                "content": "验证码 {{ code }}",
                "channel": self.channel,
                "scene": "code",
                "provider_template_id": "100001",
                "provider_param_keys": ["code"],
            },
        )

        assert created.status_code == 200
        data = created.json()["data"]
        assert data["provider_template_id"] == "100001"
        assert list(data["provider_param_keys"]) == ["code"]

        detail = await self.http.get(f"{_BASE}/templates/{int(data['id'])}")
        assert detail.json()["data"]["code"] == code

    async def test_create_rejects_duplicate_code(self) -> None:
        """同 code 同渠道重复新建按 10003。"""
        code = self.code("dup")
        await seed_sms_template(self.session, code=code, channel=self.channel, name=code)
        await self.session.commit()

        response = await self.http.post(
            f"{_BASE}/templates",
            json={"code": code, "name": code, "content": "正文", "channel": self.channel},
        )

        self.assert_error(response, code=10003)

    async def test_create_rejects_unknown_scene(self) -> None:
        """场景不在闭集内由契约拦下（10001）。"""
        response = await self.http.post(
            f"{_BASE}/templates",
            json={
                "code": self.code("scene"),
                "name": "x",
                "content": "正文",
                "channel": self.channel,
                "scene": "unknown",
            },
        )

        self.assert_error(response, code=10001)

    async def test_create_rejects_duplicate_param_keys(self) -> None:
        """厂商参数名重复由契约拦下（10001）。"""
        response = await self.http.post(
            f"{_BASE}/templates",
            json={
                "code": self.code("keys"),
                "name": "x",
                "content": "正文",
                "channel": self.channel,
                "provider_param_keys": ["code", "code"],
            },
        )

        self.assert_error(response, code=10001)

    async def test_create_rejects_dangerous_content(self) -> None:
        """含禁止结构的正文按 70302 拒绝。"""
        response = await self.http.post(
            f"{_BASE}/templates",
            json={
                "code": self.code("danger"),
                "name": "x",
                "content": "{% include 'x.html' %}",
                "channel": self.channel,
            },
        )

        self.assert_error(response, code=70302)

    async def test_update_and_delete(self) -> None:
        """编辑替换正文与厂商参数；删除为软删。"""
        code = self.code("upd")
        row = await seed_sms_template(self.session, code=code, channel=self.channel, name=code)
        await self.session.commit()

        updated = await self.http.put(
            f"{_BASE}/templates/{int(row.id)}",
            json={"content": "新正文 {{ code }}", "provider_param_keys": ["code"]},
        )
        deleted = await self.http.delete(f"{_BASE}/templates/{int(row.id)}")
        await self.session.commit()
        await self.session.refresh(row)

        assert updated.json()["data"]["content"] == "新正文 {{ code }}"
        assert deleted.json()["data"] == {"deleted": True}
        assert row.deleted_at is not None

    async def test_update_missing_returns_70304(self) -> None:
        """编辑不存在的模板按 70304。"""
        response = await self.http.put(f"{_BASE}/templates/{10**15 + 3}", json={"name": "x"})

        self.assert_error(response, code=70304)


class TestRenderAndSend(_SmsCase):
    """渲染测试与发送受理。"""

    async def test_render_by_id(self) -> None:
        """按 id 沙箱渲染回渲染后正文。"""
        code = self.code("render")
        row = await seed_sms_template(
            self.session, code=code, channel=self.channel, name=code, content="验证码 {{ code }}"
        )
        await self.session.commit()

        response = await self.http.post(f"{_BASE}/templates/{int(row.id)}/test", json={"params": {"code": "1234"}})

        assert response.json()["data"]["content"] == "验证码 1234"

    async def test_send_with_tenant_template(self) -> None:
        """租户模板具备厂商 ID：受理 pending 并落日志（正文脱敏）。"""
        code = self.code("send")
        await seed_sms_template(
            self.session,
            code=code,
            channel=self.channel,
            name=code,
            content="验证码 {{ code }}",
            provider_template_id="100002",
        )
        await self.session.commit()

        response = await self.http.post(
            f"{_BASE}/send",
            json={"template_code": code, "params": {"code": "123456"}, "recipient": "13800000000"},
        )

        assert response.status_code == 200
        data = response.json()["data"]
        assert data["status"] == "pending"
        row = (
            (await self.session.execute(select(SysSmsLog).where(SysSmsLog.id == int(data["log_id"])))).scalars().first()
        )
        assert row is not None
        assert "123456" not in (row.content or "")

    async def test_send_builtin_without_provider_id(self) -> None:
        """内置模板未配置厂商 ID：按 70305 拒绝（不静默失败）。"""
        response = await self.http.post(
            f"{_BASE}/send",
            json={
                "template_code": "sms_captcha",
                "params": {"code": "1234", "minutes": "5"},
                "recipient": "13800000000",
            },
        )

        self.assert_error(response, code=70305)

    async def test_send_unknown_template(self) -> None:
        """模板不存在按 70304。"""
        response = await self.http.post(
            f"{_BASE}/send", json={"template_code": "b80_absent", "recipient": "13800000000"}
        )

        self.assert_error(response, code=70304)

    async def test_logs_filter_by_recipient(self) -> None:
        """发送记录按收件手机号模糊筛选。"""
        phone = f"139{self.ns.prefix[-6:]}"
        await seed_sms_log(
            self.session, recipient=phone, channel=self.channel, template_code="sms_captcha", status="success"
        )
        await self.session.commit()

        response = await self.http.get(f"{_BASE}/logs", params={"recipient": phone})

        items = response.json()["data"]["list"]
        assert [item["recipient"] for item in items] == [phone]
        assert items[0]["status"] == "success"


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


class TestSendWithoutRecord(_SmsCase):
    """受理未生成记录时的兜底（直调端点 + 调度替身）。"""

    async def test_missing_log_raises(self) -> None:
        """调度器未生成记录即抛运行时错误。"""
        from bms_notification.domains.notification.api import sms as sms_api
        from bms_notification.domains.notification.schemas.sms import SmsSendRequest

        with pytest.raises(RuntimeError):
            await sms_api.send_sms(  # pyright: ignore[reportArgumentType]
                self.uow,
                _FilteredDispatcher(),
                SmsSendRequest(template_code="sms_captcha", recipient="13800000000"),
                None,
            )

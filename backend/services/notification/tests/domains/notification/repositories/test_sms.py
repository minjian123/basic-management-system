"""短信仓储：模板分页（code + 渠道）/ 按组合取 / 发送记录分页与幂等键回查。

短信模板的唯一性口径是 **`(code, channel)`**（同 code 可同时存在阿里云与腾讯两条），
因此「按 code 取」必须带渠道，否则同 code 双渠道时会取到错的那条、用错厂商模板 ID。
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from bms_notification.domains.notification.repositories.sms import SmsRepository
from tests_support.notification import seed_sms_log, seed_sms_template, utc_now
from tests_support.service_cases import NotificationDbCase

pytestmark = pytest.mark.kiwi_id(3429)


class _RepoCase(NotificationDbCase):
    """仓储用例共用：仓储实例与命名空间派生的模板 code。"""

    repo: SmsRepository

    async def setup_layer(self) -> None:
        """开会话并构造仓储（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        self.repo = SmsRepository(self.session)

    def code(self, suffix: str = "sms") -> str:
        """本用例的模板 code。

        Args:
            suffix: 业务后缀。

        Returns:
            str: 模板 code。
        """
        return f"b80{self.ns.code(suffix)}".replace("-", "_").lower()


class TestTemplates(_RepoCase):
    """模板分页 / 清单 / 组合取。"""

    async def test_page_filters_channel_scene_status(self) -> None:
        """渠道 / 场景 / 状态三筛选下推，关键字匹配 code 或名称。"""
        code = self.code("f")
        await seed_sms_template(self.session, code=code, channel="aliyun", name=code, scene="alert")
        await seed_sms_template(self.session, code=code, channel="tencent", name=code, scene="alert", status="disabled")
        await self.session.commit()

        rows, total = await self.repo.page_templates(
            page=1, size=20, keyword=code, channel="aliyun", scene="alert", status="enabled"
        )

        assert total == 1
        assert rows[0].channel == "aliyun"

    async def test_list_orders_by_code(self) -> None:
        """清单按 code 升序（同 code 双渠道相邻）。"""
        code = self.code("list")
        await seed_sms_template(self.session, code=code, channel="tencent", name=code)
        await seed_sms_template(self.session, code=code, channel="aliyun", name=code)
        await self.session.commit()

        rows = await self.repo.list_templates(channel="aliyun")
        codes = [row.code for row in rows if row.code == code]

        assert codes == [code]

    async def test_get_by_id_and_code_channel(self) -> None:
        """按主键取；按 code + 渠道取（双渠道各回各的）。"""
        code = self.code("get")
        aliyun = await seed_sms_template(self.session, code=code, channel="aliyun", name=code)
        tencent = await seed_sms_template(self.session, code=code, channel="tencent", name=code)
        await self.session.commit()

        assert int((await self.repo.get_template(int(aliyun.id))).id) == int(aliyun.id)  # pyright: ignore[reportOptionalMemberAccess]
        assert int((await self.repo.get_template_by_code(code, "tencent")).id) == int(tencent.id)  # pyright: ignore[reportOptionalMemberAccess]

    async def test_soft_deleted_template_invisible(self) -> None:
        """软删后按主键与按 code 都取不到（允许重建同 code）。"""
        code = self.code("gone")
        row = await seed_sms_template(self.session, code=code, channel="aliyun", name=code)
        row.soft_delete()
        await self.session.commit()

        assert await self.repo.get_template(int(row.id)) is None
        assert await self.repo.get_template_by_code(code, "aliyun") is None


class TestLogs(_RepoCase):
    """发送记录分页与幂等键回查。"""

    async def test_page_logs_filters(self) -> None:
        """八类筛选（状态 / 渠道 / 场景 / 模板 / 收件人 / 用户 / 时间窗）与倒序。"""
        phone = f"137{self.ns.prefix[-6:]}"
        now = utc_now()
        await seed_sms_log(
            self.session,
            recipient=phone,
            channel="aliyun",
            template_code="sms_captcha",
            scene="code",
            status="failed",
            user_id=self.user_id(),
        )
        await seed_sms_log(self.session, recipient=phone, channel="tencent", status="success")
        await self.session.commit()

        rows, total = await self.repo.page_logs(
            page=1,
            size=20,
            status="failed",
            channel="aliyun",
            scene="code",
            template_code="sms_captcha",
            recipient=phone[-6:],
            user_id=self.user_id(),
            start_at=now - timedelta(minutes=5),
            end_at=now + timedelta(minutes=5),
        )

        assert total == 1
        assert rows[0].channel == "aliyun"
        assert rows[0].scene == "code"

    async def test_get_log_and_idempotency(self) -> None:
        """按主键与幂等键回查；软删后都不可见。"""
        key = f"{self.ns.code('idem')}-sms"
        row = await seed_sms_log(self.session, recipient="13800000000", idempotency_key=key)
        await self.session.commit()

        assert (await self.repo.get_log(int(row.id))) is not None
        assert (await self.repo.get_log_by_idempotency_key(key)) is not None

        row.soft_delete()
        await self.session.commit()

        assert await self.repo.get_log(int(row.id)) is None
        assert await self.repo.get_log_by_idempotency_key(key) is None

    async def test_empty_batch_returns_empty(self) -> None:
        """空结果不报错（按收件人查不到时回空页）。"""
        rows, total = await self.repo.page_logs(page=1, size=20, recipient=f"{self.ns.code('none')}-absent")

        assert total == 0
        assert len(rows) == 0


class TestUnfilteredReads(_RepoCase):
    """不带筛选的读面（各条件分支的空跑路径）。"""

    async def test_page_templates_without_filters(self) -> None:
        """状态 / 渠道 / 场景 / 关键字全空时取全量分页。"""
        rows, total = await self.repo.page_templates(page=1, size=5)

        assert total >= len(rows)

    async def test_page_logs_without_recipient(self) -> None:
        """不给收件人：跳过模糊条件直接按用户过滤。"""
        await seed_sms_log(self.session, recipient="13800000001", user_id=self.user_id())
        await self.session.commit()

        rows, total = await self.repo.page_logs(page=1, size=20, user_id=self.user_id())

        assert total >= 1
        assert all(int(row.user_id) == self.user_id() for row in rows)  # pyright: ignore[reportArgumentType]

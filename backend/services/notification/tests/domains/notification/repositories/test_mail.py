"""邮件仓储：模板分页 / 按 code 取 / 发送记录分页与幂等键回查。

发送记录按**幂等键**回查是外发去重的唯一依据：同一条重放请求必须命中既有记录而不是再发一封。
记录表只存元数据（不存正文），因此列表断言只看状态 / 模板 / 收件人与时间窗。
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from bms_notification.domains.notification.repositories.mail import MailRepository
from tests_support.notification import seed_mail_log, seed_mail_template, utc_now
from tests_support.service_cases import NotificationDbCase

pytestmark = pytest.mark.kiwi_id(3428)


class _RepoCase(NotificationDbCase):
    """仓储用例共用：仓储实例与命名空间派生的模板 code。"""

    repo: MailRepository

    async def setup_layer(self) -> None:
        """开会话并构造仓储（**必须** `await super().setup_layer()`）。"""
        await super().setup_layer()
        self.repo = MailRepository(self.session)

    def code(self, suffix: str = "tpl") -> str:
        """本用例的模板 code。

        Args:
            suffix: 业务后缀。

        Returns:
            str: 模板 code。
        """
        return f"b80.{self.ns.code(suffix)}".lower()


class TestTemplates(_RepoCase):
    """模板分页 / 清单 / 单条读取。"""

    async def test_page_filters_and_orders(self) -> None:
        """状态与关键字筛选下推，按更新时间倒序取当页。"""
        code = self.code()
        await seed_mail_template(self.session, code=code, name=code)
        await seed_mail_template(self.session, code=f"{code}.off", name=f"{code}.off", status="disabled")
        await self.session.commit()

        enabled, total = await self.repo.page_templates(page=1, size=20, keyword=code, status="enabled")

        assert total == 1
        assert enabled[0].code == code

    async def test_list_orders_by_code(self) -> None:
        """清单按 code 升序（合并内置默认时便于稳定归并）。"""
        first = self.code("a")
        second = self.code("b")
        await seed_mail_template(self.session, code=second, name=second)
        await seed_mail_template(self.session, code=first, name=first)
        await self.session.commit()

        rows = await self.repo.list_templates(keyword=self.ns.prefix.lower())

        assert [row.code for row in rows] == [first, second]

    async def test_get_by_id_and_code(self) -> None:
        """按主键 / 按 code 取行（含停用；软删后不可见）。"""
        code = self.code("get")
        row = await seed_mail_template(self.session, code=code, name=code, status="disabled")
        await self.session.commit()

        assert (await self.repo.get_template(int(row.id))) is not None
        assert (await self.repo.get_template_by_code(code)) is not None

        row.soft_delete()
        await self.session.commit()

        assert await self.repo.get_template(int(row.id)) is None
        assert await self.repo.get_template_by_code(code) is None


class TestLogs(_RepoCase):
    """发送记录分页与幂等键回查。"""

    async def test_page_logs_filters(self) -> None:
        """六类筛选（状态 / 模板 / 收件人 / 用户 / 时间窗）与倒序。"""
        address = f"{self.ns.code('log')}@example.com"
        now = utc_now()
        await seed_mail_log(
            self.session,
            recipient=address,
            template_code="approval_todo",
            status="failed",
            user_id=self.user_id(),
        )
        await seed_mail_log(self.session, recipient=address, status="success", user_id=self.user_id())
        await self.session.commit()

        rows, total = await self.repo.page_logs(
            page=1,
            size=20,
            status="failed",
            template_code="approval_todo",
            recipient=self.ns.code("log"),
            user_id=self.user_id(),
            start_at=now - timedelta(minutes=5),
            end_at=now + timedelta(minutes=5),
        )

        assert total == 1
        assert rows[0].status == "failed"
        assert rows[0].template_code == "approval_todo"

    async def test_get_log_skips_soft_deleted(self) -> None:
        """软删记录不出现在详情与幂等键回查里（否则重放会命中已删行）。"""
        key = f"{self.ns.code('idem')}-log"
        row = await seed_mail_log(self.session, recipient="x@example.com", idempotency_key=key)
        await self.session.commit()

        assert (await self.repo.get_log(int(row.id))) is not None
        assert (await self.repo.get_log_by_idempotency_key(key)) is not None

        row.soft_delete()
        await self.session.commit()

        assert await self.repo.get_log(int(row.id)) is None
        assert await self.repo.get_log_by_idempotency_key(key) is None

    async def test_idempotency_miss_returns_none(self) -> None:
        """未使用过的幂等键回 None（外发继续）。"""
        assert await self.repo.get_log_by_idempotency_key(f"{self.ns.code('absent')}-missing") is None


class TestUnfilteredReads(_RepoCase):
    """不带筛选的读面（各条件分支的空跑路径）。"""

    async def test_page_templates_without_filters(self) -> None:
        """不传状态与关键字：按更新时间倒序取全量分页。"""
        rows, total = await self.repo.page_templates(page=1, size=5)

        assert total >= len(rows)

    async def test_page_logs_by_user_only(self) -> None:
        """只给用户：不触达收件人模糊与模板 code 条件。"""
        await seed_mail_log(self.session, recipient="u@example.com", user_id=self.user_id())
        await self.session.commit()

        rows, total = await self.repo.page_logs(page=1, size=20, user_id=self.user_id())

        assert total >= 1
        assert all(int(row.user_id) == self.user_id() for row in rows)  # pyright: ignore[reportArgumentType]

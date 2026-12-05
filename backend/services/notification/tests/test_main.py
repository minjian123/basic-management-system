"""通知服务入口：应用工厂声明、装配态探针与鉴权。

路由聚合走服务级登记表（`mount_service_routers`），探针（`/healthz` `/readyz`）由共享应用基座
统一挂载——本文件只断言「本服务自己那段」，聚合是否漏挂由各端点用例兜底。
"""

from __future__ import annotations

import pytest

from bms_core.core.config import get_settings
from bms_notification import CONTRACT_VERSION, SERVICE_NAME, SERVICE_TITLE, __version__
from bms_notification.api.router import api_router
from bms_notification.main import AUDITED_TABLES_NOTIFICATION, ApplicationFactory
from tests_support.service_cases import NotificationCase, ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3405)


class TestFactoryDeclaration(ServiceUnitCase):
    """工厂类声明（不取应用，纯声明断言）。"""

    def test_service_identity(self) -> None:
        """服务标识 / 标题 / 版本 / 契约版本取自包声明。"""
        factory = ApplicationFactory()

        assert factory.service_name == SERVICE_NAME == "notification"
        assert factory.service_title == SERVICE_TITLE
        assert factory.version == __version__
        assert factory.contract_version == CONTRACT_VERSION

    def test_service_routers_only_api_router(self) -> None:
        """业务路由清单只含聚合路由（探针由基座挂载，不在此重复登记）。"""
        routers = ApplicationFactory().service_routers()

        assert list(routers) == [api_router]

    def test_consumer_records_declare_inbox_group(self) -> None:
        """自持消费组只有通知组一条声明（乱序、事件 `notification.requested`）。"""
        records = ApplicationFactory().event_consumer_records()

        assert len(records) == 1
        record = records[0]
        assert record.consumer == "notification-inbox"
        assert record.event_type == "notification.requested"
        assert record.ordered is False
        assert callable(record.handler_factory)

    def test_audited_tables_exclude_log_tables(self) -> None:
        """字段级审计只登记三张业务表（邮件 / 短信发送记录属日志，不审计）。"""
        assert list(AUDITED_TABLES_NOTIFICATION) == ["sys_notice", "sys_mail_template", "sys_sms_template"]

    def test_prepare_settings_fills_empty_providers(self) -> None:
        """两个 provider 为空时分别置 `db` / `http`（真实通知中心 + 真实偏好读取）。"""
        probe = get_settings().model_copy(deep=True)
        probe.notification_center.provider = ""
        probe.notification_preference.provider = ""

        ApplicationFactory().prepare_settings(probe)

        assert probe.notification_center.provider == "db"
        assert probe.notification_preference.provider == "http"

    def test_prepare_settings_respects_explicit_provider(self) -> None:
        """显式配置（含 `null`）一律尊重，便于联调期临时回退占位实现。"""
        probe = get_settings().model_copy(deep=True)
        probe.notification_center.provider = "null"
        probe.notification_preference.provider = "null"

        ApplicationFactory().prepare_settings(probe)

        assert probe.notification_center.provider == "null"
        assert probe.notification_preference.provider == "null"

    def test_prepare_settings_registers_i18n_attachments(self) -> None:
        """准备配置时把本服务自有 i18n 附表登记进台账（装载期幂等，重复调用不报错）。"""
        from bms_core.i18n.attachments import all_attachments

        probe = get_settings().model_copy(deep=True)
        ApplicationFactory().prepare_settings(probe)

        tables = set(all_attachments())
        assert {"sys_notice_i18n", "sys_mail_template_i18n"} <= tables


class TestAssembledApp(NotificationCase):
    """装配态应用：根路由、探针与鉴权。"""

    async def test_root_returns_service_info(self) -> None:
        """根路由回服务中文名与版本（装配自同一份包声明）。"""
        response = await self.http.get("/")

        assert response.status_code == 200
        assert response.json()["code"] == 0
        assert response.json()["data"] == {"name": SERVICE_TITLE, "version": __version__}

    async def test_health_probes_ready(self) -> None:
        """`/healthz` 与 `/readyz` 均由基座挂载（探针豁免统一响应包裹）。

        就绪判据不能写死 200：`redis` 是**外部可选依赖**（CI 的 backend-test 不带 Redis 实例，
        实测 `RedisUnavailableError` 让聚合判 down）。故断言「本服务自有依赖（库 / 服务目录）就绪」
        与「状态码与自报检查一致」，外部依赖按实际可达情况如实反映。
        """
        alive = await self.http.get("/healthz")
        ready = await self.http.get("/readyz")

        assert alive.status_code == 200
        assert alive.json()["status"] == "ok"
        assert alive.json()["service"] == SERVICE_NAME

        body = ready.json()
        checks = body["checks"]
        assert checks["database"]["ok"] is True
        assert checks["catalog"]["ok"] is True
        assert ready.status_code == (200 if all(item["ok"] for item in checks.values()) else 503)

    async def test_notifications_require_login(self) -> None:
        """未带令牌访问业务面一律 401（模块级 `require_auth`）。"""
        response = await self.http.get("/api/v1/notifications", headers={"Authorization": ""})

        assert response.status_code == 401

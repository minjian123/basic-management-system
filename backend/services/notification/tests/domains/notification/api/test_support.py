"""邮件 / 短信路由共用依赖：语言解析与外发调度装配。

`resolve_locale` 是三条链的公共口径（显式参数 → `Accept-Language` 主语言 → 系统默认），
`get_outbound_dispatch_service` 是「请求事务 + 三端口（偏好 / 收件人 / 作业）」的唯一装配点；
两者错一处，邮件 / 短信的收件语言与事务边界就整体漂移。
"""

from __future__ import annotations

import pytest

from bms_core.i18n.base import get_default_locale
from bms_core.optionset.local import LocalOptionSetRegistry
from bms_notification.domains.notification.api.support import (
    get_job_submitter,
    get_outbound_dispatch_service,
    get_recipient_resolver,
    resolve_locale,
)
from bms_notification.domains.notification.services.outbound import DefaultJobSubmitter, OutboundDispatchService
from bms_notification.domains.notification.services.recipient import RecipientResolver
from tests_support.notification import RecordingJobSubmitter, StaticPreference, StaticRecipient, StubServiceClient
from tests_support.service_cases import NotificationDbCase, ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3420)


class TestResolveLocale(ServiceUnitCase):
    """语言解析三级链。"""

    def test_explicit_locale_wins(self) -> None:
        """显式 `locale` 优先（含前后空白按去空白后取值）。"""
        assert resolve_locale("  en-US  ", "zh-CN,zh;q=0.9") == "en-US"

    def test_accept_language_primary(self) -> None:
        """无显式参数时取 `Accept-Language` 的主语言（去掉 `q` 权重）。"""
        assert resolve_locale(None, "en-US,en;q=0.9") == "en-US"

    def test_blank_explicit_falls_through(self) -> None:
        """空串 / 全空白不算显式（继续走请求头）。"""
        assert resolve_locale("   ", "ja-JP") == "ja-JP"

    def test_default_when_nothing_given(self) -> None:
        """两者都缺省回落系统默认语言。"""
        assert resolve_locale(None, None) == get_default_locale()
        assert resolve_locale(None, "") == get_default_locale()


class TestWiring(ServiceUnitCase):
    """依赖装配（不取库的部分）。"""

    def test_job_submitter_is_process_level_default(self) -> None:
        """作业提交器取进程级缺省实现（懒建 runner，不在装配期构建）。"""
        submitter = get_job_submitter()

        assert isinstance(submitter, DefaultJobSubmitter)
        assert get_job_submitter() is submitter

    def test_recipient_resolver_wraps_given_client(self) -> None:
        """收件人解析器包住传入的服务调用客户端（同一次请求内复用）。"""
        client = StubServiceClient()

        resolver = get_recipient_resolver(client)  # pyright: ignore[reportArgumentType]

        assert isinstance(resolver, RecipientResolver)


class TestOutboundWiring(NotificationDbCase):
    """外发调度装配（需要请求事务）。"""

    def test_builds_service_with_request_session(self) -> None:
        """按请求工作单元与三端口构造调度器（配置取全局）。"""
        dispatcher = get_outbound_dispatch_service(
            self.uow,
            StaticPreference(),  # pyright: ignore[reportArgumentType]
            StaticRecipient(),  # pyright: ignore[reportArgumentType]
            LocalOptionSetRegistry(),
            RecordingJobSubmitter(),
        )

        assert isinstance(dispatcher, OutboundDispatchService)


class TestResolveLocaleEdges(ServiceUnitCase):
    """请求头只含分隔符时回默认语言（主语言为空）。"""

    def test_separator_only_header(self) -> None:
        """` , ` 这类请求头解析出空主语言，回系统默认。"""
        assert resolve_locale(None, " , ") == get_default_locale()

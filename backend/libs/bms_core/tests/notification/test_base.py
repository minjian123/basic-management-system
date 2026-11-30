"""通知中心读契约与事件负载（Kiwi 2922）。

为什么钉住：未读数以服务端为唯一口径，`mark_read` / `mark_all_read` 必须返回「操作后的未读总数」，
前端据此校准角标；`detail(..., mark_read=True)` 是「查看即已读」的唯一开关。这两条一旦变形，
角标与实际未读就会永久漂移，而实时推送无法纠正（推送只增不减）。
提供者必须把配置选定的实现名与契约版本原样交给解析器，不能自己拼插件键。
"""

# pyright: reportAbstractUsage=false, reportCallIssue=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.notification import base as base_module
from bms_core.notification.base import (
    NOTIFICATION_NEW_EVENT,
    BaseNotificationCenter,
    Notification,
    NotificationPayload,
    get_notification_center,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2922)


def _request(settings: Settings) -> Any:
    """构造只读装配配置的请求载体（提供者只读 `app.state.settings`）。

    Args:
        settings: 应用配置。

    Returns:
        Any: 轻量请求替身。
    """
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))


class TestContracts(UnitCase):
    """事件名 / 通知对象 / 推送负载 / 读契约的字段口径。"""

    def test_event_name_is_realtime_event(self) -> None:
        """事件名为 `notification.new`（与实时事件清单同源）。"""
        assert NOTIFICATION_NEW_EVENT == "notification.new"

    def test_center_declares_plugin_identity(self) -> None:
        """能力域键与插件键一致，契约版本取基座缺省。"""
        assert BaseNotificationCenter.key == "notification_center"
        assert BaseNotificationCenter.plugin_key == "notification_center"
        assert BaseNotificationCenter.plugin_name == "null"

    def test_center_is_abstract(self) -> None:
        """六个读方法未实现前不得实例化（防止装配到空实现上）。"""
        with pytest.raises(TypeError):
            cast("Any", BaseNotificationCenter)()

    def test_notification_defaults_and_required_title(self) -> None:
        """标题必填；正文 / 类型 / 已读 / 业务位取缺省。"""
        notification = Notification(title="审批待办")

        assert notification.content == ""
        assert notification.type == "system"
        assert notification.is_read is False
        assert (notification.id, notification.user_id) == (None, None)
        assert (notification.biz_type, notification.biz_id) == (None, None)
        assert notification.created_at is None

        with pytest.raises(ValidationError):
            Notification()

    def test_notification_payload_carries_jump_fields(self) -> None:
        """推送负载只带跳转与展示所需字段（不含正文与未读数）。"""
        payload = NotificationPayload(title="审批待办", type="approval", biz_type="approval", biz_id="42")

        assert payload.title == "审批待办"
        assert (payload.type, payload.biz_type, payload.biz_id) == ("approval", "approval", "42")
        assert payload.created_at is None
        assert "content" not in NotificationPayload.model_fields


class TestProvider(UnitCase):
    """依赖注入提供者：按配置解析并校验契约版本。"""

    def test_provider_passes_config_and_contract_version(self) -> None:
        """把插件键、配置实现名与契约版本原样交给解析器，并原样返回解析结果。"""
        settings = Settings()
        sentinel = SimpleNamespace()
        recorded: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            recorded.add((plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(base_module, "resolve_plugin", _resolve)

        resolved = get_notification_center(_request(settings))

        assert resolved is sentinel
        assert list(recorded) == [
            ("notification_center", settings.notification_center.provider, BaseNotificationCenter.contract_version)
        ]

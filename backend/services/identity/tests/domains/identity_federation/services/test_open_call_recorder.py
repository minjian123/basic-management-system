"""身份服务调用审计事件记录器装配测试（阶段十 03_02；Kiwi 3625）。

覆盖：`bms_identity.main.ApplicationFactory.configure_service` 注入
`app.state.open_call_audit_recorder` 为 `EventOpenCallAuditRecorder`（令牌端点
`/api/open/token` 的 `OpenCallAuditRecorder` 依赖提供者取到该实例）。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.audit.open_call import EventOpenCallAuditRecorder, get_open_call_audit_recorder
from bms_core.audit.tables import reset_audited_tables
from bms_core.core.config import get_settings
from bms_identity.main import ApplicationFactory
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3625)


class TestIdentityRecorderWiring(ServiceUnitCase):
    """身份服务装配：令牌端点使用事件审计记录器。"""

    def test_configure_service_sets_event_recorder(self) -> None:
        """`configure_service` 注入事件记录器；依赖注入提供者优先返回应用状态实例。"""
        app = self.app
        ApplicationFactory().configure_service(app, get_settings())

        recorder = app.state.open_call_audit_recorder
        assert isinstance(recorder, EventOpenCallAuditRecorder)
        provided = get_open_call_audit_recorder(cast("Any", SimpleNamespace(app=app)))
        assert provided is recorder
        assert recorder._emitter is not None  # pyright: ignore[reportPrivateUsage]

    def test_prepare_settings_keeps_explicit_providers(self) -> None:
        """已显式配置权限与通知 provider 时不改写（覆盖 prepare_settings 两个 False 分支）。"""
        probe = get_settings().model_copy(deep=True)
        probe.permission.provider = "rbac"
        probe.notifier.provider = "http"
        try:
            ApplicationFactory().prepare_settings(probe)
            assert probe.permission.provider == "rbac"
            assert probe.notifier.provider == "http"
        finally:
            reset_audited_tables()

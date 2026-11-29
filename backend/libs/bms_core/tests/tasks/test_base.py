"""任务基座契约与提供者（Kiwi 2878）。

为什么钉住：任务基座是「定时任务执行体」的接入面，插件键与队列缺省决定装配期能否解析到实现、
执行体落在哪个队列。键位写错会让服务拒启；队列名改错会让任务悄悄进了另一个队列——
两种错都不会在编译期或单次调用里暴露。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from starlette.requests import Request

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.config import Settings
from bms_core.core.plugin import DEFAULT_CONTRACT_VERSION
from bms_core.tasks import base as base_module
from bms_core.tasks.base import BaseTask, get_task
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2878)


def _request(settings: Settings) -> Request:
    """构造带配置的请求对象（提供者只读 `app.state.settings`）。

    Args:
        settings: 应用配置。

    Returns:
        Request: 请求对象。
    """
    scope: dict[str, Any] = {  # bare-collections:allow - ASGI scope 由框架强制为内置 dict
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/",
        "raw_path": b"/",
        "query_string": b"",
        "root_path": "",
        "headers": [],
        "client": ("127.0.0.1", 4321),
        "server": ("testserver", 80),
        "state": ConcurrentStableDict(),
        "app": SimpleNamespace(state=SimpleNamespace(settings=settings)),
    }
    return Request(scope)


class TestContractShape(UnitCase):
    """契约形状：插件键、缺省队列、实现名与抽象性。"""

    def test_plugin_keys(self) -> None:
        """能力域键与插件键同为 `task`。"""
        assert (BaseTask.key, BaseTask.plugin_key) == ("task", "task")

    def test_default_queue_and_implementation(self) -> None:
        """未声明队列时落 default；未声明实现名时登记为 null。"""
        assert BaseTask.queue == "default"
        assert BaseTask.plugin_name == "null"
        assert BaseTask.contract_version == DEFAULT_CONTRACT_VERSION

    def test_contract_is_abstract(self) -> None:
        """契约不可直接实例化（任务名与执行体必须由实现给出）。"""
        with pytest.raises(TypeError):
            cast("Any", BaseTask)()


class TestProvider(UnitCase):
    """提供者：读 `[task].provider` 并带契约版本解析。"""

    def test_provider_resolves_configured_implementation(self) -> None:
        """解析时使用配置中的实现名与契约版本，解析结果原样返回。"""
        settings = Settings.model_validate({"task": {"provider": "celery"}})
        recorded: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        sentinel = object()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            recorded.set("plugin_key", plugin_key)
            recorded.set("provider", provider or "")
            recorded.set("version", expected_version or "")
            return sentinel

        self.monkeypatch.setattr(base_module, "resolve_plugin", _resolve)

        resolved = get_task(_request(settings))

        assert resolved is sentinel
        assert dict(recorded) == {"plugin_key": "task", "provider": "celery", "version": DEFAULT_CONTRACT_VERSION}

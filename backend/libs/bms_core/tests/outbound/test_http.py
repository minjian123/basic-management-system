"""出站 HTTP 契约与提供者（Kiwi 2934）。

为什么钉住：出站调用是「外部系统慢 / 挂」传导进平台的主路径，默认超时与最大重试次数是唯一的
兜底预算；响应契约必须携带原始字节（签名校验与文件下载都按字节比对，转成文本会改变内容）。
提供者把配置实现名与契约版本原样交给解析器。
"""

# pyright: reportAbstractUsage=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.outbound import http as http_module
from bms_core.outbound.http import (
    DEFAULT_MAX_RETRIES,
    DEFAULT_TIMEOUT,
    BaseHttpClient,
    HttpResponse,
    get_http_client,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2934)


def _request(settings: Settings) -> Any:
    """构造只读装配配置的请求载体。

    Args:
        settings: 应用配置。

    Returns:
        Any: 轻量请求替身。
    """
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(settings=settings)))


class TestContract(UnitCase):
    """默认预算与响应契约。"""

    def test_default_budget(self) -> None:
        """默认超时 10 秒、最多重试 3 次。"""
        assert DEFAULT_TIMEOUT == 10
        assert DEFAULT_MAX_RETRIES == 3

    def test_response_keeps_bytes_and_headers(self) -> None:
        """响应保留状态码、响应头与原始字节。"""
        response = HttpResponse(
            status_code=201,
            headers=ConcurrentStableFrozenDict({"content-type": "application/json"}),
            content=b'{"ok":true}',
        )

        assert response.status_code == 201
        assert dict(response.headers) == {"content-type": "application/json"}
        assert response.content == b'{"ok":true}'

    def test_contract_is_abstract_with_plugin_identity(self) -> None:
        """未实现 `request` 前不得实例化；能力域键与插件键一致。"""
        with pytest.raises(TypeError):
            BaseHttpClient()

        assert BaseHttpClient.key == "http_client"
        assert BaseHttpClient.plugin_key == "http_client"
        assert BaseHttpClient.plugin_name == "null"


class TestProvider(UnitCase):
    """依赖注入提供者。"""

    def test_provider_passes_config_and_contract_version(self) -> None:
        """把配置实现名与契约版本原样交给解析器。"""
        settings = Settings()
        sentinel = SimpleNamespace()
        recorded: ConcurrentStableList[tuple[str, str | None, str | None]] = ConcurrentStableList()

        def _resolve(plugin_key: str, provider: str | None = None, *, expected_version: str | None = None) -> object:
            recorded.add((plugin_key, provider, expected_version))
            return sentinel

        self.monkeypatch.setattr(http_module, "resolve_plugin", _resolve)

        resolved = get_http_client(_request(settings))

        assert resolved is sentinel
        assert list(recorded) == [("http_client", settings.http_client.provider, BaseHttpClient.contract_version)]

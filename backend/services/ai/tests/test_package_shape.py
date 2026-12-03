"""AI 服务包形状（Kiwi 3361）：包可导入、域出口与模型清单可解析。

`ai_chat_log` 是 AI 交互审计的逻辑表（物理按月分片），表结构以《数据库设计》表文件为唯一事实源；
本文件只断言「模型类已声明该表名与关键列」，不建表、不落库。
"""

from __future__ import annotations

import importlib

import pytest

from tests_support.package_shape import domain_exports, model_modules
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3361)

_PACKAGE = "bms_ai"
_PACKAGES = (
    _PACKAGE,
    f"{_PACKAGE}.api",
    f"{_PACKAGE}.domains",
    f"{_PACKAGE}.domains.ai",
    f"{_PACKAGE}.domains.ai.api",
    f"{_PACKAGE}.domains.ai.models",
)
_MODULES = (
    f"{_PACKAGE}.main",
    f"{_PACKAGE}.api.router",
    f"{_PACKAGE}.domains.ai.api.chat",
    f"{_PACKAGE}.domains.ai.models.ai",
    f"{_PACKAGE}.domains.ai.public",
)


class TestAiPackageShape(ServiceUnitCase):
    """包与模块均可导入（纯声明模块的护栏覆盖面）。"""

    async def test_subpackages_importable(self) -> None:
        """六个包（服务根、api、domains、域根、域 api、域 models）逐个可导入。"""
        for name in _PACKAGES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_service_modules_importable(self) -> None:
        """入口、路由聚合、域路由、域模型与域出口五个模块可导入。"""
        for name in _MODULES:
            module = importlib.import_module(name)

            assert module.__name__ == name

    async def test_domain_exports_empty_placeholder(self) -> None:
        """域出口为显式空占位（当前无跨域使用方，不臆造导出）。"""
        exports = domain_exports(_PACKAGE)
        for module in exports.values():
            importlib.reload(module)

        assert list(exports) == [f"{_PACKAGE}.domains.ai.public"]
        assert next(iter(exports.values())).__all__ == []

    async def test_model_modules_declared_and_importable(self) -> None:
        """模型清单经迁移链同一入口解析，且声明的模块可导入。"""
        assert list(model_modules("ai")) == ["bms_ai.domains.ai.models.ai"]

    async def test_chat_log_table_shape(self) -> None:
        """`ai_chat_log` 逻辑表名与关键列齐全（会话派生视图的分组键 / 角色 / 状态）。"""
        from bms_ai.domains.ai.models.ai import AiChatLog

        columns = set(AiChatLog.__table__.columns.keys())

        assert AiChatLog.__tablename__ == "ai_chat_log"
        assert {"id", "user_id", "tenant_id", "session_id", "module", "role", "status"} <= columns

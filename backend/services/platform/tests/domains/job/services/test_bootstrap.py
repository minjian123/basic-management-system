"""作业类型目录自举（Kiwi 3267）：开关早退、空声明早退、清单缺失拒启、写入与降级。

启动钩子读 `app.state.settings / engine_registry / session_factory`；用例不得改装配态 `app.state`
（P5），故用只带 `state` 的轻量壳（`SimpleNamespace`）——引擎仍是**共享测试库的真引擎**，
「库键 → 引擎」的查表换成一个只读视图。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import FastAPI
from sqlalchemy.exc import OperationalError

import bms_platform.domains.job.services.bootstrap as bootstrap_module
from bms_core.core.config import Settings, get_settings
from bms_core.core.exceptions import CatalogError
from bms_core.db.session import SessionFactory
from bms_platform.domains.job.repositories.job import JobTypeRepository
from bms_platform.domains.job.services.bootstrap import bootstrap_job_types
from bms_platform.jobs import job_specs
from tests_support.cases import PlatformDbCase
from tests_support.shared_access import shared_engine, shared_platform_url

pytestmark = pytest.mark.kiwi_id(3267)


class _SharedRegistryView:
    """把「库键 → 引擎」映射到本用例的共享测试库真引擎（不新建引擎、不伪造会话）。"""

    def __init__(self, engine: Any) -> None:
        """初始化。

        Args:
            engine: 共享测试库的真异步引擎。
        """
        self._engine = engine

    def is_sync_only(self, db_key: str) -> bool:
        """本仓测试库恒为异步方言。"""
        del db_key
        return False

    async def get(self, db_key: str, *, read_only: bool = False) -> Any:
        """返回同一个真引擎。"""
        del db_key, read_only
        return self._engine


def _settings_copy(*, service: str = "platform", register_on_startup: bool = True) -> Settings:
    """取配置副本并改服务键 / 自举开关（只改副本，不动全局配置）。"""
    copied = get_settings().model_copy(deep=True)
    copied.app.service = service
    copied.registry.register_on_startup = register_on_startup
    return copied


def _stub_app(**state: object) -> FastAPI:
    """构造只带 `state` 的轻量壳（钩子只读 `app.state.*`）。"""
    return cast("FastAPI", SimpleNamespace(state=SimpleNamespace(**state)))


def _unreachable_session_scope(*args: object, **kwargs: object) -> object:
    """会话作用域取库即失败（模拟库未初始化）。

    Raises:
        OperationalError: 恒失败。
    """
    del args, kwargs
    raise OperationalError("SELECT 1", {}, Exception("库不可用（用例注入）"))


class TestBootstrapJobTypes(PlatformDbCase):
    """启动钩子五态。"""

    async def test_skipped_when_registry_disabled(self) -> None:
        """`[registry].register_on_startup=false` 时直接返回（不查库）。"""
        app = _stub_app(settings=_settings_copy(register_on_startup=False))

        assert await bootstrap_job_types(app) is None

    async def test_skipped_when_manifest_has_no_jobs(self) -> None:
        """服务清单没有 `[[jobs]]` 时直接返回（不写目录）。"""
        app = _stub_app(settings=_settings_copy(service="notification"))

        assert await bootstrap_job_types(app) is None

    async def test_missing_manifest_rejects_startup(self) -> None:
        """本仓清单缺失按 `CatalogError` 拒启。"""
        app = _stub_app(settings=_settings_copy(service="ghost"))

        with pytest.raises(CatalogError):
            await bootstrap_job_types(app)

    async def test_writes_declared_types(self) -> None:
        """真跑同步：清单声明的类型全部出现在目录里（幂等，重复启动不报错）。"""
        engine = shared_engine(shared_platform_url())
        app = _stub_app(
            settings=_settings_copy(),
            engine_registry=_SharedRegistryView(engine),
            session_factory=SessionFactory(),
        )

        try:
            assert await bootstrap_job_types(app) is None
            assert await bootstrap_job_types(app) is None
        finally:
            await engine.dispose()

        declared = set(job_specs())
        rows = await JobTypeRepository(self.session).list_all()
        present = {row.job_type for row in rows}

        assert declared.issubset(present)
        assert all(row.source == "platform" for row in rows if row.job_type in declared)

    async def test_database_unavailable_degrades(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """库不可用只告警、不拒启（目录下次启动补齐）。"""
        monkeypatch.setattr(bootstrap_module, "session_scope", _unreachable_session_scope)
        # 会话作用域已被替换，两个入参只要求属性存在（不会被真正使用）
        app = _stub_app(settings=_settings_copy(), engine_registry=object(), session_factory=object())

        assert await bootstrap_job_types(app) is None

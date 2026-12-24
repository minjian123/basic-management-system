"""平台声明注册启动装配（Kiwi 3349）：开关早退、清单缺失 / 归属不一致拒启、无差异投影与真注册。

为什么允许「真注册」用例：平台自身声明是**平台自己的行**，启动钩子本就要在每次启动时对账；
用例用「真实清单 + 追加一条自造服务行」的临时副本驱动它，计划因此只多出这一条（不退役任何真实行），
收尾硬删自造行并重建投影。

同仓内建服务清单（`notification.toml`）随本钩子一并落地：断言因此包含「投影后能力不丢」——
修复前该清单只存在于装配期注入视图，注册投影一覆盖即消失（第 77 批）。

并行口径：**只有本文件的两条用例真跑注册**（其余用例用方法替换驱动控制流）——真注册会按「声明全集」
退役本产品未声明的行，多个 worker 同时跑会把对方的自造行当成待退役行。
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.exc import SQLAlchemyError

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.config import Settings, get_settings
from bms_core.core.exceptions import CatalogError
from bms_core.db.session import SessionFactory
from bms_core.registry.declarations import DeclarationPlan, record_from_wire
from bms_core.registry.products import load_product_manifest, local_manifest_paths
from bms_core.services.module_registry import collaboration_catalog_view
from bms_platform.domains.platform_registry.repositories.declaration_repository import DeclarationRepository
from bms_platform.domains.platform_registry.services import declaration_bootstrap as module
from bms_platform.domains.platform_registry.services.declaration_bootstrap import (
    bootstrap_platform_declarations,
    local_declaration_payloads,
    with_platform_services,
)
from bms_platform.domains.platform_registry.services.declaration_registry import DeclarationRegistryService
from tests_support.cases import PlatformDbCase
from tests_support.db_key_router import ExistingEngineRouter
from tests_support.platform_registry import (
    DeclarationKeys,
    declaration_keys,
    drop_declaration_module,
    plain_code,
    reproject_registry,
)
from tests_support.shared_access import shared_engine, shared_platform_url

pytestmark = [
    pytest.mark.kiwi_id(3349),
    pytest.mark.xdist_group("declaration-registry"),
]
"""声明注册用例自造产品会提交到共享库（错误码段位 / 域映射跨产品唯一），必须同组串行。"""


class _UnavailableRegistry:
    """取引擎即抛 `SQLAlchemyError` 的查表视图（构造「库未就绪」分支）。"""

    def is_sync_only(self, db_key: str) -> bool:
        """异步方言。"""
        del db_key
        return False

    async def get(self, db_key: str, *, read_only: bool = False) -> Any:
        """取引擎失败。

        Args:
            db_key: 库键。
            read_only: 是否只读。

        Raises:
            SQLAlchemyError: 恒失败。
        """
        del db_key, read_only
        raise SQLAlchemyError("库未就绪（用例注入）")


def _settings_copy(*, register_on_startup: bool, service: str = "platform") -> Settings:
    """取配置副本（只改副本，不动进程级配置）。

    Args:
        register_on_startup: 启动期是否注册声明。
        service: 服务标识。

    Returns:
        Settings: 配置副本。
    """
    copied = get_settings().model_copy(deep=True)
    copied.registry.register_on_startup = register_on_startup
    copied.app.service = service
    return copied


def _app(*, engine_registry: object, settings: Settings) -> Any:
    """构造只带钩子所读字段的轻量 app。

    Args:
        engine_registry: 引擎注册表（真引擎路由或失败视图）。
        settings: 配置副本。

    Returns:
        Any: 具备 `state` 的轻量对象。
    """
    return SimpleNamespace(
        state=SimpleNamespace(
            settings=settings,
            engine_registry=engine_registry,
            session_factory=SessionFactory(),
        )
    )


def _fixed_manifest(path: Path) -> Any:
    """构造「清单路径恒为给定文件」的路径解析函数（替换私有定位函数）。

    Args:
        path: 临时清单路径。

    Returns:
        Any: 签名为 `(service_key: str) -> Path` 的函数。
    """

    def _resolve(service_key: str) -> Path:
        """忽略服务键，恒返回临时清单。"""
        del service_key
        return path

    return _resolve


def _real_manifest_text() -> str:
    """取本仓平台清单原文。

    Returns:
        str: `deploy/registry/platform.toml` 文本。
    """
    return _platform_manifest().read_text(encoding="utf-8")


def _platform_manifest() -> Path:
    """定位本仓平台清单（与启动钩子同一入口）。

    Returns:
        Path: `deploy/registry/platform.toml`。
    """
    return next(path for path in local_manifest_paths() if path.name == "platform.toml")


def _extra_service_block(module_key: str) -> str:
    """构造追加到清单末尾的最小合法服务行。

    Args:
        module_key: 自造模块键（纯字母数字）。

    Returns:
        str: TOML 片段。
    """
    return (
        "\n[[services]]\n"
        f'module_key = "{module_key}"\n'
        f'service_key = "{module_key}"\n'
        'name = "探针服务"\n'
        f'table_prefix = "{module_key}_"\n'
        f'event_domain = "{module_key}"\n'
        "build_batch = 0\n"
        "tenant_base = false\n"
        # 清单解析会把服务行的 `product_key` 补成清单的归属产品，故只能是产品分组（平台自身产品）。
        'service_group = "product"\n'
    )


class _BootstrapCase(PlatformDbCase):
    """共享库真引擎、自造服务行清理与投影恢复。"""

    async def setup_layer(self) -> None:
        """前置：派生自造模块键并开共享库真引擎。"""
        await super().setup_layer()
        self.keys: DeclarationKeys = declaration_keys(self.ns.prefix)
        self.module_key = plain_code(self.ns.prefix, "boot")
        self._engine = shared_engine(shared_platform_url())

    async def cleanup_layer(self) -> None:
        """后置：硬删自造服务行、重建投影并释放引擎。"""
        await drop_declaration_module(self.session, module_key=self.module_key)
        await reproject_registry(self.session)
        await self._engine.dispose()
        await super().cleanup_layer()

    def router(self) -> ExistingEngineRouter:
        """库键 → 共享库真引擎的路由。

        Returns:
            ExistingEngineRouter: 路由适配器。
        """
        return ExistingEngineRouter(self._engine)


class TestEarlyReturn(_BootstrapCase):
    """开关关闭与清单读取失败。"""

    async def test_register_on_startup_disabled_returns_early(self) -> None:
        """`registry.register_on_startup=false` 直接返回（单测 / 单仓自检态）。"""
        app = _app(engine_registry=self.router(), settings=_settings_copy(register_on_startup=False))

        result = await bootstrap_platform_declarations(app)

        assert result is None

    async def test_missing_manifest_rejects(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """本仓清单缺失即拒启（平台自身声明无处可读）。"""

        def _raise(service_key: str) -> Path:
            """模拟清单查找失败。"""
            raise CatalogError(f"平台自身声明缺失：deploy/registry/{service_key}.toml")

        monkeypatch.setattr(module, "_platform_manifest_path", _raise)
        app = _app(engine_registry=self.router(), settings=_settings_copy(register_on_startup=True))

        with pytest.raises(CatalogError):
            await bootstrap_platform_declarations(app)

    async def test_manifest_locator_rejects_unknown_service(self) -> None:
        """清单定位函数：本仓找不到该服务清单即抛拒启级错误。"""
        with pytest.raises(CatalogError):
            module._platform_manifest_path("absent-service-probe")  # pyright: ignore[reportPrivateUsage]

    async def test_manifest_owner_mismatch_rejects(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        """清单归属与服务标识不一致即拒启。"""
        text = _real_manifest_text().replace('product_key = "platform"', 'product_key = "probeother"', 1)
        path = tmp_path / "platform.toml"
        path.write_text(text, encoding="utf-8")
        monkeypatch.setattr(module, "_platform_manifest_path", _fixed_manifest(path))
        app = _app(engine_registry=self.router(), settings=_settings_copy(register_on_startup=True))

        with pytest.raises(CatalogError) as excinfo:
            await bootstrap_platform_declarations(app)

        assert "归属" in str(excinfo.value)


class TestLocalPayloads(_BootstrapCase):
    """本仓自持清单发现：平台自身在前、同仓内建服务在后（只读本仓）。"""

    async def test_includes_sibling_manifest(self) -> None:
        """本仓内建服务清单随平台清单一并进入上报序列。

        演示声明 `demo.toml`（16-6 引入）同为本仓自持清单，一并被发现并按来源 `demo` 标记；
        来源隔离在选种阶段做，发现阶段不按来源过滤（否则 `--with-demo` 无声明可读）。
        """
        payloads = local_declaration_payloads("platform")
        by_key = {payload.product_key: payload for payload in payloads}

        assert payloads[0].product_key == "platform"
        assert set(by_key) == {"platform", "demo", "identity", "notification", "workflow", "open"}
        assert any(record.name == "notification.send" for record in by_key["notification"].collaborations)
        assert any(record.name == "workflow.workflow.instance-start" for record in by_key["workflow"].collaborations)

    async def test_skips_repeated_own_manifest(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """同一路径在发现结果里重复出现也只上报一次（按文件名排除自身）。"""
        own = _platform_manifest()
        monkeypatch.setattr(module, "local_manifest_paths", lambda: ConcurrentStableList((own, own)))

        payloads = local_declaration_payloads("platform")

        assert len(payloads) == 1
        assert payloads[0].product_key == "platform"


class TestNoDiff(_BootstrapCase):
    """无差异时按现状重建投影（不写库）。"""

    async def test_no_diff_projects_current_snapshot(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """计划为空：跳过写事务，直接按现状投影并返回。"""

        async def _empty_plan(self: DeclarationRegistryService, payload: object) -> tuple[Any, Any, Any]:
            """只读对账返回空计划 + 真实现状快照。"""
            del self, payload
            snapshot = await DeclarationRepository(session_holder[0]).load_snapshot()
            plan = DeclarationPlan()
            return plan, ConcurrentStableList(), snapshot

        session_holder = [self.session]
        monkeypatch.setattr(DeclarationRegistryService, "plan", _empty_plan)
        app = _app(engine_registry=self.router(), settings=_settings_copy(register_on_startup=True))

        result = await bootstrap_platform_declarations(app)

        assert result is None


class TestRealRegistration(_BootstrapCase):
    """真注册：清单副本只多一条自造服务行。"""

    async def test_registers_extra_service_row(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        """真注册把自造服务行写进 `sys_module`（真实声明不变、不退役任何行）。"""
        text = _real_manifest_text() + _extra_service_block(self.module_key)
        path = tmp_path / "platform.toml"
        path.write_text(text, encoding="utf-8")
        monkeypatch.setattr(module, "_platform_manifest_path", _fixed_manifest(path))
        app = _app(engine_registry=self.router(), settings=_settings_copy(register_on_startup=True))

        await bootstrap_platform_declarations(app)

        snapshot = await DeclarationRepository(self.session).load_snapshot()
        assert snapshot.owner_of("services", self.module_key) == "platform"

    async def test_registers_local_manifest_capabilities(self) -> None:
        """本仓内建服务清单的能力真落库，投影后目录不再丢这两条（第 77 批修复点）。

        修复前的现场：`notification.send` / `notification.read` 只在装配期清单注入的进程视图里，
        注册投影按库内快照整表重建后从目录消失，随后授权同步把它们判成「声明已移除」并置 disabled。
        这里先按库内现状投影一次（等价于启动期投影），再跑钩子，断言库内与目录都有这两条。
        """
        await reproject_registry(self.session)
        app = _app(engine_registry=self.router(), settings=_settings_copy(register_on_startup=True))

        await bootstrap_platform_declarations(app)

        snapshot = await DeclarationRepository(self.session).load_snapshot()
        persisted = {record.name for record in snapshot.of("collaborations")}
        assert {"notification.send", "notification.read"}.issubset(persisted)
        assert snapshot.owner_of("collaborations", "notification.send") == "notification"
        visible = {record.name for record in collaboration_catalog_view()}
        assert {"notification.send", "notification.read"}.issubset(visible)

    async def test_contention_makes_plan_empty_inside_write_scope(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """读门判有差异、进门后现状已被别的实例写完：计划转空即不再重复写。"""
        calls: ConcurrentStableList[str] = ConcurrentStableList()

        async def _two_stage_plan(self: DeclarationRegistryService, payload: object) -> tuple[Any, Any, Any]:
            """首次调用返回有差异的计划、其后恒返回空计划（并给真实现状快照）。"""
            del self
            snapshot = await DeclarationRepository(session_holder[0]).load_snapshot()
            first = not calls
            calls.add(str(getattr(payload, "product_key", "")))
            if first:
                plan = DeclarationPlan(created=ConcurrentStableDict({"services": ConcurrentStableList(("probe",))}))
            else:
                plan = DeclarationPlan()
            return plan, ConcurrentStableList(), snapshot

        session_holder = [self.session]
        monkeypatch.setattr(DeclarationRegistryService, "plan", _two_stage_plan)
        app = _app(engine_registry=self.router(), settings=_settings_copy(register_on_startup=True))

        result = await bootstrap_platform_declarations(app)

        assert result is None

    async def test_catalog_error_propagates_unchanged(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """对账阶段抛 `CatalogError` 原样上抛（已是拒启级错误）。"""

        async def _raises(self: DeclarationRegistryService, payload: object) -> tuple[Any, Any, Any]:
            """对账抛目录错误。"""
            del self, payload
            raise CatalogError("声明校验不过（用例注入）")

        monkeypatch.setattr(DeclarationRegistryService, "plan", _raises)
        app = _app(engine_registry=self.router(), settings=_settings_copy(register_on_startup=True))

        with pytest.raises(CatalogError) as excinfo:
            await bootstrap_platform_declarations(app)

        assert "声明校验不过" in str(excinfo.value)

    async def test_unexpected_error_wrapped(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """非目录类异常包装成 `CatalogError`（启动链只认一种失败类型）。"""

        async def _raises(self: DeclarationRegistryService, payload: object) -> tuple[Any, Any, Any]:
            """对账抛普通异常。"""
            del self, payload
            raise RuntimeError("装配异常（用例注入）")

        monkeypatch.setattr(DeclarationRegistryService, "plan", _raises)
        app = _app(engine_registry=self.router(), settings=_settings_copy(register_on_startup=True))

        with pytest.raises(CatalogError) as excinfo:
            await bootstrap_platform_declarations(app)

        assert "RuntimeError" in str(excinfo.value)

    async def test_database_unavailable_rejects(self) -> None:
        """库未就绪（SQLAlchemyError）即拒启，错误信息标注原因。"""
        app = _app(engine_registry=_UnavailableRegistry(), settings=_settings_copy(register_on_startup=True))

        with pytest.raises(CatalogError) as excinfo:
            await bootstrap_platform_declarations(app)

        assert "库未就绪" in str(excinfo.value)


class TestPlatformServicesMerge(_BootstrapCase):
    """`with_platform_services`：只并入平台自身服务行。"""

    async def test_merges_platform_rows_only(self) -> None:
        """平台行（`product_key` 为空）全部并入，产品行不代声明，清单服务行保序在前。"""
        manifest = load_product_manifest(_platform_manifest())
        payload = module.from_manifest(manifest)

        merged = with_platform_services(payload)

        keys = [record.module_key for record in merged.services]
        assert len(keys) == len(set(keys)), "并入后不应有重复模块键"
        assert all(record.product_key is None for record in merged.services), "产品行应由产品自己声明"
        assert merged.product_key == payload.product_key
        assert merged.service_key == payload.service_key
        assert set(record.module_key for record in payload.services).issubset(set(keys))

    async def test_skips_service_rows_already_merged(self) -> None:
        """清单里重复声明了平台自身服务行时跳过（不产生重复模块键）。"""
        manifest = load_product_manifest(_platform_manifest())
        payload = module.from_manifest(manifest)
        baseline = with_platform_services(payload)
        platform_row = next(record for record in baseline.services if record.product_key is None)
        duplicated = replace(
            payload,
            services=ConcurrentStableFrozenList((platform_row, *payload.services)),
        )

        merged = with_platform_services(duplicated)

        keys = [record.module_key for record in merged.services]
        assert keys.count(platform_row.module_key) == 1
        assert len(keys) == len(baseline.services)

    async def test_keeps_resource_types(self) -> None:
        """第十类声明（作用域资源类型）原样保留：重建载荷时漏传等于静默丢掉整段声明。"""
        manifest = load_product_manifest(_platform_manifest())
        payload = module.from_manifest(manifest)
        resource_type = record_from_wire(
            "resource_types",
            ConcurrentStableDict(
                {
                    "resource_type_key": "probe.resource",
                    "name": "探针资源",
                    "name_pattern": "^[a-z]+$",
                    "max_length": 64,
                    "retention_days": 30,
                    "removal_policy": "archive",
                    "product_key": "platform",
                }
            ),
        )
        extended = replace(payload, resource_types=ConcurrentStableFrozenList((resource_type,)))

        merged = with_platform_services(extended)

        assert list(merged.resource_types) == [resource_type]

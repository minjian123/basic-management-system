"""测试基类体系（《测试规范》14.4）：根系 → 能力层 → 服务中间层 → 用例。

口径（与《后端开发规范》「后端基座体系」同构）：

- **根系** `Case`：唯一生命周期（`asyncSetUp` / `asyncTearDown`）、命名空间、分层记录、通用断言；
- **能力层** `DbCase` / `ApiCase` / `FlowCase`：每层只解决一类横切职责（库 / 应用客户端 / 多应用编排）；
- **服务中间层**（在产品仓 `tests_support` 继承本根系）：`PlatformCase` / `IdentityCase` 等，
  承载该服务专属方法（建用户 / 授角色 / 登录 / 发事件），用例只写业务意图与断言；
- **用例层**：只声明差异（`config` / 额外 `requires`），不碰资源与生命周期。

资源归属（与夹具的边界）：

- 业务资源（库会话 / 应用 / 客户端 / 身份 / 参数）**一律由基类持有**，是 `self.xxx` 属性；
- 夹具只递 pytest 内建工具（`tmp_path` / `capsys` / `monkeypatch` / `caplog`），由唯一驱动夹具
  （`bms_core.testing.case.drive_case`）塞进实例；
- 基座不 import 产品仓：身份 / 参数 / 库地址等实现经 `register_case_providers` 注册（与
  「能力基类 + 注册表 + 配置选择」同构），产品仓在 `tests_support` 里注册一次。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.testing.assertions import assert_error, assert_no_error
from bms_core.testing.logs import assert_logged, log_events
from bms_core.testing.namespace import Namespace, prefix_for
from bms_core.testing.output import CliResult, assert_output, run_cli, stdout_text

__all__ = [
    "ApiCase",
    "Case",
    "CaseProviders",
    "DbCase",
    "FlowCase",
    "UnitCase",
    "drive_case",
    "get_case_providers",
    "register_case_providers",
    "reset_case_providers",
]


@dataclass(frozen=True)
class CaseProviders:
    """产品仓注入的实现（基座不依赖产品代码）。

    Attributes:
        db_url: 按 `db_kind` 取库连接串（`platform` / `tenant` / 其它自有库）。
        identity: 按身份名授权（`system_admin` / `security_admin` / 空串表示不放行）。
        config: 临时系统参数的上下文（覆盖态 + 版本递增 + 收尾还原）。
    """

    db_url: Callable[[str], str]
    """`db_kind` → 连接串。"""

    identity: Callable[[str], Awaitable[None]]
    """身份名 → 授权协程（含权限快照失效）。"""

    config: Callable[[ConcurrentStableFrozenDict[str, object]], Any]
    """参数字典 → 上下文管理器（`async with`）。"""

    headers: Callable[[], ConcurrentStableFrozenDict[str, str]]
    """认证头（客户端建好后统一注入；身份由 `identity` 决定）。"""

    service_url: Callable[[str], str] | None = None
    """服务键 → 全局已启动系统真实 HTTP 基址（运行清单读取）。"""

    db_url_for: Callable[[str, str], str] | None = None
    """（`db_kind`, 租户编码）→ 生产拓扑测试库连接串（优先于 `db_url`）。"""


_case_providers: CaseProviders | None = None


def register_case_providers(providers: CaseProviders) -> None:
    """注册产品仓实现（进程内一次；重复注册以最后一次为准，便于用例复位）。

    Args:
        providers: 实现集合。
    """
    global _case_providers
    _case_providers = providers


def get_case_providers() -> CaseProviders | None:
    """取当前已注册实现（未接线返回 None）。

    Returns:
        CaseProviders | None: 当前实现。
    """
    return _case_providers


def reset_case_providers() -> None:
    """清除已注册实现（用例隔离用：测试注入假实现后必须复位，否则影响同进程其它用例）。"""
    global _case_providers
    _case_providers = None


def _providers() -> CaseProviders:
    """取已注册实现。

    Returns:
        CaseProviders: 实现集合。

    Raises:
        RuntimeError: 未注册（测试基座未接线，属配置错误，不静默降级）。
    """
    if _case_providers is None:
        raise RuntimeError("测试基类未接线：请先在 tests_support 调用 register_case_providers()")
    return _case_providers


class Case:
    """测试基类总根：声明 + 生命周期。

    Attributes:
        nodeid: 当前用例标识（驱动夹具注入）。
        tmp_path: 用例级临时目录（pytest 内建工具，驱动夹具注入）。
        capsys: 输出捕获（pytest 内建工具，驱动夹具注入）。
        monkeypatch: 补丁工具（pytest 内建工具，驱动夹具注入）。
        ns: 本用例命名空间。
        db: 本用例的库会话（`db_kind` 非空时）。
        app: 装配态应用（`service_key` 非空时）。
        client: ASGI 客户端（同 `app`）。
        layers: 装配分层记录（出问题时定位到「哪一层设了什么」）。
    """

    db_kind: str | None = None
    """库类型：`None` 不取库；`platform` / `tenant` / `archive`。"""

    db_tenant_code: str = "demo"
    """租户编码（`db_kind=tenant` 时定位该服务租户库；缺省演示租户）。"""

    service_key: str | None = None
    """服务键（经全局运行清单取真实 HTTP 基址建客户端）。"""

    identity: str | None = None
    """身份：`system_admin` / `security_admin` / `None`。"""

    config: ConcurrentStableFrozenDict[str, object] = ConcurrentStableFrozenDict()
    """临时系统参数（覆盖态生效，收尾还原）。"""

    requires: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList()
    """额外前置（服务中间层按需消费，基类只做记录）。"""

    nodeid: str = ""
    tmp_path: Path | None = None
    capsys: Any = None
    monkeypatch: Any = None

    db: Any = None
    app: Any = None
    client: httpx.AsyncClient | None = None

    async def asyncSetUp(self) -> None:
        """唯一前置：命名空间 → 库 → 应用 → 身份 → 参数 → 子类钩子。"""
        self.layers: ConcurrentStableList[str] = ConcurrentStableList()
        self._stack = AsyncExitStack()
        self.ns = Namespace(prefix_for(self.nodeid))
        self.layers.add(f"ns={self.ns.prefix}")
        await self._apply_db()
        await self._apply_app()
        await self._apply_identity()
        await self._apply_config()
        await self.setup_layer()

    async def asyncTearDown(self) -> None:
        """唯一后置：先断言不变量，再清理，最后反序释放（异常不吞）。"""
        try:
            await self.assert_invariants()
        finally:
            try:
                await self.cleanup_layer()
            finally:
                await self._stack.__aexit__(None, None, None)

    async def setup_layer(self) -> None:
        """子类可覆写的分层装配（**必须** `await super().setup_layer()`）。"""

    async def assert_invariants(self) -> None:
        """子类可覆写的不变量断言（失败即红，清理仍执行）。"""

    async def cleanup_layer(self) -> None:
        """子类可覆写的清理（在释放资源之前执行）。"""

    @property
    def workdir(self) -> Path:
        """用例临时目录（驱动夹具已注入；未注入属装配错误，不静默回落当前目录）。

        为什么单独给访问器：`tmp_path` 在驱动前是 `None`（未装配态），用例层却总要一个确定的
        `Path`——直接读可空字段会让每条用例都写一次判空或强转；这里把「未装配」变成显式报错。

        Returns:
            Path: 本用例的临时目录。

        Raises:
            RuntimeError: 未经驱动夹具装配（`tmp_path` 未注入）。
        """
        if self.tmp_path is None:
            raise RuntimeError("用例未装配：tmp_path 未注入（应由 case_lifecycle 驱动）")
        return self.tmp_path

    def assert_error(
        self,
        target: Any,
        *,
        code: int | None = None,
        status: int | None = None,
        message: str | None = None,
    ) -> None:
        """断言错误三形态（异常 / 响应 / JSON 字典）。

        Args:
            target: 异常实例 / 响应对象 / 已解析字典。
            code: 期望业务错误码。
            status: 期望 HTTP 状态码。
            message: 期望消息片段。
        """
        assert_error(target, code=code, status=status, message=message)

    def assert_no_error(self, target: Any) -> None:
        """断言目标不是错误（响应 2xx 且业务码为 0 / 缺失）。

        Args:
            target: 响应对象或已解析字典。
        """
        assert_no_error(target)

    def log_events(self, source: Any) -> ConcurrentStableList[ConcurrentStableDict[str, object]]:
        """解析日志事件（capsys / caplog / 文本）。

        Args:
            source: 日志来源。

        Returns:
            ConcurrentStableList[ConcurrentStableDict[str, object]]: 事件列表。
        """
        return log_events(source)

    def assert_logged(self, source: Any, *, event: str, level: str | None = None, **fields: object) -> None:
        """断言存在匹配的日志事件。

        Args:
            source: 日志来源。
            event: 事件名。
            level: 级别（大小写不敏感）。
            **fields: 字段子集。
        """
        assert_logged(source, event=event, level=level, **fields)

    def stdout_text(self, capsys: Any) -> str:
        """读取标准输出（读取即清空）。

        Args:
            capsys: pytest 捕获夹具。

        Returns:
            str: 标准输出。
        """
        return stdout_text(capsys)

    def assert_output(self, capsys: Any, *, contains: str = "", not_contains: str = "") -> None:
        """断言捕获输出包含 / 不包含片段。

        Args:
            capsys: pytest 捕获夹具。
            contains: 必须包含的片段。
            not_contains: 不得包含的片段。
        """
        assert_output(capsys, contains=contains, not_contains=not_contains)

    def run_cli(self, *args: str, cwd: Path | None = None) -> CliResult:
        """执行 CLI 并返回结果（退出码 + 输出）。

        Args:
            *args: 解释器参数。
            cwd: 工作目录。

        Returns:
            CliResult: 结果。
        """
        return run_cli(*args, cwd=cwd)

    async def _apply_db(self) -> None:
        """按 `db_kind` 开会话并登记分层（引擎随栈释放）。"""
        if not self.db_kind:
            return
        from bms_core.db.sqlite import create_async_engine
        from bms_core.testing.transaction import write_session

        providers = _providers()
        if providers.db_url_for is not None:
            url = providers.db_url_for(self.db_kind, self.db_tenant_code)
        else:
            url = providers.db_url(self.db_kind)
        engine = create_async_engine(url)
        self._stack.push_async_callback(engine.dispose)
        self.db = await self._stack.enter_async_context(write_session(engine))
        self.layers.add(f"db={self.db_kind}")

    def service_base_url(self, service_key: str | None = None) -> str:
        """取服务真实 HTTP 基址（缺省当前用例 `service_key`）。

        Args:
            service_key: 服务键（None 取用例声明）。

        Returns:
            str: 真实服务基址。

        Raises:
            RuntimeError: 未声明服务键 / 服务地址接线缺失。
        """
        key = service_key or self.service_key
        if not key:
            raise RuntimeError("未声明 service_key：无法定位服务实例")
        providers = _providers()
        if providers.service_url is None:
            raise RuntimeError("测试基类未接线服务地址（CaseProviders.service_url 缺失）")
        return providers.service_url(key)

    def new_http(
        self,
        *,
        headers: Any = None,
        service_key: str | None = None,
        timeout: float = 30.0,
    ) -> httpx.AsyncClient:
        """按全局运行清单建真实 HTTP 客户端（不携带默认认证头，由调用方决定）。

        Args:
            headers: 额外请求头（None 不带认证头，用于匿名 / 自定义身份场景）。
            service_key: 目标服务键（None 取当前用例声明）。
            timeout: 请求超时（秒）。

        Returns:
            httpx.AsyncClient: 客户端（调用方负责关闭）。
        """
        return httpx.AsyncClient(base_url=self.service_base_url(service_key), headers=headers, timeout=timeout)

    async def _apply_app(self) -> None:
        """按 `service_key` 从全局运行清单取真实 HTTP 基址，建带认证头的客户端。"""
        if not self.service_key:
            return
        providers = _providers()
        base_url = self.service_base_url()
        client = await self._stack.enter_async_context(httpx.AsyncClient(base_url=base_url, timeout=30.0))
        client.headers.update(providers.headers())
        client.headers.setdefault("Accept-Language", "zh-CN")
        self.client = client
        self.layers.add(f"service={self.service_key}")

    async def _apply_identity(self) -> None:
        """按 `identity` 授权（授权与快照失效都在实现里）。"""
        if not self.identity:
            return
        await _providers().identity(self.identity)
        self.layers.add(f"identity={self.identity}")

    async def _apply_config(self) -> None:
        """按 `config` 声明设置临时参数（收尾自动还原）。"""
        if not self.config:
            return
        await self._stack.enter_async_context(_providers().config(self.config))
        self.layers.add(f"config={sorted(self.config)}")


class UnitCase(Case):
    """能力层：纯单元（无库、无应用）。"""


class DbCase(Case):
    """能力层：需要库会话（默认平台库；租户库由子类改 `db_kind`）。"""

    db_kind = "platform"


class ApiCase(Case):
    """能力层：需要装配态应用与 ASGI 客户端（`service_key` 由子类声明）。"""

    @property
    def http(self) -> httpx.AsyncClient:
        """ASGI 客户端（基类已建，`service_key` 为空时属配置错误）。

        Returns:
            httpx.AsyncClient: 客户端。

        Raises:
            RuntimeError: 未声明 `service_key`（拿不到应用与客户端）。
        """
        if self.client is None:
            raise RuntimeError("未声明 service_key：基类没有创建客户端，用例无法发请求")
        return self.client


class FlowCase(Case):
    """能力层：多服务编排（按运行清单逐个取服务真实 HTTP 基址）。"""

    def base_url(self, service_key: str) -> str:
        """取某服务真实 HTTP 基址。"""
        providers = _providers()
        if providers.service_url is None:
            raise RuntimeError("测试基类未接线服务地址（CaseProviders.service_url 缺失）")
        return providers.service_url(service_key)

    @property
    def system(self) -> Any:
        """运行中系统访问器（提供 `base_url` / `service_keys`）。"""
        providers = _providers()
        if providers.service_url is None:
            raise RuntimeError("测试基类未接线服务地址（CaseProviders.service_url 缺失）")

        class _SystemView:
            def base_url(self, service_key: str) -> str:
                return providers.service_url(service_key)  # type: ignore[misc]

        return _SystemView()


async def drive_case(case: Case, *, nodeid: str, tmp_path: Path, capsys: Any, monkeypatch: Any) -> None:
    """唯一驱动入口：注入 pytest 内建工具并跑基类生命周期。

    只由 `libs/bms_core/tests/conftest.py` 的 autouse 夹具调用；用例文件不得再写生命周期夹具。

    Args:
        case: 当前用例实例。
        nodeid: 用例标识。
        tmp_path: pytest 临时目录。
        capsys: pytest 输出捕获。
        monkeypatch: pytest 补丁工具。
    """
    case.nodeid = nodeid
    case.tmp_path = tmp_path
    case.capsys = capsys
    case.monkeypatch = monkeypatch
    await case.asyncSetUp()

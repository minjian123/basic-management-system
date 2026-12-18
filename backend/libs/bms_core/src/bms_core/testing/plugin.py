"""测试基座插件（测试体系）：夹具注册与全局测试宿主接线（15_07）。

加载方式有两种，按仓库形态选择：

- **bms 仓**：`addopts = "-p bms_testing_plugin"`（`backend/bms_testing_plugin.py`）——该启动插件
  在**最早**阶段启动覆盖率采集，再在 `pytest_configure` 里注册本模块；这样被测模块的「导入期执行行」
  也能被采集（测试体系）。
- **产品仓**：可直接 `-p bms_core.testing.plugin`（本模块）复用夹具；覆盖率采集时机由产品仓自管。

为什么不用各 conftest 写 `pytest_plugins`：pytest 7+ 禁止**非顶层 conftest** 声明
`pytest_plugins`，而本项目有 10 个测试根（每个工程一个 conftest），故统一由 `-p` 加载。

注意：`pytest_plugins` 在「由 `-p` 加载的插件模块」中**不会**再被处理（该机制只对 conftest 生效），
故这里的夹具必须显式导入到本模块命名空间，pytest 才会收集注册。

运行模型（15_07 详细设计 §2 / §3 / §6.2）：

- 需要系统的用例（`Case.service_key` / `FlowCase`）只经运行清单访问全局已启动系统；
  本插件不装配任何服务应用；
- 本地单文件 / 单节点 / 单进程且无外部宿主：收集到需系统用例时自动起停临时宿主；
- 已有外部运行清单（宿主 / 选测执行器 / 预检 / CI 提供）：只校验就绪，不启停；
- 纯单元 / 纯库用例不启动服务宿主；纯库用例按需经全局初始化通道确保生产库拓扑就绪。
"""

import os
import sys
from collections.abc import AsyncIterator, Iterable
from pathlib import Path
from typing import Any

import pytest

__all__ = ("case_lifecycle",)

_auto_host_run_id: str | None = None
"""本地兜底自动启动的宿主运行标识（会话结束停止用；None 表示未自动启动）。"""


def _ensure_selector_event_loop() -> None:
    """Windows 下把事件循环策略切成 Selector：psycopg 异步驱动不支持 ProactorEventLoop。

    Args:
        None: 无参数。
    """
    if sys.platform != "win32":
        return
    import asyncio
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        policy = asyncio.WindowsSelectorEventLoopPolicy()  # pyright: ignore[reportDeprecated]
        asyncio.set_event_loop_policy(policy)  # pyright: ignore[reportDeprecated]


def pytest_configure(config: pytest.Config) -> None:
    """测试会话配置：覆盖率入口守卫、Windows 事件循环、工程根与 basetemp 父目录。

    Args:
        config: pytest 配置对象。
    """
    from bms_core.core.id import id_generator
    from bms_core.testing.coverage_guard import assert_entrypoint
    from bms_core.testing.paths import configure_project_root

    assert_entrypoint(config)
    _ensure_selector_event_loop()
    id_generator.reconfigure(_worker_id_for_snowflake())
    # 共享测试库地址按工程 / 部署配置解析，不在用例 chdir 后漂移。
    configure_project_root(os.getcwd())
    basetemp = getattr(config.option, "basetemp", "") or ""
    if basetemp:
        os.makedirs(os.path.dirname(os.path.abspath(os.fspath(basetemp))), exist_ok=True)


def _worker_id_for_snowflake() -> int:
    """当前 pytest worker 的雪花 WorkerId（串行 0，xdist `gwN` → N+1）。

    Returns:
        int: WorkerId（0 ~ 2^40-1）。
    """
    from bms_core.core.id import MAX_WORKER_ID

    name = os.environ.get("PYTEST_XDIST_WORKER", "")
    index = int(name[2:]) + 1 if name.startswith("gw") and name[2:].isdigit() else 0
    return index % (MAX_WORKER_ID + 1)


def _is_xdist_worker(config: pytest.Config) -> bool:
    """当前进程是否 xdist worker（`config.workerinput` 由 xdist 在 worker 侧注入）。

    Args:
        config: pytest 配置对象。

    Returns:
        bool: worker 返回 True（控制器与单进程返回 False）。
    """
    return hasattr(config, "workerinput") or bool(os.environ.get("PYTEST_XDIST_WORKER"))


def _needs_system_class(cls: type[Any]) -> bool:
    """用例类是否依赖全局已启动系统。

    Args:
        cls: 用例类。

    Returns:
        bool: 依赖系统返回 True。
    """
    from bms_core.testing.case import Case, FlowCase

    return issubclass(cls, Case) and (bool(getattr(cls, "service_key", None)) or issubclass(cls, FlowCase))


def _case_needs_system(items: Iterable[pytest.Item]) -> bool:
    """收集到的用例中是否有依赖全局已启动系统的用例。

    Args:
        items: 收集到的用例集合。

    Returns:
        bool: 需要系统返回 True。
    """
    for item in items:
        cls = getattr(item, "cls", None)
        if isinstance(cls, type) and _needs_system_class(cls):
            return True
    return False


def _case_needs_db(items: Iterable[pytest.Item]) -> bool:
    """收集到的用例中是否有需要测试库的用例（纯 `DbCase` 等）。

    Args:
        items: 收集到的用例集合。

    Returns:
        bool: 需要库返回 True。
    """
    from bms_core.testing.case import Case

    for item in items:
        cls = getattr(item, "cls", None)
        if isinstance(cls, type) and issubclass(cls, Case) and bool(getattr(cls, "db_kind", None)):
            return True
    return False


def _ensure_external_manifest_ready(*, required: bool) -> None:
    """校验外部运行清单就绪（无外部宿主且无需系统时不报错）。

    Args:
        required: 是否必须存在清单。

    Raises:
        pytest.UsageError: 缺清单 / 清单过期 / 服务不健康。
    """
    raw = os.environ.get("BMS_TEST_SYSTEM_MANIFEST", "").strip()
    if not raw:
        if required:
            raise pytest.UsageError(
                "缺少全局已启动系统运行清单（BMS_TEST_SYSTEM_MANIFEST）：请先启动测试宿主："
                "python -m tests_support.test_system_host start"
            )
        return
    try:
        from tests_support.system_manifest import read_manifest, validate_manifest_ready

        manifest = read_manifest()
        unhealthy = validate_manifest_ready(manifest)
    except Exception as exc:
        raise pytest.UsageError(f"全局已启动系统不可用：{exc}；请执行 status / 重新 start") from exc
    if unhealthy:
        details = "；".join(f"{key}: {detail}" for key, detail in unhealthy.items())
        raise pytest.UsageError(f"全局已启动系统有服务不健康：{details}；请执行 status / stop 后重新 start")


def _ensure_databases_ready(items: Iterable[pytest.Item]) -> None:
    """纯库等需要库的会话按需经全局初始化通道确保生产库拓扑就绪（不启动服务宿主）。

    Args:
        items: 收集到的用例集合。

    Raises:
        pytest.UsageError: 初始化失败。
    """
    if not _case_needs_db(items):
        return
    from tests_support import system_init
    from tests_support.system_manifest import RUN_ID_ENV, new_run_id

    run_id = os.environ.get(RUN_ID_ENV, "").strip() or new_run_id()
    try:
        system_init.prepare_system_databases(run_id)
    except Exception as exc:
        raise pytest.UsageError(f"全局测试库初始化失败：{exc}") from exc


def _ensure_local_host_started() -> None:
    """本地单文件 / 单节点（单进程）无外部宿主时自动起停临时宿主。

    Raises:
        pytest.UsageError: 宿主启动失败。
    """
    global _auto_host_run_id
    try:
        from tests_support import test_system_host as host
        from tests_support.system_manifest import (
            MANIFEST_ENV,
            RUN_ID_ENV,
            SECRETS_ENV,
            default_manifest_path,
            secrets_path,
        )
    except ImportError as exc:
        raise pytest.UsageError(f"未找到测试宿主实现 tests_support.test_system_host：{exc}") from exc
    run_id = host.new_run_id()
    try:
        host.start_host(run_id=run_id, wait_seconds=120.0)
    except Exception as exc:
        raise pytest.UsageError(f"自动启动全局测试宿主失败：{exc}") from exc
    os.environ[MANIFEST_ENV] = str(default_manifest_path())
    os.environ[RUN_ID_ENV] = run_id
    os.environ[SECRETS_ENV] = str(secrets_path(run_id))
    _auto_host_run_id = run_id


def pytest_collection_modifyitems(
    config: pytest.Config,
    items: list[pytest.Item],  # bare-collections:allow - pytest 钩子签名（框架约定）
) -> None:
    """收集完成后的系统 / 库就绪校验与本地临时宿主兜底（15_07 系统模型）。

    Args:
        config: pytest 配置对象。
        items: 收集到的用例集合。
    """
    needs_system = _case_needs_system(items)
    if _is_xdist_worker(config):
        if needs_system:
            _ensure_external_manifest_ready(required=True)
        else:
            _ensure_external_manifest_ready(required=False)
    else:
        if needs_system and not os.environ.get("BMS_TEST_SYSTEM_MANIFEST", "").strip():
            _ensure_local_host_started()
        else:
            _ensure_external_manifest_ready(required=False)
    _ensure_databases_ready(items)


@pytest.hookimpl(tryfirst=True)
def pytest_sessionstart(session: pytest.Session) -> None:
    """会话开始（控制器侧，早于 worker 派生）：钉分组调度模式 + 本地 xdist 兜底宿主。

    Args:
        session: pytest 会话（取 config）。
    """
    session.config.option.dist = "loadgroup"
    # 本地 xdist 控制器兜底宿主（15_07 P5 确认保留）：engkit / CI 托管测试段会提前注入外部清单，
    # 由宿主生命周期启停并由此插件复用；本地直接 pytest 无外部宿主时仍由本分支起停临时宿主。
    # 默认 `-n auto` 下控制器提前起宿主的既有限制登记 P6 / 后续观察，不在 P5 改启动时机。
    if (
        not _is_xdist_worker(session.config)
        and not os.environ.get("BMS_TEST_SYSTEM_MANIFEST", "").strip()
        and not getattr(session.config.option, "collectonly", False)
        and getattr(session.config.option, "numprocesses", None) not in (None, 0, "0")
    ):
        _ensure_local_host_started()


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """会话结束：自动启动的临时宿主统一优雅停止（外部宿主不由本插件停）。

    Args:
        session: pytest 会话。
        exitstatus: 退出码。
    """
    del session, exitstatus
    global _auto_host_run_id
    if _auto_host_run_id is None:
        return
    run_id = _auto_host_run_id
    _auto_host_run_id = None
    try:
        from tests_support import test_system_host as host

        host.stop_host(timeout=30.0, flush_timeout=10.0)
    except Exception as exc:  # pragma: no cover - 收尾失败打印诊断，不改变已有退出码
        print(f"[bms_testing_plugin] 自动停止测试宿主失败（run_id={run_id}）：{type(exc).__name__}: {exc}")


@pytest.fixture(autouse=True)
async def case_lifecycle(  # pyright: ignore[reportUnusedFunction]
    request: pytest.FixtureRequest,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[None]:
    """测试基类唯一驱动入口：把 pytest 内建工具递进实例，并跑基类生命周期。

    用例文件不得再写装配 / 库 / 身份 / 参数夹具——那些由 `bms_core.testing.case.Case` 持有
    （《测试规范》14.4）。本夹具只做两件事：注入四个内建工具、按基类钩子跑前置与后置。

    Args:
        request: 夹具请求（取当前实例与 nodeid）。
        tmp_path: pytest 临时目录。
        capsys: pytest 输出捕获。
        monkeypatch: pytest 补丁工具。

    Yields:
        None: 用例运行期。
    """
    from bms_core.testing.case import Case, drive_case

    case = getattr(request, "instance", None)
    if not isinstance(case, Case):
        yield None
        return
    node: Any = request.node  # pyright: ignore[reportUnknownVariableType, reportUnknownMemberType]
    nodeid = str(getattr(node, "nodeid", ""))  # pyright: ignore[reportUnknownArgumentType]
    await drive_case(case, nodeid=nodeid, tmp_path=tmp_path, capsys=capsys, monkeypatch=monkeypatch)
    try:
        yield None
    finally:
        await case.asyncTearDown()

"""api 基座（Kiwi 2641）：指标端点、双探针、统一错误渲染、能力授权依赖。

为什么这层要测：四个「错一位就全站受影响」的点都在这里——
① `/readyz` 把停机摘流判错，滚动发布时新旧副本会同时被摘或同时收流量；
② 错误渲染的状态与业务码分离口径错，客户端分不清「重试有用」还是「重试无用」；
③ 数据库锁争用被当成主库故障，会把整个实例置只读（几分钟内所有写请求失败）；
④ 能力授权把网关代发票据当消费方，等于对所有经网关的调用方放开。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from sqlalchemy.exc import InterfaceError, OperationalError
from starlette.requests import Request

from bms_core.api import capability as capability_module
from bms_core.api import errors as errors_module
from bms_core.api.capability import require_capability, require_capability_or_service
from bms_core.api.errors import (
    METRIC_DB_LOCK_CONTENTION,
    METRIC_ERROR_CODE_UNKNOWN,
    METRIC_ERROR_CODE_UNRESOLVED,
    build_error_response,
    register_exception_handlers,
)
from bms_core.api.health import healthz, readyz
from bms_core.api.metrics import metrics as metrics_endpoint
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.context import current_request_id
from bms_core.core.exceptions import (
    AuthError,
    BizError,
    DatabaseUnavailableError,
    InternalError,
    ParamError,
    PermissionError,
)
from bms_core.core.service import ServiceIdentity
from bms_core.db.contention import RETRY_AFTER_SECONDS
from bms_core.health.base import HealthCheckReport, HealthCheckResult
from bms_core.health.checks import CATALOG_CHECK_KEY
from bms_core.metrics.base import BaseMetrics
from bms_core.oauth.verify import VerifiedToken
from bms_core.services.module_registry import ErrorCodeRecord
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2641)


class _Metrics(BaseMetrics):
    """指标器替身：记录打点，可按需让写入失败 / 返回渲染结果。"""

    def __init__(self, rendered: tuple[bytes, str] | None = None) -> None:
        """初始化。

        Args:
            rendered: `render()` 的返回值（None 表示占位实现）。
        """
        self.rendered = rendered
        self.counters = ConcurrentStableList[tuple[str, Any]]()
        self.gauges = ConcurrentStableList[tuple[str, float, Any]]()
        self.fail = False

    async def counter(self, name: str, *, value: float = 1.0, labels: Any = None) -> None:
        """记录计数器。

        Args:
            name: 指标名。
            value: 增量（未使用）。
            labels: 标签。

        Raises:
            RuntimeError: 置位失败开关时。
        """
        del value
        if self.fail:
            raise RuntimeError("metrics down")
        self.counters.add((name, labels))

    async def gauge(self, name: str, *, value: float, labels: Any = None) -> None:
        """记录仪表值。

        Args:
            name: 指标名。
            value: 值。
            labels: 标签。

        Raises:
            RuntimeError: 置位失败开关时。
        """
        if self.fail:
            raise RuntimeError("metrics down")
        self.gauges.add((name, value, labels))

    async def histogram(self, name: str, *, value: float, labels: Any = None) -> None:
        """记录直方图（本层不用）。

        Args:
            name: 指标名。
            value: 值。
            labels: 标签。
        """
        del name, value, labels

    def render(self) -> tuple[bytes, str] | None:
        """返回预置渲染结果。

        Returns:
            tuple[bytes, str] | None: 渲染结果。
        """
        return self.rendered


class _Registry:
    """健康检查注册表替身。"""

    def __init__(self, report: HealthCheckReport) -> None:
        """初始化。

        Args:
            report: 聚合报告。
        """
        self.report = report
        self.calls = 0

    async def aggregate(self) -> HealthCheckReport:
        """返回预置报告。

        Returns:
            HealthCheckReport: 聚合报告。
        """
        self.calls += 1
        return self.report


class _Translator:
    """翻译器替身：可配置译文与是否抛错。"""

    def __init__(self, text: str = "", *, error: Exception | None = None) -> None:
        """初始化。

        Args:
            text: 译文（空串表示未命中）。
            error: 抛出的异常。
        """
        self.text = text
        self.error = error
        self.locales = ConcurrentStableList[str | None]()

    def resolve_locale(self, accept_language: str | None) -> str:
        """记录并固定返回 `en-US`。

        Args:
            accept_language: 请求头值。

        Returns:
            str: 语言标识。
        """
        self.locales.add(accept_language)
        return "en-US"

    async def translate(self, key: str, *, locale: str) -> str:
        """返回预置译文。

        Args:
            key: 文案键。
            locale: 语言标识。

        Raises:
            Exception: 置位异常时。

        Returns:
            str: 译文。
        """
        del key, locale
        if self.error is not None:
            raise self.error
        return self.text


def _scope(
    *,
    app: object | None = None,
    headers: ConcurrentStableList[tuple[bytes, bytes]] | None = None,
    state: ConcurrentStableDict[str, object] | None = None,
    path: str = "/api/v1/demo",
    method: str = "GET",
) -> Any:
    """构造最小 ASGI 作用域。

    Args:
        app: `scope["app"]`。
        headers: 原始头列表。
        state: 请求态。
        path: 路径。
        method: 方法。

    Returns:
        Any: 作用域。
    """
    return ConcurrentStableDict(
        {
            "type": "http",
            "http_version": "1.1",
            "scheme": "http",
            "server": ("testserver", 80),
            "client": ("testclient", 50000),
            "root_path": "",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "method": method,
            "headers": headers if headers is not None else ConcurrentStableList(),
            "state": state if state is not None else ConcurrentStableDict(),
            "app": app if app is not None else SimpleNamespace(state=SimpleNamespace()),
        }
    )


def _record(
    *,
    code: int = 10001,
    http_status: int = 400,
    message_key: str = "error.param",
    description: str = "参数非法",
) -> ErrorCodeRecord:
    """构造错误码登记记录。

    Args:
        code: 错误码。
        http_status: 声明的 HTTP 状态。
        message_key: 文案键。
        description: 缺省描述。

    Returns:
        ErrorCodeRecord: 登记记录。
    """
    return ErrorCodeRecord(
        code=code,
        domain="platform",
        http_status=http_status,
        message_key=message_key,
        severity="warning",
        description=description,
        product_key="platform",
        segment="00",
    )


def _view(*records: ErrorCodeRecord) -> Any:
    """构造错误码合并视图替身。

    Args:
        *records: 登记记录。

    Returns:
        Any: 视图（带 `get`）。
    """
    table: ConcurrentStableDict[int, ErrorCodeRecord] = ConcurrentStableDict()
    for item in records:
        table.set(item.code, item)
    return table


def _resolver_for(item: Any) -> Any:
    """构造「恒返回给定翻译器」的解析替身（避免循环变量被闭包捕获）。

    Args:
        item: 翻译器替身。

    Returns:
        Any: 解析函数。
    """

    def _resolve(*args: object, **kwargs: object) -> Any:
        """忽略参数返回预置翻译器。

        Args:
            *args: 位置参数（未使用）。
            **kwargs: 关键字参数（未使用）。

        Returns:
            Any: 翻译器替身。
        """
        del args, kwargs
        return item

    return _resolve


def _handler(app: FastAPI, key: object) -> Any:
    """取已注册的异常处理器（FastAPI 的标注把异步处理器当同步，用例侧按 Any 调用）。

    Args:
        app: 应用实例。
        key: 异常类型。

    Returns:
        Any: 处理器。
    """
    return app.exception_handlers[key]


class TestMetricsEndpoint(UnitCase):
    """指标端点：占位实现 404、有渲染器时透出正文与媒体类型。"""

    async def test_returns_404_when_placeholder(self) -> None:
        """未装配指标器 / 非指标器实例 / 占位实现无渲染能力时一律 404。"""
        for holder in (None, object(), _Metrics(rendered=None)):
            state = SimpleNamespace() if holder is None else SimpleNamespace(metrics=holder)
            request = SimpleNamespace(app=SimpleNamespace(state=state))
            response = metrics_endpoint(cast("Any", request))
            assert response.status_code == 404

    async def test_renders_prometheus_body(self) -> None:
        """有渲染结果时按原媒体类型透出。"""
        state = SimpleNamespace(metrics=_Metrics(rendered=(b"bms_up 1\n", "text/plain; version=0.0.4")))
        request = SimpleNamespace(app=SimpleNamespace(state=state))
        response = metrics_endpoint(cast("Any", request))
        assert response.status_code == 200
        assert response.body == b"bms_up 1\n"
        assert response.media_type == "text/plain; version=0.0.4"


class TestHealthEndpoints(UnitCase):
    """双探针：存活恒 200；就绪按摘流 / 启动态 / 聚合结果三档。"""

    async def test_healthz_without_identity(self) -> None:
        """未接入运行时的最小应用只返回状态，不附加身份字段。"""
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
        assert healthz(cast("Any", request)) == {"status": "ok"}

    async def test_healthz_with_identity(self) -> None:
        """接入运行时后附加服务名与版本。"""
        identity = ServiceIdentity(name="platform", version="1.2.3")
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(service_identity=identity)))
        assert healthz(cast("Any", request)) == {"status": "ok", "service": "platform", "version": "1.2.3"}

    async def test_readyz_503_when_draining_or_not_started(self) -> None:
        """停机摘流或启动未完成即 503，且不查依赖（摘流后不再触发外部探测）。"""
        for state in (
            SimpleNamespace(draining=True, startup_complete=True),
            SimpleNamespace(draining=False, startup_complete=False),
        ):
            registry = _Registry(HealthCheckReport(ok=True))
            request = SimpleNamespace(app=SimpleNamespace(state=state))
            response = await readyz(cast("Any", request), cast("Any", registry))
            assert response.status_code == 503
            assert json.loads(response.body)["status"] == "down"
            assert registry.calls == 0

    async def test_readyz_reports_checks(self) -> None:
        """聚合未就绪 503、全部就绪 200，明细按检查项展开。"""
        report = HealthCheckReport(
            ok=False,
            checks=ConcurrentStableFrozenList(
                [
                    HealthCheckResult(name="database", ok=False, error="OperationalError"),
                    HealthCheckResult(name=CATALOG_CHECK_KEY, ok=True),
                ]
            ),
        )
        registry = _Registry(report)
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(startup_complete=True)))
        response = await readyz(cast("Any", request), cast("Any", registry))
        assert response.status_code == 503
        body = json.loads(response.body)
        assert body["status"] == "down"
        assert body["checks"]["database"] == {"ok": False, "error": "OperationalError"}

        registry.report = HealthCheckReport(ok=True, checks=ConcurrentStableFrozenList([]))
        response = await readyz(cast("Any", request), cast("Any", registry))
        assert response.status_code == 200
        assert json.loads(response.body)["status"] == "ok"

    async def test_readyz_records_dependency_metrics(self) -> None:
        """依赖项逐条记 `bms_dependency_up`；目录项另记降级指标（0 可达 / 1 降级）。"""
        report = HealthCheckReport(
            ok=True,
            checks=ConcurrentStableFrozenList(
                [
                    HealthCheckResult(name="database", ok=True),
                    HealthCheckResult(name=CATALOG_CHECK_KEY, ok=False, error="CatalogError"),
                ]
            ),
        )
        metrics = _Metrics()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(startup_complete=True, metrics=metrics)))
        await readyz(cast("Any", request), cast("Any", _Registry(report)))
        gauges = [(name, value) for name, value, _labels in metrics.gauges]
        assert ("bms_dependency_up", 1.0) in gauges
        assert ("bms_dependency_up", 0.0) in gauges
        assert ("bms_catalog_degraded", 1.0) in gauges

    async def test_readyz_survives_metrics_failure(self) -> None:
        """指标写入失败不影响就绪判定（绝不因打点把探针打挂）。"""
        metrics = _Metrics()
        metrics.fail = True
        report = HealthCheckReport(
            ok=True, checks=ConcurrentStableFrozenList([HealthCheckResult(name="database", ok=True)])
        )
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(startup_complete=True, metrics=metrics)))
        response = await readyz(cast("Any", request), cast("Any", _Registry(report)))
        assert response.status_code == 200


class TestErrorRendering(UnitCase):
    """统一错误渲染：请求 id 回退、响应头、视图命中与未命中、文案分档。"""

    async def test_request_id_fallback_order(self) -> None:
        """`X-Request-Id` 头 > 请求态 > 上下文 > 新生成。"""
        header_scope = _scope(
            headers=ConcurrentStableList([(b"x-request-id", b"from-header")]),
            state=ConcurrentStableDict({"request_id": "from-state"}),
        )
        assert errors_module._request_id(header_scope) == "from-header"

        state_scope = _scope(state=ConcurrentStableDict({"request_id": "from-state"}))
        assert errors_module._request_id(state_scope) == "from-state"

        token = current_request_id.set("from-context")
        try:
            assert errors_module._request_id(_scope()) == "from-context"
        finally:
            current_request_id.reset(token)

        generated = errors_module._request_id(_scope())
        assert isinstance(generated, str) and len(generated) == 36

    async def test_render_writes_headers(self) -> None:
        """响应回写请求 id；给了重试秒数即写 `Retry-After`；请求态有链路 id 即写链路头。"""
        scope = _scope(state=ConcurrentStableDict({"trace_id": "trace-1", "request_id": "req-1"}))
        response = errors_module._render(503, errors_module.ApiResponse(code=10006), scope, retry_after=3)
        assert response.status_code == 503
        assert response.headers["X-Request-Id"] == "req-1"
        assert response.headers["Retry-After"] == "3"
        assert response.headers["X-Trace-Id"] == "trace-1"

    async def test_unknown_code_keeps_exception_status(self) -> None:
        """视图未命中：保留异常自带状态与文案，记错误日志与未登记码指标（不兜底 500）。"""
        metrics = _Metrics()
        self.monkeypatch.setattr(errors_module, "error_code_view", lambda: _view())
        scope = _scope(app=SimpleNamespace(state=SimpleNamespace(metrics=metrics)))
        error = ParamError("自定义提示")
        response = await build_error_response(scope, error)
        # 视图未命中：状态保留异常自带值（业务失败统一 200，不兜底 500）
        assert response.status_code == error.http_status
        body = json.loads(response.body)
        assert (body["code"], body["message"]) == (error.code, "自定义提示")
        assert [name for name, _labels in metrics.counters] == [METRIC_ERROR_CODE_UNKNOWN]

    async def test_unknown_code_without_message_uses_key(self) -> None:
        """视图未命中且异常没给文案时按 `error.{code}` 兜底文案键。"""
        self.monkeypatch.setattr(errors_module, "error_code_view", lambda: _view())
        scope = _scope()
        response = await build_error_response(scope, ParamError())
        assert json.loads(response.body)["message"] == "error.10001"

    async def test_declared_status_wins(self) -> None:
        """视图命中：状态以声明为准（异常自带值不一致只告警，暴露声明漂移）。"""
        self.monkeypatch.setattr(errors_module, "error_code_view", lambda: _view(_record(http_status=422)))
        response = await build_error_response(_scope(), ParamError("显式文案"))
        assert response.status_code == 422
        assert json.loads(response.body)["message"] == "显式文案"

    async def test_placeholder_translator_outputs_key(self) -> None:
        """占位翻译器期直接输出文案键（不告警、不计缺失指标）。"""
        metrics = _Metrics()
        self.monkeypatch.setattr(errors_module, "error_code_view", lambda: _view(_record(message_key="error.param")))
        app = SimpleNamespace(state=SimpleNamespace(metrics=metrics, settings=SimpleNamespace(translator=None)))
        response = await build_error_response(_scope(app=app), ParamError())
        assert json.loads(response.body)["message"] == "error.param"
        assert not len(metrics.counters)

    async def test_real_translator_returns_message(self) -> None:
        """真实翻译器命中译文即用译文。"""
        translator = _Translator("参数不合法")
        self.monkeypatch.setattr(errors_module, "error_code_view", lambda: _view(_record()))
        self.monkeypatch.setattr(errors_module, "resolve_plugin", lambda *args, **kwargs: translator)
        settings = SimpleNamespace(translator=SimpleNamespace(provider="file"))
        app = SimpleNamespace(state=SimpleNamespace(settings=settings))
        scope = _scope(
            app=app,
            headers=ConcurrentStableList([(b"accept-language", b"en-US")]),
        )
        response = await build_error_response(scope, ParamError())
        assert json.loads(response.body)["message"] == "参数不合法"
        assert translator.locales == ConcurrentStableList(["en-US"])

    async def test_missing_message_falls_back_to_description(self) -> None:
        """译文缺失（空串 / 抛错 / 与键相同）时回退描述，并记告警与缺失指标。"""

        for translator in (_Translator(""), _Translator("error.param"), _Translator(error=RuntimeError("boom"))):
            metrics = _Metrics()
            self.monkeypatch.setattr(errors_module, "error_code_view", lambda: _view(_record()))
            self.monkeypatch.setattr(errors_module, "resolve_plugin", _resolver_for(translator))
            settings = SimpleNamespace(translator=SimpleNamespace(provider="file"))
            app = SimpleNamespace(state=SimpleNamespace(settings=settings, metrics=metrics))
            response = await build_error_response(_scope(app=app), ParamError())
            assert json.loads(response.body)["message"] == "参数非法"
            assert [name for name, _labels in metrics.counters] == [METRIC_ERROR_CODE_UNRESOLVED]

    async def test_error_mapper_provider_applied(self) -> None:
        """配置了产品码覆盖实现时先经覆盖（无该段即原样返回）。"""
        seen = ConcurrentStableList[str]()
        self.monkeypatch.setattr(errors_module, "error_code_view", lambda: _view())

        def _apply(exc: BizError, provider: str) -> BizError:
            """记录实现名并原样返回。

            Args:
                exc: 业务异常。
                provider: 实现名。

            Returns:
                BizError: 原异常。
            """
            seen.add(provider)
            return exc

        self.monkeypatch.setattr(errors_module, "apply_error_mapper", _apply)
        settings = SimpleNamespace(error_mapper=SimpleNamespace(provider="product"))
        await build_error_response(_scope(app=SimpleNamespace(state=SimpleNamespace(settings=settings))), ParamError())
        await build_error_response(_scope(), ParamError())
        assert seen == ConcurrentStableList(["product", ""])


class TestExceptionHandlers(UnitCase):
    """全局异常处理器：注册齐全，数据库异常按争用与故障分流。"""

    async def test_registers_all_handlers(self) -> None:
        """业务异常 / 参数校验 / 未捕获 / 两类数据库异常各一个处理器。"""
        app = FastAPI()
        register_exception_handlers(app)
        registered = app.exception_handlers
        for key in (BizError, RequestValidationError, Exception, OperationalError, InterfaceError):
            assert key in registered

    async def test_biz_error_handler_renders(self) -> None:
        """业务异常处理器走单点渲染（视图补全状态与文案）。"""
        self.monkeypatch.setattr(errors_module, "error_code_view", lambda: _view())
        app = FastAPI()
        register_exception_handlers(app)
        handler = _handler(app, BizError)
        response = await handler(Request(_scope(app=app)), ParamError("入口拦截"))
        assert response.status_code == ParamError().http_status
        assert json.loads(response.body)["message"] == "入口拦截"

    async def test_validation_error_becomes_param_error(self) -> None:
        """参数校验失败按参数异常渲染（状态与码由单点决定）。"""
        self.monkeypatch.setattr(errors_module, "error_code_view", lambda: _view())
        app = FastAPI()
        register_exception_handlers(app)
        handler = _handler(app, RequestValidationError)
        request = Request(_scope(app=app))
        response = await handler(request, RequestValidationError([]))
        assert response.status_code == ParamError().http_status
        assert json.loads(response.body)["code"] == ParamError().code

    async def test_contention_branch_does_not_degrade(self) -> None:
        """锁争用：503 + Retry-After，**不**置只读降级（重试即可恢复）。"""

        class _Health:
            """主库健康替身（记录降级调用）。"""

            def __init__(self) -> None:
                """初始化记录。"""
                self.degraded = ConcurrentStableList[str]()

            def mark_degraded(self, db_key: str) -> None:
                """记录降级。

                Args:
                    db_key: 数据源键。
                """
                self.degraded.add(db_key)

        health = _Health()
        metrics = _Metrics()
        unavailable = DatabaseUnavailableError()
        self.monkeypatch.setattr(
            errors_module, "error_code_view", lambda: _view(_record(code=unavailable.code, http_status=503))
        )
        self.monkeypatch.setattr(errors_module, "contention_driver", lambda exc: "postgresql")
        self.monkeypatch.setattr(errors_module, "PrimaryHealth", _Health)
        app = FastAPI()
        register_exception_handlers(app)
        # 装配态由请求侧只读提供（不写应用壳的 state）
        holder = SimpleNamespace(state=SimpleNamespace(primary_health=health, metrics=metrics))
        handler = _handler(app, OperationalError)
        response = await handler(Request(_scope(app=holder)), OperationalError("stmt", {}, Exception("deadlock")))
        assert response.status_code == 503
        assert response.headers["Retry-After"] == str(RETRY_AFTER_SECONDS)
        assert not len(health.degraded)
        assert [name for name, _labels in metrics.counters] == [METRIC_DB_LOCK_CONTENTION]

    async def test_failure_branch_marks_degraded(self) -> None:
        """非争用故障：置主库降级（写操作随即被拒），状态 503 无重试头。"""

        class _Health:
            """主库健康替身（记录降级调用）。"""

            def __init__(self) -> None:
                """初始化记录。"""
                self.degraded = ConcurrentStableList[str]()

            def mark_degraded(self, db_key: str) -> None:
                """记录降级。

                Args:
                    db_key: 数据源键。
                """
                self.degraded.add(db_key)

        health = _Health()
        self.monkeypatch.setattr(errors_module, "error_code_view", lambda: _view())
        self.monkeypatch.setattr(errors_module, "contention_driver", lambda exc: None)
        self.monkeypatch.setattr(errors_module, "PrimaryHealth", _Health)
        app = FastAPI()
        register_exception_handlers(app)
        holder = SimpleNamespace(state=SimpleNamespace(primary_health=health))
        handler = _handler(app, OperationalError)
        response = await handler(Request(_scope(app=holder)), OperationalError("stmt", {}, Exception("gone")))
        assert response.status_code == 503
        assert "Retry-After" not in response.headers
        assert len(health.degraded) == 1

    async def test_failure_without_health_skips_degrade(self) -> None:
        """未装配主库健康实例时不置降级（最小应用 / 单测壳），仍返回 503。"""
        self.monkeypatch.setattr(errors_module, "contention_driver", lambda exc: None)
        unavailable = DatabaseUnavailableError()
        self.monkeypatch.setattr(
            errors_module, "error_code_view", lambda: _view(_record(code=unavailable.code, http_status=503))
        )
        app = FastAPI()
        register_exception_handlers(app)
        handler = _handler(app, OperationalError)
        response = await handler(Request(_scope(app=app)), OperationalError("stmt", {}, Exception("gone")))
        assert response.status_code == 503

    async def test_uncaught_without_trace_state(self) -> None:
        """请求态没有链路 id / 请求 id 时日志字段只留路径与方法（不写空值）。"""
        self.monkeypatch.setattr(errors_module, "error_code_view", lambda: _view())
        app = FastAPI()
        register_exception_handlers(app)
        handler = _handler(app, Exception)
        response = await handler(Request(_scope(app=app)), RuntimeError("boom"))
        assert response.status_code == 500

    async def test_uncaught_becomes_500(self) -> None:
        """未捕获异常 → 500 统一响应（不暴露堆栈），带上链路与请求 id 字段。"""
        self.monkeypatch.setattr(errors_module, "error_code_view", lambda: _view())
        app = FastAPI()
        register_exception_handlers(app)
        handler = _handler(app, Exception)
        scope = _scope(app=app, state=ConcurrentStableDict({"trace_id": "t-1", "request_id": "r-1"}))
        response = await handler(Request(scope), RuntimeError("boom"))
        assert response.status_code == 500
        assert json.loads(response.body)["code"] == InternalError().code


class TestCapabilityDependency(UnitCase):
    """能力授权依赖：凭证链四道拦截 + 域归属 + 分配判定。"""

    def _verifier(self, token: VerifiedToken | None = None) -> Any:
        """构造校验器替身。

        Args:
            token: 返回的令牌声明（None 表示用默认服务声明）。

        Returns:
            Any: 校验器。
        """

        class _Verifier:
            """令牌校验器替身。"""

            def __init__(self) -> None:
                """初始化记录。"""
                self.calls = ConcurrentStableList[tuple[str, str]]()

            async def verify(self, raw: str, *, audience: str) -> VerifiedToken:
                """记录调用并返回预置声明。

                Args:
                    raw: 令牌。
                    audience: 受众。

                Returns:
                    VerifiedToken: 预置声明。
                """
                self.calls.add((raw, audience))
                return token if token is not None else VerifiedToken(subject="demo", service="demo")

        return _Verifier()

    async def test_requires_bearer_token(self) -> None:
        """缺失 / 非 Bearer / 空令牌一律认证失败（不进校验器）。"""
        verifier = self._verifier()
        dependency = require_capability("msg.send")
        for header in (None, "Basic abc", "Bearer   "):
            with pytest.raises(AuthError):
                await dependency(cast("Any", verifier), cast("Any", _Metrics()), authorization=header)
        assert not len(verifier.calls)

    async def test_rejects_token_without_service(self) -> None:
        """服务 JWT 缺签发方标识即认证失败。"""
        verifier = self._verifier(VerifiedToken(subject="demo", service=""))
        with pytest.raises(AuthError, match="缺少签发方标识"):
            await require_capability("msg.send")(
                cast("Any", verifier), cast("Any", _Metrics()), authorization="Bearer t"
            )

    async def test_rejects_gateway_ticket(self) -> None:
        """网关代发的票据不得作为能力消费方（否则经网关的调用方全部放开）。"""
        verifier = self._verifier(VerifiedToken(subject="gateway", service="gateway"))
        with pytest.raises(PermissionError, match="网关代发"):
            await require_capability("msg.send")(
                cast("Any", verifier), cast("Any", _Metrics()), authorization="Bearer t"
            )

    async def test_domain_attribution_denied(self) -> None:
        """域归属判定拒即拒（第一道），不再走到分配判定。"""
        verifier = self._verifier()
        touched = ConcurrentStableList[str]()

        def _deny(capability: str, domains: Any, *, consumer: str) -> str:
            """恒拒。

            Args:
                capability: 能力名。
                domains: 调用方声明的域。
                consumer: 调用方标识。

            Returns:
                str: 不返回。

            Raises:
                PermissionError: 恒抛。
            """
            del domains, consumer
            raise PermissionError(f"域未启用：{capability}")

        async def _access(*args: Any, **kwargs: Any) -> None:
            """记录分配判定被调用。

            Args:
                *args: 位置参数。
                **kwargs: 关键字参数。
            """
            del args, kwargs
            touched.add("access")

        self.monkeypatch.setattr(capability_module, "check_domain_attribution", _deny)
        self.monkeypatch.setattr(capability_module, "check_capability_access", _access)
        with pytest.raises(PermissionError, match="域未启用"):
            await require_capability("msg.send")(
                cast("Any", verifier), cast("Any", _Metrics()), authorization="Bearer t"
            )
        assert not len(touched)

    async def test_allows_when_authorised(self) -> None:
        """域归属与分配都通过即返回令牌声明。"""
        verifier = self._verifier()
        touched = ConcurrentStableList[tuple[str, str]]()

        async def _access(capability: str, consumer: str, *, metrics: Any) -> None:
            """记录分配判定入参。

            Args:
                capability: 能力名。
                consumer: 调用方标识。
                metrics: 指标器。
            """
            del metrics
            touched.add((capability, consumer))

        self.monkeypatch.setattr(capability_module, "check_domain_attribution", lambda *a, **k: "messaging")
        self.monkeypatch.setattr(capability_module, "check_capability_access", _access)
        verified = await require_capability("msg.send")(
            cast("Any", verifier), cast("Any", _Metrics()), authorization="Bearer t"
        )
        assert verified.service == "demo"
        assert touched == ConcurrentStableList([("msg.send", "demo")])

    async def test_or_service_whitelist_short_circuits(self) -> None:
        """白名单内的平台内部服务直接放行（不参与能力分配）。"""
        verifier = self._verifier(VerifiedToken(subject="platform", service="platform"))
        touched = ConcurrentStableList[str]()

        async def _access(*args: Any, **kwargs: Any) -> None:
            """记录分配判定被调用。

            Args:
                *args: 位置参数。
                **kwargs: 关键字参数。
            """
            del args, kwargs
            touched.add("access")

        self.monkeypatch.setattr(capability_module, "check_capability_access", _access)
        verified = await require_capability_or_service("config.read", "platform")(
            cast("Any", verifier), cast("Any", _Metrics()), authorization="Bearer t"
        )
        assert verified.service == "platform"
        assert not len(touched)

    async def test_or_service_falls_back_to_capability(self) -> None:
        """不在白名单即按能力分配判定。"""
        verifier = self._verifier()
        touched = ConcurrentStableList[str]()

        async def _access(capability: str, consumer: str, *, metrics: Any) -> None:
            """记录分配判定入参。

            Args:
                capability: 能力名。
                consumer: 调用方标识。
                metrics: 指标器。
            """
            del metrics
            touched.add(capability)

        self.monkeypatch.setattr(capability_module, "check_domain_attribution", lambda *a, **k: "config")
        self.monkeypatch.setattr(capability_module, "check_capability_access", _access)
        await require_capability_or_service("config.read", "platform")(
            cast("Any", verifier), cast("Any", _Metrics()), authorization="Bearer t"
        )
        assert touched == ConcurrentStableList(["config.read"])

    async def test_or_service_rejects_token_without_service(self) -> None:
        """复合依赖同样要求服务 JWT 带签发方标识。"""
        verifier = self._verifier(VerifiedToken(subject="demo", service=""))
        with pytest.raises(AuthError, match="缺少签发方标识"):
            await require_capability_or_service("config.read", "platform")(
                cast("Any", verifier), cast("Any", _Metrics()), authorization="Bearer t"
            )

    async def test_or_service_rejects_gateway_and_missing_token(self) -> None:
        """复合依赖同样拦网关票据与缺失凭证。"""
        gateway = self._verifier(VerifiedToken(subject="gateway", service="gateway"))
        dependency = require_capability_or_service("config.read", "platform")
        with pytest.raises(AuthError):
            await dependency(cast("Any", gateway), cast("Any", _Metrics()), authorization=None)
        with pytest.raises(PermissionError, match="网关代发"):
            await dependency(cast("Any", gateway), cast("Any", _Metrics()), authorization="Bearer t")

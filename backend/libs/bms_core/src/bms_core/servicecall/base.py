"""服务间通信能力域：同步调用契约（服务间只经公开契约调用 + 显式超时 / 重试 / 熔断 / 限流）。

- `ServiceCallPolicy`：调用韧性策略（超时 / 最大重试 / 重试状态码 / 指数退避 / 熔断开关 / 限流规则）。
- `ServiceRequest`：服务间调用请求（目标服务 + 方法 + 公开契约路径 + 查询 / 头 / 体 + 策略）。
- `ServiceResponse`：调用响应（状态码 / 头 / 字节体 + `payload()` 解析）。
- `BaseServiceClient`：能力域中间层契约（`key = plugin_key = "service_client"`）——异步 `call`。
- `validate_service_request`：公开契约边界校验——目标服务须按**目标权威**判定（业务调用看本应用服务目录，
  台账寻址看已持久化台账）、路径须属内部公开面（`/api/v1`）且策略合法，否则抛 `ParamError`
  （10001，不发起调用）。
- `build_service_url`：按基址模板（默认 Compose DNS `http://{service}:8000`）拼装目标地址。
- `service_dependency`：熔断 / 降级依赖标识（`service:<服务标识>`）。
- `get_service_client`：依赖注入提供者（应用级单例；公共依赖经 `app/api/deps.py` 统一导出）。

口径：基座只承载**调用封装与韧性判定**、不接管业务降级路径；失败时经 `BaseFallbackPolicy` 给出动作、
随 `ServiceUnavailableError`（10007）的 `data` 回传，调用方按动作处理。服务间调用**不经网关**（东西向直连）。
"""

import json
from abc import ABC, abstractmethod
from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import cast
from urllib.parse import urlencode

from fastapi import FastAPI, Request

from bms_core.api.base import API_PREFIX
from bms_core.core.concurrent import (
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.config import Settings
from bms_core.core.exceptions import ParamError
from bms_core.core.objects import BaseHttpResponseContract, BaseValueObject
from bms_core.core.plugin import DEFAULT_CONTRACT_VERSION, NULL_PLUGIN_NAME, BasePluggable, resolve_plugin
from bms_core.core.service_endpoints import (
    register_service_endpoints,
    reset_service_endpoints,
    service_base_url,
)
from bms_core.ratelimit.base import RateLimitRule, build_rate_limit_key
from bms_core.services.module_registry import ModuleRecord
from bms_core.services.service_contract import service_enabled

__all__ = [
    "AUTHORIZATION_HEADER",
    "DEFAULT_BASE_URL_TEMPLATE",
    "DEFAULT_CALL_TIMEOUT",
    "DEFAULT_MAX_RETRIES",
    "DEFAULT_RETRY_BACKOFF",
    "DEFAULT_RETRY_STATUSES",
    "SERVICE_CALL_DEPENDENCY_PREFIX",
    "SERVICE_CLIENT_OPTION_BASE_URL",
    "BaseServiceClient",
    "ServiceCallPolicy",
    "ServiceRequest",
    "ServiceResponse",
    "ServiceTargetAuthority",
    "build_service_url",
    "get_service_client",
    "register_service_endpoints",
    "reset_service_endpoints",
    "resolve_rate_limit_key",
    "service_base_url",
    "service_dependency",
    "validate_service_request",
]

DEFAULT_CALL_TIMEOUT = 5.0
"""默认调用超时（秒）；服务间调用宜快速失败，短于外部出站默认超时。"""
DEFAULT_MAX_RETRIES = 2
"""默认最大重试次数（不含首次；共 3 次尝试）。"""

DEFAULT_RETRY_BACKOFF = 0.1
"""默认重试退避基数（秒，指数退避：`base * 2 ** 尝试序号`；0 表示不等待）。"""

DEFAULT_RETRY_STATUSES: ConcurrentStableList[int] = ConcurrentStableList((429, 500, 502, 503, 504))
"""默认可重试的响应状态码（下游瞬时故障）。"""

DEFAULT_BASE_URL_TEMPLATE = "http://{service}:8000"
"""默认基址模板（Compose DNS 服务名 + 每服务端口；迁 K8s 平移为 Service 名）。"""

SERVICE_CLIENT_OPTION_BASE_URL = "base_url_template"
"""基址模板配置键（`[service_client].options.base_url_template`）。"""

SERVICE_CLIENT_OPTION_ATTACH_TOKEN = "attach_service_token"
"""出站附加服务 JWT 开关配置键（`[service_client].options.attach_service_token`；默认 False）。"""

SERVICE_CALL_DEPENDENCY_PREFIX = "service:"
"""熔断 / 降级依赖标识前缀（`service:<服务标识>`，供 `BaseCircuitBreaker` / `BaseFallbackPolicy`）。"""

AUTHORIZATION_HEADER = "authorization"
"""授权头（小写）：出站**一律剥离入站值**，需要时改附基座自签服务 JWT。

归位在本模块（07B `06_01` 步 2）：`http` 与 `msg` 两个实现都要做同一件事，定义在任一实现
模块里都会让另一个实现反向 import。
"""


def service_dependency(service: str) -> str:
    """熔断 / 降级依赖标识（`service:<服务标识>`）。

    Args:
        service: 目标服务标识。

    Returns:
        str: 依赖标识。
    """
    return f"{SERVICE_CALL_DEPENDENCY_PREFIX}{service}"


@dataclass(frozen=True)
class ServiceCallPolicy(BaseValueObject):
    """调用韧性策略：超时 / 重试 / 熔断 / 限流（逐调用覆盖，缺省取本类默认值）。"""

    timeout: float = DEFAULT_CALL_TIMEOUT
    """显式超时（秒）。"""

    max_retries: int = DEFAULT_MAX_RETRIES
    """最大重试次数（不含首次；0 表示不重试）。"""

    retry_statuses: ConcurrentStableFrozenList[int] = field(
        default_factory=lambda: ConcurrentStableFrozenList[int](DEFAULT_RETRY_STATUSES)
    )
    """命中即重试的响应状态码（重试耗尽仍命中则按服务不可用处理）。"""

    retry_backoff: float = DEFAULT_RETRY_BACKOFF
    """重试退避基数（秒，指数退避；0 表示不等待）。"""

    circuit_breaker: bool = True
    """是否启用熔断（复用 `BaseCircuitBreaker`，依赖名 `service:<key>`）。"""

    rate_limit: RateLimitRule | None = None
    """调用侧限流规则（None 表示不限流；超限抛 `RateLimitError` 10005）。"""

    rate_limit_key: str | None = None
    """限流 key（None 时按维度 `service` + 目标服务生成）。"""

    scopes: ConcurrentStableFrozenList[str] = field(default_factory=lambda: ConcurrentStableFrozenList[str]())
    """出站服务 JWT 所需 scope（开启 `attach_service_token` 时作为签发 scope 来源）。"""


class ServiceTargetAuthority(StrEnum):
    """目标服务的合法性来源（`ServiceRequest.target_authority`）。

    两个取值不是「校验强弱」，而是**两种不同的权威**：

    - `DECLARED`（缺省）：业务调用——目标必须在本应用服务目录（装载注册后的快照）中登记且启用；
    - `LEDGER`：台账寻址——目标键来自**已持久化的基础设施台账**（如 TM 的 `txn_global_branch.service`），
      由基础设施驱动使用；目录校验跳过，**公开契约面 / 方法 / 基址 / 策略校验照旧**。

    `LEDGER` 不是「任意目标皆可」：目标键在写入台账时已由写入方契约校验（非空 / 唯一 / 长度），
    台账即该键的权威来源；业务侧一律不得使用本取值。
    """

    DECLARED = "declared"
    """业务调用：按本应用服务目录校验目标是否登记启用。"""

    LEDGER = "ledger"
    """台账寻址：目标键来自已持久化的基础设施台账（TM 分支驱动专用）。"""


@dataclass(frozen=True)
class ServiceRequest(BaseValueObject):
    """服务间同步调用请求。"""

    service: str
    """目标服务标识（须在服务目录登记启用）。"""

    method: str
    """HTTP 方法（GET / POST / ...）。"""

    path: str
    """目标路径（须以内部公开面 `/api/v1` 开头）。"""

    base_url: str | None = None
    """显式目标基址（能力寻址第二段解析结果；None 表示按 `service` + 基址模板派生）。

    07C `02_02`：拆分拓扑下部署单元与服务标识不再同名，地址须随单元走；消费方仍不拼地址，
    一律由 `build_capability_request` 从 `CapabilityTarget.base_url` 填入。
    """

    local: bool = False
    """目标是否在本进程（能力寻址第二段的 `mode=local`）。

    True 且应用已登记本地 ASGI（`BaseServiceClient.bind_local_app`）时，调用**不经网络**、
    直接进入本应用的 ASGI 栈（保留路径 / 中间件 / 鉴权语义）；未登记本地应用时按普通 HTTP
    发出（自调用本服务，行为与改造前一致）。由 `build_capability_request` 按解析结果填入，
    消费方不自行设置。
    """

    query: ConcurrentStableFrozenDict[str, str] | None = None
    """查询参数（可选）。"""

    headers: ConcurrentStableFrozenDict[str, str] | None = None
    """请求头（可选；出站一律剥离入站 `Authorization`，服务 JWT 由客户端按开关签发附上）。"""

    json_body: ConcurrentStableFrozenDict[str, object] | None = None
    """JSON 请求体（可选；与 `content` 二选一）。"""

    content: bytes | None = None
    """原始请求体（可选；与 `json_body` 二选一）。"""

    tenant_id: str | None = None
    """调用方租户主键（雪花 id 十进制字符串；可选；开启 `attach_service_token` 时随服务 JWT 的
    `tenant_id` claim 传递，供目标服务经边缘信任解析租户库）。"""

    policy: ServiceCallPolicy = field(default_factory=ServiceCallPolicy)
    """调用韧性策略。"""

    target_authority: ServiceTargetAuthority = ServiceTargetAuthority.DECLARED
    """目标服务的合法性来源（缺省业务调用；台账寻址只用于基础设施驱动，见 `ServiceTargetAuthority`）。"""


@dataclass(frozen=True)
class ServiceResponse(BaseHttpResponseContract):
    """服务间同步调用响应（非 2xx 原样返回，由调用方判定）。"""

    status_code: int
    """HTTP 状态码。"""

    headers: ConcurrentStableFrozenDict[str, str] = field(default_factory=ConcurrentStableFrozenDict[str, str])
    """响应头。"""

    content: bytes = b""
    """响应体字节。"""

    def payload(self) -> object | None:
        """解析响应体为 JSON（空体 / 非 JSON 返回 None）。

        Returns:
            object | None: 解析结果；不可解析返回 None。
        """
        if not self.content:
            return None
        try:
            return json.loads(self.content)
        except json.JSONDecodeError, UnicodeDecodeError:
            return None


def validate_service_request(request: ServiceRequest, *, records: Iterable[ModuleRecord] | None = None) -> None:
    """校验调用请求落在公开契约面且策略合法（越界即拒，不发起调用）。

    目标服务按 `request.target_authority` 判定：`DECLARED`（缺省）须在本应用服务目录登记启用；
    `LEDGER` 由基础设施按已持久化台账寻址，跳过目录校验（其余边界照旧）。空目标一律拒——
    任何权威下都无从寻址。

    Args:
        request: 调用请求。
        records: 应用装配视图（装载注册后的服务目录快照；缺省 `SERVICE_CATALOG`）。

    Raises:
        ParamError: 目标服务未登记启用、路径非 `/api/v1` 公开面、方法为空或策略非法（10001）。
    """
    if not request.service:
        raise ParamError(f"服务间调用目标未登记或未启用：{request.service!r}")
    if request.target_authority is not ServiceTargetAuthority.LEDGER and not service_enabled(
        request.service, records=records
    ):
        raise ParamError(f"服务间调用目标未登记或未启用：{request.service!r}")
    if request.path != API_PREFIX and not request.path.startswith(f"{API_PREFIX}/"):
        raise ParamError(f"服务间调用只经公开契约路径（{API_PREFIX}）：{request.path!r}")
    if not request.method:
        raise ParamError("服务间调用缺少 HTTP 方法")
    if request.base_url is not None and not _is_http_base(request.base_url):
        raise ParamError(f"服务间调用显式基址须为 http(s) 地址：{request.base_url!r}")
    if request.policy.timeout <= 0:
        raise ParamError(f"服务间调用超时须为正数：{request.policy.timeout!r}")
    if request.policy.max_retries < 0:
        raise ParamError(f"服务间调用最大重试次数不得为负：{request.policy.max_retries!r}")


def _is_http_base(base_url: str) -> bool:
    """校验显式基址是否为 http(s) 地址。

    Args:
        base_url: 显式基址。

    Returns:
        bool: `http://` 或 `https://` 开头为 True。
    """
    return base_url.startswith("http://") or base_url.startswith("https://")


def build_service_url(request: ServiceRequest, base_url_template: str = DEFAULT_BASE_URL_TEMPLATE) -> str:
    """按基址拼装目标地址（含查询串）。

    基址取「显式基址 → 已登记端点覆盖 → 基址模板派生」三段（显式基址来自能力寻址第二段；
    覆盖见 `bms_core.core.service_endpoints`；容器部署无覆盖、按模板走 Compose DNS，
    本机裸跑由开发脚本注入覆盖）。

    Args:
        request: 调用请求。
        base_url_template: 基址模板（占位 `{service}`；未给显式基址且无覆盖时生效）。

    Returns:
        str: 目标地址（`{基址}{path}`，附查询串）。
    """
    base = request.base_url.rstrip("/") if request.base_url else service_base_url(request.service, base_url_template)
    url = f"{base}{request.path}"
    if request.query:
        url = f"{url}?{urlencode(request.query)}"
    return url


class BaseServiceClient(BasePluggable, ABC):
    """服务间同步调用契约：统一 `call`（韧性由实现内部处理）。"""

    key: str = "service_client"
    plugin_key: str = "service_client"
    plugin_name: str = NULL_PLUGIN_NAME
    contract_version: str = DEFAULT_CONTRACT_VERSION

    def bind_local_app(self, app: FastAPI) -> None:
        """登记本进程应用（供 `mode=local` 的调用直连本应用 ASGI 栈）。

        缺省空实现：不实现直调的客户端照旧走网络（自调用本服务），行为与改造前一致；
        `HttpServiceClient` 覆盖本方法以启用进程内直调。重复登记以后者为准（同进程多应用
        装配时，最近装配的应用生效）。

        Args:
            app: 应用实例。
        """
        del app

    @abstractmethod
    async def call(self, request: ServiceRequest) -> ServiceResponse:
        """发起服务间同步调用。

        Args:
            request: 调用请求。

        Returns:
            ServiceResponse: 调用响应（非 2xx 原样返回）。

        Raises:
            ParamError: 目标服务 / 路径 / 策略非法（10001）。
            RateLimitError: 调用侧限流超限（10005）。
            ServiceUnavailableError: 下游不可达 / 超时 / 重试耗尽 / 熔断断开（10007）。
        """


def get_service_client(request: Request) -> BaseServiceClient:
    """取应用级服务间调用客户端（依赖注入提供者）。

    Args:
        request: 应用请求（取装配 settings）。

    Returns:
        BaseServiceClient: 应用装配的服务间调用实例。
    """
    settings = cast("Settings", request.app.state.settings)
    return cast(
        "BaseServiceClient",
        resolve_plugin(
            "service_client",
            settings.service_client.provider,
            expected_version=BaseServiceClient.contract_version,
        ),
    )


def _default_rate_limit_key(request: ServiceRequest) -> str:
    """调用侧限流 key（未显式给出时按维度 `service` + 目标服务生成）。

    Args:
        request: 调用请求。

    Returns:
        str: 限流 key。
    """
    return build_rate_limit_key(dimension="service", target=request.service)


def resolve_rate_limit_key(request: ServiceRequest) -> str:
    """解析调用侧限流 key（显式优先，缺省按目标服务）。

    Args:
        request: 调用请求。

    Returns:
        str: 限流 key。
    """
    return request.policy.rate_limit_key or _default_rate_limit_key(request)

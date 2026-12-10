"""参与端点可达性探测：只回答「路由与进程是否还在」，不参与协议驱动。

口径（本任务详设 §4.1）：

- **不带业务令牌**：携带令牌会把「鉴权失败」混进可达性结论；无令牌时 404 = 路由未挂载、
  401 / 403 = 路由存在（FastAPI 未匹配路由先返回 404，路由级鉴权在匹配后才执行）。
- **单次、短超时**：探测是人工处置前的现场取证，不值得重试；超时归「不确定」。
- **只判两类**：HTTP 404、连接阶段失败（`httpx.ConnectError`，含拒绝连接 / 域名不可解析）；
  其余一律「端点存在」或「不确定」，交人继续查。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import StrEnum

import httpx

from bms_core.core.concurrent import ConcurrentStableFrozenDict
from bms_core.core.objects import BaseFrameworkObject, BaseValueObject
from bms_core.servicecall.base import DEFAULT_BASE_URL_TEMPLATE, ServiceRequest, build_service_url
from bms_txn.domains.txn.services.driver import BRANCHES_PATH

__all__ = [
    "DEFAULT_PROBE_TIMEOUT",
    "BranchEndpointProbe",
    "EndpointVerdict",
    "HttpEndpointProbe",
    "ProbeResult",
]

DEFAULT_PROBE_TIMEOUT = 3.0
"""探测超时（秒）：人工处置前的现场取证，短超时避免批量拖长。"""


class EndpointVerdict(StrEnum):
    """探测结论（三态：只把「不存在」作为判定依据）。"""

    MISSING = "missing"
    """端点明确不存在（HTTP 404 / 连接失败）。"""

    PRESENT = "present"
    """端点存在（路由已匹配；不代表协议动作能成功）。"""

    UNKNOWN = "unknown"
    """不确定（超时 / 其它传输异常），不参与判定。"""


@dataclass(frozen=True)
class ProbeResult(BaseValueObject):
    """单次探测结果（值对象）。"""

    verdict: EndpointVerdict
    """探测结论。"""

    detail: str
    """判据明细（写台账用：`HTTP 404` / `连接失败：…`）。"""

    status_code: int | None = None
    """HTTP 状态码（连接阶段失败为空）。"""


class BranchEndpointProbe(BaseFrameworkObject, ABC):
    """参与端点探测端口（用例注入替身，生产走 `HttpEndpointProbe`）。"""

    @abstractmethod
    async def probe(self, *, service: str, db_key: str, xid: str) -> ProbeResult:
        """探测某分支的参与端点是否可达。

        Args:
            service: 参与方服务键。
            db_key: 不透明库键（原样透传到查询串）。
            xid: 分支事务标识。

        Returns:
            ProbeResult: 探测结论。
        """

    async def aclose(self) -> None:
        """释放探测资源（缺省空操作）。"""


class HttpEndpointProbe(BranchEndpointProbe):
    """HTTP 探测实现：无令牌 GET 分支状态端点，按状态码 / 传输异常分类。"""

    def __init__(
        self,
        *,
        base_url_template: str = DEFAULT_BASE_URL_TEMPLATE,
        timeout: float = DEFAULT_PROBE_TIMEOUT,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """初始化。

        Args:
            base_url_template: 服务基址模板（占位 `{service}`；与生产服务间调用同源）。
            timeout: 单次探测超时（秒）。
            transport: httpx 传输（用例注入 `MockTransport`；缺省真实网络）。
        """
        self._base_url_template = base_url_template
        self._client = httpx.AsyncClient(timeout=timeout, transport=transport)

    async def aclose(self) -> None:
        """释放 httpx 连接（幂等）。"""
        await self._client.aclose()

    async def probe(self, *, service: str, db_key: str, xid: str) -> ProbeResult:
        """无令牌 GET `GET /api/v1/txn/branches/{xid}?db_key=...` 并分类。

        Args:
            service: 参与方服务键。
            db_key: 不透明库键。
            xid: 分支事务标识。

        Returns:
            ProbeResult: 探测结论。

        Raises:
            Exception: 非 httpx 传输异常不吞（由命令按失败退出，不参与判定）。
        """
        request = ServiceRequest(
            service=service,
            method="GET",
            path=f"{BRANCHES_PATH}/{xid}",
            query=ConcurrentStableFrozenDict({"db_key": db_key}),
        )
        url = build_service_url(request, self._base_url_template)
        try:
            response = await self._client.get(url)
        except httpx.ConnectError as exc:
            return ProbeResult(EndpointVerdict.MISSING, f"连接失败：{exc}")
        except httpx.TimeoutException as exc:
            return ProbeResult(EndpointVerdict.UNKNOWN, f"探测超时：{exc}")
        except httpx.HTTPError as exc:
            return ProbeResult(EndpointVerdict.UNKNOWN, f"传输异常：{exc}")
        return _classify(response)


def _classify(response: httpx.Response) -> ProbeResult:
    """按响应状态码分类（只有 404 算不存在）。

    判据口径：`missing` 只报**原始判据**（`HTTP 404`），「端点不存在」的结论措辞由结论层
    （`heuristic._branch_conclusion`）统一拼接，避免两层各自表述造成 `端点不存在（端点不存在（HTTP 404））`；
    `present` / `unknown` 的判据只出现在「未判定」语境、不会再被加前缀，故仍自带语义。

    Args:
        response: 探测响应。

    Returns:
        ProbeResult: 探测结论。
    """
    status = response.status_code
    if status == 404:
        return ProbeResult(EndpointVerdict.MISSING, "HTTP 404", status)
    if 200 <= status < 300:
        return ProbeResult(EndpointVerdict.PRESENT, f"端点存在（HTTP {status}）", status)
    if status in (401, 403):
        return ProbeResult(EndpointVerdict.PRESENT, f"端点存在（HTTP {status}，鉴权拒绝）", status)
    return ProbeResult(EndpointVerdict.PRESENT, f"端点存在（HTTP {status}）", status)

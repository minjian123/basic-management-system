"""非 platform 服务用例基类（服务中间层）：search / ai / report / file（第 78 批新建）。

为什么单独一个文件：`cases.py` 已承载 platform 的十二个中间层类（1,300+ 行），而 B4 还要为其余
八个服务各加一层；两簇分文件后各自只读自己那份，避免单文件继续膨胀（2026-12-03 第 78 批拍板）。

分层沿用《测试规范》14.4：根系 `Case` → 能力层 `ApiCase` / `DbCase` → **本文件的服务中间层** →
用例层。服务中间层只声明该服务的默认前提（`service_key` / `db_kind`）与专属造数入口：

- `SearchCase` / `AiCase` / `ReportCase` / `FileCase`：装配态应用 + 带认证头的 ASGI 客户端；
- `ReportDbCase` / `FileDbCase`：租户库会话（两个服务的表都在租户库）；
- `ReportSessionCase` / `FileSessionCase`：库会话 + 应用客户端（先造数、再经端点验证）。

身份：测试隔离把 `[permission].provider` 置空（回落 null 占位，恒放行），故本层**不声明
`identity`**——`require_auth` 只要求有效用户令牌，由 `case_providers.headers` 统一注入。
"""

from __future__ import annotations

from typing import Any, cast

import httpx

from bms_core.db.session import DbSession
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.testing import ApiCase, DbCase, UnitCase

__all__ = [
    "AiCase",
    "FileCase",
    "FileDbCase",
    "FileSessionCase",
    "ReportCase",
    "ReportDbCase",
    "ReportSessionCase",
    "SearchCase",
    "ServiceDbCase",
    "ServiceUnitCase",
]


def _http_of(case: ApiCase | DbCase) -> httpx.AsyncClient:
    """取用例的带认证头客户端（未装配即报错）。

    Args:
        case: 已装配的用例实例。

    Returns:
        httpx.AsyncClient: 客户端。

    Raises:
        RuntimeError: 未声明 `service_key`（基类没有创建客户端）。
    """
    if case.client is None:
        raise RuntimeError("未声明 service_key：基类没有创建客户端，用例无法发请求")
    return case.client


class _Naming:
    """命名空间派生助手（各服务中间层共用，避免每层重写一遍）。"""

    ns: Any

    def slug(self, suffix: str) -> str:
        """按命名空间派生白名单形态的业务键（文件名 / 单据键）。

        Args:
            suffix: 业务后缀（小写字母 / 数字 / 下划线）。

        Returns:
            str: `{前缀}_{后缀}`（全小写）。
        """
        return f"{self.ns.prefix}_{suffix}".replace("-", "_").lower()

    def user_id(self) -> int:
        """本用例的测试用户主键（按命名空间派生，避免与他人撞行）。

        Returns:
            int: 用户主键（雪花量级的十进制整数）。
        """
        return int(self.ns.prefix[2:], 16)


class ServiceUnitCase(_Naming, UnitCase):
    """非 platform 服务纯逻辑用例基类：不取库、不取应用（声明 / 规则 / 契约类用例）。"""


class SearchCase(_Naming, ApiCase):
    """检索服务用例基类：检索应用 + 登录态（三端点只要求登录）。"""

    service_key = "search"


class AiCase(_Naming, ApiCase):
    """AI 服务用例基类：AI 应用 + 登录态（对话端点只要求登录）。"""

    service_key = "ai"


class ReportCase(_Naming, ApiCase):
    """报表打印服务用例基类：打印应用 + 登录态。"""

    service_key = "report"


class FileCase(_Naming, ApiCase):
    """文件服务用例基类：文件应用 + 登录态（权限置空恒放行）。"""

    service_key = "file"


class ServiceDbCase(_Naming, DbCase):
    """非 platform 服务库用例基类：共享租户库会话（两服务的表都在租户库）。"""

    db_kind = "tenant"

    @property
    def session(self) -> DbSession:
        """本用例的库会话（基类已按 `db_kind` 打开）。

        Returns:
            DbSession: 库会话。
        """
        return cast("DbSession", self.db)

    @property
    def uow(self) -> DbUnitOfWork:
        """基于本用例会话的工作单元（服务构造入参）。

        Returns:
            DbUnitOfWork: 工作单元。
        """
        return DbUnitOfWork(self.session)


class ReportDbCase(ServiceDbCase):
    """报表打印服务库用例基类（`sys_job` 租户链）。"""


class FileDbCase(ServiceDbCase):
    """文件服务库用例基类（`sys_file` / `sys_file_part` 租户链）。"""


class ReportSessionCase(ReportDbCase):
    """报表打印服务库 + 应用：先造作业行、再经端点 / 作业处理器验证。"""

    service_key = "report"

    @property
    def http(self) -> httpx.AsyncClient:
        """带认证头的 ASGI 客户端（与 `ApiCase.http` 同口径）。

        Returns:
            httpx.AsyncClient: 客户端。
        """
        return _http_of(self)


class FileSessionCase(FileDbCase):
    """文件服务库 + 应用：先造文件行、再经端点验证。"""

    service_key = "file"

    @property
    def http(self) -> httpx.AsyncClient:
        """带认证头的 ASGI 客户端（与 `ApiCase.http` 同口径）。

        Returns:
            httpx.AsyncClient: 客户端。
        """
        return _http_of(self)

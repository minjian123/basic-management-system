"""审批人解析跨服务能力客户端（mdm 组织解析 + 平台用户只读查询）。

所有取用一律经 `resolve_capability(<能力名>)` + `build_capability_request(...)` 构造请求，
不手写服务标识 / 路径 / 参数名；取用失败、调用异常、非 2xx、统一响应 `code != 0` 或响应
契约非法统一映射 `AssigneeResolutionError(assignee_source_unavailable)`。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import cast

from bms_core.collaboration.request import build_capability_request
from bms_core.collaboration.resolver import resolve_capability
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableList,
)
from bms_core.core.objects import BaseValueObject
from bms_core.core.roots import BaseFrameworkObject
from bms_core.db.tenant import current_tenant_id_str
from bms_core.servicecall.base import BaseServiceClient
from bms_workflow.capabilities import (
    CAPABILITY_MDM_APPROVER_RESOLVE,
    CAPABILITY_PLATFORM_USER_QUERY,
)
from bms_workflow.domains.workflow.services.assignee.errors import (
    ASSIGNEE_REASON_SOURCE_UNAVAILABLE,
    AssigneeResolutionError,
)

__all__ = [
    "AssigneeCapabilityGateway",
    "PlatformUser",
    "PlatformUserPage",
]


@dataclass(frozen=True)
class PlatformUser(BaseValueObject):
    """平台用户只读查询返回行（最小展示 / 状态字段）。"""

    user_id: int
    """用户主键。"""

    name: str = ""
    """展示名（昵称 / 显示名）。"""

    status: str = "enabled"
    """账号状态（enabled / disabled）。"""


def _empty_platform_users() -> ConcurrentStableList[PlatformUser]:
    """构造空用户行清单默认值。"""
    return ConcurrentStableList()


@dataclass(frozen=True)
class PlatformUserPage(BaseValueObject):
    """平台用户只读查询分页结果。"""

    users: ConcurrentStableList[PlatformUser] = field(default_factory=_empty_platform_users)
    """当前页用户行。"""

    total: int = 0
    """筛选命中总条数。"""


def _source_error(message: str) -> AssigneeResolutionError:
    """构造跨服务来源不可用异常。

    Args:
        message: 中文描述。

    Returns:
        AssigneeResolutionError: 来源不可用异常。
    """
    return AssigneeResolutionError(ASSIGNEE_REASON_SOURCE_UNAVAILABLE, message)


def _platform_id(value: object) -> int:
    """解析平台响应中的用户标识（整数或十进制数字字符串）。

    Args:
        value: 响应字段值。

    Returns:
        int: 正整数用户标识。

    Raises:
        AssigneeResolutionError: 契约非法（非正整数）。
    """
    if isinstance(value, bool):
        raise _source_error("平台用户响应标识类型非法")
    if isinstance(value, int):
        if value > 0:
            return value
        raise _source_error("平台用户响应标识须为正整数")
    if isinstance(value, str) and value.isascii() and value.isdigit():
        parsed = int(value)
        if parsed > 0:
            return parsed
    raise _source_error("平台用户响应标识非法")


class AssigneeCapabilityGateway(BaseFrameworkObject):
    """跨服务能力取用客户端（服务间 HTTP 客户端 + 能力取用单点入口）。"""

    def __init__(self, *, client: BaseServiceClient) -> None:
        """初始化网关。

        Args:
            client: 服务间同步调用客户端（附服务令牌，`aud=service`）。
        """
        self._client = client

    async def resolve_organization(
        self,
        *,
        kind: str,
        key: str,
        include_children: bool = False,
        mode: str = "primary",
    ) -> ConcurrentStableList[int]:
        """调用 mdm 统一审批人解析只读能力（返回候选用户 ID，去重升序）。

        Args:
            kind: 解析主体类型（`post` / `dept` / `role` / `dept-manager` / `initiator-manager`）。
            key: 主体键。
            include_children: 仅 `dept` 生效（含启用后代部门成员）。
            mode: 仅 `initiator-manager` 生效（`primary` / `all`）。

        Returns:
            ConcurrentStableList[int]: 候选用户 ID 清单。

        Raises:
            AssigneeResolutionError: 能力取用 / 调用 / 响应契约失败（`assignee_source_unavailable`）。
        """
        query: ConcurrentStableFrozenDict[str, str] = ConcurrentStableFrozenDict(
            {
                "kind": kind,
                "key": key,
                "include_children": "true" if include_children else "false",
                "mode": mode,
            }
        )
        data = await self._call_capability(
            CAPABILITY_MDM_APPROVER_RESOLVE,
            method="GET",
            query=query,
        )
        raw_ids = data.get("user_ids")
        if not isinstance(raw_ids, list | tuple):
            raise _source_error("组织审批人解析响应缺少 user_ids 数组")
        result: ConcurrentStableList[int] = ConcurrentStableList()
        for item in cast("list[object] | tuple[object, ...]", raw_ids):
            if isinstance(item, bool) or not isinstance(item, int) or item <= 0:
                raise _source_error("组织审批人解析响应 user_ids 含非法标识")
            result.add(item)
        return result

    async def query_users(
        self,
        *,
        ids: ConcurrentStableList[int] | None = None,
        status: str | None = None,
        role_id: int | None = None,
        page: int = 1,
        size: int = 200,
    ) -> PlatformUserPage:
        """调用平台用户只读查询能力（按标识 / 状态 / 直接角色过滤分页）。

        Args:
            ids: 限定用户主键集合（None 不限定）。
            status: 账号状态（None 不限定）。
            role_id: 角色主键（None 不限定；按 `sys_user_role` 直接分配过滤）。
            page: 页码（从 1 起）。
            size: 每页条数（上限 200）。

        Returns:
            PlatformUserPage: 当前页用户与总条数。

        Raises:
            AssigneeResolutionError: 能力取用 / 调用 / 响应契约失败（`assignee_source_unavailable`）。
        """
        body: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        body.set("page", page)
        body.set("size", size)
        if ids is not None:
            body.set("ids", ConcurrentStableList(ids))
        if status is not None:
            body.set("status", status)
        if role_id is not None:
            body.set("role_id", role_id)
        data = await self._call_capability(
            CAPABILITY_PLATFORM_USER_QUERY,
            method="POST",
            json_body=ConcurrentStableFrozenDict(body),
        )
        raw_list = data.get("list")
        raw_total = data.get("total")
        if not isinstance(raw_list, list | tuple):
            raise _source_error("平台用户查询响应缺少 list 数组")
        if isinstance(raw_total, bool) or not isinstance(raw_total, int) or raw_total < 0:
            raise _source_error("平台用户查询响应 total 非法")
        users: ConcurrentStableList[PlatformUser] = ConcurrentStableList()
        for item in cast("list[object] | tuple[object, ...]", raw_list):
            if not isinstance(item, Mapping):
                raise _source_error("平台用户查询响应行类型非法")
            row = cast("Mapping[str, object]", item)
            name = row.get("name")
            status_text = row.get("status")
            if not isinstance(name, str) or not isinstance(status_text, str):
                raise _source_error("平台用户查询响应行字段类型非法")
            users.add(PlatformUser(user_id=_platform_id(row.get("id")), name=name, status=status_text))
        return PlatformUserPage(users=users, total=raw_total)

    async def _call_capability(
        self,
        name: str,
        *,
        method: str,
        query: ConcurrentStableFrozenDict[str, str] | None = None,
        json_body: ConcurrentStableFrozenDict[str, object] | None = None,
    ) -> ConcurrentStableFrozenDict[str, object]:
        """按能力名发起调用并校验统一响应外壳，返回 `data` 映射。

        Args:
            name: 能力名。
            method: HTTP 方法。
            query: 查询参数（可选）。
            json_body: JSON 请求体（可选）。

        Returns:
            ConcurrentStableFrozenDict[str, object]: 统一响应 `data` 映射（不可变）。

        Raises:
            AssigneeResolutionError: 能力取用 / 调用 / 响应契约非法（`assignee_source_unavailable`）。
        """
        try:
            endpoint = resolve_capability(name)
            request = build_capability_request(
                endpoint,
                method=method,
                query=query,
                json_body=json_body,
                tenant_id=current_tenant_id_str(),
            )
            response = await self._client.call(request)
        except AssigneeResolutionError:
            raise
        except Exception as exc:
            raise _source_error(f"跨服务能力调用失败：{name}：{exc}") from exc
        if response.status_code != 200:
            raise _source_error(f"跨服务能力返回非 200：{name}（{response.status_code}）")
        payload = response.payload()
        if not isinstance(payload, Mapping):
            raise _source_error(f"跨服务能力响应体非法：{name}")
        envelope = cast("Mapping[str, object]", payload)
        if envelope.get("code") != 0:
            raise _source_error(f"跨服务能力业务失败：{name}（code={envelope.get('code')!r}）")
        data = envelope.get("data")
        if not isinstance(data, Mapping):
            raise _source_error(f"跨服务能力响应 data 非法：{name}")
        return ConcurrentStableFrozenDict(cast("Mapping[str, object]", data))

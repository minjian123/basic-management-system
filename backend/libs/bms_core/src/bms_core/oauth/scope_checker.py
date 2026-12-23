"""oauth 能力域真实实现：开放接口 scope 校验（`OAuthScopeChecker`，`plugin_name = "scope"`）。

- 只读 scope 按分配的 scope 放行；写 scope（登记 `write=True`）必须显式授予，不因含同产品只读 scope 推导；
- `required` 为空或不在运行期登记集合（`known_scopes()`）一律拒绝（fail-closed）；
- 与内部权限码（`BasePermissionChecker`）分工：开放接口先 scope 后权限码。
"""

from __future__ import annotations

from collections.abc import Iterable

from bms_core.oauth.base import BaseScopeChecker
from bms_core.oauth.scopes import known_scopes

__all__ = ["OAuthScopeChecker"]


class OAuthScopeChecker(BaseScopeChecker):
    """开放接口 scope 校验真实实现：已授予集合精确覆盖所需 scope 才放行。"""

    auto_register: bool = False
    """不参与自动候选登记（由 `core.assembly.register_platform_plugins` 显式登记，避免重名）。"""

    plugin_name: str = "scope"

    def check(self, granted: Iterable[str], required: str) -> bool:
        """判定 scope 是否覆盖。

        Args:
            granted: 已授权 scope（来自访问令牌 / 调用方身份）。
            required: 接口所需 scope（须为登记集合内 scope）。

        Returns:
            bool: 精确覆盖为 True；空需求 / 未登记 scope / 未授予一律 False。
        """
        target = (required or "").strip()
        if not target or target not in known_scopes():
            return False
        return any((item or "").strip() == target for item in granted)

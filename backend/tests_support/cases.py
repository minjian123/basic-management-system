"""服务中间层基类（产品仓侧）：承载各服务专属方法。

分层（《测试规范》14.4 / 《后端开发规范》「后端基座体系」同构）：

- 根系 `Case`：生命周期 / 命名空间 / 通用断言；
- 能力层 `ApiCase` / `FlowCase`：应用客户端 / 多应用编排；
- **本文件 = 服务中间层**：某服务的默认声明（`service_key` / `db_kind` / `identity`）与专属方法
  （`user_id()`、后续的 `create_user()` / `grant_role()` / `publish_event()`）；
- 用例层：只写业务意图与断言，不碰资源。

新增服务就是**加一个中间层类**（加层优先于在用例里堆准备逻辑）。
"""

from __future__ import annotations

from bms_core.testing import ApiCase, FlowCase

__all__ = ("FlowCaseBase", "PlatformCase")


class PlatformCase(ApiCase):
    """platform 服务用例基类：平台应用 + 系统管理员身份。

    不声明 `db_kind`：这类用例经 HTTP 访问，库会话由应用自己在请求内取（并且请求会取读写门）。
    基类若同时开一个**长期持写门**的会话，请求就会与它抢同一把门——同进程内必死锁。
    需要直连库的用例请继承 `DbCase`（或在本类下层再加一个「带库」的中间层）。
    """

    service_key = "platform"
    identity = "system_admin"

    def user_id(self) -> int:
        """本用例的测试用户主键（按命名空间派生，避免与他人撞行）。

        Returns:
            int: 用户主键。
        """
        return int(self.ns.prefix[2:], 16)


class FlowCaseBase(FlowCase):
    """跨服务编排用例基类：不预设单一应用，按 `self.system.app(key)` 逐个取。"""

    identity = "system_admin"

"""网络回调订阅匹配器：按当前租户库直查已启用订阅并做事件名精确匹配。

- 不缓存：每次消费时直接查当前租户库 `sys_webhook`（软删过滤由仓储作用域保证 + `status=enabled`
  走 `idx_sys_webhook_status` 索引），停用 / 修改 / 删除立即生效无失效窗口；
- 事件名精确匹配：`event_in_events(row.events, event_type)`（JSON 数组解析后逐项相等，未订阅 /
  停用 / 软删 / 其他事件均不命中）；
- 匹配逻辑收敛在本类，后续如需缓存可在内部替换实现，调用面（消费处理器 / 04_02）不变。
"""

from __future__ import annotations

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.objects import BaseFrameworkObject
from bms_core.db.session import DbSession
from bms_open.domains.open.models.webhook import SysWebhook
from bms_open.domains.open.repositories.webhook import SysWebhookRepository, event_in_events

__all__ = ["WebhookSubscriptionMatcher"]


class WebhookSubscriptionMatcher(BaseFrameworkObject):
    """订阅匹配器（无状态；按租户库会话与事件名返回命中的启用订阅）。"""

    async def match(self, session: DbSession, event_type: str) -> ConcurrentStableList[SysWebhook]:
        """匹配当前租户库中订阅了该事件名的启用订阅。

        Args:
            session: 当前租户库会话。
            event_type: 事件类型（`{域}.{对象}.{动作}`）。

        Returns:
            ConcurrentStableList[SysWebhook]: 命中的订阅（保序；无命中为空列表）。
        """
        rows = await SysWebhookRepository(session).list_enabled()
        return ConcurrentStableList(row for row in rows if event_in_events(row.events, event_type))

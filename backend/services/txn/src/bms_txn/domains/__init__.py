"""业务域实现根：一域一目录（目录名 = `domain_key`），域内按层组织。"""

from bms_core.core.concurrent import ConcurrentStableList

DOMAINS: ConcurrentStableList[str] = ConcurrentStableList(["txn"])
"""本服务承载的业务域（与域布局声明的 `service_key` 反向一致；护栏断言）。

**必须用列表字面量承载**：`ConcurrentStableList("txn")` 会把字符串当可迭代对象、
拆成 `['t', 'x', 'n']` 三个「域」（同批实测；其余八个服务存在同形写法，已登记观察项另批统一）。
"""

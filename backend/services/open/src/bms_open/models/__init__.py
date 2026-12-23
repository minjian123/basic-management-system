"""开放接口服务 models 层：SQLAlchemy ORM 模型清单。

职责：数据结构与映射定义。
禁止：写业务逻辑；查询与业务规则归 repositories / services。
继承约定：ORM 模型必须继承 `bms_core.models.BaseModel`。

本服务私有模型：`sys_webhook` / `sys_webhook_log`（落 open 服务租户库，01_02 落库）。
`sys_open_log` 为平台审计治理域的逻辑分片表（`bms_core.audit.shards` 定义，不建实体模型，不在本清单）。
"""

from bms_core.core.concurrent import ConcurrentStableList

MODEL_MODULES: ConcurrentStableList[str] = ConcurrentStableList(("bms_open.domains.open.models.webhook",))
"""本服务模型模块清单（迁移链按服务解析模型用）。"""

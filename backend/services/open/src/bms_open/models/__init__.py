"""开放接口服务 models 层：SQLAlchemy ORM 模型清单。

职责：数据结构与映射定义。
禁止：写业务逻辑；查询与业务规则归 repositories / services。
继承约定：ORM 模型必须继承 `bms_core.models.BaseModel`。
当前为空清单占位：三张表（`sys_open_log` / `sys_webhook` / `sys_webhook_log`）的节点与表文件、
ORM 模型与表归属登记归 01_02 落库。
"""

from bms_core.core.concurrent import ConcurrentStableList

MODEL_MODULES: ConcurrentStableList[str] = ConcurrentStableList()
"""本服务模型模块清单（迁移链按服务解析模型用；01_02 填入三张表的模型模块）。"""

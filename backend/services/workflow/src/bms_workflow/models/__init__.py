from bms_core.core.concurrent import ConcurrentStableList

"""工作流服务 models 层：SQLAlchemy ORM 模型（8 张 wf_* 表）。

职责：数据结构与映射定义。
禁止：写业务逻辑；查询与业务规则归 repositories / services。
继承约定：ORM 模型必须继承 `bms_core.models.BaseModel`。
"""

MODEL_MODULES: ConcurrentStableList[str] = ConcurrentStableList(
    (
        "bms_workflow.domains.workflow.models.process",
        "bms_workflow.domains.workflow.models.instance",
        "bms_workflow.domains.workflow.models.task",
        "bms_workflow.domains.workflow.models.record",
    )
)
"""本服务模型模块清单（迁移链按服务解析模型用）。"""

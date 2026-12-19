"""工作流服务包。

独立 `workflow` 服务（服务键 `workflow`、表前缀 `wf_`、事件域 `wf`）；引擎适配契约保留在
`bms_core/workflow`，流程定义 / 实例 / 节点 / 待办 / 审批记录与运行态快照由本服务自建表维护。
"""

__version__ = "0.1.0"

CONTRACT_VERSION = "0.1.0"
"""公开契约（OpenAPI）版本（服务自报；启动与 CI 校验主版本兼容，破坏性变更升主版本）。"""

SERVICE_NAME = "workflow"
"""服务名（`[app].service` 为空时取本声明；用于日志 `service`、探针响应与按服务配置）。"""

SERVICE_TITLE = "BMS 工作流服务"
"""服务中文名（用于应用 title）。"""

# wf_task（审批待办 / 已办）

> BMS · 数据库设计 · 数据表设计

[文档首页](../../../文档首页.md) › [数据库设计总览](../01_数据库设计_总览.md) › [已设计数据表登记](../01_数据库设计_总览.md#tables-registry) › wf_task

## 1. 归属与依据 <a id="meta"></a>

| 项 | 值 |
| --- | --- |
| 归属库 | workflow 服务租户库 `bms_workflow_{code}`（归属部署单元 `workflow`） |
| 归属业务域 | `workflow`（工作流引擎） |
| 覆盖模块 | 16-工作流管理（审批待办 / 已办 / 转办 / 截止时间） |
| 上游依据 | [需求 01-1](../../../项目/09_工作流引擎/需求/01_需求_服务基座与引擎适配.md#r01-1)、《[概要设计 · 工作流管理](../../概要设计/15_概要设计_工作流管理.md)》、《[架构设计 · 工作流](../../架构设计/21_架构设计_子系统_工作流.md)》 |
| ORM 模型 | `bms_workflow.domains.workflow.models.task::WfTask`（继承 `BaseModel`） |
| 状态 | 已设计 |
| 相关节点 | [16-工作流管理](../16_数据库设计_工作流管理.md)、[wf_instance](wf_instance.md)、[wf_instance_node](wf_instance_node.md)、[wf_record](wf_record.md)、[wf_task_reminder](wf_task_reminder.md) |

## 2. 字段 <a id="fields"></a>

公共字段继承 `BaseModel`（雪花 ID / 审计 / 软删除 / 乐观锁），下表业务字段之外不再重复展开公共字段语义。

| 字段 | 类型 | 可空 | 约束 / 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `id` | DECIMAL(38,0) | 否 | 主键，雪花 ID | 主键（ID） |
| `instance_id` | DECIMAL(38,0) | 否 | 逻辑外键 → `wf_instance.id`（同库） | 所属流程实例 |
| `node_instance_id` | DECIMAL(38,0) | 否 | 逻辑外键 → `wf_instance_node.id`（同库） | 所属节点实例（会签聚合） |
| `node_id` | VARCHAR(64) | 否 | — | BPMN 节点 ID |
| `node_name` | VARCHAR(128) | 否 | 默认空串 | 节点名称（快照） |
| `assignee_id` | DECIMAL(38,0) | 否 | 逻辑外键 → `sys_user.id`（跨服务，逻辑） | 审批人用户 ID |
| `assignee_name` | VARCHAR(128) | 否 | 默认空串 | 审批人展示名（快照） |
| `status` | VARCHAR(16) | 否 | 默认 `pending` | 任务状态：`pending` 待办 / `done` 已办 / `canceled` 已取消（转办旧任务） |
| `deadline` | DATETIME | 是 | — | 截止时间（UTC；按节点配置 / `wf_task_timeout_days` 计算；空 = 不启用超时） |
| `completed_at` | DATETIME | 是 | — | 完成时间（UTC） |
| `created_at` | DATETIME | 否 | 审计 | 创建时间（UTC） |
| `created_by` | DECIMAL(38,0) | 是 | 审计 | 创建人（雪花 ID） |
| `updated_at` | DATETIME | 否 | 审计 | 更新时间（UTC） |
| `updated_by` | DECIMAL(38,0) | 是 | 审计 | 修改人（雪花 ID） |
| `deleted_at` | DATETIME | 是 | 软删除（NULL=未删） | 软删除时间 |
| `version` | INT | 否 | 默认 1 | 乐观锁版本号（乐观锁；`BaseModel` 继承） |

## 3. 索引与约束 <a id="index"></a>

| 名称 | 类型 | 列 | 说明 |
| --- | --- | --- | --- |
| `idx_wf_task_assignee_id_status_created_at` | 普通 | `(assignee_id, status, created_at)` | 我的待办 / 已办主路径 |
| `idx_wf_task_instance_id_status` | 普通 | `(instance_id, status)` | 按实例查任务 |
| `idx_wf_task_node_instance_id_status` | 普通 | `(node_instance_id, status)` | 会签聚合（节点应签 / 已签） |
| `idx_wf_task_status_deadline` | 普通 | `(status, deadline)` | 超时扫描 |

- 公共软删除索引 `idx_wf_task_deleted_at` 由元数据命名约定生成，不重复列出。
- 无物理外键；转办时旧任务置 `canceled`、同事务为目标审批人新建 `pending` 任务，并在 `wf_record` 记录前后任务（`transfer_to_id` / `target_task_id`）。

## 4. 分片 / 归档 / 建表 <a id="storage"></a>

- **分片**：不分片（MVP 不独立分片，随租户库隔离）。
- **归档**：随流程实例归档（策略归阶段十三）。
- **建表**：随 `workflow:tenant` 链幂等建表落地（启动期自动建表 / `ops.init_schema`）。

## 5. 变更记录 <a id="revlog"></a>

| 日期 | 版本 | 变更 | 作者 |
| --- | --- | --- | --- |
| 2026-12-19 | v1 | 新建表结构（01_01）：审批待办 / 已办、转办留痕、截止时间与超时扫描索引 | minjian |

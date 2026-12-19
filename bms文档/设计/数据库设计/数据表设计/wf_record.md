# wf_record（审批记录）

> BMS · 数据库设计 · 数据表设计

[文档首页](../../../文档首页.md) › [数据库设计总览](../01_数据库设计_总览.md) › [已设计数据表登记](../01_数据库设计_总览.md#tables-registry) › wf_record

## 1. 归属与依据 <a id="meta"></a>

| 项 | 值 |
| --- | --- |
| 归属库 | workflow 服务租户库 `bms_workflow_{code}`（归属部署单元 `workflow`） |
| 归属业务域 | `workflow`（工作流引擎） |
| 覆盖模块 | 16-工作流管理（全链路审批记录：动作 / 意见 / 附件 / 驳回 / 转办 / 变量） |
| 上游依据 | [需求 01-1](../../../项目/09_工作流引擎/需求/01_需求_服务基座与引擎适配.md#r01-1)、《[概要设计 · 工作流管理](../../概要设计/15_概要设计_工作流管理.md)》、《[架构设计 · 工作流](../../架构设计/21_架构设计_子系统_工作流.md)》 |
| ORM 模型 | `bms_workflow.domains.workflow.models.record::WfRecord`（继承 `BaseModel`） |
| 状态 | 已设计 |
| 相关节点 | [16-工作流管理](../16_数据库设计_工作流管理.md)、[wf_instance](wf_instance.md)、[wf_instance_node](wf_instance_node.md)、[wf_task](wf_task.md) |

## 2. 字段 <a id="fields"></a>

公共字段继承 `BaseModel`（雪花 ID / 审计 / 软删除 / 乐观锁），下表业务字段之外不再重复展开公共字段语义。

| 字段 | 类型 | 可空 | 约束 / 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `id` | DECIMAL(38,0) | 否 | 主键，雪花 ID | 主键（ID） |
| `instance_id` | DECIMAL(38,0) | 否 | 逻辑外键 → `wf_instance.id`（同库） | 所属流程实例 |
| `task_id` | DECIMAL(38,0) | 是 | 逻辑外键 → `wf_task.id`（同库） | 关联任务（撤回 / 评论可实例级为空） |
| `node_instance_id` | DECIMAL(38,0) | 是 | 逻辑外键 → `wf_instance_node.id`（同库） | 关联节点实例（实例级动作为空） |
| `node_id` | VARCHAR(64) | 是 | — | BPMN 节点 ID |
| `node_name` | VARCHAR(128) | 是 | — | 节点名称（快照） |
| `assignee_id` | DECIMAL(38,0) | 否 | 逻辑外键 → `sys_user.id`（跨服务，逻辑） | 动作执行人用户 ID |
| `assignee_name` | VARCHAR(128) | 否 | 默认空串 | 动作执行人展示名（快照） |
| `action` | VARCHAR(16) | 否 | — | 动作：`approve` / `reject` / `withdraw` / `transfer` / `comment` |
| `comment` | TEXT | 是 | — | 审批意见 / 评论正文（长文本） |
| `attachments` | JSON | 否 | 默认 `[]` | 审批附件数组（文件标识与展示信息，不存文件内容） |
| `target_node_id` | VARCHAR(64) | 是 | — | 驳回退回目标节点 ID（终止驳回为空） |
| `transfer_to_id` | DECIMAL(38,0) | 是 | 逻辑外键 → `sys_user.id`（跨服务，逻辑） | 转办目标审批人用户 ID |
| `transfer_to_name` | VARCHAR(128) | 是 | — | 转办目标审批人展示名（快照） |
| `target_task_id` | DECIMAL(38,0) | 是 | 逻辑外键 → `wf_task.id`（同库） | 转办新建的目标任务 ID |
| `variables` | JSON | 否 | 默认 `{}` | 动作携带流程变量（写入引擎快照） |
| `idempotency_key` | VARCHAR(128) | 否 | 唯一（`uq_wf_record_idempotency_key_deleted_at`） | 写接口幂等键 |
| `created_at` | DATETIME | 否 | 审计 | 创建时间（UTC） |
| `created_by` | DECIMAL(38,0) | 是 | 审计 | 创建人（雪花 ID） |
| `updated_at` | DATETIME | 否 | 审计 | 更新时间（UTC） |
| `updated_by` | DECIMAL(38,0) | 是 | 审计 | 修改人（雪花 ID） |
| `deleted_at` | DATETIME | 是 | 软删除（NULL=未删） | 软删除时间 |
| `version` | INT | 否 | 默认 1 | 乐观锁版本号（乐观锁；`BaseModel` 继承） |

## 3. 索引与约束 <a id="index"></a>

| 名称 | 类型 | 列 | 说明 |
| --- | --- | --- | --- |
| `uq_wf_record_idempotency_key_deleted_at` | 唯一 | `(idempotency_key, deleted_at)` | 写接口幂等键唯一 |
| `idx_wf_record_instance_id_created_at` | 普通 | `(instance_id, created_at)` | 实例审批时间线 |
| `idx_wf_record_instance_id_node_instance_id` | 普通 | `(instance_id, node_instance_id)` | 节点定位审批记录 |
| `idx_wf_record_task_id` | 普通 | `(task_id)` | 任务关联审批记录 |
| `idx_wf_record_assignee_id_created_at` | 普通 | `(assignee_id, created_at)` | 按人查审批记录 |

- 公共软删除索引 `idx_wf_record_deleted_at` 由元数据命名约定生成，不重复列出。
- 无物理外键；审批附件只存文件标识与展示信息（JSON 数组），文件实体归 file 服务。

## 4. 分片 / 归档 / 建表 <a id="storage"></a>

- **分片**：不分片（MVP 不独立分片，随租户库隔离）。
- **归档**：随流程实例归档（策略归阶段十三）。
- **建表**：随 `workflow:tenant` 链幂等建表落地（启动期自动建表 / `ops.init_schema`）。

## 5. 变更记录 <a id="revlog"></a>

| 日期 | 版本 | 变更 | 作者 |
| --- | --- | --- | --- |
| 2026-12-19 | v1 | 新建表结构（01_01）：五类审批动作全链路记录、附件 JSON、驳回 / 转办去向与幂等键 | minjian |

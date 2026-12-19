# wf_instance_node（节点实例与节点序列）

> BMS · 数据库设计 · 数据表设计

[文档首页](../../../文档首页.md) › [数据库设计总览](../01_数据库设计_总览.md) › [已设计数据表登记](../01_数据库设计_总览.md#tables-registry) › wf_instance_node

## 1. 归属与依据 <a id="meta"></a>

| 项 | 值 |
| --- | --- |
| 归属库 | workflow 服务租户库 `bms_workflow_{code}`（归属部署单元 `workflow`） |
| 归属业务域 | `workflow`（工作流引擎） |
| 覆盖模块 | 16-工作流管理（结构化节点序列 / 节点状态 / 会签聚合 / 驳回目标） |
| 上游依据 | [需求 01-1](../../../项目/09_工作流引擎/需求/01_需求_服务基座与引擎适配.md#r01-1)、《[概要设计 · 工作流管理](../../概要设计/15_概要设计_工作流管理.md)》、《[架构设计 · 工作流](../../架构设计/21_架构设计_子系统_工作流.md)》 |
| ORM 模型 | `bms_workflow.domains.workflow.models.instance::WfInstanceNode`（继承 `BaseModel`） |
| 状态 | 已设计 |
| 相关节点 | [16-工作流管理](../16_数据库设计_工作流管理.md)、[wf_instance](wf_instance.md)、[wf_task](wf_task.md)、[wf_record](wf_record.md) |

## 2. 字段 <a id="fields"></a>

公共字段继承 `BaseModel`（雪花 ID / 审计 / 软删除 / 乐观锁），下表业务字段之外不再重复展开公共字段语义。

| 字段 | 类型 | 可空 | 约束 / 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `id` | DECIMAL(38,0) | 否 | 主键，雪花 ID | 主键（ID） |
| `instance_id` | DECIMAL(38,0) | 否 | 逻辑外键 → `wf_instance.id`（同库） | 所属流程实例 |
| `node_id` | VARCHAR(64) | 否 | — | BPMN 节点 ID |
| `node_name` | VARCHAR(128) | 否 | 默认空串 | 节点名称（快照） |
| `node_type` | VARCHAR(32) | 否 | — | 节点类型（`userTask` / `serviceTask` / `scriptTask` / `gateway` 等） |
| `occurrence` | INT | 否 | 默认 1 | 循环 / 多实例进入序号（同实例同节点可多次进入） |
| `sequence_no` | INT | 否 | — | 节点序列号（按进入顺序递增，前端节点序列直接下发） |
| `status` | VARCHAR(16) | 否 | 默认 `pending` | 状态：`pending` / `active` / `done` / `rejected` / `skipped` |
| `sign_type` | VARCHAR(16) | 否 | 默认 `any` | 会签 / 或签类型：`any` 或签 / `all` 会签 |
| `signed_total` | INT | 否 | 默认 0 | 应签人数（会签聚合） |
| `signed_done` | INT | 否 | 默认 0 | 已签人数（会签聚合） |
| `assignees` | JSON | 否 | 默认 `[]` | 审批人快照数组（用户 ID / 名称等展示信息） |
| `rejected_target_node_id` | VARCHAR(64) | 是 | — | 驳回退回目标节点 ID（实例级 / 节点级驳回目标） |
| `entered_at` | DATETIME | 否 | — | 进入节点时间（UTC） |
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
| `uq_wf_instance_node_instance_id_node_id_occurrence_deleted_at` | 唯一 | `(instance_id, node_id, occurrence, deleted_at)` | 同实例同节点同进入序号唯一 |
| `idx_wf_instance_node_instance_id_sequence_no` | 普通 | `(instance_id, sequence_no)` | 节点序列按进入顺序读取 |
| `idx_wf_instance_node_instance_id_status` | 普通 | `(instance_id, status)` | 实例活动节点 / 节点状态筛选 |

- 公共软删除索引 `idx_wf_instance_node_deleted_at` 由元数据命名约定生成，不重复列出。
- 无物理外键；`wf_task.node_instance_id` / `wf_record.node_instance_id` 逻辑引用本表 `id`（同库）。

## 4. 分片 / 归档 / 建表 <a id="storage"></a>

- **分片**：不分片（随实例生命周期）。
- **归档**：随流程实例归档（策略归阶段十三）。
- **建表**：随 `workflow:tenant` 链幂等建表落地（启动期自动建表 / `ops.init_schema`）。

## 5. 变更记录 <a id="revlog"></a>

| 日期 | 版本 | 变更 | 作者 |
| --- | --- | --- | --- |
| 2026-12-19 | v1 | 新建表结构（01_01）：结构化节点序列、进入序号、状态、会签聚合与驳回目标 | minjian |

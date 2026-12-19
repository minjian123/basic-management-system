# wf_instance（流程实例）

> BMS · 数据库设计 · 数据表设计

[文档首页](../../../文档首页.md) › [数据库设计总览](../01_数据库设计_总览.md) › [已设计数据表登记](../01_数据库设计_总览.md#tables-registry) › wf_instance

## 1. 归属与依据 <a id="meta"></a>

| 项 | 值 |
| --- | --- |
| 归属库 | workflow 服务租户库 `bms_workflow_{code}`（归属部署单元 `workflow`） |
| 归属业务域 | `workflow`（工作流引擎） |
| 覆盖模块 | 16-工作流管理（流程实例：版本固定 / 四态 / 版本化引擎快照 / 幂等） |
| 上游依据 | [需求 01-1](../../../项目/09_工作流引擎/需求/01_需求_服务基座与引擎适配.md#r01-1)、《[概要设计 · 工作流管理](../../概要设计/15_概要设计_工作流管理.md)》、《[架构设计 · 工作流](../../架构设计/21_架构设计_子系统_工作流.md)》 |
| ORM 模型 | `bms_workflow.domains.workflow.models.instance::WfInstance`（继承 `BaseModel`） |
| 状态 | 已设计 |
| 相关节点 | [16-工作流管理](../16_数据库设计_工作流管理.md)、[wf_process](wf_process.md)、[wf_instance_node](wf_instance_node.md)、[wf_task](wf_task.md)、[wf_record](wf_record.md)、[wf_event_wait](wf_event_wait.md) |

## 2. 字段 <a id="fields"></a>

公共字段继承 `BaseModel`（雪花 ID / 审计 / 软删除 / 乐观锁），下表业务字段之外不再重复展开公共字段语义。

| 字段 | 类型 | 可空 | 约束 / 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `id` | DECIMAL(38,0) | 否 | 主键，雪花 ID | 主键（ID） |
| `process_id` | DECIMAL(38,0) | 否 | 逻辑外键 → `wf_process.id`（同库，固定版本） | 启动时固定的流程定义版本行 ID |
| `definition_key` | VARCHAR(64) | 否 | — | 流程标识（冗余便于查询与事件） |
| `definition_version` | INT | 否 | — | 固定引用的流程版本号（与 `wf_process.definition_version` 一致） |
| `business_type` | VARCHAR(64) | 否 | — | 业务类型（如 `pur_purchase_apply`） |
| `business_id` | VARCHAR(64) | 否 | — | 业务单据 ID（字符串，兼容外部单号） |
| `initiator_id` | DECIMAL(38,0) | 否 | 逻辑外键 → `sys_user.id`（跨服务，逻辑） | 发起人用户 ID |
| `initiator_name` | VARCHAR(128) | 否 | 默认空串 | 发起人展示名（快照） |
| `current_node_id` | VARCHAR(64) | 否 | 默认空串 | 当前节点 ID |
| `current_node_name` | VARCHAR(128) | 否 | 默认空串 | 当前节点名（快照） |
| `status` | VARCHAR(16) | 否 | 默认 `running` | 实例状态：`running` / `finished` / `rejected` / `abnormal` |
| `snapshot_version` | INT | 否 | 默认 1 | 引擎快照结构版本（不兼容映射 60009） |
| `engine_snapshot` | JSON | 否 | 默认 `{}` | 版本化引擎运行态 JSON（流程变量、令牌位置、分支 / 子流程 / 多实例状态） |
| `abnormal_reason` | VARCHAR(512) | 是 | — | 异常原因（`status=abnormal` 时记录，人工中止 / 恢复依据） |
| `idempotency_key` | VARCHAR(128) | 否 | 唯一（`uq_wf_instance_idempotency_key_deleted_at`） | 启动幂等键（Redis 幂等存储 + 唯一约束兜底） |
| `started_at` | DATETIME | 否 | — | 启动时间（UTC） |
| `ended_at` | DATETIME | 是 | — | 终态时间（UTC；`finished` / `rejected` / `abnormal`） |
| `created_at` | DATETIME | 否 | 审计 | 创建时间（UTC） |
| `created_by` | DECIMAL(38,0) | 是 | 审计 | 创建人（雪花 ID） |
| `updated_at` | DATETIME | 否 | 审计 | 更新时间（UTC） |
| `updated_by` | DECIMAL(38,0) | 是 | 审计 | 修改人（雪花 ID） |
| `deleted_at` | DATETIME | 是 | 软删除（NULL=未删） | 软删除时间 |
| `version` | INT | 否 | 默认 1 | 乐观锁版本号（乐观锁；`BaseModel` 继承） |

## 3. 索引与约束 <a id="index"></a>

| 名称 | 类型 | 列 | 说明 |
| --- | --- | --- | --- |
| `uq_wf_instance_idempotency_key_deleted_at` | 唯一 | `(idempotency_key, deleted_at)` | 启动幂等键唯一 |
| `idx_wf_instance_business_type_business_id_status` | 普通 | `(business_type, business_id, status)` | 同业务单据运行中实例查重 / 反查流程 |
| `idx_wf_instance_definition_key_status` | 普通 | `(definition_key, status)` | 按流程定义查实例 |
| `idx_wf_instance_initiator_id_created_at` | 普通 | `(initiator_id, created_at)` | 我发起的列表 |
| `idx_wf_instance_status_created_at` | 普通 | `(status, created_at)` | 实例列表筛选与异常扫描 |

- 公共软删除索引 `idx_wf_instance_deleted_at` 由元数据命名约定生成，不重复列出。
- 无物理外键；同 `(business_type, business_id)` 已有 `running` 实例时由服务事务内查重拒绝重复启动（不建跨方言部分唯一索引）。

## 4. 分片 / 归档 / 建表 <a id="storage"></a>

- **分片**：不分片（MVP 租户库隔离）。
- **归档**：可归档；按实例终态时间由归档策略处理（策略归阶段十三，本任务不建策略）。
- **建表**：随 `workflow:tenant` 链幂等建表落地（启动期自动建表 / `ops.init_schema`）。

## 5. 变更记录 <a id="revlog"></a>

| 日期 | 版本 | 变更 | 作者 |
| --- | --- | --- | --- |
| 2026-12-19 | v1 | 新建表结构（01_01）：实例主表，版本固定 + 四态 + 版本化引擎快照 + 启动幂等键 | minjian |

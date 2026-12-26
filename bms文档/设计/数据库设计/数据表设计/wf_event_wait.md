# wf_event_wait（事件等待记录）

> BMS · 数据库设计 · 数据表设计

[文档首页](../../../文档首页.md) › [数据库设计总览](../01_数据库设计_总览.md) › [已设计数据表登记](../01_数据库设计_总览.md#tables-registry) › wf_event_wait

## 1. 归属与依据 <a id="meta"></a>

| 项 | 值 |
| --- | --- |
| 归属库 | workflow 服务租户库 `bms_workflow_{code}`（归属部署单元 `workflow`） |
| 归属业务域 | `workflow`（工作流引擎） |
| 覆盖模块 | 16-工作流管理（定时 / 消息 / 信号事件等待与触发记录） |
| 上游依据 | [需求 01-1](../../../项目/09_工作流引擎/需求/01_需求_服务基座与引擎适配.md#r01-1)、[需求 03-5](../../../项目/09_工作流引擎/需求/03_需求_流程实例与审批执行.md#r03-5)、《[架构设计 · 工作流](../../架构设计/21_架构设计_子系统_工作流.md)》 |
| ORM 模型 | `bms_workflow.domains.workflow.models.instance::WfEventWait`（继承 `BaseModel`） |
| 状态 | 已设计 |
| 相关节点 | [16-工作流管理](../16_数据库设计_工作流管理.md)、[wf_instance](wf_instance.md) |

## 2. 字段 <a id="fields"></a>

公共字段继承 `BaseModel`（雪花 ID / 审计 / 软删除 / 乐观锁），下表业务字段之外不再重复展开公共字段语义。

| 字段 | 类型 | 可空 | 约束 / 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `id` | DECIMAL(38,0) | 否 | 主键，雪花 ID | 主键（ID） |
| `instance_id` | DECIMAL(38,0) | 否 | 逻辑外键 → `wf_instance.id`（同库） | 所属流程实例 |
| `node_instance_id` | DECIMAL(38,0) | 否 | 逻辑外键 → `wf_instance_node.id`（同库） | 等待所在节点实例 |
| `node_id` | VARCHAR(64) | 否 | — | BPMN 节点 ID |
| `event_type` | VARCHAR(16) | 否 | — | 事件类型：`timer` 定时 / `message` 消息 / `signal` 信号 |
| `event_name` | VARCHAR(128) | 否 | 默认空串 | 消息 / 信号名（定时为空串） |
| `correlation_key` | VARCHAR(128) | 否 | 默认空串 | 业务关联键（如 `business_id`；消息 / 信号匹配用） |
| `due_at` | DATETIME | 是 | — | 定时到期时刻（UTC；非定时为空） |
| `status` | VARCHAR(16) | 否 | 默认 `waiting` | 状态：`waiting` 等待 / `triggered` 已触发 / `expired` 已过期 / `canceled` 已取消 |
| `triggered_at` | DATETIME | 是 | — | 触发时间（UTC） |
| `trigger_ref` | VARCHAR(128) | 是 | — | 外部触发引用（触发事件 / 作业标识） |
| `payload` | JSON | 否 | 默认 `{}` | 触发负载（匹配 / 推进变量） |
| `created_at` | DATETIME | 否 | 审计 | 创建时间（UTC） |
| `created_by` | DECIMAL(38,0) | 是 | 审计 | 创建人（雪花 ID） |
| `updated_at` | DATETIME | 否 | 审计 | 更新时间（UTC） |
| `updated_by` | DECIMAL(38,0) | 是 | 审计 | 修改人（雪花 ID） |
| `deleted_at` | DATETIME | 是 | 软删除（NULL=未删） | 软删除时间 |
| `version` | INT | 否 | 默认 1 | 乐观锁版本号（乐观锁；`BaseModel` 继承） |

## 3. 索引与约束 <a id="index"></a>

| 名称 | 类型 | 列 | 说明 |
| --- | --- | --- | --- |
| `idx_wf_event_wait_status_due_at` | 普通 | `(status, due_at)` | 定时到期扫描 |
| `idx_wf_event_wait_status_event_type_event_name_correlation_key` | 普通 | `(status, event_type, event_name, correlation_key)` | 消息 / 信号匹配 |
| `idx_wf_event_wait_instance_id` | 普通 | `(instance_id)` | 按实例查等待记录 |
| `idx_wf_event_wait_status_updated_at` | 普通 | `(status, updated_at)` | 终态事件等待清理扫描 |

- 公共软删除索引 `idx_wf_event_wait_deleted_at` 由元数据命名约定生成，不重复列出。
- 无物理外键；触发以状态条件更新防重复（`waiting → triggered / expired`）。

## 4. 分片 / 归档 / 建表 <a id="storage"></a>

- **分片**：不分片。
- **归档**：随流程实例归档（策略归阶段十三）。
- **建表**：随 `workflow:tenant` 链幂等建表落地（启动期自动建表 / `ops.init_schema`）。

## 5. 变更记录 <a id="revlog"></a>

| 日期 | 版本 | 变更 | 作者 |
| --- | --- | --- | --- |
| 2026-12-19 | v1 | 新建表结构（01_01）：定时 / 消息 / 信号等待与触发记录（驱动实现归 03_05） | minjian |
| 2026-12-26 | v2 | 索引覆盖走查（14_03_01）：新增普通索引 `idx_wf_event_wait_status_updated_at`（status, updated_at） | minjian |

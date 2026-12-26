# wf_task_reminder（待办超时提醒记录）

> BMS · 数据库设计 · 数据表设计

[文档首页](../../../文档首页.md) › [数据库设计总览](../01_数据库设计_总览.md) › [已设计数据表登记](../01_数据库设计_总览.md#tables-registry) › wf_task_reminder

## 1. 归属与依据 <a id="meta"></a>

| 项 | 值 |
| --- | --- |
| 归属库 | workflow 服务租户库 `bms_workflow_{code}`（归属部署单元 `workflow`） |
| 归属业务域 | `workflow`（工作流引擎） |
| 覆盖模块 | 16-工作流管理（待办超时提醒去重与调度记录） |
| 上游依据 | [需求 01-1](../../../项目/09_工作流引擎/需求/01_需求_服务基座与引擎适配.md#r01-1)、[需求 04-2](../../../项目/09_工作流引擎/需求/04_需求_待办与查询.md#r04-2)、《[架构设计 · 工作流](../../架构设计/21_架构设计_子系统_工作流.md)》 |
| ORM 模型 | `bms_workflow.domains.workflow.models.task::WfTaskReminder`（继承 `BaseModel`） |
| 状态 | 已设计 |
| 相关节点 | [16-工作流管理](../16_数据库设计_工作流管理.md)、[wf_task](wf_task.md) |

## 2. 字段 <a id="fields"></a>

公共字段继承 `BaseModel`（雪花 ID / 审计 / 软删除 / 乐观锁），下表业务字段之外不再重复展开公共字段语义。

| 字段 | 类型 | 可空 | 约束 / 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `id` | DECIMAL(38,0) | 否 | 主键，雪花 ID | 主键（ID） |
| `task_id` | DECIMAL(38,0) | 否 | 唯一（`uq_wf_task_reminder_task_id_reminder_key_deleted_at`） | 关联审批任务 ID（同库逻辑外键 → `wf_task.id`） |
| `instance_id` | DECIMAL(38,0) | 否 | 逻辑外键 → `wf_instance.id`（同库） | 所属流程实例（查询 / 统计便捷） |
| `reminder_key` | VARCHAR(64) | 否 | 同上 | 阈值 / 规则键（同一待办同一阈值只提醒一次） |
| `threshold_days` | INT | 否 | 默认 0 | 触发提醒的阈值天数（`wf_task_timeout_days` 等来源） |
| `status` | VARCHAR(16) | 否 | 默认 `pending` | 状态：`pending` 待发 / `sent` 已提醒 / `failed` 失败 |
| `reminded_at` | DATETIME | 是 | — | 提醒成功时间（UTC） |
| `error_message` | VARCHAR(512) | 是 | — | 失败原因（作业重试更新同记录不重复打扰） |
| `created_at` | DATETIME | 否 | 审计 | 创建时间（UTC） |
| `created_by` | DECIMAL(38,0) | 是 | 审计 | 创建人（雪花 ID） |
| `updated_at` | DATETIME | 否 | 审计 | 更新时间（UTC） |
| `updated_by` | DECIMAL(38,0) | 是 | 审计 | 修改人（雪花 ID） |
| `deleted_at` | DATETIME | 是 | 软删除（NULL=未删） | 软删除时间 |
| `version` | INT | 否 | 默认 1 | 乐观锁版本号（乐观锁；`BaseModel` 继承） |

## 3. 索引与约束 <a id="index"></a>

| 名称 | 类型 | 列 | 说明 |
| --- | --- | --- | --- |
| `uq_wf_task_reminder_task_id_reminder_key_deleted_at` | 唯一 | `(task_id, reminder_key, deleted_at)` | 同待办同提醒键唯一（防重） |
| `idx_wf_task_reminder_instance_id` | 普通 | `(instance_id)` | 按实例查提醒记录 |
| `idx_wf_task_reminder_status_created_at` | 普通 | `(status, created_at)` | 待发 / 失败重试用例扫描 |
| `idx_wf_task_reminder_status_reminded_at` | 普通 | `(status, reminded_at)` | 已提醒记录清理扫描 |

- 公共软删除索引 `idx_wf_task_reminder_deleted_at` 由元数据命名约定生成，不重复列出。
- 无物理外键；只提醒不自动通过（04_02 实现扫描作业与提醒链路）。

## 4. 分片 / 归档 / 建表 <a id="storage"></a>

- **分片**：不分片。
- **归档**：随流程实例归档（策略归阶段十三）。
- **建表**：随 `workflow:tenant` 链幂等建表落地（启动期自动建表 / `ops.init_schema`）。

## 5. 变更记录 <a id="revlog"></a>

| 日期 | 版本 | 变更 | 作者 |
| --- | --- | --- | --- |
| 2026-12-19 | v1 | 新建表结构（01_01）：待办超时提醒去重（`(task_id, reminder_key)`）与状态记录（实现归 04_02） | minjian |
| 2026-12-26 | v2 | 索引覆盖走查（14_03_01）：新增普通索引 `idx_wf_task_reminder_status_reminded_at`（status, reminded_at） | minjian |

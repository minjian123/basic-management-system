# wf_process_template（产品业务流程模板登记）

> BMS · 数据库设计 · 数据表设计

[文档首页](../../../文档首页.md) › [数据库设计总览](../01_数据库设计_总览.md) › [已设计数据表登记](../01_数据库设计_总览.md#tables-registry) › wf_process_template

## 1. 归属与依据 <a id="meta"></a>

| 项 | 值 |
| --- | --- |
| 归属库 | workflow 服务租户库 `bms_workflow_{code}`（归属部署单元 `workflow`） |
| 归属业务域 | `workflow`（工作流引擎） |
| 覆盖模块 | 16-工作流管理（产品自持业务流程模板登记 / 导入结果） |
| 上游依据 | [需求 01-1](../../../项目/09_工作流引擎/需求/01_需求_服务基座与引擎适配.md#r01-1)、[需求 02-4](../../../项目/09_工作流引擎/需求/02_需求_流程定义与版本.md#r02-4)、《[架构设计 · 工作流](../../架构设计/21_架构设计_子系统_工作流.md)》 |
| ORM 模型 | `bms_workflow.domains.workflow.models.process::WfProcessTemplate`（继承 `BaseModel`） |
| 状态 | 已设计 |
| 相关节点 | [16-工作流管理](../16_数据库设计_工作流管理.md)、[wf_process](wf_process.md) |

## 2. 字段 <a id="fields"></a>

公共字段继承 `BaseModel`（雪花 ID / 审计 / 软删除 / 乐观锁），下表业务字段之外不再重复展开公共字段语义。

| 字段 | 类型 | 可空 | 约束 / 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `id` | DECIMAL(38,0) | 否 | 主键，雪花 ID | 主键（ID） |
| `product_key` | VARCHAR(64) | 否 | 唯一（`uq_wf_process_template_product_template_version_deleted_at`） | 来源产品键（模板自持方） |
| `template_key` | VARCHAR(64) | 否 | 同上 | 模板键（产品内唯一标识） |
| `template_version` | VARCHAR(32) | 否 | 同上 | 模板版本（产品声明的模板版本） |
| `definition_key` | VARCHAR(64) | 否 | — | 导入后对应的流程定义标识 |
| `name` | VARCHAR(128) | 否 | 默认空串 | 流程名称 |
| `content_hash` | VARCHAR(64) | 否 | — | 模板内容摘要（SHA-256） |
| `import_status` | VARCHAR(16) | 否 | 默认 `imported` | 导入状态：`imported` 已导入 / `failed` 失败 |
| `process_id` | DECIMAL(38,0) | 是 | 逻辑外键 → `wf_process.id`（同库） | 关联的定义版本行 ID（失败为空） |
| `imported_version` | INT | 是 | — | 导入产生的流程版本号（与 `wf_process.definition_version` 一致） |
| `error_message` | VARCHAR(512) | 是 | — | 导入失败原因（失败不污染存量定义） |
| `imported_at` | DATETIME | 是 | — | 导入 / 登记结果时间（UTC） |
| `created_at` | DATETIME | 否 | 审计 | 创建时间（UTC） |
| `created_by` | DECIMAL(38,0) | 是 | 审计 | 创建人（雪花 ID） |
| `updated_at` | DATETIME | 否 | 审计 | 更新时间（UTC） |
| `updated_by` | DECIMAL(38,0) | 是 | 审计 | 修改人（雪花 ID） |
| `deleted_at` | DATETIME | 是 | 软删除（NULL=未删） | 软删除时间 |
| `version` | INT | 否 | 默认 1 | 乐观锁版本号（乐观锁；`BaseModel` 继承） |

## 3. 索引与约束 <a id="index"></a>

| 名称 | 类型 | 列 | 说明 |
| --- | --- | --- | --- |
| `uq_wf_process_template_product_template_version_deleted_at` | 唯一 | `(product_key, template_key, template_version, deleted_at)` | 同产品同模板同版本唯一（幂等跳过 / 异摘要拒绝依据） |
| `idx_wf_process_template_definition_key` | 普通 | `(definition_key)` | 按流程标识查模板登记 |
| `idx_wf_process_template_process_id` | 普通 | `(process_id)` | 按定义版本查来源模板 |

- 公共软删除索引 `idx_wf_process_template_deleted_at` 由元数据命名约定生成，不重复列出。
- 无物理外键；同模板同版本同摘要幂等跳过，同版本异摘要拒绝，失败不污染存量定义（02_04 实现）。

## 4. 分片 / 归档 / 建表 <a id="storage"></a>

- **分片**：不分片。
- **归档**：不归档（登记元数据量小）。
- **建表**：随 `workflow:tenant` 链幂等建表落地（启动期自动建表 / `ops.init_schema`）。

## 5. 变更记录 <a id="revlog"></a>

| 日期 | 版本 | 变更 | 作者 |
| --- | --- | --- | --- |
| 2026-12-19 | v1 | 新建表结构（01_01）：产品自持模板登记 / 幂等导入结果（实现归 02_04） | minjian |

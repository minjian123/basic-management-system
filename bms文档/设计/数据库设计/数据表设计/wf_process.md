# wf_process（流程定义与版本）

> BMS · 数据库设计 · 数据表设计

[文档首页](../../../文档首页.md) › [数据库设计总览](../01_数据库设计_总览.md) › [已设计数据表登记](../01_数据库设计_总览.md#tables-registry) › wf_process

## 1. 归属与依据 <a id="meta"></a>

| 项 | 值 |
| --- | --- |
| 归属库 | workflow 服务租户库 `bms_workflow_{code}`（归属部署单元 `workflow`） |
| 归属业务域 | `workflow`（工作流引擎） |
| 覆盖模块 | 16-工作流管理（流程定义草稿 / 版本发布 / 下架 / 历史） |
| 上游依据 | [需求 01-1](../../../项目/09_工作流引擎/需求/01_需求_服务基座与引擎适配.md#r01-1)、《[概要设计 · 工作流管理](../../概要设计/15_概要设计_工作流管理.md)》、《[架构设计 · 工作流](../../架构设计/21_架构设计_子系统_工作流.md)》 |
| ORM 模型 | `bms_workflow.domains.workflow.models.process::WfProcess`（继承 `BaseModel`） |
| 状态 | 已设计 |
| 相关节点 | [16-工作流管理](../16_数据库设计_工作流管理.md)、[wf_instance](wf_instance.md) |

## 2. 字段 <a id="fields"></a>

公共字段继承 `BaseModel`（雪花 ID / 审计 / 软删除 / 乐观锁），下表业务字段之外不再重复展开公共字段语义。

| 字段 | 类型 | 可空 | 约束 / 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `id` | DECIMAL(38,0) | 否 | 主键，雪花 ID | 主键（ID） |
| `definition_key` | VARCHAR(64) | 否 | 唯一（`uq_wf_process_definition_key_definition_version_deleted_at`） | 流程标识（同一流程多版本共享；与 `definition_version` 组合唯一） |
| `name` | VARCHAR(128) | 否 | — | 流程名称 |
| `bpmn_xml` | TEXT | 否 | 应用侧 ≤ 60000 字节（超限 60006） | BPMN 2.0 定义 XML（变量声明 / 节点属性随 XML 扩展属性保存，含 DI） |
| `definition_version` | INT | 否 | 默认 1 | 流程版本号（草稿占用 `max(definition_version)+1`；发布后只读固定；与 `wf_instance.definition_version` 同名同义） |
| `status` | VARCHAR(16) | 否 | 默认 `draft` | 状态：`draft` 草稿 / `published` 已发布 / `offline` 已下架 |
| `published_at` | DATETIME | 是 | — | 发布时间（UTC） |
| `offline_at` | DATETIME | 是 | — | 下架时间（UTC） |
| `remark` | VARCHAR(255) | 是 | — | 备注 / 版本说明 |
| `created_at` | DATETIME | 否 | 审计 | 创建时间（UTC） |
| `created_by` | DECIMAL(38,0) | 是 | 审计 | 创建人（雪花 ID） |
| `updated_at` | DATETIME | 否 | 审计 | 更新时间（UTC） |
| `updated_by` | DECIMAL(38,0) | 是 | 审计 | 修改人（雪花 ID） |
| `deleted_at` | DATETIME | 是 | 软删除（NULL=未删） | 软删除时间 |
| `version` | INT | 否 | 默认 1 | 乐观锁版本号（乐观锁；`BaseModel` 继承） |

## 3. 索引与约束 <a id="index"></a>

| 名称 | 类型 | 列 | 说明 |
| --- | --- | --- | --- |
| `uq_wf_process_definition_key_definition_version_deleted_at` | 唯一 | `(definition_key, definition_version, deleted_at)` | 同流程标识同版本唯一 |
| `idx_wf_process_definition_key_status_definition_version` | 普通 | `(definition_key, status, definition_version)` | 查草稿 / 最新已发布版本 |
| `idx_wf_process_status_updated_at` | 普通 | `(status, updated_at)` | 列表筛选与排序 |

- 公共软删除索引 `idx_wf_process_deleted_at` 由元数据命名约定生成，不重复列出。
- 无物理外键；`wf_instance.process_id` 逻辑引用本表 `id`（同库）。

## 4. 分片 / 归档 / 建表 <a id="storage"></a>

- **分片**：不分片（租户库隔离）。
- **归档**：不归档（定义数据体量小，随租户库保留；归档策略归阶段十三）。
- **建表**：随 `workflow:tenant` 链幂等建表落地（启动期自动建表 / `ops.init_schema`）。

## 5. 变更记录 <a id="revlog"></a>

| 日期 | 版本 | 变更 | 作者 |
| --- | --- | --- | --- |
| 2026-12-19 | v1 | 新建表结构（01_01 工作流服务工程、数据库设计与登记接入）：草稿 / 发布 / 下架单表承载；业务版本列定为 `definition_version`（业主确认，避免与 `BaseModel.version` 乐观锁列冲突，与 `wf_instance.definition_version` 同名同义） | minjian |

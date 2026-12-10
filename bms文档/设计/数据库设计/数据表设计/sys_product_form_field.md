# sys_product_form_field（产品表单字段声明）

> BMS · 数据库设计 · 数据表设计

[文档首页](../../../文档首页.md) › [数据库设计总览](../01_数据库设计_总览.md) › [已设计数据表登记](../01_数据库设计_总览.md#tables-registry) › sys_product_form_field

## 1. 归属与依据 <a id="meta"></a>

| 项 | 值 |
| --- | --- |
| 归属库 | 平台服务库 `bms_platform`（归属部署单元 `platform`） |
| 业务域 | 平台注册与目录（`platform_registry`） |
| 覆盖模块 | 07B-跨产品协同（第十一类声明明细，2026-12-10 新增） |
| 上游依据 | [07B 02_08 详细设计](../../../项目/07B_跨产品协同/任务/02_协同基座/02_协同基座_08_产品声明表单段/设计/01_详细设计_08_产品声明表单段.md) |
| ORM 模型 | `bms_core/models/platform/declaration.py::SysProductFormField`（继承 `BaseModel`） |
| 状态 | 待落库（随平台链自动建表 / `ops.init_schema`） |
| 相关表 | [sys_product_form](sys_product_form.md)、[sys_field](sys_field.md) |

- **语义**：一行 = 某产品声明的**一个表单字段**（第十一类记录的字段明细）。
- **归属按业务码关联**：明细归属列取 `form_code`（逻辑外键 → `sys_product_form.code`），**不设 `mid`**——《数据规范》「按业务码关联的子表不设 `mid`」；声明行由内容指纹对账，跨表不能依赖自增主键。
- **写入归属**：写方 = platform 服务（注册通道，随表单行一起同步）；读方 = 平台通用种子与表单取数端点。

## 2. 字段 <a id="fields"></a>

公共字段继承 `BaseModel`，下表不再重复说明其语义。

| 字段 | 类型 | 可空 | 约束 / 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `id` | DECIMAL(38,0) | 否 | 主键，雪花 ID | 主键 · **系统字段**：ID |
| `product_key` | VARCHAR(32) | 否 | 与 `form_code`、`field_key`、`deleted_at` 复合唯一 | 声明方产品键 |
| `form_code` | VARCHAR(64) | 否 | 索引 | 所属业务码（逻辑外键 → `sys_product_form.code`） |
| `field_key` | VARCHAR(64) | 否 | — | 字段键（同一表单内唯一；`^[a-z][a-z0-9_]*$`） |
| `name` | VARCHAR(128) | 否 | — | 字段名（默认文案） |
| `type` | VARCHAR(32) | 否 | — | 字段类型语义键（须在字段类型注册表内） |
| `sort` | INT | 否 | 默认 0 | 展示顺序（升序；同值按声明顺序） |
| `status` | VARCHAR(16) | 否 | 默认 `enabled` | 声明态（`enabled` / `disabled` / `retired`） |
| `created_at` / `created_by` | DATETIME / DECIMAL(38,0) | 否 / 是 | 审计 | 创建时间 / 创建人 |
| `updated_at` / `updated_by` | DATETIME / DECIMAL(38,0) | 否 / 是 | 审计 | 更新时间 / 更新人 |
| `deleted_at` | DATETIME | 是 | 软删除 | 软删除时间（NULL=未删） |
| `version` | INT | 否 | 默认 1 | 乐观锁版本 |

## 3. 索引与约束 <a id="index"></a>

| 名称 | 类型 | 列 | 说明 |
| --- | --- | --- | --- |
| `uq_sys_product_form_field_owner_code_key_deleted_at` | 唯一 | `(product_key, form_code, field_key, deleted_at)` | 同一产品同一表单内字段键唯一 |
| `idx_sys_product_form_field_form_code` | 普通 | `form_code` | 按业务码取字段（种子与取数端点） |

## 4. 分片 / 归档 / 建表 <a id="storage"></a>

- **分片 / 归档**：均不（行数量级为「产品数 × 表单数 × 字段数」，百位数以内）。
- **建表**：随 `platform:platform` 链幂等建表；运维 / CI 经 `ops.init_schema`。
- **同步语义**：声明新增 / 覆盖时按 `(product_key, form_code, field_key)` 原子 upsert，声明里没有的键置 `retired`；表单整体退役时其全部字段行置 `retired`（历史保留，不删行）。

> 本文档依《[文档生成规范](../../../规范/文档生成规范.md)》与《[数据库开发规范](../../../规范/数据库开发规范.md)》编写

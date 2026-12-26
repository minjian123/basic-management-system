# sys_product_form（产品表单声明）

> BMS · 数据库设计 · 数据表设计

[文档首页](../../../文档首页.md) › [数据库设计总览](../01_数据库设计_总览.md) › [已设计数据表登记](../01_数据库设计_总览.md#tables-registry) › sys_product_form

## 1. 归属与依据 <a id="meta"></a>

| 项 | 值 |
| --- | --- |
| 归属库 | 平台服务库 `bms_platform`（归属部署单元 `platform`） |
| 业务域 | 平台注册与目录（`platform_registry`） |
| 覆盖模块 | 07B-跨产品协同（第十一类声明，2026-12-10 新增） |
| 上游依据 | [07B 02_08 详细设计](../../../项目/07B_跨产品协同/任务/02_协同基座/02_协同基座_08_产品声明表单段/设计/01_详细设计_08_产品声明表单段.md) |
| ORM 模型 | `bms_core/models/platform/declaration.py::SysProductForm`（继承 `BaseModel`） |
| 状态 | 待落库（随平台链自动建表 / `ops.init_schema`） |
| 相关表 | [sys_product_form_field](sys_product_form_field.md)、[sys_business](sys_business.md)、[sys_form](sys_form.md) |

- **语义**：一行 = 某产品声明的**一个业务码 + 一张表单**（第十一类记录的表单侧）；字段明细落 `sys_product_form_field`。
- **写入归属**：写方 = platform 服务（注册通道）；读方 = 平台通用种子 `seed-product-forms`（按声明写 `sys_business` / `sys_form` / `sys_field`）与表单取数端点。
- **为什么落库**：平台通用种子跑在 ops 容器里、读的是**注册表快照**（`registry/projection.py` 只认 `RegistrySnapshot`），产品清单文件不在该容器内；不落库则声明永远到不了平台进程。

## 2. 字段 <a id="fields"></a>

公共字段继承 `BaseModel`，下表不再重复说明其语义。

| 字段 | 类型 | 可空 | 约束 / 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `id` | DECIMAL(38,0) | 否 | 主键，雪花 ID | 主键 · **系统字段**：ID |
| `product_key` | VARCHAR(32) | 否 | 与 `code`、`deleted_at` 复合唯一 | 声明方产品键 |
| `code` | VARCHAR(64) | 否 | 与 `deleted_at` 复合唯一（全局唯一） | 业务码（`sys_business.code`；跨产品撞键即拒） |
| `name` | VARCHAR(128) | 否 | — | 业务码显示名 |
| `declared_form_key` | VARCHAR(64) | 否 | — | 声明的表单键（清单 `form_key` 落库；`form_key` 系统字段只落业务实体表） |
| `component` | VARCHAR(255) | 是 | — | 表单视图组件标识（NULL = 只读投影无前端组件） |
| `status` | VARCHAR(16) | 否 | 默认 `enabled` | 声明态（`enabled` / `disabled` / `retired`；退役由未声明表达） |
| `content_hash` | CHAR(64) | 否 | — | 声明要素稳定哈希（含字段明细；未变不写） |
| `created_at` / `created_by` | DATETIME / DECIMAL(38,0) | 否 / 是 | 审计 | 创建时间 / 创建人 |
| `updated_at` / `updated_by` | DATETIME / DECIMAL(38,0) | 否 / 是 | 审计 | 更新时间 / 更新人 |
| `deleted_at` | DATETIME | 是 | 软删除 | 软删除时间（NULL=未删） |
| `version` | INT | 否 | 默认 1 | 乐观锁版本 |

## 3. 索引与约束 <a id="index"></a>

| 名称 | 类型 | 列 | 说明 |
| --- | --- | --- | --- |
| `uq_sys_product_form_owner_code_deleted_at` | 唯一 | `(product_key, code, deleted_at)` | 同一产品内业务码不重复声明 |
| `uq_sys_product_form_code_deleted_at` | 唯一 | `(code, deleted_at)` | 业务码**全局唯一**（跨产品撞键即拒，注册期校验） |

## 4. 分片 / 归档 / 建表 <a id="storage"></a>

- **分片 / 归档**：均不（行数量级为「产品数 × 每产品表单数」，十位数以内）。
- **建表**：随 `platform:platform` 链幂等建表；运维 / CI 经 `ops.init_schema`。
- **数据来源**：注册通道写入（产品上报 + 平台自身清单第十一类 `[[product_forms]]`）；**校验**：业务码跨产品唯一、字段非空且键唯一、字段类型在字段类型注册表内（装载期 + 注册期双处）。

## 5. 变更记录 <a id="revlog"></a>

| 日期 | 版本 | 变更 | 作者 |
| --- | --- | --- | --- |
| 2026-12-26 | v1 | 字段约束列 `content_hash`「索引」修正为「—」（实际比对在应用侧，无 DB 索引；未改表结构） | minjian |

> 本文档依《[文档生成规范](../../../规范/文档生成规范.md)》与《[数据库开发规范](../../../规范/数据库开发规范.md)》编写

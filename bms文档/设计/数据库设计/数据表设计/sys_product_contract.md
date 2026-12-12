# sys_product_contract（产品公开契约快照）

> BMS · 数据库设计 · 数据表设计

[文档首页](../../../文档首页.md) › [数据库设计总览](../01_数据库设计_总览.md) › [已设计数据表登记](../01_数据库设计_总览.md#tables-registry) › sys_product_contract

## 1. 归属与依据 <a id="meta"></a>

| 项 | 值 |
| --- | --- |
| 归属库 | 平台服务库 `bms_platform`（归属部署单元 `platform`） |
| 业务域 | 平台注册与目录（`platform_registry`） |
| 覆盖模块 | 07B-跨产品协同（部署期声明与契约登记通道，2026-12-11 新增） |
| 上游依据 | [07B 02_09 详细设计](../../../项目/07B_跨产品协同/任务/02_协同基座/02_协同基座_09_部署期声明与契约登记通道/设计/01_详细设计_09_部署期声明与契约登记通道.md) |
| ORM 模型 | `bms_core/models/platform/declaration.py::SysProductContract`（继承 `BaseModel`） |
| 状态 | 已设计（实施时随平台链自动建表 / `ops.init_schema`） |
| 相关表 | [sys_product](sys_product.md)、[sys_collaboration](sys_collaboration.md)、[sys_errcode](sys_errcode.md) |

- **语义**：一行 = 某产品上报的**一份公开契约快照**（OpenAPI JSON 原文 + 摘要 + 版本 + 上报时间），供注册期校验、重启后复校与审计复查。
- **写入归属**：写方 = platform 服务（注册通道，随产品全量声明上报写入）；读方 = 注册通道校验、平台启动复校、审计与排障。
- **为什么落库**：契约原先只在平台主机 `deploy/contracts/<产品>.json` 上按文件定位；产品清单改为随注册协议上报后，平台不能在启动期读产品仓文件，必须把契约留在平台库内才能「重启后仍可复校」。
- **不按租户**：契约是产品级全局声明，不落 `tenant_id`。
- **实施状态（2026-12-11）**：随 02_09 一并**暂缓**，归部署阶段；本表只保留设计，不在功能开发期建表 / 写模型。

## 2. 字段 <a id="fields"></a>

公共字段继承 `BaseModel`（雪花 ID / 审计 / 软删除 / 乐观锁），下表不再重复说明其语义。

| 字段 | 类型 | 可空 | 约束 / 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `id` | DECIMAL(38,0) | 否 | 主键，雪花 ID | 主键 · **系统字段**：ID |
| `product_key` | VARCHAR(32) | 否 | 与 `deleted_at` 复合唯一 | 声明方产品键（一份契约一条） |
| `service_key` | VARCHAR(64) | 否 | 索引 | 上报方服务键（与清单服务行一致） |
| `contract_version` | VARCHAR(16) | 是 | semver | 契约 `info.version`；缺失时为 NULL（不拒收，只告警） |
| `contract_digest` | CHAR(64) | 否 | 索引 | 契约原文 UTF-8 字节的 SHA-256（小写十六进制；同摘要不写库） |
| `contract_content` | TEXT | 否 | — | 契约原文（OpenAPI JSON 文本；按原文存储，供复校与审计） |
| `reported_at` | DATETIME | 否 | — | 本次上报时间（UTC） |
| `status` | VARCHAR(16) | 否 | 默认 `enabled` | 状态（`enabled` / `retired`） |
| `created_at` / `created_by` | DATETIME / DECIMAL(38,0) | 否 / 是 | 审计 | 创建时间 / 创建人 |
| `updated_at` / `updated_by` | DATETIME / DECIMAL(38,0) | 否 / 是 | 审计 | 更新时间 / 更新人 |
| `deleted_at` | DATETIME | 是 | 软删除 | 软删除时间（NULL=未删） |
| `version` | INT | 否 | 默认 1 | 乐观锁版本 |

- `contract_digest` 与 `contract_content` 同源：摘要按**收到的原文字节**计算，不重新序列化；同摘要重复上报零写入，异摘要覆盖并更新 `reported_at`。
- 不使用 `LONGTEXT` 等方言专用类型；超长契约（>64KB）按《数据规范》「超长文本独立成表」口径再评估，本期不预做。

## 3. 索引与约束 <a id="index"></a>

| 名称 | 类型 | 列 | 说明 |
| --- | --- | --- | --- |
| `uq_sys_product_contract_product_deleted_at` | 唯一 | `(product_key, deleted_at)` | 一个产品只保留一份有效契约快照 |
| `idx_sys_product_contract_service_status` | 普通 | `(service_key, status)` | 按服务取快照（启动复校 / 排障） |

## 4. 分片 / 归档 / 建表 <a id="storage"></a>

- **分片 / 归档**：均不（行数量级 = 已接入产品数）。
- **建表**：随 `platform:platform` 链幂等建表；运维 / CI 经 `ops.init_schema`。
- **数据来源**：注册通道写入（产品全量声明上报时随行）；**无其它写入口**。历史登记（02_09 之前已注册的产品）在下一次上报时补齐快照；未补齐前启动只告警、不拒启（迁移窗口口径见 02_09 详细设计 §3.2）。

> 本文档依《[文档生成规范](../../../规范/文档生成规范.md)》与《[数据库开发规范](../../../规范/数据库开发规范.md)》编写

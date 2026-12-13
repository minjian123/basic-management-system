# sys_seed_ledger（初始化项应用台账）

> BMS · 数据库设计 · 数据表设计

[文档首页](../../../文档首页.md) › [数据库设计总览](../01_数据库设计_总览.md) › [已设计数据表登记](../01_数据库设计_总览.md#tables-registry) › sys_seed_ledger

## 1. 归属与依据 <a id="meta"></a>

| 项 | 值 |
| --- | --- |
| 归属库 | **每个目标库一份**（平台库与各租户库同构；随各自建表链落地） |
| 业务域 | 初始化数据与装载（基座能力，不归业务域） |
| 覆盖模块 | 16-初始化数据与装载（R4 版本控制与幂等重放） |
| 上游依据 | [需求 16 R4](../../../项目/02_后端基座与服务化地基/需求/16_需求_初始化数据与装载.md#r4)、《[架构设计 · 初始化数据与装载](../../../设计/架构设计/43_架构设计_子系统_初始化数据与装载.md)》§8 |
| ORM 模型 | `bms_core/models/platform/seed_ledger.py::SysSeedLedger`（继承 `BaseModel`） |
| 状态 | 已落库（16-3：随 `platform:platform` / `platform:tenant` 链幂等建表；归属登记为基础设施表） |
| 相关表 | [sys_seed](sys_seed.md)（声明）、业务目标表（由种子写入） |

- **语义**：一行 = 「某个初始化项在**本库**的应用状态」——已应用版本、内容指纹、最近一次统计与执行形态。
- **为什么随目标库**：架构 43 §8.1 的判定以「库中状态」为准；离线脚本只能保证单库原子，台账必须与数据同库才能自洽；恢复单租户库后台账不随平台库漂移。
- **写入归属**：种子执行器与 SQL 脚本在同一分支事务内写入；不由业务代码写。
- **只记应用态**：不存声明内容（声明在 [sys_seed](sys_seed.md) 与数据文件），不存逐行业务数据。

## 2. 字段 <a id="fields"></a>

公共字段继承 `BaseModel`，下表不再重复说明其语义。

| 字段 | 类型 | 可空 | 约束 / 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `id` | DECIMAL(38,0) | 否 | 主键，雪花 ID | 主键 · **系统字段**：ID |
| `name` | VARCHAR(64) | 否 | `(name, deleted_at)` 复合唯一 | 种子名（与声明 `sys_seed.name` 同键） |
| `db_key` | VARCHAR(64) | 否 | — | 落库时展开后的目标库键（审计与对账用；同一库内冗余但便于导出核对） |
| `declared_version` | INT | 否 | 默认 1 | 已应用的声明版本 |
| `content_hash` | CHAR(64) | 否 | 索引 | 已应用内容的 SHA-256 指纹（声明要素 + 目标行值） |
| `applied_at` | DATETIME | 否 | — | 最近一次应用时间（UTC） |
| `source` | VARCHAR(8) | 否 | 默认 `engine` | 执行形态（`engine` 执行器 / `script` SQL 脚本） |
| `inserted_count` | INT | 否 | 默认 0 | 最近一次新建行数 |
| `updated_count` | INT | 否 | 默认 0 | 最近一次更新行数 |
| `skipped_count` | INT | 否 | 默认 0 | 最近一次跳过行数 |
| `retired_count` | INT | 否 | 默认 0 | 最近一次清退行数 |
| `created_at` / `created_by` | DATETIME / DECIMAL(38,0) | 否 / 是 | 审计 | 创建时间 / 创建人 |
| `updated_at` / `updated_by` | DATETIME / DECIMAL(38,0) | 否 / 是 | 审计 | 更新时间 / 更新人 |
| `deleted_at` | DATETIME | 是 | 软删除 | 软删除时间（NULL=未删；种子退役后清退台账用） |
| `version` | INT | 否 | 默认 1 | 乐观锁版本 |

## 3. 索引与约束 <a id="index"></a>

| 名称 | 类型 | 列 | 说明 |
| --- | --- | --- | --- |
| `uq_sys_seed_ledger_name_deleted_at` | 唯一 | `(name, deleted_at)` | 同一库内一个种子一行；软删除后可重建 |
| `idx_sys_seed_ledger_content_hash` | 普通 | `content_hash` | 按指纹排查「同内容多项 / 冲突定位」 |

- 无物理外键（`name` 逻辑引用声明表；声明表在平台库，台账在各自目标库，跨库不建外键）。
- 唯一性实际效力同全库口径：`deleted_at IS NULL` 时 `(name, deleted_at)` 不产生约束效果，由应用层按 `name` 判重后在同事务内写入。

## 4. 分片 / 归档 / 建表 <a id="storage"></a>

- **分片**：不分片（行数量级 = 种子数，单库几十行）。
- **归档**：不归档；种子退役时台账行随清退口径软删除。
- **建表**：平台库随 `platform:platform` 链、租户库随 `platform:tenant` 链幂等建表；运维 / CI 经 `ops.init_schema`。
  **归属登记为基础设施表**（`bms_core/services/table_registry.py::TABLE_OWNERSHIP`，`owner=*` /
  `datasource=both` / `domain` 空），故平台库与各租户库的部署单元建表集都会包含本表；归档库不建（无种子写入）。
- **脚本形态**：SQL 脚本内的台账写入与本表字段同源；脚本只写本库台账，不跨库写平台台账。

## 5. 变更记录 <a id="revlog"></a>

| 日期 | 版本 | 变更 | 作者 |
| --- | --- | --- | --- |
| 2026-12-12 | v1 | 新建表结构（每目标库一份；`(name, deleted_at)` 唯一 + `content_hash` 索引；四类统计计数 + 执行形态） | minjian |
| 2026-12-13 | v2 | 16-3 落库：补 ORM 模型 `SysSeedLedger` 与基础设施表归属登记（`owner=*` / `datasource=both` / `domain` 空），明确平台库与各租户库建表、归档库不建；字段与唯一键不变 | minjian |

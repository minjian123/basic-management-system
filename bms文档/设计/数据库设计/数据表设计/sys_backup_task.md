# sys_backup_task（备份任务配置表）

> BMS · 数据库设计 · 数据表设计

[文档首页](../../../文档首页.md) › [数据库设计总览](../01_数据库设计_总览.md) › [已设计数据表登记](../01_数据库设计_总览.md#tables-registry) › sys_backup_task

## 1. 归属与依据 <a id="meta"></a>

| 项 | 值 |
| --- | --- |
| 归属库 | 平台服务库 `bms_platform`（归属部署单元 `platform`） |
| 归属业务域 | `backup`（备份管理） |
| 覆盖模块 | 32-备份管理（任务配置） |
| 上游依据 | [需求 01-1](../../../项目/13_分布式与监控/需求/01_需求_工程基线与数据设计.md#r01-1)、[需求 05-1](../../../项目/13_分布式与监控/需求/05_需求_备份管理.md#r05-1)、[《概要设计 · 备份管理》](../../概要设计/31_概要设计_备份管理.md)、[《架构设计 · 部署与运维》](../../架构设计/33_架构设计_部署与运维.md)「备份与恢复」节 |
| ORM 模型 | `bms_core/models/platform/backup.py::SysBackupTask`（继承 `BaseModel`） |
| 状态 | 已设计（随 01_01 转 `enabled` 进 platform 服务平台链，启动期自动建表 / `ops.init_schema`） |
| 相关节点 | [32-备份管理](../32_数据库设计_备份管理.md)、[sys_backup_log](sys_backup_log.md)、[数据库设计总览](../01_数据库设计_总览.md)「已设计数据表登记」 |

> **落库位置口径例外**：本表落**平台服务库** `bms_platform`（`owner=platform`、`domain=backup`、`datasource=platform`），与 `sys_archive_policy` / `sys_archive_log` 的平台库例外同口径；为平台级跨租户治理数据，不设 `tenant_id`。

## 2. 字段 <a id="fields"></a>

公共字段继承 `BaseModel`（雪花 ID / 审计 / 软删除 / 乐观锁），下表逐行列出字段（语义见《数据规范》）。

| 字段 | 类型 | 可空 | 约束 / 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `id` | DECIMAL(38,0) | 否 | 主键，雪花 ID | 主键（任务标识） |
| `name` | VARCHAR(128) | 否 | 与 `deleted_at` 复合唯一 | 任务名称（唯一） |
| `cron` | VARCHAR(64) | 否 | — | 调度表达式（标准 5 段；合法性校验在服务层，归 05_01） |
| `target` | VARCHAR(16) | 否 | 默认 `db` | 备份目标（`db` 数据库 / `minio` 对象存储） |
| `retention_days` | INT | 否 | 默认 30 | 备份产物保留天数（范围校验在服务层，归 05_01） |
| `status` | VARCHAR(16) | 否 | 默认 `enabled` | 任务状态（`enabled` / `disabled`） |
| `next_run_at` | DATETIME | 是 | — | 下次到期时间（UTC；`NULL` = 尚未计算 / 仅手动触发；调度维护口径归 05_01） |
| `last_run_at` | DATETIME | 是 | — | 最近一次执行 / 派发时间（UTC） |
| `remark` | VARCHAR(4000) | 是 | — | 备注 |
| `created_at` | DATETIME | 否 | 审计 | 创建时间（UTC） |
| `created_by` | DECIMAL(38,0) | 是 | 审计 | 创建人 |
| `updated_at` | DATETIME | 否 | 审计 | 更新时间（UTC） |
| `updated_by` | DECIMAL(38,0) | 是 | 审计 | 更新人 |
| `deleted_at` | DATETIME | 是 | 软删除（NULL=未删） | 软删除时间 |
| `version` | INT | 否 | 默认 1 | 乐观锁版本 |

## 3. 索引与约束 <a id="index"></a>

| 名称 | 类型 | 列 | 说明 |
| --- | --- | --- | --- |
| `uq_sys_backup_task_name_deleted_at` | 唯一 | `(name, deleted_at)` | 任务名称唯一（软删除后可复用） |
| `idx_sys_backup_task_status_next_run_at` | 普通 | `(status, next_run_at)` | 启用任务到期扫描 / 启停筛选 |

- 无物理外键。
- 公共软删除索引 `idx_sys_backup_task_deleted_at` 由元数据命名约定生成（本表不重复列）；业务索引 2 + 公共 1 = 3 个（≤ 5）。

## 4. 分片 / 归档 / 建表 <a id="storage"></a>

- **分片**：不分片（任务数量级小，平台级单表）。
- **归档**：本表不归档（治理配置，随平台库备份保留）。
- **保留**：按需软删除；不设物理清理任务（运营审计依赖任务记录与执行记录关联）。
- **建表**：进入 platform 服务**平台链**，由启动期自动建表 / `ops.init_schema` 幂等建表（`sys_table_ownership.status = enabled`）；不新增历史迁移脚本。

## 5. 变更记录 <a id="revlog"></a>

| 日期 | 版本 | 变更 | 作者 |
| --- | --- | --- | --- |
| 2026-12-25 | v1 | 新建（01_01）：备份任务配置表落平台库（平台库例外）；`next_run_at` 预留、`name` 复合唯一与 `(status, next_run_at)` 索引 | minjian |

> 数据表设计 · 与《数据库开发规范》「数据表文件规范」节配套

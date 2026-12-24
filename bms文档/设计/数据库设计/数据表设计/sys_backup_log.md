# sys_backup_log（备份执行记录表）

> BMS · 数据库设计 · 数据表设计

[文档首页](../../../文档首页.md) › [数据库设计总览](../01_数据库设计_总览.md) › [已设计数据表登记](../01_数据库设计_总览.md#tables-registry) › sys_backup_log

## 1. 归属与依据 <a id="meta"></a>

| 项 | 值 |
| --- | --- |
| 归属库 | 平台服务库 `bms_platform`（归属部署单元 `platform`） |
| 归属业务域 | `backup`（备份管理） |
| 覆盖模块 | 32-备份管理（执行记录 / 保留期清理 / 恢复演练登记） |
| 上游依据 | [需求 01-1](../../../项目/13_分布式与监控/需求/01_需求_工程基线与数据设计.md#r01-1)、[需求 05-2](../../../项目/13_分布式与监控/需求/05_需求_备份管理.md#r05-2)、[需求 05-3](../../../项目/13_分布式与监控/需求/05_需求_备份管理.md#r05-3)、[《概要设计 · 备份管理》](../../概要设计/31_概要设计_备份管理.md)、[《架构设计 · 部署与运维》](../../架构设计/33_架构设计_部署与运维.md)「备份与恢复」节 |
| ORM 模型 | `bms_core/models/platform/backup.py::SysBackupLog`（继承 `BaseModel`） |
| 状态 | 已设计（随 01_01 转 `enabled` 进 platform 服务平台链，启动期自动建表 / `ops.init_schema`） |
| 相关节点 | [32-备份管理](../32_数据库设计_备份管理.md)、[sys_backup_task](sys_backup_task.md)、[数据库设计总览](../01_数据库设计_总览.md)「已设计数据表登记」 |

> **落库位置口径例外**：本表落**平台服务库** `bms_platform`（`owner=platform`、`domain=backup`、`datasource=platform`），与 `sys_archive_log` 的平台库例外同口径；为平台级跨租户运维数据，不设 `tenant_id`。

## 2. 字段 <a id="fields"></a>

公共字段继承 `BaseModel`（雪花 ID / 审计 / 软删除 / 乐观锁），下表逐行列出字段（语义见《数据规范》）。

| 字段 | 类型 | 可空 | 约束 / 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `id` | DECIMAL(38,0) | 否 | 主键，雪花 ID | 主键（执行记录标识） |
| `task_id` | DECIMAL(38,0) | 否 | `idx_sys_backup_log_task_started` 首列 | 备份任务 ID（逻辑外键 → `sys_backup_task.id`，同库） |
| `target` | VARCHAR(16) | 否 | `idx_sys_backup_log_target_started` 首列 | 执行时目标快照（`db` / `minio`） |
| `trigger_source` | VARCHAR(16) | 否 | 默认 `schedule` | 触发来源（`schedule` / `manual`） |
| `status` | VARCHAR(16) | 否 | 默认 `running` | 执行状态（`running` / `success` / `failed` / `skipped`） |
| `file_key` | VARCHAR(512) | 是 | — | 备份产物对象 key（失败为空；对象清理后保留历史 key） |
| `size` | BIGINT | 是 | — | 备份产物字节数（失败为空；成功 ≥ 0） |
| `cost_time` | INT | 是 | — | 耗时（毫秒） |
| `started_at` | DATETIME | 是 | — | 实际开始时间（UTC；触发建记录时为空） |
| `finished_at` | DATETIME | 是 | — | 完成时间（UTC） |
| `error_msg` | VARCHAR(512) | 是 | — | 失败摘要（截断 512） |
| `retention_until` | DATETIME | 是 | — | 产物保留到期时刻（UTC；备份成功时按当时任务保留天数快照） |
| `disposed_at` | DATETIME | 是 | — | 过期产物清理时刻（UTC；清理成功回填，幂等依据） |
| `restore_verified_at` | DATETIME | 是 | — | 恢复演练验证时间（UTC；仅成功状态备份记录可登记） |
| `created_at` | DATETIME | 否 | 审计 | 创建时间（UTC） |
| `created_by` | DECIMAL(38,0) | 是 | 审计 | 创建人（手动触发时记录操作人） |
| `updated_at` | DATETIME | 否 | 审计 | 更新时间（UTC） |
| `updated_by` | DECIMAL(38,0) | 是 | 审计 | 更新人（恢复演练登记时记录操作人） |
| `deleted_at` | DATETIME | 是 | 软删除（NULL=未删） | 软删除时间 |
| `version` | INT | 否 | 默认 1 | 乐观锁版本 |

## 3. 索引与约束 <a id="index"></a>

| 名称 | 类型 | 列 | 说明 |
| --- | --- | --- | --- |
| `idx_sys_backup_log_task_started` | 普通 | `(task_id, started_at)` | 按任务查执行历史并按开始时间排序 / 时间范围筛选 |
| `idx_sys_backup_log_status_started` | 普通 | `(status, started_at)` | 按状态筛选与失败 / 运行中检索 |
| `idx_sys_backup_log_target_started` | 普通 | `(target, started_at)` | 按目标类型筛选执行记录 |
| `idx_sys_backup_log_retention` | 普通 | `(disposed_at, retention_until)` | 过期产物清理扫描（未处置且到期） |

- 无物理外键；`task_id` 为逻辑外键（`sys_backup_task.id`，同库）。
- 公共软删除索引 `idx_sys_backup_log_deleted_at` 由元数据命名约定生成（本表不重复列）；业务索引 4 + 公共 1 = 5 个（≤ 5）。

## 4. 分片 / 归档 / 建表 <a id="storage"></a>

- **分片**：不分片（执行记录量级小；超阈值再评估按月分片）。
- **归档**：本表不归档（执行与清理 / 恢复演练留痕，随平台库备份保留）。
- **保留**：清理过期备份对象时**保留记录行**并回填 `disposed_at`；不随对象删除物理删除行。
- **建表**：进入 platform 服务**平台链**，由启动期自动建表 / `ops.init_schema` 幂等建表（`sys_table_ownership.status = enabled`）；不新增历史迁移脚本。

## 5. 变更记录 <a id="revlog"></a>

| 日期 | 版本 | 变更 | 作者 |
| --- | --- | --- | --- |
| 2026-12-25 | v1 | 新建（01_01）：执行记录表落平台库（平台库例外）；含触发来源、状态四态、保留到期 / 清理处置、恢复演练验证时间与四个业务索引 | minjian |

> 数据表设计 · 与《数据库开发规范》「数据表文件规范」节配套

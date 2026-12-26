# sys_seed（初始化项声明）

> BMS · 数据库设计 · 数据表设计

[文档首页](../../../文档首页.md) › [数据库设计总览](../01_数据库设计_总览.md) › [已设计数据表登记](../01_数据库设计_总览.md#tables-registry) › sys_seed

## 1. 归属与依据 <a id="meta"></a>

| 项 | 值 |
| --- | --- |
| 归属库 | 平台服务库 `bms_platform`（归属部署单元 `platform`） |
| 业务域 | 平台注册与目录（`platform_registry`） |
| 覆盖模块 | 07B-跨产品协同（产品自注册通道）、16-初始化数据与装载 |
| 上游依据 | [需求 02-3](../../../项目/07B_跨产品协同/需求/02_需求_协同基座.md#r02-3)、[需求 02-6](../../../项目/07B_跨产品协同/需求/02_需求_协同基座.md#r02-6)、[需求 16 R2](../../../项目/02_后端基座与服务化地基/需求/16_需求_初始化数据与装载.md#r2)、《[16-1 详细设计](../../../项目/02_后端基座与服务化地基/任务/16_初始化数据与装载/16_初始化数据与装载_01_声明归属与按库分类发行/设计/01_详细设计_01_声明归属与按库分类发行.md)》 |
| ORM 模型 | `bms_core/models/platform/declaration.py::SysSeed`（继承 `BaseModel`） |
| 状态 | 待落库（随平台链自动建表 / `ops.init_schema`） |
| 相关表 | [sys_seed_ledger](sys_seed_ledger.md)、[sys_module](sys_module.md) |

- **语义**：一行 = 一个初始化项声明（第六类记录）；声明 = 归属 / 库类别 / 数据文件或执行入口 / 依赖顺序 / 版本与幂等口径，内容归声明方仓库自持。
- **写入归属**：写方 = platform 服务（注册通道）。读方 = 种子编排（`16-2`，一个 XA 全局事务内串行执行）与脚本渲染（`16-4`）。
- **只存声明不存数据**：种子数据由数据文件（`kind=data`）或执行入口（`kind=code`）提供，本表不承载种子内容；应用态记 [sys_seed_ledger](sys_seed_ledger.md)。

## 2. 字段 <a id="fields"></a>

公共字段继承 `BaseModel`，下表不再重复说明其语义。

| 字段 | 类型 | 可空 | 约束 / 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `id` | DECIMAL(38,0) | 否 | 主键，雪花 ID | 主键 · **系统字段**：ID |
| `name` | VARCHAR(64) | 否 | 全局唯一（含 `deleted_at`） | 种子名（与平台自身种子共用命名空间） |
| `product_key` | VARCHAR(32) | 否 | 索引 | 声明方产品键（执行身份来源） |
| `service` | VARCHAR(64) | 否 | — | 执行服务键（决定 XA 分支参与方） |
| `db_key` | VARCHAR(64) | 否 | — | 目标库键（支持 `{tenant}` 占位） |
| `db_kind` | VARCHAR(16) | 是 | — | 库类别（`platform` / `tenant`）；空表示按 `db_key` 前缀派生，非空时校验前缀一致 |
| `owner_level` | VARCHAR(16) | 是 | — | 归属层级（`platform` / `service` / `product`），决定数据包目录与变更权 |
| `kind` | VARCHAR(8) | 否 | 默认 `code` | 载体（`data` = 数据文件；`code` = 执行入口，平台声明须写理由） |
| `data_file` | VARCHAR(255) | 是 | — | 数据文件相对路径（`kind=data` 必填） |
| `code_reason` | VARCHAR(500) | 是 | — | 代码例外理由（`kind=code` 必填） |
| `module` | VARCHAR(255) | 是 | — | 入口模块点分路径（`kind=code` 必填；`kind=data` 装载器填通用执行器） |
| `entry` | VARCHAR(64) | 是 | — | 入口函数名（同上） |
| `op` | VARCHAR(64) | 是 | 默认同 `name` | 分支操作名（编排器登记用） |
| `after` | TEXT | 是 | JSON 数组 | 依赖的种子名（拓扑排序） |
| `description` | VARCHAR(255) | 是 | — | 说明（审计读用） |
| `tables` | TEXT | 是 | JSON 对象 | 目标表 → 自然键（编排器做执行前后对比、逐项统计） |
| `declared_version` | INT | 否 | 默认 1 | 版本戳（由维护者显式提升；**不是乐观锁 `version`**） |
| `policy` | VARCHAR(16) | 否 | 默认空串 | 幂等口径（`insert_only` / `correct` / `retirable`）；`kind=data` 装载期必填，`kind=code` 由入口自持 |
| `preserve` | TEXT | 是 | JSON 数组 | `correct` 时不覆盖的运行期列（如 `status`） |
| `environments` | VARCHAR(128) | 否 | 默认空串（不限制） | 适用环境（逗号分隔；演示资产为 `dev`），与 `BMS_ENV` 比对选种 |
| `status` | VARCHAR(16) | 否 | 默认 `enabled` | 状态（`enabled` / `retired`） |
| `content_hash` | CHAR(64) | 否 | — | 声明内容稳定哈希（未变不写） |
| `created_at` / `created_by` | DATETIME / DECIMAL(38,0) | 否 / 是 | 审计 | 创建时间 / 创建人 |
| `updated_at` / `updated_by` | DATETIME / DECIMAL(38,0) | 否 / 是 | 审计 | 更新时间 / 更新人 |
| `deleted_at` | DATETIME | 是 | 软删除 | 软删除时间（NULL=未删） |
| `version` | INT | 否 | 默认 1 | 乐观锁版本 |

## 3. 索引与约束 <a id="index"></a>

| 名称 | 类型 | 列 | 说明 |
| --- | --- | --- | --- |
| `uq_sys_seed_name_deleted_at` | 唯一 | `(name, deleted_at)` | 种子名全局唯一（平台种子与产品种子同空间） |
| `idx_sys_seed_product_status` | 普通 | `(product_key, status)` | 按声明方取全量（注册对账 / 整体退役） |
| `idx_sys_seed_select` | 普通 | `(owner_level, db_kind, status)` | 选种按归属层级与库类别筛选 |

- `after` 的引用完整性由编排器拓扑排序时校验（不建物理外键）。
- `db_kind` 与 `db_key` 前缀的一致性、`kind` 与 `data_file` / `code_reason` / `module`+`entry` 的配套关系由装载期校验，不建数据库检查约束（跨方言表达差异大）。

## 4. 分片 / 归档 / 建表 <a id="storage"></a>

- **分片 / 归档**：均不（行数量级为「产品数 × 种子数」）。
- **建表**：随 `platform:platform` 链幂等建表；运维 / CI 经 `ops.init_schema`。
- **数据来源**：注册通道写入；执行由 `python -m ops.seed_platform` 统一编排（`16-2`），脚本由 `python -m ops.render_seed_sql` 渲染（`16-4`）。

## 5. 变更记录 <a id="revlog"></a>

| 日期 | 版本 | 变更 | 作者 |
| --- | --- | --- | --- |
| 2026-10-28 | v1 | 新建表结构（第六类记录：种子声明；`(name, deleted_at)` 唯一 + `(product_key, status)` 索引） | minjian |
| 2026-12-12 | v2 | 需求 16 扩展声明字段：`db_kind` / `owner_level` / `kind` / `data_file` / `code_reason` / `declared_version` / `policy` / `preserve` / `environments`；`module` / `entry` 改可空（`kind=data` 由装载器填通用执行器）；新增 `(owner_level, db_kind, status)` 索引；关联应用台账 [sys_seed_ledger](sys_seed_ledger.md) | minjian |
| 2026-12-26 | v3 | 索引覆盖走查（14_03_01）：表文件既有索引声明（`idx_sys_seed_product_status`、`idx_sys_seed_select`）补齐模型声明与建表落地（表结构口径不变）；字段约束列 `content_hash`「索引」修正为「—」（实际比对在应用侧，无 DB 索引；未改表结构） | minjian |

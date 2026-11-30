# sys_field（表单字段）

> BMS · 数据库设计 · 数据表设计

[文档首页](../../../文档首页.md) › [数据库设计总览](../01_数据库设计_总览.md) › [已设计数据表登记](../01_数据库设计_总览.md#tables-registry) › sys_field

## 1. 归属与依据 <a id="meta"></a>

| 项 | 值 |
| --- | --- |
| 归属库 | 平台库 `bms_platform`（归属部署单元 `platform`） |
| 覆盖模块 | 08-菜单管理（字段实体与字段权限依据） |
| 上游依据 | 《[概要设计 · 菜单管理](../../概要设计/07_概要设计_菜单管理.md)》、《[架构设计 · 权限计算引擎](../../架构设计/15_架构设计_子系统_权限计算引擎.md)》「字段权限」节、《[需求 07-5](../../../项目/07_RBAC基础模块/需求/03_需求_菜单与权限.md#r07-5)》 |
| ORM 模型 | `bms_core/models/platform/menu.py::SysField`（继承 `BaseModel`；基座共享模型，14_01 下沉） |
| 状态 | 已落库（表文件与平台链迁移 `0007_menu_metadata` 就绪；真库随部署窗口） |
| 相关节点 | [数据库设计总览](../01_数据库设计_总览.md)「核心表清单总表 · 平台库」、[sys_form](sys_form.md)、[sys_field_i18n](sys_field_i18n.md) |

## 2. 字段 <a id="fields"></a>

公共字段继承 `BaseModel`（雪花 ID / 审计 / 软删除 / 乐观锁），下表不再重复说明其语义。

| 字段 | 类型 | 可空 | 约束 / 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `id` | DECIMAL(38,0) | 否 | 主键，雪花 ID | 主键 · **系统字段**：ID |
| `mid` | DECIMAL(38,0) | 否 | `(mid, field_key, deleted_at)` 复合唯一；建索引 | 所属表单 ID（逻辑外键 → `sys_form.id`） · **系统字段**：主表 ID（明细归属） |
| `field_key` | VARCHAR(64) | 否 | 同上 | 字段键（表单内唯一，如 `username`、`status`） |
| `name` | VARCHAR(128) | 否 | — | 字段名（**按优先级兜底派生的快照**：系统默认语言 → 必填语言 → 首个有值语言；写侧只提交「locale → 文案」映射，多语言见 `sys_field_i18n`） |
| `type` | VARCHAR(32) | 否 | — | 字段类型（组件语义键，如 `text` / `option` / `option_multi` / `dict` / `dict_multi` / `datetime` / `switch`；枚举旧名 `select` / `multi_select` 已于 2026-10-21 更名并迁移） |
| `sort` | INT | 否 | 默认 `0` | 同表内排序（升序） · **系统字段**：行序（明细排序） |
| `status` | VARCHAR(16) | 否 | 默认 `enabled` | 状态：`enabled` / `disabled` · **系统字段**：状态（通用可选） |
| `help_key` | VARCHAR(255) | 是 | 无默认；`NULL` = 未登记 | 帮助锚点（字段级五段式标识；格式与跨表唯一性由应用校验） |
| `parent_id` | DECIMAL(38,0) | 是 | — | 上级明细 ID（自引用同表 `id`；本表无层级，按明细系统字段口径保留） · **系统字段**：上级明细 ID |
| `created_at` | DATETIME | 否 | 审计 | 创建时间（UTC） · **系统字段**：审计字段 |
| `created_by` | DECIMAL(38,0) | 是 | 审计 | 创建人 · **系统字段**：审计字段 |
| `updated_at` | DATETIME | 否 | 审计 | 更新时间（UTC） · **系统字段**：审计字段 |
| `updated_by` | DECIMAL(38,0) | 是 | 审计 | 更新人 · **系统字段**：审计字段 |
| `deleted_at` | DATETIME | 是 | 软删除（NULL=未删） | 软删除时间（NULL=未删） · **系统字段**：软删除 |
| `version` | INT | 否 | 默认 1 | 乐观锁版本 · **系统字段**：版本号 |

## 3. 索引与约束 <a id="index"></a>

| 名称 | 类型 | 列 | 说明 |
| --- | --- | --- | --- |
| `uq_sys_field_mid_key_deleted_at` | 唯一 | `(mid, field_key, deleted_at)` | 同表单内字段键唯一（软删除后可复用） |
| `idx_sys_field_mid` | 普通 | `mid` | 按表单列示字段 |

- 无物理外键；`mid` 为逻辑外键（`sys_form.id`），同库。
- 字段权限：授予存 `sys_role_field`（role_id + mid + field_id + visible + editable，归角色管理），**默认全部可见可编辑、授予后收窄**；读时过滤 / 写时校验在权限计算侧落地。

## 4. 分片 / 归档 / 建表 <a id="storage"></a>

- **分片**：不分片（平台库常驻）。
- **归档**：不归档（权限元数据）。
- **建表**：随 **`platform:platform` 链**幂等建表落地（表集经表归属登记派生；**历史迁移脚本已随 06_05 清空**，结构以模型为唯一事实源）；启动期按服务表集自动建表、运维 / CI 经 `ops.init_schema`；开发 / 演示库一律删库重建。

## 5. 变更记录 <a id="revlog"></a>

| 日期 | 版本 | 变更 | 作者 |
| --- | --- | --- | --- |
| 2026-10-04 | v1 | 新建表结构（平台库；随平台链 `0007_menu_metadata` 迁移落地） | minjian |
| 2026-10-11 | v2 | 系统字段对齐（02_11）：增 `parent_id`（上级明细 ID）；随 `platform:platform` 链 `0010_system_fields_form_key` | minjian |
| 2026-10-22 | v3 | ORM 模型落点迁基座共享 `bms_core/models/platform/menu.py`（14_01 整包下沉；表名 / 字段 / 索引 / 归属不变） | minjian |
| 2026-11-01 | v4 | 雪花 ID 列（主键 / 逻辑外键 / `tenant_id` / 审计人 / `parent_id`）类型 `BIGINT` → `DECIMAL(38,0)`（126 位；SQLite 测试库 38 位补零 `TEXT`） | minjian |
| 2026-11-17 | v5 | 增 `help_key`（VARCHAR(255)，可空）：字段级帮助锚点（08_01）；格式与跨表唯一性由应用校验 | minjian |
| 2026-11-30 | v6 | 明细归属列 `form_id` → `mid`（02_15 明细归属列 mid 收口；口径见《数据库开发规范》「系统字段」节） | minjian |
> 数据表设计 · 与《数据库开发规范》「数据表文件规范」节配套

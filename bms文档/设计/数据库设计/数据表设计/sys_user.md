# sys_user（用户最小模型）

> BMS · 数据库设计 · 数据表设计

[文档首页](../../../文档首页.md) › [数据库设计总览](../01_数据库设计_总览.md) › [已设计数据表登记](../01_数据库设计_总览.md#tables-registry) › sys_user

## 1. 归属与依据 <a id="meta"></a>

| 项 | 值 |
| --- | --- |
| 归属库 | platform 服务租户库 `bms_platform_{code}`（归属部署单元 `platform`）；**02_05 由 mdm 服务租户库迁入**（用户＝系统账号，属权限 / 身份体系） |
| 覆盖模块 | 03-用户管理（本表只承载本地登录所需最小字段；完整用户档案随用户管理阶段扩展） |
| 上游依据 | [需求 01-3](../../../项目/06_认证与安全/需求/01_需求_认证与会话.md#r01-3)、《架构设计 · 认证与会话》「密码与账号策略」节、[需求 07-10](../../../项目/07_RBAC基础模块/需求/02_需求_用户与角色.md#r07-10) |
| ORM 模型 | `bms_core/models/platform/user.py::SysUser`（继承 `BaseModel`；基座共享模型，14_01 下沉） |
| 状态 | 已落库（`platform:tenant` 链迁移 `0008_user_tables`（建表），2026-10-07；原 `mdm:tenant` 链 `0001_sys_user` / `0002_password_policy_and_account_lock` / `0003_sys_user_reset_contact` 保留为历史，`0006_drop_user_tables` 删表） |
| 相关节点 | [数据库设计总览](../01_数据库设计_总览.md)「核心表清单总表 · 租户库」、[架构 14-认证与会话](../../架构设计/14_架构设计_子系统_认证与会话.md) |

## 2. 字段 <a id="fields"></a>

公共字段继承 `BaseModel`（雪花 ID / 审计 / 软删除 / 乐观锁），下表不再重复说明其语义。

| 字段 | 类型 | 可空 | 约束 / 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `id` | DECIMAL(38,0) | 否 | 主键，雪花 ID | 主键 · **系统字段**：ID |
| `form_key` | VARCHAR(64) | 否 | `(form_key, deleted_at)` 复合唯一 | 表单标识（**多表联合判别列**；全局唯一、保存后不变） · **系统字段**：表单标识 |
| `code` | VARCHAR(64) | 否 | 与 `deleted_at` 复合唯一 | 登录账号（唯一；软删除后可复用）。**DB 列名 `code`，ORM 属性与契约字段名仍为 `username`** · **系统字段**：代码 |
| `password_hash` | VARCHAR(255) | 否 | — | 口令哈希（PBKDF2 自描述串；**SSO JIT 建号存不可登录占位** `!sso`，非 PBKDF2 串，本地登录校验恒失败，「是否 SSO 账号」以 `sys_user_identity` 绑定为事实源） |
| `name` | VARCHAR(128) | 否 | — | 用户昵称 / 显示名 |
| `status` | VARCHAR(16) | 否 | 默认 `enabled` | 状态（`enabled` / `disabled`） |
| `failed_count` | INT | 否 | 默认 0 | 连续登录失败次数 |
| `locked_until` | DATETIME | 是 | — | 锁定到期时间（UTC；NULL=未锁） |
| `pwd_changed_at` | DATETIME | 是 | — | 密码最近变更时间（UTC） |
| `pwd_history` | TEXT | 是 | — | 历史密码哈希（JSON 数组，仅应用侧读写；不参与库内检索，故用 TEXT 取最大跨方言安全） |
| `pwd_reset_required` | BOOLEAN | 否 | 默认 `false` | 是否需强制改密（登录判定密码超期置真，改密成功清假） |
| `last_login_at` | DATETIME | 是 | — | 最近登录时间（UTC） |
| `email` | VARCHAR(255) | 是 | — | 邮箱（找回密码通道；维护入口 / 唯一性与格式校验归用户管理阶段） |
| `phone` | VARCHAR(32) | 是 | — | 手机号（找回密码通道；维护入口 / 唯一性与格式校验归用户管理阶段） |
| `locale` | VARCHAR(16) | 是 | — | 语言偏好（IETF 标准形态，如 `zh-CN`；须已登记且启用，比较大小写不敏感） |
| `timezone` | VARCHAR(64) | 是 | — | 时区偏好（IANA 标识，如 `Asia/Shanghai`；写入前经 `zoneinfo` 白名单校验，非法即拒 `44009`；NULL=未设置，按生效语言派生） |
| `parent_id` | DECIMAL(38,0) | 是 | — | 上级字典 ID（自引用同表 `id`；顶层 NULL；本表无层级，按系统字段口径保留） · **系统字段**：上级字典 ID |
| `created_at` | DATETIME | 否 | 审计 | 创建时间（UTC） · **系统字段**：审计字段 |
| `created_by` | DECIMAL(38,0) | 是 | 审计 | 创建人 |
| `updated_at` | DATETIME | 否 | 审计 | 更新时间（UTC） |
| `updated_by` | DECIMAL(38,0) | 是 | 审计 | 更新人 |
| `deleted_at` | DATETIME | 是 | 软删除（NULL=未删） | 软删除时间 |
| `version` | INT | 否 | 默认 1 | 乐观锁版本 |

## 3. 索引与约束 <a id="index"></a>

| 名称 | 类型 | 列 | 说明 |
| --- | --- | --- | --- |
| `uq_sys_user_code_deleted_at` | 唯一 | `(code, deleted_at)` | 登录账号唯一（软删除后可复用；原 `uq_sys_user_username_deleted_at`，列 DB 名改 `code`） |
| `uq_sys_user_form_key_deleted_at` | 唯一 | `(form_key, deleted_at)` | 表单标识唯一（多表联合判别列） |
| `idx_sys_user_phone` | 普通 | `(phone)` | 找回密码按手机号精确查询 |
| `idx_sys_user_status_last_login_at` | 普通 | `(status, last_login_at)` | 不活跃账号扫描 |

- 无物理外键；`sys_session.user_id` / `sys_user_identity.user_id` 为**跨服务**逻辑外键指向本表 `id`（identity 服务只持值，不建物理外键、不直连本表）；`sys_user_role.user_id` / `sys_account_lock.user_id` / `sys_user_extension.user_id` / `sys_user_preference.user_id` 与本表**同库**（platform 服务租户库）逻辑引用。
- 登录以 `username` 等值查询为主路径，复合唯一索引已覆盖，不另建普通索引。
- `email` / `phone` 为找回密码通道（按标识定位）；本轮补 `phone` 精确查询索引（`email` 查询经 `lower()` 无法使用普通 B-Tree 索引，登记观察），多命中取最早一条（`id` 升序）。

## 4. 分片 / 归档 / 建表 <a id="storage"></a>

- **分片**：不分片（租户库常驻；按用户数线性增长）。
- **归档**：不归档（用户主数据生命周期数据）。
- **建表**：随 **`platform:tenant` 链**幂等建表落地（表集经表归属登记派生；**历史迁移脚本已随 06_05 清空**，结构以模型为唯一事实源）；启动期按服务表集自动建表、运维 / CI 经 `ops.init_schema`；开发 / 演示库一律删库重建。

## 5. 变更记录 <a id="revlog"></a>

| 日期 | 版本 | 变更 | 作者 |
| --- | --- | --- | --- |
| 2026-09-26 | v1 | 新建表结构（mdm 服务租户库；随 01_03 落库迁移 `0001_sys_user`） | minjian |
| 2026-09-27 | v1 | 补充 `password_hash` 的 SSO 占位语义（02_02，无结构变更） | minjian |
| 2026-09-27 | v2 | 新增 `pwd_reset_required` 字段（强制改密标志；随 03_05 落库迁移 `0002_password_policy_and_account_lock`） | minjian |
| 2026-09-28 | v3 | 新增 `email` / `phone` 可空字段（找回密码通道；随 03_06 落库迁移 `0003_sys_user_reset_contact`） | minjian |
| 2026-10-07 | v4 | **归属库迁移**：mdm 服务租户库 → **platform 服务租户库**（随 02_05 落 `platform:tenant` 链 `0008_user_tables`；字段 / 索引 / 约束不变） | minjian |
| 2026-10-11 | v5 | 系统字段对齐（02_11）：增 `form_key`（表单标识，多表联合判别列）+ `parent_id`；既有标识列 `username` **DB 列名改 `code`**（ORM 属性 / 契约字段名保持 `username`），唯一约束改 `uq_sys_user_code_deleted_at`；随 `platform:tenant` 链 `0015_system_fields_form_key` | minjian |
| 2026-10-22 | v6 | ORM 模型落点迁基座共享 `bms_core/models/platform/user.py`（14_01 整包下沉；表名 / 字段 / 索引 / 归属不变） | minjian |
| 2026-11-01 | v7 | 雪花 ID 列（主键 / 逻辑外键 / `tenant_id` / 审计人 / `parent_id`）类型 `BIGINT` → `DECIMAL(38,0)`（126 位；SQLite 测试库 38 位补零 `TEXT`） | minjian |
| 2026-11-03 | v8 | 偏好字段口径明确（05_02）：`locale` 统一 IETF 标准形态 `zh-CN`（原示例 `zh-cn` 更正）；`timezone` 为 IANA 标识、写入经白名单校验；两字段经 `/api/v1/profile/preferences` 读写（无结构变更） | minjian |
| 2026-12-26 | v9 | 索引覆盖走查（14_03_01）：新增普通索引 `idx_sys_user_phone`（phone）、`idx_sys_user_status_last_login_at`（status, last_login_at） | minjian |

> 数据表设计 · 与《数据库开发规范》「数据表文件规范」节配套

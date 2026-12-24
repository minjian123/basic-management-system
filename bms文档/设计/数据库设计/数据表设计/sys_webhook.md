# sys_webhook（网络回调订阅表）

> BMS · 数据库设计 · 数据表设计

[文档首页](../../../文档首页.md) › [数据库设计总览](../01_数据库设计_总览.md) › [已设计数据表登记](../01_数据库设计_总览.md#tables-registry) › sys_webhook

## 1. 归属与依据 <a id="meta"></a>

| 项 | 值 |
| --- | --- |
| 归属库 | `open` 服务租户库 `bms_open_{code}`（归属部署单元 `open`） |
| 归属业务域 | `open`（开放接口与网络回调） |
| 覆盖模块 | 22-网络回调管理（订阅注册 / 启停 / 密钥与连续失败计数） |
| 上游依据 | [需求 01-2](../../../项目/10_系统集成与消息/需求/01_需求_服务工程与数据设计.md#r01-2)、《[概要设计 · 网络回调管理](../../概要设计/21_概要设计_Webhook管理.md)》§4、《[架构设计 · 数据架构](../../架构设计/07_架构设计_数据架构.md)》§3.2 |
| ORM 模型 | `bms_open.domains.open.models.webhook.py::SysWebhook`（继承 `BaseModel`） |
| 状态 | 已设计（随 `open:tenant` 链，启动期自动建表 / `ops.init_schema` 幂等建表） |
| 相关节点 | [22-网络回调管理](../22_数据库设计_网络回调管理.md)、[sys_webhook_log](sys_webhook_log.md) |

## 2. 字段 <a id="fields"></a>

公共字段继承 `BaseModel`（雪花 ID / 审计 / 软删除 / 乐观锁），下表逐行列出，语义不再重复展开（见[数据规范](../02_数据库设计_数据规范.md)「公共字段」节）。

| 字段 | 类型 | 可空 | 约束 / 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `id` | DECIMAL(38,0) | 否 | 主键，雪花 ID | 主键 |
| `name` | VARCHAR(128) | 否 | — | 订阅名称 |
| `url` | VARCHAR(1024) | 否 | — | 回调地址（仅 `http` / `https`；合法性与出站安全校验归 04_01） |
| `events` | TEXT | 否 | 默认 `[]`（应用侧写入） | 订阅事件名集合（JSON 数组文本；事件名精确匹配） |
| `secret` | VARCHAR(255) | 否 | — | 哈希消息认证码（HMAC）签名密钥**密文**（AES-256-GCM 多密钥加密存储，格式 `enc:v1:{kid}:{base64url(nonce\|密文\|tag)}`；明文仅创建 / 重置响应回显一次，不入日志与契约响应） |
| `status` | VARCHAR(16) | 否 | 默认 `enabled` | 状态（`enabled` / `disabled`；连续失败达阈值自动停用） |
| `fail_count` | INT | 否 | 默认 0 | 连续失败计数（推送成功清零；达停用阈值置 `disabled`） |
| `created_at` | DATETIME | 否 | 审计 | 创建时间（UTC） |
| `created_by` | DECIMAL(38,0) | 是 | 审计 | 创建人 |
| `updated_at` | DATETIME | 否 | 审计 | 更新时间（UTC） |
| `updated_by` | DECIMAL(38,0) | 是 | 审计 | 更新人 |
| `deleted_at` | DATETIME | 是 | 软删除（NULL=未删） | 软删除时间 |
| `version` | INT | 否 | 默认 1 | 乐观锁版本 |

- **多值字段口径**：`events` 用 `TEXT` 存 JSON 数组（应用侧读写解析），与 `sys_client.scopes` / `ip_whitelist` 同口径——规避达梦 `JSON` 串读出需应用层 `json.loads` 的差异与 MySQL 不支持字面量默认值的限制；DB 不设字面量默认值，默认值由应用侧写入 `[]`。
- **密钥口径**：`secret` 只存密文（格式 `enc:v1:{kid}:{base64url(nonce|密文|tag)}`，AES-256-GCM，多密钥 `kid` 并存与 `active_kid` 轮换，04_01 定稿）；任何响应不回显明文 / 密文，不落日志与契约快照。
- **租户归属**：租户由所在租户库 `bms_open_{code}` 隐含承载，不设 `tenant_id`。
- **运行态口径**：`status` / `fail_count` 的变更语义（推送成功清零、连续失败达阈值自动停用）与 04_01 / 04_02 对齐；审计留痕与脱敏登记归 01_04。

## 3. 索引与约束 <a id="index"></a>

| 名称 | 类型 | 列 | 说明 |
| --- | --- | --- | --- |
| `idx_sys_webhook_status` | 普通 | `(status)` | 启停筛选与订阅匹配（仅启用的订阅参与推送） |

- 公共软删除索引 `idx_sys_webhook_deleted_at` 由元数据命名约定生成（本表不重复列）；业务索引 1 + 公共 1 = 2 个（≤5）。
- 无物理外键；租户归属由所在租户库隐含承载。

## 4. 分片 / 归档 / 建表 <a id="storage"></a>

- **分片**：不分片（一租户一库；订阅为个位数量级）。
- **归档**：暂不归档（配置类数据，软删除即可；若后续需纳入归档策略，待归档机制支持租户库表后按 14_01 配置评估）。
- **建表**：进入 `open` 服务**租户链**（`open:tenant`），由启动期自动建表 / `ops.init_schema` 幂等建表（表归属 `status = enabled`）；不新增历史迁移脚本。

## 5. 变更记录 <a id="revlog"></a>

| 日期 | 版本 | 变更 | 作者 |
| --- | --- | --- | --- |
| 2026-12-23 | v1 | 新建（01_02 开放接口与网络回调数据库设计落地）：订阅六业务字段 + 公共字段；`idx_sys_webhook_status`；`secret` 密文列 | minjian |
| 2026-12-24 | v2 | 密文格式定稿（04_01）：`secret` 说明补 `enc:v1:{kid}:{base64url(nonce\|密文\|tag)}` AES-256-GCM 多密钥口径（表结构不变） | minjian |

> 数据表设计 · 与《数据库开发规范》「数据表文件规范」节配套

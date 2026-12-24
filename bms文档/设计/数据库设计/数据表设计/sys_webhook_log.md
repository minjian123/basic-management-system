# sys_webhook_log（网络回调推送记录表）

> BMS · 数据库设计 · 数据表设计

[文档首页](../../../文档首页.md) › [数据库设计总览](../01_数据库设计_总览.md) › [已设计数据表登记](../01_数据库设计_总览.md#tables-registry) › sys_webhook_log

## 1. 归属与依据 <a id="meta"></a>

| 项 | 值 |
| --- | --- |
| 归属库 | `open` 服务租户库 `bms_open_{code}`（归属部署单元 `open`） |
| 归属业务域 | `open`（开放接口与网络回调） |
| 覆盖模块 | 22-网络回调管理（推送状态 / 重试次数 / 载荷快照与错误摘要） |
| 上游依据 | [需求 01-2](../../../项目/10_系统集成与消息/需求/01_需求_服务工程与数据设计.md#r01-2)、[需求 04-2](../../../项目/10_系统集成与消息/需求/04_需求_网络回调订阅与推送.md#r04-2)、《[概要设计 · 网络回调管理](../../概要设计/21_概要设计_Webhook管理.md)》§4 |
| ORM 模型 | `bms_open.domains.open.models.webhook.py::SysWebhookLog`（继承 `BaseModel`） |
| 状态 | 已设计（随 `open:tenant` 链，启动期自动建表 / `ops.init_schema` 幂等建表） |
| 相关节点 | [22-网络回调管理](../22_数据库设计_网络回调管理.md)、[sys_webhook](sys_webhook.md) |

## 2. 字段 <a id="fields"></a>

公共字段继承 `BaseModel`（雪花 ID / 审计 / 软删除 / 乐观锁），下表逐行列出，语义不再重复展开（见[数据规范](../02_数据库设计_数据规范.md)「公共字段」节）。

| 字段 | 类型 | 可空 | 约束 / 默认 | 说明 |
| --- | --- | --- | --- | --- |
| `id` | DECIMAL(38,0) | 否 | 主键，雪花 ID | 主键 |
| `webhook_id` | DECIMAL(38,0) | 否 | `uq_sys_webhook_log_webhook_event` 首列、`idx_sys_webhook_log_webhook_occurred` 首列 | 订阅标识（逻辑外键 → `sys_webhook.id`，同库） |
| `event_id` | VARCHAR(64) | 否 | `uq_sys_webhook_log_webhook_event` 次列 | 事件标识（信封 `event_id`；幂等键） |
| `event` | VARCHAR(128) | 否 | — | 事件名（`{域}.{动作}`） |
| `payload` | TEXT | 否 | — | 推送脱敏信封 JSON 快照（固定五字段 `event_id`/`type`/`tenant_id`/`occurred_at`/`payload`；敏感键掩码为 `***`；超 8192 字符时把信封 `payload` 置换为合法 JSON 截断标记对象，最终文本不超上限） |
| `url` | VARCHAR(1024) | 否 | — | 本次推送目标地址（推送当时的回调地址快照） |
| `status` | VARCHAR(16) | 否 | 默认 `pending` | 推送状态（`pending` 待推送 / 待重试、`success` 成功、`failed` 重试耗尽失败） |
| `retry_count` | INT | 否 | 默认 0 | 已重试次数 |
| `next_retry_at` | DATETIME | 是 | — | 下次重试时间（UTC；成功或重试耗尽为空） |
| `error_msg` | VARCHAR(512) | 是 | — | 最近一次失败摘要（脱敏、截断 512 字符） |
| `occurred_at` | DATETIME | 否 | `idx_sys_webhook_log_webhook_occurred` 次列、`idx_sys_webhook_log_status_occurred` 次列 | 事件发生时间（UTC；查询与统计时间口径） |
| `created_at` | DATETIME | 否 | 审计 | 创建时间（UTC） |
| `created_by` | DECIMAL(38,0) | 是 | 审计 | 创建人 |
| `updated_at` | DATETIME | 否 | 审计 | 更新时间（UTC） |
| `updated_by` | DECIMAL(38,0) | 是 | 审计 | 更新人 |
| `deleted_at` | DATETIME | 是 | 软删除（NULL=未删） | 软删除时间 |
| `version` | INT | 否 | 默认 1 | 乐观锁版本 |

- **脱敏与截断**：`payload` 为推送体同源的脱敏信封快照——按敏感键名单（复用 `[log]` 敏感名单 / `mask_sensitive`）递归掩码为 `***` 后序列化；超 8192 字符时将信封 `payload` 置换为合法 JSON 截断标记对象（`_truncated: true` / `original_length` / `preview`），最终文本不超上限且首次 / 重试 / 手动重试完全一致；`error_msg` 脱敏并截断 512 字符；密钥 / 令牌明文不落本表（字段级审计与脱敏登记归 01_04）。
- **时间口径**：`occurred_at` 为事件发生时间（查询 / 统计 / 索引时间列），`created_at` 为记录写入时间；状态与重试语义（退避基数、最大重试次数、自动停用阈值）由 01_04 配置参数与 04_02 实现对齐。
- **租户归属**：租户由所在租户库 `bms_open_{code}` 隐含承载，不设 `tenant_id`。
- **明细列口径**：本表为推送记录（流水）表，订阅标识保留具名逻辑外键 `webhook_id`，不设 `mid`。

## 3. 索引与约束 <a id="index"></a>

| 名称 | 类型 | 列 | 说明 |
| --- | --- | --- | --- |
| `uq_sys_webhook_log_webhook_event` | 唯一 | `(webhook_id, event_id, deleted_at)` | 同订阅同事件一条活动推送记录（软删除后释放业务键） |
| `idx_sys_webhook_log_webhook_occurred` | 普通 | `(webhook_id, occurred_at)` | 订阅维度按时间查询推送记录 |
| `idx_sys_webhook_log_status_occurred` | 普通 | `(status, occurred_at)` | 失败推送筛选与状态 + 时间列表 |
| `idx_sys_webhook_log_status_next_retry` | 普通 | `(status, next_retry_at)` | 定时重试扫描（待重试记录） |

- 公共软删除索引 `idx_sys_webhook_log_deleted_at` 由元数据命名约定生成（本表不重复列）；业务索引 3 + 唯一约束 1（库内落唯一索引）+ 公共 1 = 5 个（≤5 上限）。
- 无物理外键（`webhook_id` 逻辑外键 → `sys_webhook.id`，同库）。
- **复合唯一口径注**：唯一约束含 `deleted_at`——达梦视 NULL 相等由约束兜底；MySQL / PostgreSQL 视 NULL 互不相等，活动行唯一性由 04 域应用层查重 + Redis 短窗口预判兜底（软删除后可复用同一 `(webhook_id, event_id)`）。

## 4. 分片 / 归档 / 建表 <a id="storage"></a>

- **分片**：不分片（常规表，一租户一库）。
- **归档**：暂不归档；随规模增长纳入归档策略（全表可配）的口径待归档机制支持租户库表后按 14_01 评估配置，本任务不建策略。
- **建表**：进入 `open` 服务**租户链**（`open:tenant`），由启动期自动建表 / `ops.init_schema` 幂等建表（表归属 `status = enabled`）；不新增历史迁移脚本。

## 5. 变更记录 <a id="revlog"></a>

| 日期 | 版本 | 变更 | 作者 |
| --- | --- | --- | --- |
| 2026-12-23 | v1 | 新建（01_02 开放接口与网络回调数据库设计落地）：状态三态 + 重试次数 / 下次重试时间 + 载荷快照；4 个业务索引 + 唯一约束 `(webhook_id, event_id, deleted_at)` | minjian |
| 2026-12-24 | v2 | `payload` 口径定稿（04_02）：改为推送脱敏信封 JSON 快照（固定五字段、超 8192 字符合法 JSON 截断标记对象，表结构不变） | minjian |

> 数据表设计 · 与《数据库开发规范》「数据表文件规范」节配套

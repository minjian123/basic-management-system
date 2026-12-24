# 概要设计 · Webhook 管理

> BMS · 事件订阅注册与异步推送

[概要设计](01_概要设计_总览.md) › 21-Webhook 管理　|　[← 20-开放接口管理](20_概要设计_开放接口管理.md)　|　[22-系统监控 →](22_概要设计_系统监控.md)

## 1. 模块概述与职责 <a id="overview"></a>

> **服务化归口（2026-09-22）**：本项目以微服务为目标架构（平台模块与产品全服务化，见《[微服务演进规划](../../规划/微服务演进规划.md)》）；本节点在服务化形态下对应**一个服务或服务内能力单元**——拥有独立库（每服务每租户一库）、独立部署与发布，与其他服务经**公开契约或事件**协同（服务边界与一致性见[架构设计 37](../架构设计/37_架构设计_子系统_服务间通信与一致性.md)）。

本节对应[《项目规划说明》](../../规划/项目规划说明.md)「功能模块」之**Webhook 管理**模块，以及「系统集成」（出站集成）、「事件总线事件模型」「核心数据表清单」章节；
架构设计依据[《架构设计》](../架构设计/01_架构设计_总览.md)09-接口与集成（事件模型清单）与 16-事件总线（Webhook 推送组）节点。

- **模块定位**：将 BMS 内部事件经 msg 事件总线异步推送至外部注册 URL，实现事件驱动的对外集成（出站方向），与开放接口（入站方向，20-[开放接口管理](20_概要设计_开放接口管理.md)）互为补充。
- **职责边界**：本模块负责订阅注册、推送执行、签名校验、退避重试与推送状态记录；事件的生产由各业务模块（user/wf/purchase/notice/tenant/sso 等）负责。
- **协作关系**：事件信封经事件总线发布 → Webhook 推送组按事件名匹配订阅 → httpx 统一封装出站调用（超时/重试/熔断）→ 推送记录落 sys_webhook_log；事件订阅、推送状态与重试记录页面可查、可手动重试。

## 2. 功能分解与业务流程 <a id="functions"></a>

### 2.1 功能点分解 <a id="functions-breakdown"></a>

| 功能点 | 说明 | 权限码 |
| --- | --- | --- |
| 订阅注册 | 登记名称、回调 URL、订阅事件（按事件名匹配，事件清单见《项目规划说明》事件模型表）、HMAC secret | open:manage |
| 订阅启停 | 停用后不再接收推送，fail_count 连续失败达阈值可自动停用 | open:manage |
| 事件推送 | 事件发生后经 msg 事件总线异步推送至注册 URL，携带 HMAC 签名（sha256(secret, body)） | 系统自动 |
| 重试与失败记录 | 推送失败指数退避重试，重试耗尽记失败；推送状态与重试记录落 sys_webhook_log | 系统自动 |
| 失败推送查看与重试 | 页面查看失败推送（事件、URL、错误信息）并手动重试 | open:manage |
| secret 管理与重置 | 订阅创建时生成 secret，支持重置（重置后新签名生效） | open:manage |

### 2.2 业务规则 <a id="functions-rules"></a>

- 订阅匹配：事件命名 {域}.{动作}（如 sys.user.updated、wf.task.completed、pur.apply.submitted、sys.notice.published），Webhook 订阅按**事件名精确匹配**；一个订阅可注册多个事件。
- 推送时序：业务模块发布事件（事务消息保证原子一致）→ 事件总线按订阅匹配 → Webhook 推送组并行推送，推送不阻塞业务主链路。
- 签名校验：推送请求体为固定五字段事件信封 `{event_id, type, tenant_id, occurred_at, payload}`（稳定键序、紧凑 JSON、`occurred_at` UTC ISO8601 秒精度带 `Z`）；以 secret 对正文原始字节计算 HMAC-SHA256 摘要（`sha256(secret, body)`），放入签名头 `X-Webhook-Signature: sha256=<hex 小写>`，另附 `X-Webhook-Event`（事件名）与 `X-Webhook-Delivery`（事件标识），外部系统据此验签确认来源可信。
- 重试策略：发送器单次尝试（仅 2xx 成功、不跟随 3xx、每次投递前复算出站 URL 安全校验），指数退避与状态机由推送服务统一负责；`retry_count` 不含首投，首败保持 0 并以 `now + backoff_base × 2^retry_count` 排下次，重试失败 `retry_count + 1`，`retry_count ≥ max_retries` 置 `failed`（`max_retries=0` 首败即 `failed`）；仅终态失败累计 `fail_count`（任意成功清零），连续失败达阈值（`fail_threshold`）同事务自动停用订阅并输出 error 告警日志与计数指标；页面可对手动重试记录（置 `pending` / `next_retry_at=now` / `retry_count=0`）由同一重试扫描重推；密钥不可用按投递失败退避但不计 `fail_count`、不误停用。
- 幂等保障：事件信封含 event_id（幂等键），采用 Redis 短窗口**只读预判 + 建记录提交后标记**（键 `bms:{tenant_id}:open:webhook:{webhook_id}:event:{event_id}`，TTL 600 秒；Redis 不可用降级放行）+ 库内活动记录查重 + 业务唯一约束兜底，重复消费不重复建记录、不重复推送；不采用处理前 SETNX 占位（避免失败回滚后重投被误跳过）。
- 出站调用统一 httpx 封装（超时/重试/熔断），对耗时异常的依赖调用快速失败。

### 2.3 流程步骤 <a id="functions-flow"></a>

1. 注册订阅：选择订阅事件清单中的事件，填写 URL 与名称，系统生成 secret，保存后订阅生效。
2. 事件发布：业务模块产生事件（如产品模块 pur.apply.submitted），经 msg 事务消息发布。
3. 匹配推送：Webhook 推送组消费事件，按订阅的 events 匹配，命中后携带 HMAC 签名推送至 URL。
4. 记录状态：推送成功记录 status=成功；失败按指数退避重试并更新 retry_count / next_retry_at / error_msg。
5. 异常分支——重试耗尽：标记推送失败，fail_count 累计，页面可见并可手动重试；连续失败达阈值自动停用订阅；
6. 异常分支——事件重复：相同 event_id 重复消费被幂等拦截，不重复推送；
7. 异常分支——订阅停用：停用状态下匹配事件不推送，恢复启用后对后续事件生效。

## 3. 关键时序与协作 <a id="sequence"></a>

```mermaid
sequenceDiagram
    autonumber
    participant 业务模块
    participant msg as msg 事件总线
    participant 推送组 as Webhook 推送组
    participant 外部URL as 外部订阅 URL
    participant 推送日志 as sys_webhook_log
    participant 告警 as 告警（Alertmanager）
    participant 管理页 as Webhook 管理页

    Note over 业务模块,管理页: 事件推送主链路
    业务模块->>msg: 发布事件（事务消息，event_id 幂等键）
    msg->>推送组: Webhook 推送组并行消费，按订阅 events 匹配
    推送组->>外部URL: HTTP POST（HMAC 签名）
    推送组->>推送日志: 写推送记录，status/retry_count/next_retry_at/error_msg
    Note over 业务模块,管理页: 推送失败：指数退避重试（有限次）
    推送组->>告警: 重试耗尽标记失败 → 告警
    Note over 管理页: 手动重试
    管理页->>推送日志: 查看失败推送
    管理页->>推送组: 手动重试
    推送组->>外部URL: 重新推送
    推送组->>推送日志: 结果更新
```

与事件总线协作要点：Webhook 推送组为并行消费组，与审计链组（分区有序）互不影响；对外投递失败不外抛事件运行时，记录落 `sys_webhook_log` 并按退避状态机由定时任务 + `open.webhook.retry` 作业重试（单轮每租户批 100 条、条件更新租约防重、租约窗口为推送超时 + 30 秒）；仅租户解析 / 数据库等基础设施异常抛事件运行时重试 / 死信。
与监控协作要点：推送成功率 / 失败率由 `bms_webhook_push_total{result}` 派生，待重试积压由 `bms_webhook_push_backlog` 上报，自动停用计 `bms_webhook_auto_disabled_total`；结构化日志覆盖匹配 / 成功 / 失败 / 排重试 / 耗尽 / 停用（不含密钥与载荷原值），自动停用输出 error 级告警日志。

## 4. 数据模型与表设计 <a id="data"></a>

遵循核心数据表统一规范：雪花 ID、软删除、审计字段、乐观锁、时间 UTC 存储。两表均位于**租户库**。

| 表 | 关键字段 | 说明 |
| --- | --- | --- |
| sys_webhook | name、url、events、secret、status、fail_count | Webhook 订阅：events 为订阅事件名集合，secret 为 HMAC 签名密钥（落库加密存储），fail_count 为连续失败计数 |
| sys_webhook_log | webhook_id、event、payload、url、status、retry_count、next_retry_at、error_msg | 推送状态与重试记录：每次推送尝试与最终状态均可追溯，payload 存事件载荷快照 |

- **索引**：sys_webhook_log 按（webhook_id, 时间）与（status, 时间）建索引，支撑失败推送筛选与手动重试。
- **分片与归档**：sys_webhook_log 为常规表，不按月分片；随规模增长纳入归档策略（全表可配）流转至归档库，保留期按合规留存评估。
- **数据流转**：注册（写 sys_webhook）→ 事件消费（读订阅）→ 推送（出站 HTTP）→ 记录（写 sys_webhook_log）→ 失败重试（读待重试记录，写更新状态）。

## 5. 接口设计 <a id="api"></a>

接口前缀、统一响应与鉴权约定见[《API 接口规范》](../../规范/API接口规范.md)（第 2~3、6 节）。

### 5.1 接口清单 <a id="api-list"></a>

| 方法 | 路径 | 说明 | 权限码 |
| --- | --- | --- | --- |
| GET | /api/v1/webhooks | 订阅列表（分页 + 状态/事件筛选） | open:view |
| POST | /api/v1/webhooks | 注册订阅（返回生成的 secret） | open:manage |
| PUT | /api/v1/webhooks/{id} | 更新订阅（URL/事件/启停） | open:manage |
| DELETE | /api/v1/webhooks/{id} | 删除订阅 | open:manage |
| POST | /api/v1/webhooks/{id}/reset-secret | 重置签名密钥（旧密钥失效） | open:manage |
| GET | /api/v1/webhooks/{id}/logs | 推送记录查询（状态/事件筛选，含 payload 与错误信息） | open:view |
| POST | /api/v1/webhooks/{id}/logs/{log_id}/retry | 手动重试失败推送 | open:manage |

### 5.2 公共要求 <a id="api-common"></a>

- 分页：查询参数 page（从 1 起）、size；响应 {list, total, page, size}。
- 推送出站：基座 `httpx` 真实 provider 统一封装（单次请求 + 请求级超时 + 出站熔断 `external_api` + 出站 URL 安全复算；`[http_client]` / `[webhook_sender]` 默认 `httpx`，空串 / `null` 可切回占位）；推送内容为事件信封（event_id、type、tenant_id、occurred_at、payload），签名头 `X-Webhook-Signature: sha256=<hex>` 校验。
- 限流：管理接口按用户维度限流；出站推送受订阅级退避策略约束，不额外限流。
- 幂等：事件标识幂等为短窗口预判 + 活动记录查重 + 唯一约束兜底；手动重试以事件 event_id 幂等，重复点击由状态机拒绝（`82107`），不产生重复推送副作用。

### 5.3 发布事件 <a id="api-events"></a>

本模块消费事件而非生产事件。可订阅事件以事件契约元数据 `EventContract.subscribable` 为单一来源（清单见《[架构设计 · 接口与集成](../架构设计/09_架构设计_接口与集成.md)》「事件模型清单」逐条对账表与 `deploy/events/contracts.json`，本模块不另复制枚举）；网络回调订阅只接受可订阅事件，不可订阅 / 未知事件拒绝并返回 `82104`；产品域事件的可订阅标记由产品仓自持事件契约声明，平台不代声明。

## 6. 权限与配置 <a id="permission"></a>

- **权限码**：业务 `open`（开放接口与网络回调，与开放接口同业务域 `open`，中文名「开放接口与网络回调」，默认归属**安全管理员**）；动作 manage、view、call；复用权限码 `open:manage`、`open:view`、`open:call`（01_03 已落种子并启用）。
- **菜单挂接**：菜单「网络回调管理」（`/open/webhooks`）→ 共享 `open` 表单（component `open/clients`）→ 业务码 open；按钮「查询 / 管理 / 调用」分别绑定 `open:view` / `open:manage` / `open:call`；页面内注册 / 编辑 / 启停 / 重置密钥 / 手动重试等操作按 `open:manage` 显隐（一按钮一权限码）。
- **sys_config / `[open]` 配置（01_04）**：部署级默认与回落落 `config.toml [open]`（可用 `BMS_OPEN__*` 环境变量覆盖）；租户可覆盖平台默认种子落 `sys_config`——网络回调推送超时 `open.webhook.timeout_seconds=5`（1~60 秒）、指数退避基数 `open.webhook.backoff_base_seconds=2`（1~3600 秒）、最大重试次数 `open.webhook.max_retries=5`（不含首次投递，0~20）、连续失败自动停用阈值 `open.webhook.fail_threshold=10`（1~1000）；读取优先级为「租户 `sys_config` 生效值 → `[open]` 部署级设置」，缺失 / 非法 / 越界 / 配置源不可达回落 `[open]` 并告警。
- **审计与脱敏（01_04）**：订阅写操作按既有操作日志中间件留痕；`sys_webhook` 纳入字段级审计（`secret` 密文经内置敏感键掩码为 `***`），`sys_webhook_log` 推送流水不纳入字段级审计；推送体与 `sys_webhook_log.payload` 同源为脱敏后的信封 JSON（敏感键掩码为 `***`），超 8192 字符时将信封 `payload` 置换为合法 JSON 截断标记对象（`_truncated` / `original_length` / `preview`），最终文本不超上限且为合法 JSON；`error_msg` 脱敏并截断 512 字符；密钥明文仅创建 / 重置响应回显一次，不入日志与契约响应。
- **可观测与告警（04_02）**：指标 `bms_webhook_push_total{result=success|failed|retry}`、`bms_webhook_push_backlog`（gauge，按租户）、`bms_webhook_auto_disabled_total` 登记进 `METRIC_NAMES`；结构化日志覆盖匹配 / 成功 / 失败 / 排重试 / 耗尽 / 停用（不含密钥与载荷原值）；自动停用输出 error 级告警日志并以计数指标告警。
- **部署级放行开关与密钥存储（04_01）**：回调地址出站安全校验默认仅允许 `http` / `https` 且拒 `localhost` / 回环 / 字面内网 / 保留地址（不做 DNS 解析，已知残留由出站封装后续连接级校验）；部署级 `[open].webhook_allow_private_hosts`（默认 `false`，dev `true`，`BMS_OPEN__WEBHOOK_ALLOW_PRIVATE_HOSTS` 覆盖，不入租户 `sys_config`）可显式放行内网 / 回环；密钥按 `enc:v1:{kid}:{base64url(nonce|密文|tag)}`（AES-256-GCM 多密钥，`[secret_cipher]` 配置节，密钥仅经 `BMS_SECRET_CIPHER__*` 注入）加密存储，重置即时覆盖旧密文。
- **种子数据**：`open` 业务与 manage/view/call 动作码为平台种子；`/open` 目录与「网络回调管理」菜单 / 共享表单 / 三按钮 / `help_key` 锚点已随 01_03 平台菜单种子下发；无业务种子订阅（订阅由租户按需注册）。

## 7. 错误码与异常处理 <a id="errors"></a>

错误码 5 位数字，万位为模块段、后 4 位为段内序号，一经发布稳定不变；文案由前端按 i18n 映射（error.{code}），后端不承担文案拼装。本模块错误码段：

| 段 | 区间 | 覆盖模块 |
| --- | --- | --- |
| 8xxxx | 80001-89999 | 开放接口/Webhook/租户/SSO（本模块规划于 **821xx 子段**，租户管理占 820xx，避免撞号） |

- 错误码覆盖：订阅不存在/已停用、URL 非法、事件不可订阅、密钥重置冲突、推送记录不存在/状态不允许重试等。
- 异常处理要求：推送失败属预期行为，落 sys_webhook_log 并按退避重试，不抛出至业务主链路；手动重试以 event_id 幂等；订阅连续失败自动停用并告警；推送 payload 中敏感字段按脱敏规则处理。
- **821xx 子段已登记码位（01_03；全局 `ErrorCode` + 异常类 `WebhookError` 子段 + 中英双语文案种子，前端经 `open-errors.ts` 统一映射 `error.{code}` 与默认分类 / 提示策略）**：

| 码值 | 场景 | HTTP |
| --- | --- | --- |
| 82101 | 网络回调订阅不存在 | 404 |
| 82102 | 网络回调订阅已停用 | 409 |
| 82103 | 回调地址非法或不允许访问 | 400 |
| 82104 | 事件不可订阅 | 400 |
| 82105 | 网络回调密钥重置冲突 | 409 |
| 82106 | 网络回调推送记录不存在 | 404 |
| 82107 | 推送记录当前状态不允许重试 | 409 |

## 8. 页面清单与验收要点 <a id="pages"></a>

| 端 | 页面 | 说明 |
| --- | --- | --- |
| PC 管理端 | Webhook 管理 | 订阅列表、注册弹窗（URL/事件勾选/secret 一次性展示）、启停、重置密钥、推送记录查询（状态筛选、payload 与错误信息）、失败推送手动重试 |
| 移动端 H5 | 无独立页面 | Webhook 管理为管理端能力 |

**验收要点**（对齐《项目规划说明》MVP 验收标准与测试策略）：

- 事件推送成功：业务事件（如审批通过、单据生成、公告发布）发生后，订阅 URL 收到 HMAC 签名校验通过的推送；
- 签名校验验证：secret 错误或缺失签名时外部可识别拒绝；重置 secret 后新签名生效；
- 重试与失败记录验证：模拟推送失败，指数退避重试、next_retry_at 更新、重试耗尽标记失败、页面手动重试成功、event_id 幂等不重复推送；
- 订阅匹配验证：仅订阅事件命中推送，未订阅事件不推送；停用订阅后不再推送。

> 概要设计节点 · 与《项目规划说明》《架构设计》《文档生成规范》《命名规范》配套
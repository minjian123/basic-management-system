# 测试用例结构范式（系统档 · 局部组件 · 生产同构隔离边界）

> 本文件是**写用例的唯一依据**（15_07 P3 按全局测试宿主模型重写，P6 补 engkit 托管入口与外部替身清单）。与旧文件冲突时以本文件为准。
> 依据：《[测试规范](../../bms文档/规范/测试规范.md)》§2 / §4 / §14.4、《[测试体系架构](../../bms文档/设计/架构设计/42_架构设计_子系统_测试体系.md)》、《[测试基类体系说明](../../bms文档/设计/基类体系/测试基类体系说明.md)》、《[测试基类实现契约](../../bms文档/设计/基类体系/测试基类实现契约.md)》、《[AI开发规范](../../bms文档/规范/AI开发规范.md)》「覆盖率要求」。

## 一、先认五个事实（真实运行模型）

1. **三段式运行**：一轮测试固定为「统一初始化 → 统一启动 → 并发用例」：
   - 统一初始化：初始化通道按生产库拓扑准备测试库（单一平台库 `bms_test_platform` + 每租户一库 `bms_test_tenant_{tenant}` + 归档库 `bms_test_archive`），播种、写版本戳；pytest 进程永不删库。
   - 统一启动：独立测试宿主一服务一进程启动 10 个真实后端服务（platform → tenant → 其余并发拉起后统一等 `/readyz`），并托管外部对端替身 HTTP 端口（msg 发布 / OTLP 导出）；运行清单写 `.cache/test/system_host/runtime.json`（schema v2 含 `external_peers`）。
   - 并发用例：xdist worker 只做客户端，经运行清单取真实 HTTP 基址、连共享测试库 / 共享真实 Redis；不在 worker 内装配服务应用。
   - 宿主生命周期：推送预检 / 提交前预检 / CI `backend-test`（`run_selected`）/ 服务子流水线（`service-test` 模板）统一经 `engkit.toml [test_system]` 由 `engkit system-host start|status|stop|flush-coverage` 托管，测试段只启停一次、每轮覆盖率门禁前刷盘、`finally` 必停；本地单文件 / 单节点 pytest 无外部宿主时由基座插件自动起停本会话临时宿主，已有外部宿主只校验清单并复用。
2. **服务独立进程**：10 个服务是独立 OS 进程，各自持有配置、连接池、常驻任务与客户端缓存；服务间经真实 HTTP + 服务 JWT，不走进程内直调。
3. **共享库与共享真实 Redis**：单一平台库、每租户一库、全 worker 共用；真实 Redis 使用独立测试逻辑库 + 运行级键前缀（所有键构造器统一取运行时前缀），宿主只清理本次 run 前缀键。
4. **服务端状态跨用例共享**：进程内缓存 / 权限快照 / 字典缓存 / 连接池 / 常驻任务按生产语义跨用例共享；不得逐例清空全局缓存、注册表、拓扑或重造应用/重载配置；数据隔离靠唯一命名空间与相对增量断言。
5. **覆盖率按模块行 + 分支 100%**：pytest 分片与服务进程分片（`.coverage.svc<pid>`）合并后统一判定；不能靠 `pragma` / `omit` 或装配副作用绕过。

## 二、隔离边界与替身边界（强制）

- **生产能隔离就隔离**：一服务一进程、平台库单一、每租户一库、归档库独立、真实共享 Redis、跨服务真实 HTTP。
- **生产不能隔离就不能隔离**：多个 worker / 用例共享同一服务进程内存与同一数据库 / Redis；不追求「每例干净进程」。
- **系统档允许的替身只有外部对端**：测试环境确实未部署的外部对端（msg、外部 IdP、短信 / 邮件、对象存储等）以独立替身进程 / 端点承载，经配置指向它；产品内部 provider（权限、数据范围、缓存、限流、会话、锁、幂等、审计、拓扑分发、目录校验、WorkerId 租约、事务恢复器）不得在系统档置空或关闭。
- **局部单元 / 组件用例例外**：`UnitCase`、纯 `DbCase`、白盒局部组件用例留在 pytest 进程内，不装配全系统、不起后台服务；确需局部自建 app 时只能对单个依赖端口注入替身（`LocalComponentAppMixin.app` 惰性提供局部壳），**不得冒充系统档**，不得依赖全局进程状态复位。

## 三、七条硬规则

| # | 规则 | 反例（见到就改结构） | 正确姿势 |
|---|---|---|---|
| R1 | 系统档不装配应用 | 系统接口用例 `build_local_component_app()` / 读 `app.state` / 改 `dependency_overrides` | 继承 `*Case` 用 `self.http` 发真实 HTTP；确属白盒分支才降为局部组件，访问 `self.app`（惰性局部壳）并明确局部范围 |
| R2 | 只写自己的数据 | 固定 `username=user1`、固定角色码、全表清理 | `self.ns.code("...")` / `self.slug("...")` 派生唯一键；断言用「集合包含」或「相对增量」 |
| R3 | 平台默认数据只在准备期下发 | 用例里 `seed_i18n_in_session` / `ensure_tables` / 全表 `UPDATE` 复位 / 在共享库跑 DDL | 并入初始化通道（`tests_support/system_init.py`、`shared_db.py`）；结构变更只走 `tests_support/init_channel.py` 一次性临时库 |
| R4 | 身份与授权走真实机制与助手 | 直接伪造权限放行 / 在 worker 调 `reset_permission_cache_store` / 只清本地缓存 | `assign_system_admin()` / `assign_security_admin()` / `grant_permissions()` 写库并递增共享 Redis 权限版本；授权变更走后端管理接口或真实失效链 |
| R5 | 参数走真实配置链路 | `monkeypatch.setenv(...)` + `get_settings.cache_clear()` 冒充服务端配置；替换参数源依赖 | `temporary_config_values(engine, {...})`（写租户库 + 版本递增）或经生产配置管理接口；系统服务端从真实 `config_source` 读取 |
| R6 | 共享服务状态不逐例复位 | 每例清全局缓存 / 注册表 / 拓扑、`clear_tenant_cache()`、重启服务、独占锁假设 | 用命名空间与唯一业务键；读服务端共享状态用相对增量 / 版本机制；独占语义单点 `-n 0` 或一次性临时库 / 局部自建对象 |
| R7 | 断言不依赖全表口径 | `assert total == 3`、`assert data == []`、固定主键 | 限定到 `ns` 或用下界 + 结构断言（键集 / 顺序 / 状态迁移） |

## 四、写文件前的四问

1. 这条用例**只**依赖自己造的数据吗？别人并发跑会不会变？
2. 夹具里有写操作吗？写的是**平台默认数据**还是**自己的行**？
3. 断言里有「全表条数」「空列表」「稳定主键」吗？
4. 如果把它单独跑、和任意文件混跑、串行跑，结果都一致吗？

四问有一个否，就先改结构，不要改断言。

## 五、基类分层与用例画像

| 基类 | 能力层 | 用途 |
|---|---|---|
| `UnitCase` / `ServiceUnitCase` | 无库、不装配系统 | 纯函数、常量、局部对象 / 局部组件分支 |
| `DbCase` 及服务 `*DbCase` | 库会话（平台 / 租户 / 归档库按 `db_kind` 与 `db_tenant_code` 定位） | 纯库仓储、数据访问、结构受控通道用例；不启动服务宿主 |
| `ApiCase` 及服务 `*Case` / `*SessionCase` | 真实 HTTP 客户端 + 可选库会话 + 身份 + 参数 | 系统档接口 / 会话 / 编排用例（经运行清单访问 10 服务） |
| `FlowCase` | 多服务真实 HTTP 编排 | 跨服务链路、事件 / 通知协同 |
| `LocalComponentAppMixin` | 局部应用壳（按需访问 `self.app`） | 局部组件 / 白盒分支用例；仅访问 `self.app` 时才惰性装入假 Redis 与局部库环境，系统档 HTTP / 纯库用例不触发 |

新增服务 = 在 `tests_support/cases.py` / `service_cases.py` 加一层中间层基类（声明 `service_key` / `identity` / 专属造数方法），并在服务目录登记生产入口。

## 六、怎么跑（本地与 CI）

> 重命令红线：本地只跑**单文件 / 单节点**（`pytest <文件> -n 0`）；跨文件选测与全量测试只由推送预检 / CI 执行。

```bash
cd backend

# 方式 A：本地单文件 / 单节点（无外部宿主时插件自动起停临时全局宿主）
.venv/Scripts/python.exe -m pytest services/txn/tests/test_main.py -q -n 0

# 方式 B：显式宿主（多文件调试 / 预检 / CI 复用，一轮只启停一次）
.venv/Scripts/python.exe -m tests_support.test_system_host start --run-id local-dev
# 运行清单默认落 .cache/test/system_host/runtime.json，可经 BMS_TEST_SYSTEM_MANIFEST 指定
.venv/Scripts/python.exe -m pytest <单文件> -q -n 0
.venv/Scripts/python.exe -m tests_support.test_system_host flush-coverage --timeout 10
.venv/Scripts/python.exe -m tests_support.test_system_host stop --timeout 30

# 方式 C：纯单元 / 纯库用例（不启动服务宿主）
.venv/Scripts/python.exe -m pytest libs/bms_core/tests/cache/test_redis.py -q -n 0

# 方式 D：engkit 托管入口（推送预检 / 提交前预检 / CI backend-test / 服务子流水线）
# 由 engkit 生命周期按 [test_system] 启停宿主一次并注入 BMS_TEST_SYSTEM_MANIFEST / BMS_TEST_RUN_ID；
# 同一轮多批次 / 扩圈轮次复用，门禁前 flush-coverage、finally 必停。手工排障入口：
.venv/Scripts/python.exe -m engkit system-host status --config ../engkit.toml --root ..
.venv/Scripts/python.exe -m engkit system-host stop --config ../engkit.toml --root ..
```

> 本地直接并行运行（默认 `-n auto`）且无外部宿主时，插件会在会话开始提前起一次临时宿主（纯单元 / 纯库也会，
> 属 15_07 P5 已登记观察项，不在 P6 改插件启动时机）；纯单元 / 纯库本地建议 `-n 0`（不启服务宿主）。
> 全量 `-n 6` 回归只由推送预检 / CI 执行，本地只跑单文件 / 单节。

环境注意：

- **连接串与凭据**：由宿主 / 测试基座从 `deploy/.env`（`MJBK_IP` + `POSTGRES_TEST_PASSWORD` + 测试 Redis）或环境变量解析；不要写死连接串或把凭据写进文档 / 清单。
- **真实 Redis**：测试使用独立逻辑库（缺省 `BMS_TEST_REDIS_DB=15`）与运行级键前缀（`bms_test_<run_id>`）；宿主启动 / 停止只清理本次 run 前缀键。
- **外部对端替身清单**：当前**已替身**只有宿主托管回环 HTTP 替身进程 `external_peer_stub`（`/api/v1/msg/publish` 与 `/v1/traces` 返回 200 的最小桩，`[event]` / `[event_consumer]` 走 `msg`、`[tracer]` 走 `otel`，仅实例地址 / OTLP 端点指向替身）；**未落独立替身**的外部对端为外部 IdP、短信 / 邮件 / 企业 IM 通道、对象存储（测试环境未部署时以现有配置边界 / 局部组件单端口替身处理，不关闭产品内部 provider）；承载形态计划见计划 02 §7 第 4 条与 15_07 详细设计 §11。
- **运行清单（schema v2）**：`.cache/test/system_host/runtime.json` 只记录 `schema_version` / `run_id` / `started_at` / `services`（`base_url` / `health_url` / `ready_url` / `pid` / `port` / `log_path` / `status`）/ `coverage_data_file` / `init`（库拓扑摘要）/ `external_peers`，**不含凭据**；测试密钥落同运行目录 `secrets.json`（受控本地文件，不入清单 / 日志 / 仓库）。
- **本地无 `.env` 兜底**：测试连接串 / Redis 地址也可经 `BMS_TEST_DB_URL` / `BMS_TEST_REDIS_URL` 显式注入；未配置时宿主给出缺失项并退出非 0。
- **覆盖率采集靠环境变量开关**：`[coverage].data_env` / `source_env`（`engkit.toml`，缺省 `BMS_COVERAGE_DATA` / `BMS_COVERAGE_SOURCE`）任一为空即不采集；**禁止** `pytest --cov` 手工采集，查缺口只走：
  `backend/.venv/Scripts/python.exe scripts/tools/preflight/coverage_report.py --module <点分模块>`（Linux 换 `bin/python`）。
- **服务日志**：`.cache/test/system_host/<run_id>/<service>.log`（不入库）；失败时宿主打印日志路径与末尾摘要。
- **Windows 异步驱动**：测试基座在会话入口统一切 Selector 事件循环；`ops/test_db.py` 入口同口径。

## 七、助手清单

| 助手 | 作用域 | 用途 |
|---|---|---|
| `tests_support/test_system_host.py` | 系统档宿主 | `start / status / stop / flush-coverage`；运行清单、外部替身进程、日志与 Redis 前缀清理；engkit 经 `system-host` 子命令调用同一实现 |
| `tests_support/system_host_service.py` | 服务进程包装 | 导入服务包前启动覆盖率采集（`.coverage.svc<pid>`）→ 生产入口 `run_service`；控制文件通道刷盘 / 优雅停止 |
| `tests_support/external_peer_stub.py` | 外部对端替身 | 宿主托管的回环 HTTP 最小桩（msg 发布 / OTLP 导出 200） |
| `tests_support/system_init.py` | 初始化通道 | 5 库生产同构拓扑建库 / 建表 / 播种 / 版本戳；显式重建走 `ops.test_db` |
| `tests_support/system_manifest.py` | 系统档 | 运行清单读写与就绪校验 |
| `tests_support/component_app.py` | 局部组件 | `build_local_component_app` / `LocalComponentAppMixin`；`self.app` 惰性局部壳、`read_captcha_code` 读共享 Redis 真实验证码 |
| `tests_support/permission_admin.py` | 系统档造数 | 内置系统管理员 / 安全管理员授权与解绑（直写库 + 递增共享 Redis 权限版本，失效走生产版本链） |
| `tests_support/config_values.py::temporary_config_values` | 系统档造数 | 临时系统参数（写租户库 `sys_config` + 版本递增 + 收尾还原） |
| `tests_support/auth.py` / `service_token.py` | 系统档客户端 | 用户访问令牌 / 服务 JWT 签发与默认认证头；`service_http` 走真实 HTTP；`issue_service_token` 供服务间真实调用 |
| `tests_support/shared_db.py` / `shared_access.py` | 库造数 | 共享测试库连接 / 会话与准备集；不提供 DDL |
| `tests_support/init_channel.py` | 受控一次性库 | 结构类用例的一次性临时 PostgreSQL / SQLite 文件通道，退出即删 |
| `tests_support/tenant.py` / `service_cases.py` / `cases.py` | 造数与基类 | 服务中间层基类与租户 / 模块 / 配额等造数入口 |
| `tests_support/tenant_source.py` / `redis.py` | 仅局部组件 | `FakeTenantSource` 与 fakeredis 假客户端；不得用于系统档服务注入 |
| `tests_support/collaboration.py` / `platform_registry.py` | 仅局部单元 | 进程级目录 / 拓扑 / 授权视图的保存-恢复（仅协作 / 平台局部单测使用，系统档禁止逐例复位） |

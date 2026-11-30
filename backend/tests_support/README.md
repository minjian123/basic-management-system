# 测试用例结构范式（重写准绳）

> 本文件是**用例怎么写的唯一依据**。重写任何用例前先读它；与旧文件冲突时以本文件为准。
> 依据：《测试规范》「测试库与数据隔离」、《AI开发规范》「覆盖率要求」，以及 13_11 期间在 CI 上
> 逐层暴露的失败（详见 `bms文档/记录/测试记录/`）。

## 一、先认四个事实（真实运行模型）

1. **一个进程装载全部服务**：装配只发生一次，进程级注册表、`get_settings()`、权限快照都只有一份。
2. **插件实例按应用隔离**：请求期一律读 `request.app.state.*`，不要读「最后装配那家」的全局单例。
3. **共享测试库全 worker 共用**：同一张表同时有别人在写；读得到别人的行，也可能读到正在写的行。
4. **覆盖率按模块 100%**：结构必须能触达分支，不靠 `pragma` / `omit` 绕过。

## 二、七条硬规则

| # | 规则 | 反例（见到就改结构） | 正确姿势 |
|---|---|---|---|
| R1 | 装配常驻，用例不自建应用壳 | `ApplicationFactory().create()` 造壳 | 用 `service_app`；确需换实现时用壳，并在收尾 `restore_registry_for(service_app)` |
| R2 | 只写自己的数据 | 固定 `username=user1`、固定角色码、全表清理 | `ns` 派生键（`ns.code("...")`）；断言用「集合包含」或「相对增量」 |
| R3 | 平台默认数据只在准备期下发 | 夹具里 `seed_i18n_in_session` / `ensure_tables` / 全表 `UPDATE` 复位 | 并入 `tests_support/shared_db.py` 的 `prepare_platform` / `prepare_tenant`；用例内零播种、零建表 |
| R4 | 身份与授权走助手 | 直接插 `sys_role` / `sys_user_role` | `assign_system_admin()` / `assign_security_admin()` / `grant_permissions()`；失效由助手负责 |
| R5 | 参数走 `temporary_config_values` | `monkeypatch.setenv(...)` + `get_settings.cache_clear()` | `temporary_config_values(engine, {...})`（自动转覆盖态 + 递增版本） |
| R6 | 独占语义显式声明 | `file_lock(...)`、「整段全局状态只有我一个」 | 命名空间限定 + 唯一业务键；DDL 只在 `isolated_tenant` 隔离库内做（门与锁已退场，不设跨进程互斥，并发交给 PostgreSQL 事务隔离） |
| R7 | 断言不依赖全表口径 | `assert total == 3`、`assert data == []` | 限定到 `ns` 或用下界 + 结构断言（键集 / 顺序 / 状态迁移） |

## 三、写文件前的四问

1. 这条用例**只**依赖自己造的数据吗？别人并发跑会不会变？
2. 夹具里有写操作吗？写的是**平台默认数据**还是**自己的行**？
3. 断言里有「全表条数」「空列表」「稳定主键」吗？
4. 如果把它单独跑、和任意文件混跑、串行跑，结果都一致吗？

四问有一个否，就先改结构，不要改断言。

## 四、批次与验收

- 一批 20~40 个测试文件（不足 20 与相邻同性质包合并，超 40 按子包拆）；**删除重写**，不在旧实现上补丁。
- 每批过两关：**并行档**（`-n auto` 连 PostgreSQL）+ 覆盖率门限（模块级 100%）。
- **串行档不逐批跑**：`-n 1` 连 SQLite 在全部用例重建完成后统一跑一次（与并行档结果一致即通过）；
  逐批串行只证明「无并发时通过」，不能替代并行档判定，且重复占用整轮时间。
- 提交信息写清「删了哪些用例、合并到哪条、失效的 kiwi_id」。

## 五、并行档（PostgreSQL）怎么跑

```bash
# 1) 建库与建表（只在初始化通道做；pytest 进程永不删库）
cd backend
export POSTGRES_TEST_PASSWORD='<测试账号密码>'
export BMS_TEST_DB_URL="postgresql+psycopg://bms_test:$POSTGRES_TEST_PASSWORD@<host>:5432/bms_test_pg"
export BMS_TEST_TENANT_DB_URL="postgresql+psycopg://bms_test:$POSTGRES_TEST_PASSWORD@<host>:5432/bms_test_pg_t1"
export BMS_TEST_ARCHIVE_DB_URL="postgresql+psycopg://bms_test:$POSTGRES_TEST_PASSWORD@<host>:5432/bms_test_pg_archive"
python -m ops.test_db create  --engine postgres --scope all --execute
python -m ops.test_db migrate --engine postgres --scope all --execute

# 2) 跑并行档（方言由环境变量选定，用例与助手不自行判断）
export BMS_TEST_DB_DIALECT=postgres
# 覆盖率采集必须显式打开：不设这两个变量时 `-p engkit.coverage_plugin` 直接不启动，
# `.coverage` 只剩导入期行（实测同一批用例 100% 报成 46%），后续查缺口全是假缺口
export BMS_COVERAGE_DATA="$(git rev-parse --show-toplevel)/.cache/coverage/.coverage"
export BMS_COVERAGE_SOURCE=bms_core
python -m pytest <测试路径> -q -n auto -p no:cacheprovider
```

环境注意：

- **覆盖率采集靠环境变量开关**：`[coverage].data_env` / `source_env`（`engkit.toml`，缺省 `BMS_COVERAGE_DATA` /
  `BMS_COVERAGE_SOURCE`）任一为空即不采集，**不报错也不告警**。跑完只查缺口不重跑：
  `backend/.venv/Scripts/python.exe scripts/tools/preflight/coverage_report.py --module <点分模块>`（Linux 换 `bin/python`）。
- **`max_connections` 按 worker 数配足**：全系统装配下每个 worker 都要连平台库与租户库，24 worker 实测需 ≥ 400；
  连接数不足属环境容量问题，不得靠加等待或退回串行掩盖。
- **Windows 的 psycopg 异步驱动不支持默认 Proactor 循环**：测试基座在会话入口统一切 Selector，无需各仓处理；
  `ops/test_db.py` 入口同口径。
- **库的生命周期归初始化通道**：库为空就地初始化（建表 + 播种，幂等）；已存在但版本戳不符时
  **报错并给出重建命令**（`ops.test_db drop/create/migrate` 或删除 `.cache/test/<name>.db`），
  测试进程绝不自动清库。

## 六、助手清单

| 助手 | 用途 |
|---|---|
| `tests_support/app_state.py::restore_assembled_app` | 收尾把装配态应用恢复原样 |
| `tests_support/plugin_registry.py::restore_registry_for` | 自建壳用完后归还插件注册表 |
| `tests_support/permission_admin.py` | 内置系统管理员 / 安全管理员授权与解绑（含缓存失效） |
| `tests_support/permission_grants.py::grant_permissions` | 给专用主体授自定义角色（只写自己的行） |
| `tests_support/config_values.py::temporary_config_values` | 临时系统参数（覆盖态 + 版本递增） |
| `tests_support/shared_db.py` | 共享库准备集（表 / 参数 / 语言包 / 测试主体 / 服务目录） |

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
| R6 | 独占语义显式声明 | `file_lock(...)`、「整段全局状态只有我一个」 | `own_db(scope="ddl"/"destructive"/...)`；跨进程互斥用读写门，不用文件锁 |
| R7 | 断言不依赖全表口径 | `assert total == 3`、`assert data == []` | 限定到 `ns` 或用下界 + 结构断言（键集 / 顺序 / 状态迁移） |

## 三、写文件前的四问

1. 这条用例**只**依赖自己造的数据吗？别人并发跑会不会变？
2. 夹具里有写操作吗？写的是**平台默认数据**还是**自己的行**？
3. 断言里有「全表条数」「空列表」「稳定主键」吗？
4. 如果把它单独跑、和任意文件混跑、串行跑，结果都一致吗？

四问有一个否，就先改结构，不要改断言。

## 四、批次与验收

- 一批 10~15 个文件；**删除重写**，不在旧实现上补丁。
- 每批必须过三关：`-n 6` 混跑、`-n 1` 串行、覆盖率门限（模块级 100%）。
- 提交信息写清「删了哪些用例、合并到哪条、失效的 kiwi_id」。

## 五、助手清单

| 助手 | 用途 |
|---|---|
| `tests_support/app_state.py::restore_assembled_app` | 收尾把装配态应用恢复原样 |
| `tests_support/plugin_registry.py::restore_registry_for` | 自建壳用完后归还插件注册表 |
| `tests_support/permission_admin.py` | 内置系统管理员 / 安全管理员授权与解绑（含缓存失效） |
| `tests_support/permission_grants.py::grant_permissions` | 给专用主体授自定义角色（只写自己的行） |
| `tests_support/config_values.py::temporary_config_values` | 临时系统参数（覆盖态 + 版本递增） |
| `tests_support/shared_db.py` | 共享库准备集（表 / 参数 / 语言包 / 测试主体 / 服务目录） |

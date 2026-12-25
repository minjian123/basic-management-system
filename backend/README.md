# BMS 后端（backend）

> FastAPI 后端工作区（uv workspace）：共享基座库 `bms_core` + 11 个服务工程；阶段一 ~ 阶段九已收口，当前阶段十（系统集成与消息）在途。

## 项目简介

BMS 平台后端服务：Python 3.14 + FastAPI + hypercorn + Pydantic v2 + SQLAlchemy 2.0（异步）+ Alembic，**一服务一工程一库**（`services/` 下 11 个服务，共享基座库 `libs/bms_core`）。

- **已交付**：monorepo 分层目录、L0 根基类与集合体系、模块基类（仓储 / 服务 / 请求响应 / ORM）、core 横切基座（配置 / 异常 / 安全 / 日志 / 序列化 / 锁 / 雪花 ID）、数据访问底座（引擎 / 会话 / 读写路由 / 租户 / 工作单元 / 迁移链）、配置管理 / 日志体系 / 健康检查（`/healthz` `/readyz`）、认证与会话、验证码与账号治理、数据脱敏、动态菜单与权限元数据。
- **在途**：阶段七 RBAC 基础模块（角色管理 / 权限计算 / 用户完整域 / 租户治理）。
- **仍为占位契约**（Null 实现）：跨阶段与能力域基座中尚未落地的部分，真实实现随对应阶段回补。

分层职责、依赖方向与目录登记见《[后端开发规范](../bms文档/规范/后端开发规范.md)》；基类权威清单见《[后端基类清单](../bms文档/后端基类清单.md)》。

## 快速启动

前置：Python 3.14（uv 管理）。

```bash
cd backend
uv sync
uv run python -m bms_platform          # 各服务启动入口（读 config 的 [server] host/port；SIGTERM 先摘流再优雅收尾）
# 其他服务：python -m bms_identity / bms_tenant / bms_org / bms_file / bms_notification / bms_search / bms_ai / bms_report
# 本地并行多服务时用 BMS_SERVER__PORT 覆盖端口（每服务独立配置归 06_需求）
# 本地「全套」一键起停（推荐；三服务各绑 loopback 别名 127.0.0.2~5 + **同一 8000 端口**，与服务间
# 基址模板 http://{service}:8000 同形；自愈 /etc/hosts 别名与 deploy/.dev-keys.local 开发密钥）：
#   python3 scripts/tools/dev/本地全套.py up       # 幂等起 tenant/platform/identity（已在跑则跳过）
#   python3 scripts/tools/dev/本地全套.py seed     # 租户注册库 + 菜单元数据 + 建号（**首次起栈后跑一次**）
#     └ 缺省账号 `admin`；**口令缺省随机生成并仅打印一次**——凭据**只登记在《bms文档/用户文档/本地资源.md》
#       「BMS 应用账号」节**（凭据不入库、不写入其他文档；可 `--username` / `--password` 覆盖）
#   python3 scripts/tools/dev/本地全套.py status   # 进程与 /healthz、/readyz 一览
#   python3 scripts/tools/dev/本地全套.py unlock   # 解锁账号（清失败计数 / 锁定时间 + Redis 计数键）
#   python3 scripts/tools/dev/本地全套.py down     # 有界停（TERM → 5s → KILL；仍不死则报错交人工）
#   # 登录防爆破：5 次失败锁 15 分钟（20003「账号已锁定」）——**验验证码请用不存在的账号试错口令**，
#   # 别拿真账号连试错密码；真被锁了跑上面的 unlock。
#   # 库结构变更后：up --reset-db（先把 database/bms/bms_*.db 备份移走）；前端映射：env 子命令
# 容器 / 开发服务器（mjbk）**只在发布验证时**使用；开发态一律本机裸跑。
# 后端**断点调试**单个服务（三服务形态）：脚本 up 起的是后台进程（无调试器），故先腾出该服务：
#   python3 scripts/tools/dev/本地全套.py stop identity      # 停脚本纳管的 identity（其余三个保持）
#   uv run python -m ops.dev_run --service identity       # 等价命令行；IDE 用 launch 项
#   # 「后端：单服务（debugpy · 本机三服务）」（即以上为 module）→ 断点 / 变量 / 调用栈齐备
#   python3 scripts/tools/dev/本地全套.py up                 # 调试完补回三服务
# 或：uv run hypercorn bms_platform.asgi:app --bind 0.0.0.0:8000
# 验证：/healthz 返回 {"status":"ok","service":"platform","version":"..."}；/readyz 就绪（依赖不可达为 503）；/docs Swagger
uv run pytest   # 全量用例（工作区根；含 Kiwi TCMS 用例 ID 标注）
# 工程级范围：进入某工程目录 `uv run pytest` 只跑该工程（如 cd services/org / cd libs/bms_core），不落根全量

# 租户独立库路由与批量迁移演练（SQLite / mjbk 三库临时库；bms_test 前缀随机命名并自动清理）：
#   uv run python -m ops.drill_tenant_routing --dry-run --engine all
#   uv run python -m ops.drill_tenant_routing --engine sqlite
#   uv run python -m ops.drill_tenant_routing --engine all --require-all --report ../../tmp/02_04_drill_all.json
# 详见《租户独立库路由与批量迁移演练说明》（bms文档/资料/开发服务器/linux/）

# 服务运行镜像（按服务参数化；构建上下文 backend/，锁文件一致、非目标服务源码不入镜像）
# CI 由服务子流水线 service-build / service-release 构建推送（deploy/ci/templates/backend-service.yml）
docker build --provenance=false --build-arg SERVICE=platform -f backend/Dockerfile backend/ -t bms-platform:dev
docker run --rm -p 8000:8000 bms-platform:dev        # 平台库需先建表（启动期自动建表 / ops.init_schema）；容器编排 / 回滚见下
# 服务编排 / 一键部署 / 回滚 / 健康门禁（09_02，在部署机 deploy/ 目录）：
#   python3 scripts/tools/deploy/release.py --deploy-dir ~/deploy bootstrap
#   python3 scripts/tools/deploy/release.py --deploy-dir ~/deploy deploy --service platform --tag <sha 或 vX.Y.Z>
#   python3 scripts/tools/deploy/release.py --deploy-dir ~/deploy rollback --service platform
# 详见《服务编排与发布部署使用说明》（bms文档/资料/开发服务器/linux/）

# 本地门禁（与 CI 同口径）
uv run ruff check . && uv run ruff format --check . && uv run pyright
(cd .. && python3 scripts/tools/preflight/测试改动内容.py)   # 开发环：只跑改动相关（直接依赖用例 + 受影响前端包 + 改动文件 ruff）
                                                              # 全量 pytest / 全量覆盖率只在 CI 执行（本地守卫会拒绝，无 --full 逃生口）
uv run python -m ops.check_modules                            # 模块注册清单校验
cd .. && python3 scripts/tools/base_check/check_base.py        # 基座自检（须在仓库根）
python3 scripts/tools/base_check/check_service_boundaries.py  # 服务边界护栏（共享库 / 服务依赖、分层单向、表 / 表前缀跨服务唯一）
python3 scripts/tools/check_docs/check_status.py              # 需求 / 任务 / 计划状态一致性
python3 scripts/tools/preflight/推送.py     # 推送入口：预检（静态 + 基座/边界 + 受影响工程用例 + 变更源文件覆盖率门禁）通过才推送
                                                              #   无参 = 快速档（只静态 + 护栏）；--full = 全量静态 + 定向用例（全量测试只在 CI）
                                                              #   场景闸门：工作树脏即拒（开发中用 scripts/tools/preflight/测试改动内容.py）
```

## 依赖与版本

依赖由 `uv` 管理，版本以 `uv.lock` 锁定（必须提交）；Python 版本由 `.python-version` 固定（当前 **3.14**）。下表为 2026-09-10 验证时的锁定版本，日常以 `uv.lock` 为准。

**运行时依赖**：

| 依赖 | 版本 | 用途 |
| --- | --- | --- |
| fastapi | 0.141.1 | Web 框架 |
| hypercorn | 0.18.0 | ASGI 服务器（HTTP/1.1 + HTTP/2） |
| pydantic / pydantic-settings | 2.13.5 / 2.15.0 | 校验与配置 |
| sqlalchemy | 2.0.52 | ORM |
| alembic | 1.19.2 | 数据库迁移机制（当前无脚本，按新基线重建） |
| aiosqlite / aiomysql | 0.22.1 / 0.3.2 | SQLite / MySQL 异步驱动 |
| psycopg[binary] | 3.3.5 | PostgreSQL 异步驱动 |
| dmPython | 2.5.38 | 达梦官方同步驱动 |
| structlog | 26.1.0 | 结构化日志 |
| redis | 8.1.0 | 缓存 / 有序集合封装（redis.asyncio） |
| python-multipart | 0.0.32 | 表单 / 文件上传 |
| httpx | 0.28.1 | HTTP 客户端与测试 |
| sortedcontainers | 2.4.0 | 有序集合基座（core/collections） |

**开发依赖**：pytest 9.1.1、pytest-asyncio 1.4.0、pytest-cov 7.1.0、ruff 0.16.6、pyright 1.1.411、fakeredis 2.38.0（含 lupa 2.8，Redis 封装测试）。

**Python 3.14 兼容验证（2026-09-10）**：

- 上列全部运行 / 开发依赖在 **Python 3.14.4** 安装并通过 import 冒烟；`uv run pytest` 全量用例通过（覆盖率 100%）。
- Celery 5.6.3、SpiffWorkflow 3.2.0 以 `uv run --with` **临时环境**安装并通过 import 冒烟（阶段二前仅验证，不写入锁定依赖）。
- dmPython 2.5.38 连接开发环境达梦 DM8 实例执行 `SELECT 1` 通过（凭据不入库，连接方式见内部部署文档）。
- **结论：保持 Python 3.14**（未触发回退）。若后续任一核心依赖在 3.14 不兼容：整体回退 3.13（`.python-version`、`requires-python>=3.13`、重新 `uv lock`、全量测试通过），并同步更新《项目规划说明》2.1/17 与《开发部署规划》第 10 节。

## 目录结构

```text
backend/
├── Dockerfile        # 服务运行镜像（按服务参数化：--build-arg SERVICE=<服务>）
├── .python-version   # 固定 Python 3.14
├── pyproject.toml    # 工作区根（[tool.uv.workspace] 成员 + dev 依赖 + ruff / pyright / pytest 配置）
├── uv.lock           # 依赖锁定（必须提交）
├── config.toml       # 配置基线（分区与关键键，逐项注释；不含密钥）
├── config.dev.toml   # dev 环境覆盖（日志 console/DEBUG、CORS 放行本地前端）
├── config.test.toml  # test 环境覆盖（日志 json/INFO、CORS 空）
├── config.prod.toml  # prod 环境覆盖（日志 json/WARNING、CORS 空）
├── .env.example      # 全部 BMS_ 应用键模板（复制为 .env 使用，密钥留空）
├── alembic.ini       # 迁移配置（按「服务 × 数据源」分链的配置段；全 7 段保留）
├── alembic/          # 迁移机制（服务 × 数据源分链；当前无脚本；详见 alembic/README.md）
├── scripts/          # 开发期脚本（new_service.py 服务脚手架）
├── README.md         # 本文件
├── typings/          # 局部类型存根（sortedcontainers / fakeredis，pyright stubPath）
├── benchmarks/       # 微基准（bench_collections.py，手动执行、CI 不跑）
├── tests_support/    # 测试共享脚手架（认证 / 菜单元数据 / 租户来源与 SQL 辅助）
├── ops/              # 运维脚本：check_{modules,plugins,tables,contracts,budget} · contract_{snapshot,gate,smoke} · event_contracts · gateway_config · db_admin · drill_tenant_routing · init_schema · init_tenant · migrate_tenants · provision_tenant · dev_run · seed_*.py · test_db
├── libs/bms_core/    # 共享基座库（各服务复用；包 bms_core，src 布局）
│   ├── pyproject.toml
│   ├── src/bms_core/
│   │   ├── application.py  # 服务应用装配基座（service_lifespan + BaseServiceApplicationFactory）
│   │   ├── core/     # L0 根基类 · 集合体系（有序 / 并发 / Redis）· 中间层基类 · core 横切（配置 / 异常 / 安全 / 日志 / 序列化 / 锁 / 雪花 ID / 上下文 / 资源）
│   │   ├── api/      # 接口层基座（路由基类 / 依赖 / 中间件 / 异常处理器 / 探针）
│   │   ├── db/       # 数据访问底座（引擎 / 会话 / 读写路由 / 租户 / 引擎注册表 / 工作单元 / 建表与迁移链）
│   │   ├── repositories/  # 仓储基类（契约 / 内存 / 作用域 / DB 实现）
│   │   ├── services/ # 服务基类（含事务扩展）+ 模块 / 表归属注册表
│   │   ├── schemas/  # 契约基类 BaseSchema + 分页 / 排序 / 游标 / 统一响应
│   │   ├── models/   # ORM 基类 BaseModel + 共享模型子包（platform / identity / tenant，跨服务共用表）
│   │   └── <能力域>/ # 横切能力域（cache / lock / health / storage / tracing / … 契约与实现）
│   └── tests/        # 基座库测试（不依赖具体服务应用）
└── services/         # 11 个服务工程（一服务一工程一库）
    ├── platform/     # 平台地基 / 配置服务（服务目录 / 插件 / 字典 / 图标 / 菜单权限元数据 / 查询方案 + demo 样板）
    ├── identity/     # 认证与身份服务（会话 / 验证码）
    ├── tenant/       # 租户与配置服务
    ├── org/          # 组织主数据服务
    ├── file/         # 文件服务
    ├── notification/ # 通知服务
    ├── search/       # 检索服务
    ├── ai/           # AI 服务
    └── report/       # 报表打印服务
```

> 各服务工程同构：`pyproject.toml` + `src/bms_<服务>/`（`main` / `asgi` + `api` / `services` / `repositories` / `models` / `schemas`）+ `tests/`；新增服务用 `python scripts/new_service.py <服务名>` 生成骨架。
>
> 分层职责、依赖方向（服务只依赖共享库与自身、共享库不依赖服务、服务之间不互相 import）与目录登记见《[后端开发规范](../bms文档/规范/后端开发规范.md)》。

## 文档导航

- 仓库根 [README](../README.md)
- 《[后端开发规范](../bms文档/规范/后端开发规范.md)》·《[后端基类清单](../bms文档/后端基类清单.md)》
- 《[架构设计 · 后端基础类体系](../bms文档/设计/架构设计/04_架构设计_后端基础类体系.md)》
- 《[测试规范](../bms文档/规范/测试规范.md)》
- 阶段一（骨架）：[需求总览](../bms文档/项目/01_项目骨架/需求/00_需求_项目骨架.md) · [任务基线](../bms文档/项目/01_项目骨架/任务/04_CI与阶段验收/04_CI与阶段验收.md) · [阶段计划](../bms文档/项目/01_项目骨架/计划/01_计划_项目骨架.md) · [阶段测试报告](../bms文档/项目/01_项目骨架/01_测试报告_项目骨架.md)
- 阶段七（RBAC 基础模块）：[需求总览](../bms文档/项目/07_RBAC基础模块/需求/00_需求_RBAC基础模块.md) · [任务基线](../bms文档/项目/07_RBAC基础模块/任务/01_插件化挂接/01_插件化挂接.md) · [阶段计划](../bms文档/项目/07_RBAC基础模块/计划/01_计划_RBAC基础模块.md)
- 《[项目规划说明](../bms文档/规划/项目规划说明.md)》

# scripts — 开发期工具链

> 开发期工具链（统一收于 `scripts/tools/`）：本机开发与依赖外置、基座与边界护栏、文档校验、推送前预检、治理统计与远程运维。

## 定位与边界

- 只放**开发期工具链**；产品运维脚本见 `ops/`（后端开发期运维脚本在 `backend/ops/`），部署产物见 `deploy/`。
- 工具以 Python 标准库或 uv 管理依赖为主，Windows / Linux 均可用；少数工具的**可选**第三方依赖列在其目录 `requirements.txt`（如 `tools/preflight/` 的 pyyaml，缺失时对应检查降级跳过），按需装到本机 `python3`；可执行入口统一「**Python 单一实现 + 薄包装**」——逻辑只在同名 `.py`（如 `本地全套.py`），Linux `.sh` / Windows `.bat` 仅转调同目录 `.py`；被拷到目标机执行的脚本（`backup/`、`wol/`、`llamacpp/`）须**包装与 `.py` 成对拷贝**。
- 凭据统一存 `deploy/.env`（不入库），各工具自动读取，不硬编码密码。

## 工具清单（`tools/` 子目录）

| 工具 | 用途 |
| --- | --- |
| `tools/dev/` | **本机裸跑全套**（`本地全套`：三服务起停 / seed / status / logs / unlock）、宿主端口清理（`清理宿主端口`）与 5002 模块产物服务守护（`确保模块产物服务`）——Python 单一实现，Linux `.sh` / Windows `.bat` 薄包装 |
| `tools/deps/` | 依赖外置维护（`外置依赖` / `还原依赖` / `重装依赖`：Python 单一实现，Linux `.sh` / Windows `.bat` 瘦包装） |
| `tools/preflight/` | 推送入口与开发环入口（`推送.py`：预检是推送的内部步骤，档位按待推提交自动选，通过才推送；`测试改动内容.py`：开发环；工作树脏即拒；可选依赖 pyyaml 见同目录 `requirements.txt`） |
| `tools/perf/` | 全量耗时测量（`test_perf_baseline.py`：分批全量跑 / 最慢项 / 写库微基准三张表 + 基线 `deploy/perf/test_perf_baseline.json`；显式 `.py` 文件分批、批间串行，不需要守卫逃生开关，覆盖率只走 engkit 采集插件） |
| `tools/base_check/` | 基座与边界护栏：`check_base.py`、`check_backend_base.py`、`check_service_boundaries.py`、`check_bare_collections.py`、`check_docs_scope.py`、`check_prototype_review.py`、`check_env_example.py`、`check_links.py`（链接自洽，**本地手工跑**，不挂 CI） |
| `tools/check_docs/` | 项目文档状态一致性核对（`check_status.py`：需求 / 任务 / 计划三处，同挂 `base-integrity`） |
| `tools/governance/` | 治理脚本（`collect_metrics.py` 阶段度量 + 用例统计、`review_stage.py` 阶段末复盘清单、`boundary_metrics.py` 越界 / 跨库 / 例外计数、`check_release.py` 发布检查只读报告：CI / 迁移与建表 / 当日备份 / 契约快照 + 不可用降级 / 严格模式 / JSON、`drill_restore.py` 恢复演练治理：备份产物恢复至临时目标校验清理、在用路径护栏、RTO / RPO 只报告对照、`--record` 显式经 05-03 接口登记、`--json` / 脱敏、`check_inventory.py` 容量与许可清单只读报告：版本 / 许可与依赖 / 容量水位 / 密钥到期 + 子项明细 / 不可用降级 / 严格模式 / JSON） |
| `tools/deploy/` | 服务编排与发布部署（`release.py`：bootstrap / deploy / rollback，在部署机执行；`stop_services.py`：开发期停业务栈、保留基础设施） |
| `tools/docker/` | 本地镜像拉取辅助（`拉取镜像` + `镜像清单.txt`：Python 单一实现，Linux `.sh` / Windows `.bat` 薄包装） |
| `tools/observability/` | 可观测部署辅助（`render_alertmanager.py` 从 `deploy/.env` 渲染配置；产物不入库） |
| `tools/wol/` | 开发服务器电源控制（远程唤醒 / 睡眠 / 关机 mjbk，睡眠含 RTC 定时唤醒；关机为破坏性操作；Python 单一实现 + `.sh` 薄包装） |
| `tools/ssh/` | mjw 电源控制（WOL 唤醒并等待 SSH 就绪 / 睡眠 / 关机；SSH 公钥免密 + sudo 免密，Python 单一实现 + `.sh` / `.bat` 薄包装） |
| `tools/strata/` | mjw 上 Strata 推理服务的上下文档位切换（`切换上下文`：128k / 256k / 512k / 800k，改预设并重启，回读 `/v1/models` 校验；收尾降 `vm.swappiness` 并清 swap，避免换出页拖慢解码） |
| `tools/winrm/` | **兼容层**：mjw 已换 Ubuntu，电源入口改走 `tools/ssh/`，本目录仅保留转发同名脚本（桌面旧入口更新后可删除） |
| `tools/defect/` | 缺陷工具链（REPRO 复现包自动上报 / AI 修复 / 一键复现） |
| `tools/backup/` | 开发服务器备份脚本（版本管理源；`backup_daily` Python 单一实现 + `.sh` 薄包装，部署须两文件成对） |
| `tools/reorder_design/` | 设计文档节点编号重排 |
| `tools/reorder_stage/` | 阶段目录编号重排（`renumber_stage.py`） |
| `tools/workbuddy/` | WorkBuddy 桌面端补丁脚本 |
| `tools/ide/` | IDE 工作区状态修复（`fix_scm_state.py`：源代码管理面板看不到仓库，VS Code / CodeBuddy 通用，Linux / Windows 双平台；判两处——工作区库 `visible` 覆盖 + 全局库「仓库」视图隐藏） |
| `tools/opencode/` | opencode Web 手机扫码访问（`配对二维码`：出一次性配对链接与二维码 PNG，手机无 App 时用浏览器扫码直连；Python 单一实现 + 双平台薄包装；可选依赖 segno 见同目录 `requirements.txt`） |

## 常用命令

> 在**仓库根（`bms/`）**执行。

```bash
python3 scripts/tools/dev/本地全套.py up                        # 本机三服务起栈（首次后跑 seed；org 随组织主数据归 mdm，已不在平台服务清单）
python3 scripts/tools/preflight/测试改动内容.py                 # 开发环：只跑改动相关（改完即测用这个）
python3 scripts/tools/preflight/推送.py     # 推送入口（须先提交：工作树脏即拒；预检通过才推送）
python3 scripts/tools/perf/test_perf_baseline.py all   # 全量耗时测量（分批 + 最慢项 + 微基准）
python3 scripts/tools/base_check/check_links.py               # 链接自洽（本地手工）
python3 scripts/tools/deps/外置依赖.py                         # 依赖外置态复位（Windows：scripts\tools\deps\外置依赖.bat）
python3 scripts/tools/governance/check_release.py              # 发布检查只读报告（5 项；缺数据源降级不可用；--strict / --json）
python3 scripts/tools/governance/drill_restore.py --archive tmp/backup.tar.gz              # 恢复演练只读报告（临时目标恢复校验清理；--object-key / --log-id 三选一）
python3 scripts/tools/governance/drill_restore.py --log-id <记录主键> --record --json       # 演练通过后经 05-03 登记接口登记（显式 --record）
python3 scripts/tools/governance/check_inventory.py                     # 容量与许可清单只读报告（4 类；缺数据源降级不可用；--strict / --json）
python3 scripts/tools/governance/check_inventory.py --capacity-file tmp/watermarks.json --sbom-dir tmp/sbom  # 本地水位 / SBOM 来源
```

## 文档导航

- 仓库根 [README](../README.md)
- 《[AI 开发规范](../bms文档/规范/AI开发规范.md)》·《[测试规范](../bms文档/规范/测试规范.md)》·《[部署发布规范](../bms文档/规范/部署发布规范.md)》
- 《[开发机部署使用说明总览（Linux）](../bms文档/资料/开发机/linux/开发机部署使用说明总览.md)》·《[开发机部署使用说明总览（Windows）](../bms文档/资料/开发机/windows/开发机部署使用说明总览.md)》·《[开发服务器部署使用说明总览](../bms文档/资料/开发服务器/linux/开发服务器部署使用说明总览.md)》

> 各工具详细用法见其自带 `README.md` 或 docstring，以及 `bms文档/` 下对应的使用说明。

# DeepSeek Harness（dsh）部署与使用说明

> mjpc 开发机（Ubuntu 26.04 / Node 24 + pnpm 11.7.0）· 基于 deepseek-harness `dsh-0.1.7-rc.2`（commit `477b4f4205`）

[文档首页](../../../文档首页.md) › 资料 › [AI](../) › linux › deepseek_harness 部署与使用说明

## 1. 概述 <a id="intro"></a>

DeepSeek Harness（命令 `dsh`）是 [DeepSeek AI](https://deepseek.com) 开发的**开源 agent harness（智能体框架）**，
构建于「一切皆插件」架构，由 [Cordis](https://github.com/cordiverse/cordis) 驱动（设计见论文
[_A Programming Paradigm for Spatiotemporal Composability_](https://arxiv.org/abs/2608.25512)）。

它提供多种运行形态（profile）：`web`（浏览器 UI，最常用）、`tui`（终端）、`headless`（跑一次任务即退出），
由「有序的插件补丁层 + 用户覆盖」合成一个可启动的 profile。当前处于**开发者预览**阶段，快速迭代、
**未来会有破坏兼容性变更**——生产使用先读仓库 [安全说明](https://github.com/deepseek-ai/deepseek-harness/blob/main/SAFETY.md)。

| 项 | 值 |
| --- | --- |
| 包名 | `@deepseek-ai/dsh-root`（monorepo 根） |
| 版本 | 0.1.7-rc.2（monorepo `package.json`） |
| 许可证 | MIT |
| 官方文档 | [deepseek-harness.github.io/deepseek-harness](https://deepseek-harness.github.io/deepseek-harness/) |
| 仓库 | [github.com/deepseek-ai/deepseek-harness](https://github.com/deepseek-ai/deepseek-harness) |
| 本机源码 | `/home/minjian/develop/deepseek-harness` |

本项目采用**源码运行**（跑本机克隆的构建产物：`node apps/cli/lib/bin.js web`；**不得用 `pnpm dsh web`**，tsx 源码模式会让工具调用全废，见 7.2），并配了桌面快捷方式一键更新与启停脚本（见第 6 节）。

## 2. 环境要求 <a id="prereq"></a>

| 项 | 要求 | 本机 |
| --- | --- | --- |
| Node.js | `^22.19.0 \|\| >=24.0.0` | v24.20.0（nvm 管理，默认 24） |
| pnpm | 11.7.0（`packageManager` 锁定） | 11.7.0 |
| 包管理器镜像 | 建议 npmmirror（淘宝） | `NVM_NODEJS_ORG_MIRROR` 已指向 npmmirror |

> Node 与 pnpm 由 nvm 提供（`~/.bashrc` 已加载 nvm，默认 Node 24）；pnpm 建议配 `registry=https://registry.npmmirror.com` 加速。
> 依赖已安装（仓库含 `pnpm-lock.yaml`），首次或更新依赖时才需 `pnpm install`。

## 3. 获取与构建 <a id="build"></a>

### 3.1 方式一：源码运行（本项目采用） <a id="build-source"></a>

```bash
# 克隆（国内网络可加 ghfast.top 前缀加速）
git clone https://github.com/deepseek-ai/deepseek-harness.git /home/minjian/develop/deepseek-harness
# 加速写法：git clone https://ghfast.top/https://github.com/deepseek-ai/deepseek-harness.git

cd /home/minjian/develop/deepseek-harness
pnpm install                      # 安装依赖（建议 npmmirror 源）
pnpm run build                    # 准备仓库产物（生产 Web runner 必需）
node apps/cli/lib/bin.js web      # 启动 Web UI（默认 http://127.0.0.1:3080）
```

> `pnpm run build` 只准备产物，不重复构建；启动一律用**构建产物 + 纯 node**（`node apps/cli/lib/bin.js web`），直接复用已构建产物。
> **不得用 `pnpm dsh web`**：tsx 源码模式会同时加载 src 与 lib 两份核心包，dsh-tools 模块级 Symbol 分裂，所有工具调用报
> `Cannot read properties of undefined (reading 'prepare')`（详见 7.2）。改动源码后需重新 `pnpm run build`。

### 3.2 方式二：npm 直接运行（免克隆） <a id="build-npm"></a>

```bash
npx @deepseek-ai/dsh web
```

适合只想快速体验、不改源码的场景；跑的是发布包。

## 4. 运行 dsh <a id="run"></a>

### 4.1 CLI 命令 <a id="run-cli"></a>

`pnpm dsh` 等价于 `node --import tsx/esm apps/cli/src/bin.ts`（仓库内脚本入口）：

| 命令 / 选项 | 说明 |
| --- | --- |
| `dsh web` | 启动 Web UI（= `--profile web`），默认 `http://127.0.0.1:3080` |
| `dsh --profile <name>` | 启动 `$DSH_HOME/profiles` 下指定 profile（web / tui / headless…） |
| `dsh --profile headless "<任务>"` | 跑一次任务、打印结果后退出 |
| `dsh plugin --profile <name> add <pkg>` | 向 profile 安装插件（转发给 pnpm） |
| `dsh --patch <path>` | 追加一层补丁叠加（可重复） |
| `dsh --dump-config` | 打印合成后的 profile 配置树 |
| `-V` / `--version` | 版本号 |

### 4.2 Web UI 参数 <a id="run-web"></a>

`dsh web` 的专属 flag：

| flag | 说明 |
| --- | --- |
| `--port <port>` | 监听端口；传 `0` 让系统自选空闲端口（默认 3080） |
| `--host <host>` | 绑定地址（CLI **不支持 `0.0.0.0`**，会按用法错误退出） |
| `--no-open` | 仅起服务器、不自动打开浏览器 |
| `--trusted-host <authority...>` | `/api` 浏览器信任围栏额外接受的具名 authority |

行为：

- **本机启动**自动用默认浏览器打开页面；**SSH 远程启动**（`SSH_CONNECTION`/`SSH_TTY` 非空）只打印宿主机 URL、不打开浏览器。
- 生产 Web runner 依赖 `pnpm run build` 的产物（见 3.1）。

```mermaid
flowchart LR
  subgraph mjpc ["mjpc 开发机"]
    SC ["桌面快捷方式<br/>dsh-web-start.sh"]
    PN ["node apps/cli/lib/bin.js web<br/>(构建产物，非 tsx)"]
    RUN ["生产 Web Runner<br/>(需 pnpm run build 产物)"]
    UI ["Web UI :3080<br/>默认浏览器"]
    Cfg ["DSH_HOME ~/.dsh<br/>settings.yaml + .credentials.yaml"]
    LLM ["模型 Provider<br/>DeepSeek / 自托管"]
  end
  SC --> PN --> RUN --> UI
  RUN -.->|"读取配置 / 凭据"| Cfg
  RUN -->|"OpenAI 兼容请求"| LLM
```

## 5. 配置与模型 <a id="config"></a>

### 5.1 DSH_HOME 目录 <a id="config-home"></a>

未显式设置 `DSH_HOME` 时默认 `~/.dsh`：

```text
~/.dsh/                          # DSH_HOME
├── profiles/                    # 各 profile，--profile 从这里启动
│   └── web/                     #   web profile（含 node_modules 与补丁层）
├── settings.yaml                # 全局设置：provider 引用、模型 input 模态等
├── .credentials.yaml            # API key（write-only，设置页只存引用、不回显明文）
└── storages/                    # 会话 / 存储数据
```

> 模型改动**下一次请求即生效，无需重启服务器**（见 5.2）。

### 5.2 配置模型 Provider <a id="config-model"></a>

在 Web UI 的 **Settings → Models** 中配置（改动静态生效）：

- **DeepSeek**：卡片内填 API Key 保存，密钥写入 `$DSH_HOME/.credentials.yaml`。
- **Add provider**：选目录内置 provider（Anthropic / OpenAI 等），填 Key；目录自动提供端点、协议、模型清单。
- **Add a custom provider**：接自托管 / 企业网关——填 Provider ID（**永久**，请求与会话都引用它，改名=新增再删旧）、base URL、协议、凭据、至少一个模型。可点「Fetch available models」拉取候选。
- **视觉模型**：自定义 provider 手填的模型默认视为纯文本，附图会被拒。需在 `~/.dsh/settings.yaml` 给该模型加 `input: [text, image]`，或整路用 `defaultInput: [text, image]` 兜底：

  ```yaml
  llm-pi-ai:
    providers:
      my-gateway:
        apiKeyEnv: GATEWAY_API_KEY   # 从环境变量取 Key
        api: openai-completions
        baseURL: https://gateway.example/v1
        defaultInput: [text, image]
        models:
          - id: vision-preview
  ```

### 5.3 接入本地 llama.cpp 服务（本机） <a id="config-llamacpp"></a>

本地模型走自定义 provider `llamacpp`，接本机的 `llama-server`（`127.0.0.1:8080`，服务部署见《[llamacpp部署使用说明](llamacpp部署使用说明.md)》），模型为 Qwen3.8-27B（Q4_K_M）：

> **坑**：pi-ai 的 OpenAI 兼容实现对**无鉴权的本地服务也要求 API key 或 `Authorization` 头**（dsh 已知限制），不配凭据则发消息报 `No API key for provider: llamacpp`。解法：配一个**占位 key** 即可——llama.cpp 不校验它，任意非空值可用。

本机实际配置：

```yaml
# ~/.dsh/settings.yaml
llm-pi-ai:
  providers:
    llamacpp:
      displayName: 本地（llama.cpp）
      api: openai-completions
      baseURL: http://127.0.0.1:8080/v1
      apiKeyEnv: LLAMACPP_API_KEY   # 占位 key 的凭据引用
      models:
        - id: /home/minjian/ai/models/Qwen3.8-27B-UD-Q4_K_M.gguf   # llama-server 上报的 id 即模型路径
          name: Qwen3.8-27B-UD-Q4_K_M
          contextWindow: 210000   # 与服务端 -c 215040（约 210K）一致
          maxTokens: 32000
```

```yaml
# ~/.dsh/.credentials.yaml 的 refs 段
refs:
  LLAMACPP_API_KEY: no-key-needed   # 占位值，llama.cpp 不校验
```

使用注意：

- `settings.yaml` 与 `.credentials.yaml` 的**字段级**改动**下一次请求即生效**，无需重启；但 `llm-pi-ai.providers` 是**整段校验（全有或全无）**——段内任一路由配置不被 pi-ai 服务时整段被拒（本地模型随其它 provider 一起消失），且**校验失败后不会自动恢复，需重启 dsh web**（见第 7.2 节 FAQ）。
- `agent-default-model` 默认是 `deepseek-official`（DeepSeek API）；要用本地模型，在 Web UI 的模型选择器里**手动选择**本地模型。

## 6. 桌面快捷方式（本机定制） <a id="desktop"></a>

为免每次敲命令，桌面配了「更新 dsh与插件」一键更新项，启停走脚本（图标 `~/.local/share/icons/dsh-web.svg`）：

| 项 | 位置 / 行为 |
| --- | --- |
| 桌面项 `更新 dsh与插件` | `~/.local/share/applications/更新 dsh与插件.desktop`，`Terminal=true` 直跑 `bash ~/.local/bin/dsh-update.sh`（dsh 专属脚本，独立于 bms 仓库；2026-09-24 从 `bms/scripts/tools/dsh/` 迁出） |
| `~/.local/bin/dsh-web-start.sh` | 启动 dsh web：加载 nvm(Node24+pnpm) → **启动前自动检查并更新**（调 `dsh-update.sh --boot`，无人值守，失败不阻断；`DSH_START_SKIP_UPDATE=1` 可临时跳过）→ cd 仓库 → exec `node apps/cli/lib/bin.js web`（**构建产物方式**；前台，终端内跑便于看日志；缺产物时提示先构建。**不得用 `pnpm dsh web`**，原因见 7.2 FAQ） |
| `~/.local/bin/dsh-web-stop.sh` | 停止 dsh web：按端口 3080 定位 PID → kill → 等端口释放(≤5s) → 兜底 kill -9 → notify-send |

```text
~/.local/bin/
└── dsh-update.sh       # 更新 dsh 源码与 web 插件（独立于 bms 仓库）
└── dsh-web-start.sh    # 启动 dsh web（前台）
└── dsh-web-stop.sh     # 停止 dsh web（按端口，含兜底强杀与通知）
（桌面项 Exec 直接指向 ~/.local/bin/dsh-update.sh）
```

`dsh-update.sh` **幂等更新流程**：先比对版本——dsh 主体比对本地 HEAD 与 origin/master，插件（dsh-free-vision、dshmarket）比对已装版本与 npm 最新（查询在 profile 目录内执行，**走国内镜像 npmmirror**）；**全部一致且 web 在跑 → 提示退出（不动 web）；web 未跑 → 直接启动**；任一落后才停 web → 只更新落后项（`git pull --ff-only` / `pnpm install` / `pnpm run clean` / `pnpm run build`、插件 `up --latest` + `rebuild` 重跑插件构建脚本（编译）并核对更新后版本）→ 以构建产物重启（`node apps/cli/lib/bin.js web`）。网络查询失败（离线/慢）时跳过对应项、**不误停 web**；更新命令均带超时（pull 5min / install 10min / clean 5min / build 15min / up 5min / rebuild 5min），任何失败路径由 EXIT 兜底把 web 拉起，不会出现"停了起不来"。支持 `--force`（跳过版本检查强制全量更新，插件同样走更新+重编译）、`--no-restart`（只更新不重启）、`--boot`（启动前模式，见下）。更新前的 profile 配置/插件树**需自行备份**（原先由 dsh-undo-savepoint 自动快照，该插件已于 2026-09-25 卸载，见 8.8）。

**每次启动先自动更新**（2026-09-18 新增）：`dsh-web-start.sh` 在 exec 启动前调用 `dsh-update.sh --boot`——启动前模式**只检查/更新，绝不启停 web**；web 已在运行则直接跳过；检出有未提交改动时降级为「跳过源码更新、只更新插件」而不中止；更新失败仅打印告警，仍用当前版本继续启动。即「启动 dsh web」与「更新 dsh与插件」共用同一套版本比对与更新逻辑，不必先点更新再点启动。临时跳过本次检查：`DSH_START_SKIP_UPDATE=1 bash ~/.local/bin/dsh-web-start.sh`。

## 7. 维护与排障 <a id="maintain"></a>

### 7.1 常用维护 <a id="maintain-daily"></a>

```bash
cd /home/minjian/develop/deepseek-harness
pnpm run typecheck    # 类型检查
pnpm run lint         # oxlint
pnpm test             # vitest
bash /home/minjian/.local/bin/dsh-update.sh   # 一键更新（桌面「更新 dsh与插件」同款，Exec 直接指向本脚本）：源码 git pull + 依赖 + clean（清删包残留） + 构建 + 插件最新（含重编译） + 重启 web
DSH_START_SKIP_UPDATE=1 bash ~/.local/bin/dsh-web-start.sh            # 启动 dsh web，但跳过「启动前自动更新检查」
```

### 7.2 常见问题 <a id="faq"></a>

| 问题 | 处理 |
| --- | --- |
| 端口 3080 被占用？ | `dsh web --port 0`（系统自选，看打印的 URL）或换 `--port <n>`；停止用 `dsh-web-stop.sh`。 |
| 传 `--host 0.0.0.0` 报用法错误？ | CLI 有意禁止 `0.0.0.0`（安全围栏），`--host` 只能绑具体地址；要对外暴露走远程访问插件的受管绑定块（见 8.6）或反向代理。 |
| SSH 启动没自动开浏览器？ | 预期行为：检测到 `SSH_CONNECTION`/`SSH_TTY` 就只打印宿主机 URL，靠 SSH 端口转发访问。 |
| `dsh web` 报错找不到产物？ | 先 `pnpm run build` 准备产物（生产 runner 依赖构建产物）；启动一律走 `node apps/cli/lib/bin.js web`。 |
| 每次工具调用都报 `Cannot read properties of undefined (reading 'prepare')`，整个会话不可用？ | 根因：用 `pnpm dsh web`（tsx 源码模式）启动时，tsconfig paths 把部分核心包解析到 `src`、profile 加载器解析到 `lib`，同一进程加载两份 `@deepseek-ai/dsh-tools`，其模块级 `Symbol` 不相等，工具调度器查不到。处置：改用构建产物启动（`node apps/cli/lib/bin.js web`，启动脚本与更新脚本已固化此方式，2026-09-18 定位）；**已报错的会话留有悬空 `tool/call`，须新建会话**继续。 |
| 换模型后没生效？ | 改配置后**下一次请求**即生效，无需重启；若仍不行查 `~/.dsh/settings.yaml` 与 `.credentials.yaml` 引用是否一致。 |
| 本地模型（mjw Strata）每轮都像「重新读一遍上下文」，十几万 token 的会话要等一两分钟？ | DSH 每轮回复后都会发一次会话标题请求（`session/title-llm-request`，约 500 token、`maxTokens 64`），默认走**当前会话模型**。本地服务 `--parallel 1` 只有单 slot，该插入请求会把主会话的 KV 快照挤出会话缓存（超出 `--conversation-cache-mib` 就被丢弃），下一句主会话只能全量重填（实测 15 万 token ≈ 114 s，命中复用仅 0.3 s）。处置：关闭会话标题 LLM（标题退化为首条消息），或把 `@deepseek-ai/dsh-session-title-all-prompts-llm` 的 `provider`/`model` 覆盖到云端模型；服务端把 `--conversation-cache-mib` 调到不小于快照大小（约 13 MiB / 1000 token，15 万 token ≈ 2 GiB）。机制与日志判读见《[Strata部署使用说明](../../开发服务器/linux/Strata部署使用说明.md#cache-reuse)》。 |
| Web UI 模型下拉只剩 DeepSeek 官方、自定义 provider（本地 llamacpp / 硅基流动等）全消失？ | `llm-pi-ai.providers` **整段校验（全有或全无）**：段内任一路由不被服务即整段拒绝。典型触发：路由缺 `api`（模型不在 pi-ai 目录）、残留旧字段（`provider`、`maxRetries`/`maxRetryDelayMs`）、空 `baseURL`/`displayName`、空 `defaultInput`。修复后**重启 dsh web** 才重新装配（校验失败后 settings watcher 不自动恢复）。可本地快速验证：`python3 -c "import yaml,json;json.dump(yaml.safe_load(open('$HOME/.dsh/settings.yaml'))['llm-pi-ai']['providers'],open('/tmp/p.json','w'))"` 后在 `deepseek-harness/packages/llm/llm-pi-ai` 跑 `node --import tsx -e "import {resolveProfiles} from './src/config.ts'; import fs from 'node:fs'; resolveProfiles(JSON.parse(fs.readFileSync('/tmp/p.json','utf8'))); console.log('OK')"`。 |
| 报 `provider "xxx" model "…" needs an api; the installed catalog does not describe it`？ | 该 provider/模型不在 pi-ai 安装目录且路由未声明协议。给该 provider 段补 `api: openai-completions` + `baseURL`（2026-09-08 实测：`opencode` 免费翻译段缺这两字段，导致整个 `llm-pi-ai` 段失效、本地模型一并消失；补上并重启 dsh web 后恢复）。 |
| 发消息报 `No API key for provider: llamacpp`（或某自定义 provider）？ | pi-ai 的 OpenAI 兼容实现对无鉴权本地服务也要求凭据；给路由加 `apiKeyEnv` 指向占位 key（见 5.3）。 |
| 视觉模型附图被拒？ | 自定义 provider 手填模型默认纯文本，需按 5.2 加 `input: [text, image]` 或 `defaultInput`。 |
| 依赖安装慢 / 超时？ | pnpm 配 npmmirror 源；nvm 下 Node 用 `NVM_NODEJS_ORG_MIRROR=https://npmmirror.com/mirrors/node`。 |
| `dsh web` 报 `Cannot find package '@deepseek-ai/dsh-host-apiproxy'`？ | `@linxin666/dsh-remote-web-ui` **早期版本**（0.1.2/0.1.5 时代）缺该 host 包、启动即崩；当前 dsh 0.1.7-rc.2 + 插件 0.4.2 已无此问题（见 8.6）。装错版本时用 `pnpm dsh plugin --profile web remove @linxin666/dsh-remote-web-ui` 卸载。 |
| 想彻底停止后台 dsh web？ | `bash ~/.local/bin/dsh-web-stop.sh`，或 `ss -lptnH | awk '$4 ~ /:3080$/'` 找 PID 后 `kill`。 |

## 8. 插件扩展 <a id="plugins"></a>

「一切皆插件」，可通过 `dsh plugin --profile <name> add|remove <pkg>` 给 profile 装/卸插件（转发给 pnpm，并自动 reconcile `dsh.profile.bundles` 图层）。本机**当前装有**四个挂进 `web` profile 的 bundle 扩展：`dsh-free-vision`（见 8.1）、`dshmarket`（插件市场，见 8.3）、`dsh-context`（客户端上下文注入，曾卸载、2026-09-25 重装，见 8.5）、`@linxin666/dsh-remote-web-ui`（远程 Web UI，见 8.6）。曾装过已移除：`dsh-tui`（见 8.7）、`dsh-undo-savepoint`（2026-09-25 卸载，见 8.8）、`dsh-mnemon`（跨会话记忆，2026-10-14 卸载，见 8.9）。

### 8.1 免费视觉 dsh-free-vision（web profile bundle，当前装有） <a id="plugins-free-vision"></a>

在 web 会话内提供**识图工具 `image_understand`**：原接 mjw 上的本地多模态识图模型（`qwen3-vl-8b-instruct-abliterated-v2`），
图片不上云。**2026-12-08 起 mjw 换系统并改跑 Strata + Qwen4-35B-A3B（当前 `--vision off`，纯文本）**，工具暂不可用；
恢复时把 `~/.dsh/free-vision.json` 指向 mjw 的 Strata（以 `--vision on` 启动并加载视觉投影，端口 8085）或开发机 mjpc 的 llama.cpp 多模态服务（8080）。

| 项 | 值 |
| --- | --- |
| 安装 | `pnpm dsh plugin --profile web add dsh-free-vision`（2026-09-08 装） |
| 版本 | 1.0.8（`profile/package.json` 记 `^1.0.8`） |
| 配置 | `~/.dsh/free-vision.json`：服务地址、API token、模型名、工具参数（token 不落被跟踪文件） |
| 落位 | `~/.dsh/profiles/web`，登记于 `dsh.profile.bundles` 图层 |
| 生效时机 | bundle 图层在 profile **启动时**合成，装/卸需**重启 dsh web** 生效（区别于 5.1 模型/设置的「下一次请求即生效」） |

### 8.3 插件市场 dshmarket（web profile bundle，当前装有） <a id="plugins-dshmarket"></a>

dsh 内建的侧边栏「插件」面板只能**安装**插件（包名 / Git / tarball / 本地路径），没有市场目录；
`dshmarket` 补上这一环：在 Web UI **设置 → 插件市场** 浏览与搜索社区插件并一键安装，主题类插件装完即时切换、不必重启。
仓库：<https://github.com/dsh-market/dsh-market>（MIT）。选它的依据是热度与维护活跃度断层领先——
npm 月下载量约 45.9 万、GitHub 4086 星（同类第二名的月下载量不足其三分之一），且仍在按日提交。

| 项 | 值 |
| --- | --- |
| 安装 | `pnpm dsh plugin --profile web add dshmarket`（2026-09-18 装，走 npmmirror 源） |
| 版本 | 不记具体版本号（市场按日发版，现查：`npm view dshmarket version`）；兼容下限要求 `dsh web ≥ 0.1.0-rc.6` |
| 落位 | bundle 图层（`dsh.profile.bundles` 自动登记），patch 插入 `id: dsh-market` |
| 生效时机 | 装/卸需**重启 dsh web**；市场内装主题为一键即时生效 |
| 与更新脚本 | 已纳入 `dsh-update.sh` 的插件清单，与另两个插件同样比对版本、`up --latest` + `rebuild`（见 6 节） |

装回时的兼容性验证（2026-09-18，0.1.6-alpha.2）：`dsh --profile web --dump-config` 组合通过、启动预检
7 bundle / 304 link 无阻塞问题、`import dshmarket` 成功（导出 `apply, name`）。`pnpm peers check` 会报
`missing peer @deepseek-ai/cordis ^4.0.1`，属 profile「hoisted + 模块回退」机制下的 pnpm 层误报——运行时实际
解析到 `vendor/cordis@4.0.2`，不影响加载。

> **来龙去脉**：0.1.2 时代装过 `dshmarket`（^1.37.0）与 `dsh-context`，2026-09-08 升级 0.1.5 的 profile
> 重构未再保留，文档当时标注「装回兼容性未验证」。2026-09-18 以 1.47.0 装回，兼容性结论已如上更新。
>
> **取舍**：第三方社区插件（非 DeepSeek 官方），会联网访问 dshmarket.com；解包 3.1 MB、依赖 `undici` 与
> `js-yaml`，并注入设置页与主题；GitHub 上有数十个 open issue 在跟进。卸载：`pnpm dsh plugin --profile web remove dshmarket`。

### 8.4 曾装已移除：跨会话记忆 dsh-mnemon <a id="plugins-mnemon"></a>

**2026-10-14 卸载（用不上了）**：npm 包 `dsh-mnemon`（MIT，上游 <https://github.com/omdsh-dev/dsh-mnemon>），
2026-09-18 以 0.5.10 装入 `web` profile，卸载时版本 0.5.28。能力是给 DSH 装**跨会话长期记忆**：每回合把相关记忆
投影进上下文，会话结束自动沉淀，三层结构——运行时热记忆（`USER.md` / `MEMORY.md`）、可检索 Markdown 档案、
长期证据（记忆空间），三层共用侧栏「记忆系统」。选它的依据是热度与评价双第一（npm 月下载约 3.86 万、GitHub 383 星）。

卸载范围与留档：

- 卸载走 dshmarket 市场内的「卸载」（2026-10-14 13:55，exit 0）：自动剔除 `dsh.profile.bundles` 图层条目与
  `package.json` 依赖，并清理 patch 层的 mnemon 相关行（mnemon-bundle / mnemon / mnemon-source-runtime /
  mnemon-source-documents / mnemon-source-memory-spaces / mnemon-strategy-* 等）；
- 手工补清了卸载未覆盖的四处残留：`cordis.patch.yml` 的 mnemon 两段补丁、`pnpm-workspace.yaml` 的
  `minimumReleaseAgeExclude` 七条 mnemon 规则、`node_modules/.bin/dsh-mnemon-repair-session` 断链软链、
  `dsh-update.sh` 的 `PLUGINS` 清单项；
- 同时卸载了全局 CLI `@mnemon-dev/mnemon@0.2.9`（命令 `mnemon`，Mnemon Native 本地记忆组件，插件卸后无调用方），
  并删除其数据目录 `~/.mnemon/`（308K，本地 Markdown / JSON 记忆档案）；
- 改动前的 profile 配置（`cordis.patch.yml` / `pnpm-workspace.yaml` / `dsh-update.sh`）已打包留档在
  `~/backups/dsh-mnemon-uninstall-20261014/`。

装回方式：

```bash
cd /home/minjian/develop/deepseek-harness
pnpm dsh plugin --profile web add dsh-mnemon
```

装回后需按 8.9 节手工补回 `pnpm-workspace.yaml` 的 `minimumReleaseAgeExclude` 规则，并重建补丁层配置。

### 8.9 装回 dsh-mnemon 的配套手工项 <a id="plugins-mnemon-reinstall"></a>

dsh-mnemon 的自动卸载/安装**不会**维护下面两项，装回后须手工补，否则会撞上已知坑：

| 项 | 坑 | 手工补法 |
| --- | --- | --- |
| `pnpm-workspace.yaml` 的 `minimumReleaseAgeExclude` | 子包常是刚发布的新版本，被 pnpm 的 `minimumReleaseAge`（默认 1440 分钟）挡在门外；而 pnpm **只认每个包名的第一条规则**，一个包名写多条会被静默忽略（[pnpm#732](https://github.com/pnpm/pnpm/issues/732)），须合并成一条 | 见下方代码块，一个包名一条，版本用 `\|\|` 串联 |
| `cordis.patch.yml` 的补丁段 | 不补则默认装载 8 个云端记忆 Provider（openviking / honcho / mem0 / hindsight / holographic / retaindb / byterover / supermemory），会话内容会出本机；且远程访问默认可写 | 见下方代码块 |

```yaml
# ~/.dsh/profiles/web/pnpm-workspace.yaml —— minimumReleaseAgeExclude 追加（一个包名一条）
  - dsh-mnemon-source-runtime@0.5.9 || 0.5.11 || 0.5.13 || 0.5.14
  - dsh-mnemon-strategy-default-three-tier@0.5.6 || 0.5.8
  - dsh-mnemon@0.5.15 || 0.5.16 || 0.5.20 || 0.5.25 || 0.5.26 || 0.5.28
  - dsh-mnemon-source-memory-spaces@0.5.10 || 0.5.13 || 0.5.17
  - dsh-mnemon-provider-mnemon-native@0.5.7 || 0.5.9
  - dsh-mnemon-source-documents@0.5.8 || 0.5.10
```

```yaml
# ~/.dsh/profiles/web/cordis.patch.yml —— 记忆空间 Provider 收窄为仅本地（会话内容不出本机）
- id: mnemon-source-memory-spaces
  config:
    providers:
      - use: dsh-mnemon-provider-mnemon-native
        instanceId: mnemon-native
```

配套组件：本地长期记忆（Mnemon Native）需要全局 CLI `npm install -g @mnemon-dev/mnemon`（装在 nvm 当前 Node 版本
目录下，切换 Node 版本后会找不到，届时用环境变量 `MNEMON_CLI_PATH` 或用户设置里的 `mnemon.cliPath` 指定绝对路径，
**不要**为此整体替换插件的 profile patch）；数据落在 `~/.mnemon/{runtime,documents}`。

### 8.5 客户端上下文注入 dsh-context（web profile bundle，**曾卸载、2026-09-25 重装**） <a id="plugins-removed"></a>

0.1.2 时代装的客户端上下文注入 bundle（当时 ^0.38.1），随 **2026-09-08 升级 0.1.5 的 profile 重构未再保留**；
**2026-09-25 以 0.56.1 重装并挂回 `web` profile**，现为当前装有：

| 项 | 值 |
| --- | --- |
| 安装 | `node apps/cli/lib/bin.js plugin --profile web add dsh-context`（2026-09-25 重装，走 npmmirror 源） |
| 版本 | 0.56.1（`profile/package.json` 记 `^0.56.1`） |
| 落位 | bundle 图层，登记于 `dsh.profile.bundles` |
| 生效时机 | 与其他 bundle 同：装/卸需**重启 dsh web** |

> 小节号 8.5 与锚点 `plugins-removed` 沿用历史标题（原「曾装已移除：dsh-context」），便于既有链接继续命中本节。

### 8.6 远程 Web UI dsh-remote-web-ui（web profile bundle，**曾卸载、2026-09-25 重装并跑通**） <a id="plugins-remote-web-ui"></a>

`@linxin666/dsh-remote-web-ui`（第三方 bundle，`dsh.client.platform = web`）用于远程访问 Web UI：
在设置/侧栏底部「远程访问」面板出二维码配对手机或另一台电脑（共用同一份官方界面），并带局域网绑定开关与 Cloudflare 隧道。

**2026-09-25 重装并启用**（当前装有 0.4.2，运行在 dsh 0.1.7-rc.2 上）：

| 项 | 值 |
| --- | --- |
| 安装 | `node apps/cli/lib/bin.js plugin --profile web add @linxin666/dsh-remote-web-ui`（0.4.2） |
| 启用配置 | `~/.dsh/profiles/web/cordis.patch.yml`：`remote-web-ui` 行 `lanBind: true` + `autoTunnel: true`，并附插件写入的受管 `webserver` 绑定块（`host: 0.0.0.0`、`port: 3080`） |
| 局域网地址 | `http://192.168.0.124:3080`（ufw 只放行 `192.168.0.0/24` 的 `3080/tcp`） |
| 公网地址 | 快速隧道 + dsh-market relay，固定域名 `https://<id>.dsh-market.com`（重启不变，手机书签与配对跨重启有效） |
| 生效时机 | 绑定块与插件配置需**重启 dsh web**；二维码在「远程访问」面板刷新 |

**历史故障（已过时，仅存档）**：0.1.2/0.1.5 时代它的 `lib/index.js` 依赖 `@deepseek-ai/dsh-host-apiproxy`（当时 dsh 不提供该包），
导致 `dsh web` 启动即崩（`plugin tree failed to load` → `ERR_MODULE_NOT_FOUND`），当时用 `dsh plugin remove` 卸载。
该根因在当前版本组合下已不存在；只有装了与当前 dsh 不匹配的旧版本才会复现（见 7.2 同名排障条目）。

**本机实测的三个坑**：

- **面板出不来二维码、`/api/pair/status` 报 `phase: lan-required`**：webserver 仍只绑 `127.0.0.1`（插件在局域网绑定开关从未打开时不写绑定块）。在插件设置卡片打开「局域网访问」（写入绑定块，**下次启动 dsh web 生效**）或启用隧道（`autoTunnel`），二维码才铸得出来。
- **设置卡片的「防火墙」永远显示未生效**：插件的防火墙集成在 Linux 上直接调 `ufw`（不带 sudo），而本机 ufw 0.36.2 对非 root 连 `ufw status` 都拒绝。已用 `~/.local/bin/ufw` 转发脚本解决（转发给 `sudo -n /usr/sbin/ufw`，并把 `allow <port>/tcp` 翻译成限定 `192.168.0.0/24` 的规则；删掉该脚本即回退）。
- **隧道起不来报「could not obtain the cloudflared binary」**：`cloudflared` 二进制由依赖包 postinstall 下载（本机曾被 pnpm 的构建脚本拦截）。该失败是**终态、不重试**——先预置 `~/.dsh/profiles/web/node_modules/cloudflared/bin/cloudflared`（可用 ghfast.top 镜像从 GitHub releases 取 `cloudflared-linux-amd64`）再重启 dsh web。

### 8.7 终端客户端 dsh-tui（全局 CLI，**已卸载**） <a id="plugins-tui"></a>

> **结论：与 dsh 不兼容（0.1.2 时代实测，0.1.5 未复测），已全局卸载，暂不使用。**

DSH 的**终端客户端**（TUI over the DSH client contract `ctx.remote`），可连上正在运行的 harness 操作会话。
它**不是** `dsh.bundle` 插件，而是一个**独立 CLI**（bin `dsh-tui`），因此按**全局安装**、不挂 profile。

**为何用不了（根因，基于当时 v0.1.2-alpha.1）**：`dsh web` 把 `/api/*` 全部 RPC 压到 `client-connection` 的 `rpc-host`，
每个请求需过 `browserAuth.isAuthenticated()`——**只认绑定 authority 的签名 cookie**（`packages/client/connection/src/browser-auth.ts`，
不支持 header/query 替代）；且 `client-connection` 配置仅有 `trustedHosts` + `cookieMaxAgeDays`，**没有关闭鉴权的开关**。
dsh-tui 的 `DshClient`（`lib/client.js`）只 POST `/api/<method>` 且**不带任何 cookie/token**，故 `session.create` 报 `HTTP 401`。
即：dsh-tui 按「/api 可匿名」设计（README 只让你跑 `dsh web`），与当前 dsh 的 cookie 门禁互不兼容；`dsh-tui@0.2.19`（npm 最新）仅读 `DSH_URL`，无鉴权选项。

**处置**：已执行 `pnpm remove -g dsh-tui` 全局卸载。若未来 dsh-tui 增加鉴权（或 dsh 为程序化客户端提供 token），再按需装回。

**安装命令（备查）**：

```bash
pnpm setup        # 一次性：把 $PNPM_HOME/bin 写进 ~/.bashrc，新开终端生效
pnpm add -g dsh-tui
dsh-tui --version # 0.2.19
```

### 8.8 曾装已移除：dsh-undo-savepoint <a id="plugins-undo-savepoint"></a>

**2026-09-25 卸载（用不上了）**：npm 包 `dsh-undo-savepoint`（MIT，零依赖，上游 <https://github.com/lire1131/dsh-undo-savepoint>），
2026-09-09 装入 `web` profile，卸载时版本 0.4.9。能力是「配置变更自动快照 + 一键回滚」——Web UI 快照面板与会话内
`undo_list` / `undo_diff` / `undo_restore` / `undo_snapshot` 等工具，并随包附带离线救援工具（`tools/`，DSH 起不来时也能回滚）。

卸载范围与留档：

- 卸载用官方命令 `node apps/cli/lib/bin.js plugin --profile web remove dsh-undo-savepoint`（自动剔除 bundle 图层与依赖）；
- 同时清理了快照库 `~/.dsh/undo-snapshots/`（manual / auto / blobs）与桌面快捷方式 `dsh-undo-savepoint.desktop`；
- 卸载前的插件包与快照库已打包留档在 `~/backups/dsh-undo-savepoint-uninstall-20260925/`（含还原步骤说明）。

装回方式：

```bash
cd /home/minjian/develop/deepseek-harness
node apps/cli/lib/bin.js plugin --profile web add dsh-undo-savepoint@0.4.9
```

> 卸载后 profile 的配置/插件树改动**不再自动留快照**；改 `~/.dsh/profiles/web/{package.json,cordis.patch.yml,pnpm-workspace.yaml}`
> 前请先手工备份，出错的回退手段是备份还原 + `dsh plugin remove`（见第 6 节更新流程说明）。

## 9. mjw（Windows）安装 <a id="mjw-install"></a>

> 2026-09-10 已在 mjw（Windows 11）完成 DSH 安装（commit `b2e3b2a0`，与本文档 mjpc 环境一致），
> **部署实录已独立成文**：《[deepseek_harnessWindows部署使用说明](../../开发服务器/windows/deepseek_harnessWindows部署使用说明.md)》
> ——含 pnpm 证书坑修复、install/build、桌面启停入口、web 仅绑 127.0.0.1（官方禁止 `--host 0.0.0.0`）、计划任务长命令执行法及 Windows 排障。mjw 侧通用能力（插件 bundle 等）仍以本文档第 8 节为准。
>
> **注意（2026-12-08）**：mjw 已由 Windows 11 更换为 Ubuntu 26.04 LTS 桌面版，上文 Windows 安装与实录转为存档；mjw 现在按本文档的 Linux 口径安装即可（SSH 登录，mjpc 公钥已免密）。

---

> 本文档基于 deepseek-harness `dsh-0.1.7-rc.2`（commit `477b4f4205`，Node 24 / pnpm 11.7.0 源码运行）编写。
> 项目：[github.com/deepseek-ai/deepseek-harness](https://github.com/deepseek-ai/deepseek-harness) · 文档：[deepseek-harness.github.io](https://deepseek-harness.github.io/deepseek-harness/)

# Strata 部署使用说明

> mjw 本地推理服务：Strata 0.2.29 + Qwen4-35B-A3B（UD-IQ4_XS，8G 显存 + 30G 内存）

[文档首页](../../../文档首页.md) › [资料](../../) › [开发服务器](../linux/开发服务器部署使用说明总览.md) › linux › Strata 部署使用说明

## 1. 定位与适用范围 <a id="intro"></a>

本文记录 **mjw（Ubuntu 26.04 LTS 桌面版，RTX 3070 Laptop 8GB / 30GB 内存）** 上用 Strata 跑 Qwen4-35B-A3B 的部署、调优与实测数据，供本机复用与同档硬件（8GB 显存笔记本）参考。

参考来源：[wiseaser/qwen4-35b-on-8gb-vram-80toks](https://github.com/wiseaser/qwen4-35b-on-8gb-vram-80toks)（RTX 3060 8G + 32G 内存，引擎 0.1.74，日常 ~70 tok/s、峰值 87.1、预填 1483）；本文按 Strata 0.2.28 复现并调优，2026-12-08 升级到 0.2.29（Control 0.1.77）+ 引擎 0.1.77 后复测正常。

边界：

- 本文只覆盖「单卡 8GB + 30GB 内存、跑 35B-A3B MoE」这一档；更大模型/多卡见 Strata 官方 `docs/MULTI_GPU.md`。
- 2026-12-08 起 mjw 的本地模型统一由本服务承载；原 LM Studio（`qwen3-vl-8b` 识图、`hy-mt2` 翻译）随系统更换停用，相关工具改指本服务（视觉需 `--vision on`）或开发机 mjpc 的 llama.cpp（8080）。
- 服务默认**仅内网**（ufw 放行 `192.168.0.0/24` 的 8085/tcp），不对外网暴露。
- 模型与引擎体积大（模型 32GB + 派生 23GB + 引擎 1.2GB），磁盘预留 ≥ 80GB。

## 2. 版本矩阵 <a id="versions"></a>

| 组件 | 版本 | 说明 |
| --- | --- | --- |
| 系统 | Ubuntu 26.04 LTS（resolute），内核 7.0.0-48 | GNOME 桌面 |
| 显卡驱动 | NVIDIA 620.73.04（CUDA UMD 13.5） | CUDA 13 引擎要求驱动 ≥ 580.65 |
| CUDA 工具包 | 13.1（`/usr/local/cuda-13.1`） | 仅装编译子集：`cuda-nvcc` / `cuda-cudart-dev` / `cuda-libraries-dev` / `cuda-cccl`；引擎运行时不依赖它（包内自带 `libcudart.so.13` 等） |
| Strata 终端 | 0.2.29（Control 0.1.77） | 自带 Python 3.12.15，装于 `~/.local/share/strata/components/control/` |
| 推理引擎 | `q4_lite` 0.1.77（cuda13 变体） | 1.2GB，装在 `~/.local/share/strata/components/shapes/q4_lite/engine/0.1.77-linux-x86_64-cuda-cuda13/`（旧版 0.1.76 保留供回滚，615MB） |
| 模型 | **Qwen4-35B-A3B UD-IQ4_XS**（Unsloth，35B-A3B MoE，40 层 + PLE 查表） | 两片共 32GB；MTP 草稿层 Q8_0（2.0GB）+ 视觉投影 BF16（0.9GB） |

## 3. 安装步骤 <a id="install"></a>

```mermaid
flowchart TD
    A["安装 Strata 终端（install.sh）"] --> B["取 q4_lite cuda13 引擎包（1.2GB）"]
    B --> C["模型按钉住 revision 下载两片 GGUF（32GB）"]
    C --> D["放到 Strata-data/models/qwen4-35b-a3b"]
    D --> E["strata launch --plan 确认 Nothing to download"]
    E --> F["strata launch 启动（首次生成约 23GB 派生文件）"]
    F --> G["engine calibrate --measure / --apply-result 调优"]
    G --> H["systemd 自启 + 局域网访问"]
```

### 3.1 终端版安装（国内网络） <a id="install-terminal"></a>

直连 `github.com` 的 Release 下载在国内极慢（实测 23 KB/s），安装脚本支持用 `STRATA_FEED` 换镜像：

```bash
cd /tmp
curl -fsSL --connect-timeout 15 --max-time 120 \
  https://github.com/Niko1221/Strata/releases/latest/download/install.sh -o strata-install.sh
STRATA_FEED=https://gh-proxy.com/https://github.com/Niko1221/Strata/releases/latest/download \
  sh strata-install.sh
```

- `gh-proxy.com` 实测 ~8.5 MB/s；`ghfast.top` 对该仓库返回 403，备用 `ghproxy.net` 连接超时。
- 若安装脚本卡在 `Downloading…`，可手工装：从 feed 的 `install-manifest.txt` 取 `strata-control-<ver>-linux-x86_64.tar.gz` 的 SHA256，用 aria2/迅雷下好后解压到 `~/.local/share/strata/terminal/<ver>/`，再 `ln -sf` 到 `~/.local/bin/strata`。

### 3.2 引擎包 <a id="install-engine"></a>

`strata launch` 会从 feed 里**绝对 URL**（github.com）拉引擎，慢到 1 小时；正确做法是预置：

```bash
# feed 里 shape=q4_lite、variant=cuda13 的包，当前 0.1.77 约 1.2GB，SHA 见 strata-feed.json
aria2c -x16 -s16 -k 4M -o engine.tar.gz \
  'https://gh-proxy.com/https://github.com/Niko1221/Strata/releases/download/v0.2.29/strata-q4-lite-0.1.77-linux-x86_64-cuda-cuda13.tar.gz'
sha256sum engine.tar.gz   # 与 feed 中该包的 sha256 比对（版本换代后 SHA 会变，勿沿用旧值）
mkdir -p ~/.local/share/strata/components/shapes/q4_lite/engine/0.1.77-linux-x86_64-cuda-cuda13
tar -xzf engine.tar.gz -C ~/.local/share/strata/components/shapes/q4_lite/engine/0.1.77-linux-x86_64-cuda-cuda13
```

> 现在更省事的做法是直接 `strata update`（走已配置的 feed 镜像，自带下载、签名校验、测试启动与回滚保留）：实测 Control 0.1.76 → 0.1.77 全程约 1 分钟。手工装只在网络受限时用。

也可把已校验的完整包顶到 `~/.local/share/strata/components/.updates/partial/f65d423d202d4ead.part`，让 Strata 自己校验并安装（会做 SHA 校验后再解压）。

### 3.3 模型下载 <a id="install-model"></a>

**关键坑：Strata 对 Unsloth GGUF 按 HuggingFace revision 钉死 SHA**（Qwen4-35B-A3B 为 revision `849378c8db0d4537b7c6731738147378729d8920`）。用「最新」文件会被判不合规：

| 文件 | Strata 期望 SHA256 |
| --- | --- |
| `UD-IQ4_XS/…-00001-of-00002.gguf` | `513d029c8c267ee07c9d6742dd9958629bb73d4046604524ce3a6734b813120c` |
| `UD-IQ4_XS/…-00002-of-00002.gguf` | `419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4` |

下载与落位（hf-mirror + aria2 多线程，实测单连接 6.6 MB/s、16 线程 ~100 MB/s）：

```bash
REV=849378c8db0d4537b7c6731738147378729d8920
DEST=~/.local/share/strata/Strata-data/models/qwen4-35b-a3b
mkdir -p "$DEST" && cd "$DEST"
for f in UD-IQ4_XS/Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf \
         UD-IQ4_XS/Qwen4-35B-A3B-UD-IQ4_XS-00002-of-00002.gguf; do
  aria2c -x16 -s16 -k 8M --file-allocation=none \
    "https://hf-mirror.com/unsloth/Qwen4-35B-A3B-GGUF/resolve/$REV/$f"
done
# 草稿层与视觉投影（可选但建议：MTP 提速、视觉能力）
aria2c -x16 -s16 "https://hf-mirror.com/unsloth/Qwen4-35B-A3B-GGUF/resolve/main/MTP/mtp-Qwen4-35B-A3B-Q8_0.gguf"
aria2c -x16 -s16 "https://hf-mirror.com/unsloth/Qwen4-35B-A3B-GGUF/resolve/main/mmproj-BF16.gguf"
```

> 本机实践：33GB 用迅雷静默下载落在 `D:\tools\AI`（见 cws《ComfyUI部署使用说明》「迅雷下载」节）经内网 `scp` 到 mjw 约 5 分钟；但迅雷对 hf-mirror 的分片偶发 SHA 不符，**最终以 aria2 直连 hf-mirror 最稳**。

### 3.4 目录与体积 <a id="install-layout"></a>

```
~/.local/share/strata/
├── components/
│   ├── control/0.1.77/                       # 终端/Control 本体（自带 Python），355MB
│   └── shapes/q4_lite/engine/
│       ├── 0.1.77-linux-x86_64-cuda-cuda13/  # 当前引擎，1.2GB
│       └── strata-q4-lite-0.1.76-…/          # 旧引擎，615MB（升级保留，可回滚）
├── terminal/0.1.76/                          # 旧版终端残留，升级后不再使用
└── Strata-data/
    ├── models/qwen4-35b-a3b/                 # 模型 32GB + 派生（trunk40 / expert-profile / pack）
    └── packs/qwen4-35b-a3b-ud-iq4_xs/        # 打包好的 dense 张量
```

> 0.2.29 起终端本体改称 **Control** 并落在 `components/control/<ver>/`；`terminal/<ver>/` 仅保留旧版，
> `~/.local/bin/strata` 启动器优先用 Control。升级后旧引擎目录会保留供 `strata components rollback` 回滚。

首次启动会额外生成约 **23GB** 派生文件，磁盘峰值需 ≥ 80GB 空闲。

## 4. 启动与预设 <a id="launch"></a>

```bash
export PATH=$HOME/.local/bin:$PATH

# 只读预演：确认模型/引擎都在位、下载量 0
strata launch --family qwen4-35b-a3b --model ud-iq4_xs --context 128k --vision off --plan

# 本机专用
strata launch --family qwen4-35b-a3b --model ud-iq4_xs --context 128k --vision off --yes --no-tui

# 局域网（本文所用，保存为预设 mjw-lan，自动生成 API Key）
strata launch --family qwen4-35b-a3b --model ud-iq4_xs --context 128k --vision off \
  --access lan --port 8085 --save-preset mjw-lan --yes --no-tui

strata launch --status                     # 当前在跑什么
strata launch --show-key --preset mjw-lan  # 打印 Key
strata launch --stop --preset mjw-lan      # 停止
```

模型标签与家族：`--family qwen4-35b-a3b`（该家族尺寸含 `UD-IQ4_XS`、`UD-Q4_K_XL`、`Q2_0`、`IQ3_XXS` 等）；`--family qwen` 是另一个更大的模型（Qwen3.8-Flash-Next，94GB 级），两者 **UD-IQ4_XS 同名但不能混放**。

### 4.1 上下文档位（128K / 256K / 512K 实测） <a id="tiers"></a>

模型标注原生上下文 1M；Strata 0.2.28 起启动时提示「512K 超过模型训练上限 256K，需要 rope scaling（实验性）」，本机以 128K / 256K 为稳跑区间，实际档位由 `--context` 与 KV 放置方式决定。本机两种档位的实测（同一台 mjw、同一组用例、256 token 生成）：

| 档位 | `max_model_len` | 解码（短问答 / 代码） | 预填 | 专家缓存槽位 | 内存占用 | 显存 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| **128K（日常默认）** | 131,072 | **119.4 / 98.2 tok/s** | 2248 tok/s（6.2K 提示词） | 1626 | 23–24 / 30 GB | 7.3 / 8.2 GiB |
| **256K（长文档）** | 262,144 | 87.6 / 85.0 tok/s | **2434 tok/s**（11.4K 提示词） | 1506 | **25 / 30 GB**（可用 5 GB） | 7.3 / 8.2 GiB |
| **512K（长任务，本机上限）** | 524,288 | 71.4 tok/s（451K 上下文时） | 1260 tok/s 冷读 45 万 token；1251–1751 tok/s 含复用 | — | 27.4 / 30.7 GB（可用 **3.9 GB**） | 7.3 / 8.2 GiB |

结论：**256K 能稳跑但解码慢 15–27%**（KV 常驻内存挤占专家缓存槽位，路由多走 PCIe / 内存），预填反而略快。日常对话 / 代码用 256K，需要一次喂 >10 万 token 文档时切 512K。512K / 800K 需改为 `--kv k8v4 --set kv-resident=20480`（KV 4bit V + 锁内存）；512K 的会话缓存保持默认 2304 MiB 即可（实测余量足够）。

> **2026-12-08 升级复测（0.2.29 / 引擎 0.1.77）**：256K 档解码升至 **101.3 / 109.6 tok/s**（短问答 / 代码，各 3 次，`temperature 0`、256 token），比升级前的 87.6 / 85.0 高 16% / 29%；预填持平（44K 提示词 1863.8 tok/s，升级前 1861.4），内存 23 / 30 GB（比升级前少用约 2 GB）。提升应来自引擎升级 + MTP 草稿层按 Qwen 新版重建，投机解码接受率变高（实测 136/192 = 71%、163/179 = 91%）。128K 档本次未重测，上面的档位取舍结论仍按升级前数据。

### 4.2 512K 上限实测（纯命令行） <a id="max-context"></a>

mjw 只跑这一个模型、且**关掉桌面**（`sudo systemctl set-default multi-user.target` + `systemctl stop gdm`，恢复图形界面用 `graphical.target`）时，0.2.29 / 引擎 0.1.77 实测可把上下文填到 **45 万 token 并正常回答**（2026-12-08 复测，`--context 512k --kv k8v4 --set kv-resident=20480 --set conversation-cache-mib=2304`）：

| 场景 | 实际 token | 预填 | 解码 | 可用内存 | swap |
| --- | ---: | ---: | ---: | ---: | ---: |
| 冷读（唯一系统提示，`cache_n=0`） | 451,636 | 358 s（1260 tok/s） | — | 3.95 GB | 1.8 GB |
| 满上下文问答（同上再生成） | 451,642 | 359 s（1257 tok/s） | **71.4 tok/s** | 3.93 GB | 1.8 GB |
| 分级加压（15/30/45 万字符，含前缀复用） | 87K / 92K / 97K 增量 | 1751 / 1440 / 1251 tok/s | — | 3.3 GB | 1.7 GB |

前提与做法：

- `--kv k8v4`（4bit V）+ `--set kv-resident=20480`（KV 锁内存）；
- 会话缓存保持默认 `--conversation-cache-mib=2304`：升级后 256K 档内存占用从 25 GB 降到 23 GB，512K 不再需要砍到 512 MiB；
- 切换前先清 swap（`sudo swapoff -a && sudo swapon -a`）：加载后引擎会自己换出一部分专家页，带旧 swap 进来会拖慢预填；
- 45 万 token 时内存几乎不涨（KV 按常驻窗口分配），瓶颈是**可用内存**而不是显存；
- 代价：解码 71.4 tok/s 约为 256K 档（101–110）的 65–70%，适合"读长文 / 整库审查"这类批量任务，不适合逐句交互。

800K / 1M 档位（k8v4 需 6.2 / 7.8 GiB）在本机仍不可行：即便纯 headless 也只剩 3–4 GB，会触发换页甚至 OOM。

切换用仓库脚本（读 `deploy/.env` 的 `MJW_IP` / `MJW_SSH_USER`，SSH 免密）：

```bash
python3 scripts/tools/strata/切换上下文.py 256k   # 切 256K（日常交互，预设 mjw-lan）
python3 scripts/tools/strata/切换上下文.py 512k   # 切 512K（长任务，预设 mjw-512k）
python3 scripts/tools/strata/切换上下文.py 128k   # 更省内存的一档
```

脚本完成四步：下发 `strata launch --context <档位> --save-preset <预设> --restart` → 读取 API Key → 用 `/v1/models` 回读 `max_model_len` 确认生效 → **收尾内存**（`vm.swappiness=10` 并持久化；可用内存 > 换出量 + 2 GiB 时清一次 swap）。512k 档默认写入独立预设 `mjw-512k`，不会覆盖 256K 的 `mjw-lan`。

> 为什么要收尾 swap：256K 档位曾把内存顶满，部分专家页被换到 SSD；切回 128K 后这些页仍留在 swap 里，一旦被访问就从 SSD 换回内存，是解码掉速的隐形来源。实测清理后 `swap used 0B`、`swappiness=10`，服务上下文与专家槽位（131072 / 1626）不受影响。

## 5. 调优 <a id="tune"></a>

`strata launch --tune quick` 在「模型已装好」时会直接启动、不做测量；真正调优走 `engine calibrate`：

```bash
strata launch --stop
strata engine calibrate --profile launch-ud-iq4_xs-128k --plan          # 只读预演
strata engine calibrate --profile launch-ud-iq4_xs-128k --measure --exclusive --out ~/tune-report.json
strata engine calibrate --profile launch-ud-iq4_xs-128k --review-result ~/tune-report.json
strata engine calibrate --profile launch-ud-iq4_xs-128k --apply-result ~/tune-report.json --exclusive
```

- 测量约 15–30 分钟，需独占 GPU（会提示「机器可能卡顿 1–3 分钟」，属专家装入内存）。
- `--profile` 取「`launch-` + 预设名」：本机日常预设是 `mjw-lan`，对应 `--profile launch-mjw-lan`（早期 128K 档留下的 `ud-iq4_xs-128k` 则对应 `launch-ud-iq4_xs-128k`）；写错名字会报 `profile '…' is not saved`。
- 应用前会做冒烟测试；回滚证据写在 `~/.local/state/strata/launch/.strata-calibration-backups/`。
- 调优结果只对**同一模型 + 同一上下文**生效，换上下文会丢弃。

### 5.0 实测：当前参数已是最优（2026-12-08 复测） <a id="calibrate-result"></a>

升级到 0.2.29 / 引擎 0.1.77 后对 `launch-mjw-lan`（256K）重跑一遍完整测量，五组扫描结果：

| 维度 | 最佳候选 | 结果（tok/s） |
| --- | --- | ---: |
| CPU worker 数 | 7 workers | 97.4 |
| 专家分层策略 | **引擎默认** | **100.3** |
| 换出阈值（pcie） | 0.2 | 97.1 |
| 投机解码 min-p | 0.7 | 97.6（噪声内） |
| 专家换出频率适配 | default | 100.3 |

评审返回 `settings: {}`（无可改进项），`--apply-result` 只会把已生效的 `--spec-min-p 0.5` 显式写进配置。结论：**保持默认专家分层即可，不必再调**；下次想再验证只需重复 `--measure` → `--review-result`。

### 5.0.1 512K 档定向测试：三项参数均无收益 <a id="calibrate-512k"></a>

`engine calibrate` 扫的是解码相关参数（worker 数、专家分层、换出阈值、min-p），对 512K 的真正瓶颈（内存余量与预填吞吐）不敏感，故改用定向 A/B：每组重启到 `mjw-512k`，冷读 15 万 token（唯一系统提示强制 `cache_n=0`）后再同上下文解码。

| 项 | 候选值 | 预填（15 万 token） | 解码 | 内存最低点 |
| --- | --- | ---: | ---: | ---: |
| `kv-resident` | 20480（现状） | 1668.8 tok/s | 69.4 | 3920 MiB |
| | 16384 | 1666.0 tok/s | 75.0 | 3827 MiB |
| `conversation-cache-mib` | 2304（现状） | 1665.3 tok/s | 91.7（3 次均值） | 3807 MiB |
| | 4608 | 1667.4 tok/s | 92.3（3 次均值） | **3437 MiB** |
| `prefill`（45 万 token） | 4096（现状） | 1260.6 tok/s | 71.4 | 3930 MiB |
| | 8192 | 1258.5 tok/s | 66.6 | 3864 MiB |

结论与取舍：

- **`kv-resident` 保持 20480**：16384 预填无差别，但 KV 显存窗口变小后更多块要走内存读，长上下文纯亏。
- **`conversation-cache-mib` 保持 2304**：4608 不预分配、也不挤占页缓存（`Cached` 与专家命中率两次完全一致），但实打实少 370 MiB 余量，且 46 万 token 快照约 5.9 GiB，4608 仍装不下——花钱买不到能力。
- **`prefill` 保持 4096**：8192 差异 0.2%，预填受限于专家流式带宽（SSD/PCIe），与块大小无关。
- 45 万 token 满载时可用内存稳定在 3.8–3.9 GiB，守卫下限 2560 MiB，无渐进增长。

另记一条测试方法上的坑：`strata launch --restart` 是**先停旧引擎再起新引擎**，旧引擎在关闭期间仍会应答 `/v1/models`（报上一档的 `max_model_len`）。若据此判断"已就绪"就往里发大会话请求，会打到正在关闭的旧引擎上、预填到一半被掐断（日志 `prompt ... (cancelled)`）。正确判据是等 `/v1/models` 报**目标档位的长度**（512K 为 524288、256K 为 262144）且 engine pid 稳定若干秒后再发请求。

### 5.1 前缀复用与会话缓存（避免「每轮重填」） <a id="cache-reuse"></a>

引擎按**前缀**复用 KV：只有新 prompt 与当前 slot 缓存的 token 逐位一致到某处，才复用到该位置。mjw 256K 档实测：

| 场景 | 引擎日志 | 耗时 |
| --- | --- | --- |
| 追加式对话（只在末尾加消息） | `prompt 159144 tokens = 159095 reused + 49 read` | **0.3 s** |
| 前缀被改动（系统提示改字、历史被重写） | `prompt ... = 0 reused + N read` | 15 万 token ≈ **114 s**（1367 tok/s） |

关键限制（`--parallel 1`，单 slot）：

- 任何**插入请求**（另一个会话、客户端每轮自动发的标题 / 摘要 / 翻译）都要占用 slot；引擎会尝试把当前会话的 KV 快照 **parked**（停放）进会话缓存，等原会话回来再恢复。
- 停放预算 = `--conversation-cache-mib`（默认 2304 MiB）。快照放不下就**直接丢弃**，日志为
  `conversation cache: skip parking (snapshot 2000 MiB exceeds available budget)`，下一句就是全量重填。
- 快照大小经验值 ≈ **13 MiB / 1000 token**：10 万 token ≈ 1.3 GiB，15 万 token ≈ 2 GiB；因此 512 MiB 只够 4 万 token 以内的会话。按此换算，2304 MiB 约可停放 **15–17 万 token** 的会话，4608 MiB 约 **30–35 万 token**；46 万 token 需约 **5.9 GiB**，加到 4608 仍装不下（实测见 [5.0.1](#calibrate-512k)）。
- 「预算」只是上限、**不预分配**：2304 与 4608 两组的页缓存峰值和专家命中率完全一致，加大预算不拖慢解码，只是把可用内存余量从 3807 MiB 压到 3437 MiB。
- 只有**被别的请求打断**时才需要停放；同一会话连续追加不需要任何快照，因此「到什么长度就必须重填」只在插入请求存在时成立。
- `--save-preset` 会保留上一次的启动参数：从 512K 实验切回 256K 时若不带 `--set conversation-cache-mib=2304`，预设仍留 512 MiB，表现就是「每轮都重填」。

对策：

1. 会话缓存预算 ≥ 最大会话快照（本项目 256K 档统一设 2304 MiB，切换脚本已显式回写）；
2. 客户端的自动辅助请求（会话标题、翻译、摘要）尽量走云端模型，不要打到同一端点——DSH 的 `session/title-llm-request` 默认就走当前会话模型，每轮一次；
3. 判断命中：引擎日志看 `reused` 数；出现 `skip parking` 即预算不足，出现 `0 reused` 即前缀被改动或快照已被丢弃。

## 6. 实测数据 <a id="bench"></a>

测试条件：mjw（RTX 3070 Laptop 8GB / 30GB 内存），`--context 128k --vision off --kv int8`，256 token 生成、greedy；以服务端 `decode_tok_s` 为准（`/metrics` 与引擎日志同源）。

| 场景 | 调优前 | 调优后 |
| --- | ---: | ---: |
| 短问答（解释 MoE） | 90.4 tok/s | **119.4 tok/s** |
| 代码生成（Python 函数） | 91.7 tok/s | **98.2 tok/s** |
| 重复性计数文本 | 119.4 tok/s | **95.2 tok/s** |
| 预填（6192 token 提示词） | 2248 tok/s（2.75s） | 2248 tok/s |
| MTP 草稿接受率 | 75–92% | 82–94% |
| 专家缓存命中率 | 63–77% | 67–76% |

资源占用（稳定态）：

| 项 | 数值 |
| --- | --- |
| 显存 | 7277 / 8192 MiB（专家缓存 1626 槽 / 2.58 GiB） |
| 内存 | 23–24 / 30 GB（专家常驻 16.25 GiB，加载速度 ~3.3 GiB/s） |
| GPU | 满载 100%，功耗 ~100–117 W，温度 ~50–58 ℃ |
| 模型加载 | ~15–60 s（含派生文件校验） |

与参考仓库（RTX 3060 8G：日常 ~70、峰值 87.1、预填 1483）相比，本机解码高 30–40%、预填高约 50%，主要来自 3070 的算力与 16 线程 CPU。

## 7. 开机自启与局域网访问 <a id="service"></a>

systemd 单元 `/etc/systemd/system/strata.service`（`Type=oneshot` + `RemainAfterExit`，因为 `--no-tui` 会把服务放后台并返回）：

```ini
[Unit]
Description=Strata inference server (Qwen4-35B-A3B UD-IQ4_XS, LAN 8085)
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
RemainAfterExit=yes
User=minjian
Group=minjian
Environment=HOME=/home/minjian
Environment=PATH=/home/minjian/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
Environment=XDG_RUNTIME_DIR=/run/user/1000
WorkingDirectory=/home/minjian
ExecStart=/home/minjian/.local/bin/strata launch --preset mjw-lan --no-tui --yes
ExecStop=/home/minjian/.local/bin/strata launch --stop --preset mjw-lan
TimeoutStartSec=900

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now strata.service
systemctl status strata --no-pager
```

防火墙（ufw 默认拒绝入站，仅放行内网）：

```bash
sudo ufw allow from 192.168.0.0/24 to any port 22 proto tcp comment 'SSH LAN'
sudo ufw allow from 192.168.0.0/24 to any port 8085 proto tcp comment 'Strata LAN'
```

## 8. 客户端接入 <a id="client"></a>

```bash
# 本机 / 局域网
KEY=$(strata launch --show-key --preset mjw-lan)
curl -s http://192.168.0.114:8085/v1/models -H "Authorization: Bearer $KEY"
```

| 用途 | 地址 |
| --- | --- |
| OpenAI 兼容 | `http://192.168.0.114:8085/v1` |
| Anthropic 兼容 | `http://192.168.0.114:8085`（Claude Code 填 `ANTHROPIC_BASE_URL`，结尾不带 `/v1`） |
| 模型名 | `qwen4-35b-a3b`（`/v1/models` 报 `qwen4-35b-a3b-ud-iq4_xs`），上下文按档位 131072 / 262144 / 524288（见 8.1） |

免开防火墙的替代接法（仅本机转发）：`ssh -L 8085:127.0.0.1:8085 minjian@192.168.0.114`。

### 8.1 客户端已登记（mjpc Windows 侧） <a id="clients"></a>

| 客户端 | 配置位置 | 登记内容 |
| --- | --- | --- |
| opencode（v2） | `%USERPROFILE%\.config\opencode\opencode.json` | 提供方 `strata-mjw`（`@opencode/ai/providers/openai-compatible`，`baseURL` 到 8085）登记三档模型：`qwen4-35b-a3b`（128K / 输出 32768）、`qwen4-35b-a3b-256k`（262144）、`qwen4-35b-a3b-512k`（524288）；`opencode run -m strata-mjw/qwen4-35b-a3b` 实测可用 |
| DSH（deepseek-harness） | `~\.dsh\profiles\desktop\cordis.patch.yml` 的 `llm-pi-ai` 条目 + `~\.dsh\.credentials.yaml` 的 `refs.STRATA_MJW_API_KEY` | 提供方 `strata-mjw`（`api: openai-completions`，`baseURL` 到 8085）同样三档：`qwen4-35b-a3b`（131072）、`qwen4-35b-a3b-256k`（262144）、`qwen4-35b-a3b-512k`（524288），`maxTokens` 均 32768；**改路由结构需完全退出 DSH 再启动**，否则只在下次冷启动出现 |

> 两处配置都在用户目录、不入库（含 API Key）。**档位对应关系**：服务端 `--context` 切到哪档，客户端就选对应的 `-256k` / `-512k` 模型条目（128K 用基础条目）；服务端仍是 128K 时选大档条目，超过 128K 的请求会被服务端拒绝。切换顺序固定为「先切服务端 → 再换客户端模型」。

### 8.2 思考强度（reasoning_effort） <a id="clients-effort"></a>

服务端原样透传 OpenAI 兼容字段 `reasoning_effort`，实测接受 `none` / `minimal` / `low` / `medium` / `high` / `xhigh` / `max`（`none` 与 `minimal` 实测思考 token 为 0，其余为正），非法值返回 400。两个客户端都已登记可选的思考档位：

| 客户端 | 入口 | 说明 |
| --- | --- | --- |
| opencode | `#变体` 后缀或模型选择器：`strata-mjw/qwen4-35b-a3b-256k#high` | 由模型 `capabilities.reasoning.effort` 生成 `minimal/low/medium/high/xhigh/max` 六个变体，另加显式 `off` 变体（映射 `reasoning_effort: none`）；模型默认 `medium`（`settings.reasoningEffort`）。未知变体直接报 `Variant unavailable` |
| DSH | GUI 模型选择器的思考档位 | 每个模型 `reasoningEfforts` 声明 `off/minimal/low/medium/high/xhigh/max` 七档，provider 级 `reasoning: medium` 为默认 |

> `reasoningEffort` 属模型 `settings`（与 `body` 同级），不写在 `capabilities` 里；思考 token 计入输出预算，长思考任务要给足 `maxTokens`；日常问答用 `off` / `minimal` 更快。

## 9. 排障 <a id="trouble"></a>

| 现象 | 原因与处理 |
| --- | --- |
| 安装脚本卡在 `Downloading…` | 直连 github release 被限速；用 `STRATA_FEED=https://gh-proxy.com/…` 或手工放包（第 3.1 节） |
| `--model-path` 报「not a model size Strata knows」 | 文件没放在 `Strata-data/models/<家族目录>` 下，或分片不全；用 `strata models explain <家族>/<尺寸>` 看它找的路径 |
| 模型 SHA 不符、被改名 `.bad` | 用了「最新」文件；按钉住 revision 重下（第 3.3 节），或让它自己下 |
| 引擎「A newer engine … could not be installed (another update is already running)」 | 上次中断留下 `components/.updates/update.lock`；删锁与 `partial/` 后重启 |
| `--tune quick` 没有测量 | 模型已装时该参数直接启动；改用 `engine calibrate --measure`（第 5 节） |
| 显存不够/加载失败 | 降上下文（`--context 64k`）、`--kv q4_0` 或 `--mtp off`（少 1GB 显存） |
| 切回小上下文后解码变慢、`free` 里 swap 有占用 | 高上下文档位把专家页换到了 SSD；执行 `sudo sysctl -w vm.swappiness=10` 并 `sudo swapoff -a && sudo swapon -a` 清一次（`切换上下文` 脚本已自动做） |
| 需要看实时状态 | `strata monitor --url http://127.0.0.1:8085`（带 Key 时用 `--credential-env`）、`strata logs --follow`、`/metrics` |

## 10. 相关文档 <a id="related"></a>

- 《[开发服务器部署使用说明总览](开发服务器部署使用说明总览.md)》：mjbk 服务部署总览与端口规划
- 《[显卡驱动部署使用说明](显卡驱动部署使用说明.md)》：NVIDIA 驱动安装与排障
- 《本地资源》：mjw 的 IP、账号、API Key（已 gitignore，不入库）
- 《[llamacpp部署使用说明](../../AI/linux/llamacpp部署使用说明.md)》：mjpc 侧的 llama.cpp 本地模型服务（另一套）

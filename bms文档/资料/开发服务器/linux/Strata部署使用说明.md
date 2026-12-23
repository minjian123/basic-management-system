# Strata 部署使用说明

> mjw 本地推理服务：Strata 0.2.40（Control 0.1.92）+ 引擎 q4_lite 0.1.89 + Qwen4-35B-A3B（UD-IQ4_XS，8G 显存 + 30G 内存）

[文档首页](../../../文档首页.md) › [资料](../../) › [开发服务器](../linux/开发服务器部署使用说明总览.md) › linux › Strata 部署使用说明

## 1. 定位与适用范围 <a id="intro"></a>

本文记录 **mjw（Ubuntu 26.04 LTS 桌面版，RTX 3070 Laptop 8GB / 30GB 内存）** 上用 Strata 跑 Qwen4-35B-A3B 的部署、调优与实测数据，供本机复用与同档硬件（8GB 显存笔记本）参考。

参考来源：[wiseaser/qwen4-35b-on-8gb-vram-80toks](https://github.com/wiseaser/qwen4-35b-on-8gb-vram-80toks)（RTX 3060 8G + 32G 内存，引擎 0.1.74，日常 ~70 tok/s、峰值 87.1、预填 1483）；本文按 Strata 0.2.28 复现并调优，2026-12-08 升级到 0.2.29（Control 0.1.77）+ 引擎 0.1.77 后复测正常；2026-12-23 再升级到 0.2.40（Control 0.1.92）+ 引擎 0.1.89，完成 256K 完整校准并重测三档（256K 档代码题 123.1 tok/s、草稿接受 60/62）。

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
| Strata 终端 | 0.2.40（Control 0.1.92） | 自带 Python 3.12.15，装于 `~/.local/share/strata/components/control/0.1.92/`（旧版 0.1.77 保留供回滚，355MB） |
| 推理引擎 | `q4_lite` 0.1.89（cuda13 变体） | 包 586MB / 安装 0.94GB，装在 `~/.local/share/strata/components/shapes/q4_lite/engine/0.1.89-linux-x86_64-cuda-cuda13/`（旧版 0.1.79 保留供回滚） |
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
# feed 里 shape=q4_lite、variant=cuda13 的包，当前 0.1.89（586MB 包 / 940MB 安装），SHA 见 strata-feed.json
aria2c -x16 -s16 -k 4M -o engine.tar.gz \
  'https://gh-proxy.com/https://github.com/Niko1221/Strata/releases/download/v0.2.37/strata-q4-lite-0.1.89-linux-x86_64-cuda-cuda13.tar.gz'
sha256sum engine.tar.gz   # 与 feed 中该包的 sha256 比对（版本换代后 SHA 会变，勿沿用旧值）
mkdir -p ~/.local/share/strata/components/shapes/q4_lite/engine/0.1.89-linux-x86_64-cuda-cuda13
tar -xzf engine.tar.gz -C ~/.local/share/strata/components/shapes/q4_lite/engine/0.1.89-linux-x86_64-cuda-cuda13
```

> 现在更省事的做法是直接 `strata update`（走已配置的 feed 镜像，自带下载、签名校验、测试启动与回滚保留）：实测 Control 0.1.76 → 0.1.77 全程约 1 分钟；2026-12-23 升级耗时在下载（见下条），包到位后校验 + 安装约 1 分钟。手工装只在网络受限时用。
>
> **两段式升级（0.2.40 实测）**：旧 Control 0.1.77 不认识引擎 0.1.89 的 `min_runtime=0.1.81`，第一次 `strata update` 只会升到它能认的 0.1.79；新 Control 0.1.92 生效后，`--check` 才会报引擎 `0.1.79 → 0.1.89`，需要**再跑一次 `strata update`**。
>
> **下载慢的绕行（2026-12-23 实测）**：mjw 直连 GitHub / gh-proxy 只有 0.1–0.3 MB/s（780MB 要 40 分钟以上），可在本机（mjpc）用迅雷下载（见 cws《ComfyUI部署使用说明》「迅雷下载」节，多线程几分钟完成），**校验 SHA-256 与 feed 一致**后 scp 到 mjw 的 `~/.local/share/strata/components/.updates/partial/<sha256 前 16 位>.part`，再跑 `strata update`——它会发现完整文件直接校验并安装；同法可预置 Control 包。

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
│   ├── control/0.1.92/                       # 当前 Control 本体（自带 Python），355MB
│   ├── control/0.1.77/                       # 旧版 Control（升级保留，可回滚）
│   └── shapes/q4_lite/engine/
│       ├── 0.1.89-linux-x86_64-cuda-cuda13/  # 当前引擎（940MB 安装）
│       └── 0.1.79-linux-x86_64-cuda-cuda13/  # 旧引擎（升级保留，可回滚）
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

模型标注原生上下文 1M；Strata 0.2.28 起启动时提示「512K 超过模型训练上限 256K，需要 rope scaling（实验性）」，本机以 128K / 256K 为稳跑区间，实际档位由 `--context` 与 KV 放置方式决定。下表为 2026-12-23 在 0.2.40 / Control 0.1.92 / 引擎 0.1.89 下的实测（同一台 mjw、同一组用例、`temperature 0`、`reasoning_effort none`、生成较短的自然结束样本，各 3 次取中位数）：

| 档位 | `max_model_len` | 解码（短问答 / 代码，中位） | 预填 | 内存占用 | 显存 |
| --- | ---: | ---: | ---: | ---: | ---: |
| **128K（备用小档）** | 131,072 | **99.1 / 127.0 tok/s**（两轮共 6 次，范围 89.3–105.4 / 95.8–130.5） | 2284.6 tok/s（6.2K 提示词） | 23 / 30 GB（可用 8.1 GB） | 7.4 / 8.2 GiB |
| **256K（备用）** | 262,144 | **95.2 / 123.1 tok/s**（范围 90.5–97.2 / 102.4–123.7，草稿接受 59–60/62） | **2243.0 tok/s**（42.3K 提示词，调优后） | 24 / 30 GB（可用 7.0 GB） | 7.3 / 8.2 GiB |
| **512K（常驻默认，本机上限）** | 524,288 | **91.0 / 113.7 tok/s**（范围 86.8–91.3 / 102.0–115.6，草稿接受 60/60–62） | 1505.5 tok/s（冷读 45.15 万 token，见 4.2） | 26.6 / 30 GB（可用 4.8 GB） | 7.3 / 8.2 GiB |

结论：**三档解码差距不大**（256K 比 128K 低约 4–6%，512K 再低约 4–8%；本组输出仅 92–220 token，属短时吞吐，长上下文稳态未测）。mjw 是专用推理机，**常驻已改为 512K（预设 `mjw-512k`，systemd `strata.service` 直接启动它）**，避免需要长上下文时再切档；256K（`mjw-lan`）与 128K 留作备选。512K / 800K 需改为 `--kv k8v4 --set kv-resident=20480`（KV 4bit V + 锁内存）；512K 的会话缓存保持默认 2304 MiB 即可（实测余量足够）。

> **2026-12-08 复测（0.2.29 / 引擎 0.1.77）**：256K 档解码 **101.3 / 109.6 tok/s**、预填 1863.8 tok/s（44K 提示词），内存 23 / 30 GB；512K 冷读 45 万 token 358 s（1260 tok/s），满上下文解码 71.4 tok/s。
>
> **2026-12-23 调优与复测（0.2.40 / 引擎 0.1.89）**：256K 完整校准后应用 `--pcie-frac 0.20` 与 `--spec-min-p 0.70`（见 5.0），升后 256K 代码题 101.6 tok/s、调优后 123.1 tok/s；三档解码与内存见上表，512K 长文冷读见 4.2。512K 也做了完整校准（见 5.0.2），评审 `settings` 为空（pcie 0.20 已是 512K 默认、min-p 维持安装配置 0.7），未写新参数。**注意**：引擎 0.1.89 在 8GB 卡上长提示词会触发「层优先预填充」崩溃，512K 档需 `STRATA_PREFILL_LAYER_MAJOR=0`；已固化进 `mjw-512k` 预设（见 4.2 与 9 排障）。
>
> **128K 档切换注意**：本次 128K 数据是临时 `strata launch --preset mjw-lan --context 128k --restart` 实测（未保存预设）；若长期用 128K，请用独立预设名（如 `--preset ud-iq4_xs-128k`），否则 `切换上下文.py 128k` 默认 `--save-preset mjw-lan` 会把 256K 的日常预设覆盖成 128K。

### 4.2 512K 上限实测（纯命令行） <a id="max-context"></a>

mjw 只跑这一个模型、且**关掉桌面**（`sudo systemctl set-default multi-user.target` + `systemctl stop gdm`，恢复图形界面用 `graphical.target`）时，0.2.40 / 引擎 0.1.89 实测可把上下文填到 **45 万 token 并正常回答**（2026-12-23 复测，`--context 512k --kv k8v4 --set kv-resident=20480 --set conversation-cache-mib=2304 --set STRATA_PREFILL_LAYER_MAJOR=0`）：

| 场景 | 实际 token | 预填 | 解码 | 可用内存 | swap |
| --- | ---: | ---: | ---: | ---: | ---: |
| 冷读（唯一系统提示，`cache_n=0`） | 451,532 | 301 s（1505.5 tok/s） | — | 4.0 GB | 0 |
| 同上生成（只输出 64 token） | 451,532 | — | 53.8 tok/s（样本短，仅参考） | — | — |

与 0.2.29 / 0.1.77（2026-12-08）对照：冷读 451,636 token 358 s（1260 tok/s）、满上下文解码 71.4 tok/s、可用内存 3.95 GB、swap 1.8 GB；新版冷读快约 19%，swap 不再被使用。0.2.29 时的「分级加压（15/30/45 万字符，含前缀复用）1751 / 1440 / 1251 tok/s」本轮未重测。

前提与做法：

- `--kv k8v4`（4bit V）+ `--set kv-resident=20480`（KV 锁内存）；
- 会话缓存保持默认 `--conversation-cache-mib=2304`：升级后 256K 档内存占用从 25 GB 降到 23 GB，512K 不再需要砍到 512 MiB；
- **引擎 0.1.89 需加 `--set STRATA_PREFILL_LAYER_MAJOR=0`**：该版本新增的「层优先预填充（layer-major pp-pool prefill）」在 8GB 单卡上遇长提示词会崩溃（日志 `prefill: the PLE rows' upload failed: an illegal memory access was encountered`，上游 issue #10701 / #10724；0.1.88 及之前没有）。关闭该路径后 5 万与 45 万 token 提示词均正常，实测短预填 50K token 2193 tok/s、45 万冷读 1505.5 tok/s。该规避参数已固化进 `mjw-512k` 预设（`extra.STRATA_PREFILL_LAYER_MAJOR=0`），开机自启与 `切换上下文.py 512k` 都会沿用，待上游修复版本发布后再移除；
- 切换前先清 swap（`sudo swapoff -a && sudo swapon -a`）：加载后引擎会自己换出一部分专家页，带旧 swap 进来会拖慢预填；
- 45 万 token 时内存几乎不涨（KV 按常驻窗口分配），瓶颈是**可用内存**而不是显存；
- 代价：512K 解码（91–114 tok/s，短样本）仍可用于交互，主要花费在冷读预填约 5 分钟；适合"读长文 / 整库审查"这类批量任务。

800K / 1M 档位（k8v4 需 6.2 / 7.8 GiB）在本机仍不可行：即便纯 headless 也只剩 3–4 GB，会触发换页甚至 OOM。

切换用仓库脚本（读 `deploy/.env` 的 `MJW_IP` / `MJW_SSH_USER`，SSH 免密）：

```bash
python3 scripts/tools/strata/切换上下文.py 512k   # 常驻档 512K（预设 mjw-512k，systemd 默认）
python3 scripts/tools/strata/切换上下文.py 256k   # 切 256K（备用，预设 mjw-lan）
python3 scripts/tools/strata/切换上下文.py 128k   # 更省内存的一档（注意：默认仍写预设 mjw-lan，会覆盖 256K 预设）
```

脚本完成四步：下发 `strata launch --context <档位> --save-preset <预设> --restart` → 读取 API Key → 用 `/v1/models` 回读 `max_model_len` 确认生效 → **收尾内存**（`vm.swappiness=10` 并持久化；可用内存 > 换出量 + 2 GiB 时清一次 swap）。512k 档默认写入独立预设 `mjw-512k`，不会覆盖 256K 的 `mjw-lan`；**128k 档没有独立预设**，若长期用 128K 需加 `--preset ud-iq4_xs-128k`（避免覆盖 `mjw-lan`）。**注意**：手动执行切换脚本后，systemd 常驻预设（`/etc/systemd/system/strata.service` 的 `--preset mjw-512k`）不会自动跟着改；要长期换常驻档需同时改 systemd 单元。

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
- `--profile` 取「`launch-` + 预设名」：本机常驻预设是 `mjw-512k`（512K），对应 `--profile launch-mjw-512k`；备用的 256K 预设 `mjw-lan` 对应 `--profile launch-mjw-lan`（早期 128K 档留下的 `ud-iq4_xs-128k` 则对应 `launch-ud-iq4_xs-128k`）；写错名字会报 `profile '…' is not saved`。
- 应用前会做冒烟测试；回滚证据写在 `~/.local/state/strata/launch/.strata-calibration-backups/`。
- 调优结果只对**同一模型 + 同一上下文**生效，换上下文会丢弃。

### 5.0 实测：256K 完整校准（2026-12-23，0.2.40 / 引擎 0.1.89） <a id="calibrate-result"></a>

升级到 0.2.40 / 引擎 0.1.89 后对 `launch-mjw-lan`（256K）重跑完整测量（`--measure --exclusive`，耗时 487 s），五组扫描结果：

| 维度 | 最佳候选 | 结果（tok/s） |
| --- | --- | ---: |
| CPU worker 数 | 7（默认） | 98.3（5 → 97.1，4 → 96.2，2 → 86.9） |
| 专家分层策略 | **引擎默认** | 104.4（1/80/0.97 → 101.0，1/160/0.97 → 100.2） |
| 换出阈值（pcie） | **0.20** | 中位 100.4（0.15 → 96.3，0.35 → 97.7，0.55 → 78.2，0.75 → 66.0，0.9 → 61.9，1.0 → 52.7） |
| 投机解码 min-p | **0.70** | 中位 100.4（0.50 → 99.7，0.30 → 98.6） |
| 专家换出频率适配 | default | 104.4 |

评审给出两项候选：`--pcie-frac 0.20`、`--spec-min-p 0.70`。确认组 A/B（各 3 次）：候选（0.2/0.7）中位 **99.6 tok/s** vs 现行（0.15/0.5）**92.3 tok/s**（约 +8%），已应用（`--apply-result`，备份在 `~/.local/state/strata/launch/.strata-calibration-backups/`）。与 2026-12-08 那轮（评审返回 `settings: {}`）不同，本轮阈值扫描差距明显（pcie-frac 0.2 约 100、0.15 约 96、0.55 只有约 79），因此值得写入配置。

> **坑：`--spec-min-p` 要写进安装级配置才生效（0.2.40 实测）**：`--apply-result` 只把 `--spec-min-p 0.70` 写进 run config 的 `args`，但 `serve/qwen4_kind.py` 启动时会剔除该参数，按 run config 键 `qwen4_mtp_min_p` 重新生成（缺省 0.5），实际引擎仍用 0.5。须把 `"qwen4_mtp_min_p": 0.7` 写进安装级配置 `~/.local/share/strata/install/strata-qwen4-35b-a3b-ud-iq4_xs.json`（`strata launch` 会继承，重启后保留），重启后用 `pgrep -af 'engine.*--serve'` 确认进程参数为 `--pcie-frac 0.20` 与 `--spec-min-p 0.7`。`--pcie-frac 0.20` 直接生效，无需改此文件。手工改配置会让校准备份里的 `after_config_sha256` 失配（`--review-rollback` 报 `run_config_changed_after_apply` 等），改前先把安装配置与 `~/.local/state/strata/launch/mjw-lan.json` 各备份一份；回滚时还原这两份文件并重启即可。

### 5.0.1 512K 档定向测试：三项参数均无收益（2026-12-08，0.2.29 / 引擎 0.1.77） <a id="calibrate-512k"></a>

> 2026-12-23 本轮未重跑本节定向 A/B，结论沿用；新版 512K 的完整校准见 5.0.2，冷读 / 解码 / 内存实测见 4.2（冷读 1505.5 tok/s，比 0.1.77 的 1260 高约 19%）。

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

### 5.0.2 512K 完整校准（2026-12-23，0.2.40 / 引擎 0.1.89） <a id="calibrate-512k-full"></a>

对 `launch-mjw-512k` 跑完整测量（`--measure --exclusive`，耗时 520 s），结果：

| 维度 | 最佳候选 | 结果（tok/s） |
| --- | --- | ---: |
| CPU worker 数 | 7（默认） | 92.8（5 → 92.6，4 → 91.8，2 → 83.7） |
| 专家分层策略 | **引擎默认** | 98.4（1/80/0.97 → 94.2，1/160/0.97 → 95.5） |
| 换出阈值（pcie） | **0.20（已是 512K 默认）** | 中位 95.4（0.35 → 91.1，0.0 → 83.3，0.55 → 75.4，0.75 → 61.6，0.9 → 56.9，1.0 → 49.6） |
| 投机解码 min-p | 0.70（安装配置已生效） | 中位 95.9（0.50 → 93.8，0.30 → 92.0） |
| 专家换出频率适配 | default | 98.4 |

评审返回 `settings: {}`（无可改进项）；确认组 A/B（各 3 次）：0.2/0.7 中位 95.3 vs 0.2/0.5 92.8（+2.7%，噪声边缘）。按结论**不写新参数**：`mjw-512k` 维持现状，`STRATA_PREFILL_LAYER_MAJOR=0`、`k8v4`、`kv-resident=20480`、会话缓存 2304 均由预设提供，min-p 0.7 来自安装级配置 `qwen4_mtp_min_p`。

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
ExecStart=/home/minjian/.local/bin/strata launch --preset mjw-512k --no-tui --yes
ExecStop=/home/minjian/.local/bin/strata launch --stop --preset mjw-512k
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
| `strata update` 下载引擎长期停在 0% | mjw 到 gh-proxy 仅 0.1–0.3 MB/s；用迅雷在本机下载并校验 SHA-256 后 scp 到 `~/.local/share/strata/components/.updates/partial/<sha256 前 16 位>.part`，重跑 `strata update` 直接安装（3.2 节） |
| 升完 Control 后 `strata update --check` 仍报引擎有更新（`0.1.79 → 0.1.89`） | 旧 Control 不认识新引擎的 `min_runtime`；**再跑一次 `strata update`** 拉取最新引擎（3.2 节「两段式升级」） |
| 引擎更新后重启仍跑旧版本（进程路径 `engine/0.1.79-…`） | 旧 Control 进程拉起 `--start-again` 仍沿用旧引擎/旧 Control；用新 Control 执行 `strata launch --stop --preset mjw-lan`，再 `strata launch --preset mjw-lan --no-tui --yes`（或 `systemctl restart strata`）即可切到新引擎 |
| 长提示词预填时引擎报 `prefill: the PLE rows' upload failed: an illegal memory access was encountered` 并退出 | 引擎 0.1.89 的「层优先预填充」在 8GB 单卡上的已知缺陷（上游 issue #10701 / #10724，0.1.88 及之前没有）。`mjw-512k` 预设已固化 `STRATA_PREFILL_LAYER_MAJOR=0` 规避；若用其他预设或新预设，启动时加 `--set STRATA_PREFILL_LAYER_MAJOR=0`，等上游修复版本发布后再移除 |
| 校准 `--apply-result` 后进程参数里没有 `--spec-min-p`（或重启后又变回 0.5） | 0.2.40 的 `serve/qwen4_kind.py` 会剔除 run config 的 `--spec-min-p`，按 `qwen4_mtp_min_p` 重新生成；到 `~/.local/share/strata/install/strata-qwen4-35b-a3b-ud-iq4_xs.json` 写 `"qwen4_mtp_min_p": 0.7` 并重启（见 5.0） |

## 10. 相关文档 <a id="related"></a>

- 《[开发服务器部署使用说明总览](开发服务器部署使用说明总览.md)》：mjbk 服务部署总览与端口规划
- 《[显卡驱动部署使用说明](显卡驱动部署使用说明.md)》：NVIDIA 驱动安装与排障
- 《本地资源》：mjw 的 IP、账号、API Key（已 gitignore，不入库）
- 《[llamacpp部署使用说明](../../AI/linux/llamacpp部署使用说明.md)》：mjpc 侧的 llama.cpp 本地模型服务（另一套）

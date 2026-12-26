# Strata 本机部署使用说明（Windows / RTX 4090）

> mjpc Windows 侧本地推理服务：Strata 0.2.29 + Qwen4-35B-A3B（UD-IQ4_XS，24G 显存 + 64G 内存）· 256K 日常 / 512K · 1M 长文

[文档首页](../../../文档首页.md) › [资料](../../) › 开发机 › windows › Strata 本机部署使用说明　|　[另见：windows 侧总览 →](开发机部署使用说明总览.md)　[Seppia 本机部署使用说明 →](Seppia本机部署使用说明.md)　[Linux 侧 mjw 部署 →](../../开发服务器/linux/Strata部署使用说明.md)

## 1. 定位与适用范围 <a id="intro"></a>

本文记录在 **mjpc（Windows 11 侧，RTX 4090 24 GB / 64 GB 内存 / i7-13700K）** 上用 Strata 跑 Qwen4-35B-A3B 的完整过程：装在哪、为什么选这个构建、三档上下文怎么切、实测数据与踩过的坑。

与另一台机器分工：

- **mjw（Ubuntu，RTX 3070 Laptop 8 GB / 32 GB 内存）** 跑同一模型的 **128K～512K** 档，为局域网提供常驻服务，细节见《[Strata 部署使用说明（Linux）](../../开发服务器/linux/Strata部署使用说明.md)》；
- **mjpc（本文，Windows，4090 24 GB）** 作为**开发机本地**推理，性能高一个档，并独家能跑通 **1M 原生上下文**。

边界：

- 本文只覆盖单卡消费级显卡跑 35B-A3B MoE 这一档；多卡与其它模型见 Strata 官方 `docs/`。
- 服务只监听 `127.0.0.1:8080`，不对外、不需要 API Key。
- 模型与派生文件占 `D:\Strata` 约 **87 GB**（模型 85.7 GB）。
- **与 Seppia 互斥**：同一张 4090 不同时跑 Strata 与 Seppia 两套 35B 模型；两边的本机启动脚本都会在启动前自动停掉对方（见《[Seppia 本机部署使用说明](Seppia本机部署使用说明.md)》）。Seppia 侧硬链接复用本文的模型目录，并已扩展去审查 `Heretic-v3` 两档（默认 `heretic-512k`，另有 `heretic-1m`）与基础模型三档。

## 2. 版本矩阵 <a id="versions"></a>

| 组件 | 版本 | 位置 / 说明 |
| --- | --- | --- |
| 系统 | Windows 11 专业版 26H2 | — |
| 显卡驱动 | 610.88（CUDA UMD 13.x） | 4090 归属 sm_89；Strata 提示「引擎为它构建但尚未用它跑过该模型」，实测无碍 |
| Strata 终端 | 0.2.29（Control 0.1.78） | `D:\Strata\terminal\0.1.78`，PATH 指向 `D:\Strata\terminal\current\bin` |
| 推理引擎 | `q4_lite` 0.1.77（cuda13 变体） | `D:\Strata\components\shapes\q4_lite\engine\0.1.77-windows-x86_64-cuda-cuda13` |
| 模型 | **Qwen4-35B-A3B UD-IQ4_XS**（Unsloth GGUF，3.5 bpw 左右） | 主权重 19.1 GiB + 查表层（PLE）10.7 GiB + 草稿层运行时 |
| 原生上下文 | **1,048,576 token** | 见模型 `config.json`：`text_config.max_position_embeddings = 1048576`、`rope_parameters.rope_type = "default"`（**不做任何外推**） |

**关键口径**：1M 是这个模型的**原生**长度，不是 rope 外推。Strata 启动时会打印「512K/1M is more than the model was trained on」，那是它自己的保守提示，**不会**因此写入任何 rope scaling 参数（已核对启动配置：256K 与 1M 的差别只有 `--max-context` 一项）。

## 3. 目录与体积 <a id="layout"></a>

组件与模型都放 D 盘，靠两个官方环境变量实现，不用符号链接：

```text
D:\Strata\
├── terminal\0.1.78\                     # 终端 / Control 本体
├── components\                          # STRATA_COMPONENTS_DIR 指向这里
│   └── shapes\q4_lite\engine\0.1.77-windows-x86_64-cuda-cuda13\   # 引擎 695 MB
└── Models\                              # --data-dir，模型根（85.7 GB）
    ├── models\qwen4-35b-a3b\
    │   ├── Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf   # 主权重 19.1 GiB
    │   ├── Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf  # 查表层（PLE）10.7 GiB
    │   ├── trunk40-UD-IQ4_XS.gguf                        # 引擎视图 18.6 GB（安装时生成）
    │   ├── mtp-rt\                                       # 草稿层运行时 923 MiB（安装时生成）
    │   ├── expert-profile-40x256.bin                     # 专家画像（安装时生成）
    │   ├── mmproj-BF16.gguf                              # 读图投影 0.9 GB
    │   └── Qwen4-35B-A3B-{Balanced,MTP,Vision}.strata    # 旧的 .strata 构建（对照用，见 §4）
    └── packs\qwen4-35b-a3b-ud-iq4_xs\                    # 打包张量 + 词表（安装时生成）
```

| 环境变量 | 值 | 作用 |
| --- | --- | --- |
| `STRATA_COMPONENTS_DIR`（用户级） | `D:\Strata\components` | 引擎与组件不再落 `%LOCALAPPDATA%\Strata\components` |
| `STRATA_DATA_DIR`（安装时 `--data-dir`） | `D:\Strata\Models` | 模型与派生文件根目录 |

C 盘只留启动记录与日志（`%LOCALAPPDATA%\Strata\launch`、`%LOCALAPPDATA%\Strata\install`，几十 KB）。注意**环境变量对新开的终端才生效**，装完要重开窗口。

## 4. 构建选型：为什么不用 `.strata` 的 Balanced <a id="build"></a>

Strata 官方给这个模型三档 `.strata`（Compact / Balanced / Ultra），另有 Unsloth 与 ISTA 的 GGUF 若干。**在 24 GB 卡上，`.strata` Balanced 不是最优**，实测如下（同一句话、256 token 输出、256K 上下文）：

| 构建 | 体积 | 256K 下解码 | 显存里的专家 | 命中率 | PCIe 补算 |
| --- | ---: | ---: | --- | ---: | ---: |
| `.strata` Balanced | 22.64 GB | 166.1 tok/s | 9582 / 10240 | 0.73 | 0.014 |
| **UD-IQ4_XS（GGUF）** | 20.5 GB | **221.0 tok/s**（5 轮中位） | 9088～9136 / 10240 | **0.99** | **0** |

原因：`.strata` Balanced 权重 22.64 GB，加 256K 对话记忆后塞不进 24 GB，有 658 个专家被挤到内存、预填块被迫从 1024 压到 256，每个 token 都要过 PCIe 取专家。UD-IQ4_XS 体积小约 2 GB，专家基本全在卡上，预填块能开满。

> 旁证：官方社区报告里 3090 24 GB 跑 `.strata` Ultra 只有 86～92 tok/s；同卡跑 GSQ-RCO-IQ3_S 能到 300+。`.strata` 三档在老卡上本就偏慢。

## 5. 安装步骤 <a id="install"></a>

```mermaid
flowchart TD
    A["装终端 install.ps1<br/>STRATA_DATA_DIR=D:\Strata"] --> B["补 q4_lite cuda13 引擎包"]
    B --> C["搬组件目录到 D 盘<br/>STRATA_COMPONENTS_DIR"]
    C --> D["取模型三件套<br/>主权重 / 查表层 / 草稿层"]
    D --> E["strata install --mtp on<br/>本地转换出引擎视图"]
    E --> F["strata launch 启动 + 预设"]
    F --> G["strata tune auto 调优"]
    G --> H["OpenCode 登记三档"]
```

### 5.1 终端与引擎 <a id="install-terminal"></a>

直连 GitHub 在国内不可用，装终端与引擎包时统一换镜像（实测 `hk.gh-proxy.com` 约 900 KB/s，`ghfast.top` 对该仓返回 403）：

```powershell
$env:STRATA_UPDATE_FEED = 'https://hk.gh-proxy.com/https://github.com/Niko1221/Strata/releases/latest/download'
$env:STRATA_DATA_DIR = 'D:\Strata'
.\install.ps1
```

引擎随后由 `strata install` 自动补齐；也可预置到 `D:\Strata\components\shapes\q4_lite\engine\`。

### 5.2 模型三件套：必须按**提交号**取，不能用 master <a id="install-model"></a>

**这是本次最大的坑。** Strata 对 Qwen4 的 Unsloth GGUF 按 SHA-256 钉死，而魔搭（ModelScope）镜像仓库被一次「Fix script」分批重写过（2026-12-08），**master 上的文件已经不是 Strata 要的那版**：

| 文件 | Strata 要求 SHA-256 | 魔搭 master 实际 |
| --- | --- | --- |
| `UD-IQ4_XS/…-00001-of-00002.gguf` | `513d029c…120c` | `9ac1d6d2…1832`（**不符**） |
| `MTP/mtp-Qwen4-35B-A3B-Q8_0.gguf` | `397b01d2…1f89` | `09ee7bbe…7cf6`（**不符**） |

直接下 master 会连续两次因哈希不符被改名 `.bad`，白费 30 GB 流量。正确做法是查提交历史，取被改写**之前**的提交：

```powershell
# 1) 列提交（找「Fix script」批次之前的那个）
curl.exe -sS "https://modelscope.cn/api/v1/models/unsloth/Qwen4-35B-A3B-GGUF/commits?Revision=master&PageNumber=1&PageSize=50"
# 2) 用提交号查该版本的文件哈希，确认与 Strata 要求一致
curl.exe -sS "https://modelscope.cn/api/v1/models/unsloth/Qwen4-35B-A3B-GGUF/repo/files?Revision=918b8a1ec8b4&Root=UD-IQ4_XS"
# 3) 按提交号下载（16 线程）
aria2c -x16 -s16 -k 8M --file-allocation=none ^
  -d D:\Strata\Models\models\qwen4-35b-a3b -o Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf ^
  "https://modelscope.cn/api/v1/models/unsloth/Qwen4-35B-A3B-GGUF/repo?Revision=918b8a1ec8b4&FilePath=UD-IQ4_XS%2FQwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf"
```

**提交 `918b8a1ec8b4` 两个文件哈希都对得上**（`513d029c…` 与 `397b01d2…`）。

下载源实测（同一台机器、同一时段）：

| 源 | 单连接 | 16 线程 | 20.5 GB 耗时 |
| --- | ---: | ---: | ---: |
| 魔搭 ModelScope | 30 MB/s | **103 MiB/s** | 约 3 分钟 |
| hf-mirror | 0.11～0.19 MB/s | 8.4 MiB/s | 约 39 分钟 |
| 从 mjw 内网拷（100 Mbps 网口） | 11.2 MB/s | — | 约 31 分钟 |

结论：**魔搭 + 16 线程**最快；hf-mirror 单连接基本不可用；内网拷贝受对端百兆网口限制，反而比下载慢。

> 已校验的文件若想省流量，可就地复用：放到目标文件名 + 写一个 `<文件名>.done`（内容 `sha256 <哈希>`），Strata 会认领跳过。本次的查表层即复用 `D:\tools\AI` 下的旧文件（本地拷贝 4 秒，校验 13 秒）。

### 5.3 安装（含草稿层） <a id="install-run"></a>

```powershell
strata install --family qwen4-35b-a3b --model UD-IQ4_XS --data-dir 'D:\Strata\Models' `
  --context 262144 --vision no --mtp on --no-start --yes --source modelscope
```

要点：

- **一定要带 `--source modelscope`**。不带时会走 `auto`，实测选了 hf-mirror，中途以 0.15 MB/s 爬行。
- **草稿层（MTP）必须 `--mtp on`**。当前 Strata 从 **Qwen 官方仓库**抓 31 个 `mtp.*` 张量（1.72 GB）再打包成 `mtp-rt`（923 MiB）；Unsloth 那份 `mtp-Qwen4-35B-A3B-Q8_0.gguf` 已不被此链使用（下了也用不上）。
- 首次安装会在本地生成约 **23 GB** 派生文件（引擎视图 `trunk40` 18.6 GB + 打包 + 草稿层运行时），耗时约 10 分钟。
- 读图需要 `mmproj-BF16.gguf`（0.9 GB），安装时会一并取；`--vision no` 只是当时不启用，文件留着即可。

## 6. 三档上下文与预设 <a id="tiers"></a>

三个档位各存一个启动预设，切换只改 `--context`，模型不重下：

| 预设名 | `--context` | 用途 | 解码（短提示） |
| --- | ---: | --- | ---: |
| `本机-ud-256k` | 262144 | **日常默认**：聊天、写代码 | **221 tok/s** |
| `本机-sc117-256k` | 262144 | 去审查 SC117 Balanced-v3（原生 `.strata`，与文档同套 KV 参数） | 145 tok/s |
| `本机-heretic-256k` | 262144 | 去审查 Heretic-v3 UD-IQ4_XS（GGUF，MTP 开，与文档同套 KV 参数） | 175 tok/s |
| `本机-ud-512k` | 524288 | 一次读几十万字文档 | 156 tok/s |
| `本机-ud-1m` | 1048576 | 整库审查、超长任务 | 57 tok/s |

> 去审查 Heretic-v3 的 GGUF 与 `mmproj-BF16.gguf` 同时被 Seppia 以硬链接复用（Seppia 侧另跑 `heretic-512k` / `heretic-1m`，默认 `heretic-512k`，实测与基础模型同构，细节见《[Seppia 本机部署使用说明](Seppia本机部署使用说明.md)》）。两套服务仍然互斥，不能同时启动。

```powershell
# 日常（默认）
strata launch --preset '本机-ud-256k' --yes --no-tui
# 切长文档
strata launch --family qwen4-35b-a3b --model UD-IQ4_XS --data-dir 'D:\Strata\Models' `
  --context 512k --kv k8v4 --access local --port 8080 `
  --set kv-resident=20480 --set conversation-cache-mib=2304 `
  --save-preset '本机-ud-512k' --yes --no-tui --restart
strata launch --status
strata launch --stop --preset '本机-ud-256k'
```

**判断生效只看回读，不看启动日志**：`GET /v1/models` 的 `max_model_len` 必须是目标值（262144 / 524288 / 1048576）。旧引擎在关闭期仍会应答上一档的旧值，容易误判。

> 切档必须 `--restart` 或先 `--stop` 并**等内存释放**（约 3～5 秒）。实测在 1M 引擎还没退干净时立刻起 256K，会报 `The helper program that runs this model stopped by itself`——那是两个引擎抢 58 GB 内存，不是配置坏了。

### 6.1 桌面快捷方式与本机启动脚本 <a id="shortcuts"></a>

手工敲命令容易漏掉「先停再起、等内存」这一步，因此做成四个桌面快捷方式，全部指向同一个脚本：

| 快捷方式 | 参数 | 作用 |
| --- | --- | --- |
| `Strata 256K 日常` | `256k` | 日常默认，解码最快 |
| `Strata SC117 256K` | `sc117-256k` | 去审查 SC117 Balanced-v3 原生 `.strata` 256K（视觉开、MTP 开） |
| `Strata Heretic 256K` | `heretic-256k` | 去审查 Heretic-v3 UD-IQ4_XS GGUF 256K（视觉暂关、MTP 开） |
| `Strata 512K 长文档` | `512k` | 读几十万字文档 |
| `Strata 1M 整库` | `1m` | 原生 1M，整库审查 |
| `Strata 停止` | `--stop` | 停服务并释放显存 / 内存 |

实现位置（仓内约定：Python 单一实现 + 薄包装）：

```text
bms/scripts/tools/strata/
├── 本机启动.py      # 逻辑全在这里
└── 本机启动.bat     # 薄包装：chcp 65001 → 转调 .py → pause 留住窗口
```

脚本的「启动前清理」四步（含与 Seppia 互斥），对应本文与 Seppia 实测踩过的坑：

| 步骤 | 动作 | 防的是什么 |
| --- | --- | --- |
| 0 | 启动前停掉互斥的 Seppia：发现 `seppia.exe` 则 `taskkill /T /F` 并等待退出 | 同一张 4090 不同时跑 Strata 与 Seppia 两套 35B 模型，避免抢显存 / 内存 |
| 1 | 停旧服务，轮询等引擎 / 读图 / 服务进程退出，超时 `taskkill /T /F` | 上一档没退干净就起新档，报 `helper program stopped by itself` |
| 2 | 清理 `%LOCALAPPDATA%\Strata\procs\*.json` 里 pid 已消失的记录 | 残留记录让 `strata launch` 误报「Already serving these choices」，端口却不通 |
| 3 | 等可用物理内存 ≥ 20 GiB（`--min-free-gb` 可调） | 上一档占着 58 GB，新引擎抢不到内存 |

启动后会自动回读 `/v1/models` 的 `max_model_len` 与目标比对，不相等即判失败并提示「档位未生效」。

> 互斥是**启动前单向检查**：`本机启动.py --stop`（或「Strata 停止」快捷方式）只停 Strata，不会顺手停 Seppia；要停 Seppia 用它的「Seppia 停止」快捷方式。反向在 Seppia 启动脚本里同样做了「先停 Strata」。

手工调用：

```powershell
python3 scripts/tools/strata/本机启动.py 256k           # 切 256K
python3 scripts/tools/strata/本机启动.py sc117-256k     # 去审查 SC117 256K
python3 scripts/tools/strata/本机启动.py heretic-256k   # 去审查 Heretic-v3 256K
python3 scripts/tools/strata/本机启动.py --stop         # 只停
```

> 去审查两档与原版共用同一套参数（`--kv k8v4`、`kv-resident=20480`、`conversation-cache-mib=2304`、`prefill=32768`）和启动/校验流程；SC117 为原生 `.strata`（`--vision on`），Heretic-v3 为 `UD-IQ4_XS` GGUF（`--vision off`，显式 `--mtp on`，使用准备目录中的 `mtp-rt`）。两者 256K 实测中位分别为 145.0 与 174.9 tok/s（温度 0.3、5 轮，官方为 184.5）。

> **`.bat` 必须用 CRLF 换行**：cmd 遇到裸 LF 的多行块会吃掉行首字符并报 `'xxx' is not recognized as an internal or external command`。仓根 `.gitattributes` 已声明 `*.bat text eol=crlf`，提交钩子的行尾自愈（`engkit eol` 的 `fix_staged`）也已改为**只修正约定为 LF 的文件**，不再把 `*.bat` / `*.cmd` / `*.ps1` 改成 LF（engkit 提交 `fix(eol)`）。若从旧版本检出，重跑 `git checkout -- <文件>` 即按属性还原为 CRLF。

## 7. 实测数据 <a id="bench"></a>

测试条件：`--kv k8v4`、`--kv-resident 20480`、`--conversation-cache-mib 2304`、`--expert-cache auto`、MTP 自动（窗口 3），温度 0.3，以 `/metrics` 的 `decode_tok_s` 为准。

### 7.1 解码与预填 <a id="bench-decode"></a>

| 场景 | 256K | 512K | 1M |
| --- | ---: | ---: | ---: |
| 短提示解码（1024 token 输出） | **221.0**（5 轮 218～223） | — | — |
| 19K 提示词预填 | 7,500～7,900 | — | — |
| 60K 提示词预填 | 8,373 | — | — |
| 20 万 token 预填 | — | 7,069（28.2 s） | 3,376（59.0 s） |
| 44.8 万 / 89.6 万 token 预填 | — | 5,937（75.5 s） | 2,765（324 s） |
| 20 万上下文解码 | — | 156.2 | 56.7 |
| 44.8 万 / 89.6 万上下文解码 | — | 168.8 | 100.2 |

**1M 的代价不在磁盘、在显存里的专家**：稳态磁盘读约 0.003 MB/s（每请求仅有 129～320 MB 冷专家读，来自开机预热），专家全在内存与显存；但 1M 档专家槽从 8121 掉到 **6218**、缓存从 14.6 GB 缩到 **10.1 GB**，命中率由 0.98 降到 **0.83**，剩下 17% 的专家回内存由 CPU 算——这才是「提到 1M 后连短上下文都变慢」的原因。

### 7.2 与 mjw（3070 Laptop 8 GB / 32 GB 内存）对比 <a id="bench-mjw"></a>

| 项 | mjpc（4090 24 GB） | mjw（3070 8 GB） | 倍数 |
| --- | ---: | ---: | ---: |
| 256K 档解码 | 221 tok/s | 101～110 | 约 2× |
| 20 万 token 预填 | 7,069 tok/s | — | — |
| 44.8 万 token 预填 | 5,937 tok/s（75.5 s） | 1,260 tok/s（358 s） | 4.7× |
| 44.8 万上下文解码 | 168.8 tok/s | 71.4 | 2.4× |
| 1M 档 | **可跑** | 不可行（内存不足） | — |

### 7.3 质量抽样 <a id="bench-quality"></a>

- 通用中文长文（1200 字高铁介绍）：结构完整、无重复退化。
- 89.6 万 token 重复文本：准确概括主题，并主动指出「原文除首句外均为完全重复、无新增信息」——说明 1M 长度下未出现明显的外推失真。
- 读图（`mmproj-BF16`，CPU 读图）：对一张含文字与三角形的测试图，正确读出「测试图片：三角形 + 数字 7391」并描述颜色。

> 读图这支**对 GGUF 构建可用**；旧的 `.strata` Balanced 明确不支持（引擎报「cannot read pictures yet」）。

## 8. 调优 <a id="tune"></a>

### 8.1 流程与硬前提 <a id="tune-flow"></a>

```powershell
strata launch --stop            # 必须先停服务！否则两个引擎抢内存，报 pinning RAM failed
Start-Sleep -Seconds 4
strata tune auto "$env:LOCALAPPDATA\Strata\launch\ud-256k.json" --allow-small-differences --plan
strata tune auto "$env:LOCALAPPDATA\Strata\launch\ud-256k.json" --allow-small-differences --mode quick --goal speed --name '本机-ud-256k-调优'
strata presets apply '本机-ud-256k-调优'
strata presets undo <编号>       # 回退
```

### 8.2 本次结论：只采纳「加大预填块」，其余全否 <a id="tune-result"></a>

| 候选 | 解码比值 | 结论 |
| --- | ---: | --- |
| 加大预填块（`--prefill auto:32768`） | 1.09（工具自报） | **采纳**（但见下） |
| 对话记忆更多进显存（`--kv-resident 65536`） | **0.87** | 丢弃，慢 13.4% |
| 更频繁重排专家缓存 | 0.98 | 不采纳 |
| 更快淘汰旧专家 | **0.80** | 丢弃，慢 19.9% |
| 压缩投机窗口到 3 | 0.99 | 不采纳 |

**两条要记住的经验**：

1. **调优自报的收益要自己复核。** 它报「+9%」，但我用同一句话三轮对照实测是 216.8 对 224.3 tok/s，**反而慢 3.4%**——它只跑了 2 对样本，噪声范围就有 1.7%，把一次波动当成了收益。
2. **这个参数真正的收益在长提示词上，短提示词看不出来。** 按提示词长度分开测才看清：

| 提示词 | 预填 4096 | 预填 32768 |
| --- | ---: | ---: |
| 19K token | 7,502 / 7,824 | 7,657 / 7,906（±1%，噪声） |
| 60K token | 7,932 | **8,373（+5.6%）** |

所以最终保留 `--prefill 32768`（挂 `本机-ud-256k-调优` 预设），解码的 -2.4% 在噪声内、长文预填实打实更快，符合「长上下文优先」的用途。

**另一条被实测坐实的取舍**：对话记忆（KV）留在内存、显存全给专家，是最快的组合——往显存挪 64 GB 窗口直接掉 13%。

## 9. OpenCode 接入 <a id="opencode"></a>

配置文件 `%USERPROFILE%\.config\opencode\opencode.json`（含 API Key，不入库），提供方 `strata`：

| 条目 | 上下文上限 | 输入 | 说明 |
| --- | ---: | --- | --- |
| `qwen4-35b-a3b-ud-iq4_xs` | 262144 | 文本 + 图 | **全局默认** |
| `qwen4-35b-a3b-sc117-256k` | 262144 | 文本 + 图 | 去审查 SC117 Balanced-v3；服务端先用 `sc117-256k` 档位启动 |
| `qwen4-35b-a3b-heretic-256k` | 262144 | 文本 | 去审查 Heretic-v3 UD-IQ4_XS；服务端先用 `heretic-256k` 档位启动 |
| `qwen4-35b-a3b-ud-512k` | 524288 | 文本 + 图 | 需先把服务端切到 512K |
| `qwen4-35b-a3b-ud-1m` | 1048576 | 文本 + 图 | 需先把服务端切到 1M |
| `qwen4-35b-a3b-balanced` | 262144 | 文本 | 旧 `.strata` 构建，保留对照，选中前需切回该构建启动 |
| `strata-mjw/*`（3 条） | 128K/256K/512K | 文本 | 指向 mjw `192.168.0.114:8085`，与本文无关 |

**重要口径**：服务端**不校验模型名**（实测连「完全不存在」都返回 200），所以三个条目的名字只是**标签**。真正的上下文由服务端启动时的 `--context` 决定：

- 服务端在 256K 时选 1M 条目，**不会**自动变成 1M，超 262144 的请求会失败；
- 固定顺序：**先切服务端档位 → 再在客户端选对应条目**。

思考强度由 `settings.reasoningEffort` 决定（默认 `medium`），可用变体 `#none` / `#low` 覆盖；`reasoningEffort` 属模型 `settings`，不写在 `capabilities` 里。

> 首次接入可让 Strata 自己生成对照配置：`strata connect opencode`（只打印）与 `strata connect opencode --check`（发一次提示词 + 一次工具调用自检，本次两项均 PASS）。注意它会写顶层 `model` 字段把全局默认换成本地模型，**不要直接 `--write`**，手工合并更稳，且能保住已有的 `strata-mjw` 条目。

## 10. 排障 <a id="trouble"></a>

| 现象 | 原因与处理 |
| --- | --- |
| 下载后报「does not match the pinned SHA-256」，文件被改名 `.bad` | 用了魔搭 **master**（已被改写）。按 §5.2 用提交号 `918b8a1ec8b4` 重下 |
| 下载速度只有 0.1 MB/s 且源是 `hf-mirror.com` | 安装没带 `--source modelscope`，`auto` 选了 Hugging Face 镜像。重跑并显式指定源 |
| 调优报 `pinning … MiB of RAM failed` | 服务没停，两个引擎抢内存。先 `strata launch --stop` 并等内存释放 |
| 启动报 `The helper program that runs this model stopped by itself` | 多为上一档引擎未退干净（尤其从 1M 切回）。等 3～5 秒或加 `--restart` 重试 |
| `Already serving these choices; nothing was restarted` 但端口不通 | 陈旧进程记录。先 `strata launch --stop`（可能报 `server_stop_failed`，无妨）再 `--restart` 起 |
| 选 512K/1M 条目却仍报上下文超限 | 服务端还是 256K。先切服务端档位（§6），再选客户端条目 |
| 1M 档「能跑但慢很多」 | 正常：专家槽 8121 → 6218、命中率 0.98 → 0.83。要速度回 256K，要长度忍这个代价 |
| 想临时看状态 | `strata monitor --url http://127.0.0.1:8080`、`strata logs --follow`、`curl http://127.0.0.1:8080/metrics` |
| 组件还在 C 盘 | 设用户级 `STRATA_COMPONENTS_DIR`，把 `%LOCALAPPDATA%\Strata\components` 整体搬过去；配置里用 `component:strata-q4-lite` 相对标识，搬家安全 |

## 11. 相关文档 <a id="related"></a>

- 《[Strata 部署使用说明（Linux / mjw）](../../开发服务器/linux/Strata部署使用说明.md)》：8 GB 显存档的部署、128K～512K 切档脚本与预热/swap 口径
- 《[Seppia 本机部署使用说明](Seppia本机部署使用说明.md)》：同机互斥的另一套本机推理服务（Seppia 0.8.5 + DFlash2，含基础模型三档与去审查 Heretic-v3 两档，默认 `heretic-512k`）
- 《[开发机部署使用说明总览](开发机部署使用说明总览.md)》：Windows 侧设施清单与路径速查
- 《[opencode 部署使用说明](opencode部署使用说明.md)》：客户端安装与 MCP / 插件登记
- 《本地资源》：本机 IP、账号与 API Key（已 gitignore，不入库）

# Seppia 本机部署使用说明（Windows / RTX 4090）

> mjpc Windows 侧本地推理服务：Seppia 0.8.5（cu134）+ Qwen4-35B-A3B（UD-IQ4_XS + DFlash2 混合草稿）· 1M 默认 / 256K · 512K 可选

[文档首页](../../../文档首页.md) › [资料](../../) › 开发机 › windows › Seppia 本机部署使用说明　|　[另见：windows 侧总览 →](开发机部署使用说明总览.md)　[Strata 本机部署使用说明 →](Strata本机部署使用说明.md)

## 1. 定位与适用范围 <a id="intro"></a>

本文记录在 **mjpc（Windows 11 侧，RTX 4090 24 GB / 64 GB 内存 / i7-13700K）** 上用 Seppia 跑 Qwen4-35B-A3B 的完整过程：装在哪、模型怎么复用 Strata、三档上下文怎么切、实测数据与踩过的坑。

与同机另一套推理服务的关系：

- **Strata**（见《[Strata 本机部署使用说明](Strata本机部署使用说明.md)》）与本机 Seppia **共用同一张 RTX 4090，二者互斥**：同一时间只跑一套 35B 模型。两边的本机启动脚本都做了「启动前先停掉对方」的清理，不能也不应同时启动。
- **Seppia 的特点**：单二进制 C++20/CUDA 引擎，不依赖 Python / PyTorch 运行时；直接以 GGUF 分片加载，支持 `--drafter hybrid`（DFlash2 + Suffix）投机解码、读图投影、弹性专家缓存、Host / NVMe 停泊 KV。
- 本文的**默认档位是 1M**（用户拍板「日常默认 1M 拉满」）；256K / 512K 三档全部保留，作为提速或长文档档位。

边界：

- 只覆盖单卡 4090 跑 Qwen4-35B-A3B 这一档；多卡与其它模型见 Seppia 官方文档。
- 服务只监听 `127.0.0.1:8003`，不对外、无鉴权，不需要 API Key。
- 引擎安装在 `D:\Seppia`；模型权重通过硬链接复用 `D:\Strata\Models`，只额外占用 DFlash2 与引擎本身的磁盘空间（约 **2.1 GiB**，不含运行时增长的 KV 停泊文件）。
- 引擎许可为 BUSL-1.1（营收 / 融资低于 100 万美元免费，4 年后转 Apache-2.0），启动横幅会打印该提示。

## 2. 版本矩阵 <a id="versions"></a>

| 组件 | 版本 | 位置 / 说明 |
| --- | --- | --- |
| 系统 | Windows 11 专业版 26H2 | 与总览一致 |
| 显卡驱动 | 610.88（CUDA UMD 13.x） | 4090 归属 `sm_89`；Seppia 0.8.5 的 cu134 构建运行正常 |
| Seppia 引擎 | **v0.8.5**（`seppia-windows-x86_64-cu134.zip`） | `D:\Seppia\bin\seppia.exe`，`D:\Seppia\bin` 已加入用户 PATH；`seppia --version` 输出 `seppia v0.8.5` |
| 引擎包校验 | 844,055,908 字节；SHA-256 `748fc9b5ef6c90335a00051b6822121424b1955434fba996410ffbba1c60ba1f6` | 与官方 `SHA256SUMS` 一致 |
| 主模型 | **Qwen4-35B-A3B UD-IQ4_XS**（Unsloth GGUF，2 分片） | `D:\Seppia\Models\qwen4-35b-a3b\`，硬链接自 Strata 模型目录；分片 1 19.11 GiB + 分片 2 10.73 GiB（含查表层 / PLE） |
| 读图投影 | `mmproj-BF16.gguf`（0.84 GiB） | 与主权重同目录，硬链接自 Strata；供 `vision=resident` 使用 |
| 草稿模型 | **RadixArk/Qwen4-35B-A3B-Dflash2**（BF16，395,158,784 参数，5 层） | `D:\Seppia\Models\Qwen4-35B-A3B-DFlash2\`；`model.safetensors` 790,326,352 字节，SHA-256 `50dd263ecee4e8e8ec26c1a7c3d3b9630450305483c35cad2f4b60cb7ad3dc9d` |
| 原生上下文 | **1,048,576 token** | 与模型 `max_position_embeddings` 一致；`--ctx 1048576` 的显存规划为 `FEASIBLE` |
| 客户端 | OpenCode CLI 2.5.0 | 通过 `providers.seppia` 接入 `http://127.0.0.1:8003/v1`，不改全局默认模型 |

## 3. 目录与体积 <a id="layout"></a>

```text
D:\Seppia\
├── bin\                                  # 解压后约 1.23 GiB
│   ├── seppia.exe                        # 826 MB，v0.8.5 主程序
│   ├── cublasLt64_13.dll                 # 493 MB，CUDA 13 运行库
│   └── cudart64_13.dll                   # 0.5 MB，CUDA 13 运行库
├── Models\
│   ├── qwen4-35b-a3b\                    # 主模型目录（逻辑 30.7 GiB，硬链接不额外占盘）
│   │   ├── Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf   # 20,516,282,464 字节（19.11 GiB），硬链接
│   │   ├── Qwen4-35B-A3B-UD-IQ4_XS-00002-of-00002.gguf   # 11,520,258,240 字节（10.73 GiB），硬链接自 Strata 的 Q4_K_XL 第二分片
│   │   └── mmproj-BF16.gguf              # 902,822,144 字节（0.84 GiB），读图投影，硬链接
│   └── Qwen4-35B-A3B-DFlash2\            # 草稿模型，约 754 MiB（独立占盘）
│       ├── model.safetensors             # 790,326,352 字节
│       ├── config.json
│       ├── configuration.json
│       ├── README.md
│       └── LICENSE
├── kv\                                   # KV 停泊与预热缓存
│   ├── .seppia.lock                      # 运行锁（0 字节）
│   └── 39a938638cc6dd7f_568d5239b1bc1e98.warm.kv   # warmup 生成，168.2 MiB（1M 档指纹）
├── logs\
│   ├── serve-256k.out.log / serve-256k.err.log   # 本机启动脚本按档位写入
│   ├── serve-512k.out.log / serve-512k.err.log
│   ├── serve-1m.out.log / serve-1m.err.log
│   └── warmup.log                        # seppia warmup 输出
├── LICENSE
└── THIRD_PARTY_NOTICES.txt
```

体积口径：

- `D:\Seppia` 逻辑总大小约 **32.8 GiB**（模型硬链接按完整大小统计）。
- 实际新增占盘：`bin` 约 1.23 GiB + DFlash2 约 0.74 GiB + 初始 `kv` 0.16 GiB ≈ **2.1 GiB**；主模型三分文件与 `D:\Strata\Models\models\qwen4-35b-a3b\` 指向同一批磁盘块，不重复占用。
- 运行时 `D:\Seppia\kv` 会随长上下文停泊增长（`--kv-disk-budget 16gb` 封顶），可在停服务后清理非 `.warm.kv` 的停泊文件。

## 4. 关键口径 <a id="building"></a>

### 4.1 模型分片：硬链接也必须凑齐「第二分片」 <a id="shards"></a>

Seppia 对双分片 GGUF 的查找规则是**按文件名**找同目录的 `...-00001-of-00002.gguf` 与 `...-00002-of-00002.gguf`。本次只把 Strata 的两个分片硬链接到 Seppia 目录还不够：

- Strata 目录里的第二分片原名是 `Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf`；
- 因此新建硬链接时必须把**目标文件名**改成 Seppia 期望的 `Qwen4-35B-A3B-UD-IQ4_XS-00002-of-00002.gguf`；
- 内容 SHA-256 校验一致（`419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4`）。

不需要把查表层单独链接成 `Qwen4-35B-A3B-PLE-Q4.gguf`，也不需要传 `--ple-path`；Seppia 从第二分片读取 PLE。误建的那个独立 PLE 硬链接已移除。

### 4.2 默认运行参数 <a id="defaults"></a>

不传 `--ple-path` / `--quant` 时，4090 上实测默认生效：

| 项 | 实测值 |
| --- | --- |
| 权重 | `dense=q5_k`，`expert=iq4_xs/q4_k` |
| KV | `kv=fp8`，预填块 `prefill_chunk_tokens=4096` |
| PLE / 嵌入 | `embed_host`（Pinned Host RAM 中，约 16.70 GiB host + 10.73 GiB UVA pinned） |
| 视觉 | `vision=resident`（`mmproj-BF16.gguf`） |
| 草稿 | `--drafter hybrid` → 日志标签 `Tree-DFlash2 (int8 \| T<=16 user) + Suffix` |
| KV 停泊 | `--kv-disk D:\Seppia\kv --kv-disk-budget 16gb` |

> 官方 README 对 3090/4090 还提到可试 `kv=int8`；本次保持默认 `kv=fp8` 未做量化对照，不把未实测的组合写进结论。

### 4.3 与 Strata 互斥 <a id="mutex"></a>

Seppia 与 Strata 各自的启动脚本已互相检测：

- **启动 Seppia 前**：若发现 `strata.exe` / `strata-vision.exe` 或 `127.0.0.1:8080` 在监听，先调用 Strata 的 `本机启动.py --stop`，再兜底 `taskkill` 残留进程；
- **启动 Strata 前**：若发现 `seppia.exe`，先 `taskkill /PID … /T /F` 并等待退出；
- 两边的 `--stop` 都**只停自己**，不会顺手停掉对方。

## 5. 安装步骤 <a id="install"></a>

```mermaid
flowchart TD
    A["校验并解压 seppia-windows-x86_64-cu134.zip<br/>到 D:\Seppia + bin 加入用户 PATH"] --> B["主模型两分片 + mmproj<br/>硬链接自 D:\Strata\Models"]
    B --> C["下载 DFlash2 草稿模型<br/>到 Models\Qwen4-35B-A3B-DFlash2"]
    C --> D["seppia doctor 核对识别结果"]
    D --> E["seppia plan 核对 1M 显存规划"]
    E --> F["停服务后跑 seppia warmup<br/>生成 .warm.kv 前缀"]
    F --> G["本机启动脚本 1m 启动"]
    G --> H["OpenCode 新增 seppia 提供方<br/>建四个桌面快捷方式"]
```

### 5.1 引擎（cu134 构建） <a id="install-engine"></a>

从 Seppia 官方发布页取 `v0.8.5` 的 Windows CUDA 13.4 包 `seppia-windows-x86_64-cu134.zip`；国内直连 GitHub 慢时按工作区约定走 `ghfast.top` 前缀：

```powershell
$zip = "$env:TEMP\seppia-windows-x86_64-cu134.zip"
curl.exe -L -o $zip "https://ghfast.top/https://github.com/sfumato-ai/seppia/releases/download/v0.8.5/seppia-windows-x86_64-cu134.zip"
(Get-FileHash $zip -Algorithm SHA256).Hash.ToLower()
# 期望：748fc9b5ef6c90335a00051b6822121424b1955434fba996410ffbba1c60ba1f6

New-Item -ItemType Directory -Force D:\Seppia | Out-Null
Expand-Archive $zip -DestinationPath D:\Seppia -Force
New-Item -ItemType Directory -Force D:\Seppia\Models, D:\Seppia\logs, D:\Seppia\kv | Out-Null

# 把 D:\Seppia\bin 加入用户 PATH（只需执行一次；已存在则跳过）
$userPath = [Environment]::GetEnvironmentVariable('Path', 'User')
if ($userPath -notlike '*D:\Seppia\bin*') {
  [Environment]::SetEnvironmentVariable('Path', ($userPath.TrimEnd(';') + ';D:\Seppia\bin'), 'User')
}
```

新开一个终端后确认：

```powershell
seppia --version      # seppia v0.8.5
```

> 注意：只下 cu134 对应 Windows 包；旧驱动或不匹配的 CUDA 构建可能无法初始化，本机 610.88 驱动实测可用。

### 5.2 主模型与读图投影（硬链接复用 Strata） <a id="install-model"></a>

先确认 `D:\Strata\Models\models\qwen4-35b-a3b\` 下已有 Strata 的三件文件，再用 `mklink /H`（硬链接，同盘才行）：

```powershell
$strata = 'D:\Strata\Models\models\qwen4-35b-a3b'
$seppia = 'D:\Seppia\Models\qwen4-35b-a3b'
New-Item -ItemType Directory -Force $seppia | Out-Null

cmd /c mklink /H "$seppia\Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf" "$strata\Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf"
cmd /c mklink /H "$seppia\Qwen4-35B-A3B-UD-IQ4_XS-00002-of-00002.gguf" "$strata\Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf"
cmd /c mklink /H "$seppia\mmproj-BF16.gguf" "$strata\mmproj-BF16.gguf"
```

检查硬链接关系与文件大小（`fsutil hardlink list <路径>`）：

- `...-00001-of-00002.gguf`：20,516,282,464 字节（19.11 GiB）；
- `...-00002-of-00002.gguf`：11,520,258,240 字节（10.73 GiB），源自 Strata 的 `...-UD-Q4_K_XL-00002-of-00002.gguf`；
- `mmproj-BF16.gguf`：902,822,144 字节（0.84 GiB）。

不要修改 `D:\Strata\Models\models\qwen4-35b-a3b\` 里的原文件；也不要把第二分片复制成小文件 / 破坏硬链接。

### 5.3 DFlash2 草稿模型 <a id="install-drafter"></a>

从魔搭 ModelScope 的 `RadixArk/Qwen4-35B-A3B-Dflash2` 取完整目录，放到 `D:\Seppia\Models\Qwen4-35B-A3B-DFlash2\`：

```text
config.json
configuration.json
LICENSE
README.md
model.safetensors        # 790,326,352 字节，SHA-256 50dd263ecee4e8e8ec26c1a7c3d3b9630450305483c35cad2f4b60cb7ad3dc9d
```

校验：

```powershell
Get-ChildItem 'D:\Seppia\Models\Qwen4-35B-A3B-DFlash2' | Select-Object Name, Length
(Get-FileHash 'D:\Seppia\Models\Qwen4-35B-A3B-DFlash2\model.safetensors' -Algorithm SHA256).Hash.ToLower()
```

### 5.4 识别与显存规划验证 <a id="install-verify"></a>

```powershell
seppia doctor 'D:\Seppia\Models\qwen4-35b-a3b\Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf'
```

关键行应为：

```text
model       ...\Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf [qwen4 | gguf] | mtp=native | dflash2=Qwen4-35B-A3B-DFlash2 | mmproj=mmproj-BF16.gguf
```

`doctor` 同时显示 `gpu RTX 4090 (sm_89) | supported`、`build CUDA 13.4`、`kv disk writable` 等。显存规划验证：

```powershell
seppia plan 'D:\Seppia\Models\qwen4-35b-a3b\Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf' `
  --drafter hybrid --drafter-path 'D:\Seppia\Models\Qwen4-35B-A3B-DFlash2' --ctx 1048576
# 期望看到：GPU Memory Plan: FEASIBLE
```

## 6. 三档上下文与本机启动 <a id="tiers"></a>

### 6.1 档位与默认值 <a id="tiers-default"></a>

`本机启动.py` 支持三档，**不传参数默认 `1m`**（用户拍板日常默认 1M）：

| 档位 | `--ctx` | 启动脚本缺省 | 桌面快捷方式 | 用途 | 空闲专家槽 | 短提示解码 |
| --- | ---: | --- | --- | --- | ---: | ---: |
| `256k` | 262144 | 否 | `Seppia 256K 日常` | 提速：短对话、写代码 | 256/256 | 195.5 tok/s |
| `512k` | 524288 | 否 | `Seppia 512K 长文档` | 一次读几十万字文档 | 256/256 | 216.7 tok/s |
| `1m` | 1048576 | **是** | `Seppia 1M 整库` | 整库审查、超长任务 | 64/64 | 114.8 tok/s |

> 256K 和 512K 空闲时都能把专家槽填满到 256 个，短提示解码都在 200 tok/s 上下（两组独立样本有约 ±10% 波动，不代表 512K 天生更快）；1M 因为要预留大段 KV，启动时只保留 64 个专家槽，短提示解码降到约 115 tok/s。三档的 `--ctx` 都必须与 `GET /v1/models` 的 `max_model_len` 完全相等才算切档成功。

### 6.2 启动参数 <a id="tiers-args"></a>

实际等价命令（脚本内部以隐藏窗口后台执行并重定向日志）：

```powershell
seppia serve "D:\Seppia\Models\qwen4-35b-a3b\Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf" `
  --drafter hybrid `
  --drafter-path "D:\Seppia\Models\Qwen4-35B-A3B-DFlash2" `
  --ctx 1048576 `
  --host 127.0.0.1 --port 8003 `
  --kv-disk "D:\Seppia\kv" --kv-disk-budget 16gb
```

要点：

- `--ctx` 按档位替换为 `262144` / `524288` / `1048576`；
- **不要**额外传 `--ple-path` 或 `--quant`，默认量化已在 4090 上实测可用；
- 服务只绑定 `127.0.0.1:8003`，不暴露局域网、无鉴权；
- `--kv-disk` 打开 NVMe 停泊；`--kv-disk-budget 16gb` 把磁盘停泊封顶在 16 GiB；
- 日志固定落 `D:\Seppia\logs\serve-<档位>.out.log` 与 `.err.log`，便于排障。

### 6.3 桌面快捷方式与本机启动脚本 <a id="shortcuts"></a>

四个桌面快捷方式均指向同一个脚本：

| 快捷方式 | 传给脚本的参数 | 作用 |
| --- | --- | --- |
| `Seppia 256K 日常` | `256k` | 切到 256K（最快档） |
| `Seppia 512K 长文档` | `512k` | 切到 512K |
| `Seppia 1M 整库` | `1m` | 切到 1M（脚本缺省档） |
| `Seppia 停止` | `--stop` | 只停 Seppia 并释放显存 / 内存 |

实现位置（仓内约定：Python 单一实现 + 薄包装）：

```text
bms/scripts/tools/seppia/
├── 本机启动.py      # 逻辑全在这里
└── 本机启动.bat     # 薄包装：chcp 65001 → 转调 .py → pause 留住窗口
```

- 双击 `本机启动.bat` 后可直接回车（默认 `1m`），或输入 `256k` / `512k` / `1m` / `stop`（也接受 `--stop`）；
- 命令行等价调用：

```powershell
python3 scripts/tools/seppia/本机启动.py 1m       # 默认档，可省略参数
python3 scripts/tools/seppia/本机启动.py 256k
python3 scripts/tools/seppia/本机启动.py 512k
python3 scripts/tools/seppia/本机启动.py --stop   # 只停 Seppia
```

脚本的五个步骤：

| 步骤 | 动作 | 防的是什么 |
| --- | --- | --- |
| `[1/5]` | 停掉互斥的 Strata：检测 `strata.exe` / `strata-vision.exe` 或 `127.0.0.1:8080`，有则调用 Strata 的 `本机启动.py --stop`，等 30 秒并强杀残留 | 两套 35B 模型同时抢 4090 与 64 GB 内存 |
| `[2/5]` | 停旧 Seppia：列出 `seppia.exe`，`taskkill /T /F`，轮询等进程真正退出，超时再强杀 | 旧进程未退干净，显存不足导致专家缓存填充失败 |
| `[3/5]` | 等可用物理内存 ≥ 20 GiB（`--min-free-gb` 可调，`--memory-timeout` 默认 90 秒）；超时仍继续尝试 | Host 侧还要固定 16.7 GiB 专家缓存，内存不够会加载失败或变慢 |
| `[4/5]` | 隐藏窗口启动 `seppia serve`，轮询 `/v1/models` 直到 `state=ready` 且 `max_model_len` 等于目标档位（`--launch-timeout` 默认 300 秒）；异常退出则打印日志末尾 | 只看端口不看模型状态会误判旧进程 / 未就绪 |
| `[5/5]` | 再回读 `/v1/models` 与 `/v1/stats`，打印量化、专家槽、KV 长度、加载耗时、草稿标签、显存/内存、预热文件数 | 确认档位与运行状态真的生效 |

路径可用环境变量覆盖：`SEPPIA_CLI`、`SEPPIA_HOME`、`SEPPIA_MODEL_DIR`、`SEPPIA_DRAFTER_DIR`、`SEPPIA_KV_DIR`。

> `.bat` 必须用 CRLF 换行：cmd 遇到裸 LF 的多行块会吃掉行首字符并报 `'xxx' is not recognized`。仓根 `.gitattributes` 已声明 `*.bat text eol=crlf`。

**互斥实测（2026-12-26）**：

1. Seppia 512K 运行中，执行 Strata `本机启动.py 256k`：自动结束 `seppia.exe`，约 44 秒后 Strata 256K 就绪，8003 端口消失、8080 监听；
2. Strata 256K 运行中，执行 Seppia `本机启动.py 1m`：先打印 Strata 停止脚本输出并确认 `Stopped ud-256k`，约 21 秒后 Seppia 1M 就绪，8003 监听、8080 消失。

### 6.4 预热前缀（`seppia warmup`） <a id="warmup"></a>

先停服务并清空旧停泊缓存（保留空目录），再以与 1M 服务**完全一致**的引擎参数预热：

```powershell
python3 scripts/tools/seppia/本机启动.py --stop
# 清理旧的非 .warm.kv 停泊文件（可选）
seppia warmup "D:\Seppia\Models\qwen4-35b-a3b\Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf" `
  --drafter hybrid --drafter-path "D:\Seppia\Models\Qwen4-35B-A3B-DFlash2" `
  --ctx 1048576 --kv-disk "D:\Seppia\kv" --kv-disk-budget 16gb `
  --preset opencode
```

实测输出：

```text
warmup: opencode  10275 tokens  12 tools  prefix 71041bc11e898185
warmup: prefilled 10275 tokens in 2.44 s (4216 tok/s)
warmup: fingerprint model 4e3f72fc7a04355c  policy 3c07ea755651f993  edit 0000000000000000  drafter a64cc208e8c6e4b0  kv fp8
warmup: parked D:\Seppia\kv (0.0 MiB)
```

- v0.8.5 的 `parked ... (0.0 MiB)` 是**显示问题**：实际生成了 `D:\Seppia\kv\39a938638cc6dd7f_568d5239b1bc1e98.warm.kv`，大小 **176,336,156 字节（168.2 MiB）**；完整输出在 `D:\Seppia\logs\warmup.log`。
- 服务以同样的 `--ctx 1048576` 等参数启动时，`/v1/stats` 与启动脚本能识别到 1 个预热文件（168.2 MiB）。
- **实测口径提醒**：本机 OpenCode 2.5.0 的真实首轮请求是 **14,281 prompt tokens**（带当前工具/系统提示），与内置 `opencode` 预设的 10,275-token 前缀不一致，实测 `reuse=none`、`reused_tokens=0`，没有命中该 warm 文件。因此当前保留预热文件但不把它算作已获得的提速；若要让首轮真正命中，需先停服务，再用真实请求 JSON 走 `seppia warmup --messages <请求.json>` 重新预热（参数与档位保持一致），并用 `/v1/stats` 的 `last_request.reuse` / `reused_tokens` 验证。
- `warmup` 需要独占 GPU，**必须先停服务**；换档或改了引擎参数后指纹不再匹配，需按目标档位重新预热。

## 7. 实测数据 <a id="bench"></a>

测试口径：本机启动脚本以默认参数启动（`dense=q5_k`、`expert=iq4_xs/q4_k`、`kv=fp8`、`prefill_chunk=4096`、`embed_host`、`vision=resident`、`--drafter hybrid`），端口 8003；短提示为 5 轮中文写作（约 500 字、`max_tokens=600`、`reasoning_effort=none`、温度 0.3）；长上下文用同一段江南水乡素材按目标长度拼接，先用 1 token 请求测预填，再追加指令测 128-token 上限的解码，`cache_n` 验证前缀复用。预热文件存在但不计为命中（见 §6.4）。

### 7.1 解码与预填 <a id="bench-decode"></a>

短提示解码（5 轮中位，括号内为各轮范围）：

| 档位 | 短提示解码中位 | 各轮 tok/s | 说明 |
| --- | ---: | --- | --- |
| 256K | **195.5 tok/s** | 165.5 / 183.9 / 211.1 / 216.8 / 195.5 | 256 个专家槽，首轮略慢 |
| 512K | **216.7 tok/s** | 204.8 / 209.1 / 220.7 / 216.7 / 226.8 | 256 个专家槽（脚本清理后实测）；若启动时受显存压力回落到 64 槽，会降到约 114 tok/s |
| 1M | **114.8 tok/s** | 106.5 / 117.6 / 114.8 / 117.9 / 113.5 | 仅 64 个专家槽，明显慢于 256K/512K |

长上下文预填与上下文内解码：

| 档位 | 目标长度 | 实测 prompt_tokens | 预填 tok/s | 预填耗时 | 上下文解码 tok/s | `cache_n` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 256K | 19K | 19,130 | 12,564.5 | 1.54 s | 146.2 | 19,120 |
| 256K | 60K | 60,187 | 14,209.6 | 4.26 s | 91.9 | 60,176 |
| 256K | 200K | 200,382 | 12,904.7 | 15.59 s | 101.7 | 200,368 |
| 512K | 60K | 60,187 | 17,089.2 | 3.54 s | 228.5 | 60,176 |
| 512K | 300K | 300,515 | 12,632.0 | 23.86 s | 185.0 | 300,496 |
| 512K | 500K | 500,785 | 10,996.3 | 45.68 s | 148.8 | 500,768 |
| 1M | 60K | 60,185 | 7,267.5 | 8.32 s | 75.8 | 60,176 |
| 1M | 300K | 300,513 | 6,755.4 | 44.55 s | 89.4 | 300,496 |
| 1M | 700K | 701,056 | 6,861.9 | 102.30 s | 89.0 | 701,040 |
| 1M | 950K | 951,362 | 6,175.4 | 154.26 s | 95.1 | 951,344 |

观察：

- **预填**：256K/512K 在中等长度能到 12k～17k tok/s；1M 因为只用 64 个专家槽并要管理更多 KV，预填降到约 6k～7k tok/s，95 万 token 预填约 2.5 分钟。
- **512K 的专家槽会动态变化**：启动空闲时填满 256/256，长提示词让 KV 增长后，脚本实测末端掉到 **182/256**，同时出现 Host 停泊 3.06 GiB + NVMe 停泊 9.55 GiB，上下文解码从 228.5 降到 148.8 tok/s。
- **1M 始终只有 64/64**：启动即受 KV 预留约束，靠 Host 3.06 GiB + NVMe 9.56 GiB 停泊撑住 95 万 token，解码约 75～95 tok/s，不 OOM。
- **启动清理很重要**：早先测试在上一档显存/内存未完全释放时启动 512K，日志出现 `expert_fill_pressure(... retained the prepared cache)`，专家槽停在 64/256，短解码只有 114.3 tok/s；用本机启动脚本等旧进程退出、可用内存 ≥20 GiB 后启动，稳定填满 256/256，短解码回到 216.7 tok/s。

### 7.2 显存与内存占用 <a id="bench-memory"></a>

| 档位 | ready 耗时 | 空闲显存（`/v1/stats`） | 空闲专家槽 | 长文末端显存 | 末端专家槽 | Host 停泊 | NVMe 停泊 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 256K（200K 后） | 24.3 s | 23.51 GiB | 256/256 | 23.89 GiB | 229/256 | 4.06 GiB | 0 |
| 512K（500K 后） | 25.1 s | 23.47 GiB | 256/256 | 23.86 GiB | 182/256 | 3.06 GiB | 9.55 GiB |
| 1M（950K 后） | 21.9 s | 11.04 GiB | 64/64 | 21.02 GiB | 64/64 | 3.06 GiB | 9.56 GiB |

补充：`nvidia-smi` 观察 256K 满槽时整卡占用约 24,564 MiB（接近 24 GiB 上限）；1M 空闲约 11,117 MiB，950K prompt 后约 20,900 MiB。系统内存（64 GB）空闲占用约 38.6～39.1 GiB，长文后约 41.7～43.3 GiB。**1M 并不比 256K/512K 更占显存，代价在专家槽数量和预填速度上**。

### 7.3 读图实测 <a id="bench-vision"></a>

- 临时生成一张含文字「测试图片：三角形 + 数字 7391」和蓝色三角形的图片，在 256K 档发请求，耗时约 0.28 秒；
- 模型正确读出文字并说明三角形为蓝色（535 prompt tokens、24 completion tokens）；
- 说明 `mmproj-BF16.gguf` 与 `vision=resident` 生效，`/v1/models` 的 `input_modalities` 为 `["text","image"]`。

### 7.4 质量抽样 <a id="bench-quality"></a>

- 60K～950K 各档长上下文请求均能围绕水乡材料给出切题中文摘要，无格式损坏；
- 5 轮中文短写作均正常返回（无截断、无空响应）；
- 1M 的 95 万 token 输入能正常完成预填与解码，未见外推失真或服务崩溃；
- 本次不把官方 README 的 4090 峰值数据当作本机结论：官方表格使用另一套基准条件，本机实际数据以以上表格为准。

## 8. 调优与取舍 <a id="tune"></a>

1. **默认档位选 1M**：为「整库审查、超长任务」留满原生 1M；代价是短提示解码约 114.8 tok/s（256K/512K 约 200 tok/s），预填也慢约一半。需要速度时用桌面快捷方式切 256K 或 512K 即可，模型不重下。
2. **KV 停泊放 NVMe**：`--kv-disk D:\Seppia\kv --kv-disk-budget 16gb` 让长上下文溢出的 KV 停到 NVMe，而不是硬挤显存导致 OOM；本次 512K/1M 长文各约 9.55 GiB 停泊，在预算内。
3. **DFlash2 混合草稿**：`--drafter hybrid` 启用 `Tree-DFlash2 (int8) + Suffix`，单轮实测投机接受约 3.5～4.5 tokens/轮；未做关闭草稿的对照，保持启用。
4. **不要盲目加量化参数**：本机 4090 上默认 `dense=q5_k`、`expert=iq4_xs/q4_k`、`kv=fp8` 已能跑通三档与 95 万上下文；官方 README 建议的 `kv=int8` 或 `--vram-budget` / `--quant kv=seal2` 等组合本次未测，改动前需单独实测并回写本文。
5. **启动清理纪律**：切档或重启用脚本，不要手起第二个 `seppia.exe`；旧进程未退会让专家缓存填充失败，512K 会从 256 槽掉到 64 槽（速度腰斩）。启动脚本停 Strata、等退出、等内存三步就是为此。
6. **预热缓存的现状**：内置 `--preset opencode` 生成的前缀与当前 OpenCode 2.5.0 请求长度不一致，实测未命中；保留 `--kv-disk` 与预热文件不影响正确性，等需要时用真实请求重新 `warmup --messages` 验证即可。

## 9. OpenCode 接入 <a id="opencode"></a>

配置文件 `%USERPROFILE%\.config\opencode\opencode.json`（含其它提供方的密钥，不入库；改前先备份到本机临时目录）。本次只新增 `providers.seppia`，顶层的 `model` 与原有的 `strata`、`strata-mjw` 三块均未改动：

- 全局默认仍是 `strata/qwen4-35b-a3b-ud-iq4_xs`；
- 新提供方 `seppia` 指向 `http://127.0.0.1:8003/v1`，使用与 Strata 相同的 `openai-compatible` 包；本地无鉴权，`apiKey` 填任意非空字符串（配置中为 `seppia-local`）；
- 三个模型条目如下：

| 条目（`seppia/…`） | 上下文上限 | 输入 | 说明 |
| --- | ---: | --- | --- |
| `qwen4-35b-a3b-256k` | 262144 | 文本 + 图 | 服务端先启动 256K；带 `low` / `none` / `budget` 三个变体 |
| `qwen4-35b-a3b-512k` | 524288 | 文本 + 图 | 服务端先启动 512K；仅保留 `none` 变体 |
| `qwen4-35b-a3b-1m` | 1048576 | 文本 + 图 | 默认档，服务端先启动 1M；仅保留 `none` 变体 |

配置片段（结构与 `strata` 条目一致，`capabilities` 均声明 `tools` 与 `reasoning`，`compatibility.reasoningField = "reasoning_content"`）：

```json
{
  "providers": {
    "seppia": {
      "name": "Seppia（本机 · Qwen4-35B-A3B）",
      "package": "@opencode/ai/providers/openai-compatible",
      "settings": {
        "baseURL": "http://127.0.0.1:8003/v1",
        "apiKey": "seppia-local"
      },
      "models": {
        "qwen4-35b-a3b-256k": { "modelID": "qwen4-35b-a3b-256k", "limit": { "context": 262144 } },
        "qwen4-35b-a3b-512k": { "modelID": "qwen4-35b-a3b-512k", "limit": { "context": 524288 } },
        "qwen4-35b-a3b-1m": { "modelID": "qwen4-35b-a3b-1m", "limit": { "context": 1048576 } }
      }
    }
  }
}
```

> 上面片段只示意关键字段，实际条目的 `name`、`type`、`settings`、`compatibility`、`capabilities`、`variants` 已按 Strata 模板补齐，请直接使用本机配置文件，不要只用缩写片段覆盖整份配置。

**重要口径（与 Strata 相同）**：

- Seppia 服务端只有单模型（`id = qwen4-35b-a3b`），**不校验客户端传来的模型名**，会回退到该唯一模型；三个条目的名字只是**客户端标签**；
- 实际上下文由**服务端启动时的 `--ctx`** 决定。服务端在 256K 时选 1M 条目不会自动变成 1M；超长请求会按服务端上限被拒；
- 固定顺序：**先用桌面快捷方式或脚本切服务端档位 → 再在 OpenCode 选 `seppia/…` 对应条目**；
- 新增提供方后，已经打开的 OpenCode 窗口需要重启 / 重载配置才会出现在模型列表里；命令行新进程会直接读取新配置。

**实测验证**（服务端为 1M 档，预热文件已存在）：

```powershell
opencode run --model seppia/qwen4-35b-a3b-1m --archived --title "Seppia 接入验证" "请只回复这一句：Seppia 接入成功"
```

- 输出 `Seppia 接入成功`，退出码 0；
- `/v1/stats` 的 `last_request`：`prompt_tokens = 14281`，预填 3.56 s（约 4006 tok/s），解码 116.7 tok/s，生成 32 token，`reuse = "none"`、`reused_tokens = 0`；
- 请求日志显示走的是 `qwen4-35b-a3b` 唯一模型并正常运行；当前 OpenCode 2.5.0 请求未命中内置 `opencode` 预热前缀（见 §6.4）。

## 10. 排障 <a id="trouble"></a>

| 现象 | 原因与处理 |
| --- | --- |
| `doctor` 找不到第二分片或 DFlash2 / mmproj | 检查 `D:\Seppia\Models\qwen4-35b-a3b\` 是否按 §5.2 同时存在两个 `...-00001/00002-of-00002.gguf`（第二个必须用这个文件名）与 `mmproj-BF16.gguf`；DFlash2 目录名是否为 `Qwen4-35B-A3B-DFlash2` |
| 启动脚本提示缺少文件 | 用 `seppia doctor <主权重>` 核对；或用 `SEPPIA_CLI` / `SEPPIA_MODEL_DIR` / `SEPPIA_DRAFTER_DIR` 覆盖路径 |
| 启动超时，日志末尾报显存 / 内存不足 | 先确认没有 Strata 之外的其它程序占显存（ComfyUI 等）；跑 `python3 scripts/tools/seppia/本机启动.py --stop` 后重试；不要手起第二个 `seppia.exe` |
| 切到 512K 后短解码只有约 114 tok/s | 可能是旧进程未退导致专家缓存只填到 64/256（日志有 `expert_fill_pressure`）。用本机启动脚本重新启动，等旧进程退出且可用内存 ≥20 GiB 后应回到 256/256、约 200+ tok/s |
| 选 1M 条目却报上下文超限 | 服务端还在 256K/512K。先切服务端档位并确认 `/v1/models` 的 `max_model_len` 等于目标值，再在 OpenCode 选对应条目 |
| 1M 下短对话明显慢 | 正常：1M 启动只保留 64 个专家槽，短解码约 115 tok/s；需要聊天速度就切 256K/512K |
| OpenCode 列表里没有 `seppia` | 检查配置 JSON 是否合法、是否加在 `providers` 下；重启 OpenCode 窗口。可用 `opencode run --model seppia/qwen4-35b-a3b-1m ...` 新进程验证配置 |
| 首轮请求没有命中预热 | `/v1/stats` 看 `last_request.reuse` 与 `reused_tokens`；内置预设与当前 OpenCode 2.5.0 请求不一致时需停服务后用真实请求 `seppia warmup --messages <请求.json>` 重新预热，参数与档位保持一致 |
| `warmup` 显示 `parked ... (0.0 MiB)` | v0.8.5 显示问题；看 `D:\Seppia\kv\*.warm.kv` 是否生成（本次 176,336,156 字节），以及 `D:\Seppia\logs\warmup.log` |
| `warmup` 报错或抢占失败 | `warmup` 需要独占 GPU，先停服务（`本机启动.py --stop`）；换档 / 改参数后旧 warm 指纹不匹配，需重跑 |
| `D:\Seppia\kv` 越来越大 | 那是长上下文停泊的 KV 文件；停服务后删除非 `*.warm.kv` 的 `.kv` 文件即可，保留 `.warm.kv` 与 `.seppia.lock` 无妨 |
| `.bat` 双击闪退或报 `'xxx' is not recognized` | 确认文件是 CRLF 换行（仓内 `.gitattributes` 已声明）；在仓库内用 `python3 scripts/tools/seppia/本机启动.py <档位>` 验证逻辑 |
| 想临时看服务状态 | `Invoke-RestMethod http://127.0.0.1:8003/v1/models`、`Invoke-RestMethod http://127.0.0.1:8003/v1/stats`；日志在 `D:\Seppia\logs\serve-<档位>.err.log` |

## 11. 相关文档 <a id="related"></a>

- 《[Strata 本机部署使用说明](Strata本机部署使用说明.md)》：同机互斥的另一套推理服务、模型来源与硬链接出处
- 《[开发机部署使用说明总览](开发机部署使用说明总览.md)》：Windows 侧设施清单、路径速查与文档导航
- 《[opencode 部署使用说明](opencode部署使用说明.md)》：OpenCode 客户端安装、配置与 MCP / 插件登记
- 《本地资源》：本机路径、凭据与本机 IP（`../../../用户文档/本地资源.md`，已 gitignore，不入库）

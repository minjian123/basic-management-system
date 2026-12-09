# 开发服务器 CPU 调频（静音）部署使用说明

> mjbk CPU 三档调频（Intel pstate 频率上限 + RAPL 长时功耗上限）· 部署实录 · 2026-12-07

[文档首页](../../../文档首页.md) › [资料](../../工具/Ubuntu安装部署使用说明.md) › 开发服务器 CPU 调频（静音）部署使用说明　|　[同级：开发服务器部署使用说明总览 →](开发服务器部署使用说明总览.md)

## 1. 目的与适用范围 <a id="purpose"></a>

mjbk 是笔记本机型（机械革命 Z2，i7-8750H），跑测试 / 构建时 CPU 长时间满频，风扇噪音明显。
本文档记录在 Linux 下复刻「Windows 电源选项：最大处理器状态 95%」降噪效果的方案：
用 **Intel pstate 频率上限 + RAPL 长时功耗上限** 做三档可切换的调频，开机自动套用平衡档（日常噪音与性能折中），需要最安静时手动切静音档。

适用于：

- 需要安静环境（跑测试、开会、夜间）时压低风扇噪音；
- 临时需要满性能时切回性能档；
- 换机 / 重装后恢复调频配置。

### 1.1 为什么不能直接「设 95%」 <a id="why"></a>

Windows 的「最大处理器状态 95%」在 Intel 平台上并不是把频率精确压到 95%，而是**从 P-state 表里掉到「不睿频」档**——i7-8750H 就是从 4.1 GHz 掉到基频 2.2 GHz，所以风扇声音大降。
Linux 的 intel_pstate 没有「百分比」语义，只认具体频率上限 / 睿频开关 / 功耗上限；若只把上限设成 3.9 GHz（95%），全核本来就在 3.9 GHz 附近跑，噪音几乎不变。

因此本方案按「降噪」的真实目标设计：

- 静音档 = 关睿频（2.2 GHz）+ 长时功耗 25 W，对应 Windows 95% 的观感；
- 平衡档 = 3.0 GHz + 35 W；
- 性能档 = 出厂默认 4.1 GHz + 45 W。

## 2. 环境与硬件基线 <a id="env"></a>

| 项 | 值 |
| --- | --- |
| 主机 / 系统 | mjbk · Ubuntu 24.04.4 LTS（桌面版） |
| CPU | Intel Core i7-8750H（6 核 12 线程，基频 2.2 GHz，单核睿频 4.1 GHz，全核约 3.9 GHz） |
| 调频驱动 | intel_pstate（主动模式），governor `powersave` |
| 功耗接口 | RAPL `intel-rapl:0`（长时 PL1 45 W / 短时 PL2 65 W） |
| 电源服务 | power-profiles-daemon（当前 balanced） |
| 温度保护 | thermald |
| 风扇转速 | 系统未暴露转速传感器，本文以**满载功耗与包温**作为噪音的代理指标 |

占位符：`<mjbk-IP>` / `<SSH账号>` 取值见《[本地资源](../../../用户文档/本地资源.md)》与 mjbk 本机 `deploy/.env`。

## 3. 档位设计 <a id="profiles"></a>

| 档位 | 睿频 | 频率上限 | 长时功耗（PL1） | 能效偏好 | 用途 |
| --- | --- | --- | --- | --- | --- |
| `quiet` 静音 | 关 | 2.2 GHz | 25 W | power | 需要最安静时手动切换 |
| `balanced` 平衡 | 开 | 3.0 GHz | 35 W | balance_power | 开机默认，平时常驻 |
| `performance` 性能 | 开 | 4.1 GHz | 45 W | balance_performance | 出厂默认，重任务 |

短时功耗（PL2）保持出厂 65 W 不变。2026-12-07 实测（12 线程满载，3 秒均值）：

| 档位 | 实时频率 | 满载功耗 | 包温 |
| --- | --- | --- | --- |
| 静音 | 2.2 GHz | 17.4 W | 53 ℃ |
| 平衡 | 3.0 GHz | 30.4 W | 59 ℃ |
| 性能 | 3.9 GHz | 64.8 W | 77 ℃ |

静音档功耗不到性能档的三成、包温低 24 ℃，风扇噪音的下降幅度与此同向。

2026-12-08 加装外部散热器后复测（12 线程满载 180 秒取稳态值；性能档另做关闭散热器的对照）：

| 档位 | 实时频率 | 满载功耗 | 包温（加装散热器） | 包温（关闭散热器） |
| --- | --- | --- | --- | --- |
| 静音 | 2.2 GHz | 18 W | 56–58 ℃ | 未测 |
| 平衡 | 3.0 GHz | 32 W | 66–68 ℃ | 未测 |
| 性能 | 3.9 GHz | 64 W（短时）/ 45 W（长时） | 长时 73–74 ℃，峰值 80 ℃ | 长时 75–80 ℃，峰值 83 ℃ |

三档全程均未触发 100 ℃ 温度墙、也无过热降频；性能档前约 50 秒处于短时功耗 65 W，之后落回长时 45 W。加装散热器在 45 W 长时负载下约降 2–5 ℃——真正的瓶颈是 RAPL 长时功耗墙（45 W），不是散热能力。

同批测试用 EC 寄存器读出风扇转速（控制值 `0x3E`、转速 `0x48–0x49` 小端，需 `ec_sys` 只读模式）：

| 状态 | 风扇控制值 | 实际转速 |
| --- | --- | --- |
| 空闲（48 ℃） | 50 | 3262 RPM |
| 静音（55 ℃） | 56 | 6078 RPM |
| 平衡（66 ℃） | 65 | 7358 RPM |
| 性能（73 ℃） | 74 | 9150 RPM |

三档转速差约 3000 RPM，EC 自动调速正常；静音档 56 ℃ 仍需约 6000 RPM，是 EC 风扇曲线偏激进，不是风扇被锁死。系统无 hwmon 风扇接口，只能经 `ec_sys` 从 EC 读取。

## 4. 部署 <a id="deploy"></a>

### 4.1 仓库文件 <a id="deploy-files"></a>

```text
scripts/tools/cpu/
├── mjbk_cpu_profile.py          # 唯一实现（档位参数 / 切换 / 回读校验）
├── mjbk_cpu_profile.sh          # 薄包装（systemd 入口，转调 .py）
├── mjbk-cpu-profile.default     # /etc/default 模板（开机默认档位）
└── mjbk-cpu-profile.service     # systemd 单元（开机套用）
```

### 4.2 mjbk 落点 <a id="deploy-target"></a>

```text
mjbk 本机
├── /usr/local/bin/mjbk_cpu_profile.py            # 唯一实现
├── /usr/local/bin/mjbk_cpu_profile.sh            # 薄包装
├── /etc/default/mjbk-cpu-profile                 # 默认档位（DEFAULT_PROFILE=balanced）
└── /etc/systemd/system/mjbk-cpu-profile.service  # 开机套用（After=power-profiles-daemon.service）
```

### 4.3 安装命令 <a id="deploy-steps"></a>

在 mjbk 上（仓库检出于 `~/bms`，先 `git pull` 取最新脚本）：

```bash
cd ~/bms
sudo install -m 0755 scripts/tools/cpu/mjbk_cpu_profile.py /usr/local/bin/
sudo install -m 0755 scripts/tools/cpu/mjbk_cpu_profile.sh /usr/local/bin/
sudo install -m 0644 scripts/tools/cpu/mjbk-cpu-profile.default /etc/default/mjbk-cpu-profile
sudo install -m 0644 scripts/tools/cpu/mjbk-cpu-profile.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now mjbk-cpu-profile.service
```

> 第三条 `install` 会覆盖 `/etc/default/mjbk-cpu-profile`；若已按需改过默认档位，先备份再执行。

### 4.4 开机顺序 <a id="deploy-boot"></a>

```mermaid
flowchart LR
    A["systemd 开机"] --> B["power-profiles-daemon 启动（balanced）"]
    B --> C["mjbk-cpu-profile.service"]
    C --> D["读取 /etc/default/mjbk-cpu-profile"]
    D --> E["套用档位并回读校验"]
    E --> F["平衡档生效（3.0 GHz / 35 W）"]
```

服务是 oneshot + RemainAfterExit，开机执行一次；`After=power-profiles-daemon.service` 保证它在电源服务之后套用。

## 5. 日常使用 <a id="usage"></a>

```bash
# 查看当前档位与参数（无需 sudo）
mjbk_cpu_profile.sh status

# 临时切换
sudo mjbk_cpu_profile.sh apply balanced
sudo mjbk_cpu_profile.sh apply performance
sudo mjbk_cpu_profile.sh apply quiet

# 列出档位与参数
mjbk_cpu_profile.sh list
```

修改开机默认档位：编辑 `/etc/default/mjbk-cpu-profile` 的 `DEFAULT_PROFILE`（`quiet` / `balanced` / `performance`），重启或执行 `sudo systemctl restart mjbk-cpu-profile.service` 生效。

回退到出厂状态：先切性能档，再停用服务：

```bash
sudo mjbk_cpu_profile.sh apply performance
sudo systemctl disable --now mjbk-cpu-profile.service
```

停用后系统回到 intel_pstate 默认（4.1 GHz / 45 W），脚本文件可保留，需要时重新 `enable --now` 即可。

## 6. 验证 <a id="verify"></a>

```bash
mjbk_cpu_profile.sh status
systemctl is-enabled mjbk-cpu-profile.service     # enabled
journalctl -u mjbk-cpu-profile.service -n 20 --no-pager
```

期望：`status` 显示当前档位与参数；journal 里有一行「已套用 平衡（balanced）…」。

满载对比（可选，会短暂占满 12 个核，结束后记得切回平衡档）：

```bash
sudo mjbk_cpu_profile.sh apply quiet
for i in $(seq 12); do yes >/dev/null & done
sleep 6
sudo cat /sys/class/powercap/intel-rapl:0/energy_uj     # 记下值，隔 3 秒再读一次
# 功耗（瓦）= (第二次 - 第一次) / 3 / 1e6
sensors | grep 'Package id 0'
pkill -x yes
sudo mjbk_cpu_profile.sh apply quiet
```

## 7. 常见问题 <a id="faq"></a>

| 现象 | 原因与处理 |
| --- | --- |
| 切换报「缺少调频接口」 | 非 Intel pstate / RAPL 机器（如 AMD），本方案不适用 |
| 写入报 Permission denied | 需 sudo；sudo 仍失败多为 BIOS 锁定功耗墙，脚本会报具体失败文件 |
| 切换成功但频率没变 | 确认 `scaling_governor` 为 `powersave`（intel_pstate 主动模式）；手动切过 power-profiles-daemon 的 performance 模式时 governor 会变，但不影响频率上限 |
| 能效偏好被改回 | power-profiles-daemon 切换电源模式时会重写 EPP；频率上限与功耗上限不受影响，重跑 `apply` 可恢复 |
| 开机没生效 | `systemctl is-enabled mjbk-cpu-profile.service` 应为 enabled；`journalctl -u mjbk-cpu-profile.service` 看报错 |
| 风扇还是响 | 看 `sensors` 包温与 RAPL 功耗是否真的降下来；若功耗仍接近 45 W，检查是否被其他工具覆盖 |
| 想恢复原厂 | `sudo mjbk_cpu_profile.sh apply performance`，或 `sudo systemctl disable --now mjbk-cpu-profile.service` |

## 8. 关联文档 <a id="related"></a>

- 《[开发服务器部署使用说明总览](开发服务器部署使用说明总览.md)》：mjbk 服务清单与运维入口
- 《[开发服务器电源控制使用说明](开发服务器电源控制使用说明.md)》：远程唤醒 / 睡眠 / 关机
- 《[显卡驱动部署使用说明](显卡驱动部署使用说明.md)》：独显低功耗判定与风扇长转排查
- 《[本地资源](../../../用户文档/本地资源.md)》：机器硬件与账号

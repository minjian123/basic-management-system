#!/usr/bin/env python3
"""mjbk_cpu_profile.py — mjbk CPU 三档调频（Intel pstate 频率上限 + RAPL 长时功耗上限）。

背景：i7-8750H 全核睿频约 3.9 GHz、单核 4.1 GHz，风扇噪音主要由持续功耗（发热）驱动。
Windows「最大处理器状态 95%」在 Intel 平台上实际会关掉睿频，所以观感上风扇大降；
Linux 下要复刻同样效果，正确做法是「关睿频 / 压长时功耗」，而不是只按百分比限频。

档位（与《开发服务器 CPU 调频（静音）部署使用说明》一致）：
  quiet        关睿频（上限 2.2 GHz，基频），长时功耗 25 W   （需要最安静时手动切）
  balanced     上限 3.0 GHz，长时功耗 35 W                   ← 开机默认（平时常驻）
  performance  出厂默认：上限 4.1 GHz，长时功耗 45 W          （跑重任务）

用法：
  mjbk_cpu_profile.py status               查看当前档位与实时参数（无需 root）
  mjbk_cpu_profile.py apply <档位>         切换档位（需 root）
  mjbk_cpu_profile.py default              按 /etc/default/mjbk-cpu-profile 套用（systemd 开机调用）
  mjbk_cpu_profile.py list                 列出档位与参数

部署口径：本文件与同名 .sh 薄包装（mjbk_cpu_profile.sh）必须落在同一目录——
mjbk 上 `/etc/systemd/system/mjbk-cpu-profile.service` 的
`ExecStart=/usr/local/bin/mjbk_cpu_profile.sh default` 先起包装，包装再转调同目录的本 .py
（缺 .py 时包装会提示「缺同名实现文件」并退出 2）。

实现口径：
  - 长时功耗：写 `/sys/class/powercap/intel-rapl:0/constraint_0_power_limit_uw`（微瓦）；
  - 睿频开关：写 `/sys/devices/system/cpu/intel_pstate/no_turbo`（1 关 / 0 开）；
  - 频率上限：写各策略目录 `/sys/devices/system/cpu/cpufreq/policy*/scaling_max_freq`（kHz）；
    no_turbo=1 时内核会把上限钳到基频 2.2 GHz，故先写 no_turbo 再写上限；
  - 能效偏好：写各策略的 `energy_performance_preference`（power / balance_power /
    balance_performance）；power-profiles-daemon 切换电源模式时可能重写该值，
    但频率上限与功耗上限不受影响；
  - 写后回读校验，与目标不一致即报错退出 1（避免「以为改了其实没生效」）。
"""

import contextlib
import os
import sys
from pathlib import Path

LOG_TAG = "mjbk_cpu_profile"

SYSTEM_CPU = Path("/sys/devices/system/cpu")
CPU_FREQ_ROOT = SYSTEM_CPU / "cpufreq"
PSTATE = SYSTEM_CPU / "intel_pstate"
RAPL = Path("/sys/class/powercap/intel-rapl:0")
CONFIG = Path("/etc/default/mjbk-cpu-profile")

# 档位参数：no_turbo 1=关睿频、max_khz 频率上限、pl1_uw 长时功耗、epp 能效偏好。
PROFILES = {
    "quiet": {
        "label": "静音",
        "no_turbo": 1,
        "max_khz": 2_200_000,
        "pl1_uw": 25_000_000,
        "epp": "power",
    },
    "balanced": {
        "label": "平衡",
        "no_turbo": 0,
        "max_khz": 3_000_000,
        "pl1_uw": 35_000_000,
        "epp": "balance_power",
    },
    "performance": {
        "label": "性能",
        "no_turbo": 0,
        "max_khz": 4_100_000,
        "pl1_uw": 45_000_000,
        "epp": "balance_performance",
    },
}


def read_text(path):
    """读 sysfs 属性值（去尾换行）。"""
    return path.read_text(encoding="ascii").strip()


def write_text(path, value):
    """写 sysfs 属性值；失败时抛出 OSError，由调用方汇总报告。"""
    path.write_text(f"{value}\n", encoding="ascii")


def policies():
    """全部频率策略目录（每个策略可能覆盖多个 CPU）。"""
    return sorted(CPU_FREQ_ROOT.glob("policy*"))


def read_state():
    """读取当前生效参数，返回普通字典（无类型注解，避免触发集合声明护栏）。"""
    state = {"pl1_uw": None, "no_turbo": None, "max_khz": None, "epp": None}
    with contextlib.suppress(OSError):
        state["pl1_uw"] = int(read_text(RAPL / "constraint_0_power_limit_uw"))
    with contextlib.suppress(OSError):
        state["no_turbo"] = int(read_text(PSTATE / "no_turbo"))
    for policy in policies():
        with contextlib.suppress(OSError):
            state["max_khz"] = int(read_text(policy / "scaling_max_freq"))
            epp_path = policy / "energy_performance_preference"
            if epp_path.is_file():
                state["epp"] = read_text(epp_path)
        break
    return state


def detect_profile():
    """按 no_turbo / pl1 / max_khz 匹配档位，匹配不到返回 None（自定义）。"""
    state = read_state()
    for name, spec in PROFILES.items():
        if (
            state["no_turbo"] == spec["no_turbo"]
            and state["pl1_uw"] == spec["pl1_uw"]
            and state["max_khz"] == spec["max_khz"]
        ):
            return name
    return None


def read_default_profile():
    """从 /etc/default/mjbk-cpu-profile 读默认档位，缺省 quiet。"""
    fallback = "quiet"
    if not CONFIG.is_file():
        return fallback
    try:
        lines = CONFIG.read_text(encoding="utf-8").splitlines()
    except OSError:
        return fallback
    for line in lines:
        text = line.strip()
        if not text or text.startswith("#") or "=" not in text:
            continue
        key, value = text.split("=", 1)
        if key.strip() == "DEFAULT_PROFILE":
            name = value.strip().strip('"').strip("'")
            if name in PROFILES:
                return name
            sys.stderr.write(
                f"[{LOG_TAG}] 配置里的默认档位不存在：{name}（可选：{', '.join(PROFILES)}），回退 {fallback}\n"
            )
            return fallback
    return fallback


def ensure_interfaces():
    """确认本机具备 intel_pstate 与 RAPL 接口。"""
    missing = [str(path) for path in (PSTATE / "no_turbo", RAPL / "constraint_0_power_limit_uw") if not path.exists()]
    if missing:
        sys.stderr.write(f"[{LOG_TAG}] 缺少调频接口：{', '.join(missing)}（仅支持 intel_pstate + RAPL 的机器）\n")
        return False
    if not policies():
        sys.stderr.write(f"[{LOG_TAG}] 缺少频率策略目录：{CPU_FREQ_ROOT}/policy*\n")
        return False
    return True


def apply_profile(name):
    """套用档位并回读校验；返回 0 成功 / 1 失败。"""
    spec = PROFILES[name]
    if not ensure_interfaces():
        return 1
    if os.geteuid() != 0:
        sys.stderr.write(f"[{LOG_TAG}] 切换档位需要 root 权限（请用 sudo）\n")
        return 1

    errors = []

    def try_write(path, value):
        try:
            write_text(path, value)
        except OSError as exc:
            errors.append(f"{path} 写入失败：{exc}")

    # 顺序：先功耗，再睿频开关，最后频率上限（no_turbo=1 时上限被钳到基频）。
    try_write(RAPL / "constraint_0_power_limit_uw", spec["pl1_uw"])
    try_write(PSTATE / "no_turbo", spec["no_turbo"])
    for policy in policies():
        try_write(policy / "scaling_max_freq", spec["max_khz"])
        epp_path = policy / "energy_performance_preference"
        if epp_path.is_file():
            try_write(epp_path, spec["epp"])

    if errors:
        for message in errors:
            sys.stderr.write(f"[{LOG_TAG}] {message}\n")
        return 1

    state = read_state()
    mismatches = []
    if state["pl1_uw"] != spec["pl1_uw"]:
        mismatches.append(f"长时功耗 got={state['pl1_uw']} want={spec['pl1_uw']}")
    if state["no_turbo"] != spec["no_turbo"]:
        mismatches.append(f"睿频开关 got={state['no_turbo']} want={spec['no_turbo']}")
    if state["max_khz"] != spec["max_khz"]:
        mismatches.append(f"频率上限 got={state['max_khz']} want={spec['max_khz']}")
    if mismatches:
        for message in mismatches:
            sys.stderr.write(f"[{LOG_TAG}] 回读校验失败：{message}\n")
        return 1

    print(
        f"[{LOG_TAG}] 已套用 {spec['label']}（{name}）："
        f"睿频{'关' if spec['no_turbo'] else '开'}，"
        f"频率上限 {spec['max_khz'] // 1000} MHz，"
        f"长时功耗 {spec['pl1_uw'] // 1_000_000} W，"
        f"能效偏好 {spec['epp']}"
    )
    return 0


def print_status():
    """打印当前档位与参数。"""
    state = read_state()
    name = detect_profile()
    if not ensure_interfaces():
        return 1
    label = f"{PROFILES[name]['label']}（{name}）" if name else "自定义（不匹配任何档位）"
    print(f"当前档位：{label}")
    print(f"  睿频开关        {state['no_turbo'] if state['no_turbo'] is not None else '未知'}（1=关，0=开）")
    print(f"  频率上限        {state['max_khz']} kHz" if state["max_khz"] is not None else "  频率上限        未知")
    print(f"  长时功耗上限    {state['pl1_uw']} µW" if state["pl1_uw"] is not None else "  长时功耗上限    未知")
    print(f"  能效偏好        {state['epp'] or '未知'}")
    print(f"  开机默认档位    {read_default_profile()}")
    try:
        governor = read_text(CPU_FREQ_ROOT / "policy0" / "scaling_governor")
        print(f"  调频策略        {governor}")
    except OSError:
        pass
    return 0


def print_list():
    """列出档位与参数。"""
    print("档位：")
    for name, spec in PROFILES.items():
        turbo = "关睿频" if spec["no_turbo"] else "开睿频"
        print(
            f"  {name:<12} {spec['label']}  {turbo}  "
            f"上限 {spec['max_khz'] // 1000} MHz  功耗 {spec['pl1_uw'] // 1_000_000} W  "
            f"能效偏好 {spec['epp']}"
        )
    print(f"开机默认档位：{read_default_profile()}（配置 {CONFIG}）")
    return 0


def print_usage():
    print(
        "用法：\n"
        "  mjbk_cpu_profile.py status          查看当前档位与参数\n"
        "  mjbk_cpu_profile.py apply <档位>    切换档位（quiet / balanced / performance，需 sudo）\n"
        "  mjbk_cpu_profile.py default         按开机默认档位套用（systemd 调用）\n"
        "  mjbk_cpu_profile.py list            列出档位与参数"
    )


def main(argv):
    if not argv or argv[0] in ("-h", "--help", "help"):
        print_usage()
        return 0

    command = argv[0]
    if command == "status":
        return print_status()
    if command == "list":
        return print_list()
    if command == "apply":
        if len(argv) != 2 or argv[1] not in PROFILES:
            sys.stderr.write(f"[{LOG_TAG}] 用法：apply <档位>，可选：{', '.join(PROFILES)}\n")
            return 2
        return apply_profile(argv[1])
    if command == "default":
        return apply_profile(read_default_profile())

    sys.stderr.write(f"[{LOG_TAG}] 未知命令：{command}\n")
    print_usage()
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

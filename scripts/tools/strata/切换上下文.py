# ruff: noqa: E402  # 先注入 sys.path 再导入 bms_core（脚本定位约定）
"""切换 mjw 上 Strata 推理服务的上下文档位（128K / 256K / 512K / 800K）。

用法:
    python 切换上下文.py 256k              # 切到 256K（日常交互，解码最快的一档）
    python 切换上下文.py 512k              # 切到 512K（长任务：一次吃下 45 万 token，自动用预设 mjw-512k）
    python 切换上下文.py 128k              # 更省内存的一档

做的事:
    1. 经 SSH 在 mjw 上执行 `strata launch --preset <预设> --context <档位> --save-preset ... --restart`；
    2. 打印切换后的 `/v1/models` 上报的上下文长度，确认已生效；
    3. 收尾内存：把 `vm.swappiness` 降到 10（专家页尽量不被换出），并在可用内存足够时
       清一次 swap（`swapoff -a && swapon -a`），避免上次高上下文留下的换出页拖慢解码。

凭据从 deploy/.env 读取（MJW_IP / MJW_SSH_USER）；SSH 走公钥免密，sudo 免密。
档位与内存代价见《Strata部署使用说明》「上下文档位」节。
"""

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
ENV_FILE = ROOT / "deploy" / ".env"

# bms_core 源码根：脚本在仓库内运行，集合声明统一落插入序集合类（ConcurrentStable*）。
_SRC_ROOT = ROOT / "backend" / "libs" / "bms_core" / "src"
if str(_SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(_SRC_ROOT))

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList

DEFAULT_PRESET = "mjw-lan"
DEFAULT_TIMEOUT = 1200

# 收尾内存：swappiness 降到 10 并持久化；可用内存 > 换出量 + 2 GiB 时清一次 swap
SWAP_TUNING = r"""
printf 'vm.swappiness=10\n' | sudo -n tee /etc/sysctl.d/60-swappiness.conf >/dev/null
sudo -n sysctl -q -w vm.swappiness=10
avail_kb=$(awk '/MemAvailable/{print $2}' /proc/meminfo)
swap_used_kb=$(awk '/SwapTotal/{t=$2} /SwapFree/{f=$2} END{print t-f}' /proc/meminfo)
if [ "${swap_used_kb:-0}" -le 0 ]; then
  echo "swap 为空，无需清理"
elif [ "${avail_kb:-0}" -gt $((swap_used_kb + 2097152)) ]; then
  sudo -n swapoff -a && sudo -n swapon -a && echo "已清 swap（换出 $((swap_used_kb / 1024)) MiB）"
else
  echo "可用内存不足（$((avail_kb / 1024)) MiB，换出 $((swap_used_kb / 1024)) MiB），跳过清 swap"
fi
echo "swappiness=$(cat /proc/sys/vm/swappiness)"
free -h | tail -2
"""

# 档位 → 额外启动参数：>256K 需要 4bit V 的 KV 并锁进内存（见官方「Context tiers」表）。
# 注意：`--save-preset` 会把上一次的参数留在预设里（如 512K 的 k8v4 / kv-resident=20480 /
# conversation-cache-mib=512），切回小档时必须显式回写会话缓存预算，否则 512 MiB 装不下
# 十几万 token 会话的快照（约 2 GiB），任何插入请求都会把主会话 KV 丢掉、下一轮全量重填。
TIER_EXTRA_ARGS: ConcurrentStableDict[str, ConcurrentStableList[str]] = ConcurrentStableDict(
    {
        "32k": ConcurrentStableList(("--set", "conversation-cache-mib=2304")),
        "64k": ConcurrentStableList(("--set", "conversation-cache-mib=2304")),
        "128k": ConcurrentStableList(("--set", "conversation-cache-mib=2304")),
        "256k": ConcurrentStableList(("--set", "conversation-cache-mib=2304")),
        # 512K 实测（45 万 token 冷读 358 s、解码 71.4 tok/s）在 2304 MiB 会话缓存下仍余
        # 约 3.9 GiB 可用内存，无需再砍到 512 MiB。
        "512k": ConcurrentStableList(
            ("--kv", "k8v4", "--set", "kv-resident=20480", "--set", "conversation-cache-mib=2304")
        ),
        "800k": ConcurrentStableList(
            ("--kv", "k8v4", "--set", "kv-resident=20480", "--set", "conversation-cache-mib=512")
        ),
    }
)

# 档位 → 默认预设名：512K 单独存一份预设，避免 `--save-preset` 覆盖 256K 的 mjw-lan，
# 这样「日常交互 256K / 长任务 512K」来回切都只动自己那份配置。
TIER_PRESET: ConcurrentStableDict[str, str] = ConcurrentStableDict({"512k": "mjw-512k"})


def load_env(path: Path) -> ConcurrentStableDict[str, str]:
    env: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return env
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        env.set(key.strip(), value.strip().strip('"').strip("'"))
    return env


def ssh_run(user: str, ip: str, remote_cmd: str, timeout: int = DEFAULT_TIMEOUT) -> subprocess.CompletedProcess[str]:
    cmd: ConcurrentStableList[str] = ConcurrentStableList(
        ("ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", f"{user}@{ip}")
    )
    cmd.append(remote_cmd)
    return subprocess.run(list(cmd), check=False, capture_output=True, text=True, timeout=timeout)


def main() -> int:
    parser = argparse.ArgumentParser(description="切换 mjw 上 Strata 服务的上下文档位")
    parser.add_argument("tier", choices=sorted(TIER_EXTRA_ARGS.keys()), help="上下文档位")
    parser.add_argument(
        "--preset",
        default="",
        help=f"Strata 预设名（默认 {DEFAULT_PRESET}；512k 默认 {TIER_PRESET.get('512k')}）",
    )
    args = parser.parse_args()
    preset = args.preset or TIER_PRESET.get(args.tier, DEFAULT_PRESET)

    env = load_env(ENV_FILE)
    ip = env.get("MJW_IP", "")
    user = env.get("MJW_SSH_USER", "") or env.get("MJW_WINRM_USER", "")
    if not (ip and user):
        print(f"[失败] {ENV_FILE} 中未配置 MJW_IP / MJW_SSH_USER（键位见 .env.example）。")
        return 1

    extra = " ".join(TIER_EXTRA_ARGS[args.tier])
    launch = (
        "export PATH=$HOME/.local/bin:$PATH; "
        f"strata launch --preset '{preset}' --context {args.tier} "
        f"--save-preset '{preset}' --restart --yes --no-tui {extra}"
    )
    print(f"[1/4] {ip} 切换到 {args.tier}（预设 {preset}）...")
    result = ssh_run(user, ip, launch)
    if result.returncode != 0:
        print(result.stdout.strip()[-1500:])
        print(result.stderr.strip()[-800:])
        print("[失败] 切换未完成，检查 mjw 是否在线、Strata 是否安装。")
        return 1
    print("      已下发重启并保存预设。")

    print("[2/4] 读取 API Key ...")
    key_result = ssh_run(
        user, ip, f"export PATH=$HOME/.local/bin:$PATH; strata launch --show-key --preset '{preset}'", timeout=180
    )
    if key_result.returncode != 0:
        print(key_result.stderr.strip()[-400:])
        print("[失败] 取不到 API Key。")
        return 1
    key = key_result.stdout.strip().splitlines()[-1].strip()

    print("[3/4] 校验 /v1/models ...")
    probe = f"curl -s -m 30 -H 'Authorization: Bearer {key}' http://127.0.0.1:8085/v1/models"
    probe_result = ssh_run(user, ip, probe, timeout=120)
    try:
        model = json.loads(probe_result.stdout)["data"][0]
    except json.JSONDecodeError, KeyError, IndexError:
        print(probe_result.stdout.strip()[:400])
        print("[失败] /v1/models 返回异常（服务可能仍在启动，稍后重试）。")
        return 1
    print(f"[完成] 模型 {model['id']}，上下文 {model['max_model_len']} token。")

    print("[4/4] 收尾内存（swappiness + 清 swap）...")
    tune_result = ssh_run(user, ip, SWAP_TUNING, timeout=600)
    print(tune_result.stdout.strip()[-600:] or tune_result.stderr.strip()[-400:])
    return 0


if __name__ == "__main__":
    sys.exit(main())

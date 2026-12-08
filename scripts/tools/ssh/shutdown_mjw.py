"""远程关机本地模型机 mjw。

用法:
    python shutdown_mjw.py          # 交互确认后远程关机
    python shutdown_mjw.py --yes    # 跳过确认直接关机

凭据从 deploy/.env 读取（MJW_IP / MJW_SSH_USER，可选 MJW_SSH_SUDO_PASSWORD），
SSH 连接走公钥免密；mjw 已配置 sudo 免密，未填密码时按免密 sudo 执行。

关机是破坏性操作：给他人机器执行前先确认用途。需要开机时用 wake_mjw.py 唤醒。
"""

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
ENV_FILE = ROOT / "deploy" / ".env"

# bms_core 源码根：脚本在仓库内运行，集合声明统一落插入序集合类（ConcurrentStable*）。
_SRC_ROOT = ROOT / "backend" / "libs" / "bms_core" / "src"
if str(_SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(_SRC_ROOT))

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList  # noqa: E402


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


def build_ssh_command(user: str, ip: str, remote_cmd: str, sudo_password: str) -> ConcurrentStableList[str]:
    """组装 SSH 命令；有 sudo 密码走 `sudo -S`，否则按免密 sudo（`sudo -n`）执行。"""
    cmd: ConcurrentStableList[str] = ConcurrentStableList()
    for part in ("ssh", "-o", "ConnectTimeout=5", "-o", "BatchMode=yes", f"{user}@{ip}"):
        cmd.append(part)
    if sudo_password:
        escaped = sudo_password.replace("'", "'\\''")
        cmd.append(f"echo '{escaped}' | sudo -S {remote_cmd}")
    else:
        cmd.append(f"sudo -n {remote_cmd}")
    return cmd


def main() -> int:
    parser = argparse.ArgumentParser(description="远程关机本地模型机 mjw")
    parser.add_argument("--yes", action="store_true", help="跳过确认直接关机")
    args = parser.parse_args()

    env = load_env(ENV_FILE)
    ip = env.get("MJW_IP", "")
    # 兼容旧键：mjw 换 Linux 前 .env 里是 MJW_WINRM_USER，值同为登录账号，故直接沿用
    user = env.get("MJW_SSH_USER", "") or env.get("MJW_WINRM_USER", "")
    pwd = env.get("MJW_SSH_SUDO_PASSWORD", "")
    if not (ip and user):
        print(f"[失败] {ENV_FILE} 中未配置 MJW_IP / MJW_SSH_USER（或旧键 MJW_WINRM_USER，键位见 .env.example）。")
        return 1

    if not args.yes:
        answer = input(f"确认远程关机 {ip}（{user}）？(y/N) ").strip().lower()
        if answer not in ("y", "yes"):
            print("已取消。")
            return 0

    print(f"正在远程关机 {ip} ...")
    result = subprocess.run(build_ssh_command(user, ip, "systemctl poweroff", pwd), capture_output=True, text=True)
    if result.returncode == 0:
        print("关机指令已下发。需要开机时用 wake_mjw.py 唤醒。")
        return 0
    if result.stderr.strip():
        print(result.stderr.strip())
    print("[失败] 关机指令执行失败（检查 ssh 免密与 sudo 免密是否就绪）。")
    return 1


if __name__ == "__main__":
    sys.exit(main())

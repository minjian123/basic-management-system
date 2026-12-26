# ruff: noqa: E402  # 先注入 sys.path 再导入 bms_core（脚本定位约定）
"""在本机（Windows / RTX 4090）启动或切换 Strata 本机推理服务的上下文档位。

用法::

    python 本机启动.py 256k        # 日常：256K，解码最快（约 221 tok/s）
    python 本机启动.py 512k        # 长文档：512K
    python 本机启动.py 1m          # 整库审查：1M（模型原生上下文，非外推）
    python 本机启动.py sc117-256k  # 去审查 SC117 Balanced-v3 原生 .strata 256K
    python 本机启动.py heretic-256k  # 去审查 Heretic-v3 UD-IQ4_XS GGUF 256K（MTP 开）
    python 本机启动.py --stop      # 只停止服务

做的事（「启动前清理」三层 + 互斥停 Seppia，均为本次实测踩过的坑）:

    0. 启动前停掉互斥的 Seppia 服务——同一张 4090 不同时跑两套 35B 模型；
    1. 停旧服务，并等引擎 / 读图 / 服务进程**真正退出**（超时则强杀）——1M 未退干净就起
       256K，会报 ``The helper program that runs this model stopped by itself``；
    2. 清理进程记录里已经死掉的行（``%LOCALAPPDATA%\\Strata\\procs\\*.json``）——残留记录会让
       ``strata launch`` 误报「Already serving these choices」，而端口其实不通；
    3. 等可用物理内存回到阈值（默认 20 GiB）——上一档占着 58 GB，新引擎抢不到内存；
    4. 按档位启动并保存预设；
    5. 回读 ``/v1/models`` 的 ``max_model_len`` 确认档位真的生效——旧引擎在关闭期仍会应答
       上一档的旧值，只看启动日志会误判。

路径可用环境变量覆盖：``STRATA_CLI`` / ``STRATA_LOCAL_DATA_DIR`` /
``STRATA_LOCAL_COMPONENTS_DIR``。档位与实测数据见《Strata 本机部署使用说明》。
"""

import argparse
import ctypes
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]

# bms_core 源码根：脚本在仓库内运行，集合声明统一落插入序集合类（ConcurrentStable*）。
_SRC_ROOT = ROOT / "backend" / "libs" / "bms_core" / "src"
if str(_SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(_SRC_ROOT))

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList

DEFAULT_CLI = Path(r"D:\Strata\terminal\current\bin\strata.cmd")
DEFAULT_DATA_DIR = Path(r"D:\Strata\Models")
DEFAULT_COMPONENTS_DIR = Path(r"D:\Strata\components")
SERVICE_URL = "http://127.0.0.1:8080"
PORT = "8080"

#: 去审查版本 256K 档位用到的模型位置（与官方 UD-IQ4_XS 同一套启动/切换机制）。
SC117_STRATA = Path(
    r"D:\Strata\Models\models\qwen4-35b-a3b-abliterated-strata\Qwen4-35B-A3B-Balanced-v3-abliterated.strata"
)
HERETIC_MODEL_DIR = Path(r"D:\Strata\Models\models\qwen4-35b-a3b-heretic-v3-ud-iq4-xs")

#: 档位 → 上下文长度（token）。1M 用数字而非 "1m"，与官方示例一致。
TIER_CONTEXT: ConcurrentStableDict[str, int] = ConcurrentStableDict(
    {
        "256k": 262144,
        "512k": 524288,
        "1m": 1048576,
        "sc117-256k": 262144,
        "heretic-256k": 262144,
    }
)
#: 档位 → 预设名（每档单独一份，避免互相覆盖；沿用原版 `本机-*` 命名）。
TIER_PRESET: ConcurrentStableDict[str, str] = ConcurrentStableDict(
    {
        "256k": "本机-ud-256k",
        "512k": "本机-ud-512k",
        "1m": "本机-ud-1m",
        "sc117-256k": "本机-sc117-256k",
        "heretic-256k": "本机-heretic-256k",
    }
)
#: 去审查版本 256K 档位的模型参数（公共的 context/kv/KV 放置参数复用原版流程）。
#: SC117 是原生 .strata（主包 24.87 GB，视觉开、MTP 开）；Heretic-v3 是 UD-IQ4_XS GGUF
#: （主包 20.52 GB，视觉暂关，显式 --mtp on 使用已准备的 mtp-rt）。两者都带文档实测保留的
#: --prefill 32768（长文预填更快）。
UNCENSORED_TIER_ARGS: ConcurrentStableDict[str, ConcurrentStableList[str]] = ConcurrentStableDict(
    {
        "sc117-256k": ConcurrentStableList(
            [
                "--model-path",
                str(SC117_STRATA),
                "--custom-label",
                "Qwen4 Balanced-v3 abliterated (SC117)",
                "--vision",
                "on",
                "--drafting",
                "auto",
            ]
        ),
        "heretic-256k": ConcurrentStableList(
            [
                "--family",
                "qwen4-35b-a3b",
                "--model",
                "UD-IQ4_XS",
                "--model-path",
                str(HERETIC_MODEL_DIR),
                "--custom-label",
                "Qwen4 Heretic-v3 UD-IQ4_XS",
                "--vision",
                "off",
                "--drafting",
                "auto",
                "--mtp",
                "on",
            ]
        ),
    }
)
#: 每档都带的 KV 放置参数：对话记忆留内存、显存全给专家（实测往显存挪掉 13% 解码）
COMMON_SETTINGS: ConcurrentStableList[str] = ConcurrentStableList(
    ("--set", "kv-resident=20480", "--set", "conversation-cache-mib=2304")
)
#: 需要一并等退出的进程目标（引擎 / 读图 / 服务宿主）
WATCH_IMAGES: ConcurrentStableList[str] = ConcurrentStableList(("strata.exe", "strata-vision.exe"))
#: 互斥的 Seppia 服务：启动前停掉它（同一张 4090 不同时跑两套 35B 模型）。
SEPPIA_IMAGES: ConcurrentStableList[str] = ConcurrentStableList(("seppia.exe",))


class _MemoryStatusEx(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def _cli() -> Path:
    return Path(os.environ.get("STRATA_CLI") or DEFAULT_CLI)


def _data_dir() -> Path:
    return Path(os.environ.get("STRATA_LOCAL_DATA_DIR") or DEFAULT_DATA_DIR)


def _components_dir() -> Path:
    return Path(os.environ.get("STRATA_LOCAL_COMPONENTS_DIR") or DEFAULT_COMPONENTS_DIR)


def _procs_dir() -> Path:
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(local) / "Strata" / "procs"


def _available_gib() -> float:
    status = _MemoryStatusEx()
    status.dwLength = ctypes.sizeof(_MemoryStatusEx)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
    return status.ullAvailPhys / 1024**3


def _pid_alive(pid: int) -> bool:
    done = subprocess.run(
        ["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"],
        check=False,
        capture_output=True,
    )
    return str(pid).encode("ascii") in done.stdout


def _find_pids(image: str) -> ConcurrentStableList[int]:
    """按镜像名列出进程号（tasklist CSV 输出）。"""
    out: ConcurrentStableList[int] = ConcurrentStableList()
    done = subprocess.run(
        ["tasklist", "/FI", f"IMAGENAME eq {image}", "/NH", "/FO", "CSV"],
        check=False,
        capture_output=True,
    )
    for line in done.stdout.decode("utf-8", "replace").splitlines():
        if not line.startswith('"'):
            continue
        cells = line.split('","')
        if len(cells) >= 2:
            raw = cells[1].strip('"')
            if raw.isdigit():
                out.append(int(raw))
    return out


def stop_seppia() -> None:
    """[0/5] 启动前停掉互斥的 Seppia 服务。"""
    print("[0/5] 停止互斥的 Seppia 服务 ...")
    pids: ConcurrentStableList[int] = ConcurrentStableList()
    for image in SEPPIA_IMAGES:
        pids.extend(_find_pids(image))
    if not pids:
        print("      没有运行中的 Seppia 服务，跳过。")
        return
    print(f"      发现 Seppia 进程 {list(pids)}，结束中 ...")
    for pid in pids:
        taskkill: ConcurrentStableList[str] = ConcurrentStableList(["taskkill", "/PID", str(pid), "/T", "/F"])
        subprocess.run(list(taskkill), check=False, capture_output=True)
    deadline = time.monotonic() + 30
    left: ConcurrentStableList[int] = ConcurrentStableList()
    while time.monotonic() < deadline:
        left = ConcurrentStableList()
        for image in SEPPIA_IMAGES:
            left.extend(_find_pids(image))
        if not left:
            break
        time.sleep(0.5)
    if left:
        print(f"      仍有残留 Seppia 进程 {list(left)}，再次强制结束 ...")
        for pid in left:
            taskkill = ConcurrentStableList(["taskkill", "/PID", str(pid), "/T", "/F"])
            subprocess.run(list(taskkill), check=False, capture_output=True)
        time.sleep(1.0)
    print("      Seppia 进程已退出。")


def _records() -> ConcurrentStableList[tuple[int, str]]:
    """进程记录：[（pid, 角色名）]；记录缺失或损坏时返回空表。"""
    out: ConcurrentStableList[tuple[int, str]] = ConcurrentStableList()
    for path in sorted(_procs_dir().glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            out.append((int(data["pid"]), str(data.get("role", "?"))))
        except OSError, ValueError, KeyError, TypeError:
            continue
    return out


def _run(args: ConcurrentStableList[str], timeout: float) -> subprocess.CompletedProcess[bytes]:
    """经 cmd 调 .cmd 启动器（Windows 下 .cmd 不能直接 CreateProcess）。"""
    cmd: ConcurrentStableList[str] = ConcurrentStableList(["cmd", "/c"])
    cmd.extend(args)
    env = dict(os.environ)
    env.setdefault("STRATA_COMPONENTS_DIR", str(_components_dir()))
    env["PYTHONUTF8"] = "1"
    try:
        return subprocess.run(cmd, check=False, capture_output=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args=list(cmd), returncode=124, stdout=b"", stderr=b"timeout")


def _decode(raw: bytes) -> str:
    return raw.decode("utf-8", "replace").strip()


def stop_service() -> None:
    """[1/3] 停服务：[2/3] 等进程退出（超时强杀）；[3/3] 清死记录。"""
    cli = _cli()
    print("[1/3] 停止旧服务 ...")
    done = _run(ConcurrentStableList([str(cli), "launch", "--stop"]), timeout=180)
    text = _decode(done.stdout) + _decode(done.stderr)
    print((text[-600:] or "（无输出）").replace("\n", "\n      "))
    if done.returncode != 0:
        print("      提示：停止未干净返回（常见 server_stop_failed），继续等进程退出即可。")

    print("[2/3] 等引擎 / 读图 / 服务进程退出 ...")
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        living: ConcurrentStableList[int] = ConcurrentStableList(pid for pid, _role in _records() if _pid_alive(pid))
        if not living:
            break
        time.sleep(1.0)
    else:
        living = ConcurrentStableList(pid for pid, _role in _records() if _pid_alive(pid))
        if living:
            print(f"      仍在运行 {living}，强制结束 ...")
            for pid in living:
                taskkill: ConcurrentStableList[str] = ConcurrentStableList(["taskkill", "/PID", str(pid), "/T", "/F"])
                subprocess.run(list(taskkill), check=False, capture_output=True)
            time.sleep(2.0)
    print("      进程已全部退出。")

    print("[3/3] 清理已死进程记录 ...")
    removed = 0
    for path in sorted(_procs_dir().glob("*.json")):
        try:
            pid = int(json.loads(path.read_text(encoding="utf-8"))["pid"])
        except OSError, ValueError, KeyError, TypeError:
            path.unlink(missing_ok=True)
            removed += 1
            continue
        if not _pid_alive(pid):
            path.unlink(missing_ok=True)
            removed += 1
    print(f"      清理 {removed} 条。")


def wait_memory(min_gib: float, timeout: float) -> bool:
    """等可用物理内存回到阈值；返回是否达标。"""
    deadline = time.monotonic() + timeout
    while True:
        free = _available_gib()
        if free >= min_gib:
            print(f"      可用内存 {free:.1f} GiB（阈值 {min_gib:.0f} GiB），可以启动。")
            return True
        if time.monotonic() >= deadline:
            print(f"      可用内存仅 {free:.1f} GiB（阈值 {min_gib:.0f} GiB），等待超时，仍继续尝试启动。")
            return False
        time.sleep(1.0)


def launch(tier: str, timeout: float) -> bool:
    cli = _cli()
    args: ConcurrentStableList[str] = ConcurrentStableList([str(cli), "launch"])
    if tier in UNCENSORED_TIER_ARGS:
        args.extend(UNCENSORED_TIER_ARGS[tier])
        args.extend(["--context", str(TIER_CONTEXT[tier]), "--kv", "k8v4", "--access", "local", "--port", PORT])
        args.extend(["--set", "prefill=32768"])
    else:
        args.extend(
            [
                "--family",
                "qwen4-35b-a3b",
                "--model",
                "UD-IQ4_XS",
                "--data-dir",
                str(_data_dir()),
                "--context",
                str(TIER_CONTEXT[tier]),
                "--kv",
                "k8v4",
                "--access",
                "local",
                "--port",
                PORT,
            ]
        )
    args.extend(COMMON_SETTINGS)
    args.extend(["--save-preset", TIER_PRESET[tier], "--yes", "--no-tui", "--restart"])

    print(f"[4/5] 启动 {tier}（上下文 {TIER_CONTEXT[tier]} token，预设 {TIER_PRESET[tier]}）...")
    started = time.monotonic()
    done = _run(args, timeout=timeout)
    elapsed = time.monotonic() - started
    text = _decode(done.stdout) + "\n" + _decode(done.stderr)
    tail = "\n".join(line for line in text.splitlines() if line.strip())[-800:]
    print(tail.replace("\n", "\n      ") or "（无输出）")
    if done.returncode != 0:
        print(f"      启动失败（退出码 {done.returncode}，耗时 {elapsed:.0f} s）。")
        return False
    print(f"      启动完成，耗时 {elapsed:.0f} s。")
    return True


def verify(tier: str) -> bool:
    """回读 /v1/models 与 /metrics，确认档位真的生效。"""
    print("[5/5] 回读服务状态 ...")
    want = TIER_CONTEXT[tier]
    deadline = time.monotonic() + 180
    got = 0
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"{SERVICE_URL}/v1/models", timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            got = int(data["data"][0]["max_model_len"])
            if got == want:
                break
        except urllib.error.URLError, ValueError, KeyError, IndexError, TypeError:
            pass
        time.sleep(2.0)

    if got == want:
        print(f"      ✓ max_model_len = {got}（目标 {want}）")
    else:
        print(f"      ✗ max_model_len = {got}（目标 {want}）——档位未生效，检查是否旧进程仍在应答。")
        return False

    try:
        with urllib.request.urlopen(f"{SERVICE_URL}/metrics", timeout=15) as resp:
            metrics = json.loads(resp.read().decode("utf-8"))
        engine = metrics.get("engine", {})
        hardware = metrics.get("hardware", {})
        print(
            f"      模型 {engine.get('model', '?')}  kv {engine.get('kv', '?')}"
            f"  预填块 {engine.get('prefill_cap', '?')}  专家槽 {engine.get('expert_slots', '?')}"
        )
        print(
            f"      显存 {hardware.get('gpu_mem_used', 0) / 1024**3:.1f} GB"
            f" / 内存 {hardware.get('ram_used', 0) / 1024**3:.1f} GB"
        )
    except urllib.error.URLError, ValueError, TypeError:
        print("      （/metrics 暂不可用，不影响使用）")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="启动 / 切换本机 Strata 推理服务的上下文档位")
    parser.add_argument("tier", nargs="?", choices=sorted(TIER_CONTEXT), help="上下文档位")
    parser.add_argument("--stop", action="store_true", help="只停止服务，不启动")
    parser.add_argument(
        "--min-free-gb",
        type=float,
        default=20.0,
        help="启动前要求的最小可用内存（GiB）",
    )
    parser.add_argument("--memory-timeout", type=float, default=90.0, help="等待内存释放的最长秒数")
    parser.add_argument(
        "--launch-timeout",
        type=float,
        default=900.0,
        help="启动（含加载模型）的最长秒数",
    )
    args = parser.parse_args()

    if not args.stop and not args.tier:
        parser.error(f"请给出档位（{' / '.join(sorted(TIER_CONTEXT))}），或用 --stop 只停止服务")

    if not _cli().exists():
        print(f"[失败] 找不到 strata 启动器：{_cli()}（可用 STRATA_CLI 指定）。")
        return 1

    if args.stop:
        stop_service()
        print("[完成] 服务已停止。")
        return 0

    stop_seppia()
    stop_service()
    wait_memory(args.min_free_gb, args.memory_timeout)
    if not launch(args.tier, args.launch_timeout):
        print(
            "[失败] 启动未完成。若反复失败，跑 `strata doctor` 并查看 "
            f"{_procs_dir().parent / 'runtime'}\\launch-*.host.log。"
        )
        return 1
    if not verify(args.tier):
        return 1
    print(f"[完成] {args.tier} 已就绪：{SERVICE_URL}/v1（OpenCode 里选同名档位条目）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())

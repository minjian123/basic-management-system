# ruff: noqa: E402  # 先注入 sys.path 再导入 bms_core（脚本定位约定）
"""在本机（Windows / RTX 4090）启动或切换 Seppia 本机推理服务的上下文档位。

用法::

    python 本机启动.py heretic-512k  # 默认：去审查 Heretic-v3 512K
    python 本机启动.py heretic-1m    # 去审查 Heretic-v3 1M（整库审查 / 超长任务）
    python 本机启动.py 1m            # 基础模型原生 1M（整库审查 / 超长任务）
    python 本机启动.py 512k          # 基础模型 512K（长文档）
    python 本机启动.py 256k          # 基础模型 256K（提速）
    python 本机启动.py --stop        # 只停止 Seppia 服务

做的事（沿用 Strata 本机启动脚本的清理口径）:

    1. 启动前停掉互斥的 Strata 服务——同一张 4090 不同时跑两套 35B 模型；
    2. 停旧 Seppia 服务并等进程真正退出（超时强杀）——旧进程不退就抢显存 / 内存；
    3. 等可用物理内存与实际空闲显存回到阈值（默认 20 GiB；等待旧服务释放有延迟，超时仍继续尝试）；
    4. 按档位启动 ``seppia serve``（模型 / DFlash2 草稿 / 端口 / NVMe KV 缓存固定）；
    5. 回读 ``/v1/models`` 的 ``max_model_len`` 与 ``/v1/stats``，确认档位真的生效。

路径可用环境变量覆盖：``SEPPIA_CLI`` / ``SEPPIA_HOME`` / ``SEPPIA_MODEL_DIR``（基础模型目录） /
``SEPPIA_HERETIC_MODEL_DIR``（去审查模型目录） / ``SEPPIA_DRAFTER_DIR`` / ``SEPPIA_KV_DIR``。
档位与实测数据见《Seppia 本机部署使用说明》。
"""

import argparse
import ctypes
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, cast

ROOT = Path(__file__).resolve().parents[3]

# bms_core 源码根：脚本在仓库内运行，集合声明统一落插入序集合类（ConcurrentStable*）。
_SRC_ROOT = ROOT / "backend" / "libs" / "bms_core" / "src"
if str(_SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(_SRC_ROOT))

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList

DEFAULT_CLI = Path(r"D:\Seppia\bin\seppia.exe")
DEFAULT_HOME = Path(r"D:\Seppia")
MODEL_KEY_BASE = "base"
MODEL_KEY_HERETIC = "heretic"
BASE_MODEL_FILE_NAME = "Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf"
BASE_MODEL_SHARD2_NAME = "Qwen4-35B-A3B-UD-IQ4_XS-00002-of-00002.gguf"
HERETIC_MODEL_FILE_NAME = "Qwen4-35B-A3B-Uncensored-Heretic-v3-UD-IQ4_XS-00001-of-00002.gguf"
HERETIC_MODEL_SHARD2_NAME = "Qwen4-35B-A3B-Uncensored-Heretic-v3-UD-IQ4_XS-00002-of-00002.gguf"
VISION_FILE_NAME = "mmproj-BF16.gguf"
DRAFTER_DIR_NAME = "Qwen4-35B-A3B-DFlash2"
DEFAULT_BASE_MODEL_DIR = DEFAULT_HOME / "Models" / "qwen4-35b-a3b"
DEFAULT_HERETIC_MODEL_DIR = DEFAULT_HOME / "Models" / "qwen4-35b-a3b-heretic-v3"
DEFAULT_DRAFTER_DIR = DEFAULT_HOME / "Models" / DRAFTER_DIR_NAME
DEFAULT_KV_DIR = DEFAULT_HOME / "kv"
SERVICE_HOST = "127.0.0.1"
SERVICE_PORT = 8003
SERVICE_URL = f"http://{SERVICE_HOST}:{SERVICE_PORT}"
KV_DISK_BUDGET = "16gb"
#: 互斥的 Strata 服务：停止脚本与端口（同一张 4090 不同时跑两套模型）。
STRATA_STOP_SCRIPT = ROOT / "scripts" / "tools" / "strata" / "本机启动.py"
STRATA_PORT = 8080
STRATA_IMAGES: ConcurrentStableList[str] = ConcurrentStableList(("strata.exe", "strata-vision.exe"))

#: 档位 → 上下文长度（token）。
TIER_CONTEXT: ConcurrentStableDict[str, int] = ConcurrentStableDict(
    {
        "256k": 262144,
        "512k": 524288,
        "1m": 1048576,
        "heretic-512k": 524288,
        "heretic-1m": 1048576,
    }
)
#: 档位 → 模型键（基础模型 / 去审查 Heretic-v3）。
TIER_MODEL: ConcurrentStableDict[str, str] = ConcurrentStableDict(
    {
        "256k": MODEL_KEY_BASE,
        "512k": MODEL_KEY_BASE,
        "1m": MODEL_KEY_BASE,
        "heretic-512k": MODEL_KEY_HERETIC,
        "heretic-1m": MODEL_KEY_HERETIC,
    }
)
#: 模型键 → 必需文件名（主分片 / 第二分片 / 读图投影，均需同目录）。
MODEL_FILES: ConcurrentStableDict[str, ConcurrentStableList[str]] = ConcurrentStableDict(
    {
        MODEL_KEY_BASE: ConcurrentStableList((BASE_MODEL_FILE_NAME, BASE_MODEL_SHARD2_NAME, VISION_FILE_NAME)),
        MODEL_KEY_HERETIC: ConcurrentStableList((HERETIC_MODEL_FILE_NAME, HERETIC_MODEL_SHARD2_NAME, VISION_FILE_NAME)),
    }
)
MODEL_LABELS: ConcurrentStableDict[str, str] = ConcurrentStableDict(
    {
        MODEL_KEY_BASE: "Qwen4-35B-A3B UD-IQ4_XS 基础模型",
        MODEL_KEY_HERETIC: "Qwen4-35B-A3B Heretic-v3 UD-IQ4_XS 去审查模型",
    }
)
#: 默认档位由用户拍板：改为主力去审查 Heretic-v3 512K（基础三档仍可显式选择）。
DEFAULT_TIER = "heretic-512k"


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
    return Path(os.environ.get("SEPPIA_CLI") or DEFAULT_CLI)


def _home() -> Path:
    return Path(os.environ.get("SEPPIA_HOME") or DEFAULT_HOME)


def _model_dir(model_key: str) -> Path:
    if model_key == MODEL_KEY_HERETIC:
        return Path(os.environ.get("SEPPIA_HERETIC_MODEL_DIR") or DEFAULT_HERETIC_MODEL_DIR)
    return Path(os.environ.get("SEPPIA_MODEL_DIR") or DEFAULT_BASE_MODEL_DIR)


def _drafter_dir() -> Path:
    return Path(os.environ.get("SEPPIA_DRAFTER_DIR") or DEFAULT_DRAFTER_DIR)


def _kv_dir() -> Path:
    return Path(os.environ.get("SEPPIA_KV_DIR") or DEFAULT_KV_DIR)


def _logs_dir() -> Path:
    return _home() / "logs"


def _available_gib() -> float:
    status = _MemoryStatusEx()
    status.dwLength = ctypes.sizeof(_MemoryStatusEx)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
    return status.ullAvailPhys / 1024**3


def _gpu_free_gib() -> float | None:
    """查询第一块 NVIDIA 显卡当前空闲显存（GiB）；nvidia-smi 不可用时返回 None。"""
    try:
        done = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
            check=False,
            capture_output=True,
            timeout=10,
        )
    except OSError, subprocess.TimeoutExpired:
        return None
    lines = done.stdout.decode("utf-8", "replace").splitlines()
    if done.returncode != 0 or not lines:
        return None
    try:
        return float(lines[0].strip()) / 1024
    except ValueError:
        return None


def _pids_of(image: str) -> ConcurrentStableList[int]:
    """按镜像名列出进程号（tasklist CSV 输出）。"""
    out: ConcurrentStableList[int] = ConcurrentStableList()
    done = subprocess.run(
        ["tasklist", "/FI", f"IMAGENAME eq {image}", "/NH", "/FO", "CSV"],
        check=False,
        capture_output=True,
    )
    text = done.stdout.decode("utf-8", "replace")
    for line in text.splitlines():
        if not line.startswith('"'):
            continue
        cells = line.split('","')
        if len(cells) >= 2:
            raw = cells[1].strip('"')
            if raw.isdigit():
                out.append(int(raw))
    return out


def _kill_pids(pids: ConcurrentStableList[int]) -> None:
    for pid in pids:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], check=False, capture_output=True)


def _port_open(host: str, port: int, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _read_json(path: str, timeout: float = 10.0) -> ConcurrentStableDict[str, Any]:
    with urllib.request.urlopen(SERVICE_URL + path, timeout=timeout) as resp:
        raw: Any = json.loads(resp.read().decode("utf-8"))
    return ConcurrentStableDict(raw)


def _log_tail(path: Path, max_lines: int = 20) -> str:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    content = [line for line in lines if line.strip()]
    return "\n".join(content[-max_lines:])


def _print_log_tail(out_log: Path, err_log: Path) -> None:
    for label, path in (("stdout", out_log), ("stderr", err_log)):
        tail = _log_tail(path)
        if tail:
            print(f"      {label} 末尾：")
            print("      " + tail.replace("\n", "\n      "))


def _stop_strata() -> None:
    """[1/5] 启动前停掉互斥的 Strata 服务（没在跑就跳过，避免白等 CLI）。"""
    print("[1/5] 停止互斥的 Strata 服务 ...")
    running = bool(_pids_of("strata.exe") or _pids_of("strata-vision.exe")) or _port_open("127.0.0.1", STRATA_PORT)
    if not running:
        print("      没有运行中的 Strata 服务，跳过。")
        return
    if STRATA_STOP_SCRIPT.exists():
        env = dict(os.environ)
        env["PYTHONUTF8"] = "1"
        done = subprocess.run(
            [sys.executable, str(STRATA_STOP_SCRIPT), "--stop"],
            check=False,
            capture_output=True,
            env=env,
        )
        text = (done.stdout + b"\n" + done.stderr).decode("utf-8", "replace")
        tail = "\n".join(line for line in text.splitlines() if line.strip())[-600:]
        if tail:
            print("      " + tail.replace("\n", "\n      "))
        if done.returncode != 0:
            print(f"      Strata 停止脚本返回 {done.returncode}，继续兜底清理。")
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        left: ConcurrentStableList[int] = ConcurrentStableList()
        for image in STRATA_IMAGES:
            left.extend(_pids_of(image))
        if not left and not _port_open("127.0.0.1", STRATA_PORT):
            break
        time.sleep(1.0)
    left = ConcurrentStableList()
    for image in STRATA_IMAGES:
        left.extend(_pids_of(image))
    if left:
        print(f"      仍有残留 Strata 进程 {list(left)}，强制结束 ...")
        _kill_pids(left)
        time.sleep(2.0)
    print("      Strata 服务已停止。")


def _stop_service(step: str = "[2/5]") -> None:
    print(f"{step} 停止旧 Seppia 服务 ...")
    pids = _pids_of("seppia.exe")
    if not pids:
        print("      没有运行中的 Seppia 进程。")
        return
    print(f"      发现 seppia.exe：{list(pids)}，结束中 ...")
    _kill_pids(pids)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if not _pids_of("seppia.exe"):
            break
        time.sleep(0.5)
    left = _pids_of("seppia.exe")
    if left:
        print(f"      仍在运行 {list(left)}，再次强制结束 ...")
        _kill_pids(left)
        time.sleep(1.0)
    print("      进程已全部退出。")


def _wait_memory(min_gib: float, min_vram_gib: float, timeout: float) -> bool:
    """[3/5] 等可用物理内存与显卡空闲显存回到阈值（旧服务 / 互斥服务退出后释放有延迟）；返回是否达标。"""
    print("[3/5] 等可用内存与显存释放 ...")
    deadline = time.monotonic() + timeout
    while True:
        free = _available_gib()
        vram_free = _gpu_free_gib()
        vram_ok = min_vram_gib <= 0 or vram_free is None or vram_free >= min_vram_gib
        if free >= min_gib and vram_ok:
            vram_text = "不可用（跳过）" if vram_free is None else f"{vram_free:.1f} GiB"
            print(
                f"      可用内存 {free:.1f} GiB（阈值 {min_gib:.0f} GiB）、显存 {vram_text}"
                f"（阈值 {min_vram_gib:.0f} GiB），可以启动。"
            )
            return True
        if time.monotonic() >= deadline:
            vram_text = "不可用" if vram_free is None else f"{vram_free:.1f} GiB"
            print(
                f"      可用内存 {free:.1f} GiB（阈值 {min_gib:.0f} GiB）、显存 {vram_text}"
                f"（阈值 {min_vram_gib:.0f} GiB），等待超时，仍继续尝试启动。"
            )
            return False
        time.sleep(1.0)


def _launch(tier: str, timeout: float) -> tuple[bool, int]:
    """[4/5] 启动 seppia serve 并等到 /v1/models 可用；返回（是否成功, 进程号）。"""
    context = TIER_CONTEXT[tier]
    model_key = TIER_MODEL[tier]
    model_dir = _model_dir(model_key)
    model_file = MODEL_FILES[model_key][0]
    out_log = _logs_dir() / f"serve-{tier}.out.log"
    err_log = _logs_dir() / f"serve-{tier}.err.log"
    _logs_dir().mkdir(parents=True, exist_ok=True)
    _kv_dir().mkdir(parents=True, exist_ok=True)

    args: ConcurrentStableList[str] = ConcurrentStableList(
        [
            str(_cli()),
            "serve",
            str(model_dir / model_file),
            "--drafter",
            "hybrid",
            "--drafter-path",
            str(_drafter_dir()),
            "--ctx",
            str(context),
            "--host",
            SERVICE_HOST,
            "--port",
            str(SERVICE_PORT),
            "--kv-disk",
            str(_kv_dir()),
            "--kv-disk-budget",
            KV_DISK_BUDGET,
        ]
    )
    print(
        f"[4/5] 启动 {tier}（{MODEL_LABELS[model_key]}，上下文 {context} token，端口 {SERVICE_PORT}，草稿 hybrid）..."
    )
    creationflags = int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)) | int(
        getattr(subprocess, "CREATE_NO_WINDOW", 0)
    )
    with open(out_log, "wb") as out_fh, open(err_log, "wb") as err_fh:
        proc = subprocess.Popen(
            list(args),
            cwd=str(_home()),
            stdin=subprocess.DEVNULL,
            stdout=out_fh,
            stderr=err_fh,
            creationflags=creationflags,
            close_fds=True,
        )
    started = time.monotonic()
    deadline = started + timeout
    ready = False
    got = 0
    while time.monotonic() < deadline:
        code = proc.poll()
        if code is not None:
            print(f"      进程提前退出（退出码 {code}，耗时 {time.monotonic() - started:.1f} s）。")
            _print_log_tail(out_log, err_log)
            return False, proc.pid
        try:
            model = _read_json("/v1/models", timeout=2.0)["data"][0]
            got = int(model["max_model_len"])
            if got == context and model.get("state") in (None, "ready"):
                ready = True
                break
        except OSError, ValueError, KeyError, IndexError, TypeError:
            pass
        time.sleep(0.5)
    elapsed = time.monotonic() - started
    if not ready:
        print(f"      启动超时（{elapsed:.0f} s，max_model_len={got}，目标 {context}）。")
        _print_log_tail(out_log, err_log)
        _kill_pids(ConcurrentStableList([proc.pid]))
        return False, proc.pid
    print(f"      启动完成，耗时 {elapsed:.1f} s（PID {proc.pid}）。")
    banner = _log_tail(out_log, max_lines=12)
    if banner:
        print("      " + banner.replace("\n", "\n      "))
    print(f"      日志：{out_log} / {err_log}")
    return True, proc.pid


def _verify(tier: str) -> bool:
    """[5/5] 回读 /v1/models 与 /v1/stats，确认档位真的生效。"""
    print("[5/5] 回读服务状态 ...")
    want = TIER_CONTEXT[tier]
    try:
        model = _read_json("/v1/models", timeout=10.0)["data"][0]
    except (OSError, ValueError, KeyError, IndexError, TypeError) as exc:
        print(f"      ✗ 读取 /v1/models 失败：{exc}")
        return False
    got = int(model.get("max_model_len", 0))
    state = model.get("state", "?")
    if got != want:
        print(f"      ✗ max_model_len = {got}（目标 {want}）——档位未生效，检查是否旧进程仍在应答。")
        return False
    print(f"      ✓ max_model_len = {got}（目标 {want}） state = {state}")

    try:
        stats = _read_json("/v1/stats", timeout=10.0)
        gpu = cast(dict[str, Any], stats.get("gpu") or {})
        system = cast(dict[str, Any], stats.get("system") or {})
        moe = cast(dict[str, Any], stats.get("moe_cache") or {})
        kv = cast(dict[str, Any], stats.get("kv") or {})
        drafter = cast(dict[str, Any], stats.get("drafter") or {})
        drafter_label = str(drafter.get("label", "?"))
        vram_used = gpu.get("vram_used_bytes", 0) / 1024**3
        vram_total = gpu.get("vram_total_bytes", 0) / 1024**3
        ram_used = system.get("ram_used_bytes", 0) / 1024**3
        ram_total = system.get("ram_total_bytes", 0) / 1024**3
        print(
            f"      {stats.get('precision', '?')}  专家槽 {moe.get('live_slots', '?')}/{moe.get('max_slots', '?')}"
            f"  KV {kv.get('format', '?')}  {kv.get('max_tokens', '?')} token  加载 {stats.get('ready_s', 0):.1f} s"
        )
        print(f"      草稿：{drafter_label}")
        print(f"      显存 {vram_used:.2f} / {vram_total:.2f} GiB  内存 {ram_used:.1f} / {ram_total:.1f} GiB")
    except OSError, ValueError, TypeError, AttributeError:
        print("      （/v1/stats 暂不可用，不影响使用）")

    warm_files = sorted(_kv_dir().glob("*.warm.kv")) if _kv_dir().exists() else []
    if warm_files:
        total_mib = sum(path.stat().st_size for path in warm_files) / 1024**2
        print(f"      KV 目录预热文件 {len(warm_files)} 个（合计 {total_mib:.1f} MiB，多档共用同一目录）")
    else:
        print("      未发现预热前缀文件（可停服务后跑 `seppia warmup --preset opencode`）。")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description="启动 / 切换本机 Seppia 推理服务的上下文档位")
    parser.add_argument(
        "tier",
        nargs="?",
        choices=sorted(TIER_CONTEXT),
        default=None,
        help=f"上下文档位（缺省 {DEFAULT_TIER}）",
    )
    parser.add_argument("--stop", action="store_true", help="只停止 Seppia 服务，不启动")
    parser.add_argument(
        "--min-free-gb",
        type=float,
        default=20.0,
        help="启动前要求的最小可用内存（GiB）",
    )
    parser.add_argument("--memory-timeout", type=float, default=90.0, help="等待内存与显存释放的最长秒数")
    parser.add_argument(
        "--min-free-vram-gb",
        type=float,
        default=20.0,
        help="启动前要求的显卡最小空闲显存（GiB；0 表示不检查）",
    )
    parser.add_argument(
        "--launch-timeout",
        type=float,
        default=300.0,
        help="启动（含加载模型）的最长秒数",
    )
    args = parser.parse_args()
    tier = args.tier or DEFAULT_TIER

    if args.stop:
        _stop_service("[1/1]")
        print("[完成] Seppia 服务已停止。")
        return 0

    cli = _cli()
    model_key = TIER_MODEL[tier]
    model_dir = _model_dir(model_key)
    drafter_dir = _drafter_dir()
    missing: ConcurrentStableList[str] = ConcurrentStableList()
    if not cli.exists():
        missing.append(str(cli))
    for name in MODEL_FILES[model_key]:
        if not (model_dir / name).exists():
            missing.append(str(model_dir / name))
    if not drafter_dir.exists():
        missing.append(str(drafter_dir))
    if missing:
        print("[失败] 缺少 Seppia 运行所需文件：")
        for path in missing:
            print(f"      - {path}")
        print(
            "      路径可用 SEPPIA_CLI / SEPPIA_MODEL_DIR（基础模型） / "
            "SEPPIA_HERETIC_MODEL_DIR（去审查模型） / SEPPIA_DRAFTER_DIR 覆盖。"
        )
        return 1

    _stop_strata()
    _stop_service("[2/5]")
    _wait_memory(args.min_free_gb, args.min_free_vram_gb, args.memory_timeout)
    ok, _pid = _launch(tier, args.launch_timeout)
    if not ok:
        print(
            "[失败] 启动未完成。可先跑 `seppia doctor <主模型.gguf>` 检查侧车文件，"
            f"并查看 {_logs_dir()}\\serve-{tier}.err.log。"
        )
        return 1
    if not _verify(tier):
        return 1
    print(f"[完成] {tier} 已就绪：{SERVICE_URL}/v1（OpenCode 里选 seppia 的同档条目）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""单服务进程包装入口（15_07 详细设计 D2）。

由全局测试宿主以 `python -m tests_support.system_host_service --service <键> --log-dir <目录>`
拉起：在导入任何服务模块 / `bms_core` 之前启动覆盖率采集（行 + 分支），启动跨平台控制文件
线程响应宿主刷盘请求，然后调用生产入口 `run_service(ApplicationFactory)`。

覆盖率分片命名：`<BMS_COVERAGE_DATA>.svc<pid>`（与 pytest 纯数字分片区分）。
"""

from __future__ import annotations

import argparse
import contextlib
import importlib
import json
import os
import sys
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

__all__ = ("main",)


def _start_coverage(service: str) -> Any:
    """在服务包导入前启动覆盖率采集（未设置覆盖率环境变量时返回 None）。"""
    base = os.environ.get("BMS_COVERAGE_DATA", "").strip()
    source_raw = os.environ.get("BMS_COVERAGE_SOURCE", "").strip()
    if not base or not source_raw:
        return None
    try:
        from coverage import Coverage
    except Exception as exc:  # pragma: no cover - 依赖缺失时显式失败（不得静默无采集）
        raise RuntimeError(f"服务进程覆盖率采集启动失败（缺 coverage 包）：{exc}") from exc
    data_file = f"{base}.svc{os.getpid()}"
    source = [item.strip() for item in source_raw.split(",") if item.strip()]
    coverage = Coverage(data_file=data_file, branch=True, source=source or None)
    coverage.start()
    os.environ["BMS_TEST_SERVICE_COVERAGE_SHARD"] = data_file
    print(f"[system_host_service] 覆盖率采集已启动：service={service} shard={data_file}", flush=True)
    return coverage


def _write_json_atomic(path: Path, payload: Mapping[str, object]) -> None:
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(temp, path)


def _start_flush_controller(
    service: str, log_dir: Path, coverage: Any, stop_requested: threading.Event
) -> threading.Event:
    """启动控制文件监听线程（跨平台）：

    - `<service>.flush`（token）→ 刷盘覆盖率并写 `<service>.flush.ack`；
    - `<service>.stop`（token）→ 置位程序化停机请求（`serve_service` 轮询后走摘流 + 优雅停机）
      并写 `<service>.stop.ack`。
    """
    log_dir.mkdir(parents=True, exist_ok=True)
    stop_event = threading.Event()
    flush_request = log_dir / f"{service}.flush"
    flush_ack = log_dir / f"{service}.flush.ack"
    stop_request = log_dir / f"{service}.stop"
    stop_ack = log_dir / f"{service}.stop.ack"
    shard = os.environ.get("BMS_TEST_SERVICE_COVERAGE_SHARD", "")

    def _ack(path: Path, token: str, status: str, error: str = "") -> None:
        _write_json_atomic(
            path,
            {
                "token": token,
                "status": status,
                "pid": os.getpid(),
                "service": service,
                "shard": shard,
                "error": error,
                "at": time.time(),
            },
        )

    def _loop() -> None:
        # 忽略本进程启动前遗留的控制文件（上一轮同目录运行的旧 token）
        last_flush = flush_request.read_text(encoding="utf-8").strip() if flush_request.is_file() else ""
        last_stop = stop_request.read_text(encoding="utf-8").strip() if stop_request.is_file() else ""
        while not stop_event.is_set():
            try:
                if flush_request.is_file():
                    token = flush_request.read_text(encoding="utf-8").strip()
                    if token and token != last_flush:
                        last_flush = token
                        if coverage is None:
                            _ack(flush_ack, token, "disabled")
                        else:
                            coverage.save()
                            _ack(flush_ack, token, "flushed")
                if stop_request.is_file():
                    token = stop_request.read_text(encoding="utf-8").strip()
                    if token and token != last_stop:
                        last_stop = token
                        stop_requested.set()
                        _ack(stop_ack, token, "signaled")
            except Exception as exc:  # 控制通道失败写入 ack 供宿主识别，不静默吞掉
                with contextlib.suppress(Exception):
                    _ack(flush_ack, last_flush or "unknown", "error", f"{type(exc).__name__}: {exc}")
            stop_event.wait(0.1)

    thread = threading.Thread(target=_loop, name=f"control-{service}", daemon=True)
    thread.start()
    return stop_event


def _flush_final(coverage: Any, service: str, log_dir: Path) -> None:
    """进程退出前最终刷盘一次（有采集器才保存）。"""
    if coverage is None:
        return
    try:
        coverage.save()
        shard = os.environ.get("BMS_TEST_SERVICE_COVERAGE_SHARD", "")
        ack = {
            "token": "final",
            "status": "flushed",
            "pid": os.getpid(),
            "service": service,
            "shard": shard,
            "at": time.time(),
        }
        _write_json_atomic(log_dir / f"{service}.final.ack", ack)
    except Exception as exc:  # pragma: no cover - 退出期异常只记录
        print(f"[system_host_service] 最终刷盘失败：{type(exc).__name__}: {exc}", flush=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="全局测试宿主单服务进程包装器")
    parser.add_argument("--service", required=True, help="服务键（如 txn）")
    parser.add_argument("--log-dir", default="", help="日志/控制文件目录")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    service = str(args.service)
    log_dir = Path(args.log_dir) if args.log_dir else Path(os.environ.get("BMS_TEST_SYSTEM_LOG_DIR", "."))
    if os.environ.get("BMS_TEST_SYSTEM_FAIL_SERVICE", "").strip() == service:
        sys.stderr.write(f"[system_host_service] 故障注入：服务 {service} 启动前失败\n")
        sys.stderr.flush()
        return 3
    coverage = _start_coverage(service)
    stop_requested = threading.Event()
    stop_event = _start_flush_controller(service, log_dir, coverage, stop_requested)
    try:
        if sys.platform == "win32":
            # psycopg 异步驱动不支持 Windows 默认 ProactorEventLoop；宿主包装器统一切 Selector
            import asyncio
            import warnings

            with warnings.catch_warnings():
                warnings.simplefilter("ignore", DeprecationWarning)
                asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())  # pyright: ignore[reportDeprecated]
        from tests_support.system_manifest import SERVICE_MODULES

        module_name = SERVICE_MODULES.get(service)
        if module_name is None:
            raise RuntimeError(f"未登记服务键：{service}")
        module = importlib.import_module(module_name)
        factory = module.ApplicationFactory
        from bms_core.core.run import run_service

        run_service(factory, stop_requested=stop_requested.is_set)
        return 0
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 1
    except BaseException as exc:
        sys.stderr.write(f"[system_host_service] 服务 {service} 启动失败：{type(exc).__name__}: {exc}\n")
        sys.stderr.flush()
        return 1
    finally:
        stop_event.set()
        _flush_final(coverage, service, log_dir)
        if coverage is not None:
            with contextlib.suppress(Exception):
                coverage.stop()


if __name__ == "__main__":
    raise SystemExit(main())

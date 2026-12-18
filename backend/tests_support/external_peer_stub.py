"""外部对端替身进程（15_07 P3）：回环 HTTP 桩，承接本仓测试缺失的外部对端调用。

作用：
- 事件平台数据面 `/api/v1/msg/publish`：返回 200（`MsgEventPublisher` 按 200 判定成功），
  产品端仍使用 `[event].provider = "msg"` 与真实消息平台适配器；
- OTLP/HTTP `/v1/traces`：返回 200，`OtelTracer` 走真实 OpenTelemetry 导出链路；
- 其余路径返回 200 JSON，供健康探针使用。

不自带业务语义、不落库；由全局测试宿主以独立子进程拉起并在停止阶段回收。
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

__all__ = ("main",)


class _StubHandler(BaseHTTPRequestHandler):
    """最小 HTTP 桩：统一 200 JSON，不落盘不校验业务体。"""

    protocol_version = "HTTP/1.1"

    def _respond(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        if length > 0:
            self.rfile.read(length)
        payload = json.dumps({"code": 0, "data": {"ok": True}}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:
        """GET / 健康探针等统一 200。"""
        self._respond()

    def do_POST(self) -> None:
        """POST 事件发布 / OTLP 导出等统一 200。"""
        self._respond()

    def log_message(self, format: str, *args: object) -> None:
        """静默标准访问日志（宿主已重定向进程 stdout 到 peer 日志）。"""
        del format, args


def build_parser() -> argparse.ArgumentParser:
    """构建参数解析器。"""
    parser = argparse.ArgumentParser(description="外部对端替身 HTTP 服务（回环）")
    parser.add_argument("--port", required=True, type=int, help="监听回环端口")
    parser.add_argument("--stop-file", required=True, help="宿主停止控制文件路径")
    return parser


def main(argv: list[str] | None = None) -> int:
    """启动桩服务并轮询停止控制文件。"""
    args = build_parser().parse_args(argv)
    stop_file = Path(args.stop_file)
    stop_file.unlink(missing_ok=True)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), _StubHandler)
    thread = threading.Thread(target=server.serve_forever, name="external-peer-http", daemon=True)
    thread.start()
    print(f"[external_peer_stub] listening=127.0.0.1:{args.port} stop_file={stop_file}", flush=True)
    try:
        while not stop_file.is_file():
            time.sleep(0.05)
    except KeyboardInterrupt:
        pass
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)
        print("[external_peer_stub] stopped", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

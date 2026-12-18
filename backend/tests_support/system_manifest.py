# pyright: reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnnecessaryIsInstance=false, reportUnsupportedDunderAll=false, reportPrivateUsage=false, reportAttributeAccessIssue=false
# 理由：运行清单为动态 JSON 结构，校验函数做运行期字段类型判定；集合实现按插入序动态迭代。
"""全局测试宿主运行清单与共享契约（15_07 详细设计 §3.3 / §8.2）。

本模块不导入任何服务包；服务键与服务目录同源（`SERVICE_CATALOG`）。
运行清单只记录地址 / 进程号 / 日志 / 覆盖率基址 / 非敏感初始化摘要，不写凭据与密钥。
"""

from __future__ import annotations

import json
import os
import socket
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenSet,
    ConcurrentStableList,
)
from bms_core.services.module_registry import SERVICE_CATALOG

__all__ = (
    "MANIFEST_ENV",
    "RUN_ID_ENV",
    "SCHEMA_VERSION",
    "SECRETS_ENV",
    "SERVICE_MODULES",
    "ManifestError",
    "ServiceRecord",
    "SystemManifest",
    "default_log_dir",
    "default_manifest_path",
    "new_run_id",
    "read_manifest",
    "repo_root",
    "runtime_dir",
    "secrets_path",
    "service_keys",
    "status_manifest",
    "validate_manifest_ready",
    "write_manifest",
)

SCHEMA_VERSION = 2
"""运行清单结构版本（2：增 `external_peers` 外部替身记录；读取方不匹配即报错）。"""

MANIFEST_ENV = "BMS_TEST_SYSTEM_MANIFEST"
"""运行清单绝对路径环境变量。"""

RUN_ID_ENV = "BMS_TEST_RUN_ID"
"""测试运行唯一标识环境变量。"""

SECRETS_ENV = "BMS_TEST_SYSTEM_SECRETS"
"""宿主生成的测试密钥文件路径（受控本地文件，不进清单 / 日志 / 仓库）。"""

SERVICE_MODULES: ConcurrentStableDict[str, str] = ConcurrentStableDict(
    {
        "platform": "bms_platform.main",
        "identity": "bms_identity.main",
        "tenant": "bms_tenant.main",
        "txn": "bms_txn.main",
        "ai": "bms_ai.main",
        "file": "bms_file.main",
        "notification": "bms_notification.main",
        "report": "bms_report.main",
        "search": "bms_search.main",
    }
)
"""服务键 → 服务应用工厂模块（`ApplicationFactory`）。"""

PLATFORM_HOSTED_SERVICES: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet({"workflow"})
"""由 platform 进程承载、无独立服务进程的服务键。"""

PLATFORM_FIRST = "platform"
"""最先启动并等待就绪的服务键（保证其他服务启动校验时平台目录已就绪）。"""


class ManifestError(RuntimeError):
    """运行清单缺失 / 无效 / 与当前结构不匹配。"""


def repo_root() -> Path:
    """bms 仓库根（本文件位于 `backend/tests_support/` 下）。"""
    return Path(__file__).resolve().parents[2]


def runtime_dir() -> Path:
    """宿主运行目录（仓内缓存目录，已 gitignore）。"""
    directory = repo_root() / ".cache" / "test" / "system_host"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def default_manifest_path() -> Path:
    """默认运行清单路径（可由 `BMS_TEST_SYSTEM_MANIFEST` 覆盖）。"""
    override = os.environ.get(MANIFEST_ENV, "").strip()
    return Path(override) if override else runtime_dir() / "runtime.json"


def default_log_dir(run_id: str) -> Path:
    """本次运行的日志目录：`.cache/test/system_host/<run_id>/`。"""
    directory = runtime_dir() / run_id
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def secrets_path(run_id: str) -> Path:
    """宿主生成的测试密钥文件（仅本机受控文件，不入清单 / 日志 / 仓库）。"""
    return default_log_dir(run_id) / "secrets.json"


def new_run_id() -> str:
    """生成运行标识（缺省 `BMS_TEST_RUN_ID` 或时间戳 + 随机段）。"""
    raw = os.environ.get(RUN_ID_ENV, "").strip()
    if raw:
        return raw
    return f"{time.strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:8]}"


def service_keys() -> ConcurrentStableList[str]:
    """按服务目录序返回本仓启用独立进程的服务键（9 个）。"""
    keys: ConcurrentStableList[str] = ConcurrentStableList()
    for record in SERVICE_CATALOG:
        key = record.service_key
        if not key or key in PLATFORM_HOSTED_SERVICES:
            continue
        keys.add(key)
    return keys


@dataclass(frozen=True)
class ServiceRecord:
    """运行清单中的单个服务记录。"""

    base_url: str
    health_url: str
    ready_url: str
    pid: int
    port: int
    log_path: str
    status: str = "running"

    def to_dict(self) -> ConcurrentStableDict[str, object]:
        return ConcurrentStableDict(
            {
                "base_url": self.base_url,
                "health_url": self.health_url,
                "ready_url": self.ready_url,
                "pid": self.pid,
                "port": self.port,
                "log_path": self.log_path,
                "status": self.status,
            }
        )

    @classmethod
    def from_dict(cls, raw: Any) -> ServiceRecord:
        if not isinstance(raw, dict):
            raise ManifestError("服务记录必须是对象")
        mapping = cast("dict[str, Any]", raw)
        for field_name in ("base_url", "health_url", "ready_url", "log_path", "status"):
            if not isinstance(mapping.get(field_name), str):
                raise ManifestError(f"服务记录字段 {field_name} 必须是字符串")
        for field_name in ("pid", "port"):
            value = mapping.get(field_name)
            if not isinstance(value, int) or isinstance(value, bool):
                raise ManifestError(f"服务记录字段 {field_name} 必须是整数")
        return cls(
            base_url=cast("str", mapping["base_url"]),
            health_url=cast("str", mapping["health_url"]),
            ready_url=cast("str", mapping["ready_url"]),
            pid=cast("int", mapping["pid"]),
            port=cast("int", mapping["port"]),
            log_path=cast("str", mapping["log_path"]),
            status=cast("str", mapping["status"]),
        )


@dataclass(frozen=True)
class SystemManifest:
    """运行清单（结构与详细设计 §3.3 一致）。"""

    schema_version: int
    run_id: str
    started_at: str
    services: ConcurrentStableDict[str, ServiceRecord] = field(default_factory=ConcurrentStableDict)
    coverage_data_file: str = ""
    init: ConcurrentStableDict[str, object] = field(default_factory=ConcurrentStableDict)
    external_peers: ConcurrentStableDict[str, ServiceRecord] = field(default_factory=ConcurrentStableDict)

    def to_dict(self) -> ConcurrentStableDict[str, object]:
        services: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        for key, record in self.services.items():
            services.set(key, record.to_dict())
        peers: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        for key, record in self.external_peers.items():
            peers.set(key, record.to_dict())
        return ConcurrentStableDict(
            {
                "schema_version": self.schema_version,
                "run_id": self.run_id,
                "started_at": self.started_at,
                "services": services,
                "external_peers": peers,
                "coverage_data_file": self.coverage_data_file,
                "init": self.init,
            }
        )

    def base_url(self, service_key: str) -> str:
        record = self.services.get(service_key)
        if record is None:
            available = "、".join(self.services)
            raise ManifestError(f"运行清单无服务 `{service_key}`（可用：{available or '无'}）")
        return record.base_url


def _validate_init_summary(raw: Any) -> ConcurrentStableDict[str, object]:
    if not isinstance(raw, dict):
        raise ManifestError("init 必须是对象")
    mapping = cast("dict[str, Any]", raw)
    for key in ("services", "tenants", "databases"):
        value = mapping.get(key)
        if not isinstance(value, list):
            raise ManifestError(f"init.{key} 必须是列表")
    return ConcurrentStableDict(mapping)


def _json_ready(value: object) -> object:
    """把插入序集合递归转为可 JSON 序列化结构。"""
    if hasattr(value, "items") and callable(value.items):
        return {str(key): _json_ready(item) for key, item in value.items()}  # type: ignore[union-attr]
    if isinstance(value, (str, bytes)):
        return value
    if hasattr(value, "__iter__"):
        return [_json_ready(item) for item in value]  # type: ignore[union-attr]
    return value


def write_manifest(manifest: SystemManifest, path: Path | None = None) -> Path:
    """原子写运行清单（临时文件 + 同目录替换）。"""
    target = path or default_manifest_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    payload = _json_ready(manifest.to_dict())
    temp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, target)
    return target


def read_manifest(path: Path | None = None) -> SystemManifest:
    """读取并校验运行清单；缺失 / 非法 / 版本不符抛 `ManifestError`。"""
    target = path or default_manifest_path()
    if not target.is_file():
        raise ManifestError(
            f"运行清单不存在：{target}；请先启动全局测试宿主：python -m tests_support.test_system_host start"
        )
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ManifestError(f"运行清单不可读或 JSON 非法：{target}（{exc}）") from exc
    if not isinstance(raw, dict):
        raise ManifestError(f"运行清单顶层必须是对象：{target}")
    mapping = cast("dict[str, Any]", raw)
    version = mapping.get("schema_version")
    if not isinstance(version, int) or isinstance(version, bool):
        raise ManifestError("运行清单 schema_version 必须是整数")
    if version != SCHEMA_VERSION:
        raise ManifestError(f"运行清单结构版本不匹配：实际 {version}，期望 {SCHEMA_VERSION}（{target}）")
    run_id = mapping.get("run_id")
    started_at = mapping.get("started_at")
    coverage = mapping.get("coverage_data_file")
    if not isinstance(run_id, str) or not run_id:
        raise ManifestError("运行清单 run_id 必须是非空字符串")
    if not isinstance(started_at, str) or not started_at:
        raise ManifestError("运行清单 started_at 必须是非空字符串")
    if not isinstance(coverage, str):
        raise ManifestError("运行清单 coverage_data_file 必须是字符串")
    services_raw = mapping.get("services")
    if not isinstance(services_raw, dict):
        raise ManifestError("运行清单 services 必须是对象")
    services: ConcurrentStableDict[str, ServiceRecord] = ConcurrentStableDict()
    for key, value in cast("dict[str, Any]", services_raw).items():
        if not isinstance(key, str):
            raise ManifestError("运行清单服务键必须是字符串")
        services.set(key, ServiceRecord.from_dict(value))
    peers: ConcurrentStableDict[str, ServiceRecord] = ConcurrentStableDict()
    peers_raw = mapping.get("external_peers", {})
    if not isinstance(peers_raw, dict):
        raise ManifestError("运行清单 external_peers 必须是对象")
    for key, value in cast("dict[str, Any]", peers_raw).items():
        if not isinstance(key, str):
            raise ManifestError("运行清单外部替身键必须是字符串")
        peers.set(key, ServiceRecord.from_dict(value))
    return SystemManifest(
        schema_version=version,
        run_id=run_id,
        started_at=started_at,
        services=services,
        external_peers=peers,
        coverage_data_file=coverage,
        init=_validate_init_summary(mapping.get("init", {})),
    )


def _probe_ready(url: str, timeout: float = 2.0) -> tuple[bool, str]:
    """请求 `/readyz`（返回是否 200 与说明）。"""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            status = int(response.status)
            body = response.read(4096).decode("utf-8", errors="replace")
            return status == 200, f"HTTP {status} {body[:200]}"
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return False, f"{type(exc).__name__}: {exc}"


def validate_manifest_ready(manifest: SystemManifest) -> ConcurrentStableDict[str, str]:
    """校验全部服务 `/readyz` 就绪；返回不健康服务 → 原因（空表即全部健康）。"""
    unhealthy: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    for key, record in manifest.services.items():
        ok, detail = _probe_ready(record.ready_url)
        if not ok:
            unhealthy.set(key, detail)
    return unhealthy


def status_manifest(manifest: SystemManifest) -> tuple[bool, ConcurrentStableList[str]]:
    """检查进程存活 + `/readyz`，返回（是否全部健康, 逐服务状态行）。"""
    lines: ConcurrentStableList[str] = ConcurrentStableList()
    healthy = True
    for key, record in manifest.services.items():
        alive = _pid_alive(record.pid)
        ok, detail = _probe_ready(record.ready_url)
        state = "健康" if alive and ok else "不健康"
        if state != "健康":
            healthy = False
        lines.add(f"{key}: {state}（pid={record.pid}，端口={record.port}，探针：{detail}，日志={record.log_path}）")
    return healthy, lines


def _pid_alive(pid: int) -> bool:
    """进程是否存活（跨平台）。"""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)  # pyright: ignore[reportAttributeAccessIssue]
        if not handle:
            return False
        exit_code = ctypes.c_ulong()
        try:
            return bool(ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))) and (  # pyright: ignore[reportAttributeAccessIssue]
                exit_code.value == 259
            )
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)  # pyright: ignore[reportAttributeAccessIssue]
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def allocate_port(host: str = "127.0.0.1") -> int:
    """向操作系统申请一个回环空闲端口。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def coverage_data_file() -> str:
    """覆盖率数据基址（与 engkit.toml `[coverage].data_file` 同源，缺省仓库根 `.cache/coverage/.coverage`）。"""
    env = os.environ.get("BMS_COVERAGE_DATA", "").strip()
    if env:
        return env
    return str(repo_root() / ".cache" / "coverage" / ".coverage")


__all__ = tuple(  # pyright: ignore[reportAssignmentType]
    sorted(
        {
            "MANIFEST_ENV",
            "RUN_ID_ENV",
            "SCHEMA_VERSION",
            "SECRETS_ENV",
            "SERVICE_MODULES",
            "ManifestError",
            "ServiceRecord",
            "SystemManifest",
            "allocate_port",
            "coverage_data_file",
            "default_log_dir",
            "default_manifest_path",
            "new_run_id",
            "read_manifest",
            "repo_root",
            "runtime_dir",
            "secrets_path",
            "service_keys",
            "status_manifest",
            "validate_manifest_ready",
            "write_manifest",
        }
    )
)

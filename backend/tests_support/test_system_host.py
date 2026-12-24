# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnusedFunction=false, reportUnnecessaryComparison=false, reportAttributeAccessIssue=false
# 理由：宿主进程管理器使用 redis 同步客户端（类型桩缺省）与准备集检查助手，动态环境映射按运行期值校验。
"""全局测试宿主 CLI（15_07 详细设计 D1 / §3.2）。

入口：`python -m tests_support.test_system_host <start|status|stop|flush-coverage>`（工作目录 `backend/`）。

- `start`：全局初始化 → 检查真实 Redis → 一服务一进程启动 9 个后端服务（platform 先就绪，
  再起其余 8 个）→ 轮询 `/readyz` → 原子写运行清单并打印路径；
- `status`：校验清单 / 进程存活 / `/readyz`，输出逐服务状态；
- `stop`：触发覆盖率刷盘 → 逐服务优雅停止（超时强杀进程树）→ 收日志 → 清理清单与运行级 Redis 键；
- `flush-coverage`：通知每个服务包装器刷盘并等待确认。
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import cast
from urllib.parse import urlparse

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from tests_support import system_init
from tests_support.system_manifest import (
    MANIFEST_ENV,
    PLATFORM_FIRST,
    SCHEMA_VERSION,
    SECRETS_ENV,
    SERVICE_MODULES,
    ManifestError,
    ServiceRecord,
    SystemManifest,
    _pid_alive,
    allocate_port,
    coverage_data_file,
    default_log_dir,
    default_manifest_path,
    new_run_id,
    read_manifest,
    repo_root,
    secrets_path,
    service_keys,
    status_manifest,
    validate_manifest_ready,
    write_manifest,
)

__all__ = (
    "HostError",
    "build_host_environment",
    "build_parser",
    "flush_coverage",
    "main",
    "start_host",
    "status_host",
    "stop_host",
)

_DEFAULT_WAIT_SECONDS = 120.0
_DEFAULT_STOP_TIMEOUT = 30.0
_DEFAULT_FLUSH_TIMEOUT = 10.0
_DEFAULT_REDIS_DB = "15"
_REDIS_PREFIX_ROOT = "bms_test"


def _pause(seconds: float) -> None:
    """可中断等待（不使用 sleep 原语）。"""
    threading.Event().wait(seconds)


class HostError(RuntimeError):
    """宿主命令失败（含退出码）。"""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


def _load_deploy_env() -> ConcurrentStableDict[str, str]:
    values: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    for candidate in (
        repo_root() / "deploy" / ".env",
        Path.cwd() / "deploy" / ".env",
        Path.cwd().parent / "deploy" / ".env",
    ):
        if not candidate.is_file():
            continue
        for line in candidate.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            key, _, value = stripped.partition("=")
            values.set(key.strip(), value.strip().strip('"').strip("'"))
        break
    return values


def _base_test_url() -> str:
    raw = os.environ.get("BMS_TEST_DB_URL", "").strip()
    if raw:
        return raw
    env = _load_deploy_env()
    host = env.get("MJBK_IP", "")
    password = env.get("POSTGRES_TEST_PASSWORD", "")
    if not host or not password:
        raise HostError(1, "缺少测试 PostgreSQL 连接串：请设置 BMS_TEST_DB_URL 或 deploy/.env")
    from urllib.parse import quote

    port = env.get("POSTGRES_TEST_PORT", "") or "5432"
    return f"postgresql+psycopg://bms_test:{quote(password, safe='')}@{host}:{port}/bms_test_pg"


def _database_url_template(base_url: str, database: str) -> str:
    """把基础连接串的库名替换为指定库名 / 含占位的库名模板。"""
    from sqlalchemy.engine import make_url

    return make_url(base_url).set(database=database).render_as_string(hide_password=False)


def _redis_settings(run_id: str) -> tuple[str, str, str]:
    """返回（redis url, 逻辑库号, 运行级键前缀）。"""
    env = _load_deploy_env()
    db_raw = os.environ.get("BMS_TEST_REDIS_DB", "").strip() or env.get("BMS_TEST_REDIS_DB", "") or _DEFAULT_REDIS_DB
    raw = os.environ.get("BMS_TEST_REDIS_URL", "").strip()
    if raw:
        parsed = urlparse(raw)
        url = raw
        db = parsed.path.lstrip("/") or db_raw
    else:
        host = env.get("MJBK_IP", os.environ.get("MJBK_IP", ""))
        if not host:
            raise HostError(1, "缺少真实 Redis 地址：请设置 BMS_TEST_REDIS_URL 或 deploy/.env 的 MJBK_IP")
        db = db_raw
        url = f"redis://{host}:6379/{db}"
    prefix = f"{_REDIS_PREFIX_ROOT}_{run_id.replace('-', '_')}"
    return url, db, prefix


def _check_redis(url: str) -> None:
    parsed = urlparse(url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 6379
    try:
        with socket.create_connection((host, port), timeout=3.0) as sock:
            sock.sendall(b"*1\r\n$4\r\nPING\r\n")
            data = sock.recv(64)
            if b"PONG" not in data:
                raise OSError(f"非预期响应：{data!r}")
    except OSError as exc:
        raise HostError(1, f"真实 Redis 不可达（{host}:{port}）：{exc}") from exc


def _cleanup_redis_keys(url: str, prefix: str) -> int:
    try:
        import redis
    except Exception as exc:  # pragma: no cover - 依赖缺失
        raise HostError(1, f"清理 Redis 键需要 redis 客户端：{exc}") from exc
    client = redis.Redis.from_url(url, socket_timeout=3.0, socket_connect_timeout=3.0)
    removed = 0
    try:
        # 系统档真实 Redis 测试逻辑库：所有服务 / 测试进程键构造器统一使用运行级前缀，
        # 宿主只清理本次 run 前缀键（不同宿主 / 服务子流水线共享同一 Redis 库互不干扰）
        for key in client.scan_iter(match=f"{prefix}:*", count=500):
            removed += int(client.delete(key))
    except Exception as exc:
        raise HostError(1, f"清理运行级 Redis 键失败（前缀 {prefix}）：{type(exc).__name__}: {exc}") from exc
    finally:
        client.close()
    return removed


def _generate_secrets() -> ConcurrentStableDict[str, object]:
    import base64
    import secrets

    from joserfc.jwk import RSAKey

    user_key = RSAKey.generate_key(2048, private=True)
    user_public = user_key.as_pem(private=False).decode()
    user_private = user_key.as_pem(private=True).decode()
    service_key = RSAKey.generate_key(2048, private=True)
    service_public = service_key.as_pem(private=False).decode()
    service_private = service_key.as_pem(private=True).decode()
    cipher_key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii").rstrip("=")
    return ConcurrentStableDict(
        {
            "user": ConcurrentStableDict(
                {
                    "kid": "usr-test",
                    "algorithm": "RS256",
                    "public_key": user_public,
                    "private_key": user_private,
                }
            ),
            "service": ConcurrentStableDict(
                {
                    "kid": "svc-test",
                    "algorithm": "RS256",
                    "public_key": service_public,
                    "private_key": service_private,
                }
            ),
            "secret_cipher": ConcurrentStableDict({"kid": "sc-test", "key": cipher_key}),
        }
    )


def _plain_json(value: object) -> object:
    if hasattr(value, "items") and callable(value.items):
        return {str(key): _plain_json(item) for key, item in value.items()}  # type: ignore[union-attr]
    if isinstance(value, (str, bytes)):
        return value
    if hasattr(value, "__iter__"):
        return [_plain_json(item) for item in value]  # type: ignore[union-attr]
    return value


def _write_secrets(path: Path, secrets: ConcurrentStableDict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(_plain_json(secrets), ensure_ascii=False), encoding="utf-8")
    with contextlib.suppress(OSError):  # Windows 权限位有限
        os.chmod(path, 0o600)


def _secret_keys_json(secret: ConcurrentStableDict[str, object]) -> tuple[str, str]:
    kid = str(secret["kid"])
    return (
        json.dumps(
            {
                kid: {
                    "algorithm": str(secret["algorithm"]),
                    "public_key": str(secret["public_key"]),
                    "private_key": str(secret["private_key"]),
                }
            }
        ),
        kid,
    )


def _service_urls(ports: ConcurrentStableDict[str, int]) -> ConcurrentStableDict[str, ConcurrentStableList[str]]:
    instances: ConcurrentStableDict[str, ConcurrentStableList[str]] = ConcurrentStableDict()
    for key, port in ports.items():
        instances.set(key, ConcurrentStableList([f"http://127.0.0.1:{port}"]))
    return instances


def build_host_environment(
    run_id: str,
    ports: ConcurrentStableDict[str, int],
    secrets: ConcurrentStableDict[str, object],
    *,
    peer_url: str,
) -> ConcurrentStableDict[str, str]:
    """构造服务进程环境（不含凭据输出；凭据只在子进程 env 中）。"""
    base = _base_test_url()
    from ops.test_db import SYSTEM_DB_PREFIX, SYSTEM_PLATFORM_DATABASE, system_url_for

    platform_template = _database_url_template(base, SYSTEM_PLATFORM_DATABASE)
    tenant_template = _database_url_template(base, f"{SYSTEM_DB_PREFIX}_tenant_{{tenant}}")
    env: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    for key in os.environ:
        if not key.startswith("BMS_"):
            env.set(key, os.environ[key])
    redis_url, redis_db, redis_prefix = _redis_settings(run_id)
    user_keys, user_kid = _secret_keys_json(cast("ConcurrentStableDict[str, object]", secrets["user"]))
    service_keys_json, service_kid = _secret_keys_json(cast("ConcurrentStableDict[str, object]", secrets["service"]))
    cipher = cast("ConcurrentStableDict[str, object]", secrets["secret_cipher"])
    cipher_kid = str(cipher["kid"])
    cipher_keys_json = json.dumps({cipher_kid: str(cipher["key"])})
    archive_db = system_url_for(base, "bms_test_archive")
    instances: dict[str, list[str]] = {key: [f"http://127.0.0.1:{port}"] for key, port in ports.items()}
    instances["msg"] = [peer_url]
    instances_json = json.dumps(instances, ensure_ascii=False)
    fail_service = os.environ.get("BMS_TEST_SYSTEM_FAIL_SERVICE", "").strip()
    env.update(
        {
            "BMS_ENV": "test",
            "PYTHONUNBUFFERED": "1",
            "BMS_DATABASE__NAME_PREFIX": "bms_test",
            "BMS_DATABASE__PLATFORM__URL_TEMPLATE": platform_template,
            "BMS_DATABASE__TENANTS__URL_TEMPLATE": tenant_template,
            "BMS_DATABASE__ARCHIVE__URL": archive_db,
            "BMS_REDIS__URL": redis_url,
            "BMS_REDIS__DB": str(redis_db),
            "BMS_REDIS__KEY_PREFIX": redis_prefix,
            "BMS_SERVICE_CLIENT__INSTANCES": instances_json,
            "BMS_TRACER__OTLP_ENDPOINT": peer_url,
            "BMS_SECURITY__KEYS": user_keys,
            "BMS_SECURITY__ACTIVE_KID": user_kid,
            "BMS_SERVICE_TOKEN__KEYS": service_keys_json,
            "BMS_SERVICE_TOKEN__ACTIVE_KID": service_kid,
            "BMS_SECRET_CIPHER__KEYS": cipher_keys_json,
            "BMS_SECRET_CIPHER__ACTIVE_KID": cipher_kid,
            "BMS_TEST_RUN_ID": run_id,
            MANIFEST_ENV: str(default_manifest_path()),
            SECRETS_ENV: str(secrets_path(run_id)),
        }
    )
    if fail_service:
        env.set("BMS_TEST_SYSTEM_FAIL_SERVICE", fail_service)
    for coverage_key in ("BMS_COVERAGE_DATA", "BMS_COVERAGE_SOURCE"):
        raw = os.environ.get(coverage_key, "").strip()
        if raw:
            env.set(coverage_key, raw)
    return env


def _readiness(url: str, timeout: float = 2.0) -> tuple[bool, str]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            status = int(response.status)
            body = response.read(2048).decode("utf-8", errors="replace")
            return status == 200, f"HTTP {status} {body[:200]}"
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return False, f"{type(exc).__name__}: {exc}"


def _spawn_service(
    key: str,
    port: int,
    *,
    log_dir: Path,
    base_env: ConcurrentStableDict[str, str],
    secrets: ConcurrentStableDict[str, object],
) -> subprocess.Popen[bytes]:
    module = SERVICE_MODULES.get(key)
    if module is None:
        raise HostError(1, f"未登记服务模块：{key}")
    env = ConcurrentStableDict(base_env)
    env.set("BMS_APP__SERVICE", key)
    env.set("BMS_CONFIG_SOURCE__PROVIDER", "sql" if key == "platform" else "http")
    env.set("BMS_SERVER__HOST", "127.0.0.1")
    env.set("BMS_SERVER__PORT", str(port))
    for suffix in ("flush", "flush.ack", "stop", "stop.ack", "final.ack"):
        (log_dir / f"{key}.{suffix}").unlink(missing_ok=True)
    log_path = log_dir / f"{key}.log"
    log_file = open(log_path, "wb")  # noqa: SIM115 - 子进程继承后父进程立即关闭
    creationflags = 0
    start_new_session = False
    if os.name == "nt":
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        start_new_session = True
    command = [
        sys.executable,
        "-m",
        "tests_support.system_host_service",
        "--service",
        key,
        "--log-dir",
        str(log_dir),
    ]
    try:
        proc = subprocess.Popen(
            command,
            cwd=str(repo_root() / "backend"),
            env=dict(env),
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            creationflags=creationflags,
            start_new_session=start_new_session,
        )
    finally:
        log_file.close()
    return proc


def _spawn_external_peer(
    port: int,
    *,
    log_dir: Path,
    base_env: ConcurrentStableDict[str, str],
) -> subprocess.Popen[bytes]:
    """启动外部对端替身 HTTP 进程（msg 发布 / OTLP 导出共用回环端口）。"""
    stop_file = log_dir / "external_peer.stop"
    stop_file.unlink(missing_ok=True)
    log_path = log_dir / "external_peer.log"
    log_file = open(log_path, "wb")  # noqa: SIM115 - 子进程继承后父进程立即关闭
    creationflags = 0
    start_new_session = False
    if os.name == "nt":
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        start_new_session = True
    command = [
        sys.executable,
        "-m",
        "tests_support.external_peer_stub",
        "--port",
        str(port),
        "--stop-file",
        str(stop_file),
    ]
    try:
        return subprocess.Popen(
            command,
            cwd=str(repo_root() / "backend"),
            env=dict(base_env),
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            creationflags=creationflags,
            start_new_session=start_new_session,
        )
    finally:
        log_file.close()


def _log_tail(path: str, lines: int = 40) -> str:
    file = Path(path)
    if not file.is_file():
        return "（日志文件不存在）"
    try:
        content = file.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        return f"（日志不可读：{exc}）"
    return "\n".join(content[-lines:]) if content else "（日志为空）"


def _terminate_pid(pid: int, timeout: float) -> bool:
    """优雅停止单个服务进程（Windows：CTRL_BREAK_EVENT；POSIX：SIGTERM）；返回是否优雅退出。"""
    if pid <= 0 or not _pid_alive(pid):
        return True
    try:
        if os.name == "nt":
            sig = getattr(signal, "CTRL_BREAK_EVENT", None)
            if sig is not None:
                os.kill(pid, sig)
        else:
            os.kill(pid, signal.SIGTERM)
    except OSError:
        pass
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not _pid_alive(pid):
            return True
        _pause(0.1)
    return False


def _force_kill(pid: int) -> None:
    if pid <= 0 or not _pid_alive(pid):
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False)
    else:
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGKILL)


def _single_record(key: str, record: ServiceRecord) -> ConcurrentStableDict[str, ServiceRecord]:
    """构造单条记录映射（供 `_stop_records` 停止单个进程）。"""
    single: ConcurrentStableDict[str, ServiceRecord] = ConcurrentStableDict()
    single.set(key, record)
    return single


def _request_graceful_stop(key: str, record: ServiceRecord, token: str) -> None:
    """向服务包装器写停机请求文件（跨进程 / 跨控制台；包装器收到后走正常信号与 lifespan 退出）。"""
    log_dir = Path(record.log_path).parent
    request = log_dir / f"{key}.stop"
    try:
        temp = request.with_name(f".{request.name}.{os.getpid()}.tmp")
        temp.write_text(token, encoding="utf-8")
        os.replace(temp, request)
    except OSError:
        pass


def _stop_records(records: ConcurrentStableDict[str, ServiceRecord], timeout: float) -> ConcurrentStableList[str]:
    """统一等待上限的优雅停止（先向全部服务发控制文件停机请求，超时后强杀进程树）。"""
    problems: ConcurrentStableList[str] = ConcurrentStableList()
    token = f"stop-{os.getpid()}-{time.time_ns()}"
    ordered = list(records.items())
    # 停机顺序：先业务服务（反序），平台最后；先同时发请求，由各进程自行优雅收尾
    for key, record in reversed(ordered):
        if _pid_alive(record.pid):
            _request_graceful_stop(key, record, token)
    deadline = time.time() + timeout
    while time.time() < deadline:
        if not any(_pid_alive(record.pid) for _, record in ordered):
            return problems
        _pause(0.1)
    for key, record in reversed(ordered):
        if not _pid_alive(record.pid):
            continue
        _force_kill(record.pid)
        problems.add(f"{key}: 优雅停止超时已强杀（pid={record.pid}）")
    kill_deadline = time.time() + 5.0
    while time.time() < kill_deadline:
        if not any(_pid_alive(record.pid) for _, record in ordered):
            break
        _pause(0.1)
    for key, record in ordered:
        if _pid_alive(record.pid):
            problems.add(f"{key}: 强杀后仍存活（pid={record.pid}）")
    return problems


def _stale_manifest_cleanup(manifest_path: Path) -> None:
    """过期清单清理：终止残留进程并删除清单。"""
    try:
        existing = read_manifest(manifest_path)
    except ManifestError:
        manifest_path.unlink(missing_ok=True)
        return
    records: ConcurrentStableDict[str, ServiceRecord] = ConcurrentStableDict()
    for key, record in existing.services.items():
        if _pid_alive(record.pid):
            records.set(key, record)
    _stop_records(records, 5.0)
    peer_records: ConcurrentStableDict[str, ServiceRecord] = ConcurrentStableDict()
    for key, peer in existing.external_peers.items():
        if _pid_alive(peer.pid):
            peer_records.set(key, peer)
    _stop_records(peer_records, 5.0)
    manifest_path.unlink(missing_ok=True)


def _prepare_secrets(run_id: str) -> ConcurrentStableDict[str, object]:
    path = secrets_path(run_id)
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return ConcurrentStableDict(raw)
        except OSError, json.JSONDecodeError:
            pass
    secrets = _generate_secrets()
    _write_secrets(path, secrets)
    return secrets


def _cleanup_service_coverage_shards() -> None:
    """全局初始化前清理上一轮残留的服务进程覆盖率分片（engkit 单一实现）。

    Raises:
        HostError: engkit 不可用或清理失败（不静默跳过，避免旧分片污染本轮合并）。
    """
    try:
        from engkit.coverage import cleanup_service_shards
    except Exception as exc:
        raise HostError(1, f"清理服务覆盖率分片需要 engkit 工具包：{type(exc).__name__}: {exc}") from exc
    try:
        cleanup_service_shards(Path(coverage_data_file()))
    except Exception as exc:
        raise HostError(1, f"清理服务覆盖率分片失败：{type(exc).__name__}: {exc}") from exc


def _coverage_requested() -> bool:
    """当前宿主调用是否开启了覆盖率采集（与包装器读取的同一组环境变量）。"""
    data = os.environ.get("BMS_COVERAGE_DATA", "").strip()
    source = os.environ.get("BMS_COVERAGE_SOURCE", "").strip()
    return bool(data and source)


def _validate_flush_ack(key: str, ack: dict[str, object]) -> str | None:
    """校验单个服务的刷盘确认与分片文件，返回失败明细（通过返回 None）。

    Args:
        key: 服务键。
        ack: 包装器写入的确认对象。

    Returns:
        str | None: 失败说明；通过时为 None。
    """
    status = ack.get("status")
    if status == "disabled":
        if _coverage_requested():
            return f"{key}: 服务未启用覆盖率采集（分片缺失）"
        return None
    if status != "flushed":
        return f"{key}: {status} {ack.get('error', '')}".rstrip()
    shard = str(ack.get("shard") or "").strip()
    if not shard:
        return f"{key}: 刷盘确认缺少分片路径"
    if not Path(shard).is_file():
        return f"{key}: 覆盖率分片缺失：{shard}"
    return None


def start_host(
    *,
    run_id: str = "",
    wait_seconds: float = _DEFAULT_WAIT_SECONDS,
    log_dir: Path | None = None,
    manifest_path: Path | None = None,
) -> SystemManifest:
    """启动全局测试宿主（调用方捕获 `HostError`）。"""
    run_id = run_id or new_run_id()
    target_manifest = manifest_path or default_manifest_path()
    run_log_dir = log_dir or default_log_dir(run_id)
    run_log_dir.mkdir(parents=True, exist_ok=True)

    if target_manifest.is_file():
        try:
            existing = read_manifest(target_manifest)
        except ManifestError as exc:
            raise HostError(1, str(exc)) from exc
        healthy, _lines = status_manifest(existing)
        if healthy:
            raise HostError(
                1,
                f"已有有效宿主运行中：{target_manifest}；请复用或先执行 status / stop（status 命令："
                "python -m tests_support.test_system_host status）",
            )
        _stale_manifest_cleanup(target_manifest)

    _cleanup_service_coverage_shards()
    try:
        init_result = system_init.prepare_system_databases(run_id)
    except system_init.SystemInitError as exc:
        raise HostError(1, f"全局初始化失败：{exc}") from exc

    redis_url, _redis_db, redis_prefix = _redis_settings(run_id)
    _check_redis(redis_url)
    _cleanup_redis_keys(redis_url, redis_prefix)

    keys = service_keys()
    if any(key not in SERVICE_MODULES for key in keys):
        missing = [key for key in keys if key not in SERVICE_MODULES]
        raise HostError(1, f"服务目录存在未接线服务：{missing}")
    ordered = ConcurrentStableList([PLATFORM_FIRST])
    tenant_key = "tenant"
    if tenant_key in keys and tenant_key != PLATFORM_FIRST:
        ordered.add(tenant_key)
    ordered.extend(key for key in keys if key not in (PLATFORM_FIRST, tenant_key))
    ports: ConcurrentStableDict[str, int] = ConcurrentStableDict()
    for key in ordered:
        ports.set(key, allocate_port())
    peer_port = allocate_port()
    peer_url = f"http://127.0.0.1:{peer_port}"
    secrets = _prepare_secrets(run_id)
    base_env = build_host_environment(run_id, ports, secrets, peer_url=peer_url)

    started: ConcurrentStableDict[str, subprocess.Popen[bytes]] = ConcurrentStableDict()
    records: ConcurrentStableDict[str, ServiceRecord] = ConcurrentStableDict()
    peers: ConcurrentStableDict[str, ServiceRecord] = ConcurrentStableDict()
    peer_proc: subprocess.Popen[bytes] | None = None
    deadline = time.time() + wait_seconds

    def _wait_ready(key: str, proc: subprocess.Popen[bytes], port: int) -> None:
        ready_url = f"http://127.0.0.1:{port}/readyz"
        log_path = str(run_log_dir / f"{key}.log")
        last_detail = ""
        while time.time() < deadline:
            if proc.poll() is not None:
                raise HostError(
                    1,
                    f"服务 {key} 启动失败（退出码 {proc.returncode}）；日志：{log_path}\n--- 日志末尾 ---\n"
                    + _log_tail(log_path),
                )
            ok, last_detail = _readiness(ready_url)
            if ok:
                records.set(
                    key,
                    ServiceRecord(
                        base_url=f"http://127.0.0.1:{port}",
                        health_url=f"http://127.0.0.1:{port}/healthz",
                        ready_url=ready_url,
                        pid=proc.pid,
                        port=port,
                        log_path=log_path,
                        status="running",
                    ),
                )
                return
            _pause(0.25)
        raise HostError(
            1,
            f"服务 {key} /readyz 就绪超时（{wait_seconds:.0f}s，{last_detail}）；日志：{log_path}\n"
            "--- 日志末尾 ---\n" + _log_tail(log_path),
        )

    def _stop_peer() -> None:
        if peer_proc is not None:
            current = peers.get("external_peer")
            if current is not None:
                _stop_records(_single_record("external_peer", current), 5.0)
            elif peer_proc.poll() is None and not _terminate_pid(peer_proc.pid, 5.0):
                _force_kill(peer_proc.pid)

    try:
        peer_proc = _spawn_external_peer(peer_port, log_dir=run_log_dir, base_env=base_env)
        peer_log_path = str(run_log_dir / "external_peer.log")
        peer_health = f"{peer_url}/healthz"
        peer_deadline = time.time() + 15.0
        peer_detail = ""
        while time.time() < peer_deadline:
            if peer_proc.poll() is not None:
                raise HostError(
                    1,
                    f"外部对端替身启动失败（退出码 {peer_proc.returncode}）；日志：{peer_log_path}\n"
                    "--- 日志末尾 ---\n" + _log_tail(peer_log_path),
                )
            ok, peer_detail = _readiness(peer_health)
            if ok:
                break
            _pause(0.05)
        else:
            raise HostError(
                1,
                f"外部对端替身就绪超时（{peer_detail}）；日志：{peer_log_path}\n"
                "--- 日志末尾 ---\n" + _log_tail(peer_log_path),
            )
        peers.set(
            "external_peer",
            ServiceRecord(
                base_url=peer_url,
                health_url=peer_health,
                ready_url=peer_health,
                pid=peer_proc.pid,
                port=peer_port,
                log_path=peer_log_path,
                status="running",
            ),
        )
        deadline = time.time() + wait_seconds
        # 平台先就绪（其余服务的目录校验与拓扑分发依赖它）；tenant 次之（平台拓扑出口经它取租户注册），
        # 其余服务并行拉起后统一等待就绪（实测依赖顺序见实施记录）。
        for key in ordered[:2]:
            port = ports[key]
            proc = _spawn_service(key, port, log_dir=run_log_dir, base_env=base_env, secrets=secrets)
            started.set(key, proc)
            _wait_ready(key, proc, port)
        pending = ConcurrentStableList(ordered[2:])
        for key in pending:
            port = ports[key]
            proc = _spawn_service(key, port, log_dir=run_log_dir, base_env=base_env, secrets=secrets)
            started.set(key, proc)
        for key in pending:
            proc = started[key]
            _wait_ready(key, proc, ports[key])
    except BaseException as exc:
        # 任一服务 / 替身失败：停掉全部已起进程（先服务后替身），不留孤儿
        for _key, proc in reversed(list(started.items())):
            if proc.poll() is None and not _terminate_pid(proc.pid, 5.0):
                _force_kill(proc.pid)
        _stop_peer()
        if isinstance(exc, HostError):
            raise
        raise HostError(1, f"宿主启动失败：{type(exc).__name__}: {exc}") from exc

    # 运行清单 services 插入序按服务目录（与启动顺序解耦；启动顺序见上：platform → tenant → 其余）
    ordered_records: ConcurrentStableDict[str, ServiceRecord] = ConcurrentStableDict()
    for key in keys:
        ordered_records.set(key, records[key])
    # 全部就绪后再整体校验一次
    temp_manifest = SystemManifest(
        schema_version=SCHEMA_VERSION,
        run_id=run_id,
        started_at=datetime.now(UTC).isoformat(),
        services=ordered_records,
        external_peers=peers,
        coverage_data_file=coverage_data_file(),
        init=ConcurrentStableDict(
            {
                "services": init_result.services,
                "tenants": init_result.tenants,
                "databases": init_result.databases,
            }
        ),
    )
    try:
        unhealthy = validate_manifest_ready(temp_manifest)
        if unhealthy:
            details = "；".join(f"{key}: {detail}" for key, detail in unhealthy.items())
            raise HostError(1, f"启动后就绪复检失败：{details}")
        write_manifest(temp_manifest, target_manifest)
    except BaseException:
        _stop_records(records, 5.0)
        _stop_peer()
        raise
    return temp_manifest


def status_host(manifest_path: Path | None = None) -> int:
    try:
        manifest = read_manifest(manifest_path)
    except ManifestError as exc:
        print(f"[system_host] {exc}", file=sys.stderr)
        return 2
    healthy, lines = status_manifest(manifest)
    for line in lines:
        print(f"[system_host] {line}")
    return 0 if healthy else 1


def flush_coverage(
    manifest_path: Path | None = None, timeout: float = _DEFAULT_FLUSH_TIMEOUT
) -> tuple[int, ConcurrentStableList[str]]:
    try:
        manifest = read_manifest(manifest_path)
    except ManifestError as exc:
        return 2, ConcurrentStableList([str(exc)])
    failures: ConcurrentStableList[str] = ConcurrentStableList()
    token = f"{os.getpid()}-{time.time_ns()}"
    log_dirs: ConcurrentStableDict[str, Path] = ConcurrentStableDict()
    for key, record in manifest.services.items():
        log_dir = Path(record.log_path).parent
        log_dirs.set(key, log_dir)
        request = log_dir / f"{key}.flush"
        temp = request.with_name(f".{request.name}.{os.getpid()}.tmp")
        temp.write_text(token, encoding="utf-8")
        os.replace(temp, request)
    deadline = time.time() + timeout
    for key, log_dir in log_dirs.items():
        ack_path = log_dir / f"{key}.flush.ack"
        while time.time() < deadline:
            if ack_path.is_file():
                try:
                    ack = json.loads(ack_path.read_text(encoding="utf-8"))
                except OSError, json.JSONDecodeError:
                    ack = {}
                if ack.get("token") == token:
                    problem = _validate_flush_ack(key, ack)
                    if problem is not None:
                        failures.add(problem)
                    break
            _pause(0.1)
        else:
            failures.add(f"{key}: 刷盘确认超时")
    if failures:
        return 1, failures
    return 0, failures


def stop_host(
    *,
    manifest_path: Path | None = None,
    timeout: float = _DEFAULT_STOP_TIMEOUT,
    flush_timeout: float = _DEFAULT_FLUSH_TIMEOUT,
) -> int:
    target = manifest_path or default_manifest_path()
    try:
        manifest = read_manifest(target)
    except ManifestError as exc:
        print(f"[system_host] {exc}", file=sys.stderr)
        return 2
    code, flush_failures = flush_coverage(target, flush_timeout)
    if flush_failures:
        print(f"[system_host] 覆盖率刷盘未全部确认：{'；'.join(flush_failures)}")
    problems = _stop_records(manifest.services, timeout)
    # 服务停完后回收外部替身端口（服务优雅退出期间仍可导出链路 / 发布事件到替身）
    if manifest.external_peers:
        for item in _stop_records(manifest.external_peers, timeout):
            problems.add(item)
    try:
        redis_url, _db, prefix = _redis_settings(manifest.run_id)
        removed = _cleanup_redis_keys(redis_url, prefix)
        print(f"[system_host] 已清理运行级 Redis 键 {removed} 个（前缀 {prefix}）")
    except HostError as exc:
        problems.add(str(exc))
    residual = [key for key, record in manifest.services.items() if _pid_alive(record.pid)]
    if residual:
        problems.add(f"残留进程：{', '.join(f'{key}(pid={manifest.services[key].pid})' for key in residual)}")
    peer_residual = [key for key, record in manifest.external_peers.items() if _pid_alive(record.pid)]
    if peer_residual:
        problems.add(
            f"残留外部替身进程：{', '.join(f'{key}(pid={manifest.external_peers[key].pid})' for key in peer_residual)}"
        )
    target.unlink(missing_ok=True)
    for line in problems:
        print(f"[system_host] {line}", file=sys.stderr)
    return 1 if (problems or code == 1) else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="全局测试宿主（15_07）")
    sub = parser.add_subparsers(dest="command", required=True)
    start = sub.add_parser("start", help="初始化并启动 9 个后端服务")
    start.add_argument("--run-id", default="")
    start.add_argument("--wait-seconds", type=float, default=_DEFAULT_WAIT_SECONDS)
    start.add_argument("--log-dir", default="")
    start.add_argument("--manifest", default="")
    for name, help_text in (("status", "查看宿主状态"), ("stop", "停止宿主"), ("flush-coverage", "刷盘服务覆盖率")):
        sub_parser = sub.add_parser(name, help=help_text)
        sub_parser.add_argument("--manifest", default="")
        if name == "stop":
            sub_parser.add_argument("--timeout", type=float, default=_DEFAULT_STOP_TIMEOUT)
            sub_parser.add_argument("--force", action="store_true", help="跳过优雅等待（直接强杀）")
        if name == "flush-coverage":
            sub_parser.add_argument("--timeout", type=float, default=_DEFAULT_FLUSH_TIMEOUT)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    manifest_path = Path(args.manifest) if getattr(args, "manifest", "") else None
    if args.command == "start":
        try:
            manifest = start_host(
                run_id=args.run_id,
                wait_seconds=args.wait_seconds,
                log_dir=Path(args.log_dir) if args.log_dir else None,
                manifest_path=manifest_path,
            )
        except HostError as exc:
            print(f"[system_host] {exc}", file=sys.stderr)
            return exc.code
        except Exception as exc:  # 参数 / 环境错误与启动异常分开
            print(f"[system_host] 启动失败：{type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        path = manifest_path or default_manifest_path()
        print(f"[system_host] 已启动 {len(manifest.services)} 个服务，运行清单：{path}")
        for key, record in manifest.services.items():
            print(f"[system_host] {key}: {record.base_url} pid={record.pid} 日志={record.log_path}")
        return 0
    if args.command == "status":
        return status_host(manifest_path)
    if args.command == "flush-coverage":
        code, failures = flush_coverage(manifest_path, args.timeout)
        for line in failures:
            print(f"[system_host] {line}", file=sys.stderr)
        if code == 0:
            print("[system_host] 全部服务覆盖率刷盘已确认")
        return code
    if args.command == "stop":
        return stop_host(manifest_path=manifest_path, timeout=args.timeout)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())

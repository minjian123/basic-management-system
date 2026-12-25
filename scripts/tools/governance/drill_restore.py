#!/usr/bin/env python3
"""恢复演练治理脚本（《项目规划说明》§25.3 L1 执行链 · 架构 33 §8 备份与恢复 · 概要 31）。

**只读报告 + 临时目标治理脚本**：默认不修改代码 / 文档 / 业务数据、不发起网络请求；把备份产物
（本地 `tar.gz` / 对象 key / 执行记录主键，三选一）恢复到**临时目标**、完成多层完整性校验、
始终清理本次运行临时目录并输出耗时与 RTO ≤ 4 小时 / RPO ≤ 1 小时目标对照（仅报告，不改阈值）。
`--record` 显式开启且演练通过时，经 05_03 的恢复演练登记接口登记 `restore_verified_at`
（不直写业务表；不内置账号密码登录；不回显令牌与响应原文）。

安全护栏（无强制覆盖 / 跳过开关）：

- 临时目标默认落工作区根 `tmp/drill_restore/<UTC时间戳>-<随机>/`（非工作区结构退系统临时目录）；
- 在用路径 = 后端配置解析（`[database]` SQLite 路径 / 目录、`[storage].options.root`）+ 静态护栏
  （仓根、`backend`、`deploy`、`frontend`、`bms文档`、`database`、`.git`、`scripts`、`ops`、`test`）；
- 运行目录 / 目标与在用路径相等、位于其内、为其祖先，或目标已存在 → 拒绝（退出码 2，未开始恢复）；
- 无论成功失败在 `finally` 清理本次运行目录；清理失败判异常（退出码 1）并记入遗留项。

校验与引擎分派（口径同 05_02 产物形态）：

- 归档清单 `manifest.json` 可读、目标类别 `db / minio`、执行器引擎分派；
- `local`（SQLite / 本地归档）→ 复用 `LocalBackupExecutor.restore` 解包校验（成员大小 + SHA256）
  与 SQLite 完整性检查；
- `mysql / postgres / dm8` → 预留连接配置驱动的临时库恢复驱动接口，本阶段输出「不可用」并注明
  真机三库演练归部署阶段（计划 §7 第 4 项），不伪造通过；
- 恢复后校验：SQLite 逐库表数量（任一库 0 表判异常）与行数汇总；对象类产物 `objects/` 成员数量；
- 依赖 / 配置 / 数据源缺失逐项降级「不可用」（计入失败，退出码 1），不伪造通过。

用法（在仓库根执行；Windows 用仓内 venv 解释器）::

    python3 scripts/tools/governance/drill_restore.py --archive ./backup.tar.gz
    python3 scripts/tools/governance/drill_restore.py --log-id 123456 --record --json
    python3 scripts/tools/governance/drill_restore.py --object-key bms:global:backups:1/2.tar.gz
    python3 scripts/tools/governance/drill_restore.py --temp-root tmp/drill_restore --backend-python <解释器>

退出码：0 = 演练通过（`--record` 开启时登记成功）；1 = 演练异常 / 不可用 / 登记或清理失败；
2 = 参数 / 用法错误或安全护栏拒绝（未开始恢复）。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

# bms_core 源码根：脚本在仓库内运行，集合声明统一落插入序集合类（ConcurrentStable*）。
_SRC_ROOT = Path(__file__).resolve().parents[3] / "backend" / "libs" / "bms_core" / "src"
if str(_SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(_SRC_ROOT))

from bms_core.core.concurrent import (  # noqa: E402
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.serialization import normalize_collections  # noqa: E402

STATUS_PASS = "pass"
STATUS_FAIL = "fail"
STATUS_UNAVAILABLE = "unavailable"

STATUS_LABELS = ConcurrentStableDict(
    {
        STATUS_PASS: "通过",
        STATUS_FAIL: "异常",
        STATUS_UNAVAILABLE: "不可用",
    }
)
"""检查项状态枚举 → 中文报告标签。"""

VERDICT_LABELS = ConcurrentStableDict(
    {
        STATUS_PASS: "通过",
        STATUS_FAIL: "异常",
        STATUS_UNAVAILABLE: "不可用",
    }
)
"""演练结论枚举 → 中文报告标签。"""

SUMMARY_KEYS = ConcurrentStableDict(
    {
        STATUS_PASS: "passed",
        STATUS_FAIL: "failed",
        STATUS_UNAVAILABLE: "unavailable",
    }
)
"""检查项状态枚举 → JSON `summary` 计数键。"""

RECORD_STATUS_SKIPPED = "skipped"
RECORD_STATUS_PASS = "pass"
RECORD_STATUS_FAIL = "fail"
RECORD_STATUS_UNAVAILABLE = "unavailable"

RTO_TARGET_SECONDS = 4 * 60 * 60
"""恢复时间目标 RTO（秒，4 小时；《架构设计 33》§8 / 《概要设计 31》；只报告不改阈值）。"""

RPO_TARGET_SECONDS = 60 * 60
"""恢复点目标 RPO（秒，1 小时；《架构设计 33》§8 / 《概要设计 31》；只报告不改阈值）。"""

HTTP_TIMEOUT_SECONDS = 20
PROBE_TIMEOUT_SECONDS = 60

PROBE_FLAG = "--internal-artifact-probe"
INUSE_PROBE_FLAG = "--internal-env-probe"
PROBE_SOURCE_FLAG = "--probe-source"
PROBE_REF_FLAG = "--probe-ref"
PROBE_OUTPUT_FLAG = "--probe-output"

ENV_UNAVAILABLE_MARKER = "GOVERNANCE_ENV_UNAVAILABLE:"
ARTIFACT_MISSING_MARKER = "GOVERNANCE_ARTIFACT_MISSING:"
PYTHONPATH_ENV = "PYTHONPATH"

ENV_API_BASE_URL = "BMS_DRILL_API_BASE_URL"
ENV_ACCESS_TOKEN = "BMS_DRILL_ACCESS_TOKEN"
ENV_BACKEND_PYTHON = "BMS_BACKEND_PYTHON"
IDEMPOTENCY_KEY_PREFIX = "drill-restore"
RESTORE_VERIFY_PATH = "/api/v1/backup/logs/{log_id}/restore-verify"

LOCAL_ENGINE = "local"
DRIVER_LOCAL = "local"
DRIVER_THREE_DB = "three_db"
THREE_DB_ENGINES = ConcurrentStableFrozenList(("mysql", "postgres", "dm8"))
SUPPORTED_KINDS = ConcurrentStableFrozenList(("db", "minio"))
SOURCE_ARCHIVE = "archive"
SOURCE_OBJECT_KEY = "object_key"
SOURCE_LOG_ID = "log_id"

DEFAULT_TEMP_ROOT_NAME = "drill_restore"
SYSTEM_TEMP_ROOT_NAME = "bms-drill-restore"
RUN_ARTIFACT_FILE_NAME = "artifact.tar.gz"
RUN_RESTORE_DIR_NAME = "restore"

STATIC_IN_USE_RELATIVES = ConcurrentStableFrozenList(
    (".", "backend", "deploy", "frontend", "bms文档", "database", ".git", "scripts", "ops", "test")
)
"""静态在用目录护栏（与配置解析结果合并使用）。"""

ARTIFACT_MISSING_DETAILS = ConcurrentStableDict(
    {
        "object_not_found": "对象存储产物不存在",
        "log_not_found": "执行记录不存在或已软删",
        "log_file_key_empty": "执行记录缺少产物对象 key",
    }
)
"""探针「产物 / 记录缺失」标记代号 → 固定中文原因。"""

_REDACTED = "[已脱敏]"
_URL_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s'\"，。；;]+")
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_TOKEN_RE = re.compile(r"\b(?:glpat|glrt|gldt|glimt|glsoat)-[A-Za-z0-9_-]+", re.IGNORECASE)
_SECRET_ASSIGN_RE = re.compile(r"(?i)\b[a-z0-9_]*(?:password|passwd|pwd|secret|token|api_key)[a-z0-9_]*\s*[=:]\s*\S+")
_URL_CREDENTIAL_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.\-]*://)([^:@/\s]+):([^@/\s]+)@")
_USERID_RE = re.compile(r"(?i)\buserid\s*=\s*[^\s;,]+@[^\s;,]*")
_SAFE_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_MISSING_CODE_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_ISO_DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}")
_SQLITE_URL_MARKER = ":///"


class DrillAbortError(Exception):
    """参数 / 安全护栏拒绝（退出码 2，不执行恢复）。"""


class DrillUnavailableError(Exception):
    """依赖 / 数据源不可用（计入检查项「不可用」）。"""


class _ArtifactMissing(Exception):
    """内部探针：产物或执行记录缺失（退出码 4）。"""

    def __init__(self, code: str) -> None:
        """初始化。

        Args:
            code: 缺失代号（见 `ARTIFACT_MISSING_DETAILS`）。
        """
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Options:
    """脚本运行选项。

    Attributes:
        root: 仓库根目录（绝对路径）。
        as_json: 是否输出结构化 JSON。
        archive: 本地归档路径（与 `object_key` / `log_id` 三选一）。
        object_key: 对象存储产物 key。
        log_id: 备份执行记录主键。
        temp_root: 临时目标根（空串取默认）。
        env_file: 环境键值文件（`deploy/.env`）。
        api_base_url: 登记接口基址（命令行显式值）。
        access_token: 登记访问令牌（命令行显式值）。
        record: 是否显式开启登记。
        backend_python: 后端子进程解释器。
    """

    root: Path
    as_json: bool
    archive: str
    object_key: str
    log_id: int | None
    temp_root: str
    env_file: Path
    api_base_url: str
    access_token: str
    record: bool
    backend_python: str


@dataclass(frozen=True)
class DrillItem:
    """单项检查结果。

    Attributes:
        item_id: 项标识（`target / source / manifest / restore / verify / cleanup`）。
        name: 中文项名。
        status: `pass / fail / unavailable`。
        evidence: 固定中文证据摘要。
        reason: 异常或不可用原因（固定中文文案，必要时附校验后的异常类名）。
    """

    item_id: str
    name: str
    status: str
    evidence: str
    reason: str = ""


@dataclass(frozen=True)
class ArtifactSource:
    """产物来源解析结果（仅内存流转，payload 不进入报告）。"""

    status: str
    evidence: str
    reason: str = ""
    payload: bytes | None = None
    log_meta: ConcurrentStableFrozenDict[str, object] | None = None
    size: int | None = None


@dataclass(frozen=True)
class ManifestInfo:
    """归档清单解析结果。"""

    kind: str
    engine: str
    entries_count: int
    created_at: str


@dataclass(frozen=True)
class ArchiveSupport:
    """归档能力依赖集合（`load_archive_support` 装配，单测可替换）。"""

    read_manifest: object
    local_restore: object
    dump_failed: type[BaseException]
    conflict: type[BaseException]
    invalid_target: type[BaseException]
    unsupported: type[BaseException]


@dataclass(frozen=True)
class ProbeOutcome:
    """后端子进程产物探针结果。

    Attributes:
        status: `pass / fail / unavailable`。
        detail: 固定中文摘要（含校验后的异常类名）。
        log_meta: 执行记录字段（仅 `--log-id`）。
    """

    status: str
    detail: str
    log_meta: ConcurrentStableFrozenDict[str, object] | None = None


@dataclass(frozen=True)
class ProcessResult:
    """子进程执行结果（`None` 表示无法启动或超时）。"""

    returncode: int
    stdout: str
    stderr: str


@dataclass(frozen=True)
class RtoRpoMetrics:
    """耗时与 RTO / RPO 对照指标与阈值。"""

    duration_ms: int | None
    rto_target_seconds: int
    rpo_target_seconds: int
    rpo_reference_seconds: int | None
    rpo_scope: str


@dataclass(frozen=True)
class RecordOutcome:
    """恢复演练登记结果。

    Attributes:
        enabled: 是否显式开启 `--record`。
        status: `skipped / pass / fail / unavailable`。
        detail: 固定中文说明（非通过时为「演练通过、登记未完成（...）」等）。
    """

    enabled: bool
    status: str
    detail: str


@dataclass(frozen=True)
class HttpRecordResult:
    """登记接口响应归一结果（不含响应原文）。"""

    kind: str
    http_status: int | None = None
    code: int | None = None


@dataclass(frozen=True)
class DrillReport:
    """恢复演练报告。"""

    generated_at: str
    root: str
    ref_type: str
    ref: str
    artifact_size: int | None
    log_meta: ConcurrentStableFrozenDict[str, object] | None
    items: ConcurrentStableFrozenList[DrillItem]
    metrics: RtoRpoMetrics
    record: RecordOutcome
    leftovers: ConcurrentStableFrozenList[str]


@dataclass(frozen=True)
class _StepsResult:
    """阶段执行汇总（清理前）。"""

    items: ConcurrentStableFrozenList[DrillItem]
    size: int | None
    log_meta: ConcurrentStableFrozenDict[str, object] | None
    duration_ms: int | None
    rpo_time: str | None


def utc_now() -> datetime:
    """当前 UTC 时刻（供测试 monkeypatch）。

    Returns:
        datetime: 带 UTC 时区的当前时刻。
    """
    return datetime.now(UTC)


def _safe_exception_name(exc: BaseException) -> str:
    """异常类名（仅合法标识符，否则回落固定文案）。"""
    name = type(exc).__name__
    return name if _SAFE_NAME_RE.match(name) else "未知异常"


def parse_env_file(path: Path) -> ConcurrentStableDict[str, str]:
    """读取键值型环境文件（缺失返回空表；去掉成对引号）。

    Args:
        path: 环境文件路径。

    Returns:
        ConcurrentStableDict[str, str]: 键值表。
    """
    values: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    if not path.is_file():
        return values
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if not key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values.set(key, value)
    return values


def effective_env(env_file: Path) -> ConcurrentStableDict[str, str]:
    """合并环境文件与进程环境变量（进程环境优先）。

    Args:
        env_file: 环境文件路径。

    Returns:
        ConcurrentStableDict[str, str]: 生效环境映射（只在内存中使用，不输出）。
    """
    values = parse_env_file(env_file)
    for key, value in os.environ.items():
        text = value.strip()
        if text:
            values.set(key, text)
    return values


def resolve_backend_python(root: Path, explicit: str = "") -> str:
    """解析后端子进程解释器。

    Args:
        root: 仓库根目录。
        explicit: 命令行显式指定（优先）。

    Returns:
        str: 后端解释器路径（显式 → 环境变量 → 仓内 venv → 当前解释器）。
    """
    if explicit.strip():
        return explicit.strip()
    env_python = os.environ.get(ENV_BACKEND_PYTHON, "").strip()
    if env_python:
        return env_python
    candidates = (
        Path("backend") / ".venv" / "Scripts" / "python.exe",
        Path("backend") / ".venv" / "bin" / "python",
    )
    for relative in candidates:
        candidate = root / relative
        if candidate.is_file():
            return str(candidate)
    return sys.executable


def redact_text(text: str) -> str:
    """输出前统一脱敏：连接串内嵌凭据 / DM8 USERID / URL / IPv4 / 令牌前缀 / 密钥赋值片段。

    Args:
        text: 待输出文本。

    Returns:
        str: 脱敏后的文本（原文不残留）。
    """
    redacted = _URL_CREDENTIAL_RE.sub(r"\1***:***@", text)
    redacted = _USERID_RE.sub("USERID=***@", redacted)
    redacted = _URL_RE.sub(_REDACTED, redacted)
    redacted = _IPV4_RE.sub(_REDACTED, redacted)
    redacted = _TOKEN_RE.sub(_REDACTED, redacted)
    return _SECRET_ASSIGN_RE.sub(_REDACTED, redacted)


def run_process(
    cmd: ConcurrentStableList[str],
    *,
    cwd: Path,
    timeout: int,
    env: ConcurrentStableDict[str, str] | None = None,
) -> ProcessResult | None:
    """执行只读子进程（无法启动或超时返回 `None`）。

    Args:
        cmd: 命令与参数。
        cwd: 工作目录。
        timeout: 超时秒数。
        env: 子进程环境（缺省沿用当前进程环境）。

    Returns:
        ProcessResult | None: 执行结果；启动失败 / 超时返回 `None`。
    """
    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
            check=False,
        )
    except OSError, subprocess.TimeoutExpired:
        return None
    return ProcessResult(proc.returncode, proc.stdout or "", proc.stderr or "")


def _build_backend_env(root: Path) -> ConcurrentStableDict[str, str]:
    """构造后端子进程环境（前置后端目录与 bms_core 源码路径）。"""
    backend = root / "backend"
    existing = os.environ.get(PYTHONPATH_ENV, "")
    parts: ConcurrentStableList[str] = ConcurrentStableList([str(backend), str(backend / "libs" / "bms_core" / "src")])
    if existing:
        parts.add(existing)
    env: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    for key, value in os.environ.items():
        env.set(key, value)
    env.set(PYTHONPATH_ENV, os.pathsep.join(parts))
    return env


def _normalized_path(path: Path | str) -> str:
    """路径比较用规范化文本（绝对、去尾分隔、大小写归一）。"""
    return os.path.normcase(os.path.normpath(os.path.abspath(os.fspath(path))))


def _abs_path(path: Path | str) -> Path:
    """绝对路径对象（不解析符号链接，归一化冗余段）。"""
    return Path(os.path.abspath(os.path.normpath(os.fspath(path))))


def paths_overlap(left: Path | str, right: Path | str) -> bool:
    """两路径是否相等或互为祖先 / 子目录（Windows 大小写不敏感）。

    Args:
        left: 路径 A。
        right: 路径 B。

    Returns:
        bool: 重叠 True。
    """
    a = _normalized_path(left)
    b = _normalized_path(right)
    return a == b or a.startswith(b + os.sep) or b.startswith(a + os.sep)


def static_in_use_paths(root: Path) -> ConcurrentStableList[Path]:
    """静态在用目录护栏（仓根、源码 / 部署 / 文档 / 数据库 / 版本库等）。

    Args:
        root: 仓库根目录。

    Returns:
        ConcurrentStableList[Path]: 绝对路径清单。
    """
    paths: ConcurrentStableList[Path] = ConcurrentStableList()
    for relative in STATIC_IN_USE_RELATIVES:
        paths.add(_abs_path(root / relative))
    return paths


def resolve_default_temp_root(root: Path) -> Path:
    """默认临时目标根：工作区根 `tmp/drill_restore`（非工作区结构退系统临时目录）。

    Args:
        root: 仓库根目录。

    Returns:
        Path: 临时目标根（绝对路径）。
    """
    parent = root.parent
    if (parent / "AGENTS.md").is_file() and (parent / "scripts").is_dir():
        return _abs_path(parent / "tmp" / DEFAULT_TEMP_ROOT_NAME)
    return _abs_path(Path(tempfile.gettempdir()) / SYSTEM_TEMP_ROOT_NAME)


def resolve_temp_root(root: Path, explicit: str) -> Path:
    """解析临时目标根（显式相对 `<root>` 解析，空串取默认）。

    Args:
        root: 仓库根目录。
        explicit: 命令行 `--temp-root` 原值。

    Returns:
        Path: 临时目标根（绝对路径）。
    """
    raw = explicit.strip()
    if not raw:
        return resolve_default_temp_root(root)
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = root / candidate
    return _abs_path(candidate)


def new_run_id(now: datetime) -> str:
    """生成本次运行唯一标识（UTC 秒级时间戳 + 8 位随机十六进制）。

    Args:
        now: 当前时刻。

    Returns:
        str: 运行标识。
    """
    stamp = now.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{uuid.uuid4().hex[:8]}"


def resolve_archive_path(root: Path, value: str) -> Path:
    """解析本地归档路径（相对 `<root>`，空串返回根目录占位便于判不存在）。"""
    raw = value.strip()
    candidate = Path(raw) if raw else Path("")
    if not candidate.is_absolute():
        candidate = root / candidate
    return _abs_path(candidate)


def guard_reject_reason(
    *,
    run_dir: Path,
    target_dir: Path,
    temp_root: Path,
    in_use_paths: ConcurrentStableList[Path],
) -> str | None:
    """安全护栏判定（返回固定中文拒绝原因；通过返回 `None`）。

    Args:
        run_dir: 本次运行目录。
        target_dir: 本次恢复目标目录。
        temp_root: 临时目标根。
        in_use_paths: 在用路径集合（静态 + 配置解析）。

    Returns:
        str | None: 拒绝原因或 `None`。
    """
    for in_use in in_use_paths:
        if paths_overlap(temp_root, in_use):
            return "临时根目录与在用路径重叠"
    root_norm = _normalized_path(temp_root)
    run_norm = _normalized_path(run_dir)
    target_norm = _normalized_path(target_dir)
    if run_norm == root_norm or not run_norm.startswith(root_norm + os.sep):
        return "运行目录不在指定临时根目录内"
    if target_norm == run_norm or not target_norm.startswith(run_norm + os.sep):
        return "恢复目标不在本次运行目录内"
    if os.path.lexists(run_dir) or os.path.lexists(target_dir):
        return "临时目标已存在"
    return None


def describe_artifact_ref(options: Options) -> tuple[str, str]:
    """返回产物引用类型与展示标识。

    Args:
        options: 运行选项。

    Returns:
        tuple[str, str]: `(ref_type, ref)`。
    """
    if options.archive.strip():
        return SOURCE_ARCHIVE, options.archive.strip()
    if options.object_key.strip():
        return SOURCE_OBJECT_KEY, options.object_key.strip()
    if options.log_id is not None:
        return SOURCE_LOG_ID, str(options.log_id)
    return "", ""


def _parse_json_object(text: str) -> ConcurrentStableDict[str, object] | None:
    """解析 JSON 对象为稳定映射（非法 / 非对象返回 `None`，不抛异常）。"""
    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    if not isinstance(parsed, dict):
        return None
    result: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    for key, value in parsed.items():
        result.set(str(key), value)
    return result


def _marker_value(text: str, marker: str) -> str | None:
    """从子进程输出首行提取标记后的值（校验形态后返回）。"""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(marker):
            value = stripped[len(marker) :].strip()
            return value if value else None
    return None


def _marker_name(text: str, marker: str) -> str | None:
    """从子进程输出提取环境异常类名（合法标识符才返回）。"""
    value = _marker_value(text, marker)
    if value is None:
        return None
    return value if _SAFE_NAME_RE.match(value) else None


def _marker_missing_code(text: str) -> str | None:
    """从探针输出提取产物缺失代号（受限小写标识符才返回）。"""
    value = _marker_value(text, ARTIFACT_MISSING_MARKER)
    if value is None:
        return None
    return value if _MISSING_CODE_RE.match(value) else None


def probe_in_use_paths(options: Options) -> ConcurrentStableList[Path]:
    """经后端子进程解析配置中的在用路径（不可用时返回空表，保留静态护栏）。

    Args:
        options: 运行选项。

    Returns:
        ConcurrentStableList[Path]: 配置解析得到的在用路径清单。
    """
    resolved: ConcurrentStableList[Path] = ConcurrentStableList()
    if not (options.root / "backend").is_dir():
        return resolved
    command = ConcurrentStableList([options.backend_python, str(Path(__file__).resolve()), INUSE_PROBE_FLAG])
    result = run_process(
        command,
        cwd=options.root,
        timeout=PROBE_TIMEOUT_SECONDS,
        env=_build_backend_env(options.root),
    )
    if result is None or result.returncode != 0:
        return resolved
    parsed = _parse_json_object(result.stdout)
    if parsed is None:
        return resolved
    raw_paths = parsed.get("paths")
    if not isinstance(raw_paths, list):
        return resolved
    for raw in raw_paths:
        if isinstance(raw, str) and raw.strip():
            resolved.add(_abs_path(raw.strip()))
    return resolved


def collect_in_use_paths(options: Options) -> ConcurrentStableList[Path]:
    """合并在用路径（静态护栏 + 配置解析）。"""
    paths = static_in_use_paths(options.root)
    for item in probe_in_use_paths(options):
        paths.add(item)
    return paths


def load_archive_support() -> ArchiveSupport:
    """装配归档能力依赖（懒导入 `bms_core.backup`；依赖缺失抛 `DrillUnavailableError`）。

    Returns:
        ArchiveSupport: 归档读取与本地恢复能力集合。

    Raises:
        DrillUnavailableError: 归档模块导入失败。
    """
    try:
        from bms_core.backup.base import (
            BackupDumpFailedError,
            BackupInvalidTargetError,
            BackupRestoreConflictError,
            BackupRestoreUnsupportedError,
            RestoreRequest,
        )
        from bms_core.backup.local import LocalBackupExecutor
        from bms_core.backup.packaging import read_backup_manifest
    except Exception as exc:
        raise DrillUnavailableError(f"后端归档依赖不可用（{_safe_exception_name(exc)}）") from exc

    def _read_manifest(payload: bytes) -> object:
        return read_backup_manifest(payload)

    def _local_restore(payload: bytes, target_dir: str, kind: str) -> object:
        executor = LocalBackupExecutor()
        request = RestoreRequest(
            payload=payload,
            target_dir=target_dir,
            target_kind=kind,
            allow_overwrite=False,
        )
        return asyncio.run(executor.restore(request))

    return ArchiveSupport(
        read_manifest=_read_manifest,
        local_restore=_local_restore,
        dump_failed=BackupDumpFailedError,
        conflict=BackupRestoreConflictError,
        invalid_target=BackupInvalidTargetError,
        unsupported=BackupRestoreUnsupportedError,
    )


def resolve_restore_driver(engine: str) -> str:
    """按执行器引擎解析恢复驱动标识（三库预留驱动接口，未知返回 `unknown`）。

    Args:
        engine: 运行选项。

    Returns:
        str: `local` / `three_db` / `unknown`。
    """
    if engine == LOCAL_ENGINE:
        return DRIVER_LOCAL
    if engine in THREE_DB_ENGINES:
        return DRIVER_THREE_DB
    return "unknown"


def _manifest_step(payload: bytes) -> tuple[DrillItem, ManifestInfo | None, ArchiveSupport | None]:
    """清单步骤：加载归档能力、读取 manifest、校验目标类别与引擎分派。"""
    try:
        support = load_archive_support()
    except DrillUnavailableError as exc:
        return (
            DrillItem("manifest", "归档清单校验", STATUS_UNAVAILABLE, "无法读取归档清单", str(exc)),
            None,
            None,
        )
    try:
        raw = support.read_manifest(payload)
    except Exception as exc:
        if isinstance(exc, support.dump_failed):
            return (
                DrillItem("manifest", "归档清单校验", STATUS_FAIL, "归档清单损坏或缺失", "归档清单读取失败"),
                None,
                support,
            )
        return (
            DrillItem(
                "manifest",
                "归档清单校验",
                STATUS_UNAVAILABLE,
                "归档清单读取异常",
                f"清单读取异常（{_safe_exception_name(exc)}）",
            ),
            None,
            support,
        )
    if not isinstance(raw, ConcurrentStableDict):
        return (
            DrillItem("manifest", "归档清单校验", STATUS_FAIL, "归档清单格式异常", "归档清单不是对象"),
            None,
            support,
        )
    kind = raw.get("kind")
    if not isinstance(kind, str) or kind not in SUPPORTED_KINDS:
        return (
            DrillItem("manifest", "归档清单校验", STATUS_FAIL, "归档清单目标类别非法", "清单目标类别非法"),
            None,
            support,
        )
    engine_raw = raw.get("engine")
    if not isinstance(engine_raw, str) or not engine_raw.strip():
        return (
            DrillItem("manifest", "归档清单校验", STATUS_FAIL, "归档清单缺少执行器引擎", "清单缺少执行器引擎"),
            None,
            support,
        )
    engine = engine_raw.strip()
    entries = raw.get("entries")
    if not isinstance(entries, list):
        return (
            DrillItem("manifest", "归档清单校验", STATUS_FAIL, "归档清单成员清单缺失或非法", "清单成员清单非法"),
            None,
            support,
        )
    created_raw = raw.get("created_at")
    created_text = created_raw if isinstance(created_raw, str) else ""
    info = ManifestInfo(kind=kind, engine=engine, entries_count=len(entries), created_at=created_text)
    driver = resolve_restore_driver(engine)
    evidence = f"目标类别 {kind}，引擎 {engine}，成员 {info.entries_count} 个"
    if driver == DRIVER_LOCAL:
        return DrillItem("manifest", "归档清单校验", STATUS_PASS, evidence), info, support
    if driver == DRIVER_THREE_DB:
        return (
            DrillItem(
                "manifest",
                "归档清单校验",
                STATUS_UNAVAILABLE,
                evidence,
                "三库临时库恢复归部署阶段",
            ),
            info,
            support,
        )
    return (
        DrillItem(
            "manifest",
            "归档清单校验",
            STATUS_FAIL,
            f"目标类别 {kind}，成员 {info.entries_count} 个",
            "不支持的执行器引擎",
        ),
        info,
        support,
    )


def _restore_step(
    support: ArchiveSupport,
    payload: bytes,
    target_dir: Path,
    kind: str,
) -> tuple[DrillItem, object]:
    """恢复步骤：经 `LocalBackupExecutor.restore` 恢复到临时目标目录。"""
    try:
        result = support.local_restore(payload, str(target_dir), kind)
    except Exception as exc:
        if isinstance(exc, support.dump_failed):
            return (
                DrillItem(
                    "restore",
                    "恢复至临时目标",
                    STATUS_FAIL,
                    "归档损坏或校验失败",
                    f"恢复校验失败（{_safe_exception_name(exc)}）",
                ),
                None,
            )
        if isinstance(exc, support.conflict):
            return (
                DrillItem("restore", "恢复至临时目标", STATUS_FAIL, "恢复目标冲突或非空", "恢复目标不可用"),
                None,
            )
        if isinstance(exc, support.invalid_target):
            return (
                DrillItem("restore", "恢复至临时目标", STATUS_FAIL, "恢复目标类别非法", "恢复目标类别非法"),
                None,
            )
        if isinstance(exc, support.unsupported):
            return (
                DrillItem(
                    "restore",
                    "恢复至临时目标",
                    STATUS_UNAVAILABLE,
                    "未恢复",
                    f"执行器不支持临时目标恢复（{_safe_exception_name(exc)}）",
                ),
                None,
            )
        return (
            DrillItem(
                "restore",
                "恢复至临时目标",
                STATUS_UNAVAILABLE,
                "恢复未完成",
                f"恢复环境异常（{_safe_exception_name(exc)}）",
            ),
            None,
        )
    entries = getattr(result, "restored_entries", None)
    count = len(entries) if entries is not None else 0
    return (
        DrillItem(
            "restore",
            "恢复至临时目标",
            STATUS_PASS,
            f"已恢复成员 {count} 个（解包校验与 SQLite 完整性检查通过）",
        ),
        entries,
    )


def verify_restored(entries: object, target_dir: Path, kind: str) -> DrillItem:
    """恢复后校验：SQLite 库 / 表数量 / 行数统计；对象成员数量（0 表判异常）。

    Args:
        entries: 恢复结果成员清单。
        target_dir: 恢复目标目录。
        kind: 归档目标类别（`db` / `minio`）。

    Returns:
        DrillItem: 校验结果条目。
    """
    names: ConcurrentStableList[str] = ConcurrentStableList()
    if entries is not None:
        for item in entries:  # type: ignore[union-attr]
            names.add(str(item))
    if kind == "db":
        sqlite_names: ConcurrentStableList[str] = ConcurrentStableList(
            name for name in names if name.endswith(".sqlite")
        )
        if not sqlite_names:
            return DrillItem(
                "verify",
                "恢复后校验",
                STATUS_FAIL,
                "数据库产物未包含 SQLite 数据库文件",
                "无 SQLite 成员",
            )
        total_tables = 0
        total_rows = 0
        for name in sqlite_names:
            path = target_dir.joinpath(*name.split("/"))
            try:
                connection = sqlite3.connect(str(path))
                try:
                    raw_tables = connection.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
                    ).fetchall()
                    table_names: ConcurrentStableList[str] = ConcurrentStableList(
                        str(row[0]) for row in raw_tables if row and row[0] is not None
                    )
                    if not table_names:
                        return DrillItem(
                            "verify",
                            "恢复后校验",
                            STATUS_FAIL,
                            f"恢复库 {name} 表数量为 0",
                            "存在空数据库",
                        )
                    rows = 0
                    for table in table_names:
                        quoted = '"' + table.replace('"', '""') + '"'
                        value = connection.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()
                        if value:
                            rows += int(value[0] or 0)
                finally:
                    connection.close()
            except sqlite3.Error as exc:
                return DrillItem(
                    "verify",
                    "恢复后校验",
                    STATUS_FAIL,
                    f"恢复库 {name} 结构读取失败",
                    f"SQLite 异常（{_safe_exception_name(exc)}）",
                )
            except OSError as exc:
                return DrillItem(
                    "verify",
                    "恢复后校验",
                    STATUS_FAIL,
                    f"恢复库 {name} 不可读",
                    f"文件读取异常（{_safe_exception_name(exc)}）",
                )
            total_tables += len(table_names)
            total_rows += rows
        return DrillItem(
            "verify",
            "恢复后校验",
            STATUS_PASS,
            f"SQLite 库 {len(sqlite_names)} 个，表 {total_tables} 张，行 {total_rows} 行",
        )
    if kind == "minio":
        objects = [name for name in names if name.startswith("objects/")]
        if not objects:
            return DrillItem("verify", "恢复后校验", STATUS_PASS, "对象成员 0 个")
        return DrillItem("verify", "恢复后校验", STATUS_PASS, f"对象成员 {len(objects)} 个")
    return DrillItem("verify", "恢复后校验", STATUS_FAIL, "恢复目标类别非法", "不支持的校验类别")


def run_artifact_probe_command(
    options: Options,
    source: str,
    ref: str,
    output_path: Path,
) -> ProbeOutcome:
    """经后端子进程读取对象存储产物或执行记录对应产物。

    Args:
        options: 运行选项。
        source: `object` / `log`。
        ref: 对象 key 或记录主键字符串。
        output_path: 产物临时落盘路径（运行目录内）。

    Returns:
        ProbeOutcome: 探针归一结果。
    """
    if not (options.root / "backend").is_dir():
        return ProbeOutcome(STATUS_UNAVAILABLE, "后端目录缺失，无法读取产物")
    command = ConcurrentStableList(
        [
            options.backend_python,
            str(Path(__file__).resolve()),
            PROBE_FLAG,
            PROBE_SOURCE_FLAG,
            source,
            PROBE_REF_FLAG,
            ref,
            PROBE_OUTPUT_FLAG,
            str(output_path),
        ]
    )
    result = run_process(
        command,
        cwd=options.root,
        timeout=PROBE_TIMEOUT_SECONDS,
        env=_build_backend_env(options.root),
    )
    if result is None:
        return ProbeOutcome(STATUS_UNAVAILABLE, "产物读取子进程无法启动或超时")
    if result.returncode == 0:
        parsed = _parse_json_object(result.stdout)
        if parsed is None:
            return ProbeOutcome(STATUS_UNAVAILABLE, "产物读取子进程输出非法")
        size_raw = parsed.get("size")
        if isinstance(size_raw, bool) or not isinstance(size_raw, int) or size_raw < 0:
            return ProbeOutcome(STATUS_UNAVAILABLE, "产物读取子进程输出非法")
        log_raw = parsed.get("log")
        log_meta: ConcurrentStableFrozenDict[str, object] | None = None
        if log_raw is not None:
            if not isinstance(log_raw, dict):
                return ProbeOutcome(STATUS_UNAVAILABLE, "产物读取子进程输出非法")
            collected: ConcurrentStableDict[str, object] = ConcurrentStableDict()
            for key, value in log_raw.items():
                collected.set(str(key), value)
            log_meta = ConcurrentStableFrozenDict(collected)
        detail = "对象存储产物读取成功" if source == "object" else "执行记录与对应产物读取成功"
        return ProbeOutcome(STATUS_PASS, detail, log_meta)
    if result.returncode == 4:
        code = _marker_missing_code(result.stdout)
        detail = ARTIFACT_MISSING_DETAILS.get(code or "") or "产物或执行记录不存在"
        return ProbeOutcome(STATUS_FAIL, detail)
    if result.returncode == 3:
        name = _marker_name(result.stdout, ENV_UNAVAILABLE_MARKER)
        suffix = f"（{name}）" if name else ""
        return ProbeOutcome(STATUS_UNAVAILABLE, f"依赖缺失或配置 / 数据源不可用{suffix}")
    return ProbeOutcome(STATUS_UNAVAILABLE, f"产物读取子进程异常（退出码 {result.returncode}）")


def _resolve_source(
    options: Options,
    run_dir: Path,
    ref_type: str,
    ref: str,
) -> ArtifactSource:
    """产物来源解析（本地归档读取 / 对象 / 记录探针）。"""
    if ref_type == SOURCE_ARCHIVE:
        path = resolve_archive_path(options.root, options.archive)
        if not path.is_file():
            return ArtifactSource(STATUS_FAIL, "未取得产物", "本地备份产物不存在或不是文件")
        try:
            payload = path.read_bytes()
        except OSError as exc:
            return ArtifactSource(STATUS_FAIL, "未取得产物", f"本地备份产物不可读（{_safe_exception_name(exc)}）")
        size = len(payload)
        return ArtifactSource(
            STATUS_PASS,
            f"本地归档 {ref}（{size} 字节）",
            payload=payload,
            size=size,
        )
    output = run_dir / RUN_ARTIFACT_FILE_NAME
    if ref_type == SOURCE_OBJECT_KEY:
        probe = run_artifact_probe_command(options, "object", ref, output)
    else:
        probe = run_artifact_probe_command(options, "log", ref, output)
    if probe.status != STATUS_PASS:
        return ArtifactSource(probe.status, "未取得备份产物", probe.detail)
    try:
        payload = output.read_bytes()
    except OSError as exc:
        return ArtifactSource(STATUS_FAIL, "未取得备份产物", f"读取产物临时文件失败（{_safe_exception_name(exc)}）")
    size = len(payload)
    if ref_type == SOURCE_LOG_ID:
        evidence = f"执行记录 {ref} 对应产物读取成功（{size} 字节）"
    else:
        evidence = f"对象存储产物读取成功（{size} 字节）"
    return ArtifactSource(
        STATUS_PASS,
        evidence,
        payload=payload,
        log_meta=probe.log_meta,
        size=size,
    )


def _run_steps(options: Options, run_dir: Path, target_dir: Path, ref_type: str, ref: str) -> _StepsResult:
    """执行演练各阶段（不含清理；清理由 `run_drill` 统一在 finally 处理）。"""
    items: ConcurrentStableList[DrillItem] = ConcurrentStableList()
    payload: bytes | None = None
    log_meta: ConcurrentStableFrozenDict[str, object] | None = None
    size: int | None = None
    rpo_time: str | None = None
    duration_ms: int | None = None
    target_ok = False
    try:
        run_dir.mkdir(parents=True, exist_ok=False)
        target_dir.mkdir(exist_ok=False)
        target_ok = True
        items.add(DrillItem("target", "临时目标准备", STATUS_PASS, "安全护栏通过，已创建本次运行临时目录"))
    except OSError as exc:
        items.add(
            DrillItem(
                "target",
                "临时目标准备",
                STATUS_UNAVAILABLE,
                "无法创建本次运行临时目录",
                f"临时目录不可用（{_safe_exception_name(exc)}）",
            )
        )
    source_ok = False
    if target_ok:
        source = _resolve_source(options, run_dir, ref_type, ref)
        items.add(DrillItem("source", "产物来源解析", source.status, source.evidence, source.reason))
        payload = source.payload
        log_meta = source.log_meta
        size = source.size
        source_ok = source.status == STATUS_PASS and payload is not None
        if log_meta is not None:
            rpo_time = select_rpo_time(log_meta, "")
    manifest_info: ManifestInfo | None = None
    support: ArchiveSupport | None = None
    manifest_ok = False
    if source_ok and payload is not None:
        manifest_item, manifest_info, support = _manifest_step(payload)
        items.add(manifest_item)
        manifest_ok = manifest_item.status == STATUS_PASS
        if manifest_info is not None:
            rpo_time = select_rpo_time(log_meta, manifest_info.created_at)
    if manifest_ok and support is not None and manifest_info is not None and payload is not None:
        started = time.monotonic()
        restore_item, restored_entries = _restore_step(support, payload, target_dir, manifest_info.kind)
        items.add(restore_item)
        if restore_item.status == STATUS_PASS:
            items.add(verify_restored(restored_entries, target_dir, manifest_info.kind))
        duration_ms = int((time.monotonic() - started) * 1000)
    return _StepsResult(
        items=ConcurrentStableFrozenList([*items]),
        size=size,
        log_meta=log_meta,
        duration_ms=duration_ms,
        rpo_time=rpo_time,
    )


def _cleanup_step(run_dir: Path) -> tuple[DrillItem, ConcurrentStableList[str]]:
    """清理本次运行临时目录（删除失败判异常并计入遗留项）。"""
    leftovers: ConcurrentStableList[str] = ConcurrentStableList()
    if not os.path.lexists(run_dir):
        return (
            DrillItem("cleanup", "临时目标清理", STATUS_PASS, "本次运行临时目录不存在（无需清理）"),
            leftovers,
        )
    try:
        shutil.rmtree(run_dir)
    except OSError as exc:
        leftovers.add(f"本次运行临时目录未删除（{run_dir.name}）")
        return (
            DrillItem(
                "cleanup",
                "临时目标清理",
                STATUS_FAIL,
                "本次运行临时目录未删除",
                f"清理失败（{_safe_exception_name(exc)}）",
            ),
            leftovers,
        )
    return (
        DrillItem("cleanup", "临时目标清理", STATUS_PASS, "本次运行临时目录已清理"),
        leftovers,
    )


def _parse_utc(value: object) -> datetime | None:
    """解析 ISO UTC 时间（支持 `Z` / 偏移 / naive 按 UTC；非法返回 `None`）。"""
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str):
        text = value.strip()
        if not text or not _ISO_DATETIME_RE.match(text):
            return None
        normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
        try:
            parsed = datetime.fromisoformat(normalized)
        except ValueError:
            return None
    else:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def select_rpo_time(log_meta: ConcurrentStableFrozenDict[str, object] | None, manifest_created_at: str) -> str | None:
    """选择 RPO 参照时间（记录 `finished_at` → `started_at` → manifest `created_at`）。

    Args:
        log_meta: 执行记录字段（非 `--log-id` 时为 `None`）。
        manifest_created_at: 归档清单 `created_at`。

    Returns:
        str | None: 参照时间文本；无可用时间返回 `None`。
    """
    if log_meta is not None:
        for key in ("finished_at", "started_at"):
            value = log_meta.get(key)
            if isinstance(value, str) and _parse_utc(value) is not None:
                return value
    if manifest_created_at.strip() and _parse_utc(manifest_created_at) is not None:
        return manifest_created_at.strip()
    return None


def build_metrics(duration_ms: int | None, rpo_time: str | None, now: datetime) -> RtoRpoMetrics:
    """组装耗时与 RTO / RPO 对照指标（阈值固定，只报告不改阈值）。

    Args:
        duration_ms: 恢复 + 校验耗时（毫秒；未执行恢复为 `None`）。
        rpo_time: RPO 参照时间文本。
        now: 演练时刻。

    Returns:
        RtoRpoMetrics: 指标与阈值。
    """
    parsed = _parse_utc(rpo_time) if rpo_time is not None else None
    if parsed is None:
        reference: int | None = None
        scope = "unavailable"
    else:
        current = now.astimezone(UTC) if now.tzinfo is not None else now.replace(tzinfo=UTC)
        reference = max(0, int((current - parsed).total_seconds()))
        scope = "reference_only"
    return RtoRpoMetrics(
        duration_ms=duration_ms,
        rto_target_seconds=RTO_TARGET_SECONDS,
        rpo_target_seconds=RPO_TARGET_SECONDS,
        rpo_reference_seconds=reference,
        rpo_scope=scope,
    )


def rto_met(metrics: RtoRpoMetrics) -> bool | None:
    """RTO 是否达标（未执行恢复返回 `None`）。"""
    if metrics.duration_ms is None:
        return None
    return metrics.duration_ms <= metrics.rto_target_seconds * 1000


def rpo_reference_met(metrics: RtoRpoMetrics) -> bool | None:
    """RPO 参照值是否在目标内（无参照值返回 `None`；不参与成败判定）。"""
    if metrics.rpo_reference_seconds is None:
        return None
    return metrics.rpo_reference_seconds <= metrics.rpo_target_seconds


def record_idempotency_key(log_id: int, now: datetime) -> str:
    """构建登记幂等键（`drill-restore:{log_id}:{UTC日期YYYYMMDD}`）。"""
    day = now.astimezone(UTC).strftime("%Y%m%d")
    return f"{IDEMPOTENCY_KEY_PREFIX}:{int(log_id)}:{day}"


def http_post_restore_verify(
    url: str,
    token: str,
    idempotency_key: str,
    timeout: int,
) -> HttpRecordResult:
    """调用恢复演练登记接口（不回显令牌与响应原文，仅取状态码与业务 `code`）。

    Args:
        url: 登记接口完整地址。
        token: 用户访问令牌（仅放请求头）。
        idempotency_key: `Idempotency-Key` 请求头值。
        timeout: 超时秒数。

    Returns:
        HttpRecordResult: 归一结果（`pass / fail / unavailable`）。
    """
    request = urllib.request.Request(
        url,
        data=b"",
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Idempotency-Key": idempotency_key,
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        code: int | None = None
        try:
            body = exc.read()
            parsed_error = _parse_json_object(body.decode("utf-8", errors="replace"))
            if parsed_error is not None:
                code = _integer_code(parsed_error.get("code"))
        except OSError:
            code = None
        return HttpRecordResult(STATUS_FAIL, http_status=exc.code, code=code)
    except urllib.error.URLError, TimeoutError, OSError:
        return HttpRecordResult(STATUS_UNAVAILABLE)
    parsed = _parse_json_object(raw.decode("utf-8", errors="replace"))
    if parsed is None:
        return HttpRecordResult(STATUS_FAIL)
    code = _integer_code(parsed.get("code"))
    if code == 0:
        return HttpRecordResult(STATUS_PASS)
    return HttpRecordResult(STATUS_FAIL, code=code)


def _integer_code(value: object) -> int | None:
    """取业务码整数（布尔 / 非整数返回 `None`）。"""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def call_record(options: Options, log_id: int, now: datetime) -> RecordOutcome:
    """经 05_03 登记接口登记恢复演练（仅在演练通过后调用）。

    Args:
        options: 运行选项。
        log_id: 备份执行记录主键。
        now: 演练时刻（决定幂等键日期，仅取前 8 位 `YYYYMMDD`）。

    Returns:
        RecordOutcome: 登记结果（不输出令牌与响应原文）。
    """
    env = effective_env(options.env_file)
    base = options.api_base_url.strip() or (env.get(ENV_API_BASE_URL) or "").strip()
    token = options.access_token.strip() or (env.get(ENV_ACCESS_TOKEN) or "").strip()
    if not base and not token:
        missing = "缺登记接口地址或访问令牌"
    elif not base:
        missing = "缺登记接口地址"
    elif not token:
        missing = "缺访问令牌"
    else:
        missing = ""
    if missing:
        return RecordOutcome(True, RECORD_STATUS_UNAVAILABLE, f"演练通过、登记未完成（{missing}）")
    url = f"{base.rstrip('/')}{RESTORE_VERIFY_PATH.format(log_id=int(log_id))}"
    key = record_idempotency_key(log_id, now)
    result = http_post_restore_verify(url, token, key, HTTP_TIMEOUT_SECONDS)
    if result.kind == STATUS_PASS:
        return RecordOutcome(True, RECORD_STATUS_PASS, "恢复演练已登记")
    if result.kind == STATUS_UNAVAILABLE:
        return RecordOutcome(True, RECORD_STATUS_UNAVAILABLE, "演练通过、登记未完成（登记接口不可达或超时）")
    if result.http_status is not None:
        code_text = f"，业务码 {result.code}" if result.code is not None else ""
        detail = f"登记接口拒绝（HTTP {result.http_status}{code_text}）"
    else:
        code_text = f"业务码 {result.code}" if result.code is not None else "业务码缺失"
        detail = f"登记接口响应异常（{code_text}）"
    return RecordOutcome(True, RECORD_STATUS_FAIL, f"演练通过、登记未完成（{detail}）")


def run_drill(options: Options) -> DrillReport:
    """执行一次恢复演练：护栏 → 各阶段恢复校验 → 清理 → 可选登记 → 报告。

    Args:
        options: 运行选项。

    Returns:
        DrillReport: 演练报告。

    Raises:
        DrillAbortError: 安全护栏拒绝（未开始恢复）。
    """
    now = utc_now()
    temp_root = resolve_temp_root(options.root, options.temp_root)
    run_dir = _abs_path(temp_root / new_run_id(now))
    target_dir = _abs_path(run_dir / RUN_RESTORE_DIR_NAME)
    in_use_paths = collect_in_use_paths(options)
    reason = guard_reject_reason(
        run_dir=run_dir,
        target_dir=target_dir,
        temp_root=temp_root,
        in_use_paths=in_use_paths,
    )
    if reason is not None:
        raise DrillAbortError(reason)
    ref_type, ref = describe_artifact_ref(options)
    steps = _run_steps(options, run_dir, target_dir, ref_type, ref)
    cleanup_item, cleanup_leftovers = _cleanup_step(run_dir)
    all_items: ConcurrentStableFrozenList[DrillItem] = ConcurrentStableFrozenList([*steps.items, cleanup_item])
    end_now = utc_now()
    if options.record:
        if all(item.status == STATUS_PASS for item in all_items) and options.log_id is not None:
            record = call_record(options, options.log_id, end_now)
        else:
            record = RecordOutcome(True, RECORD_STATUS_SKIPPED, "演练未通过，未调用登记接口")
    else:
        record = RecordOutcome(False, RECORD_STATUS_SKIPPED, "未开启 --record（未调用登记接口）")
    metrics = build_metrics(steps.duration_ms, steps.rpo_time, end_now)
    return DrillReport(
        generated_at=end_now.isoformat(timespec="seconds"),
        root=str(options.root),
        ref_type=ref_type,
        ref=ref,
        artifact_size=steps.size,
        log_meta=steps.log_meta,
        items=all_items,
        metrics=metrics,
        record=record,
        leftovers=ConcurrentStableFrozenList([*cleanup_leftovers]),
    )


def summarize(
    items: ConcurrentStableFrozenList[DrillItem] | ConcurrentStableList[DrillItem],
) -> ConcurrentStableDict[str, int]:
    """统计各状态数量（JSON `summary` 口径）。"""
    counts: ConcurrentStableDict[str, int] = ConcurrentStableDict({"passed": 0, "failed": 0, "unavailable": 0})
    for item in items:
        key = SUMMARY_KEYS.get(item.status)
        if key is not None:
            counts.set(key, (counts.get(key) or 0) + 1)
    return counts


def compute_verdict(
    items: ConcurrentStableFrozenList[DrillItem] | ConcurrentStableList[DrillItem],
    record: RecordOutcome,
) -> str:
    """计算演练结论：异常优先，其次不可用（含登记未完成），否则通过。"""
    statuses = [item.status for item in items]
    if STATUS_FAIL in statuses or record.status == RECORD_STATUS_FAIL:
        return STATUS_FAIL
    if STATUS_UNAVAILABLE in statuses or record.status == RECORD_STATUS_UNAVAILABLE:
        return STATUS_UNAVAILABLE
    return STATUS_PASS


def compute_exit_code(verdict: str) -> int:
    """按结论计算退出码：通过 0，其余 1（参数 / 护栏 2 由主入口直接返回）。"""
    return 0 if verdict == STATUS_PASS else 1


def _render_metrics_line(metrics: RtoRpoMetrics) -> str:
    """渲染耗时与 RTO / RPO 对照行。"""
    if metrics.duration_ms is None:
        rto_text = f"实测耗时未取得；RTO 目标 ≤ {metrics.rto_target_seconds} 秒（4 小时）：未执行"
    else:
        seconds = metrics.duration_ms / 1000.0
        met = rto_met(metrics) is True
        label = "达标" if met else "超阈（仅报告）"
        rto_text = (
            f"实测 {metrics.duration_ms} ms（{seconds:.2f} 秒）；"
            f"RTO 目标 ≤ {metrics.rto_target_seconds} 秒（4 小时）：{label}"
        )
    if metrics.rpo_reference_seconds is None:
        rpo_text = f"RPO 目标 ≤ {metrics.rpo_target_seconds} 秒（1 小时）：不可用（无产物时间参照）"
    else:
        met_ref = rpo_reference_met(metrics) is True
        label = "达标" if met_ref else "超阈"
        rpo_text = (
            f"RPO 目标 ≤ {metrics.rpo_target_seconds} 秒（1 小时）：参照值 "
            f"{metrics.rpo_reference_seconds} 秒（{label}，仅报告，不参与成败判定）"
        )
    return f"耗时与目标对照：{rto_text}；{rpo_text}"


def render_text(report: DrillReport, verdict: str, exit_code: int) -> str:
    """渲染中文逐项文本报告。

    Args:
        report: 演练报告。
        verdict: 演练结论。
        exit_code: 退出码。

    Returns:
        str: 文本报告。
    """
    total = len(report.items)
    lines: ConcurrentStableList[str] = ConcurrentStableList(["== 恢复演练 =="])
    for index, item in enumerate(report.items, 1):
        label = STATUS_LABELS.get(item.status) or item.status
        evidence = redact_text(item.evidence)
        reason = redact_text(item.reason)
        suffix = f"（原因：{reason}）" if reason else ""
        lines.add(f"[{index}/{total}] {label} {item.name}：{evidence}{suffix}")
    lines.add(_render_metrics_line(report.metrics))
    lines.add(f"登记：{redact_text(report.record.detail)}")
    leftovers_text = "、".join(redact_text(item) for item in report.leftovers) if report.leftovers else "无"
    lines.add(f"遗留项：{leftovers_text}")
    summary = summarize(report.items)
    verdict_label = VERDICT_LABELS.get(verdict) or verdict
    lines.add(
        f"汇总：通过 {summary.get('passed') or 0} / 异常 {summary.get('failed') or 0}"
        f" / 不可用 {summary.get('unavailable') or 0}；结论：{verdict_label}；退出码 {exit_code}"
    )
    return "\n".join(lines)


def report_payload(report: DrillReport, verdict: str, exit_code: int) -> ConcurrentStableDict[str, object]:
    """构造结构化 JSON 载荷（字段固定；输出前逐字段脱敏）。"""
    items: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList()
    for item in report.items:
        items.add(
            ConcurrentStableDict(
                {
                    "id": item.item_id,
                    "name": redact_text(item.name),
                    "status": item.status,
                    "evidence": redact_text(item.evidence),
                    "reason": redact_text(item.reason),
                }
            )
        )
    log_payload: object = None
    if report.log_meta is not None:
        collected: ConcurrentStableDict[str, object] = ConcurrentStableDict()
        for key, value in report.log_meta.items():
            collected.set(str(key), redact_text(value) if isinstance(value, str) else value)
        log_payload = collected
    metrics = report.metrics
    duration_seconds = round(metrics.duration_ms / 1000.0, 3) if metrics.duration_ms is not None else None
    payload: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "generated_at": report.generated_at,
            "root": redact_text(report.root),
            "artifact": ConcurrentStableDict(
                {
                    "ref_type": report.ref_type,
                    "ref": redact_text(report.ref),
                    "size": report.artifact_size,
                    "log": log_payload,
                }
            ),
            "summary": summarize(report.items),
            "verdict": verdict,
            "exit_code": exit_code,
            "items": items,
            "metrics": ConcurrentStableDict(
                {
                    "duration_ms": metrics.duration_ms,
                    "duration_seconds": duration_seconds,
                    "rto_target_seconds": metrics.rto_target_seconds,
                    "rto_met": rto_met(metrics),
                    "rpo_target_seconds": metrics.rpo_target_seconds,
                    "rpo_reference_seconds": metrics.rpo_reference_seconds,
                    "rpo_reference_met": rpo_reference_met(metrics),
                    "rpo_scope": metrics.rpo_scope,
                }
            ),
            "record": ConcurrentStableDict(
                {
                    "enabled": report.record.enabled,
                    "status": report.record.status,
                    "detail": redact_text(report.record.detail),
                }
            ),
            "leftovers": ConcurrentStableList(redact_text(item) for item in report.leftovers),
        }
    )
    return payload


# --------------------------------------------------------------------------- #
# 隐藏探针（同一脚本以子进程方式调用）
# --------------------------------------------------------------------------- #
def _format_utc_value(value: object) -> str | None:
    """把数据库时间值格式化为 UTC ISO 字符串（非时间返回 `None`）。"""
    if value is None:
        return None
    if isinstance(value, datetime):
        parsed = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return parsed.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(value, str):
        text = value.strip()
        return text if _ISO_DATETIME_RE.match(text) else None
    return None


def _row_to_log_meta(row: object) -> ConcurrentStableDict[str, object]:
    """执行记录行 → 固定字段映射（仅非敏感字段，时间为 UTC 字符串）。"""
    mapping = row  # SQLAlchemy RowMapping（支持按键取列）
    meta: ConcurrentStableDict[str, object] = ConcurrentStableDict()

    def _get(key: str) -> object:
        return mapping[key]  # type: ignore[index]

    meta.set("id", int(_get("id")))
    meta.set("task_id", int(_get("task_id")))
    meta.set("target", str(_get("target") or ""))
    meta.set("status", str(_get("status") or ""))
    raw_key = _get("file_key")
    meta.set("file_key", str(raw_key) if raw_key is not None else "")
    raw_size = _get("size")
    meta.set("size", int(raw_size) if raw_size is not None else None)
    meta.set("started_at", _format_utc_value(_get("started_at")))
    meta.set("finished_at", _format_utc_value(_get("finished_at")))
    meta.set("restore_verified_at", _format_utc_value(_get("restore_verified_at")))
    return meta


async def _query_backup_log_record(log_id: int) -> ConcurrentStableDict[str, object] | None:
    """只读查询平台服务库 `sys_backup_log` 记录（未软删）。"""
    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import NullPool

    from bms_core.db.sync import create_sync_engine, is_sync_only_url
    from bms_core.tenant.seed.tenant import resolve_url

    statement = text(
        "SELECT id, task_id, target, status, file_key, size, cost_time, started_at, finished_at, restore_verified_at "
        "FROM sys_backup_log WHERE id = :log_id AND deleted_at IS NULL"
    )
    params = {"log_id": int(log_id)}
    url = resolve_url(service="platform")
    if is_sync_only_url(url):

        def _sync_query() -> object:
            engine = create_sync_engine(url, poolclass=NullPool, isolation_level="AUTOCOMMIT")
            try:
                with engine.connect() as connection:
                    return connection.execute(statement, params).mappings().one_or_none()
            finally:
                engine.dispose()

        row = await asyncio.to_thread(_sync_query)
    else:
        engine = create_async_engine(url)
        try:
            async with engine.connect() as connection:
                executed = await connection.execute(statement, params)
                row = executed.mappings().one_or_none()
        finally:
            await engine.dispose()
    if row is None:
        return None
    return _row_to_log_meta(row)


async def _read_object_payload(key: str) -> bytes:
    """按配置构造对象存储实现并读取对象（缺配置 / 缺依赖 / 不可达抛异常）。"""
    from bms_core.core.config import get_settings
    from bms_core.core.exceptions import NotFoundError

    settings = get_settings()
    provider = (settings.storage.provider or "local").strip()
    storage: object
    if provider == "local":
        from bms_core.storage.local import LocalObjectStorage

        root_value = settings.storage.options.get("root") or "var/storage"
        storage = LocalObjectStorage(root=str(root_value))
    elif provider == "minio":
        from bms_core.storage.base import STORAGE_BUCKET
        from bms_core.storage.minio import MinioObjectStorage

        minio_settings = settings.minio
        if not (minio_settings.endpoint and minio_settings.access_key and minio_settings.secret_key):
            raise ValueError("MinIO 配置不全")
        bucket = str(settings.storage.options.get("bucket") or STORAGE_BUCKET)
        storage = MinioObjectStorage(
            endpoint=minio_settings.endpoint,
            access_key=minio_settings.access_key,
            secret_key=minio_settings.secret_key,
            bucket=bucket,
            secure=bool(minio_settings.secure),
        )
    else:
        raise ValueError("对象存储提供者不支持")
    try:
        payload = await storage.get(key)  # type: ignore[attr-defined]
    except NotFoundError as exc:
        raise _ArtifactMissing("object_not_found") from exc
    return bytes(payload)


async def _probe_fetch_async(source: str, ref: str) -> tuple[bytes, ConcurrentStableDict[str, object] | None]:
    """探针异步取产物：对象 key 直接读对象；记录主键先查记录再读对象。"""
    if source == "object":
        return await _read_object_payload(ref), None
    log_id = int(ref)
    log_meta = await _query_backup_log_record(log_id)
    if log_meta is None:
        raise _ArtifactMissing("log_not_found")
    file_key = log_meta.get("file_key")
    if not isinstance(file_key, str) or not file_key.strip():
        raise _ArtifactMissing("log_file_key_empty")
    payload = await _read_object_payload(file_key.strip())
    return payload, log_meta


def run_artifact_probe(source: str, ref: str, output: str) -> int:
    """内部产物探针：读取产物落临时文件并输出非敏感元数据 JSON。

    退出码：0 成功；2 参数非法；3 环境 / 依赖 / 数据源不可用；4 产物或执行记录缺失。
    """
    if source not in ("log", "object") or not ref.strip() or not output.strip():
        print("内部产物探针参数非法")
        return 2
    if source == "log":
        try:
            log_id = int(ref.strip())
        except ValueError:
            print("内部产物探针记录主键非法")
            return 2
        if log_id <= 0:
            print("内部产物探针记录主键非法")
            return 2
        ref = str(log_id)
    try:
        payload, log_meta = asyncio.run(_probe_fetch_async(source, ref.strip()))
        Path(output).write_bytes(payload)
    except _ArtifactMissing as exc:
        print(f"{ARTIFACT_MISSING_MARKER}{exc.code}")
        return 4
    except Exception as exc:
        print(f"{ENV_UNAVAILABLE_MARKER}{_safe_exception_name(exc)}")
        return 3
    meta_payload: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {"kind": source, "size": len(payload), "log": log_meta if log_meta is not None else None}
    )
    print(json.dumps(normalize_collections(meta_payload), ensure_ascii=False))
    return 0


def _sqlite_candidate_paths(
    url: str,
    *,
    base_dir: Path,
    sqlite_dir: Path | None,
) -> ConcurrentStableList[Path]:
    """从数据库连接串提取 SQLite 候选文件 / 目录路径（仅文件系统路径，不含凭据）。"""
    candidates: ConcurrentStableList[Path] = ConcurrentStableList()
    text = url.strip()
    if not text.lower().startswith("sqlite") or _SQLITE_URL_MARKER not in text:
        return candidates
    raw_path = text.split(_SQLITE_URL_MARKER, 1)[1].split("?", 1)[0].strip()
    if not raw_path or raw_path == ":memory:":
        return candidates
    if "{" in raw_path:
        prefix = raw_path.rsplit("/", 1)[0] if "/" in raw_path else "."
        candidates.add(_abs_path(base_dir / prefix))
        if sqlite_dir is not None:
            candidates.add(_abs_path(sqlite_dir))
        return candidates
    file_path = Path(raw_path)
    if file_path.is_absolute():
        candidates.add(_abs_path(file_path))
        candidates.add(_abs_path(file_path.parent))
        return candidates
    candidates.add(_abs_path(base_dir / file_path))
    candidates.add(_abs_path(base_dir / file_path.parent))
    if sqlite_dir is not None:
        candidates.add(_abs_path(sqlite_dir / file_path.name))
        candidates.add(_abs_path(sqlite_dir))
    return candidates


def collect_configured_in_use_paths() -> ConcurrentStableList[Path]:
    """从后端配置解析在用路径（`[database]` SQLite 路径 / 目录、`[storage].options.root`）。"""
    from bms_core.core.config import get_settings
    from bms_core.tenant.seed.tenant import resolve_url

    settings = get_settings()
    base_dir = Path.cwd()
    paths: ConcurrentStableList[Path] = ConcurrentStableList()
    sqlite_dir_raw = (settings.database.sqlite_dir or "").strip()
    sqlite_dir: Path | None = None
    if sqlite_dir_raw:
        sqlite_dir = _abs_path(base_dir / sqlite_dir_raw)
        paths.add(sqlite_dir)
    for target in (settings.database.platform, settings.database.tenants, settings.database.archive):
        for raw in (target.url, target.url_template):
            for candidate in _sqlite_candidate_paths(raw, base_dir=base_dir, sqlite_dir=sqlite_dir):
                paths.add(candidate)
    try:
        platform_url = resolve_url(service="platform")
    except Exception:
        platform_url = ""
    if platform_url:
        for candidate in _sqlite_candidate_paths(platform_url, base_dir=base_dir, sqlite_dir=sqlite_dir):
            paths.add(candidate)
    provider = (settings.storage.provider or "local").strip()
    if provider in ("", "local"):
        root_value = settings.storage.options.get("root") or "var/storage"
        paths.add(_abs_path(base_dir / str(root_value)))
    return paths


def run_inuse_probe() -> int:
    """内部环境探针：输出配置解析得到的在用路径 JSON（不含连接串 / 凭据）。"""
    try:
        paths = collect_configured_in_use_paths()
    except Exception as exc:
        print(f"{ENV_UNAVAILABLE_MARKER}{_safe_exception_name(exc)}")
        return 3
    payload: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {"paths": ConcurrentStableList(str(item) for item in paths)}
    )
    print(json.dumps(normalize_collections(payload), ensure_ascii=False))
    return 0


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _positive_int(raw: str) -> int:
    """argparse 正整数类型（备份执行记录主键）。"""
    try:
        value = int(raw)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("备份执行记录主键必须为正整数") from exc
    if value <= 0:
        raise argparse.ArgumentTypeError("备份执行记录主键必须为正整数")
    return value


def build_parser() -> argparse.ArgumentParser:
    """构建命令行参数解析器。"""
    parser = argparse.ArgumentParser(
        description="恢复演练治理脚本（只读报告 + 临时目标恢复校验清理 + 显式 --record 登记）",
        epilog=(
            "退出码：0 演练通过（--record 开启时登记成功）；1 演练异常 / 不可用 / 登记或清理失败；"
            "2 参数 / 用法错误或安全护栏拒绝（未开始恢复）"
        ),
    )
    parser.add_argument("--root", default=".", help="仓库根目录（默认当前目录）")
    refs = parser.add_mutually_exclusive_group()
    refs.add_argument("--archive", default="", help="本地备份归档 tar.gz 路径（相对仓库根）")
    refs.add_argument("--object-key", default="", help="对象存储备份产物 key")
    refs.add_argument("--log-id", type=_positive_int, default=None, help="备份执行记录主键（sys_backup_log）")
    parser.add_argument(
        "--temp-root",
        default="",
        help="临时目标根（默认工作区根 tmp/drill_restore；相对路径按仓库根解析）",
    )
    parser.add_argument(
        "--backend-python",
        default="",
        help="后端子进程解释器（默认 BMS_BACKEND_PYTHON 或 backend/.venv 解释器）",
    )
    parser.add_argument("--env-file", default="", help="环境键值文件（默认 <root>/deploy/.env）")
    parser.add_argument(
        "--api-base-url",
        default="",
        help=f"登记接口基址（默认环境变量 / .env 的 {ENV_API_BASE_URL}）",
    )
    parser.add_argument(
        "--access-token",
        default="",
        help=f"登记访问令牌（默认环境变量 / .env 的 {ENV_ACCESS_TOKEN}；不回显）",
    )
    parser.add_argument("--record", action="store_true", help="显式开启恢复演练登记（须同时提供 --log-id）")
    parser.add_argument("--json", dest="as_json", action="store_true", help="输出结构化 JSON 到标准输出")
    parser.add_argument(PROBE_FLAG, dest="internal_artifact_probe", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(PROBE_SOURCE_FLAG, dest="probe_source", default="", help=argparse.SUPPRESS)
    parser.add_argument(PROBE_REF_FLAG, dest="probe_ref", default="", help=argparse.SUPPRESS)
    parser.add_argument(PROBE_OUTPUT_FLAG, dest="probe_output", default="", help=argparse.SUPPRESS)
    parser.add_argument(INUSE_PROBE_FLAG, dest="internal_env_probe", action="store_true", help=argparse.SUPPRESS)
    return parser


def main(argv: ConcurrentStableList[str] | None = None) -> int:
    """入口：解析参数、执行演练、输出报告并返回退出码。"""
    args = build_parser().parse_args(argv)
    if args.internal_env_probe:
        return run_inuse_probe()
    if args.internal_artifact_probe:
        return run_artifact_probe(str(args.probe_source), str(args.probe_ref), str(args.probe_output))
    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"根目录不存在或不是目录：{args.root}")
        return 2
    if not args.archive and not args.object_key and args.log_id is None:
        print("必须指定 --archive / --object-key / --log-id 之一")
        return 2
    if args.record and args.log_id is None:
        print("开启 --record 须同时提供 --log-id")
        return 2
    env_file = Path(args.env_file) if args.env_file else Path("deploy") / ".env"
    if not env_file.is_absolute():
        env_file = root / env_file
    options = Options(
        root=root,
        as_json=bool(args.as_json),
        archive=str(args.archive or "").strip(),
        object_key=str(args.object_key or "").strip(),
        log_id=args.log_id,
        temp_root=str(args.temp_root or "").strip(),
        env_file=env_file,
        api_base_url=str(args.api_base_url or "").strip(),
        access_token=str(args.access_token or "").strip(),
        record=bool(args.record),
        backend_python=resolve_backend_python(root, str(args.backend_python or "")),
    )
    try:
        report = run_drill(options)
    except DrillAbortError as exc:
        print(f"安全护栏拒绝：{exc}")
        return 2
    verdict = compute_verdict(report.items, report.record)
    exit_code = compute_exit_code(verdict)
    if options.as_json:
        payload = normalize_collections(report_payload(report, verdict, exit_code))
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(render_text(report, verdict, exit_code))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())

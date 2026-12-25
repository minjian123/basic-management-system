#!/usr/bin/env python3
"""发布检查治理脚本（《项目规划说明》§25.3 L1 执行链 · 架构 33 §9 发布检查单 · 部署发布规范 §6 发布前检查）。

**只读脚本**：不修改代码 / 文档 / 数据，不建 Issue，不自动提交 / 推送；固定 5 项发布检查，
逐项输出「通过 / 异常 / 不可用 / 人工确认 + 证据与原因」，缺失配置 / 数据源 / 依赖逐项降级为
「不可用」，不伪造通过，不回显 HTTP 响应原文、子进程原始输出、连接串、令牌、内网地址或账号：

1. `ci_pipeline` CI 流水线绿色：GitLab API 按当前提交查最新流水线
   （凭据键 `GITLAB_API_URL` / `GITLAB_API_TOKEN`，环境变量优先于 `deploy/.env`，不打印）；
2. `migration_schema` 迁移与建表就绪：后端子进程复用只读入口
   `ops.migrate_tenants --dry-run --all-tenants` 与 `ops.check_tables --offline`；
3. `backup_today` 当日备份可恢复：内部探针子进程只读查询平台服务库 `sys_backup_log`
   （UTC 当日、未软删、`status='success'`、`file_key` 非空，与 05_03 查询口径一致）；
4. `contract_snapshot` 契约快照已归档且零漂移：`deploy/contracts/*.json` 与
   `deploy/contracts/baseline/*.json` 成对存在 + 后端子进程 `ops.contract_snapshot check`；
5. `release_manual` 发布说明与人工确认：无法自动采集的发布检查项，固定标注「人工确认」。

用法（在仓库根执行；Windows 下用仓内 venv 解释器）::

    python3 scripts/tools/governance/check_release.py
    python3 scripts/tools/governance/check_release.py --strict --json
    python3 scripts/tools/governance/check_release.py --root . --commit <sha> --project <id或路径>
    python3 scripts/tools/governance/check_release.py --backend-python backend/.venv/bin/python

退出码：0 = 无异常（通过或仅不可用 / 人工确认）；1 = 存在异常（`--strict` 时不可用也视为失败）；
2 = 参数或根目录错误。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import cast

# bms_core 源码根：脚本在仓库内运行，集合声明统一落插入序集合类（ConcurrentStable*）。
_SRC_ROOT = Path(__file__).resolve().parents[3] / "backend" / "libs" / "bms_core" / "src"
if str(_SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(_SRC_ROOT))

from bms_core.core.concurrent import (  # noqa: E402
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.serialization import normalize_collections  # noqa: E402

STATUS_PASS = "pass"
STATUS_FAIL = "fail"
STATUS_UNAVAILABLE = "unavailable"
STATUS_MANUAL = "manual"

STATUS_LABELS = ConcurrentStableDict(
    {
        STATUS_PASS: "通过",
        STATUS_FAIL: "异常",
        STATUS_UNAVAILABLE: "不可用",
        STATUS_MANUAL: "人工确认",
    }
)
"""状态枚举 → 中文报告标签。"""

SUMMARY_KEYS = ConcurrentStableDict(
    {
        STATUS_PASS: "passed",
        STATUS_FAIL: "failed",
        STATUS_UNAVAILABLE: "unavailable",
        STATUS_MANUAL: "manual",
    }
)
"""状态枚举 → JSON `summary` 计数键。"""

HTTP_TIMEOUT_SECONDS = 20
OPS_TIMEOUT_SECONDS = 300
PROBE_TIMEOUT_SECONDS = 60
GIT_TIMEOUT_SECONDS = 10

PROBE_FLAG = "--internal-backup-probe"
PROBE_DAY_FLAG = "--probe-day"
ENV_UNAVAILABLE_MARKER = "GOVERNANCE_ENV_UNAVAILABLE:"
PYTHONPATH_ENV = "PYTHONPATH"

MIGRATE_DRY_RUN_ARGS = ConcurrentStableFrozenList(["--dry-run", "--all-tenants"])
CHECK_TABLES_OFFLINE_ARGS = ConcurrentStableFrozenList(["--offline"])
CONTRACT_SNAPSHOT_CHECK_ARGS = ConcurrentStableFrozenList(["check"])

MANUAL_CONFIRM_ITEMS = ConcurrentStableFrozenList(
    [
        "发布说明已编写",
        "三库建表 / 迁移演练真机通过",
        "环境变量与密钥就位",
        "发布清单 artifact 已核对",
        "发布窗口与值班人确认",
    ]
)
"""无法自动采集、需人工确认的发布检查项。"""

_REDACTED = "[已脱敏]"
_URL_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s'\"，。；;]+")
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_TOKEN_RE = re.compile(r"\b(?:glpat|glrt|gldt|glimt|glsoat)-[A-Za-z0-9_-]+", re.IGNORECASE)
_SECRET_ASSIGN_RE = re.compile(r"(?i)\b(?:password|passwd|pwd|token|secret|api_key)\s*[=:]\s*\S+")
_SCP_REMOTE_RE = re.compile(r"^[^/@\s]+@[^:/\s]+:(?P<path>.+)$")
_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_ISO_DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}")


@dataclass(frozen=True)
class Options:
    """脚本运行选项。

    Attributes:
        root: 仓库根目录（绝对路径）。
        strict: 严格模式（不可用视为失败）。
        as_json: 是否输出结构化 JSON。
        env_file: 环境键值文件（`deploy/.env`）。
        commit: 目标提交（空串时自动探测）。
        project: GitLab 项目标识（空串时自动探测）。
        backend_python: 后端子进程解释器。
    """

    root: Path
    strict: bool
    as_json: bool
    env_file: Path
    commit: str
    project: str
    backend_python: str


@dataclass(frozen=True)
class CheckResult:
    """单项检查结果。

    Attributes:
        item_id: 项标识（英文枚举，JSON 字段 `id`）。
        name: 中文项名。
        status: `pass` / `fail` / `unavailable` / `manual`。
        evidence: 证据摘要（固定中文摘要与计数）。
        reason: 异常或不可用原因（固定中文文案）。
    """

    item_id: str
    name: str
    status: str
    evidence: str
    reason: str = ""


@dataclass(frozen=True)
class ProbeResult:
    """子检查结果。

    Attributes:
        kind: `pass` / `fail` / `unavailable`。
        detail: 固定中文摘要（含退出码或脱敏后的原因）。
    """

    kind: str
    detail: str


@dataclass(frozen=True)
class ProcessResult:
    """子进程执行结果（`None` 表示无法启动或超时）。"""

    returncode: int
    stdout: str
    stderr: str


@dataclass(frozen=True)
class ReleaseReport:
    """发布检查报告。"""

    generated_at: str
    root: str
    strict: bool
    items: ConcurrentStableFrozenList[CheckResult]


def parse_env_file(path: Path) -> ConcurrentStableDict[str, str]:
    """读取键值型环境文件（仅取键值，缺失返回空表）。

    Args:
        path: 环境文件路径。

    Returns:
        ConcurrentStableDict[str, str]: 键值表（去掉成对引号）。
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
    """合并环境文件与进程环境变量（进程环境优先，同 `check_credentials.py` 口径）。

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
        str: 后端解释器路径（显式 → `BMS_BACKEND_PYTHON` → 仓内 venv → 当前解释器）。
    """
    if explicit.strip():
        return explicit.strip()
    env_python = os.environ.get("BMS_BACKEND_PYTHON", "").strip()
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


def parse_project_path_from_remote(remote_url: str) -> str | None:
    """从 git 远程地址解析 GitLab 项目路径（URL 编码，不保留主机与账号）。

    Args:
        remote_url: git remote origin 地址。

    Returns:
        str | None: URL 编码后的项目路径；无法解析返回 `None`。
    """
    raw = remote_url.strip()
    if not raw:
        return None
    scp_match = _SCP_REMOTE_RE.match(raw)
    if scp_match:
        path = scp_match.group("path")
    elif "://" in raw:
        path = urllib.parse.urlparse(raw).path.lstrip("/")
    else:
        return None
    path = path.removesuffix(".git").strip("/")
    if not path or "/" not in path:
        return None
    return urllib.parse.quote(path, safe="")


def _run_git(root: Path, args: ConcurrentStableFrozenList[str]) -> str | None:
    """执行只读 git 命令（失败返回 `None`）。"""
    command = ConcurrentStableList(["git"])
    command.update(args)
    result = run_process(command, cwd=root, timeout=GIT_TIMEOUT_SECONDS)
    if result is None or result.returncode != 0:
        return None
    text = result.stdout.strip()
    return text or None


def resolve_commit(options: Options, env: ConcurrentStableDict[str, str]) -> str | None:
    """解析 CI 流水线检查的目标提交（显式 → `CI_COMMIT_SHA` → git HEAD）。"""
    if options.commit.strip():
        return options.commit.strip()
    env_commit = (env.get("CI_COMMIT_SHA") or "").strip()
    if env_commit:
        return env_commit
    return _run_git(options.root, ConcurrentStableFrozenList(["rev-parse", "HEAD"]))


def resolve_project_ref(options: Options, env: ConcurrentStableDict[str, str]) -> str | None:
    """解析 GitLab 项目标识（显式 → CI 变量 → git 远程路径）。"""
    raw = options.project.strip()
    if not raw:
        raw = (env.get("CI_PROJECT_ID") or env.get("CI_PROJECT_PATH") or "").strip()
    if not raw:
        remote = _run_git(options.root, ConcurrentStableFrozenList(["config", "--get", "remote.origin.url"]))
        if remote is None:
            return None
        return parse_project_path_from_remote(remote)
    if raw.isdigit():
        return raw
    path = raw.removesuffix(".git").strip("/")
    if not path or "/" not in path:
        return None
    return urllib.parse.quote(path, safe="")


def redact_text(text: str) -> str:
    """输出前统一脱敏：URL、IPv4、常见令牌前缀与密钥赋值片段一律替换。

    Args:
        text: 待输出文本。

    Returns:
        str: 脱敏后的文本。
    """
    redacted = _URL_RE.sub(_REDACTED, text)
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
    """执行子进程（无法启动或超时返回 `None`）。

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
    parts = [str(backend), str(backend / "libs" / "bms_core" / "src")]
    if existing:
        parts.append(existing)
    env: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    for key, value in os.environ.items():
        env.set(key, value)
    env.set(PYTHONPATH_ENV, os.pathsep.join(parts))
    return env


def http_get_json(url: str, token: str, timeout: int) -> object:
    """GET 请求并解析 JSON（凭据只放请求头，不进异常文案）。

    Args:
        url: 请求地址。
        token: 访问令牌（`PRIVATE-TOKEN`）。
        timeout: 超时秒数。

    Returns:
        object: 解析后的 JSON 对象。
    """
    request = urllib.request.Request(url, headers={"PRIVATE-TOKEN": token, "Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = response.read().decode("utf-8")
    return cast("object", json.loads(payload))


def _env_unavailable_name(text: str) -> str:
    """从子进程输出提取环境异常类名（校验为合法标识符，否则返回空串）。"""
    for line in text.splitlines():
        if line.startswith(ENV_UNAVAILABLE_MARKER):
            name = line[len(ENV_UNAVAILABLE_MARKER) :].strip()
            return name if _ENV_NAME_RE.match(name) else ""
    return ""


def _ops_wrapper_code(module: str, argv: ConcurrentStableFrozenList[str]) -> str:
    """生成调用 `ops` 模块 `main(argv)` 的子进程包装代码（环境异常退出码 3）。"""
    return (
        "import importlib, sys\n"
        "try:\n"
        f"    module = importlib.import_module({module!r})\n"
        f"    code = module.main({list(argv)!r})\n"
        "except SystemExit as exc:\n"
        "    sys.exit(exc.code if isinstance(exc.code, int) else 1)\n"
        "except Exception as exc:\n"
        f"    print({ENV_UNAVAILABLE_MARKER!r} + type(exc).__name__)\n"
        "    sys.exit(3)\n"
        "sys.exit(code)\n"
    )


def _run_ops_check(
    root: Path,
    backend_python: str,
    module: str,
    argv: ConcurrentStableFrozenList[str],
    *,
    exit_one_is_unavailable: bool = False,
) -> ProbeResult:
    """经后端子进程执行只读 ops 入口并按退出码映射三态。

    Args:
        root: 仓库根目录。
        backend_python: 后端解释器。
        module: `ops` 模块名。
        argv: 传给 `main(argv)` 的参数。
        exit_one_is_unavailable: 退出码 1 是否视为环境不可用（如 `migrate_tenants --dry-run`
            仅在配置 / 租户注册库读取失败时返回 1，属环境不可用而非迁移异常）。
    """
    backend = root / "backend"
    if not backend.is_dir():
        return ProbeResult(STATUS_UNAVAILABLE, "后端目录缺失")
    command = ConcurrentStableList([backend_python, "-c", _ops_wrapper_code(module, argv)])
    result = run_process(
        command,
        cwd=backend,
        timeout=OPS_TIMEOUT_SECONDS,
        env=_build_backend_env(root),
    )
    if result is None:
        return ProbeResult(STATUS_UNAVAILABLE, "后端子进程无法启动或超时")
    if result.returncode == 0:
        return ProbeResult(STATUS_PASS, "退出码 0")
    if result.returncode == 1:
        if exit_one_is_unavailable:
            return ProbeResult(STATUS_UNAVAILABLE, "配置或租户注册库不可用（退出码 1）")
        return ProbeResult(STATUS_FAIL, "退出码 1")
    if result.returncode == 3:
        name = _env_unavailable_name(result.stdout)
        suffix = f"（{name}）" if name else ""
        return ProbeResult(STATUS_UNAVAILABLE, f"依赖缺失或配置不可用{suffix}")
    return ProbeResult(STATUS_UNAVAILABLE, f"子进程异常（退出码 {result.returncode}）")


def check_ci_pipeline(options: Options, env: ConcurrentStableDict[str, str]) -> CheckResult:
    """检查 1：CI 流水线绿色（按当前提交查 GitLab 最新流水线）。"""
    name = "CI 流水线绿色"
    api_base = (env.get("GITLAB_API_URL") or "").strip().rstrip("/")
    token = (env.get("GITLAB_API_TOKEN") or "").strip()
    if not api_base or not token:
        return CheckResult(
            "ci_pipeline",
            name,
            STATUS_UNAVAILABLE,
            "缺 GitLab 配置",
            "缺 GITLAB_API_URL / GITLAB_API_TOKEN（deploy/.env 或环境变量）",
        )
    project_ref = resolve_project_ref(options, env)
    if not project_ref:
        return CheckResult(
            "ci_pipeline", name, STATUS_UNAVAILABLE, "无法确定项目标识", "缺 --project / CI_PROJECT_ID / git 远程路径"
        )
    commit = resolve_commit(options, env)
    if not commit:
        return CheckResult(
            "ci_pipeline", name, STATUS_UNAVAILABLE, "无法确定当前提交", "缺 --commit / CI_COMMIT_SHA / git HEAD"
        )
    url = f"{api_base}/projects/{project_ref}/pipelines?sha={urllib.parse.quote(commit)}&per_page=1"
    try:
        data = http_get_json(url, token, HTTP_TIMEOUT_SECONDS)
    except urllib.error.HTTPError as exc:
        return CheckResult("ci_pipeline", name, STATUS_UNAVAILABLE, "GitLab API 请求失败", f"HTTP {exc.code}")
    except urllib.error.URLError, TimeoutError, OSError:
        return CheckResult("ci_pipeline", name, STATUS_UNAVAILABLE, "GitLab API 不可达或超时", "网络异常")
    except ValueError:
        return CheckResult("ci_pipeline", name, STATUS_UNAVAILABLE, "GitLab API 响应不是合法 JSON", "响应解析失败")
    if not isinstance(data, list):
        return CheckResult("ci_pipeline", name, STATUS_UNAVAILABLE, "GitLab API 响应格式异常", "响应不是流水线列表")
    if not data:
        return CheckResult("ci_pipeline", name, STATUS_UNAVAILABLE, "未找到该提交对应的流水线", "流水线列表为空")
    latest = data[0]
    if not isinstance(latest, dict):
        return CheckResult("ci_pipeline", name, STATUS_UNAVAILABLE, "GitLab API 响应格式异常", "流水线条目不是对象")
    status = str(latest.get("status", "unknown"))
    pipeline_id = latest.get("id", "?")
    short_commit = commit[:8]
    evidence = f"提交 {short_commit} 最新流水线 #{pipeline_id} 状态 {status}"
    if status == "success":
        return CheckResult("ci_pipeline", name, STATUS_PASS, evidence)
    if status in ("failed", "canceled"):
        return CheckResult("ci_pipeline", name, STATUS_FAIL, evidence, "最新流水线未通过")
    return CheckResult("ci_pipeline", name, STATUS_UNAVAILABLE, evidence, "最新流水线未到终态")


def check_migration_schema(root: Path, backend_python: str) -> CheckResult:
    """检查 2：迁移与建表就绪（只读预演 + 表归属离线校验）。"""
    name = "迁移与建表就绪"
    plan = _run_ops_check(
        root,
        backend_python,
        "ops.migrate_tenants",
        MIGRATE_DRY_RUN_ARGS,
        exit_one_is_unavailable=True,
    )
    tables = _run_ops_check(root, backend_python, "ops.check_tables", CHECK_TABLES_OFFLINE_ARGS)
    probes = ConcurrentStableList([("迁移清单预演", plan), ("表归属离线校验", tables)])
    evidence = "；".join(f"{label}：{probe.detail}" for label, probe in probes)
    statuses = ConcurrentStableList(probe.kind for _, probe in probes)
    if STATUS_FAIL in statuses:
        return CheckResult("migration_schema", name, STATUS_FAIL, evidence, "只读迁移 / 建表检查存在异常")
    if STATUS_UNAVAILABLE in statuses:
        return CheckResult("migration_schema", name, STATUS_UNAVAILABLE, evidence, "只读迁移 / 建表检查存在不可用项")
    return CheckResult("migration_schema", name, STATUS_PASS, evidence)


def check_backup_today(options: Options, *, today: date | None = None) -> CheckResult:
    """检查 3：当日备份可恢复（只读查询平台服务库 UTC 当日成功产物）。"""
    name = "当日备份可恢复"
    day = today or datetime.now(UTC).date()
    backend = options.root / "backend"
    if not backend.is_dir():
        return CheckResult("backup_today", name, STATUS_UNAVAILABLE, "后端目录缺失", "无法执行备份记录只读查询")
    command = ConcurrentStableList(
        [
            options.backend_python,
            str(Path(__file__).resolve()),
            PROBE_FLAG,
            PROBE_DAY_FLAG,
            day.isoformat(),
        ]
    )
    result = run_process(
        command,
        cwd=options.root,
        timeout=PROBE_TIMEOUT_SECONDS,
        env=_build_backend_env(options.root),
    )
    if result is None:
        return CheckResult("backup_today", name, STATUS_UNAVAILABLE, "备份记录查询无法启动或超时", "探针子进程不可用")
    if result.returncode == 3:
        env_name = _env_unavailable_name(result.stdout)
        suffix = f"（{env_name}）" if env_name else ""
        return CheckResult(
            "backup_today",
            name,
            STATUS_UNAVAILABLE,
            f"备份记录查询不可用{suffix}",
            "缺配置 / 依赖缺失 / 平台库不可读",
        )
    if result.returncode != 0:
        return CheckResult(
            "backup_today",
            name,
            STATUS_UNAVAILABLE,
            f"备份记录查询子进程异常（退出码 {result.returncode}）",
            "探针子进程异常退出",
        )
    try:
        payload = json.loads(result.stdout)
    except ValueError:
        return CheckResult("backup_today", name, STATUS_UNAVAILABLE, "备份记录查询响应不是合法 JSON", "响应解析失败")
    if not isinstance(payload, dict):
        return CheckResult("backup_today", name, STATUS_UNAVAILABLE, "备份记录查询响应格式异常", "响应不是对象")
    count = payload.get("count")
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        return CheckResult("backup_today", name, STATUS_UNAVAILABLE, "备份记录查询响应缺有效计数", "响应计数字段非法")
    if count == 0:
        return CheckResult(
            "backup_today",
            name,
            STATUS_FAIL,
            f"UTC 当日（{day.isoformat()}）成功备份记录 0 条",
            "当日无成功备份产物",
        )
    latest = payload.get("latest")
    latest_text = ""
    if isinstance(latest, str) and _ISO_DATETIME_RE.match(latest):
        latest_text = f"（最近开始 {latest}）"
    return CheckResult("backup_today", name, STATUS_PASS, f"UTC 当日成功备份 {count} 条{latest_text}")


def _format_probe_latest(value: object) -> str | None:
    """格式化探针返回的最近开始时间（仅返回标准 ISO 字符串）。"""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(value, str) and _ISO_DATETIME_RE.match(value):
        return value
    return None


def _probe_env_marker(exc: BaseException) -> str:
    """生成探针环境异常标记（仅类名，不含异常消息）。"""
    return f"{ENV_UNAVAILABLE_MARKER}{type(exc).__name__}"


def run_backup_probe(day: date) -> int:
    """内部备份探针：只读查询平台服务库 UTC 当日成功备份记录数并输出 JSON。

    Args:
        day: UTC 自然日日期。

    Returns:
        int: 0 查询成功；3 依赖缺失 / 配置不可用 / 查询异常。
    """
    try:
        import asyncio

        from sqlalchemy import text
        from sqlalchemy.ext.asyncio import create_async_engine
        from sqlalchemy.pool import NullPool

        from bms_core.db.sync import create_sync_engine, is_sync_only_url
        from bms_core.tenant.seed.tenant import resolve_url
    except Exception as exc:
        print(_probe_env_marker(exc))
        return 3
    start = datetime(day.year, day.month, day.day)
    end = start + timedelta(days=1)
    statement = text(
        "SELECT COUNT(*) AS total, MAX(started_at) AS latest FROM sys_backup_log "
        "WHERE deleted_at IS NULL AND status = 'success' AND file_key IS NOT NULL AND file_key <> '' "
        "AND started_at >= :start AND started_at < :end"
    )
    params = {"start": start, "end": end}

    async def _query() -> tuple[int, str | None]:
        url = resolve_url(service="platform")
        if is_sync_only_url(url):

            def _sync() -> tuple[int, str | None]:
                engine = create_sync_engine(url, poolclass=NullPool, isolation_level="AUTOCOMMIT")
                try:
                    with engine.connect() as connection:
                        row = connection.execute(statement, params).one()
                        return int(row[0] or 0), _format_probe_latest(row[1])
                finally:
                    engine.dispose()

            return await asyncio.to_thread(_sync)
        engine = create_async_engine(url)
        try:
            async with engine.connect() as connection:
                row = (await connection.execute(statement, params)).one()
                return int(row[0] or 0), _format_probe_latest(row[1])
        finally:
            await engine.dispose()

    try:
        count, latest = asyncio.run(_query())
    except Exception as exc:
        print(_probe_env_marker(exc))
        return 3
    print(json.dumps({"count": count, "latest": latest}, ensure_ascii=False))
    return 0


def _contract_archive_probe(root: Path) -> ProbeResult:
    """归档检查：快照与基线文件成对存在。"""
    contracts_dir = root / "deploy" / "contracts"
    if not contracts_dir.is_dir():
        return ProbeResult(STATUS_FAIL, "缺契约快照目录 deploy/contracts")
    snapshots = ConcurrentStableList(path.name for path in sorted(contracts_dir.glob("*.json")) if path.is_file())
    if not snapshots:
        return ProbeResult(STATUS_FAIL, "缺契约快照文件")
    baseline_dir = contracts_dir / "baseline"
    baselines = ConcurrentStableList(path.name for path in sorted(baseline_dir.glob("*.json")) if path.is_file())
    missing = [name for name in snapshots if name not in baselines]
    orphans = [name for name in baselines if name not in snapshots]
    if missing or orphans:
        return ProbeResult(
            STATUS_FAIL,
            f"快照 / 基线不成对（缺基线 {len(missing)} 份、无对应快照的基线 {len(orphans)} 份）",
        )
    return ProbeResult(STATUS_PASS, f"快照 {len(snapshots)} 份与基线成对")


def check_contract_snapshot(root: Path, backend_python: str) -> CheckResult:
    """检查 4：契约快照已归档且零漂移（文件成对 + ops 零漂移校验）。"""
    name = "契约快照已归档且零漂移"
    archive = _contract_archive_probe(root)
    drift = _run_ops_check(root, backend_python, "ops.contract_snapshot", CONTRACT_SNAPSHOT_CHECK_ARGS)
    evidence = f"归档：{archive.detail}；零漂移校验：{drift.detail}"
    if archive.kind == STATUS_FAIL or drift.kind == STATUS_FAIL:
        return CheckResult("contract_snapshot", name, STATUS_FAIL, evidence, "契约快照归档或零漂移校验未通过")
    if archive.kind == STATUS_UNAVAILABLE or drift.kind == STATUS_UNAVAILABLE:
        return CheckResult("contract_snapshot", name, STATUS_UNAVAILABLE, evidence, "契约快照归档或零漂移校验不可用")
    return CheckResult("contract_snapshot", name, STATUS_PASS, evidence)


def check_release_manual() -> CheckResult:
    """检查 5：发布说明与人工确认（无法自动采集）。"""
    items = "、".join(MANUAL_CONFIRM_ITEMS)
    return CheckResult(
        "release_manual",
        "发布说明与人工确认",
        STATUS_MANUAL,
        f"无法自动采集，需人工确认：{items}",
        "发布说明、真机演练、环境变量与密钥、发布清单 artifact、发布窗口与值班人需人工核对",
    )


def build_report(options: Options) -> ReleaseReport:
    """执行 5 项检查并组装报告。"""
    env = effective_env(options.env_file)
    items = ConcurrentStableList(
        [
            check_ci_pipeline(options, env),
            check_migration_schema(options.root, options.backend_python),
            check_backup_today(options),
            check_contract_snapshot(options.root, options.backend_python),
            check_release_manual(),
        ]
    )
    return ReleaseReport(
        generated_at=datetime.now(UTC).isoformat(timespec="seconds"),
        root=str(options.root),
        strict=options.strict,
        items=ConcurrentStableFrozenList([*items]),
    )


def summarize(items: ConcurrentStableFrozenList[CheckResult]) -> ConcurrentStableDict[str, int]:
    """统计各状态数量（JSON `summary` 口径）。"""
    counts: ConcurrentStableDict[str, int] = ConcurrentStableDict(
        {"passed": 0, "failed": 0, "unavailable": 0, "manual": 0}
    )
    for item in items:
        key = SUMMARY_KEYS.get(item.status)
        if key is not None:
            counts.set(key, (counts.get(key) or 0) + 1)
    return counts


def compute_exit_code(report: ReleaseReport) -> int:
    """计算退出码：存在异常 → 1；严格模式存在不可用 → 1；其余 → 0。"""
    if any(item.status == STATUS_FAIL for item in report.items):
        return 1
    if report.strict and any(item.status == STATUS_UNAVAILABLE for item in report.items):
        return 1
    return 0


def render_text(report: ReleaseReport, exit_code: int) -> str:
    """渲染文本报告（逐项状态 / 证据 / 原因 + 汇总）。"""
    total = len(report.items)
    lines = ConcurrentStableList(["== 发布检查 =="])
    for index, item in enumerate(report.items, 1):
        label = STATUS_LABELS.get(item.status) or item.status
        evidence = redact_text(item.evidence)
        reason = redact_text(item.reason)
        suffix = f"（原因：{reason}）" if reason else ""
        lines.add(f"[{index}/{total}] {label} {item.name}：{evidence}{suffix}")
    summary = summarize(report.items)
    lines.add("")
    mode = "（严格模式）" if report.strict else ""
    lines.add(
        f"汇总：通过 {summary.get('passed') or 0} / 异常 {summary.get('failed') or 0}"
        f" / 不可用 {summary.get('unavailable') or 0} / 人工确认 {summary.get('manual') or 0}"
        f"；退出码 {exit_code}{mode}"
    )
    return "\n".join(lines)


def report_payload(report: ReleaseReport, exit_code: int) -> ConcurrentStableDict[str, object]:
    """构造结构化 JSON 载荷（字段固定；输出前逐字段脱敏）。"""
    items = ConcurrentStableList[ConcurrentStableDict[str, object]]()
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
    return ConcurrentStableDict(
        {
            "generated_at": report.generated_at,
            "root": report.root,
            "strict": report.strict,
            "summary": summarize(report.items),
            "exit_code": exit_code,
            "items": items,
        }
    )


def build_parser() -> argparse.ArgumentParser:
    """构建命令行参数解析器。"""
    parser = argparse.ArgumentParser(
        description="发布检查治理脚本（只读；缺失配置 / 数据源逐项降级为不可用）",
        epilog=(
            "退出码：0 无异常（通过或仅不可用 / 人工确认）；"
            "1 存在异常（--strict 时不可用也视为失败）；2 参数或根目录错误"
        ),
    )
    parser.add_argument("--root", default=".", help="仓库根目录（默认当前目录）")
    parser.add_argument("--strict", action="store_true", help="严格模式：不可用项视为失败（退出码 1）")
    parser.add_argument("--json", action="store_true", help="输出结构化 JSON 到标准输出")
    parser.add_argument("--env-file", default="", help="环境键值文件（默认 <root>/deploy/.env）")
    parser.add_argument("--commit", default="", help="目标提交 SHA（默认 CI_COMMIT_SHA 或 git HEAD）")
    parser.add_argument(
        "--project",
        default="",
        help="GitLab 项目数字 ID 或 group/repo 路径（默认 CI_PROJECT_ID / CI_PROJECT_PATH / git 远程）",
    )
    parser.add_argument(
        "--backend-python",
        default="",
        help="后端子进程解释器（默认 BMS_BACKEND_PYTHON 或 backend/.venv 解释器）",
    )
    parser.add_argument(PROBE_FLAG, dest="backup_probe", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(PROBE_DAY_FLAG, dest="probe_day", default="", help=argparse.SUPPRESS)
    return parser


def main(argv: ConcurrentStableList[str] | None = None) -> int:
    """入口：解析参数、跑 5 项检查、输出报告并返回退出码。"""
    args = build_parser().parse_args(argv)
    if args.backup_probe:
        try:
            probe_day = date.fromisoformat(str(args.probe_day).strip())
        except ValueError:
            print("内部备份探针日期非法（需 YYYY-MM-DD）")
            return 2
        return run_backup_probe(probe_day)
    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"根目录不存在或不是目录：{args.root}")
        return 2
    env_file = Path(args.env_file) if args.env_file else Path("deploy") / ".env"
    if not env_file.is_absolute():
        env_file = root / env_file
    options = Options(
        root=root,
        strict=bool(args.strict),
        as_json=bool(args.json),
        env_file=env_file,
        commit=str(args.commit).strip(),
        project=str(args.project).strip(),
        backend_python=resolve_backend_python(root, str(args.backend_python)),
    )
    report = build_report(options)
    exit_code = compute_exit_code(report)
    if options.as_json:
        payload = normalize_collections(report_payload(report, exit_code))
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(render_text(report, exit_code))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())

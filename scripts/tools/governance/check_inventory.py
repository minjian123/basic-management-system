#!/usr/bin/env python3
"""容量与许可清单治理脚本（《项目规划说明》§25.3 L1 执行链 · 架构 33 §10 / §13 · 部署发布规范 §3）。

**只读脚本**：不修改代码 / 数据 / 配置 / 凭据文件，不联网下载或升级依赖，不建 Issue、不自动提交 / 推送，
不新增常驻定时任务；固定 4 大类检查，逐项输出「通过 / 异常 / 不可用 + 数据与原因」，缺失的外部 / CI
数据源与不可达环境如实降级，不伪造通过，不回显凭据值、连接串、令牌与内网地址：

1. `versions` 版本：仓内版本文件（`backend/.python-version`、`requires-python`、`.nvmrc`、
   `packageManager`）、锁文件（`backend/uv.lock` / `pnpm-lock.yaml`）与服务镜像声明
   （`deploy/compose/services.yml` 必填版本变量、无 latest）与基线对照（内置默认基线，
   可用 `deploy/governance/inventory_baseline.json` 或 `--baseline-file` 覆盖）；
2. `licenses` 许可与依赖：`LICENSE` / `NOTICE.md` 声明、锁文件依赖计数，及可选 CycloneDX
   `sbom-*.cyclonedx.json` 许可扫描（强传染许可判异常，无许可信息仅记数据）；
3. `capacity` 容量水位：发件箱积压 / 死信最老时长 / 审计链消费 P95 / 次月分片就绪 / Redis 内存 70% /
   磁盘 70% 六项指标，可选 Prometheus HTTP 查询（`--prometheus-url` 或环境变量 / `.env` 的
   `BMS_INVENTORY_PROMETHEUS_URL`）与可选本地水位 JSON 文件（`--capacity-file`），均未配置则整类不可用，
   默认不访问任何内网地址；
4. `credentials` 密钥与凭据：按路径加载 `scripts/tools/deploy/check_credentials.py`，复用其解析与评估
   函数输出 GitLab token 到期 / 剩余天数 / 缺失 / 失效 / 不可达状态，不打印凭据值。

用法（在仓库根执行；Windows 下用仓内 venv 解释器）::

    python3 scripts/tools/governance/check_inventory.py
    python3 scripts/tools/governance/check_inventory.py --strict --json
    python3 scripts/tools/governance/check_inventory.py --prometheus-url http://localhost:9090
    python3 scripts/tools/governance/check_inventory.py --capacity-file tmp/watermarks.json --sbom-dir tmp/sbom
    python3 scripts/tools/governance/check_inventory.py --baseline-file deploy/governance/inventory_baseline.json

退出码：0 = 无异常（通过或仅不可用）；1 = 存在异常（`--strict` 时不可用也视为失败）；
2 = 参数或根目录错误。
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from types import ModuleType
from typing import cast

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
"""状态枚举 → 中文报告标签。"""

SUMMARY_KEYS = ConcurrentStableDict(
    {
        STATUS_PASS: "passed",
        STATUS_FAIL: "failed",
        STATUS_UNAVAILABLE: "unavailable",
    }
)
"""状态枚举 → JSON `summary` 计数键。"""

PROMETHEUS_TIMEOUT_SECONDS = 15
CREDENTIAL_TIMEOUT_SECONDS = 15
DEFAULT_CREDENTIAL_DAYS = 30

PROMETHEUS_URL_KEY = "BMS_INVENTORY_PROMETHEUS_URL"
API_URL_KEY = "GITLAB_API_URL"
CREDENTIAL_KEYS = ConcurrentStableFrozenList(["GITLAB_API_TOKEN", "GITLAB_REGISTRY_TOKEN"])

DEFAULT_BASELINE_RELATIVE_PATH = Path("deploy") / "governance" / "inventory_baseline.json"
BASELINE_KEYS = ConcurrentStableFrozenList(["python", "node", "pnpm", "uv_lock_version", "pnpm_lockfile_version"])
DEFAULT_BASELINE = ConcurrentStableFrozenDict(
    {
        "python": "3.14",
        "node": "22",
        "pnpm": "11",
        "uv_lock_version": "1",
        "pnpm_lockfile_version": "9.0",
    }
)

_REDACTED = "[已脱敏]"
_URL_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s'\"，。；;]+")
_CONN_CRED_RE = re.compile(r"(?i)[A-Za-z][A-Za-z0-9+.-]*://[^\s/@'\"<>]+:[^\s/@'\"<>]*@")
_IPV4_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_TOKEN_RE = re.compile(r"\b(?:glpat|glrt|gldt|glimt|glsoat)-[A-Za-z0-9_-]+", re.IGNORECASE)
_SECRET_ASSIGN_RE = re.compile(r"(?i)\b(?:password|passwd|pwd|token|secret|api_key)\s*[=:]\s*[^\s，。；;]+")
_DM8_USERID_RE = re.compile(r"(?i)\bUSERID\s*=\s*[^\s，。；;]+")
_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_REQUIRES_PYTHON_RE = re.compile(r'requires-python\s*=\s*"([^"]+)"')
_REQUIRES_MIN_RE = re.compile(r">=\s*(\d+(?:\.\d+)?)")
_PNPM_LOCK_VERSION_RE = re.compile(r"lockfileVersion:\s*['\"]?([0-9.]+)['\"]?")
_PNPM_PACKAGE_ENTRY_RE = re.compile(r"^  [^ ].*:\s*$")
_IMAGE_LINE_RE = re.compile(r"^\s*image:\s*(.+?)\s*$")


@dataclass(frozen=True)
class Options:
    """脚本运行选项。

    Attributes:
        root: 仓库根目录（绝对路径）。
        strict: 严格模式（不可用视为失败）。
        as_json: 是否输出结构化 JSON。
        env_file: 环境键值文件（`deploy/.env`）。
        baseline_file: 显式基线文件路径（`None` 表示尝试默认路径）。
        prometheus_url: Prometheus HTTP API 基址（空串表示不查询）。
        capacity_file: 本地容量水位 JSON 文件路径（`None` 表示未提供）。
        sbom_dir: SBOM 文件目录。
        credential_days: 凭据临期阈值（天）。
    """

    root: Path
    strict: bool
    as_json: bool
    env_file: Path
    baseline_file: Path | None
    prometheus_url: str
    capacity_file: Path | None
    sbom_dir: Path
    credential_days: int


@dataclass(frozen=True)
class DetailResult:
    """子项检查结果。

    Attributes:
        detail_id: 子项标识（英文枚举）。
        name: 中文子项名。
        status: `pass` / `fail` / `unavailable`。
        value: 数据值或状态摘要（固定中文，不回显凭据）。
        reason: 异常或不可用原因（固定中文）。
    """

    detail_id: str
    name: str
    status: str
    value: str
    reason: str = ""


@dataclass(frozen=True)
class CheckResult:
    """类别检查结果。"""

    item_id: str
    name: str
    status: str
    evidence: str
    reason: str = ""
    details: ConcurrentStableFrozenList[DetailResult] = field(default_factory=ConcurrentStableFrozenList)


@dataclass(frozen=True)
class InventoryReport:
    """容量与许可清单报告。"""

    generated_at: str
    root: str
    strict: bool
    items: ConcurrentStableFrozenList[CheckResult]


@dataclass(frozen=True)
class CapacityIndicator:
    """容量指标定义（固定目录）。"""

    indicator_id: str
    name: str
    promql: str
    unit: str
    threshold: float
    comparator: str
    judge_day_from: int = 0


@dataclass(frozen=True)
class ProbeValue:
    """单项容量取值结果（`status` 为 `ok` / `unavailable`）。"""

    status: str
    value: float | None
    reason: str = ""


@dataclass(frozen=True)
class Baseline:
    """版本基线（`reason` 非空表示基线文件不可用）。"""

    values: ConcurrentStableDict[str, str]
    reason: str = ""


@dataclass(frozen=True)
class UvLockInfo:
    """`backend/uv.lock` 解析结果。"""

    present: bool
    version: str
    requires_python: str
    packages: int


@dataclass(frozen=True)
class PnpmLockInfo:
    """`pnpm-lock.yaml` 解析结果。"""

    present: bool
    lockfile_version: str
    packages: int


CAPACITY_INDICATORS = ConcurrentStableFrozenList(
    [
        CapacityIndicator(
            "outbox_backlog",
            "发件箱积压",
            "max(bms_outbox_backlog)",
            "条",
            10000,
            "gt",
        ),
        CapacityIndicator(
            "dead_letter_age_seconds",
            "死信最老时长",
            "max(bms_event_dead_letter_age_seconds)",
            "秒",
            86400,
            "gt",
        ),
        CapacityIndicator(
            "audit_consume_lag_p95_seconds",
            "审计链消费 P95",
            "max(histogram_quantile(0.95, sum by (le, log_type) (rate(bms_audit_consume_lag_seconds_bucket[5m]))))",
            "秒",
            5,
            "gt",
        ),
        CapacityIndicator(
            "next_month_shard_ready",
            "次月分片就绪",
            "min(bms_audit_shard_next_month_ready)",
            "就绪",
            1,
            "lt",
            judge_day_from=25,
        ),
        CapacityIndicator(
            "redis_memory_pct",
            "Redis 内存水位",
            "max(100 * redis_memory_used_bytes / redis_memory_max_bytes)",
            "%",
            70,
            "gt",
        ),
        CapacityIndicator(
            "disk_usage_pct",
            "磁盘水位",
            "max(100 * (1 - node_filesystem_avail_bytes / node_filesystem_size_bytes))",
            "%",
            70,
            "gt",
        ),
    ]
)
"""容量指标固定目录（id / 名称 / PromQL / 单位 / 阈值 / 比较方向 / 生效日）。"""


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


def _environ_map(environ: ConcurrentStableDict[str, str] | None = None) -> ConcurrentStableDict[str, str]:
    """取进程环境副本（测试可注入，缺省 `os.environ`）。"""
    if environ is not None:
        return environ
    return ConcurrentStableDict({key: os.environ[key] for key in os.environ})


def effective_env(
    env_file: Path, environ: ConcurrentStableDict[str, str] | None = None
) -> ConcurrentStableDict[str, str]:
    """合并环境文件与进程环境变量（进程环境优先，空值不覆盖）。

    Args:
        env_file: 环境文件路径。
        environ: 进程环境映射（缺省 `os.environ`；测试注入用）。

    Returns:
        ConcurrentStableDict[str, str]: 生效环境映射（只在内存中使用，不输出）。
    """
    values = parse_env_file(env_file)
    for key, value in _environ_map(environ).items():
        text = value.strip()
        if text:
            values.set(key, text)
    return values


def resolve_baseline(root: Path, baseline_file: Path | None) -> Baseline:
    """解析版本基线（内置默认 + 可选基线文件覆盖）。

    Args:
        root: 仓库根目录。
        baseline_file: 显式指定的基线文件；`None` 时尝试默认路径。

    Returns:
        Baseline: 基线值表；`reason` 非空表示基线文件不可用。
    """
    values: ConcurrentStableDict[str, str] = ConcurrentStableDict()
    for key in BASELINE_KEYS:
        values.set(key, DEFAULT_BASELINE.get(key) or "")
    explicit = baseline_file is not None
    path = baseline_file if baseline_file is not None else root / DEFAULT_BASELINE_RELATIVE_PATH
    if not path.is_file():
        if explicit:
            return Baseline(values, "基线文件不存在")
        return Baseline(values)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return Baseline(values, "基线文件不可读取或不是合法 JSON")
    if not isinstance(payload, dict):
        return Baseline(values, "基线文件格式非法（不是对象）")
    for key in BASELINE_KEYS:
        if key in payload:
            raw = payload[key]
            if not isinstance(raw, str) or not raw.strip():
                return Baseline(values, "基线文件格式非法（值必须为非空字符串）")
            values.set(key, raw.strip())
    return Baseline(values)


def parse_uv_lock(path: Path) -> UvLockInfo:
    """解析 `backend/uv.lock` 顶层版本 / `requires-python` 与依赖包数。

    Args:
        path: 锁文件路径。

    Returns:
        UvLockInfo: 解析结果（文件缺失 `present=False`）。
    """
    if not path.is_file():
        return UvLockInfo(False, "", "", 0)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return UvLockInfo(True, "", "", 0)
    version = ""
    requires_python = ""
    packages = 0
    in_package = False
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line == "[[package]]":
            in_package = True
            packages += 1
            continue
        if in_package:
            continue
        if not version and line.startswith("version = "):
            version = line.split("=", 1)[1].strip().strip('"')
        elif not requires_python and line.startswith("requires-python = "):
            requires_python = line.split("=", 1)[1].strip().strip('"')
    return UvLockInfo(True, version, requires_python, packages)


def parse_pnpm_lock(path: Path) -> PnpmLockInfo:
    """解析 `pnpm-lock.yaml` 的 `lockfileVersion` 与依赖条目数。

    Args:
        path: 锁文件路径。

    Returns:
        PnpmLockInfo: 解析结果（文件缺失 `present=False`）。
    """
    if not path.is_file():
        return PnpmLockInfo(False, "", 0)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return PnpmLockInfo(True, "", 0)
    match = _PNPM_LOCK_VERSION_RE.search(text)
    lockfile_version = match.group(1) if match else ""
    packages = 0
    in_packages = False
    for line in text.splitlines():
        if line.strip() == "packages:" and not line.startswith(" "):
            in_packages = True
            continue
        if not in_packages:
            continue
        if line and not line[0].isspace():
            in_packages = False
            continue
        if _PNPM_PACKAGE_ENTRY_RE.match(line):
            packages += 1
    return PnpmLockInfo(True, lockfile_version, packages)


def _read_text(path: Path) -> str | None:
    """读取文本文件（缺失或不可读返回 `None`）。"""
    if not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def _version_matches(actual: str, expected: str) -> bool:
    """版本前缀匹配：`actual` 等于 `expected` 或为其点分次版本。"""
    a = actual.strip()
    e = expected.strip()
    if not a or not e:
        return False
    return a == e or a.startswith(f"{e}.")


def _image_is_pinned(image: str) -> bool:
    """服务镜像声明是否符合必填版本变量且无 latest 兜底。"""
    text = image.strip().strip("\"'")
    if not text or ":latest" in text:
        return False
    return ":?" in text and "BMS_TAG_" in text


def _detail(detail_id: str, name: str, status: str, value: str, reason: str = "") -> DetailResult:
    """构造子项结果。"""
    return DetailResult(detail_id=detail_id, name=name, status=status, value=value, reason=reason)


def combine_status(statuses: Iterable[str]) -> str:
    """组合子项状态：异常 > 不可用 > 通过。"""
    values = ConcurrentStableList(statuses)
    if STATUS_FAIL in values:
        return STATUS_FAIL
    if STATUS_UNAVAILABLE in values:
        return STATUS_UNAVAILABLE
    return STATUS_PASS


def make_result(item_id: str, name: str, details: ConcurrentStableList[DetailResult]) -> CheckResult:
    """由子项结果组装类别结果（证据为固定顺序「名称：值」拼接，原因汇总非通过项）。"""
    frozen = ConcurrentStableFrozenList([*details])
    status = combine_status(detail.status for detail in frozen)
    evidence = "；".join(f"{detail.name}：{detail.value}" for detail in frozen if detail.value) or "无子项数据"
    reasons = [f"{detail.name}：{detail.reason}" for detail in frozen if detail.reason and detail.status != STATUS_PASS]
    return CheckResult(
        item_id=item_id,
        name=name,
        status=status,
        evidence=evidence,
        reason="；".join(reasons),
        details=frozen,
    )


def _baseline_unavailable(reason: str) -> CheckResult:
    """基线文件不可用时的版本类别结果。"""
    detail = _detail("baseline", "基线文件", STATUS_UNAVAILABLE, "不可用", reason)
    return CheckResult(
        item_id="versions",
        name="版本",
        status=STATUS_UNAVAILABLE,
        evidence="基线文件：不可用",
        reason=f"基线文件：{reason}",
        details=ConcurrentStableFrozenList([detail]),
    )


def check_versions(root: Path, baseline: Baseline) -> CheckResult:
    """检查 1：版本（仓内版本文件 / 锁文件 / 服务镜像声明 ↔ 基线）。"""
    if baseline.reason:
        return _baseline_unavailable(baseline.reason)
    python_expected = baseline.values.get("python") or ""
    node_expected = baseline.values.get("node") or ""
    pnpm_expected = baseline.values.get("pnpm") or ""
    uv_lock_expected = baseline.values.get("uv_lock_version") or ""
    pnpm_lock_expected = baseline.values.get("pnpm_lockfile_version") or ""
    details = ConcurrentStableList[DetailResult]()

    py_file = root / "backend" / ".python-version"
    py_text = _read_text(py_file)
    py_actual = py_text.strip() if py_text is not None else ""
    if py_text is None:
        details.add(_detail("python_version", "Python 版本", STATUS_FAIL, "缺失", "文件 backend/.python-version 缺失"))
    elif not py_actual:
        details.add(_detail("python_version", "Python 版本", STATUS_FAIL, "空", "backend/.python-version 为空"))
    elif not _version_matches(py_actual, python_expected):
        details.add(
            _detail(
                "python_version",
                "Python 版本",
                STATUS_FAIL,
                f"{py_actual}（基线 {python_expected}）",
                "与基线不一致",
            )
        )
    else:
        details.add(_detail("python_version", "Python 版本", STATUS_PASS, f"{py_actual}（基线 {python_expected}）"))

    py_requires_path = root / "backend" / "libs" / "bms_core" / "pyproject.toml"
    py_requires_text = _read_text(py_requires_path)
    if py_requires_text is None:
        details.add(
            _detail(
                "python_requires",
                "Python 版本约束",
                STATUS_FAIL,
                "缺失",
                "文件 backend/libs/bms_core/pyproject.toml 缺失",
            )
        )
    else:
        requires_match = _REQUIRES_PYTHON_RE.search(py_requires_text)
        if requires_match is None:
            details.add(
                _detail(
                    "python_requires",
                    "Python 版本约束",
                    STATUS_FAIL,
                    "缺失",
                    "pyproject.toml 缺少 requires-python",
                )
            )
        else:
            spec = requires_match.group(1).strip()
            min_match = _REQUIRES_MIN_RE.search(spec)
            if min_match is None:
                details.add(
                    _detail(
                        "python_requires",
                        "Python 版本约束",
                        STATUS_FAIL,
                        f"requires-python {spec}",
                        "requires-python 格式无法识别",
                    )
                )
            elif not py_actual:
                details.add(
                    _detail(
                        "python_requires",
                        "Python 版本约束",
                        STATUS_FAIL,
                        f"requires-python {spec}",
                        "缺 backend/.python-version 无法核对一致性",
                    )
                )
            elif not _version_matches(py_actual, min_match.group(1)):
                details.add(
                    _detail(
                        "python_requires",
                        "Python 版本约束",
                        STATUS_FAIL,
                        f"requires-python {spec}（.python-version {py_actual}）",
                        "requires-python 与 .python-version 不一致",
                    )
                )
            else:
                details.add(
                    _detail(
                        "python_requires",
                        "Python 版本约束",
                        STATUS_PASS,
                        f"requires-python {spec}（与 .python-version 一致）",
                    )
                )

    nvmrc_text = _read_text(root / ".nvmrc")
    node_actual = nvmrc_text.strip() if nvmrc_text is not None else ""
    if nvmrc_text is None:
        details.add(_detail("node_version", "Node 版本", STATUS_FAIL, "缺失", "文件 .nvmrc 缺失"))
    elif not node_actual:
        details.add(_detail("node_version", "Node 版本", STATUS_FAIL, "空", ".nvmrc 为空"))
    elif not _version_matches(node_actual, node_expected):
        details.add(
            _detail("node_version", "Node 版本", STATUS_FAIL, f"{node_actual}（基线 {node_expected}）", "与基线不一致")
        )
    else:
        details.add(_detail("node_version", "Node 版本", STATUS_PASS, f"{node_actual}（基线 {node_expected}）"))

    package_json_text = _read_text(root / "package.json")
    if package_json_text is None:
        details.add(_detail("pnpm_version", "pnpm 版本", STATUS_FAIL, "缺失", "文件 package.json 缺失"))
    else:
        try:
            package_payload = json.loads(package_json_text)
        except ValueError:
            package_payload = None
        if not isinstance(package_payload, dict):
            details.add(
                _detail("pnpm_version", "pnpm 版本", STATUS_FAIL, "无法解析", "package.json 不是合法 JSON 对象")
            )
        else:
            raw_manager = package_payload.get("packageManager")
            if not isinstance(raw_manager, str) or not raw_manager.strip():
                details.add(
                    _detail("pnpm_version", "pnpm 版本", STATUS_FAIL, "缺失", "package.json 缺少 packageManager")
                )
            elif not raw_manager.startswith("pnpm@"):
                details.add(
                    _detail(
                        "pnpm_version",
                        "pnpm 版本",
                        STATUS_FAIL,
                        raw_manager,
                        "packageManager 不是 pnpm",
                    )
                )
            else:
                pnpm_actual = raw_manager.split("@", 1)[1].split("+", 1)[0]
                if not _version_matches(pnpm_actual, pnpm_expected):
                    details.add(
                        _detail(
                            "pnpm_version",
                            "pnpm 版本",
                            STATUS_FAIL,
                            f"{pnpm_actual}（基线 {pnpm_expected}）",
                            "与基线不一致",
                        )
                    )
                else:
                    details.add(
                        _detail(
                            "pnpm_version",
                            "pnpm 版本",
                            STATUS_PASS,
                            f"{pnpm_actual}（基线 {pnpm_expected}）",
                        )
                    )

    uv_info = parse_uv_lock(root / "backend" / "uv.lock")
    if not uv_info.present:
        details.add(_detail("uv_lock", "后端锁文件", STATUS_FAIL, "缺失", "文件 backend/uv.lock 缺失"))
    elif not uv_info.version or not uv_info.requires_python:
        details.add(_detail("uv_lock", "后端锁文件", STATUS_FAIL, "无法解析", "backend/uv.lock 缺少顶层版本字段"))
    elif uv_info.version != uv_lock_expected:
        details.add(
            _detail(
                "uv_lock",
                "后端锁文件",
                STATUS_FAIL,
                f"version {uv_info.version}（基线 {uv_lock_expected}）",
                "锁版本与基线不一致",
            )
        )
    elif uv_info.packages <= 0:
        details.add(_detail("uv_lock", "后端锁文件", STATUS_FAIL, "0 个依赖包", "未解析到依赖包"))
    else:
        min_match = _REQUIRES_MIN_RE.search(uv_info.requires_python)
        if min_match is None:
            details.add(
                _detail(
                    "uv_lock",
                    "后端锁文件",
                    STATUS_FAIL,
                    uv_info.requires_python,
                    "requires-python 格式无法识别",
                )
            )
        elif not py_actual:
            details.add(
                _detail(
                    "uv_lock",
                    "后端锁文件",
                    STATUS_FAIL,
                    "缺 .python-version",
                    "缺 backend/.python-version 无法核对一致性",
                )
            )
        elif not _version_matches(py_actual, min_match.group(1)):
            details.add(
                _detail(
                    "uv_lock",
                    "后端锁文件",
                    STATUS_FAIL,
                    f"requires-python {uv_info.requires_python}（.python-version {py_actual}）",
                    "uv.lock 的 requires-python 与 .python-version 不一致",
                )
            )
        else:
            details.add(
                _detail(
                    "uv_lock",
                    "后端锁文件",
                    STATUS_PASS,
                    f"version {uv_info.version}，requires-python {uv_info.requires_python}，"
                    f"依赖包 {uv_info.packages} 个",
                )
            )

    pnpm_info = parse_pnpm_lock(root / "pnpm-lock.yaml")
    if not pnpm_info.present:
        details.add(_detail("pnpm_lock", "前端锁文件", STATUS_FAIL, "缺失", "文件 pnpm-lock.yaml 缺失"))
    elif not pnpm_info.lockfile_version:
        details.add(_detail("pnpm_lock", "前端锁文件", STATUS_FAIL, "无法解析", "pnpm-lock.yaml 缺少 lockfileVersion"))
    elif pnpm_info.lockfile_version != pnpm_lock_expected:
        details.add(
            _detail(
                "pnpm_lock",
                "前端锁文件",
                STATUS_FAIL,
                f"lockfileVersion {pnpm_info.lockfile_version}（基线 {pnpm_lock_expected}）",
                "锁版本与基线不一致",
            )
        )
    elif pnpm_info.packages <= 0:
        details.add(_detail("pnpm_lock", "前端锁文件", STATUS_FAIL, "0 个依赖条目", "未解析到依赖条目"))
    else:
        details.add(
            _detail(
                "pnpm_lock",
                "前端锁文件",
                STATUS_PASS,
                f"lockfileVersion {pnpm_info.lockfile_version}，依赖条目 {pnpm_info.packages} 个",
            )
        )

    services_path = root / "deploy" / "compose" / "services.yml"
    services_text = _read_text(services_path)
    if services_text is None:
        details.add(_detail("service_images", "服务镜像", STATUS_FAIL, "缺失", "文件 deploy/compose/services.yml 缺失"))
    else:
        images = ConcurrentStableList[str]()
        for raw_line in services_text.splitlines():
            match = _IMAGE_LINE_RE.match(raw_line)
            if match is not None:
                images.add(match.group(1))
        if not images:
            details.add(_detail("service_images", "服务镜像", STATUS_FAIL, "0 个镜像", "services.yml 未声明服务镜像"))
        else:
            bad = [image for image in images if not _image_is_pinned(image)]
            if bad:
                details.add(
                    _detail(
                        "service_images",
                        "服务镜像",
                        STATUS_FAIL,
                        f"声明 {len(images)} 处，其中 {len(bad)} 处不符合必填版本约束",
                        "服务镜像需使用 BMS_TAG_* 必填变量且不得使用 latest",
                    )
                )
            else:
                details.add(
                    _detail(
                        "service_images",
                        "服务镜像",
                        STATUS_PASS,
                        f"声明 {len(images)} 处（均必填版本变量、无 latest）",
                    )
                )
    return make_result("versions", "版本", details)


def _is_strong_copyleft(license_id: str) -> bool:
    """判断许可是否属强传染（AGPL / GPL 非 LGPL / SSPL / Elv2）。"""
    upper = license_id.upper()
    if not upper:
        return False
    if "AGPL" in upper or "SSPL" in upper or "ELV2" in upper or "ELASTIC LICENSE" in upper:
        return True
    return "GPL" in upper and "LGPL" not in upper


def _extract_component_licenses(component: object) -> ConcurrentStableList[str]:
    """从 CycloneDX 组件条目提取许可标识（`license.id` / `license.name` / `expression`）。"""
    result = ConcurrentStableList[str]()
    if not isinstance(component, dict):
        return result
    raw_licenses = component.get("licenses")
    if not isinstance(raw_licenses, list):
        return result
    for item in raw_licenses:
        if not isinstance(item, dict):
            continue
        expression = item.get("expression")
        if isinstance(expression, str) and expression.strip():
            result.add(expression.strip())
            continue
        license_obj = item.get("license")
        if not isinstance(license_obj, dict):
            continue
        for field_name in ("id", "name"):
            raw = license_obj.get(field_name)
            if isinstance(raw, str) and raw.strip():
                result.add(raw.strip())
                break
    return result


def check_sbom(sbom_dir: Path) -> DetailResult:
    """SBOM 许可扫描子项（强传染许可判异常，无许可信息仅记数据）。"""
    name = "SBOM 许可扫描"
    if not sbom_dir.is_dir():
        return _detail("sbom_licenses", name, STATUS_UNAVAILABLE, "不可用", "SBOM 目录不存在")
    files = ConcurrentStableList(path for path in sorted(sbom_dir.glob("sbom-*.cyclonedx.json")) if path.is_file())
    if not files:
        return _detail(
            "sbom_licenses",
            name,
            STATUS_UNAVAILABLE,
            "不可用",
            "未找到 SBOM 文件（由 CI 镜像发布产物生成）",
        )
    components: ConcurrentStableDict[str, ConcurrentStableList[str]] = ConcurrentStableDict()
    for path in files:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except OSError, ValueError:
            return _detail(
                "sbom_licenses",
                name,
                STATUS_FAIL,
                f"SBOM 文件 {len(files)} 份，其中存在格式非法文件",
                "SBOM 文件不是合法 JSON",
            )
        if not isinstance(payload, dict):
            return _detail(
                "sbom_licenses",
                name,
                STATUS_FAIL,
                f"SBOM 文件 {len(files)} 份，其中存在结构非法文件",
                "SBOM 文件顶层不是对象",
            )
        raw_components = payload.get("components")
        if not isinstance(raw_components, list):
            return _detail(
                "sbom_licenses",
                name,
                STATUS_FAIL,
                f"SBOM 文件 {len(files)} 份，其中存在结构非法文件",
                "SBOM 文件缺少 components 列表",
            )
        for component in raw_components:
            if not isinstance(component, dict):
                return _detail(
                    "sbom_licenses",
                    name,
                    STATUS_FAIL,
                    f"SBOM 文件 {len(files)} 份，其中存在组件条目非法文件",
                    "SBOM 组件条目不是对象",
                )
            comp_name = str(component.get("name") or "").strip() or "未知组件"
            comp_version = str(component.get("version") or "").strip()
            key = f"{comp_name}@{comp_version}" if comp_version else comp_name
            extracted = _extract_component_licenses(component)
            bucket = components.get(key)
            if bucket is None:
                bucket = ConcurrentStableList[str]()
                components.set(key, bucket)
            for license_id in extracted:
                if license_id not in bucket:
                    bucket.add(license_id)
    license_counts: ConcurrentStableDict[str, int] = ConcurrentStableDict()
    missing = 0
    violations = ConcurrentStableList[str]()
    for key, licenses in components.items():
        if not licenses:
            missing += 1
            continue
        for license_id in licenses:
            license_counts.set(license_id, (license_counts.get(license_id) or 0) + 1)
            if _is_strong_copyleft(license_id):
                entry = f"{key}（{license_id}）"
                if entry not in violations:
                    violations.add(entry)
    distinct = len(license_counts)
    sorted_licenses = sorted(license_counts.keys())
    shown = sorted_licenses[:8]
    distribution = "、".join(f"{license_id} {license_counts.get(license_id) or 0}" for license_id in shown)
    if distinct > len(shown):
        distribution = f"{distribution} 等 {distinct} 种" if distribution else f"{distinct} 种"
    summary = (
        f"SBOM 文件 {len(files)} 份，组件 {len(components)} 个，"
        f"许可种类 {distinct} 种（{distribution or '无'}），无许可信息 {missing} 个"
    )
    if violations:
        preview = "、".join(violations[:5])
        suffix = " 等" if len(violations) > 5 else ""
        return _detail(
            "sbom_licenses",
            name,
            STATUS_FAIL,
            summary,
            f"发现强传染许可组件 {len(violations)} 个：{preview}{suffix}",
        )
    return _detail("sbom_licenses", name, STATUS_PASS, summary)


def check_licenses(root: Path, sbom_dir: Path) -> CheckResult:
    """检查 2：许可与依赖（许可声明 / 依赖清单 / 可选 SBOM 许可扫描）。"""
    details = ConcurrentStableList[DetailResult]()
    license_text = _read_text(root / "LICENSE")
    notice_text = _read_text(root / "NOTICE.md")
    if license_text is None or notice_text is None:
        missing_parts = ConcurrentStableList(
            label for label, text in (("LICENSE", license_text), ("NOTICE.md", notice_text)) if text is None
        )
        details.add(
            _detail(
                "license_notice",
                "许可声明",
                STATUS_FAIL,
                "缺失",
                f"许可声明文件缺失：{'、'.join(missing_parts)}",
            )
        )
    elif not license_text.strip() or not notice_text.strip():
        empty_parts = ConcurrentStableList(
            label for label, text in (("LICENSE", license_text), ("NOTICE.md", notice_text)) if not text.strip()
        )
        details.add(
            _detail(
                "license_notice",
                "许可声明",
                STATUS_FAIL,
                "为空",
                f"许可声明文件为空：{'、'.join(empty_parts)}",
            )
        )
    else:
        notice_count = notice_text.count("许可")
        if notice_count <= 0:
            details.add(
                _detail("license_notice", "许可声明", STATUS_FAIL, "未识别到许可声明", "NOTICE.md 未识别到许可声明")
            )
        else:
            details.add(
                _detail(
                    "license_notice",
                    "许可声明",
                    STATUS_PASS,
                    f"LICENSE 已存在（{len(license_text)} 字节），NOTICE.md 许可声明 {notice_count} 处",
                )
            )

    uv_info = parse_uv_lock(root / "backend" / "uv.lock")
    pnpm_info = parse_pnpm_lock(root / "pnpm-lock.yaml")
    deps_reasons = ConcurrentStableList[str]()
    if not uv_info.present:
        deps_reasons.add("backend/uv.lock 缺失")
    elif not uv_info.version or uv_info.packages <= 0:
        deps_reasons.add("backend/uv.lock 不可解析或无依赖条目")
    if not pnpm_info.present:
        deps_reasons.add("pnpm-lock.yaml 缺失")
    elif not pnpm_info.lockfile_version or pnpm_info.packages <= 0:
        deps_reasons.add("pnpm-lock.yaml 不可解析或无依赖条目")
    if deps_reasons:
        details.add(
            _detail(
                "lockfile_dependencies",
                "依赖清单",
                STATUS_FAIL,
                f"后端依赖 {uv_info.packages} 个，前端依赖条目 {pnpm_info.packages} 个",
                "；".join(deps_reasons),
            )
        )
    else:
        details.add(
            _detail(
                "lockfile_dependencies",
                "依赖清单",
                STATUS_PASS,
                f"后端依赖 {uv_info.packages} 个，前端依赖条目 {pnpm_info.packages} 个",
            )
        )

    details.add(check_sbom(sbom_dir))
    return make_result("licenses", "许可与依赖", details)


def _format_number(value: float) -> str:
    """格式化指标数值（整数不带小数，其余最多 3 位小数）。"""
    if value == int(value):
        return str(int(value))
    return f"{value:.3f}".rstrip("0").rstrip(".")


def http_get_json(url: str, timeout: int) -> object:
    """GET 请求并解析 JSON（只读；无凭据头）。

    Args:
        url: 请求地址。
        timeout: 超时秒数。

    Returns:
        object: 解析后的 JSON 对象。
    """
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = response.read().decode("utf-8")
    return cast("object", json.loads(payload))


def query_prometheus_value(base_url: str, indicator: CapacityIndicator, timeout: int) -> ProbeValue:
    """查询 Prometheus HTTP API 单项指标值（不回显 URL / 响应原文）。"""
    query = urllib.parse.urlencode({"query": indicator.promql})
    url = f"{base_url.rstrip('/')}/api/v1/query?{query}"
    try:
        payload = http_get_json(url, timeout)
    except urllib.error.HTTPError as exc:
        return ProbeValue(STATUS_UNAVAILABLE, None, f"Prometheus 请求失败（HTTP {exc.code}）")
    except urllib.error.URLError, TimeoutError, OSError:
        return ProbeValue(STATUS_UNAVAILABLE, None, "Prometheus 不可达或超时")
    except ValueError:
        return ProbeValue(STATUS_UNAVAILABLE, None, "Prometheus 响应不是合法 JSON")
    if not isinstance(payload, dict):
        return ProbeValue(STATUS_UNAVAILABLE, None, "Prometheus 响应格式异常")
    if payload.get("status") != "success":
        return ProbeValue(STATUS_UNAVAILABLE, None, "Prometheus 查询未成功")
    data = payload.get("data")
    if not isinstance(data, dict):
        return ProbeValue(STATUS_UNAVAILABLE, None, "Prometheus 响应缺少 data")
    result = data.get("result")
    if not isinstance(result, list):
        return ProbeValue(STATUS_UNAVAILABLE, None, "Prometheus 响应 result 格式异常")
    if not result:
        return ProbeValue(STATUS_UNAVAILABLE, None, "指标无数据")
    first = result[0]
    if not isinstance(first, dict):
        return ProbeValue(STATUS_UNAVAILABLE, None, "Prometheus 结果条目格式异常")
    raw_value = first.get("value")
    if not isinstance(raw_value, list) or len(raw_value) < 2:
        return ProbeValue(STATUS_UNAVAILABLE, None, "Prometheus 结果缺少指标值")
    try:
        value = float(raw_value[1])
    except TypeError, ValueError:
        return ProbeValue(STATUS_UNAVAILABLE, None, "指标值非法")
    if not math.isfinite(value):
        return ProbeValue(STATUS_UNAVAILABLE, None, "指标值非有限数")
    return ProbeValue("ok", value)


def _load_capacity_file(path: Path) -> tuple[ConcurrentStableDict[str, float], str]:
    """读取本地容量水位 JSON（返回 `(指标值表, 错误原因)`）。"""
    values: ConcurrentStableDict[str, float] = ConcurrentStableDict()
    if not path.is_file():
        return values, "本地水位文件不存在"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return values, "本地水位文件不可读取或不是合法 JSON"
    if not isinstance(payload, dict):
        return values, "本地水位文件格式非法（不是对象）"
    known_ids = ConcurrentStableList(indicator.indicator_id for indicator in CAPACITY_INDICATORS)
    for key, raw in payload.items():
        if key not in known_ids:
            continue
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            return values, f"本地水位文件指标值非法：{key}"
        number = float(raw)
        if not math.isfinite(number):
            return values, f"本地水位文件指标值非法：{key}"
        values.set(str(key), number)
    return values, ""


def _judge_capacity(indicator: CapacityIndicator, value: float, source: str, today: date) -> DetailResult:
    """按指标阈值判定单项水位结果。"""
    formatted = f"{_format_number(value)} {indicator.unit}".strip()
    threshold = f"{_format_number(indicator.threshold)} {indicator.unit}".strip()
    if indicator.judge_day_from and today.day < indicator.judge_day_from:
        return _detail(
            indicator.indicator_id,
            indicator.name,
            STATUS_PASS,
            f"{formatted}（{source}；未到当月 {indicator.judge_day_from} 日，仅报告）",
        )
    if indicator.comparator == "lt":
        if value < indicator.threshold:
            return _detail(
                indicator.indicator_id,
                indicator.name,
                STATUS_FAIL,
                f"{formatted}（{source}，阈值 ≥ {threshold}）",
                "低于阈值",
            )
        return _detail(indicator.indicator_id, indicator.name, STATUS_PASS, f"{formatted}（{source}）")
    if value > indicator.threshold:
        return _detail(
            indicator.indicator_id,
            indicator.name,
            STATUS_FAIL,
            f"{formatted}（{source}，阈值 ≤ {threshold}）",
            "超过阈值",
        )
    return _detail(indicator.indicator_id, indicator.name, STATUS_PASS, f"{formatted}（{source}）")


def check_capacity(
    prometheus_url: str,
    capacity_file: Path | None,
    today: date | None = None,
    timeout: int = PROMETHEUS_TIMEOUT_SECONDS,
) -> CheckResult:
    """检查 3：容量水位（本地水位文件优先，缺键回退 Prometheus，均未配置则不可用）。"""
    current_day = today or datetime.now(UTC).date()
    file_values: ConcurrentStableDict[str, float] = ConcurrentStableDict()
    file_error = ""
    if capacity_file is not None:
        file_values, file_error = _load_capacity_file(capacity_file)
    else:
        file_error = "未配置 Prometheus 端点与本地水位文件"
    details = ConcurrentStableList[DetailResult]()
    for indicator in CAPACITY_INDICATORS:
        if indicator.indicator_id in file_values:
            value = file_values.get(indicator.indicator_id)
            if value is not None:
                details.add(_judge_capacity(indicator, value, "本地水位文件", current_day))
                continue
        if prometheus_url.strip():
            probe = query_prometheus_value(prometheus_url.strip(), indicator, timeout)
            if probe.status == "ok" and probe.value is not None:
                details.add(_judge_capacity(indicator, probe.value, "Prometheus", current_day))
            else:
                details.add(
                    _detail(
                        indicator.indicator_id,
                        indicator.name,
                        STATUS_UNAVAILABLE,
                        "不可用",
                        probe.reason or "Prometheus 查询失败",
                    )
                )
            continue
        if capacity_file is not None and not file_error:
            reason = "本地水位文件缺少该指标且未配置 Prometheus 端点"
        elif file_error:
            reason = file_error
        else:
            reason = "未配置数据源"
        details.add(_detail(indicator.indicator_id, indicator.name, STATUS_UNAVAILABLE, "不可用", reason))
    return make_result("capacity", "容量水位", details)


def redact_text(text: str) -> str:
    """输出前统一脱敏：URL / 连接串内嵌凭据 / IPv4 / 令牌前缀 / 密钥赋值 / DM8 USERID。

    Args:
        text: 待输出文本。

    Returns:
        str: 脱敏后的文本。
    """
    redacted = _URL_RE.sub(_REDACTED, text)
    redacted = _CONN_CRED_RE.sub(_REDACTED, redacted)
    redacted = _IPV4_RE.sub(_REDACTED, redacted)
    redacted = _TOKEN_RE.sub(_REDACTED, redacted)
    redacted = _DM8_USERID_RE.sub(_REDACTED, redacted)
    return _SECRET_ASSIGN_RE.sub(_REDACTED, redacted)


def load_credential_module() -> ModuleType | None:
    """加载同级 `scripts/tools/deploy/check_credentials.py`（失败返回 `None`）。"""
    path = Path(__file__).resolve().parents[1] / "deploy" / "check_credentials.py"
    if not path.is_file():
        return None
    try:
        spec = importlib.util.spec_from_file_location("governance_check_credentials", path)
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        sys.modules["governance_check_credentials"] = module
        spec.loader.exec_module(module)
        return module
    except Exception:
        return None


def evaluate_credential_token(module: ModuleType, key: str, credential: object, api_url: str) -> object:
    """薄封装 `check_credentials.evaluate_token`（单测 monkeypatch 注入点）。"""
    return module.evaluate_token(key, credential, api_url, timeout=CREDENTIAL_TIMEOUT_SECONDS)


def credential_detail(
    module: ModuleType,
    key: str,
    token: object,
    threshold: int,
    today: date | None = None,
) -> DetailResult:
    """把 `check_credentials.TokenStatus` 判定为三态子项结果（不含凭据值）。"""
    name = key
    state = str(getattr(token, "state", ""))
    expires_at = str(getattr(token, "expires_at", "") or "")
    raw_detail = str(getattr(token, "detail", "") or "")
    if state == "unreachable":
        return _detail(
            f"credential_{key}",
            name,
            STATUS_UNAVAILABLE,
            "不可用",
            redact_text(raw_detail or "GitLab API 不可达"),
        )
    if state == "missing":
        return _detail(f"credential_{key}", name, STATUS_FAIL, "缺失", redact_text(raw_detail or "未配置"))
    if state == "invalid":
        return _detail(f"credential_{key}", name, STATUS_FAIL, "失效", redact_text(raw_detail or "凭据无效"))
    if state != "ok":
        return _detail(f"credential_{key}", name, STATUS_UNAVAILABLE, "不可用", "凭据评估状态未知")
    base_day = today or datetime.now(UTC).date()
    try:
        remaining = module.days_left(expires_at, base_day)
    except Exception:
        return _detail(f"credential_{key}", name, STATUS_UNAVAILABLE, "不可用", "剩余天数计算异常")
    if remaining is None:
        return _detail(f"credential_{key}", name, STATUS_PASS, "有效，未设置到期日（长期有效）")
    if remaining < 0:
        return _detail(
            f"credential_{key}",
            name,
            STATUS_FAIL,
            f"到期日 {expires_at or '未知'}，剩余 {remaining} 天",
            "已过期",
        )
    if remaining <= threshold:
        return _detail(
            f"credential_{key}",
            name,
            STATUS_FAIL,
            f"到期日 {expires_at or '未知'}，剩余 {remaining} 天",
            f"临期（阈值 {threshold} 天）",
        )
    return _detail(
        f"credential_{key}",
        name,
        STATUS_PASS,
        f"有效，到期日 {expires_at or '未知'}，剩余 {remaining} 天",
    )


def _credential_inputs(
    env_file: Path, environ: ConcurrentStableDict[str, str] | None = None
) -> tuple[ConcurrentStableDict[str, str], ConcurrentStableDict[str, str]]:
    """解析生效环境与 `.env` 原始值（用于来源 / 遮蔽冲突判定）。"""
    file_values = parse_env_file(env_file)
    merged = ConcurrentStableDict(file_values)
    for key, value in _environ_map(environ).items():
        text = value.strip()
        if text:
            merged.set(key, text)
    return merged, file_values


def check_credentials(
    env_file: Path,
    threshold: int = DEFAULT_CREDENTIAL_DAYS,
    today: date | None = None,
    environ: ConcurrentStableDict[str, str] | None = None,
) -> CheckResult:
    """检查 4：密钥与凭据（复用 `check_credentials.py` 函数，输出到期 / 缺失状态，不含凭据值）。"""
    env, file_values = _credential_inputs(env_file, environ)
    process_env = _environ_map(environ)
    module = load_credential_module()
    details = ConcurrentStableList[DetailResult]()
    if module is None:
        for key in CREDENTIAL_KEYS:
            details.add(
                _detail(
                    f"credential_{key}",
                    key,
                    STATUS_UNAVAILABLE,
                    "不可用",
                    "凭据评估模块不可用（check_credentials.py 加载失败）",
                )
            )
        return make_result("credentials", "密钥与凭据", details)
    api_url = (env.get(API_URL_KEY) or "").strip()
    for key in CREDENTIAL_KEYS:
        env_value = (process_env.get(key) or "").strip()
        file_value = file_values.get(key, "")
        merged_value = (env.get(key) or "").strip()
        if env_value:
            source = "环境变量"
            conflict = bool(file_value) and file_value != env_value
        elif file_value:
            source = ".env"
            conflict = False
        else:
            source = "缺失"
            conflict = False
        try:
            credential = module.Credential(
                key=key,
                value=merged_value,
                source=source,
                conflict=conflict,
            )
            token = evaluate_credential_token(module, key, credential, api_url)
        except Exception:
            details.add(_detail(f"credential_{key}", key, STATUS_UNAVAILABLE, "不可用", "凭据评估异常"))
            continue
        result = credential_detail(module, key, token, threshold, today)
        if conflict:
            if result.status == STATUS_PASS:
                result = _detail(
                    result.detail_id,
                    result.name,
                    result.status,
                    f"{result.value}；注意：环境变量与 .env 同键不一致（环境变量优先）",
                )
            else:
                conflict_note = "环境变量与 .env 同键不一致（环境变量优先，注意遮蔽）"
                reason = f"{result.reason}；{conflict_note}" if result.reason else conflict_note
                result = _detail(result.detail_id, result.name, result.status, result.value, reason)
        details.add(result)
    return make_result("credentials", "密钥与凭据", details)


def build_report(options: Options) -> InventoryReport:
    """执行 4 类检查并组装报告。"""
    baseline = resolve_baseline(options.root, options.baseline_file)
    items = ConcurrentStableList(
        [
            check_versions(options.root, baseline),
            check_licenses(options.root, options.sbom_dir),
            check_capacity(options.prometheus_url, options.capacity_file),
            check_credentials(options.env_file, options.credential_days),
        ]
    )
    return InventoryReport(
        generated_at=datetime.now(UTC).isoformat(timespec="seconds"),
        root=str(options.root),
        strict=options.strict,
        items=ConcurrentStableFrozenList([*items]),
    )


def summarize(items: ConcurrentStableFrozenList[CheckResult]) -> ConcurrentStableDict[str, int]:
    """统计各类别状态数量（JSON `summary` 口径）。"""
    counts: ConcurrentStableDict[str, int] = ConcurrentStableDict({"passed": 0, "failed": 0, "unavailable": 0})
    for item in items:
        key = SUMMARY_KEYS.get(item.status)
        if key is not None:
            counts.set(key, (counts.get(key) or 0) + 1)
    return counts


def compute_exit_code(report: InventoryReport) -> int:
    """计算退出码：存在异常 → 1；严格模式存在不可用 → 1；其余 → 0。"""
    if any(item.status == STATUS_FAIL for item in report.items):
        return 1
    if report.strict and any(item.status == STATUS_UNAVAILABLE for item in report.items):
        return 1
    return 0


def render_text(report: InventoryReport, exit_code: int) -> str:
    """渲染中文文本报告（逐类状态 / 证据 / 原因 + 汇总）。"""
    total = len(report.items)
    lines = ConcurrentStableList(["== 容量与许可清单 =="])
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
        f" / 不可用 {summary.get('unavailable') or 0}；退出码 {exit_code}{mode}"
    )
    return "\n".join(lines)


def report_payload(report: InventoryReport, exit_code: int) -> ConcurrentStableDict[str, object]:
    """构造结构化 JSON 载荷（字段固定；输出前逐字段脱敏）。"""
    items = ConcurrentStableList[ConcurrentStableDict[str, object]]()
    for item in report.items:
        details = ConcurrentStableList[ConcurrentStableDict[str, object]]()
        for detail in item.details:
            details.add(
                ConcurrentStableDict(
                    {
                        "id": redact_text(detail.detail_id),
                        "name": redact_text(detail.name),
                        "status": detail.status,
                        "value": redact_text(detail.value),
                        "reason": redact_text(detail.reason),
                    }
                )
            )
        items.add(
            ConcurrentStableDict(
                {
                    "id": item.item_id,
                    "name": redact_text(item.name),
                    "status": item.status,
                    "evidence": redact_text(item.evidence),
                    "reason": redact_text(item.reason),
                    "details": details,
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


def _resolve_under(root: Path, raw: str) -> Path:
    """解析相对路径（相对 `<root>`）。"""
    path = Path(raw)
    return path if path.is_absolute() else root / path


def build_parser() -> argparse.ArgumentParser:
    """构建命令行参数解析器。"""
    parser = argparse.ArgumentParser(
        description="容量与许可清单治理脚本（只读；缺失数据源逐项降级为不可用）",
        epilog=("退出码：0 无异常（含仅不可用）；1 存在异常（--strict 时不可用也视为失败）；2 参数或根目录错误"),
    )
    parser.add_argument("--root", default=".", help="仓库根目录（默认当前目录）")
    parser.add_argument("--strict", action="store_true", help="严格模式：不可用项视为失败（退出码 1）")
    parser.add_argument("--json", action="store_true", help="输出结构化 JSON 到标准输出")
    parser.add_argument("--env-file", default="", help="环境键值文件（默认 <root>/deploy/.env）")
    parser.add_argument(
        "--baseline-file",
        default="",
        help="版本基线 JSON 文件（默认尝试 <root>/deploy/governance/inventory_baseline.json，缺失用内置基线）",
    )
    parser.add_argument(
        "--prometheus-url",
        default="",
        help="Prometheus HTTP API 基址（默认 BMS_INVENTORY_PROMETHEUS_URL，未配置则不查询）",
    )
    parser.add_argument("--capacity-file", default="", help="本地容量水位 JSON 文件（可选，按指标键取值）")
    parser.add_argument("--sbom-dir", default="", help="SBOM 目录（扫描 sbom-*.cyclonedx.json；默认 <root>）")
    parser.add_argument(
        "--credential-days",
        type=int,
        default=DEFAULT_CREDENTIAL_DAYS,
        help=f"凭据临期阈值（天，默认 {DEFAULT_CREDENTIAL_DAYS}）",
    )
    return parser


def main(argv: ConcurrentStableList[str] | None = None) -> int:
    """入口：解析参数、跑 4 类检查、输出报告并返回退出码。"""
    args = build_parser().parse_args(argv)
    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"根目录不存在或不是目录：{args.root}")
        return 2
    if args.credential_days < 0:
        print("--credential-days 不能为负数")
        return 2
    env_file = Path(args.env_file) if args.env_file else Path("deploy") / ".env"
    if not env_file.is_absolute():
        env_file = root / env_file
    env = effective_env(env_file)
    prometheus_url = str(args.prometheus_url).strip() or (env.get(PROMETHEUS_URL_KEY) or "").strip()
    baseline_file = _resolve_under(root, str(args.baseline_file)) if args.baseline_file else None
    capacity_file = _resolve_under(root, str(args.capacity_file)) if args.capacity_file else None
    sbom_dir = _resolve_under(root, str(args.sbom_dir)) if args.sbom_dir else root
    options = Options(
        root=root,
        strict=bool(args.strict),
        as_json=bool(args.json),
        env_file=env_file,
        baseline_file=baseline_file,
        prometheus_url=prometheus_url,
        capacity_file=capacity_file,
        sbom_dir=sbom_dir,
        credential_days=int(args.credential_days),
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

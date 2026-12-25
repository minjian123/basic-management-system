"""容量与许可清单治理脚本用例（`scripts/tools/governance/check_inventory.py`）。

覆盖：配置与基线解析、版本检查（版本文件 / 锁文件 / 服务镜像声明）、许可与依赖（声明 / 锁文件 / SBOM 许可扫描）、
容量水位（Prometheus 查询 / 本地水位文件 / 组合判定）、凭据到期（复用 check_credentials 评估函数）、
组合状态与降级、脱敏、文本 / JSON 输出、退出码与严格模式。
全部用临时目录夹具 / mock，不依赖真实 GitLab、Prometheus、SBOM 产物或部署机。
"""

import importlib.util
import json
import sys
import urllib.error
from datetime import date
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.serialization import normalize_collections
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3657)

_REPO_ROOT = Path(__file__).resolve().parents[5]
_GOVERNANCE_DIR = _REPO_ROOT / "scripts" / "tools" / "governance"


def _load(name: str, filename: str) -> ModuleType:
    """按文件路径加载脚本模块（`scripts/` 不是包，且各仓复用同名脚本）。"""
    spec = importlib.util.spec_from_file_location(name, _GOVERNANCE_DIR / filename)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载脚本模块：{filename}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


check_inventory = _load("governance_check_inventory", "check_inventory.py")


def _write_valid_repo(root: Path) -> None:
    """在临时目录写入一套符合基线的仓库夹具文件。"""
    (root / "backend" / "libs" / "bms_core").mkdir(parents=True, exist_ok=True)
    (root / "backend" / ".python-version").write_text("3.14\n", encoding="utf-8")
    (root / "backend" / "libs" / "bms_core" / "pyproject.toml").write_text(
        '[project]\nrequires-python = ">=3.14"\n', encoding="utf-8"
    )
    (root / "backend" / "uv.lock").write_text(
        'version = 1\nrequires-python = ">=3.14"\n\n[[package]]\nname = "a"\nversion = "1.0.0"\n'
        '[[package]]\nname = "b"\nversion = "2.0.0"\n',
        encoding="utf-8",
    )
    (root / ".nvmrc").write_text("22\n", encoding="utf-8")
    (root / "package.json").write_text(
        json.dumps({"name": "fixture", "packageManager": "pnpm@11.7.0"}), encoding="utf-8"
    )
    (root / "pnpm-lock.yaml").write_text(
        "lockfileVersion: '9.0'\n\npackages:\n\n  'a@1.0.0':\n    resolution: {integrity: sha}\n"
        "  'b@2.0.0':\n    resolution: {integrity: sha}\n\nsnapshots:\n\n  'a@1.0.0':\n    optional: true\n",
        encoding="utf-8",
    )
    (root / "deploy" / "compose").mkdir(parents=True, exist_ok=True)
    (root / "deploy" / "compose" / "services.yml").write_text(
        "services:\n"
        "  platform:\n"
        "    image: registry.example/bms-platform:${BMS_TAG_PLATFORM:?BMS_TAG_PLATFORM required}\n"
        "  identity:\n"
        "    image: registry.example/bms-identity:${BMS_TAG_IDENTITY:?BMS_TAG_IDENTITY required}\n",
        encoding="utf-8",
    )
    (root / "LICENSE").write_text("MIT License\n", encoding="utf-8")
    (root / "NOTICE.md").write_text("# NOTICE\n\n许可协议：MIT\n", encoding="utf-8")


def _detail_by_id(result: Any) -> ConcurrentStableDict[str, Any]:
    """按子项 id 建索引（便于断言）。"""
    mapping: ConcurrentStableDict[str, Any] = ConcurrentStableDict()
    for detail in result.details:
        mapping.set(detail.detail_id, detail)
    return mapping


def _credential_module() -> ModuleType:
    """加载真实 `check_credentials.py` 模块（本地脚本，不触网）。"""
    module = check_inventory.load_credential_module()
    if module is None:
        raise RuntimeError("无法加载 check_credentials.py")
    return module


def _token(state: str, *, expires_at: str = "", detail: str = "") -> Any:
    """构造 TokenStatus 替身。"""
    return SimpleNamespace(state=state, expires_at=expires_at, detail=detail)


def _fake_evaluate(
    handler: Any,
) -> Any:
    """构造 evaluate_credential_token 假实现。"""

    def runner(module: ModuleType, key: str, credential: object, api_url: str) -> object:
        return handler(key, credential, api_url)

    return runner


def _fake_http_payload(payload: object) -> Any:
    """构造固定返回值的 http_get_json 假实现。"""

    def runner(url: str, timeout: int) -> object:
        return payload

    return runner


def _fake_prom(
    mapping: ConcurrentStableDict[str, Any],
) -> Any:
    """构造 query_prometheus_value 假实现（按指标 id 返回结果）。"""

    def runner(base_url: str, indicator: Any, timeout: int) -> Any:
        return mapping[indicator.indicator_id]

    return runner


class TestConfigAndBaseline(UnitCase):
    """配置解析与版本基线。"""

    def test_parse_env_file_handles_comments_quotes_and_duplicates(self) -> None:
        root = cast("Path", self.tmp_path)
        env_file = root / ".env"
        env_file.write_text(
            "# 注释\n\nKEY=\"quoted\"\nTOKEN='single'\nHAS=eq=1\n=empty-key\nBADLINE\nKEY=second\n",
            encoding="utf-8",
        )

        values = check_inventory.parse_env_file(env_file)

        assert values.get("KEY") == "second"
        assert values.get("TOKEN") == "single"
        assert values.get("HAS") == "eq=1"
        assert values.get("") is None
        assert values.get("BADLINE") is None

    def test_parse_env_file_missing_returns_empty(self) -> None:
        root = cast("Path", self.tmp_path)
        values = check_inventory.parse_env_file(root / "missing.env")
        assert len(values) == 0

    def test_effective_env_process_overrides_file_and_ignores_empty(self) -> None:
        root = cast("Path", self.tmp_path)
        env_file = root / ".env"
        env_file.write_text("A=file-a\nB=file-b\n", encoding="utf-8")
        environ = ConcurrentStableDict({"A": "env-a", "B": "   "})

        values = check_inventory.effective_env(env_file, environ)

        assert values.get("A") == "env-a"
        assert values.get("B") == "file-b"

    def test_resolve_baseline_defaults_without_file(self) -> None:
        root = cast("Path", self.tmp_path)
        baseline = check_inventory.resolve_baseline(root, None)

        assert baseline.reason == ""
        assert baseline.values.get("python") == "3.14"
        assert baseline.values.get("node") == "22"
        assert baseline.values.get("pnpm") == "11"
        assert baseline.values.get("uv_lock_version") == "1"
        assert baseline.values.get("pnpm_lockfile_version") == "9.0"

    def test_resolve_baseline_default_file_overrides_known_keys(self) -> None:
        root = cast("Path", self.tmp_path)
        baseline_dir = root / "deploy" / "governance"
        baseline_dir.mkdir(parents=True, exist_ok=True)
        (baseline_dir / "inventory_baseline.json").write_text(
            json.dumps({"python": "3.15", "node": "24", "unknown": "x"}), encoding="utf-8"
        )

        baseline = check_inventory.resolve_baseline(root, None)

        assert baseline.reason == ""
        assert baseline.values.get("python") == "3.15"
        assert baseline.values.get("node") == "24"
        assert baseline.values.get("pnpm") == "11"
        assert "unknown" not in baseline.values

    def test_resolve_baseline_explicit_missing_or_invalid(self) -> None:
        root = cast("Path", self.tmp_path)
        missing = check_inventory.resolve_baseline(root, root / "nope.json")
        assert missing.reason == "基线文件不存在"
        assert missing.values.get("python") == "3.14"

        bad_json = root / "bad.json"
        bad_json.write_text("{not-json", encoding="utf-8")
        assert "不是合法 JSON" in check_inventory.resolve_baseline(root, bad_json).reason

        not_object = root / "list.json"
        not_object.write_text("[1, 2]", encoding="utf-8")
        assert "不是对象" in check_inventory.resolve_baseline(root, not_object).reason

        bad_value = root / "bad-value.json"
        bad_value.write_text(json.dumps({"python": 314}), encoding="utf-8")
        assert "非空字符串" in check_inventory.resolve_baseline(root, bad_value).reason

    def test_resolve_baseline_default_file_invalid_reports_reason(self) -> None:
        root = cast("Path", self.tmp_path)
        baseline_dir = root / "deploy" / "governance"
        baseline_dir.mkdir(parents=True, exist_ok=True)
        (baseline_dir / "inventory_baseline.json").write_text("oops", encoding="utf-8")

        baseline = check_inventory.resolve_baseline(root, None)

        assert baseline.reason != ""
        assert baseline.values.get("python") == "3.14"

    def test_resolve_under_relative_and_absolute(self) -> None:
        root = cast("Path", self.tmp_path)
        assert check_inventory._resolve_under(root, "a/b") == root / "a" / "b"
        absolute = root / "x.json"
        assert check_inventory._resolve_under(root, str(absolute)) == absolute


class TestVersions(UnitCase):
    """版本检查（版本文件 / 锁文件 / 服务镜像声明）。"""

    def _baseline(self, root: Path) -> Any:
        return check_inventory.resolve_baseline(root, None)

    def test_all_match_passes_with_seven_details(self) -> None:
        root = cast("Path", self.tmp_path)
        _write_valid_repo(root)

        result = check_inventory.check_versions(root, self._baseline(root))

        assert result.status == "pass"
        assert len(result.details) == 7
        assert "3.14" in result.evidence
        assert "11.7.0" in result.evidence
        assert "服务镜像：声明 2 处" in result.evidence
        assert result.reason == ""

    def test_python_version_file_missing_empty_or_mismatch(self) -> None:
        root = cast("Path", self.tmp_path)
        _write_valid_repo(root)
        baseline = self._baseline(root)
        py_file = root / "backend" / ".python-version"

        py_file.write_text("\n", encoding="utf-8")
        details = _detail_by_id(check_inventory.check_versions(root, baseline))
        assert details["python_version"].status == "fail"
        assert details["python_version"].reason == "backend/.python-version 为空"

        py_file.write_text("3.13\n", encoding="utf-8")
        details = _detail_by_id(check_inventory.check_versions(root, baseline))
        assert details["python_version"].status == "fail"
        assert details["python_version"].reason == "与基线不一致"

        py_file.unlink()
        details = _detail_by_id(check_inventory.check_versions(root, baseline))
        assert details["python_version"].status == "fail"
        assert "缺失" in details["python_version"].reason
        assert details["python_requires"].status == "fail"
        assert details["uv_lock"].status == "fail"

    def test_python_requires_branches(self) -> None:
        root = cast("Path", self.tmp_path)
        _write_valid_repo(root)
        baseline = self._baseline(root)
        req_file = root / "backend" / "libs" / "bms_core" / "pyproject.toml"

        req_file.write_text('[project]\nname = "x"\n', encoding="utf-8")
        assert _detail_by_id(check_inventory.check_versions(root, baseline))["python_requires"].reason == (
            "pyproject.toml 缺少 requires-python"
        )

        req_file.write_text('requires-python = "~=3.14"\n', encoding="utf-8")
        assert _detail_by_id(check_inventory.check_versions(root, baseline))["python_requires"].reason == (
            "requires-python 格式无法识别"
        )

        req_file.write_text('requires-python = ">=3.15"\n', encoding="utf-8")
        assert _detail_by_id(check_inventory.check_versions(root, baseline))["python_requires"].status == "fail"

        req_file.unlink()
        assert "缺失" in _detail_by_id(check_inventory.check_versions(root, baseline))["python_requires"].reason

    def test_node_and_package_manager_branches(self) -> None:
        root = cast("Path", self.tmp_path)
        _write_valid_repo(root)
        baseline = self._baseline(root)
        nvmrc = root / ".nvmrc"
        package_json = root / "package.json"

        nvmrc.write_text("\n", encoding="utf-8")
        assert _detail_by_id(check_inventory.check_versions(root, baseline))["node_version"].reason == ".nvmrc 为空"
        nvmrc.write_text("20\n", encoding="utf-8")
        assert _detail_by_id(check_inventory.check_versions(root, baseline))["node_version"].reason == "与基线不一致"
        nvmrc.unlink()
        assert "缺失" in _detail_by_id(check_inventory.check_versions(root, baseline))["node_version"].reason
        nvmrc.write_text("22.11.0\n", encoding="utf-8")
        assert _detail_by_id(check_inventory.check_versions(root, baseline))["node_version"].status == "pass"

        package_json.write_text("{bad", encoding="utf-8")
        assert _detail_by_id(check_inventory.check_versions(root, baseline))["pnpm_version"].reason == (
            "package.json 不是合法 JSON 对象"
        )
        package_json.write_text(json.dumps({"name": "x"}), encoding="utf-8")
        assert _detail_by_id(check_inventory.check_versions(root, baseline))["pnpm_version"].reason == (
            "package.json 缺少 packageManager"
        )
        package_json.write_text(json.dumps({"packageManager": "npm@10.0.0"}), encoding="utf-8")
        assert _detail_by_id(check_inventory.check_versions(root, baseline))["pnpm_version"].reason == (
            "packageManager 不是 pnpm"
        )
        package_json.write_text(json.dumps({"packageManager": "pnpm@10.0.0"}), encoding="utf-8")
        assert _detail_by_id(check_inventory.check_versions(root, baseline))["pnpm_version"].reason == "与基线不一致"
        package_json.unlink()
        assert "缺失" in _detail_by_id(check_inventory.check_versions(root, baseline))["pnpm_version"].reason

    def test_uv_lock_branches(self) -> None:
        root = cast("Path", self.tmp_path)
        _write_valid_repo(root)
        baseline = self._baseline(root)
        uv_lock = root / "backend" / "uv.lock"

        uv_lock.write_text('requires-python = ">=3.14"\n', encoding="utf-8")
        assert _detail_by_id(check_inventory.check_versions(root, baseline))["uv_lock"].reason == (
            "backend/uv.lock 缺少顶层版本字段"
        )
        uv_lock.write_text('version = 2\nrequires-python = ">=3.14"\n[[package]]\nname = "a"\n', encoding="utf-8")
        assert _detail_by_id(check_inventory.check_versions(root, baseline))["uv_lock"].reason == "锁版本与基线不一致"
        uv_lock.write_text('version = 1\nrequires-python = ">=3.14"\n', encoding="utf-8")
        assert _detail_by_id(check_inventory.check_versions(root, baseline))["uv_lock"].reason == "未解析到依赖包"
        uv_lock.write_text('version = 1\nrequires-python = "3.14"\n[[package]]\nname = "a"\n', encoding="utf-8")
        assert _detail_by_id(check_inventory.check_versions(root, baseline))["uv_lock"].reason == (
            "requires-python 格式无法识别"
        )
        uv_lock.write_text('version = 1\nrequires-python = ">=3.15"\n[[package]]\nname = "a"\n', encoding="utf-8")
        assert _detail_by_id(check_inventory.check_versions(root, baseline))["uv_lock"].reason == (
            "uv.lock 的 requires-python 与 .python-version 不一致"
        )
        uv_lock.write_text('version = 1\nrequires-python = ">=3.14"\n[[package]]\nname = "a"\n', encoding="utf-8")
        (root / "backend" / ".python-version").unlink()
        assert "无法核对一致性" in _detail_by_id(check_inventory.check_versions(root, baseline))["uv_lock"].reason
        uv_lock.unlink()
        assert "缺失" in _detail_by_id(check_inventory.check_versions(root, baseline))["uv_lock"].reason

    def test_pnpm_lock_branches(self) -> None:
        root = cast("Path", self.tmp_path)
        _write_valid_repo(root)
        baseline = self._baseline(root)
        pnpm_lock = root / "pnpm-lock.yaml"

        pnpm_lock.write_text("packages:\n  'a@1':\n", encoding="utf-8")
        assert _detail_by_id(check_inventory.check_versions(root, baseline))["pnpm_lock"].reason == (
            "pnpm-lock.yaml 缺少 lockfileVersion"
        )
        pnpm_lock.write_text("lockfileVersion: '8.0'\npackages:\n  'a@1':\n", encoding="utf-8")
        assert _detail_by_id(check_inventory.check_versions(root, baseline))["pnpm_lock"].reason == (
            "锁版本与基线不一致"
        )
        pnpm_lock.write_text("lockfileVersion: '9.0'\npackages:\n", encoding="utf-8")
        assert _detail_by_id(check_inventory.check_versions(root, baseline))["pnpm_lock"].reason == ("未解析到依赖条目")
        pnpm_lock.unlink()
        assert "缺失" in _detail_by_id(check_inventory.check_versions(root, baseline))["pnpm_lock"].reason

    def test_service_images_branches(self) -> None:
        root = cast("Path", self.tmp_path)
        _write_valid_repo(root)
        baseline = self._baseline(root)
        compose = root / "deploy" / "compose" / "services.yml"

        compose.write_text("services:\n  platform:\n    image: reg/bms-platform:latest\n", encoding="utf-8")
        details = _detail_by_id(check_inventory.check_versions(root, baseline))
        assert details["service_images"].status == "fail"
        assert "1 处不符合" in details["service_images"].value

        compose.write_text("services:\n  platform:\n    image: reg/bms-platform:1.0\n", encoding="utf-8")
        details = _detail_by_id(check_inventory.check_versions(root, baseline))
        assert details["service_images"].status == "fail"

        compose.write_text("services:\n  platform:\n    restart: always\n", encoding="utf-8")
        details = _detail_by_id(check_inventory.check_versions(root, baseline))
        assert details["service_images"].status == "fail"

        compose.unlink()
        assert "缺失" in _detail_by_id(check_inventory.check_versions(root, baseline))["service_images"].reason

    def test_version_helpers_and_baseline_unavailable(self) -> None:
        assert check_inventory._version_matches("3.14", "3.14")
        assert check_inventory._version_matches("3.14.2", "3.14")
        assert not check_inventory._version_matches("3.1", "3.14")
        assert not check_inventory._version_matches("", "3.14")
        assert not check_inventory._version_matches("3.14", "")
        assert check_inventory._image_is_pinned("reg/bms-platform:${BMS_TAG_PLATFORM:?BMS_TAG_PLATFORM required}")
        assert not check_inventory._image_is_pinned("reg/bms-platform:latest")

        bad_baseline = check_inventory.Baseline(
            values=ConcurrentStableDict(dict(check_inventory.DEFAULT_BASELINE)), reason="基线文件不存在"
        )
        result = check_inventory.check_versions(cast("Path", self.tmp_path), bad_baseline)
        assert result.status == "unavailable"
        assert result.details[0].detail_id == "baseline"
        assert "基线文件不存在" in result.reason


class TestLicensesAndSbom(UnitCase):
    """许可声明、依赖清单与可选 SBOM 扫描。"""

    def test_license_notice_branches(self) -> None:
        root = cast("Path", self.tmp_path)
        _write_valid_repo(root)
        sbom_dir = root / "sbom"
        sbom_dir.mkdir()

        details = _detail_by_id(check_inventory.check_licenses(root, sbom_dir))
        assert details["license_notice"].status == "pass"
        assert details["lockfile_dependencies"].status == "pass"
        assert details["sbom_licenses"].status == "unavailable"

        (root / "NOTICE.md").write_text("# NOTICE\n\n无声明关键字\n", encoding="utf-8")
        details = _detail_by_id(check_inventory.check_licenses(root, sbom_dir))
        assert details["license_notice"].status == "fail"
        assert "未识别到许可声明" in details["license_notice"].reason

        (root / "NOTICE.md").write_text("   \n", encoding="utf-8")
        details = _detail_by_id(check_inventory.check_licenses(root, sbom_dir))
        assert details["license_notice"].status == "fail"
        assert "为空" in details["license_notice"].reason

        (root / "LICENSE").unlink()
        details = _detail_by_id(check_inventory.check_licenses(root, sbom_dir))
        assert details["license_notice"].status == "fail"
        assert "LICENSE" in details["license_notice"].reason

    def test_lockfile_dependencies_branches(self) -> None:
        root = cast("Path", self.tmp_path)
        _write_valid_repo(root)
        sbom_dir = root / "nodir"

        (root / "backend" / "uv.lock").unlink()
        details = _detail_by_id(check_inventory.check_licenses(root, sbom_dir))
        assert details["lockfile_dependencies"].status == "fail"
        assert "backend/uv.lock 缺失" in details["lockfile_dependencies"].reason

        (root / "backend" / "uv.lock").write_text('version = 1\nrequires-python = ">=3.14"\n', encoding="utf-8")
        details = _detail_by_id(check_inventory.check_licenses(root, sbom_dir))
        assert "不可解析" in details["lockfile_dependencies"].reason

        (root / "pnpm-lock.yaml").write_text("packages:\n", encoding="utf-8")
        details = _detail_by_id(check_inventory.check_licenses(root, sbom_dir))
        assert "pnpm-lock.yaml 不可解析" in details["lockfile_dependencies"].reason

        (root / "pnpm-lock.yaml").unlink()
        details = _detail_by_id(check_inventory.check_licenses(root, sbom_dir))
        assert "pnpm-lock.yaml 缺失" in details["lockfile_dependencies"].reason

    def test_sbom_dir_missing_or_empty(self) -> None:
        root = cast("Path", self.tmp_path)
        missing = check_inventory.check_sbom(root / "missing")
        assert missing.status == "unavailable"
        assert missing.reason == "SBOM 目录不存在"

        empty_dir = root / "sbom"
        empty_dir.mkdir()
        no_files = check_inventory.check_sbom(empty_dir)
        assert no_files.status == "unavailable"
        assert "未找到 SBOM 文件" in no_files.reason

    def test_sbom_malformed_files_are_abnormal(self) -> None:
        root = cast("Path", self.tmp_path)
        sbom_dir = root / "sbom"
        sbom_dir.mkdir()
        sbom_file = sbom_dir / "sbom-platform.cyclonedx.json"

        sbom_file.write_text("{bad", encoding="utf-8")
        assert check_inventory.check_sbom(sbom_dir).status == "fail"
        sbom_file.write_text("[]", encoding="utf-8")
        assert "顶层不是对象" in check_inventory.check_sbom(sbom_dir).reason
        sbom_file.write_text(json.dumps({"components": "x"}), encoding="utf-8")
        assert "缺少 components 列表" in check_inventory.check_sbom(sbom_dir).reason
        sbom_file.write_text(json.dumps({"components": ["bad"]}), encoding="utf-8")
        assert "组件条目不是对象" in check_inventory.check_sbom(sbom_dir).reason

    def test_sbom_valid_licenses_dedupe_and_missing_license(self) -> None:
        root = cast("Path", self.tmp_path)
        sbom_dir = root / "sbom"
        sbom_dir.mkdir()
        components: ConcurrentStableList[Any] = ConcurrentStableList(
            [
                {"name": "pkg-a", "version": "1.0.0", "licenses": [{"license": {"id": "MIT"}}]},
                {"name": "pkg-b", "version": "2.0.0", "licenses": [{"license": {"name": "Apache-2.0"}}]},
                {"name": "pkg-c", "version": "3.0.0", "licenses": [{"expression": "BSD-3-Clause"}]},
                {"name": "pkg-d", "version": "4.0.0", "licenses": [{"license": {"id": "LGPL-3.0"}}]},
                {"name": "pkg-e", "version": "5.0.0", "licenses": [{"license": {}}]},
                {"name": "pkg-f", "version": "6.0.0"},
            ]
        )
        payload: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {"bomFormat": "CycloneDX", "components": components}
        )
        (sbom_dir / "sbom-platform.cyclonedx.json").write_text(
            json.dumps(normalize_collections(payload)), encoding="utf-8"
        )
        (sbom_dir / "sbom-identity.cyclonedx.json").write_text(
            json.dumps(
                {
                    "components": [
                        {"name": "pkg-a", "version": "1.0.0", "licenses": [{"license": {"id": "MIT"}}]},
                        {"name": "pkg-g", "version": "7.0.0", "licenses": [{"license": {"id": "ISC"}}]},
                    ]
                }
            ),
            encoding="utf-8",
        )

        result = check_inventory.check_sbom(sbom_dir)

        assert result.status == "pass"
        assert "SBOM 文件 2 份" in result.value
        assert "组件 7 个" in result.value
        assert "MIT 1" in result.value
        assert "无许可信息 2 个" in result.value
        assert result.reason == ""

    def test_sbom_strong_copyleft_is_abnormal(self) -> None:
        root = cast("Path", self.tmp_path)
        sbom_dir = root / "sbom"
        sbom_dir.mkdir()
        components = [
            {"name": "bad-agpl", "version": "1.0.0", "licenses": [{"license": {"id": "AGPL-3.0"}}]},
            {"name": "bad-gpl", "version": "1.0.0", "licenses": [{"license": {"id": "GPL-2.0-only"}}]},
            {"name": "bad-sspl", "version": "1.0.0", "licenses": [{"license": {"id": "SSPL-1.0"}}]},
            {"name": "bad-elv2", "version": "1.0.0", "licenses": [{"expression": "Elv2"}]},
            {"name": "ok-lgpl", "version": "1.0.0", "licenses": [{"license": {"id": "LGPL-3.0"}}]},
        ]
        (sbom_dir / "sbom-platform.cyclonedx.json").write_text(json.dumps({"components": components}), encoding="utf-8")

        result = check_inventory.check_sbom(sbom_dir)

        assert result.status == "fail"
        assert "强传染许可组件 4 个" in result.reason
        assert "bad-agpl@1.0.0" in result.reason
        assert "ok-lgpl@1.0.0" not in result.reason
        assert check_inventory._is_strong_copyleft("MIT") is False
        assert check_inventory._is_strong_copyleft("LGPL-3.0") is False
        assert check_inventory._is_strong_copyleft("GPL-3.0") is True
        assert check_inventory._is_strong_copyleft("AGPL-3.0") is True
        assert check_inventory._is_strong_copyleft("") is False
        assert check_inventory._is_strong_copyleft("Elastic License 2.0") is True

    def test_check_licenses_combines_children_status(self) -> None:
        root = cast("Path", self.tmp_path)
        _write_valid_repo(root)
        result = check_inventory.check_licenses(root, root / "nodir")
        assert result.status == "unavailable"
        assert len(result.details) == 3
        assert "sbom_licenses" in [detail.detail_id for detail in result.details]


class TestCapacityPrometheus(UnitCase):
    """容量水位：Prometheus 查询与解析。"""

    def test_query_prometheus_parses_value_and_encodes_query(self) -> None:
        captured: ConcurrentStableList[str] = ConcurrentStableList()

        def fake_http(url: str, timeout: int) -> object:
            captured.add(url)
            return {"status": "success", "data": {"result": [{"value": [1700000000, "42.5"]}]}}

        self.monkeypatch.setattr(check_inventory, "http_get_json", fake_http)
        indicator = check_inventory.CAPACITY_INDICATORS[0]

        probe = check_inventory.query_prometheus_value("http://prom.example/", indicator, 5)

        assert probe.status == "ok"
        assert probe.value == 42.5
        assert captured[0].startswith("http://prom.example/api/v1/query?query=")
        assert "bms_outbox_backlog" in captured[0]

    def test_query_prometheus_error_branches(self) -> None:
        indicator = check_inventory.CAPACITY_INDICATORS[0]

        def raise_http(url: str, timeout: int) -> object:
            raise urllib.error.HTTPError(url, 500, "err", cast("Any", None), cast("Any", None))

        self.monkeypatch.setattr(check_inventory, "http_get_json", raise_http)
        assert "HTTP 500" in check_inventory.query_prometheus_value("http://prom.example", indicator, 5).reason

        def raise_url(url: str, timeout: int) -> object:
            raise urllib.error.URLError("down")

        self.monkeypatch.setattr(check_inventory, "http_get_json", raise_url)
        assert check_inventory.query_prometheus_value("http://prom.example", indicator, 5).reason == (
            "Prometheus 不可达或超时"
        )

        def raise_value(url: str, timeout: int) -> object:
            raise ValueError("bad")

        self.monkeypatch.setattr(check_inventory, "http_get_json", raise_value)
        assert check_inventory.query_prometheus_value("http://prom.example", indicator, 5).reason == (
            "Prometheus 响应不是合法 JSON"
        )

    def test_query_prometheus_malformed_responses(self) -> None:
        indicator = check_inventory.CAPACITY_INDICATORS[0]
        responses = ConcurrentStableList[object](
            [
                "not-object",
                {"status": "error"},
                {"status": "success"},
                {"status": "success", "data": {"result": "bad"}},
                {"status": "success", "data": {"result": []}},
                {"status": "success", "data": {"result": ["bad"]}},
                {"status": "success", "data": {"result": [{"value": "bad"}]}},
                {"status": "success", "data": {"result": [{"value": ["1"]}]}},
                {"status": "success", "data": {"result": [{"value": ["1", "abc"]}]}},
                {"status": "success", "data": {"result": [{"value": ["1", "NaN"]}]}},
            ]
        )
        for response in responses:
            self.monkeypatch.setattr(check_inventory, "http_get_json", _fake_http_payload(response))
            probe = check_inventory.query_prometheus_value("http://prom.example", indicator, 5)
            assert probe.status == "unavailable"
            assert probe.reason != ""

    def test_http_get_json_real_path(self) -> None:
        class _FakeResponse:
            def __enter__(self) -> _FakeResponse:
                return self

            def __exit__(self, exc_type: object, exc: object, tb: object) -> bool:
                return False

            def read(self) -> bytes:
                return b'{"ok": true}'

        def fake_urlopen(request: Any, timeout: int) -> Any:
            assert request.full_url == "http://prom.example/api/v1/query"
            assert timeout == 3
            return _FakeResponse()

        self.monkeypatch.setattr(check_inventory.urllib.request, "urlopen", fake_urlopen)

        assert check_inventory.http_get_json("http://prom.example/api/v1/query", 3) == {"ok": True}


class TestCapacityLocalAndCombine(UnitCase):
    """容量水位：本地水位文件、组合与判定。"""

    def test_capacity_without_sources_is_unavailable(self) -> None:
        result = check_inventory.check_capacity("", None, today=date(2026, 12, 20))

        assert result.status == "unavailable"
        assert len(result.details) == 6
        assert all(detail.status == "unavailable" for detail in result.details)
        assert "未配置 Prometheus 端点与本地水位文件" in result.reason

    def test_local_capacity_file_pass_boundary_and_fail(self) -> None:
        root = cast("Path", self.tmp_path)
        capacity_file = root / "capacity.json"
        capacity_file.write_text(
            json.dumps(
                {
                    "outbox_backlog": 10000,
                    "dead_letter_age_seconds": 86400,
                    "audit_consume_lag_p95_seconds": 5,
                    "next_month_shard_ready": 1,
                    "redis_memory_pct": 70,
                    "disk_usage_pct": 70,
                    "unknown_key": 999,
                }
            ),
            encoding="utf-8",
        )

        passing = check_inventory.check_capacity("", capacity_file, today=date(2026, 12, 20))
        assert passing.status == "pass"
        assert "本地水位文件" in passing.evidence

        capacity_file.write_text(
            json.dumps({"outbox_backlog": 10001, "redis_memory_pct": 70.5, "disk_usage_pct": 71}),
            encoding="utf-8",
        )
        failing = check_inventory.check_capacity("", capacity_file, today=date(2026, 12, 20))
        details = _detail_by_id(failing)
        assert failing.status == "fail"
        assert details["outbox_backlog"].status == "fail"
        assert details["redis_memory_pct"].status == "fail"
        assert details["disk_usage_pct"].status == "fail"
        assert details["dead_letter_age_seconds"].status == "unavailable"
        assert "缺少该指标" in details["dead_letter_age_seconds"].reason

    def test_next_month_shard_only_fails_from_day_25(self) -> None:
        root = cast("Path", self.tmp_path)
        capacity_file = root / "capacity.json"
        capacity_file.write_text(json.dumps({"next_month_shard_ready": 0}), encoding="utf-8")

        before = check_inventory.check_capacity("", capacity_file, today=date(2026, 12, 24))
        before_detail = _detail_by_id(before)["next_month_shard_ready"]
        assert before_detail.status == "pass"
        assert "未到当月 25 日" in before_detail.value

        after = check_inventory.check_capacity("", capacity_file, today=date(2026, 12, 25))
        after_detail = _detail_by_id(after)["next_month_shard_ready"]
        assert after_detail.status == "fail"
        assert after_detail.reason == "低于阈值"

    def test_local_capacity_file_errors(self) -> None:
        root = cast("Path", self.tmp_path)

        missing = check_inventory.check_capacity("", root / "missing.json", today=date(2026, 12, 20))
        assert missing.status == "unavailable"
        assert "本地水位文件不存在" in missing.reason

        bad_json = root / "bad.json"
        bad_json.write_text("{bad", encoding="utf-8")
        assert "不可读取或不是合法 JSON" in check_inventory.check_capacity("", bad_json).reason

        not_object = root / "list.json"
        not_object.write_text("[1]", encoding="utf-8")
        assert "不是对象" in check_inventory.check_capacity("", not_object).reason

        bool_value = root / "bool.json"
        bool_value.write_text(json.dumps({"outbox_backlog": True}), encoding="utf-8")
        assert "指标值非法" in check_inventory.check_capacity("", bool_value).reason

        text_value = root / "text.json"
        text_value.write_text(json.dumps({"outbox_backlog": "12"}), encoding="utf-8")
        assert "指标值非法" in check_inventory.check_capacity("", text_value).reason

    def test_local_and_prometheus_complement(self) -> None:
        root = cast("Path", self.tmp_path)
        capacity_file = root / "capacity.json"
        capacity_file.write_text(json.dumps({"outbox_backlog": 10}), encoding="utf-8")
        probe_map = ConcurrentStableDict[str, Any](
            {
                "outbox_backlog": check_inventory.ProbeValue("ok", 99999),
                "dead_letter_age_seconds": check_inventory.ProbeValue("unavailable", None, "指标无数据"),
                "audit_consume_lag_p95_seconds": check_inventory.ProbeValue("ok", 1.5),
                "next_month_shard_ready": check_inventory.ProbeValue("ok", 1),
                "redis_memory_pct": check_inventory.ProbeValue("ok", 40),
                "disk_usage_pct": check_inventory.ProbeValue("ok", 60),
            }
        )
        self.monkeypatch.setattr(check_inventory, "query_prometheus_value", _fake_prom(probe_map))

        result = check_inventory.check_capacity("http://prom.example", capacity_file, today=date(2026, 12, 20))

        details = _detail_by_id(result)
        assert result.status == "unavailable"
        assert details["outbox_backlog"].status == "pass"
        assert "本地水位文件" in details["outbox_backlog"].value
        assert details["dead_letter_age_seconds"].status == "unavailable"
        assert details["dead_letter_age_seconds"].reason == "指标无数据"
        assert details["redis_memory_pct"].status == "pass"
        assert "Prometheus" in details["redis_memory_pct"].value

    def test_judge_comparators_and_formatting(self) -> None:
        indicator_gt = check_inventory.CapacityIndicator("x", "示例", "q", "%", 70, "gt")
        indicator_lt = check_inventory.CapacityIndicator("y", "就绪", "q", "就绪", 1, "lt", judge_day_from=25)
        today = date(2026, 12, 20)
        assert check_inventory._judge_capacity(indicator_gt, 70, "本地水位文件", today).status == "pass"
        assert check_inventory._judge_capacity(indicator_gt, 70.5, "本地水位文件", today).reason == "超过阈值"
        assert check_inventory._judge_capacity(indicator_lt, 0, "本地水位文件", today).status == "pass"
        assert check_inventory._judge_capacity(indicator_lt, 0, "本地水位文件", date(2026, 12, 25)).reason == "低于阈值"
        assert check_inventory._format_number(7.0) == "7"
        assert check_inventory._format_number(7.5) == "7.5"
        assert check_inventory._format_number(7.1234) == "7.123"


class TestCredentials(UnitCase):
    """密钥与凭据到期检查（复用 check_credentials 评估函数）。"""

    def test_credential_detail_states(self) -> None:
        module = _credential_module()
        today = date(2026, 12, 25)

        unreachable = check_inventory.credential_detail(
            module, "KEY", _token("unreachable", detail="不可达 http://10.20.30.40:8080"), 30, today
        )
        assert unreachable.status == "unavailable"
        assert "10.20.30.40" not in unreachable.reason

        missing = check_inventory.credential_detail(module, "KEY", _token("missing", detail="未配置"), 30, today)
        assert missing.status == "fail"
        assert missing.value == "缺失"

        invalid = check_inventory.credential_detail(
            module, "KEY", _token("invalid", detail="token=secret 失效"), 30, today
        )
        assert invalid.status == "fail"
        assert invalid.value == "失效"
        assert "secret" not in invalid.reason

        unknown = check_inventory.credential_detail(module, "KEY", _token("odd"), 30, today)
        assert unknown.status == "unavailable"
        assert unknown.reason == "凭据评估状态未知"

        expiring = check_inventory.credential_detail(module, "KEY", _token("ok", expires_at="2026-12-31"), 30, today)
        assert expiring.status == "fail"
        assert "临期" in expiring.reason
        assert "2026-12-31" in expiring.value

        not_expiring = check_inventory.credential_detail(module, "KEY", _token("ok", expires_at="2026-12-31"), 5, today)
        assert not_expiring.status == "pass"
        assert "剩余 6 天" in not_expiring.value

        expired = check_inventory.credential_detail(module, "KEY", _token("ok", expires_at="2026-12-20"), 30, today)
        assert expired.status == "fail"
        assert expired.reason == "已过期"

        no_expiry = check_inventory.credential_detail(module, "KEY", _token("ok"), 30, today)
        assert no_expiry.status == "pass"
        assert "未设置到期日" in no_expiry.value

        invalid_expiry = check_inventory.credential_detail(
            module, "KEY", _token("ok", expires_at="not-a-date"), 30, today
        )
        assert invalid_expiry.status == "pass"
        assert "未设置到期日" in invalid_expiry.value

    def test_check_credentials_env_priority_conflict_and_missing(self) -> None:
        root = cast("Path", self.tmp_path)
        env_file = root / ".env"
        env_file.write_text(
            "GITLAB_API_URL=http://file.example/api/v4\nGITLAB_API_TOKEN=file-token\n",
            encoding="utf-8",
        )
        module = _credential_module()
        captured: ConcurrentStableList[Any] = ConcurrentStableList()

        def handler(key: str, credential: Any, api_url: str) -> object:
            captured.add((key, credential.source, credential.conflict, api_url))
            if key == "GITLAB_API_TOKEN":
                return _token("ok", expires_at="2099-01-01")
            return _token("missing", detail="未配置")

        self.monkeypatch.setattr(check_inventory, "load_credential_module", lambda: module)
        self.monkeypatch.setattr(check_inventory, "evaluate_credential_token", _fake_evaluate(handler))
        environ = ConcurrentStableDict(
            {"GITLAB_API_TOKEN": "env-token-value", "GITLAB_API_URL": "http://env.example/api/v4"}
        )

        result = check_inventory.check_credentials(env_file, 30, date(2026, 12, 25), environ)

        details = _detail_by_id(result)
        assert result.status == "fail"
        assert details["credential_GITLAB_API_TOKEN"].status == "pass"
        assert "环境变量与 .env 同键不一致" in details["credential_GITLAB_API_TOKEN"].value
        assert details["credential_GITLAB_REGISTRY_TOKEN"].status == "fail"
        assert captured[0][1] == "环境变量"
        assert captured[0][2] is True
        assert captured[0][3] == "http://env.example/api/v4"
        assert "env-token-value" not in result.evidence
        assert "file-token" not in result.evidence

    def test_check_credentials_failed_conflict_reason_and_file_only_source(self) -> None:
        root = cast("Path", self.tmp_path)
        env_file = root / ".env"
        env_file.write_text(
            "GITLAB_API_TOKEN=file-token\nGITLAB_REGISTRY_TOKEN=file-registry\nGITLAB_API_URL=http://file.example\n",
            encoding="utf-8",
        )
        module = _credential_module()
        captured: ConcurrentStableList[Any] = ConcurrentStableList()

        def handler(key: str, credential: Any, api_url: str) -> object:
            captured.add(credential.source)
            return _token("invalid" if key == "GITLAB_API_TOKEN" else "ok")

        self.monkeypatch.setattr(check_inventory, "load_credential_module", lambda: module)
        self.monkeypatch.setattr(check_inventory, "evaluate_credential_token", _fake_evaluate(handler))
        environ = ConcurrentStableDict({"GITLAB_API_TOKEN": "env-token"})

        result = check_inventory.check_credentials(env_file, 30, date(2026, 12, 25), environ)

        details = _detail_by_id(result)
        assert details["credential_GITLAB_API_TOKEN"].status == "fail"
        assert "环境变量与 .env 同键不一致" in details["credential_GITLAB_API_TOKEN"].reason
        assert captured[1] == ".env"

    def test_check_credentials_module_missing_and_eval_exception(self) -> None:
        root = cast("Path", self.tmp_path)
        env_file = root / ".env"
        env_file.write_text("GITLAB_API_TOKEN=t\n", encoding="utf-8")

        module = _credential_module()
        self.monkeypatch.setattr(check_inventory, "load_credential_module", lambda: None)
        unavailable = check_inventory.check_credentials(env_file, 30, date(2026, 12, 25), ConcurrentStableDict())
        assert unavailable.status == "unavailable"
        assert len(unavailable.details) == 2
        assert "加载失败" in unavailable.reason

        def raise_eval(key: str, credential: object, api_url: str) -> object:
            raise RuntimeError("boom")

        self.monkeypatch.setattr(check_inventory, "load_credential_module", lambda: module)
        self.monkeypatch.setattr(check_inventory, "evaluate_credential_token", _fake_evaluate(raise_eval))
        unavailable_again = check_inventory.check_credentials(env_file, 30, date(2026, 12, 25), ConcurrentStableDict())
        assert unavailable_again.status == "unavailable"
        assert "凭据评估异常" in unavailable_again.reason

    def test_credential_detail_days_left_exception(self) -> None:
        _credential_module()

        class _BrokenDaysLeft:
            def days_left(self, expires_at: str, today: date | None = None) -> int | None:
                raise RuntimeError("bad")

        broken = cast("ModuleType", _BrokenDaysLeft())
        result = check_inventory.credential_detail(
            broken, "KEY", _token("ok", expires_at="2026-12-31"), 30, date(2026, 12, 25)
        )
        assert result.status == "unavailable"
        assert result.reason == "剩余天数计算异常"


class TestCombinationAndRedaction(UnitCase):
    """组合状态与脱敏。"""

    def test_combine_status_priorities(self) -> None:
        assert check_inventory.combine_status(ConcurrentStableList(["pass", "unavailable"])) == "unavailable"
        assert check_inventory.combine_status(ConcurrentStableList(["pass", "fail", "unavailable"])) == "fail"
        assert check_inventory.combine_status(ConcurrentStableList(["pass", "pass"])) == "pass"

    def test_make_result_collects_reasons_only_for_non_pass(self) -> None:
        details = ConcurrentStableList(
            [
                check_inventory._detail("a", "子项甲", "pass", "值甲"),
                check_inventory._detail("b", "子项乙", "fail", "值乙", "异常原因"),
                check_inventory._detail("c", "子项丙", "unavailable", "不可用", "不可用原因"),
            ]
        )
        result = check_inventory.make_result("sample", "示例", details)

        assert result.status == "fail"
        assert len(result.details) == 3
        assert "子项甲：值甲" in result.evidence
        assert "子项乙：异常原因" in result.reason
        assert "子项丙：不可用原因" in result.reason
        assert "子项甲" not in result.reason

    def test_redact_text_patterns_and_plain_text(self) -> None:
        text = (
            "访问 http://user:pass@git.example.test:8080/path?token=abc，"
            "主机 192.168.1.2，令牌 glpat-secret-token，password=hunter2，"
            "token: abc123，secret=xyz，api_key=kk，USERID=SYSDBA"
        )

        redacted = check_inventory.redact_text(text)

        assert "[已脱敏]" in redacted
        for leaked in (
            "http://",
            "git.example.test",
            "192.168.1.2",
            "glpat-secret-token",
            "hunter2",
            "abc123",
            "secret=xyz",
            "api_key=kk",
            "SYSDBA",
        ):
            assert leaked not in redacted
        plain = "有效，到期日 2027-12-10，剩余 350 天"
        assert check_inventory.redact_text(plain) == plain


class TestReportAndCli(UnitCase):
    """报告渲染、退出码、严格模式与 CLI 行为。"""

    def _detail(self, detail_id: str, status: str, value: str = "值", reason: str = "") -> Any:
        return check_inventory.DetailResult(detail_id, detail_id, status, value, reason)

    def _item(
        self,
        item_id: str,
        name: str,
        status: str,
        evidence: str = "证据",
        reason: str = "",
        details: ConcurrentStableList[Any] | None = None,
    ) -> Any:
        detail_list = details if details is not None else ConcurrentStableList([self._detail(item_id, status)])
        return check_inventory.CheckResult(
            item_id, name, status, evidence, reason, ConcurrentStableFrozenList([*detail_list])
        )

    def _report(
        self,
        items: ConcurrentStableList[Any],
        *,
        strict: bool = False,
        root: str = ".",
    ) -> Any:
        return check_inventory.InventoryReport(
            generated_at="2026-12-25T00:00:00+00:00",
            root=root,
            strict=strict,
            items=ConcurrentStableFrozenList([*items]),
        )

    def _four_items(self) -> ConcurrentStableList[Any]:
        return ConcurrentStableList(
            [
                self._item("versions", "版本", "pass", "版本通过"),
                self._item("licenses", "许可与依赖", "pass", "许可通过"),
                self._item("capacity", "容量水位", "pass", "容量通过"),
                self._item("credentials", "密钥与凭据", "pass", "凭据通过"),
            ]
        )

    def test_summarize_and_exit_codes(self) -> None:
        items = ConcurrentStableList(
            [
                self._item("a", "通过项", "pass"),
                self._item("b", "不可用项", "unavailable"),
                self._item("c", "异常项", "fail"),
            ]
        )
        report = self._report(items)
        summary = check_inventory.summarize(report.items)
        assert summary["passed"] == 1
        assert summary["unavailable"] == 1
        assert summary["failed"] == 1
        assert check_inventory.compute_exit_code(report) == 1

        unavailable_only = self._report(ConcurrentStableList([self._item("b", "不可用项", "unavailable")]))
        assert check_inventory.compute_exit_code(unavailable_only) == 0
        strict_report = self._report(ConcurrentStableList([self._item("b", "不可用项", "unavailable")]), strict=True)
        assert check_inventory.compute_exit_code(strict_report) == 1
        passing = self._report(ConcurrentStableList([self._item("a", "通过项", "pass")]), strict=True)
        assert check_inventory.compute_exit_code(passing) == 0

    def test_render_text_redacts_and_formats(self) -> None:
        items = ConcurrentStableList(
            [
                self._item("a", "通过项", "pass", "访问 http://192.168.1.2 与 glpat-secret"),
                self._item("f", "异常项", "fail", "失败", "token=abc"),
                self._item("u", "不可用项", "unavailable", "不可用", "未配置"),
            ]
        )
        report = self._report(items)
        text = check_inventory.render_text(report, 0)

        assert "== 容量与许可清单 ==" in text
        assert "[1/3] 通过 通过项" in text
        assert "[2/3] 异常 异常项" in text
        assert "[3/3] 不可用 不可用项" in text
        assert "192.168" not in text
        assert "glpat" not in text
        assert "token=abc" not in text
        assert "汇总：通过 1 / 异常 1 / 不可用 1；退出码 0" in text

        strict_text = check_inventory.render_text(self._report(items, strict=True), 1)
        assert "（严格模式）" in strict_text

    def test_report_payload_fields_details_and_redaction(self) -> None:
        details = ConcurrentStableList(
            [
                self._detail("d1", "pass", "secret=hunter2"),
                self._detail("d2", "fail", "值", "token=abc"),
            ]
        )
        items = ConcurrentStableList([self._item("versions", "版本", "fail", "证据 http://10.0.0.1", "原因", details)])
        report = self._report(items, root="/tmp/repo")
        payload = check_inventory.report_payload(report, 1)
        normalized = check_inventory.normalize_collections(payload)
        dumped = json.dumps(normalized, ensure_ascii=False)

        assert payload["exit_code"] == 1
        assert payload["strict"] is False
        assert payload["root"] == "/tmp/repo"
        assert payload["summary"]["failed"] == 1
        assert "hunter2" not in dumped
        assert "10.0.0.1" not in dumped
        assert "token=abc" not in dumped
        data = json.loads(dumped)
        assert list(data.keys()) == [
            "generated_at",
            "root",
            "strict",
            "summary",
            "exit_code",
            "items",
        ]
        item = data["items"][0]
        assert set(item.keys()) == {"id", "name", "status", "evidence", "reason", "details"}
        assert set(item["details"][0].keys()) == {"id", "name", "status", "value", "reason"}
        assert item["details"][0]["id"] == "d1"

    def test_main_text_json_and_options(self) -> None:
        root = cast("Path", self.tmp_path)
        captured_options: ConcurrentStableList[Any] = ConcurrentStableList()
        items = self._four_items()

        def fake_build(options: Any) -> Any:
            captured_options.add(options)
            return self._report(items, strict=options.strict, root=options.root.as_posix())

        self.monkeypatch.setattr(check_inventory, "build_report", fake_build)
        self.monkeypatch.delenv("BMS_INVENTORY_PROMETHEUS_URL", raising=False)

        exit_code = check_inventory.main(
            ConcurrentStableList(
                [
                    "--root",
                    str(root),
                    "--env-file",
                    "custom.env",
                    "--baseline-file",
                    "base.json",
                    "--prometheus-url",
                    "http://prom.example",
                    "--capacity-file",
                    "cap.json",
                    "--sbom-dir",
                    "sbom",
                    "--credential-days",
                    "7",
                ]
            )
        )
        out = self.capsys.readouterr().out
        assert exit_code == 0
        assert "[1/4] 通过 版本：版本通过" in out
        options = captured_options[0]
        assert options.root == root.resolve()
        assert options.env_file == root.resolve() / "custom.env"
        assert options.baseline_file == root.resolve() / "base.json"
        assert options.prometheus_url == "http://prom.example"
        assert options.capacity_file == root.resolve() / "cap.json"
        assert options.sbom_dir == root.resolve() / "sbom"
        assert options.credential_days == 7
        assert options.strict is False
        assert options.as_json is False

        json_code = check_inventory.main(ConcurrentStableList(["--root", str(root), "--json"]))
        payload = json.loads(self.capsys.readouterr().out)
        assert json_code == 0
        assert payload["exit_code"] == 0
        assert payload["strict"] is False
        assert payload["summary"]["passed"] == 4
        assert len(payload["items"]) == 4
        assert payload["items"][0]["id"] == "versions"

        unavailable_items = ConcurrentStableList(
            [
                self._item("versions", "版本", "unavailable", "不可用"),
                *[item for item in items if item.item_id != "versions"],
            ]
        )

        def fake_unavailable(options: Any) -> Any:
            return self._report(unavailable_items, strict=options.strict)

        self.monkeypatch.setattr(check_inventory, "build_report", fake_unavailable)
        assert check_inventory.main(ConcurrentStableList(["--root", str(root)])) == 0
        self.capsys.readouterr()
        assert check_inventory.main(ConcurrentStableList(["--root", str(root), "--strict"])) == 1
        self.capsys.readouterr()
        assert check_inventory.main(ConcurrentStableList(["--root", str(root), "--strict", "--json"])) == 1
        strict_payload = json.loads(self.capsys.readouterr().out)
        assert strict_payload["exit_code"] == 1
        assert strict_payload["strict"] is True

    def test_main_defaults_and_prometheus_env_priority(self) -> None:
        root = cast("Path", self.tmp_path)
        captured_options: ConcurrentStableList[Any] = ConcurrentStableList()

        def fake_build(options: Any) -> Any:
            captured_options.add(options)
            return self._report(self._four_items(), strict=options.strict)

        self.monkeypatch.setattr(check_inventory, "build_report", fake_build)
        self.monkeypatch.delenv("BMS_INVENTORY_PROMETHEUS_URL", raising=False)

        assert check_inventory.main(ConcurrentStableList(["--root", str(root)])) == 0
        self.capsys.readouterr()
        default_options = captured_options[0]
        assert default_options.env_file == root.resolve() / "deploy" / ".env"
        assert default_options.baseline_file is None
        assert default_options.capacity_file is None
        assert default_options.sbom_dir == root.resolve()
        assert default_options.prometheus_url == ""
        assert default_options.credential_days == 30
        assert default_options.as_json is False

        env_dir = root / "deploy"
        env_dir.mkdir(parents=True, exist_ok=True)
        (env_dir / ".env").write_text("BMS_INVENTORY_PROMETHEUS_URL=http://file.example:9090\n", encoding="utf-8")
        assert check_inventory.main(ConcurrentStableList(["--root", str(root)])) == 0
        self.capsys.readouterr()
        assert captured_options[1].prometheus_url == "http://file.example:9090"

        self.monkeypatch.setenv("BMS_INVENTORY_PROMETHEUS_URL", "http://env.example:9090")
        assert check_inventory.main(ConcurrentStableList(["--root", str(root)])) == 0
        self.capsys.readouterr()
        assert captured_options[2].prometheus_url == "http://env.example:9090"

        assert (
            check_inventory.main(
                ConcurrentStableList(["--root", str(root), "--prometheus-url", "http://arg.example:9090"])
            )
            == 0
        )
        self.capsys.readouterr()
        assert captured_options[3].prometheus_url == "http://arg.example:9090"

    def test_main_root_missing_negative_days_and_unknown_argument(self) -> None:
        root = cast("Path", self.tmp_path)
        missing = root / "missing"
        assert check_inventory.main(ConcurrentStableList(["--root", str(missing)])) == 2
        assert "根目录不存在" in self.capsys.readouterr().out

        assert check_inventory.main(ConcurrentStableList(["--root", str(root), "--credential-days", "-1"])) == 2
        assert "不能为负数" in self.capsys.readouterr().out

        with pytest.raises(SystemExit) as excinfo:
            check_inventory.main(ConcurrentStableList(["--root", str(root), "--unknown-flag"]))
        assert excinfo.value.code == 2
        self.capsys.readouterr()

    def test_build_report_wires_four_categories(self) -> None:
        root = cast("Path", self.tmp_path)
        _write_valid_repo(root)
        options = check_inventory.Options(
            root=root,
            strict=False,
            as_json=False,
            env_file=root / "deploy" / ".env",
            baseline_file=None,
            prometheus_url="",
            capacity_file=None,
            sbom_dir=root,
            credential_days=30,
        )

        report = check_inventory.build_report(options)

        assert len(report.items) == 4
        assert [item.item_id for item in report.items] == [
            "versions",
            "licenses",
            "capacity",
            "credentials",
        ]
        assert report.items[0].status == "pass"
        assert report.items[1].status == "unavailable"
        assert report.items[2].status == "unavailable"
        assert report.items[3].status == "fail"
        assert report.strict is False
        assert report.root == str(root)

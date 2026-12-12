"""数据包清单命令（16-1 第三批）：生成稳定清单、`--check` 漂移守卫。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bms_core.seed.datafile import DataFileError
from bms_core.testing.case import UnitCase
from ops import seed_package

pytestmark = pytest.mark.kiwi_id(3531)


class TestSeedPackageManifest(UnitCase):
    """清单生成与漂移判定。"""

    def test_real_manifest_matches_declarations(self) -> None:
        """仓库内清单可由当前声明与数据文件重建，且 `--check` 一致。"""
        text = seed_package.build_manifest_text()
        payload = json.loads(text)

        assert len(payload) == 17
        data_entries = [item for item in payload if item["kind"] == "data"]
        code_entries = [item for item in payload if item["kind"] == "code"]
        assert {item["name"] for item in data_entries} >= {
            "seed-archive-policies",
            "seed-tasks",
            "seed-dashboard",
            "seed-config",
        }
        assert all(len(item["data_sha256"]) == 64 for item in data_entries)
        assert all(item["data_sha256"] == "" for item in code_entries)
        assert all(item["renderable"] is (item["kind"] == "data") for item in payload)
        assert seed_package.main(["--check"]) == 0

    def test_check_detects_drift_and_regenerate_recovers(self, tmp_path: Path) -> None:
        """清单内容漂移时 `--check` 退 1；重新生成后恢复一致。"""
        target = tmp_path / "manifest.json"
        target.write_text("{}\n", encoding="utf-8")
        self.monkeypatch.setattr(seed_package, "manifest_path", lambda: target)

        assert seed_package.main(["--check"]) == 1
        assert seed_package.main([]) == 0
        assert target.read_text(encoding="utf-8") == seed_package.build_manifest_text()
        assert seed_package.main(["--check"]) == 0

    def test_check_missing_manifest_is_drift(self, tmp_path: Path) -> None:
        """清单缺失按漂移处理（退出码 1）。"""
        self.monkeypatch.setattr(seed_package, "manifest_path", lambda: tmp_path / "missing.json")

        assert seed_package.main(["--check"]) == 1

    def test_generation_failure_returns_two(self) -> None:
        """声明 / 数据文件非法时退出码 2（不是漂移）。"""

        def boom() -> str:
            raise DataFileError("坏数据文件")

        self.monkeypatch.setattr(seed_package, "build_manifest_text", boom)

        assert seed_package.main([]) == 2

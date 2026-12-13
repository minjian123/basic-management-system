"""种子 SQL 生成命令（16-4）：生成、漂移校验、方言选择、退出码与自测。

真库自测（SQLite 内存库）由 `--self-test` 承担；本文件只断言命令行为与清单结构。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bms_core.core.exceptions import CatalogError
from bms_core.seed.render import IMPLEMENTED_DIALECTS, RenderError
from bms_core.testing.case import UnitCase
from ops import render_seed_sql

pytestmark = pytest.mark.kiwi_id(3536)


class TestRenderSeedCommand(UnitCase):
    """命令行为：生成物、清单、`--check` 与退出码。"""

    root: Path

    async def setup_layer(self) -> None:
        """把生成物根重定向到用例临时目录（不碰仓库生成物）。"""
        await super().setup_layer()
        self.root = self.workdir / "initdata"
        self.monkeypatch.setattr(render_seed_sql, "initdata_root", lambda: self.root)

    def test_generate_check_and_recover_from_drift(self) -> None:
        """生成 → `--check` 一致 → 手改 / 多余文件 / 缺清单均判漂移 → 重生成恢复。"""
        assert render_seed_sql.main([]) == 0
        assert (self.root / "sql" / "render-manifest.json").is_file()
        sql_files = sorted((self.root / "sql").rglob("*.sql"))
        assert sql_files
        assert render_seed_sql.main(["--check"]) == 0

        target = sql_files[0]
        original = target.read_bytes()
        target.write_bytes(original + "\n-- 手改\n".encode())
        assert render_seed_sql.main(["--check"]) == 1
        assert render_seed_sql.main([]) == 0
        assert target.read_bytes() == original

        extra = self.root / "sql" / "postgres" / "extra.sql"
        extra.parent.mkdir(parents=True, exist_ok=True)
        extra.write_text("-- 多余\n", encoding="utf-8")
        assert render_seed_sql.main(["--check"]) == 1
        assert render_seed_sql.main([]) == 0
        assert not extra.exists()

        manifest = self.root / "sql" / "render-manifest.json"
        manifest.unlink()
        assert render_seed_sql.main(["--check"]) == 1

    def test_check_does_not_modify_working_tree(self) -> None:
        """`--check` 空跑不改任何文件（内容与修改时间均不变）。"""
        assert render_seed_sql.main([]) == 0
        target = next((self.root / "sql").rglob("*.sql"))
        before = (target.read_bytes(), target.stat().st_mtime_ns)
        assert render_seed_sql.main(["--check"]) == 0
        assert (target.read_bytes(), target.stat().st_mtime_ns) == before

    def test_only_prints_without_writing(self) -> None:
        """`--only` 只打标准输出，不落任何文件。"""
        assert render_seed_sql.main(["--only", "seed-config", "--dialect", "postgres"]) == 0
        assert not self.root.exists()
        output = self.capsys.readouterr().out
        assert 'INSERT INTO "sys_config"' in output
        assert "-- ===== seed-config / postgres =====" in output

    def test_only_code_seed_prints_reason(self) -> None:
        """`--only` 指向代码例外时说明原因且不渲染。"""
        assert render_seed_sql.main(["--only", "seed-module"]) == 0
        output = self.capsys.readouterr().out
        assert "代码例外，不渲染" in output

    def test_usage_and_exit_codes(self) -> None:
        """参数错误 64；未实现方言 3；未知方言 64；指名不存在 3；生成失败 2；前置失败 3。"""
        with pytest.raises(SystemExit) as error:
            render_seed_sql.main(["--no-such-option"])
        assert error.value.code == 64
        assert render_seed_sql.main(["--dialect", "mysql"]) == 3
        assert render_seed_sql.main(["--dialect", "oracle"]) == 64
        assert render_seed_sql.main(["--only", "missing-seed"]) == 3

        def boom(*_args: object, **_kwargs: object) -> object:
            """模拟渲染失败。"""
            raise RenderError("坏数据")

        self.monkeypatch.setattr(render_seed_sql, "build_artifacts", boom)
        assert render_seed_sql.main(["--dialect", "postgres"]) == 2
        self.monkeypatch.undo()

        def load_boom() -> object:
            """模拟声明装载失败。"""
            raise CatalogError("坏声明")

        self.monkeypatch.setattr(render_seed_sql, "load_sources", load_boom)
        assert render_seed_sql.main(["--dialect", "postgres"]) == 3

    def test_self_test_passes(self) -> None:
        """SQLite 内存库真执行自测通过。"""
        assert render_seed_sql.main(["--self-test"]) == 0

    def test_dialect_subset_and_dedupe(self) -> None:
        """只渲指定方言（可重复，去重保序）。"""
        assert render_seed_sql.main(["--dialect", "sqlite", "--dialect", "sqlite"]) == 0
        dialects = {path.relative_to(self.root / "sql").parts[0] for path in (self.root / "sql").rglob("*.sql")}
        assert dialects == {"sqlite"}
        assert render_seed_sql.main(["--check", "--dialect", "sqlite"]) == 0


class TestRealArtifacts(UnitCase):
    """仓库真实生成物与渲染清单（需先跑一次生成命令）。"""

    def test_manifest_is_independently_readable(self) -> None:
        """清单可独立读取：字段齐全、数据项有 SQL 哈希、代码例外带原因。"""
        artifacts, text = render_seed_sql.build_artifacts(IMPLEMENTED_DIALECTS)
        assert artifacts
        payload = json.loads(text)
        assert payload
        data_entries = [item for item in payload if item["renderable"]]
        code_entries = [item for item in payload if not item["renderable"]]
        assert data_entries and code_entries
        for item in data_entries:
            assert item["sql_file"].startswith("sql/")
            assert len(item["sql_sha256"]) == 64
            assert len(item["content_hash"]) == 64
            assert item["dialect"] in IMPLEMENTED_DIALECTS
        for item in code_entries:
            assert item["dialect"] == ""
            assert item["sql_file"] == ""
            assert item["code_reason"]

    def test_repository_artifacts_match_check(self) -> None:
        """仓库生成物与声明一致（`--check` 退 0）。"""
        assert render_seed_sql.main(["--check"]) == 0

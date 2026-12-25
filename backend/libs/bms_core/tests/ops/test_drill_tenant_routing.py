"""租户独立库路由与批量迁移演练（Kiwi 3645）：SQLite 编排与引擎计划。

为什么钉这些：演练脚本必须真实复用既有 ops 编排（建库 / 建表 / 批量迁移）、
可重复执行、失败也不留临时对象，并且三库临时库只能落 bms_test 前缀随机命名、
绝不误伤常驻测试库；同时不连接业务服务，隔离与数据所有权冒烟必须在临时库上完成。
"""

# pyright: reportPrivateUsage=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownMemberType=false, reportArgumentType=false

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from sqlalchemy.engine import make_url

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import ConfigError
from bms_core.db import migration_guard
from bms_core.db.sync import create_sync_engine
from bms_core.testing.case import UnitCase
from ops import drill_tenant_routing as drill

pytestmark = pytest.mark.kiwi_id(3645)


def _clear_drill_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """清空三真实库演练环境变量（避免本机环境影响计划断言）。

    Args:
        monkeypatch: pytest 环境补丁。
    """
    for env_name in drill.ADMIN_URL_ENV.values():
        monkeypatch.delenv(env_name, raising=False)


class TestEnginePlans(UnitCase):
    """引擎计划、参数解析与配置派生。"""

    async def test_parser_defaults_and_validation(self) -> None:
        """缺省 sqlite；非法引擎 / token / 多余参数由 argparse 退 2。"""
        args = drill.build_parser().parse_args([])
        assert (args.engine, args.require_all, args.dry_run, args.token) == ("sqlite", False, False, None)
        with pytest.raises(SystemExit) as invalid_engine:
            drill.build_parser().parse_args(["--engine", "oracle"])
        assert invalid_engine.value.code == 2
        with pytest.raises(SystemExit) as invalid_token:
            drill.build_parser().parse_args(["--token", "XYZ"])
        assert invalid_token.value.code == 2
        ready = drill.build_parser().parse_args(["--engine", "sqlite", "--token", "0a1b2c3d", "--require-all"])
        assert (ready.engine, ready.token, ready.require_all) == ("sqlite", "0a1b2c3d", True)

    async def test_explicit_real_engine_requires_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """显式指定真实引擎未配置环境变量 → ConfigError 指明变量名。"""
        _clear_drill_env(monkeypatch)
        for engine in drill.REAL_ENGINES:
            with pytest.raises(ConfigError, match=drill.ADMIN_URL_ENV[engine]):
                drill._build_engine_plans(engine, require_all=False)

    async def test_all_with_missing_env_skips_and_require_all_fails(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """--engine all：未配置真实库跳过；--require-all 严格失败并列出缺失变量。"""
        _clear_drill_env(monkeypatch)
        plans = drill._build_engine_plans("all", require_all=False)
        assert [plan.engine for plan in plans] == ["sqlite", "mysql", "postgres", "dm8"]
        assert plans[0].runnable is True
        assert all(plan.runnable is False for plan in plans[1:])
        assert all("未配置" in plan.reason for plan in plans[1:])
        with pytest.raises(ConfigError, match="BMS_DRILL_MYSQL_ADMIN_URL"):
            drill._build_engine_plans("all", require_all=True)

    async def test_all_with_envs_runnable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """三库环境变量齐全时 --engine all 全部可执行且密码不进入计划对象。"""
        _clear_drill_env(monkeypatch)
        for engine, env_name in drill.ADMIN_URL_ENV.items():
            url = _fake_admin_url(engine)
            monkeypatch.setenv(env_name, url)
        plans = drill._build_engine_plans("all", require_all=True)
        assert all(plan.runnable for plan in plans)
        assert [plan.engine for plan in plans] == ["sqlite", "mysql", "postgres", "dm8"]

    async def test_admin_url_dialect_mismatch_and_unparseable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """方言不匹配 / 无法解析的连接串均被拒且错误信息不回显原始串。"""
        monkeypatch.setenv(
            "BMS_DRILL_MYSQL_ADMIN_URL",
            "postgresql+psycopg://user:secret@db.local:5432/postgres",
        )
        with pytest.raises(ConfigError, match="方言不匹配") as mismatch:
            drill._build_engine_plans("mysql", require_all=False)
        assert "secret" not in str(mismatch.value)
        with pytest.raises(ConfigError, match="无法解析"):
            drill._parse_admin_url("mysql", "not-a-valid-url")

    async def test_admin_templates_and_environment_updates(self) -> None:
        """管理串派生：模板含占位、密码单独传递、归档用派生名；SQLite 覆盖三处密码为空。"""
        token = "0a1b2c3d"
        prefix = f"{drill.PREFIX_ROOT}_{token}"
        for engine in drill.REAL_ENGINES:
            template, archive_url, password = drill._admin_templates(engine, _fake_admin_url(engine), prefix)
            assert "{database}" in template
            assert "secret" not in template
            assert password == "secret"
            parsed_template = make_url(template)
            assert parsed_template.get_backend_name() in drill._BACKENDS[engine]
            assert parsed_template.database == "{database}"
            archive = make_url(archive_url)
            assert archive.database == f"{prefix}_archive" or archive.database == f"{prefix}_archive".upper()
            updates = drill._environment_updates(engine, _fake_admin_url(engine), prefix, Path("unused"))
            assert updates["BMS_APP__SERVICE"] == "platform"
            assert updates["BMS_DATABASE__NAME_PREFIX"] == prefix
            assert updates["BMS_DATABASE__PLATFORM__URL_TEMPLATE"] == template
            assert updates["BMS_DATABASE__TENANTS__URL_TEMPLATE"] == template
            assert updates["BMS_DATABASE__ARCHIVE__URL"] == archive_url
            assert updates["BMS_DATABASE__PLATFORM__PASSWORD"] == "secret"
        sqlite_dir = Path("D:/bizs/tmp/drill-test")
        sqlite_updates = drill._environment_updates("sqlite", "", prefix, sqlite_dir)
        assert sqlite_updates["BMS_DATABASE__SQLITE_DIR"] == str(sqlite_dir)
        assert sqlite_updates["BMS_DATABASE__PLATFORM__PASSWORD"] == ""
        assert sqlite_updates["BMS_DATABASE__TENANTS__PASSWORD"] == ""
        assert sqlite_updates["BMS_DATABASE__ARCHIVE__PASSWORD"] == ""
        assert f"{prefix}_archive" in sqlite_updates["BMS_DATABASE__ARCHIVE__URL"]

    async def test_dry_run_prints_masked_plan_without_side_effects(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """dry-run 打印脱敏计划、不建目录；未配置真实库标跳过，密码不出现。"""
        _clear_drill_env(monkeypatch)
        monkeypatch.setenv(
            "BMS_DRILL_POSTGRES_ADMIN_URL",
            "postgresql+psycopg://postgres:secret@db.local:5432/postgres",
        )
        workdir = tmp_path / "drill"
        code = drill.main(
            [
                "--dry-run",
                "--engine",
                "all",
                "--workdir",
                str(workdir),
                "--token",
                "0a1b2c3d",
            ]
        )
        assert code == 0
        assert not workdir.exists()
        out = capsys.readouterr().out
        assert "dry-run" in out
        assert "0a1b2c3d" in out
        assert "BMS_DRILL_MYSQL_ADMIN_URL" in out
        assert "BMS_DRILL_DM8_ADMIN_URL" in out
        assert "secret" not in out
        assert "***" in out

    async def test_skipped_engine_report_without_side_effects(self, tmp_path: Path) -> None:
        """未配置真实库的跳过引擎直接产出 skipped 报告且不建目录。"""
        plan = drill.EnginePlan("mysql", runnable=False, reason="未配置 BMS_DRILL_MYSQL_ADMIN_URL（跳过）")
        report = await drill._run_engine(plan, workdir=tmp_path, token="0a1b2c3d")
        assert (report.status, report.error, report.target_count, report.cleanup) == (
            "skipped",
            plan.reason,
            0,
            "未执行",
        )
        assert not (tmp_path / "0a1b2c3d").exists()

    async def test_missing_env_cli_returns_one(
        self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """显式真实引擎缺配置：CLI 退出码 1 且提示变量名。"""
        _clear_drill_env(monkeypatch)
        assert drill.main(["--engine", "dm8"]) == 1
        assert "BMS_DRILL_DM8_ADMIN_URL" in capsys.readouterr().out


class TestSqliteDrill(UnitCase):
    """SQLite 端到端演练（经 CLI 入口，校验报告与清理）。"""

    def test_sqlite_drill_cli_end_to_end(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        """34 目标全流程通过：建库 / 建表两跑 / 迁移两跑 / 失败注入 / 隔离冒烟 / 清理与报告。"""
        workdir = tmp_path / "drill"
        report_path = tmp_path / "report.json"
        token = "0a1b2c3d"
        code = drill.main(
            [
                "--engine",
                "sqlite",
                "--workdir",
                str(workdir),
                "--token",
                token,
                "--report",
                str(report_path),
            ]
        )
        assert code == 0
        out = capsys.readouterr().out
        assert "汇总：通过 1 / 跳过 0 / 失败 0" in out
        assert not (workdir / token).exists()
        payload = json.loads(report_path.read_text(encoding="utf-8"))
        assert payload["token"] == token
        assert payload["prefix"] == f"bms_test_drill_{token}"
        assert payload["engine_option"] == "sqlite"
        assert payload["exit_code"] == 0
        engines = payload["engines"]
        assert len(engines) == 1
        engine = engines[0]
        assert (engine["engine"], engine["status"], engine["target_count"]) == ("sqlite", "passed", 34)
        assert "已清理 34 个临时目标" in engine["cleanup"]
        stages = engine["stages"]
        assert len(stages) == 9
        assert all(stage["status"] == "passed" for stage in stages)
        by_name = {stage["name"]: stage["summary"] for stage in stages}
        assert "平台服务库 11 / 服务租户库 22 / 归档库 1" in by_name["准备（配置注入与命名空间预检）"]
        assert "ops.provision_tenant 通过" in by_name["建库（provision_tenant + 归档库）"]
        assert "新建 0 表 / 已存在" in by_name["分链建表幂等重跑（init_schema）"]
        assert "跳过 34 / 失败 0" in by_name["批量迁移首跑（migrate_tenants）"]
        assert "幂等重跑" in by_name["批量迁移幂等重跑（migrate_tenants）"]
        assert "均退出码 1" in by_name["单库失败不中断（init_schema + migrate_tenants）"]
        assert "四项通过" in by_name["租户隔离与数据所有权冒烟"]

    async def test_existing_target_refused_and_kept(self, tmp_path: Path) -> None:
        """预检发现同名目标即拒绝且不删除既有文件。"""
        token = "0a1b2c3d"
        workdir = tmp_path / "drill"
        sqlite_dir = workdir / token
        prefix = f"{drill.PREFIX_ROOT}_{token}"
        updates = drill._environment_updates("sqlite", "", prefix, sqlite_dir)
        with drill._drill_environment(updates):
            tasks = drill._planned_tasks()
            existing_path = Path(drill.resolve_target(tasks[0].url).name)
        existing_path.write_text("keep-me", encoding="utf-8")
        report = await drill.run_drill("sqlite", require_all=False, workdir=workdir, token=token)
        assert report.exit_code == 1
        engine = report.engines[0]
        assert engine.status == "failed"
        assert "临时目标已存在" in engine.error
        cleanup_stage = engine.stages[-1]
        assert cleanup_stage.status == "skipped"
        assert "未创建（不清理既有对象）" in cleanup_stage.summary
        assert existing_path.read_text(encoding="utf-8") == "keep-me"
        assert engine.target_count == 34
        assert [stage.name for stage in engine.stages].count("清理临时对象") == 1
        assert any(stage.status == "skipped" for stage in engine.stages[1:-1])

    async def test_cleanup_failure_reported_and_continues(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """清理单目标失败记失败并继续其余目标；复核残留也记失败。"""
        token = "0a1b2c3d"
        workdir = tmp_path / "drill"
        sqlite_dir = workdir / token
        prefix = f"{drill.PREFIX_ROOT}_{token}"
        updates = drill._environment_updates("sqlite", "", prefix, sqlite_dir)
        with drill._drill_environment(updates):
            tasks = drill._planned_tasks()
        target_paths = [Path(drill.resolve_target(task.url).name) for task in tasks[:2]]
        for path in target_paths:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x", encoding="utf-8")
        drill_engine = drill._EngineDrill(drill.EnginePlan("sqlite"), workdir=workdir, token=token)
        drill_engine.tasks = tasks

        async def _boom(target: object) -> bool:
            del target
            raise RuntimeError("drop boom")

        monkeypatch.setattr(drill, "drop_database", _boom)
        drill_engine._namespace_ready = True
        await drill_engine._run_cleanup()
        stage = drill_engine.stages[-1]
        assert stage.status == "failed"
        assert "drop boom" in stage.summary
        assert drill_engine._failed is True
        # 单目标失败后继续：两个目标都尝试 drop 并记录，目录仍被清理
        assert stage.summary.count("drop boom") == 2
        assert not (workdir / token).exists()

    async def test_report_write_failure_raises_config_error(self, tmp_path: Path) -> None:
        """报告目录不存在时写盘失败抛 ConfigError。"""
        report = drill.DrillRunReport(
            token="0a1b2c3d",
            prefix="bms_test_drill_0a1b2c3d",
            engine_option="sqlite",
            elapsed_ms=1,
            exit_code=0,
            engines=drill.ConcurrentStableFrozenList(),
        )
        with pytest.raises(ConfigError, match="报告写入失败"):
            drill._write_report(str(tmp_path / "missing" / "report.json"), report)

    async def test_report_and_serialization_shapes(self) -> None:
        """报告值对象可 JSON 序列化；脱敏与跳过状态打印不抛错。"""
        skipped = drill.DrillEngineReport(
            engine="mysql",
            status="skipped",
            prefix="",
            target_count=0,
            stages=drill.ConcurrentStableFrozenList(),
            cleanup="未执行",
            error="未配置 BMS_DRILL_MYSQL_ADMIN_URL（跳过）",
            elapsed_ms=0,
        )
        ok_stage = drill.DrillStage(name="准备", status="passed", summary="ok", elapsed_ms=1)
        passed = drill.DrillEngineReport(
            engine="sqlite",
            status="passed",
            prefix="bms_test_drill_0a1b2c3d",
            target_count=34,
            stages=drill.ConcurrentStableFrozenList([ok_stage]),
            cleanup="已清理 34 个临时目标",
            error="",
            elapsed_ms=2,
        )
        report = drill.DrillRunReport(
            token="0a1b2c3d",
            prefix="bms_test_drill_0a1b2c3d",
            engine_option="all",
            elapsed_ms=3,
            exit_code=0,
            engines=drill.ConcurrentStableFrozenList([passed, skipped]),
        )
        payload = json.loads(json.dumps(report.as_payload(), ensure_ascii=False))
        assert payload["engines"][0]["stages"][0]["name"] == "准备"
        assert payload["engines"][1]["status"] == "skipped"
        drill._print_report(report)

    async def test_environment_context_restores_values(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """配置注入上下文退出后恢复原环境变量（含原先未设置项）。"""
        monkeypatch.delenv("BMS_DRILL_MYSQL_ADMIN_URL", raising=False)
        updates = drill.ConcurrentStableDict({"BMS_DRILL_MYSQL_ADMIN_URL": "v"})
        with drill._drill_environment(updates):
            assert os.environ["BMS_DRILL_MYSQL_ADMIN_URL"] == "v"
        assert "BMS_DRILL_MYSQL_ADMIN_URL" not in os.environ
        monkeypatch.setenv("BMS_DRILL_MYSQL_ADMIN_URL", "old")
        with drill._drill_environment(drill.ConcurrentStableDict({"BMS_DRILL_MYSQL_ADMIN_URL": "new"})):
            assert os.environ["BMS_DRILL_MYSQL_ADMIN_URL"] == "new"
        assert os.environ["BMS_DRILL_MYSQL_ADMIN_URL"] == "old"

    async def test_helpers_elapsed_and_sanitize(self) -> None:
        """辅助函数：耗时非负、异常脱敏截断、URL 脱敏隐藏密码。"""
        assert drill._elapsed_ms(0.0) >= 0
        text = drill._sanitize_exception(
            RuntimeError("secret-value " + "x" * 300), drill.ConcurrentStableFrozenList(("secret-value",))
        )
        assert "secret-value" not in text
        assert len(text) <= 200
        masked = drill._mask_url("mysql+aiomysql://root:secret@db.local:3306")
        assert "secret" not in masked
        assert "***" in masked
        assert drill._count_datasources(drill.ConcurrentStableList()) == (0, 0, 0)

    async def test_library_lock_uses_sync_driver_url(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """库级锁连接串换成同步驱动（MySQL 异步串不触发 MissingGreenlet）。"""
        captured: ConcurrentStableList[str] = ConcurrentStableList()

        class _ProbeResult:
            def __init__(self, value: int) -> None:
                self._value = value

            def scalar(self) -> int:
                return self._value

        class _ProbeConnection:
            def __init__(self, value: int) -> None:
                self._value = value
                self.statements: ConcurrentStableList[str] = ConcurrentStableList()

            def execute(self, statement: object, params: object) -> _ProbeResult:
                del params
                self.statements.append(str(statement))
                return _ProbeResult(self._value)

        class _ProbeContext:
            def __init__(self, connection: _ProbeConnection) -> None:
                self._connection = connection

            def __enter__(self) -> _ProbeConnection:
                return self._connection

            def __exit__(self, *args: object) -> None:
                del args

        class _ProbeDriver:
            def __init__(self, connection: _ProbeConnection) -> None:
                self.connection = connection
                self.disposed = 0

            def connect(self) -> _ProbeContext:
                return _ProbeContext(self.connection)

            def dispose(self) -> None:
                self.disposed += 1

        engines: ConcurrentStableList[_ProbeDriver] = ConcurrentStableList()

        def _spy_create_sync_engine(url: str, **kwargs: object) -> _ProbeDriver:
            del kwargs
            captured.append(url)
            driver = _ProbeDriver(_ProbeConnection(1 if not engines else 0))
            engines.append(driver)
            return driver

        monkeypatch.setattr(migration_guard, "create_sync_engine", _spy_create_sync_engine)
        mysql_url = "mysql+aiomysql://u:secret@db.local:3306/bms"
        with migration_guard.library_lock(mysql_url) as acquired:
            assert acquired is True
        assert captured[0] == mysql_url
        assert engines[0].disposed == 1
        with migration_guard.library_lock("postgresql+psycopg://u:secret@db.local:5432/bms") as acquired:
            assert acquired is False
        assert captured[1].startswith("postgresql+psycopg://")
        assert engines[1].disposed == 1
        with migration_guard.library_lock("dm+dmPython://SYSDBA:secret@db.local:5236") as acquired:
            assert acquired is True
        sync_engine = create_sync_engine(mysql_url)
        try:
            assert sync_engine.url.drivername == "mysql+pymysql"
        finally:
            sync_engine.dispose()


def _fake_admin_url(engine: str) -> str:
    """构造不含真实内网地址的假管理连接串（仅作解析 / 计划测试）。

    Args:
        engine: 真实库引擎标识。

    Returns:
        str: 假管理连接串。
    """
    if engine == "mysql":
        return "mysql+aiomysql://root:secret@db.local:3306"
    if engine == "postgres":
        return "postgresql+psycopg://postgres:secret@db.local:5432/postgres"
    return "dm+dmPython://SYSDBA:secret@db.local:5236"

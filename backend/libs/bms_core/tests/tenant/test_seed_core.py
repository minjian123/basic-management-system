"""种子契约与基础种子（Kiwi 2629）：期望行、统计探针、内置任务与归档策略、系统参数脚本。

为什么这层要测：编排器的冲突预检靠 `expected_rows()`（纯函数，只读常量），统计探针的三态账
（新建 / 更新 / 跳过）直接写进编排报告——算错就是把「更新」记成「新建」，运维据此判断不出默认值
是否被改过。内置任务与归档策略的幂等 upsert 则要求「命中即校正、不覆盖启停状态」。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import Column, Integer, MetaData, String, Table

from bms_core.config.seed import PLATFORM_CONFIG_DEFAULTS
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.models.ownership import SysTableOwnership
from bms_core.models.platform.archive import ARCHIVE_TARGET_ARCHIVE_DB, SysArchivePolicy
from bms_core.models.platform.task import TASK_STATUS_ENABLED, SysTask
from bms_core.tenant.seed import config as config_module
from bms_core.tenant.seed import probe as probe_module
from bms_core.tenant.seed.archive import ARCHIVE_POLICY_SEEDS, seed_archive_policies_entry
from bms_core.tenant.seed.config import (
    _database_url,
    build_parser,
    expected_rows,
    main,
    seed_configs_entry,
)
from bms_core.tenant.seed.contract import ExpectedRow
from bms_core.tenant.seed.probe import SeedStatsProbe, _as_snapshot, _specs_for, _TableSpec, register_seed_probes
from bms_core.tenant.seed.tasks import seed_tasks_entry
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2629)


class _StubResult:
    """`execute` 返回值替身（`scalars().first()`）。"""

    def __init__(self, first: object | None) -> None:
        """初始化。

        Args:
            first: 首个命中对象。
        """
        self._first = first

    def scalars(self) -> _StubResult:
        """返回自身（链式调用）。

        Returns:
            _StubResult: 自身。
        """
        return self

    def first(self) -> object | None:
        """首个命中。

        Returns:
            object | None: 命中对象。
        """
        return self._first


class _StubSession:
    """会话替身（按预置命中返回，记录新增与刷新）。"""

    def __init__(self, hits: ConcurrentStableList[object | None] | None = None) -> None:
        """初始化。

        Args:
            hits: 逐次 `execute` 的命中结果。
        """
        self._hits = hits if hits is not None else ConcurrentStableList()
        self.index = 0
        self.added = ConcurrentStableList[object]()
        self.flushes = 0

    async def execute(self, statement: object) -> _StubResult:
        """返回下一个命中。

        Args:
            statement: 查询语句。

        Returns:
            _StubResult: 命中结果。
        """
        del statement
        hit = self._hits[self.index] if self.index < len(self._hits) else None
        self.index += 1
        return _StubResult(hit)

    def add(self, item: object) -> None:
        """记录新增。

        Args:
            item: 新增对象。
        """
        self.added.add(item)

    async def flush(self) -> None:
        """记录刷新次数。"""
        self.flushes += 1


class TestExpectedRow(UnitCase):
    """期望行契约：必填键与默认值。"""

    async def test_defaults(self) -> None:
        """未给期望值时默认为空映射（只校验存在性）。"""
        row = ExpectedRow(table="sys_config", key=ConcurrentStableFrozenDict({"config_key": "a"}))
        assert isinstance(row.values, ConcurrentStableFrozenDict)
        assert len(row.values) == 0
        assert row.table == "sys_config"


class TestSnapshotDiff(UnitCase):
    """统计探针：快照规整与三态求差。"""

    async def test_as_snapshot_accepts_only_mappings(self) -> None:
        """冻结映射与可变映射都接受，其它输入按空快照处理。"""
        frozen = ConcurrentStableFrozenDict({"t": ConcurrentStableFrozenDict({"1": ConcurrentStableFrozenList([1])})})
        assert dict(_as_snapshot(frozen)) == {"t": {"1": [1]}}
        assert _as_snapshot("not-a-snapshot") == ConcurrentStableDict()

    async def test_diff_counts_three_states(self) -> None:
        """新增计入 created、值变化计入 updated、无变化计入 skipped。"""
        before = ConcurrentStableFrozenDict(
            {
                "t": ConcurrentStableFrozenDict(
                    {
                        "a": ConcurrentStableFrozenList([1]),
                        "b": ConcurrentStableFrozenList([2]),
                    }
                )
            }
        )
        after = ConcurrentStableFrozenDict(
            {
                "t": ConcurrentStableFrozenDict(
                    {
                        "a": ConcurrentStableFrozenList([1]),
                        "b": ConcurrentStableFrozenList([9]),
                        "c": ConcurrentStableFrozenList([3]),
                    }
                )
            }
        )
        stats = SeedStatsProbe(ConcurrentStableList()).diff(before, after)
        assert (stats.created, stats.updated, stats.skipped) == (1, 1, 1)

    async def test_diff_with_invalid_inputs_is_empty(self) -> None:
        """非法快照按空处理（不会误报统计）。"""
        stats = SeedStatsProbe(ConcurrentStableList()).diff(None, None)
        assert (stats.created, stats.updated, stats.skipped) == (0, 0, 0)

    async def test_snapshot_reads_declared_tables_only(self) -> None:
        """按口径取目标表快照：未登记表跳过、键与值列都按声明取。"""
        spec = _TableSpec(
            table="sys_table_ownership",
            key_columns=ConcurrentStableFrozenList(["table_name"]),
            value_columns=ConcurrentStableFrozenList(["owner"]),
        )
        missing = _TableSpec(table="no_such_table", key_columns=ConcurrentStableFrozenList(["id"]))
        probe = SeedStatsProbe(ConcurrentStableList([spec, missing]))
        connection = _FakeConnection(
            [SimpleNamespace(_mapping=ConcurrentStableDict({"table_name": "sys_job", "owner": "platform"}))]
        )
        snapshot = probe.snapshot(connection)
        assert dict(snapshot) == {"sys_table_ownership": {"sys_job": ["platform"]}}


class _FakeConnection:
    """连接替身：`execute().all()` 返回预置行。"""

    def __init__(self, rows: ConcurrentStableList[Any]) -> None:
        """初始化。

        Args:
            rows: 预置行。
        """
        self._rows = rows

    def execute(self, statement: object) -> _FakeResult:
        """返回结果替身。

        Args:
            statement: 查询语句。

        Returns:
            _FakeResult: 结果。
        """
        del statement
        return _FakeResult(self._rows)


class _FakeResult:
    """结果替身。"""

    def __init__(self, rows: ConcurrentStableList[Any]) -> None:
        """初始化。

        Args:
            rows: 预置行。
        """
        self._rows = rows

    def all(self) -> ConcurrentStableList[Any]:
        """全部行。

        Returns:
            ConcurrentStableList[Any]: 行集。
        """
        return self._rows


class TestSpecsFor(UnitCase):
    """统计口径派生：未知表告警、键列切分、值列排除系统列与主键。"""

    async def test_unknown_table_warns_and_is_skipped(self) -> None:
        """未登记表名记一条警示并跳过（不阻断编排）。"""
        warnings = ConcurrentStableList[str]()
        record = SimpleNamespace(name="demo", tables=ConcurrentStableDict({"no_such_table": "id"}))
        specs = _specs_for(cast("Any", record), warnings)
        assert specs == ConcurrentStableList()
        assert len(warnings) == 1 and "no_such_table" in warnings[0]

    async def test_value_columns_exclude_keys_system_columns_and_pk(self) -> None:
        """值列排除自然键、系统列与主键；多列自然键按逗号切分。"""
        warnings = ConcurrentStableList[str]()
        record = SimpleNamespace(
            name="demo",
            tables=ConcurrentStableDict({"sys_table_ownership": "table_name, owner"}),
        )
        specs = _specs_for(cast("Any", record), warnings)
        assert warnings == ConcurrentStableList()
        spec = specs[0]
        assert list(spec.key_columns) == ["table_name", "owner"]
        # 主键 id、自然键两列与系统列都排除，只剩 domain / datasource / status / note
        assert list(spec.value_columns) == ["domain", "datasource", "status", "note"]


class TestRegisterProbes(UnitCase):
    """探针登记：无登记口静默跳过、按 op 名登记、无声明表不登记。"""

    async def test_skips_registry_without_hook(self) -> None:
        """参与方没有 `register_stats_probe` 时返回空警示（不报错）。"""
        assert register_seed_probes(SimpleNamespace(), []) == ConcurrentStableList()

    async def test_registers_per_record(self) -> None:
        """按 `op` 名登记探针；无声明表的记录跳过。"""
        registered = ConcurrentStableList[tuple[str, object]]()
        registry = SimpleNamespace(register_stats_probe=lambda op, probe: registered.add((op, probe)))
        with_spec = SimpleNamespace(
            name="tables", op="seed_tables", tables=ConcurrentStableDict({"sys_table_ownership": "table_name"})
        )
        without = SimpleNamespace(name="empty", op="", tables=ConcurrentStableDict())
        warnings = register_seed_probes(registry, [with_spec, without])
        assert warnings == ConcurrentStableList()
        assert [item[0] for item in registered] == ["seed_tables"]
        assert isinstance(registered[0][1], SeedStatsProbe)


class TestTasksSeed(UnitCase):
    """内置任务种子：缺失即新建、命中即校正（不动启停）。"""

    async def test_inserts_missing_and_preserves_status(self) -> None:
        """首条命中已有行（校正字段、不改状态），其后各条新建。"""
        from bms_core.tasks.builtin import BUILTIN_TASK_SPECS

        existing = SimpleNamespace(name="old", handler="old", cron="old", remark="old", status="running")
        session = _StubSession(ConcurrentStableList([existing]))
        await seed_tasks_entry(cast("Any", session), ConcurrentStableDict())
        first = BUILTIN_TASK_SPECS[0]
        assert (existing.name, existing.handler, existing.cron) == (first.name, first.handler, first.cron)
        assert existing.status == "running"
        assert len(session.added) == len(BUILTIN_TASK_SPECS) - 1
        created = cast("Any", session.added[0])
        assert isinstance(created, SysTask)
        assert (created.status, created.enabled, created.next_run_at) == (TASK_STATUS_ENABLED, True, None)
        assert session.flushes == 1


class TestArchiveSeed(UnitCase):
    """归档策略种子：三条内置策略、命中即校正。"""

    async def test_seeds_three_policies(self) -> None:
        """三张审计日志表各一条，阈值与目标对齐常量。"""
        assert [item.table_name for item in ARCHIVE_POLICY_SEEDS] == [
            "sys_operation_log",
            "sys_login_log",
            "sys_data_audit_log",
        ]
        assert all(item.threshold_days == 90 and item.retention_days == 180 for item in ARCHIVE_POLICY_SEEDS)
        assert all(item.target == ARCHIVE_TARGET_ARCHIVE_DB and item.require_chain for item in ARCHIVE_POLICY_SEEDS)

    async def test_upserts_existing_and_inserts_missing(self) -> None:
        """命中即校正阈值与备注（不动启停），其余新建为启用。"""
        existing = SimpleNamespace(threshold_days=1, remark="old", status="disabled")
        session = _StubSession(ConcurrentStableList([existing]))
        await seed_archive_policies_entry(cast("Any", session), ConcurrentStableDict())
        assert (existing.threshold_days, existing.remark) == (90, ARCHIVE_POLICY_SEEDS[0].remark)
        assert existing.status == "disabled"
        assert len(session.added) == len(ARCHIVE_POLICY_SEEDS) - 1
        created = cast("Any", session.added[0])
        assert isinstance(created, SysArchivePolicy)
        assert created.table_name == ARCHIVE_POLICY_SEEDS[1].table_name
        assert session.flushes == 1


class TestConfigSeed(UnitCase):
    """系统参数脚本：分支入口、URL 解析、期望行、命令行。"""

    async def test_entry_delegates_to_seed_configs(self) -> None:
        """XA 分支入口不建连接，直接交给 `seed_configs`。"""
        seen = ConcurrentStableList[object]()

        async def _seed(session: Any) -> int:
            """记录会话并返回行数。

            Args:
                session: 数据库会话。

            Returns:
                int: 新增行数。
            """
            seen.add(session)
            return 3

        self.monkeypatch.setattr(config_module, "seed_configs", _seed)
        marker = object()
        await seed_configs_entry(cast("Any", marker), ConcurrentStableDict())
        assert seen[0] is marker

    async def test_database_url_prefers_env(self) -> None:
        """环境变量优先于配置模板。"""
        self.monkeypatch.setattr(
            config_module, "os", SimpleNamespace(environ={"BMS_MIGRATION_URL": "postgresql://env/db"})
        )
        assert _database_url() == "postgresql://env/db"

    async def test_database_url_falls_back_to_settings(self) -> None:
        """无环境变量时取配置里的租户库模板。"""
        self.monkeypatch.setattr(config_module, "os", SimpleNamespace(environ={}))
        self.monkeypatch.setattr(
            config_module,
            "get_settings",
            lambda: SimpleNamespace(database=SimpleNamespace(tenants=SimpleNamespace(url="postgresql://cfg/db"))),
        )
        assert _database_url() == "postgresql://cfg/db"

    async def test_expected_rows_mirror_defaults(self) -> None:
        """期望行与默认参数逐一对应（只读常量，不连库）。"""
        rows = expected_rows()
        assert len(rows) == len(PLATFORM_CONFIG_DEFAULTS)
        first = rows[0]
        assert first.table == "sys_config"
        assert first.key["config_key"] == PLATFORM_CONFIG_DEFAULTS[0].config_key
        assert first.values["value"] == PLATFORM_CONFIG_DEFAULTS[0].value

    def test_parser_and_main(self, capsys: pytest.CaptureFixture[str]) -> None:
        """dry-run 只打印目标库；正常路径调用一次写入并打印新增行数。"""
        self.monkeypatch.setattr(config_module, "_database_url", lambda: "postgresql://cfg/db")
        assert build_parser().parse_args([]).dry_run is False
        assert main(["--dry-run"]) == 0
        assert "dry-run" in capsys.readouterr().out

        calls = ConcurrentStableList[int]()

        async def _run() -> int:
            """返回固定新增行数。

            Returns:
                int: 新增行数。
            """
            calls.add(1)
            return 5

        self.monkeypatch.setattr(config_module, "_run", _run)
        assert main([]) == 0
        assert "新增 5 行" in capsys.readouterr().out
        assert len(calls) == 1


@pytest.mark.own_db("系统参数写入入口：只在 workdir 下的一次性 SQLite 文件建连接（写入函数用替身）", scope="create")
class TestConfigRun(UnitCase):
    """写入入口 `_run`：建引擎、开会话、写参数、释放引擎。"""

    async def test_run_writes_and_disposes(self) -> None:
        """种子在会话内执行并回填行数。"""
        seen = ConcurrentStableList[str]()

        async def _seed(session: Any) -> int:
            """记录会话类型并返回行数。

            Args:
                session: 数据库会话。

            Returns:
                int: 新增行数。
            """
            seen.add(type(session).__name__)
            return 9

        self.monkeypatch.setattr(config_module, "seed_configs", _seed)
        self.monkeypatch.setattr(
            config_module, "_database_url", lambda: f"sqlite+aiosqlite:///{(self.workdir / 'cfg.db').as_posix()}"
        )
        assert await config_module._run() == 9
        assert seen == ConcurrentStableList(["AsyncSession"])


class TestOwnershipModelSurface(UnitCase):
    """归属登记模型与配置模型在同一元数据里（探针按真实表名查表的前提）。"""

    async def test_tables_are_registered(self) -> None:
        """探针依赖的模型模块导入后表名可查。"""
        probe_module._ensure_models()
        from bms_core.models.base import Base

        assert "sys_table_ownership" in Base.metadata.tables
        assert SysTableOwnership.__tablename__ == "sys_table_ownership"
        # 自定义元数据上的同名表不影响全局注册（对照用，确保建表与查询同源）
        local = MetaData()
        Table("sys_table_ownership", local, Column("table_name", String(64)), Column("n", Integer))
        assert local.tables["sys_table_ownership"] is not None

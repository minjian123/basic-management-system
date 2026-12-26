"""字典批量翻译应用层基准（14_04_01；手动执行、CI 不跑、不扫小游标）。

用途（任务 14_04_01 / 需求 04-1，测试仓 `scenario_字典并发.py --sub batch-translate|large-detail` 调用）：
- 在独立 SQLite 目录（`BMS_DATABASE__SQLITE_DIR`，由调用方指向工作区 `database/bms-perf-14-04-<run_id>/`）
  的既有平台表 `sys_business` 写入 2500 行超大字典数据（>2000 视为超大字典；不新增表 / 字段）；
- 构造 30 个临时数据源键（仅在内存登记，不改生产 `DATA_SOURCE_CATALOG`）映射同一表源；
- 首次确定性检查：30 字段各 `translate` 一次（每字段传去重条目 id 子集：批量模式 20 个 / 超大明细 1000 个），
  每字段回源 1 次（共 30 次 provider load 与 SELECT）；二次起 0 次（缓存命中）；
- 并发阶段：按统一阶段表（预热 50 用户 60 秒 → 50 档 120 秒 → 200 档 120 秒 → 500 档稳定 600 秒）执行
  固定间隔 1 秒的批量翻译，判定窗仅 500 档稳定窗；客户端耗时 P99 / 成功率 / 5xx=0 由场景脚本统一判定；
- 只依赖 `bms_core` 既有模块与配置唯一来源，不写明文凭据、不入库、不删除数据库目录（清理由调用方在压测后
  按 `bms-perf-14-04-` 前缀目录执行）。

用法：
    .venv/Scripts/python.exe -m benchmarks.bench_dict_translate --plan
    .venv/Scripts/python.exe -m benchmarks.bench_dict_translate --self-test
    .venv/Scripts/python.exe -m benchmarks.bench_dict_translate --mode detail --run --run-id p... \
        --users 500 --rows 1000 --fields 30 --table-size 2500 --out ../tmp/out.json
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import math
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, cast

from sqlalchemy import Table, delete, event, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.config import get_settings
from bms_core.core.id import id_generator
from bms_core.core.logging import configure_logging
from bms_core.datasource.base import BaseGenericDataSource, DataSourceItem
from bms_core.datasource.registry import DataSourceRecord, DataSourceRegistry
from bms_core.db.engine import EngineFactory
from bms_core.db.registry import EngineRegistry
from bms_core.dict.base import DictTranslateQuery
from bms_core.dict.cache import MemoryDictCacheRegion
from bms_core.dict.outlet import DataSourceOutlet, RoutedDictTranslator
from bms_core.dict.table import DictTableDataSource
from bms_core.models.base import Base
from bms_core.models.platform.permission_meta import SysBusiness

MODE_BATCH = "batch"
MODE_DETAIL = "detail"
MODE_LABELS = {MODE_BATCH: "后端批量翻译（30 字典字段）", MODE_DETAIL: "超大字典明细批量翻译（1000 行 × 30 字段）"}
DEFAULT_FIELDS = 30
DEFAULT_TABLE_SIZE = 2500
DEFAULT_ROWS = {MODE_BATCH: 20, MODE_DETAIL: 1000}
DEFAULT_USERS = 500
DEFAULT_THINK_TIME = 1.0
DEFAULT_SPAWN_RATE = 50.0
DEFAULT_WARMUP_SECONDS = 60.0
DEFAULT_STEP_SECONDS = 120.0
DEFAULT_HOLD_SECONDS = 600.0
THRESHOLDS_P99_MS = 1000.0

os.environ.setdefault("BMS_LOG__LEVEL", "WARNING")


class _LoadCounter:
    """提供者回源次数计数。"""

    def __init__(self) -> None:
        self.loads = 0


class _SelectCounter:
    """SQL SELECT 语句计数（游标事件精确计数）。"""

    def __init__(self) -> None:
        self.selects = 0

    def on_cursor(self, _conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        """统计游标执行的 SELECT 语句数。"""
        if str(statement).lstrip().upper().startswith("SELECT"):
            self.selects += 1


class _CountingTableDataSource(DictTableDataSource):
    """可计数回源的字典表源（继承既有可直用实现，不改其行为）。"""

    def __init__(self, *, counter: _LoadCounter, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._counter = counter

    async def load(self, data_source_key: str, locale: str) -> ConcurrentStableList[DataSourceItem]:
        """回源一次前计数，再调用父类真实取数。"""
        self._counter.loads += 1
        return await super().load(data_source_key, locale)


def _percentile(samples: Any, ratio: float) -> float:
    """分位值（毫秒）。"""
    if not samples:
        return 0.0
    ordered = sorted(samples)
    index = min(len(ordered) - 1, max(0, math.ceil(len(ordered) * ratio) - 1))
    return round(ordered[index], 2)


def _stage_plan(users: int, spawn_rate: float, warmup: float, step: float, hold: float) -> Any:
    """统一阶段表（与测试仓公共口径一致）。"""
    users = max(1, int(users))
    spawn = max(0.1, float(spawn_rate))
    warm_users = min(50, users)
    step2_users = min(200, users)
    warmup_end = float(warmup)
    step1_end = warmup_end + float(step)
    step2_end = step1_end + float(step)
    ramp_from = step2_users if step2_users < users else users
    ramp_seconds = max(0.0, (users - ramp_from) / spawn)
    judged_start = step2_end + ramp_seconds
    total = judged_start + float(hold)
    stages = [
        {"name": "预热", "target_users": warm_users, "start": 0.0, "end": warmup_end, "judged": False},
        {"name": f"{warm_users}档", "target_users": warm_users, "start": warmup_end, "end": step1_end, "judged": False},
        {
            "name": f"{step2_users}档",
            "target_users": step2_users,
            "start": step1_end,
            "end": step2_end,
            "judged": False,
        },
        {
            "name": f"{users}档",
            "target_users": users,
            "start": step2_end,
            "end": total,
            "judged": True,
            "judged_start": judged_start,
            "judged_end": total,
            "ramp_seconds": round(ramp_seconds, 3),
        },
    ]
    return {
        "stages": stages,
        "boundaries": [0.0, warmup_end, step1_end, step2_end, judged_start, total],
        "judged_start": judged_start,
        "judged_end": total,
        "judged_pair": (4, 5),
        "total_seconds": total,
    }


def _stage_index(elapsed: float, stages: Any) -> int:
    """按时跑秒返回阶段下标。"""
    for index, stage in enumerate(stages):
        if elapsed < float(stage["end"]):
            return index
    return len(stages) - 1


def _summarize(records: Any, error_samples: Any) -> ConcurrentStableDict[str, Any]:
    """由（毫秒, 是否成功）样本汇总客户端结果（口径与测试仓公共模块一致）。"""
    total = len(records)
    latencies = [item[0] for item in records]
    success = sum(1 for item in records if item[1])
    result: ConcurrentStableDict[str, Any] = ConcurrentStableDict(
        {
            "total": total,
            "success": success,
            "success_rate": round(success / total, 6) if total else 0.0,
            "p50_ms": _percentile(latencies, 0.5),
            "p95_ms": _percentile(latencies, 0.95),
            "p99_ms": _percentile(latencies, 0.99),
            "max_ms": round(max(latencies), 2) if latencies else 0.0,
            "five_xx": 0,
            "rate_limited": 0,
            "status_counts": {"ok": success, "failed": total - success},
            "business_code_counts": {},
            "error_samples": list(error_samples[:5]),
        }
    )
    return result


async def _seed_and_ids(
    session_factory: async_sessionmaker[AsyncSession],
    *,
    run_id: str,
    mode: str,
    table_size: int,
    rows: int,
) -> ConcurrentStableList[int]:
    """在既有 sys_business 表写入 run_id 前缀数据并返回 rows 个条目 id。"""
    prefix = f"perf_{run_id}_{mode}_"
    async with session_factory() as session:
        await session.execute(delete(SysBusiness).where(SysBusiness.code.like(f"{prefix}%")))
        for index in range(table_size):
            session.add(
                SysBusiness(
                    id=id_generator.next_id(),
                    form_key="business",
                    code=f"{prefix}{index:05d}",
                    name=f"压测字典 {mode}-{index:05d}",
                    status="enabled",
                )
            )
            if (index + 1) % 500 == 0:
                await session.commit()
        await session.commit()
        statement = (
            select(SysBusiness.id).where(SysBusiness.code.like(f"{prefix}%")).order_by(SysBusiness.code).limit(rows)
        )
        found = (await session.execute(statement)).scalars().all()
    return ConcurrentStableList(int(value) for value in found)


def _build_translator(
    outlet: DataSourceOutlet,
    cache: MemoryDictCacheRegion,
) -> RoutedDictTranslator:
    """真实字典统一出口翻译器（与取数共用同一内存缓存域）。"""
    return RoutedDictTranslator(outlet, cache=cache)


async def _first_pass_check(
    translator: RoutedDictTranslator,
    keys: Any,
    ids: ConcurrentStableList[int],
    load_counter: _LoadCounter,
    select_counter: _SelectCounter,
) -> Any:
    """顺序确定性首遍 / 二遍检查（每字段一次 translate，统计 provider 回源与 SELECT 次数）。"""
    rows_expected = len(ids)
    load_counter.loads = 0
    select_counter.selects = 0
    first_mapping_ok = True
    for key in keys:
        mapping = await translator.translate(DictTranslateQuery(data_source_key=key, ids=ids, locale="zh-CN"))
        if len(mapping) != rows_expected:
            first_mapping_ok = False
    first = {
        "fields": len(keys),
        "rows_per_field": rows_expected,
        "provider_loads": load_counter.loads,
        "select_statements": select_counter.selects,
        "mappings_ok": first_mapping_ok,
    }
    load_counter.loads = 0
    select_counter.selects = 0
    second_mapping_ok = True
    for key in keys:
        mapping = await translator.translate(DictTranslateQuery(data_source_key=key, ids=ids, locale="zh-CN"))
        if len(mapping) != rows_expected:
            second_mapping_ok = False
    second = {
        "provider_loads": load_counter.loads,
        "select_statements": select_counter.selects,
        "mappings_ok": second_mapping_ok,
    }
    return {"first": first, "second": second}


async def _run(args: argparse.Namespace) -> Any:
    """执行基准：建独立库数据 → 首遍/二遍检查 → 阶段并发 → 汇总 JSON。"""
    settings = get_settings()
    configure_logging(settings)
    if not settings.app.service:
        settings.app.service = "platform"
    factory = EngineFactory(settings)
    engine = factory.create()
    async with engine.begin() as connection:
        await connection.run_sync(
            Base.metadata.create_all,
            tables=[cast("Table", SysBusiness.__table__)],
            checkfirst=True,
        )
    select_counter = _SelectCounter()
    event.listen(engine.sync_engine, "before_cursor_execute", select_counter.on_cursor)
    session_factory: async_sessionmaker[AsyncSession] = async_sessionmaker(engine, expire_on_commit=False)
    plan = _stage_plan(args.users, args.spawn_rate, args.warmup_seconds, args.step_seconds, args.hold_seconds)
    field_keys = [f"perf_dict_{index:02d}" for index in range(args.fields)]
    counter = _LoadCounter()
    started_at = time.perf_counter()
    try:
        ids = await _seed_and_ids(
            session_factory,
            run_id=args.run_id,
            mode=args.mode,
            table_size=args.table_size,
            rows=args.rows,
        )
        table = cast("Table", SysBusiness.__table__)
        engines = EngineRegistry(factory)
        provider = _CountingTableDataSource(
            counter=counter,
            engines=engines,
            data_source="perf_bench",
            table=table,
            db_scope="platform",
        )
        records = ConcurrentStableList(
            DataSourceRecord(
                data_source_key=key,
                name=f"压测字典 {key}",
                data_source="perf_bench",
                kind="dict",
                origin="platform",
                status="enabled",
            )
            for key in field_keys
        )
        outlet = DataSourceOutlet(
            DataSourceRegistry(records),
            ConcurrentStableDict({"perf_bench": provider}),
        )
        cache = MemoryDictCacheRegion()
        translator = _build_translator(outlet, cache)
        passes = await _first_pass_check(translator, field_keys, ids, counter, select_counter)
        counter.loads = 0
        select_counter.selects = 0
        result = await _run_stages(args, plan, translator, field_keys, ids, counter, select_counter, engine)
        return {
            "mode": args.mode,
            "mode_label": MODE_LABELS[args.mode],
            "run_id": args.run_id,
            "standard": _is_standard(args),
            "environment": {
                "users": args.users,
                "spawn_rate": args.spawn_rate,
                "think_time": args.think_time,
                "warmup_seconds": args.warmup_seconds,
                "step_seconds": args.step_seconds,
                "hold_seconds": args.hold_seconds,
                "fields": args.fields,
                "rows": args.rows,
                "table_size": args.table_size,
                "table": "sys_business（既有平台表）",
                "cache_region": "memory（MemoryDictCacheRegion）",
                "sqlite_dir_env": "BMS_DATABASE__SQLITE_DIR",
                "elastic_seconds": round(time.perf_counter() - started_at, 2),
            },
            "first_pass": passes["first"],
            "second_pass": passes["second"],
            "stages": result["stages"],
            "judged_stage": f"{args.users}档稳定",
            "result": result["judged"],
            "run_complete": result["run_complete"],
            "elapsed_seconds": result["elapsed_seconds"],
            "db_query_count": {
                "collected": True,
                "source": "SQLAlchemy before_cursor_execute（SELECT 精确计数）",
                "first_pass_selects": passes["first"]["select_statements"],
                "second_pass_selects": passes["second"]["select_statements"],
                "concurrent_selects": result["concurrent_selects"],
                "concurrent_provider_loads": result["concurrent_loads"],
            },
            "notes": [
                "表源与翻译器均为真实 bms_core 实现；30 个数据源键只在内存登记，不修改生产数据源清单",
                "独立 SQLite 目录由调用方以 BMS_DATABASE__SQLITE_DIR 指定；结束删除 bms-perf-14-04- 前缀目录",
            ],
        }
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", select_counter.on_cursor)
        await factory.aclose()


async def _run_stages(
    args: argparse.Namespace,
    plan: Any,
    translator: RoutedDictTranslator,
    field_keys: Any,
    ids: ConcurrentStableList[int],
    counter: _LoadCounter,
    select_counter: _SelectCounter,
    engine: Any,
) -> Any:
    """按阶段表并发执行翻译（固定间隔、阶段样本 / 判定窗样本）。"""
    stages = plan["stages"]
    stage_records: ConcurrentStableList[ConcurrentStableList[tuple[float, bool]]] = ConcurrentStableList(
        ConcurrentStableList() for _ in stages
    )
    judged_records: ConcurrentStableList[tuple[float, bool]] = ConcurrentStableList()
    error_samples: ConcurrentStableList[str] = ConcurrentStableList()
    stop_event = asyncio.Event()
    tasks: ConcurrentStableList[asyncio.Task[None]] = ConcurrentStableList()
    run_start = time.monotonic()

    async def _worker() -> None:
        while not stop_event.is_set():
            begin = time.perf_counter()
            ok = True
            message = ""
            try:
                for key in field_keys:
                    mapping = await translator.translate(
                        DictTranslateQuery(data_source_key=key, ids=ids, locale="zh-CN")
                    )
                    if len(mapping) != len(ids):
                        ok = False
                        message = f"翻译结果条数不符：{key}"
                        break
            except Exception as exc:
                ok = False
                message = type(exc).__name__
            elapsed_ms = (time.perf_counter() - begin) * 1000.0
            now = time.monotonic() - run_start
            stage_index = _stage_index(now, stages)
            stage_records[stage_index].append((elapsed_ms, ok))
            if float(plan["judged_start"]) <= now <= float(plan["judged_end"]):
                judged_records.append((elapsed_ms, ok))
            if not ok and len(error_samples) < 5 and message not in error_samples:
                error_samples.append(message[:160])
            wait = float(args.think_time) - (time.perf_counter() - begin)
            if wait > 0:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop_event.wait(), timeout=wait)
            else:
                await asyncio.sleep(0)

    # 启动用户：预热阶段 50 用户立即起；200/500 档按 spawn_rate 渐增，最后拉起时刻对齐 judged_start。
    warm_users = int(stages[0]["target_users"])
    step2_users = int(stages[2]["target_users"])
    final_users = int(stages[3]["target_users"])
    schedule: ConcurrentStableList[tuple[float, int]] = ConcurrentStableList(
        (0.0, index) for index in range(warm_users)
    )
    for index in range(warm_users, step2_users):
        schedule.append((float(stages[2]["start"]) + (index - warm_users) / float(args.spawn_rate), index))
    for index in range(step2_users, final_users):
        schedule.append((float(stages[3]["start"]) + (index - step2_users) / float(args.spawn_rate), index))
    # 只用于调度用户创建，不参与统计（按时间自然有序：预热 0 → 200 档 → 500 档）
    for spawn_at, _user_index in schedule:
        delay = spawn_at - (time.monotonic() - run_start)
        if delay > 0:
            await asyncio.sleep(delay)
        tasks.append(asyncio.create_task(_worker()))
    remain = float(plan["total_seconds"]) - (time.monotonic() - run_start)
    if remain > 0:
        await asyncio.sleep(remain)
    stop_event.set()
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    elapsed = time.monotonic() - run_start
    run_complete = elapsed >= float(plan["total_seconds"]) - 2.0
    stage_rows: ConcurrentStableList[ConcurrentStableDict[str, Any]] = ConcurrentStableList()
    for index, stage in enumerate(stages):
        stage_rows.append(
            ConcurrentStableDict(
                {
                    "name": stage["name"],
                    "target_users": stage["target_users"],
                    "start_seconds": round(float(stage["start"]), 3),
                    "end_seconds": round(float(stage["end"]), 3),
                    "judged": bool(stage["judged"]),
                    "stats": dict(_summarize(stage_records[index], error_samples)),
                }
            )
        )
    judged = _summarize(judged_records, error_samples)
    return {
        "stages": [dict(item) for item in stage_rows],
        "judged": dict(judged),
        "run_complete": run_complete,
        "elapsed_seconds": round(elapsed, 2),
        "concurrent_selects": select_counter.selects,
        "concurrent_loads": counter.loads,
    }


def _is_standard(args: argparse.Namespace) -> bool:
    """是否标准档（500 用户 + 默认阶段参数 + 固定间隔 1 秒）。"""
    return (
        int(args.users) == DEFAULT_USERS
        and abs(float(args.spawn_rate) - DEFAULT_SPAWN_RATE) < 1e-9
        and abs(float(args.think_time) - DEFAULT_THINK_TIME) < 1e-9
        and abs(float(args.warmup_seconds) - DEFAULT_WARMUP_SECONDS) < 1e-9
        and abs(float(args.step_seconds) - DEFAULT_STEP_SECONDS) < 1e-9
        and abs(float(args.hold_seconds) - DEFAULT_HOLD_SECONDS) < 1e-9
    )


def _plan(args: argparse.Namespace) -> Any:
    """输出基准计划（不连库 / 不建目录）。"""
    plan = _stage_plan(args.users, args.spawn_rate, args.warmup_seconds, args.step_seconds, args.hold_seconds)
    return {
        "mode": args.mode,
        "mode_label": MODE_LABELS[args.mode],
        "run_id": args.run_id,
        "standard": _is_standard(args),
        "thresholds": {"p99_ms": THRESHOLDS_P99_MS},
        "environment": {
            "users": args.users,
            "spawn_rate": args.spawn_rate,
            "think_time": args.think_time,
            "warmup_seconds": args.warmup_seconds,
            "step_seconds": args.step_seconds,
            "hold_seconds": args.hold_seconds,
            "fields": args.fields,
            "rows": args.rows,
            "table_size": args.table_size,
            "cache_region": "memory（MemoryDictCacheRegion）",
            "table": "sys_business（既有平台表）",
            "sqlite_dir": os.environ.get("BMS_DATABASE__SQLITE_DIR", "（由调用方通过 BMS_DATABASE__SQLITE_DIR 指定）"),
        },
        "stages": plan["stages"],
        "judged_window": {
            "stage": f"{args.users}档稳定",
            "start_seconds": round(float(plan["judged_start"]), 3),
            "end_seconds": round(float(plan["judged_end"]), 3),
        },
        "out": args.out or "（未指定；--run 写出 JSON）",
        "first_pass_expectation": {"provider_loads": args.fields, "select_statements": args.fields},
        "second_pass_expectation": {"provider_loads": 0, "select_statements": 0},
    }


class _MemoryProvider(BaseGenericDataSource):
    """自测用内存字典源（不连库）。"""

    def __init__(self) -> None:
        self.calls = 0
        self.items = ConcurrentStableList(
            DataSourceItem(id=index, value=f"v{index}", label=f"标签{index}", code=f"c{index}") for index in range(3)
        )

    @property
    def data_source(self) -> str:
        return "self_test"

    async def load(self, data_source_key: str, locale: str) -> ConcurrentStableList[DataSourceItem]:
        """每次回源计 1 次。"""
        del data_source_key, locale
        self.calls += 1
        return ConcurrentStableList(self.items)


async def _self_test_async() -> Any:
    """内存缓存 + 翻译器确定性自测（无库）。"""
    checks: Any = []
    provider = _MemoryProvider()
    records = ConcurrentStableList((DataSourceRecord(data_source_key="k1", name="自测一", data_source="self_test"),))
    outlet = DataSourceOutlet(DataSourceRegistry(records), ConcurrentStableDict({"self_test": provider}))
    cache = MemoryDictCacheRegion()
    translator = RoutedDictTranslator(outlet, cache=cache)
    ids: ConcurrentStableList[int] = ConcurrentStableList((1, 2))
    first = await translator.translate(DictTranslateQuery(data_source_key="k1", ids=ids, locale="zh-CN"))
    second = await translator.translate(DictTranslateQuery(data_source_key="k1", ids=ids, locale="zh-CN"))
    checks.append(("翻译器首遍回源一次", provider.calls == 1))
    checks.append(("翻译器二遍缓存零回源", second == first and provider.calls == 1))
    checks.append(("翻译结果键值正确", dict(first) == {1: "标签1", 2: "标签2"}))
    return checks


def _self_test() -> int:
    """确定性自测（纯函数 + 内存缓存）并打印结果。"""
    checks: Any = []
    checks.append(("分位算法", _percentile([1.0, 2.0, 3.0, 4.0], 0.5) == 2.0 and _percentile([], 0.99) == 0.0))
    plan = _stage_plan(500, 50.0, 60.0, 120.0, 600.0)
    checks.append(
        (
            "阶段表",
            [item["name"] for item in plan["stages"]] == ["预热", "50档", "200档", "500档"]
            and plan["boundaries"] == [0.0, 60.0, 180.0, 300.0, 306.0, 906.0]
            and plan["judged_pair"] == (4, 5),
        )
    )
    summary = _summarize([(100.0, True), (200.0, True), (300.0, False)], ["err"])
    checks.append(
        (
            "结果汇总",
            summary["total"] == 3
            and summary["success"] == 2
            and summary["success_rate"] == 0.666667
            and summary["p50_ms"] == 200.0
            and summary["error_samples"] == ["err"],
        )
    )
    checks.extend(asyncio.run(_self_test_async()))
    failed = [name for name, ok in checks if not ok]
    for name, ok in checks:
        print(f"[bench-dict self-test] {'通过' if ok else '失败'} · {name}")
    print(f"[bench-dict self-test] 共 {len(checks)} 项，失败 {len(failed)} 项")
    return 0 if not failed else 1


def build_parser() -> argparse.ArgumentParser:
    """命令行解析器。"""
    parser = argparse.ArgumentParser(description="字典批量翻译应用层基准（14_04_01）")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--plan", action="store_true", help="只打印计划（不连库）")
    mode.add_argument("--run", action="store_true", help="真正执行（需独立 SQLite 目录配置）")
    mode.add_argument("--self-test", action="store_true", help="运行确定性自测（不连库）")
    parser.add_argument("--mode", choices=(MODE_BATCH, MODE_DETAIL), default=MODE_BATCH, help="批量翻译 / 超大明细")
    parser.add_argument("--run-id", default="", help="唯一命名空间前缀（缺省自动生成）")
    parser.add_argument("--users", type=int, default=DEFAULT_USERS, help="并发虚拟用户数（缺省 500）")
    parser.add_argument("--think-time", type=float, default=DEFAULT_THINK_TIME, help="固定操作间隔（秒；缺省 1）")
    parser.add_argument("--spawn-rate", type=float, default=DEFAULT_SPAWN_RATE, help="每秒启动用户数（缺省 50）")
    parser.add_argument("--warmup-seconds", type=float, default=DEFAULT_WARMUP_SECONDS, help="预热时长（秒）")
    parser.add_argument("--step-seconds", type=float, default=DEFAULT_STEP_SECONDS, help="50/200 档各时长（秒）")
    parser.add_argument("--hold-seconds", type=float, default=DEFAULT_HOLD_SECONDS, help="500 档稳定判定时长（秒）")
    parser.add_argument("--fields", type=int, default=DEFAULT_FIELDS, help="字典字段数（缺省 30）")
    parser.add_argument("--rows", type=int, default=0, help="每字段条目数（缺省 batch=20 / detail=1000）")
    parser.add_argument("--table-size", type=int, default=DEFAULT_TABLE_SIZE, help="超大字典表行数（缺省 2500）")
    parser.add_argument("--out", default="", help="结果 JSON 落盘路径（缺省不写文件，仅 stdout）")
    return parser


def _normalize_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> argparse.Namespace:
    """补齐默认值与校验参数。"""
    if args.run_id:
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", args.run_id):
            parser.error("--run-id 须匹配 ^[a-z][a-z0-9_]{0,31}$")
    else:
        args.run_id = f"p{int(time.time() * 1000):x}"
    if args.rows <= 0:
        args.rows = DEFAULT_ROWS[args.mode]
    if args.users < 1 or args.fields < 1 or args.rows < 1 or args.table_size < args.rows:
        parser.error("users / fields / rows / table-size 参数非法（table-size 须 ≥ rows）")
    if args.think_time <= 0 or args.spawn_rate <= 0 or args.hold_seconds <= 0:
        parser.error("think-time / spawn-rate / hold-seconds 须 > 0")
    return args


__all__ = ["build_parser", "main"]


def main(argv: list[str] | None = None) -> int:
    """入口：--plan / --self-test / --run。"""
    parser = build_parser()
    args = _normalize_args(parser, parser.parse_args(argv))
    if args.self_test:
        return _self_test()
    if not args.run:
        print(json.dumps(_plan(args), ensure_ascii=False, indent=2))
        return 0
    sqlite_dir = os.environ.get("BMS_DATABASE__SQLITE_DIR", "")
    if not sqlite_dir or "bms-perf-14-04-" not in sqlite_dir:
        print(
            "前置失败：--run 必须设置 BMS_DATABASE__SQLITE_DIR 且路径含 bms-perf-14-04-"
            "（独立压测库目录），禁止写开发库",
            file=sys.stderr,
        )
        return 2
    report = asyncio.run(_run(args))
    text = json.dumps(report, ensure_ascii=False, indent=2)
    print(text)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

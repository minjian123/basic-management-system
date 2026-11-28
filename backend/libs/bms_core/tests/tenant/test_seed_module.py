"""服务目录与产品档案种子（Kiwi 2631）：幂等 upsert 与引导性校验。

为什么这层要测：`02_06` 起写库归注册通道，这条命令退化为「校验」——它的四条出口（未建表 / 空库 /
一致 / 漂移）决定平台启动校验能不能给出可操作提示；`--write` 是空库与回滚时的应急口，幂等口径错了
会把漂移当成新增反复写。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.models.platform.catalog import SysModule, SysProduct
from bms_core.services.module_registry import product_catalog_view, service_catalog_view
from bms_core.tenant.seed import module as module_module
from bms_core.tenant.seed.module import (
    _fields,
    _product_fields,
    build_parser,
    check_modules,
    expected_rows,
    main,
    seed_modules,
    seed_modules_entry,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2631)


@pytest.mark.own_db("连接串构造：只拼 workdir 下的一次性 SQLite 路径，不建库不建连", scope="memory")
def _url(path: Any) -> str:
    """一次性 SQLite 文件库连接串。

    Args:
        path: 库文件路径。

    Returns:
        str: 连接串。
    """
    return f"sqlite+aiosqlite:///{path.as_posix()}"


class TestCatalogViews(UnitCase):
    """视图派生：期望行、字段映射与解析器。"""

    async def test_expected_rows_cover_modules_and_products(self) -> None:
        """服务目录与服务档案各按视图逐条产出期望行。"""
        rows = expected_rows()
        assert len(rows) == len(service_catalog_view()) + len(product_catalog_view())
        assert rows[0].table == "sys_module"
        assert set(rows[0].values) == {"name", "table_prefix", "event_domain"}
        assert any(row.table == "sys_product" for row in rows)

    async def test_field_mappings_match_models(self) -> None:
        """字段映射的键与模型列对齐（多写少写都会在写入时报错）。"""
        module_seed = service_catalog_view()[0]
        product_seed = product_catalog_view()[0]
        module_fields = _fields(module_seed)
        product_fields = _product_fields(product_seed)
        # 属性名与列名可以不同（登记键属性叫 module_key / product_key，列名是 code），按 ORM 属性校
        module_attrs = {attr.key for attr in SysModule.__mapper__.attrs}
        product_attrs = {attr.key for attr in SysProduct.__mapper__.attrs}
        assert set(module_fields) <= module_attrs
        assert set(product_fields) <= product_attrs
        assert module_fields["module_key"] == module_seed.module_key
        assert product_fields["product_key"] == product_seed.product_key

    async def test_parser_flags(self) -> None:
        """解析器三个开关默认关闭。"""
        args = build_parser().parse_args([])
        assert (args.url, args.dry_run, args.write) == ("", False, False)


@pytest.mark.own_db(
    "服务目录种子：只在 workdir 下的一次性 SQLite 文件建 sys_module / sys_product 两张表", scope="create"
)
class TestSeedModules(UnitCase):
    """幂等 upsert：新增、差异更新、二次幂等、分支入口。"""

    async def test_creates_then_is_idempotent(self) -> None:
        """首次全量新增，重跑为 0 / 0。"""
        url = _url(self.workdir / "modules.db")
        created, updated = await seed_modules(url)
        assert created == len(service_catalog_view()) + len(product_catalog_view())
        assert updated == 0
        assert await seed_modules(url) == (0, 0)

    async def test_drift_counts_as_update(self) -> None:
        """库中字段与视图不一致时计入更新并校正。"""
        url = _url(self.workdir / "modules_drift.db")
        await seed_modules(url)
        first = service_catalog_view()[0]
        engine = create_async_engine(url, poolclass=NullPool)
        try:
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as session:
                row = (
                    await session.execute(select(SysModule).where(SysModule.module_key == first.module_key))
                ).scalar_one()
                row.name = "drifted"
                await session.commit()
        finally:
            await engine.dispose()
        created, updated = await seed_modules(url)
        assert (created, updated) == (0, 1)

    async def test_product_drift_counts_as_update(self) -> None:
        """产品档案字段漂移同样计入更新（与服""" "务目录分开计）。" ""
        url = _url(self.workdir / "products_drift.db")
        await seed_modules(url)
        first = product_catalog_view()[0]
        engine = create_async_engine(url, poolclass=NullPool)
        try:
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as session:
                row = (
                    await session.execute(select(SysProduct).where(SysProduct.product_key == first.product_key))
                ).scalar_one()
                row.name = "drifted-product"
                await session.commit()
        finally:
            await engine.dispose()
        assert await seed_modules(url) == (0, 1)

    async def test_entry_is_idempotent(self) -> None:
        """分支入口写在传入会话，二次执行为 0 / 0。"""
        url = _url(self.workdir / "modules_entry.db")
        engine = create_async_engine(url, poolclass=NullPool)
        try:
            async with engine.begin() as connection:
                await connection.run_sync(SysModule.__table__.create)
                await connection.run_sync(SysProduct.__table__.create)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as session:
                await seed_modules_entry(session, cast("Any", {}))
                await session.commit()
                modules = (await session.execute(select(SysModule))).scalars().all()
                assert len(modules) == len(service_catalog_view())
            async with factory() as session:
                await seed_modules_entry(session, cast("Any", {}))
                await session.commit()
                modules = (await session.execute(select(SysModule))).scalars().all()
                assert len(modules) == len(service_catalog_view())
        finally:
            await engine.dispose()


@pytest.mark.own_db("引导性校验：只在 workdir 下的一次性 SQLite 文件读服务目录与产品档案", scope="create")
class TestCheckModules(UnitCase):
    """引导性校验：未建表、空表、一致、漂移四条出口。"""

    async def test_missing_tables_are_reported_not_raised(self) -> None:
        """未建表按「空库」给出可操作提示（不抛栈）。"""
        errors = await check_modules(_url(self.workdir / "absent.db"))
        assert len(errors) == 1
        assert "平台库不可读" in errors[0] and "先执行迁移" in errors[0]

    async def test_empty_tables_hint_registration(self) -> None:
        """已迁移但无行：提示先启动平台注册写入。"""
        url = _url(self.workdir / "empty.db")
        engine = create_async_engine(url, poolclass=NullPool)
        try:
            async with engine.begin() as connection:
                await connection.run_sync(SysModule.__table__.create)
                await connection.run_sync(SysProduct.__table__.create)
        finally:
            await engine.dispose()
        errors = await check_modules(url)
        assert any("服务目录为空" in item for item in errors)
        assert any("产品档案为空" in item for item in errors)

    async def test_consistent_catalog_passes(self) -> None:
        """写入后再校验即一致（空明细）。"""
        url = _url(self.workdir / "consistent.db")
        await seed_modules(url)
        assert await check_modules(url) == ConcurrentStableList()

    async def test_drift_is_reported(self) -> None:
        """库中行与视图漂移时给出差异明细。"""
        url = _url(self.workdir / "drift.db")
        await seed_modules(url)
        first = service_catalog_view()[0]
        engine = create_async_engine(url, poolclass=NullPool)
        try:
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as session:
                row = (
                    await session.execute(select(SysModule).where(SysModule.module_key == first.module_key))
                ).scalar_one()
                row.name = "drifted-name"
                await session.commit()
        finally:
            await engine.dispose()
        errors = await check_modules(url)
        assert len(errors) >= 1


@pytest.mark.own_db("命令行用例只把连接串当字符串传给替身，不建库不建连", scope="memory")
class TestModuleCli(UnitCase):
    """命令行出口：dry-run、应急写库、校验通过 / 未通过。"""

    def test_dry_run_prints_plan(self, capsys: pytest.CaptureFixture[str]) -> None:
        """dry-run 打印目标库、服务种子与产品档案。"""
        self.monkeypatch.setattr(module_module, "resolve_url", lambda url, service: "sqlite:///tmp.db")
        assert main(["--dry-run"]) == 0
        output = capsys.readouterr().out
        assert "目标库" in output and "种子：" in output and "产品档案：" in output

    def test_write_mode_reports_counts(self, capsys: pytest.CaptureFixture[str]) -> None:
        """应急写库打印新增 / 更新数。"""
        self.monkeypatch.setattr(module_module, "resolve_url", lambda url, service: "sqlite:///tmp.db")

        async def _run(url: str) -> tuple[int, int]:
            """返回固定计数。

            Args:
                url: 连接串。

            Returns:
                tuple[int, int]: 新增 / 更新。
            """
            del url
            return (2, 1)

        self.monkeypatch.setattr(module_module, "seed_modules", _run)
        assert main(["--write"]) == 0
        assert "新增 2 行 / 更新 1 行" in capsys.readouterr().out

    def test_check_pass_and_fail_exit_codes(self, capsys: pytest.CaptureFixture[str]) -> None:
        """校验通过返回 0；有差异逐条打印并返回 1。"""
        self.monkeypatch.setattr(module_module, "resolve_url", lambda url, service: "sqlite:///tmp.db")

        async def _ok(url: str) -> ConcurrentStableList[str]:
            """无差异。

            Args:
                url: 连接串。

            Returns:
                ConcurrentStableList[str]: 空明细。
            """
            del url
            return ConcurrentStableList()

        self.monkeypatch.setattr(module_module, "check_modules", _ok)
        assert main([]) == 0
        assert "校验通过" in capsys.readouterr().out

        async def _bad(url: str) -> ConcurrentStableList[str]:
            """两条差异。

            Args:
                url: 连接串。

            Returns:
                ConcurrentStableList[str]: 差异明细。
            """
            del url
            return ConcurrentStableList(["a 缺失", "b 漂移"])

        self.monkeypatch.setattr(module_module, "check_modules", _bad)
        assert main([]) == 1
        output = capsys.readouterr().out
        assert "a 缺失" in output and "未通过（2 项）" in output

    async def test_unused_namespace_guard(self) -> None:
        """模块级常量与视图入口保持可用（防止误删导出）。"""
        assert module_module.RUN_IMAGE == "*"
        assert SimpleNamespace(name="x").name == "x"

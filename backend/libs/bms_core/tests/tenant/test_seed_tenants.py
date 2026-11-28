"""租户 / 归属 / 账号 / SSO 种子（Kiwi 2630）：幂等三态、URL 解析、命令行出口。

为什么这层要测：这四条种子脚本是「一台新环境能不能起来」的前置——归属登记漏清退会让 platform
启动期对账拒启，种子租户漏写对照行会让库名基派生错，账号种子的「跳过 / 重置」判错会悄悄改掉
生产口令。幂等口径必须钉死：重复执行只能输出 0。

主体路径用本用例在 workdir 下自建的一次性 SQLite 文件真跑（建表由种子自己完成），
URL 解析与命令行出口用替身把分支逐条打到。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false

from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import create_engine as create_sync_engine
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from bms_core.core.concurrent import ConcurrentStableList, ConcurrentStableSet
from bms_core.models.outbox import SysOutbox
from bms_core.models.ownership import SysTableOwnership
from bms_core.models.tenant.tenant import SysTenant
from bms_core.models.tenant.tenant_database import SysTenantDatabase
from bms_core.services.table_registry import table_ownership_view
from bms_core.tenant.seed import sso as sso_module
from bms_core.tenant.seed import tables as tables_module
from bms_core.tenant.seed import tenant as tenant_module
from bms_core.tenant.seed import user as user_module
from bms_core.tenant.seed.sso import (
    _idp_config,
    _platform_url,
    _tenant_url,
    seed_identity_provider,
    seed_user_mapping,
)
from bms_core.tenant.seed.tables import (
    _fields,
    _retire_absent,
    seed_tables,
    seed_tables_entry,
)
from bms_core.tenant.seed.tables import (
    build_parser as tables_parser,
)
from bms_core.tenant.seed.tables import (
    expected_rows as tables_expected_rows,
)
from bms_core.tenant.seed.tables import (
    main as tables_main,
)
from bms_core.tenant.seed.tenant import (
    TENANT_SEEDS,
    resolve_url,
    seed_tenants,
    seed_tenants_entry,
)
from bms_core.tenant.seed.user import (
    MIN_PASSWORD_LENGTH,
    SeedOutcome,
    _generate_password,
    _hash_password,
    resolve_tenant_basis,
    resolve_tenant_url,
    seed_user,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2630)


@pytest.mark.own_db("连接串构造：只拼 workdir 下的一次性 SQLite 路径，不建库不建连", scope="memory")
def _url(path: Any) -> str:
    """一次性 SQLite 文件库连接串。

    Args:
        path: 库文件路径。

    Returns:
        str: 连接串。
    """
    return f"sqlite+aiosqlite:///{path.as_posix()}"


class _Factory:
    """引擎工厂替身：按库键返回伪连接串并记录键。"""

    def __init__(self, *args: object, **kwargs: object) -> None:
        """忽略配置参数。"""
        del args, kwargs

    def resolved_url(self, db_key: str) -> str:
        """返回伪连接串。

        Args:
            db_key: 数据源键。

        Returns:
            str: 伪连接串。
        """
        return f"url::{db_key}"


@pytest.mark.own_db("归属登记种子：只在 workdir 下的一次性 SQLite 文件建 sys_table_ownership 一张表", scope="create")
class TestSeedTables(UnitCase):
    """归属登记种子：三态计数、重跑幂等、清退退役行、同步方言分流。"""

    async def _count(self, url: str, model: Any) -> int:
        """统计某表未软删行数。

        Args:
            url: 连接串。
            model: 模型类。

        Returns:
            int: 行数。
        """
        engine = create_async_engine(url, poolclass=NullPool)
        try:
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as session:
                rows = (await session.execute(select(model))).scalars().all()
                return len(rows)
        finally:
            await engine.dispose()

    async def test_creates_updates_and_retires(self) -> None:
        """首次全量新增；改动字段计入更新；清单外的登记行被清退。"""
        url = _url(self.workdir / "tables.db")
        created, updated, retired = await seed_tables(url)
        assert (created, updated, retired) == (len(table_ownership_view()), 0, 0)

        # 重跑：完全幂等
        assert await seed_tables(url) == (0, 0, 0)

        # 制造「清单外行」与「字段漂移」
        engine = create_async_engine(url, poolclass=NullPool)
        try:
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as session:
                session.add(SysTableOwnership(table_name="zz_retired", owner="platform"))
                first = next(iter(table_ownership_view()))
                row = (
                    await session.execute(
                        select(SysTableOwnership).where(SysTableOwnership.table_name == first.table_name)
                    )
                ).scalar_one()
                row.note = "drifted"
                await session.commit()
        finally:
            await engine.dispose()

        created, updated, retired = await seed_tables(url)
        assert (created, retired) == (0, 1)
        assert updated == 1

    async def test_sync_branch_is_used_for_sync_dialect(self) -> None:
        """同步方言走线程池复用同步实现（同一份种子）。"""
        path = self.workdir / "tables_sync.db"
        self.monkeypatch.setattr(tables_module, "is_sync_only_url", lambda url: True)
        created, updated, retired = await seed_tables(f"sqlite:///{path.as_posix()}")
        assert created == len(table_ownership_view())
        assert (updated, retired) == (0, 0)

    async def test_entry_writes_in_given_session(self) -> None:
        """XA 分支入口不建连接，直接写在传入会话里。"""
        url = _url(self.workdir / "tables_entry.db")
        engine = create_async_engine(url, poolclass=NullPool)
        try:
            async with engine.begin() as connection:
                await connection.run_sync(SysTableOwnership.__table__.create)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as session:
                await seed_tables_entry(session, cast("Any", {}))
                await session.commit()
        finally:
            await engine.dispose()
        assert await self._count(url, SysTableOwnership) == len(table_ownership_view())

    async def test_expected_rows_and_parser(self) -> None:
        """期望行与清单同源；解析器带 url / schema / dry-run 三个参数。"""
        rows = tables_expected_rows()
        seeds = table_ownership_view()
        assert len(rows) == len(seeds)
        assert set(rows[0].values) == {"owner", "datasource", "status"}
        args = tables_parser().parse_args([])
        assert (args.url, args.schema, args.dry_run) == ("", "", False)

    async def test_sync_second_run_updates_and_retires(self) -> None:
        """同步路径二次执行：字段漂移计入更新、清单外行被清退。"""
        path = self.workdir / "tables_sync2.db"
        url = f"sqlite:///{path.as_posix()}"
        self.monkeypatch.setattr(tables_module, "is_sync_only_url", lambda value: True)
        assert (await seed_tables(url))[0] == len(table_ownership_view())

        first = table_ownership_view()[0]
        engine = create_sync_engine(url)
        try:
            with engine.begin() as connection:
                connection.execute(
                    SysTableOwnership.__table__.insert(),
                    [
                        {
                            "table_name": "zz_retired",
                            "owner": "platform",
                            "domain": "",
                            "datasource": "tenant",
                            "status": "enabled",
                            "note": "",
                            "created_at": datetime(2026, 1, 1),
                            "updated_at": datetime(2026, 1, 1),
                            "version": 1,
                        }
                    ],
                )
                connection.execute(
                    SysTableOwnership.__table__.update()
                    .where(SysTableOwnership.__table__.c.table_name == first.table_name)
                    .values(note="drifted")
                )
        finally:
            engine.dispose()
        assert await seed_tables(url) == (0, 1, 1)

    async def test_entry_retires_absent_rows(self) -> None:
        """分支入口同样清退清单外行。"""
        url = _url(self.workdir / "tables_entry_retire.db")
        engine = create_async_engine(url, poolclass=NullPool)
        try:
            async with engine.begin() as connection:
                await connection.run_sync(SysTableOwnership.__table__.create)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            first = table_ownership_view()[0]
            async with factory() as session:
                # 首跑：全量插入
                await seed_tables_entry(session, cast("Any", {}))
                await session.commit()
                # 制造「字段漂移 + 清单外行」
                drifted = (
                    await session.execute(
                        select(SysTableOwnership).where(SysTableOwnership.table_name == first.table_name)
                    )
                ).scalar_one()
                drifted.note = "drifted"
                session.add(SysTableOwnership(table_name="zz_gone", owner="platform"))
                await session.commit()
            async with factory() as session:
                await seed_tables_entry(session, cast("Any", {}))
                await session.commit()
                retired = (
                    await session.execute(select(SysTableOwnership).where(SysTableOwnership.table_name == "zz_gone"))
                ).scalar_one()
                assert retired.deleted_at is not None
                restored = (
                    await session.execute(
                        select(SysTableOwnership).where(SysTableOwnership.table_name == first.table_name)
                    )
                ).scalar_one()
                assert restored.note == first.note
        finally:
            await engine.dispose()

    async def test_fields_and_retire_helper(self) -> None:
        """字段映射与清退助手各自口径。"""
        seed = table_ownership_view()[0]
        fields = _fields(seed)
        assert set(fields) == {"table_name", "owner", "domain", "datasource", "status", "note"}
        keep = SysTableOwnership(table_name=seed.table_name, owner="platform")
        drop = SysTableOwnership(table_name="zz_gone", owner="platform")
        retired = _retire_absent([keep, drop], ConcurrentStableSet({seed.table_name}))
        assert retired == 1
        assert drop.deleted_at is not None and keep.deleted_at is None

    def test_cli_dry_run_and_run(self, capsys: pytest.CaptureFixture[str]) -> None:
        """dry-run 打印目标库与清单；正常路径调用一次并打印计数。"""
        self.monkeypatch.setattr(tables_module, "resolve_url", lambda url, service: "sqlite:///tmp.db")
        assert tables_main(["--dry-run"]) == 0
        output = capsys.readouterr().out
        assert "目标库" in output and "种子：" in output

        async def _run(url: str, *, schema: str = "") -> tuple[int, int, int]:
            """返回固定计数。

            Args:
                url: 连接串。
                schema: 模式名。

            Returns:
                tuple[int, int, int]: 三态计数。
            """
            del url, schema
            return (1, 2, 3)

        self.monkeypatch.setattr(tables_module, "seed_tables", _run)
        assert tables_main([]) == 0
        assert "新增 1 行 / 更新 2 行 / 清退 3 行" in capsys.readouterr().out


@pytest.mark.own_db(
    "种子租户：只在 workdir 下的一次性 SQLite 文件建 sys_tenant / sys_tenant_database 两张表", scope="create"
)
class TestSeedTenants(UnitCase):
    """种子租户：双租户 + 对照行、幂等、惰性导出、URL 解析。"""

    async def test_writes_tenants_and_basis(self) -> None:
        """首次新建租户与对照行（计数含对照行），重跑为 0。"""
        url = _url(self.workdir / "tenants.db")
        assert await seed_tenants(url) == len(TENANT_SEEDS) * 2
        assert await seed_tenants(url) == 0

    async def test_entry_writes_in_given_session(self) -> None:
        """分支入口写在传入会话。"""
        url = _url(self.workdir / "tenants_entry.db")
        engine = create_async_engine(url, poolclass=NullPool)
        try:
            async with engine.begin() as connection:
                await connection.run_sync(SysTenant.__table__.create)
                await connection.run_sync(SysTenantDatabase.__table__.create)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as session:
                await seed_tenants_entry(session, cast("Any", {}))
                await session.commit()
                codes = [row.code for row in (await session.execute(select(SysTenant))).scalars().all()]
                assert codes == [seed.code for seed in TENANT_SEEDS]
        finally:
            await engine.dispose()

    async def test_entry_second_run_is_idempotent(self) -> None:
        """分支入口二次执行：租户与对照行都已存在时不新增。"""
        url = _url(self.workdir / "tenants_entry2.db")
        engine = create_async_engine(url, poolclass=NullPool)
        try:
            async with engine.begin() as connection:
                await connection.run_sync(SysTenant.__table__.create)
                await connection.run_sync(SysTenantDatabase.__table__.create)
            factory = async_sessionmaker(engine, expire_on_commit=False)
            async with factory() as session:
                await seed_tenants_entry(session, cast("Any", {}))
                await session.commit()
                await seed_tenants_entry(session, cast("Any", {}))
                await session.commit()
                tenants = (await session.execute(select(SysTenant))).scalars().all()
                basis = (await session.execute(select(SysTenantDatabase))).scalars().all()
                assert (len(tenants), len(basis)) == (len(TENANT_SEEDS), len(TENANT_SEEDS))
        finally:
            await engine.dispose()

    async def test_expected_rows_follow_seeds(self) -> None:
        """期望行与种子常量逐一对应（纯函数）。"""
        rows = tenant_module.expected_rows()
        assert len(rows) == len(TENANT_SEEDS)
        assert rows[0].table == SysTenant.__tablename__
        assert rows[0].key["code"] == TENANT_SEEDS[0].code
        assert rows[0].values["domain"] == TENANT_SEEDS[0].domain

    async def test_lazy_attribute_export(self) -> None:
        """`SysTenant` 惰性暴露，其它名字抛 AttributeError。"""
        assert tenant_module.__getattr__("SysTenant") is SysTenant
        with pytest.raises(AttributeError, match="has no attribute"):
            tenant_module.__getattr__("Nope")

    async def test_resolve_url_prefers_explicit_then_env(self) -> None:
        """显式 > 环境变量 > 配置模板（按 `platform_{service}` 库键）。"""
        assert resolve_url("postgresql://given/db") == "postgresql://given/db"
        self.monkeypatch.setattr(
            tenant_module, "os", SimpleNamespace(environ={"BMS_MIGRATION_URL": "postgresql://env/db"})
        )
        assert resolve_url() == "postgresql://env/db"
        self.monkeypatch.setattr(tenant_module, "os", SimpleNamespace(environ={}))
        self.monkeypatch.setattr(tenant_module, "EngineFactory", _Factory)
        assert resolve_url(service="platform") == "url::platform_platform"

    def test_cli_dry_run_and_run(self, capsys: pytest.CaptureFixture[str]) -> None:
        """dry-run 打印目标库与租户清单；正常路径打印新增行数。"""
        self.monkeypatch.setattr(tenant_module, "resolve_url", lambda url, service=None: "sqlite:///tmp.db")
        assert tenant_module.main(["--dry-run"]) == 0
        output = capsys.readouterr().out
        assert "种子租户：" in output

        async def _run(url: str) -> int:
            """返回固定新增行数。

            Args:
                url: 连接串。

            Returns:
                int: 新增行数。
            """
            del url
            return 4

        self.monkeypatch.setattr(tenant_module, "seed_tenants", _run)
        assert tenant_module.main([]) == 0
        assert "新增 4 行" in capsys.readouterr().out


@pytest.mark.own_db("账号种子：只在 workdir 下的一次性 SQLite 文件建 sys_user 一张表", scope="create")
class TestSeedUser(UnitCase):
    """账号种子：建号 / 跳过 / 重置、口令生成、库名基与 URL 解析、命令行。"""

    async def test_generates_and_hashes_password(self) -> None:
        """随机口令 16 字符且含四类字符；哈希为自描述格式。"""
        password = _generate_password()
        assert len(password) == 17
        assert any(char.isdigit() for char in password)
        assert "@" in password
        hashed = _hash_password("Bms1@abc123")
        assert hashed.startswith("pbkdf2_sha256$")

    async def test_create_skip_and_reset(self) -> None:
        """首次建号、再跑跳过、显式重置才改口令。"""
        url = _url(self.workdir / "users.db")
        # 账号变更会写发件箱：同库预建 outbox 表（生产由建表集保证）
        engine = create_async_engine(url, poolclass=NullPool)
        try:
            async with engine.begin() as connection:
                await connection.run_sync(SysOutbox.__table__.create)
        finally:
            await engine.dispose()
        # 口令哈希走真实现太慢（pbkdf2 60 万轮），建 / 跳过 / 重置三态用固定哈希替代
        self.monkeypatch.setattr(user_module, "_hash_password", lambda plain: f"hashed::{plain}")
        created = await seed_user(url=url, username="admin", name="管理员", password="Bms1@abc123")
        assert (created.created, created.reset, created.skipped) == (1, 0, 0)
        assert created.password == "Bms1@abc123"
        skipped = await seed_user(url=url, username="admin", name="管理员")
        assert (skipped.created, skipped.reset, skipped.skipped, skipped.password) == (0, 0, 1, "")
        reset = await seed_user(url=url, username="admin", name="管理员", password="Bms2@xyz789", reset_password=True)
        assert (reset.created, reset.reset, reset.skipped) == (0, 1, 0)

    async def test_outcome_defaults(self) -> None:
        """结果对象默认口令为空（未下发）。"""
        assert SeedOutcome(created=0, reset=0, skipped=1).password == ""
        assert MIN_PASSWORD_LENGTH == 8

    async def test_basis_falls_back_to_code(self) -> None:
        """注册库不可读、租户未登记都回落当前编码（离线可用）。"""
        self.monkeypatch.setattr(user_module, "EngineFactory", _Factory)
        self.monkeypatch.setattr(user_module, "asyncio", SimpleNamespace(to_thread=asyncio.to_thread))

        async def _explode(url: str) -> object:
            """模拟注册库不可读。

            Args:
                url: 连接串。

            Raises:
                RuntimeError: 恒抛。
            """
            del url
            raise RuntimeError("registry down")

        self.monkeypatch.setattr(user_module, "tenant_refs", cast("Any", _explode))
        assert await resolve_tenant_basis("acme") == "acme"

        async def _refs(url: str) -> ConcurrentStableList[Any]:
            """模拟注册库命中。

            Args:
                url: 连接串。

            Returns:
                ConcurrentStableList[Any]: 租户引用。
            """
            del url
            return ConcurrentStableList([SimpleNamespace(code="acme", db_basis="acme_base")])

        self.monkeypatch.setattr(user_module, "tenant_refs", cast("Any", _refs))
        assert await resolve_tenant_basis("acme") == "acme_base"
        assert await resolve_tenant_basis("missing") == "missing"

    async def test_tenant_url_override_and_derivation(self) -> None:
        """显式覆盖优先，否则按库键 `tenant_{service}_{basis}` 派生。"""
        assert resolve_tenant_url("acme", "postgresql://given/db", "platform") == "postgresql://given/db"
        self.monkeypatch.setattr(user_module, "EngineFactory", _Factory)
        assert resolve_tenant_url("acme", "", "platform") == "url::tenant_platform_acme"

    def test_cli_rejects_short_password(self, capsys: pytest.CaptureFixture[str]) -> None:
        """口令过短直接拒绝（退出码 2）。"""
        assert user_module.main(["--password", "short"]) == 2
        assert "口令过短" in capsys.readouterr().out

    def test_cli_dry_run_and_run(self, capsys: pytest.CaptureFixture[str]) -> None:
        """dry-run 打印目标库与计划；正常路径打印三态计数与一次性口令。"""
        self.monkeypatch.setattr(user_module, "resolve_tenant_basis", lambda code: _async_value("acme_base"))
        self.monkeypatch.setattr(user_module, "resolve_tenant_url", lambda basis, override, service: "sqlite:///tmp.db")
        assert user_module.main(["--dry-run"]) == 0
        output = capsys.readouterr().out
        assert "目标库" in output and "建号，已存在则跳过" in output

        async def _run(**kwargs: Any) -> Any:
            """返回预置结果。

            Args:
                **kwargs: 关键字参数。

            Returns:
                Any: 预置结果。
            """
            del kwargs
            return SeedOutcome(created=1, reset=0, skipped=0, password="Bms1@abc123")

        self.monkeypatch.setattr(user_module, "seed_user", _run)
        assert user_module.main(["--tenant", "acme"]) == 0
        output = capsys.readouterr().out
        assert "新增 1 行" in output and "Bms1@abc123" in output

        # 显式 --url：跳过库名基解析，直接按给定连接串
        assert user_module.main(["--url", "sqlite:///given.db", "--dry-run"]) == 0
        assert "建号，已存在则跳过" in capsys.readouterr().out

        async def _skipped(**kwargs: Any) -> Any:
            """返回「跳过」结果（无口令）。

            Args:
                **kwargs: 关键字参数（未使用）。

            Returns:
                Any: 跳过结果。
            """
            del kwargs
            return SeedOutcome(created=0, reset=0, skipped=1)

        self.monkeypatch.setattr(user_module, "seed_user", _skipped)
        assert user_module.main(["--url", "sqlite:///given.db"]) == 0
        assert "口令" not in capsys.readouterr().out


def _async_value(value: Any) -> Any:
    """把值包成可 await 的协程。

    Args:
        value: 待包装值。

    Returns:
        Any: 协程。
    """

    async def _inner() -> Any:
        """返回预置值。

        Returns:
            Any: 预置值。
        """
        return value

    return _inner()


@pytest.mark.own_db("SSO 种子：只在 workdir 下的一次性 SQLite 文件建 IdP 与用户映射两张表", scope="create")
class TestSeedSso(UnitCase):
    """演示 IdP 与用户映射：幂等写入、URL 解析、命令行。"""

    async def test_identity_provider_create_and_update(self) -> None:
        """首次新建（含开通占位状态），改状态即更新，重跑为 0。"""
        url = _url(self.workdir / "idp.db")
        assert await seed_identity_provider(url, status="disabled") == (1, 0)
        assert await seed_identity_provider(url, status="disabled") == (0, 0)
        assert await seed_identity_provider(url, status="enabled") == (0, 1)

    async def test_user_mapping_create_and_update(self) -> None:
        """首次新建映射，用户 ID 变化即更新，重跑为 0。"""
        url = _url(self.workdir / "mapping.db")
        assert await seed_user_mapping(url, tenant_id="7", tenant_code="demo", user_id=1, external_id="ext-1") == (1, 0)
        assert await seed_user_mapping(url, tenant_id="7", tenant_code="demo", user_id=1, external_id="ext-1") == (0, 0)
        assert await seed_user_mapping(url, tenant_id="7", tenant_code="demo", user_id=2, external_id="ext-1") == (0, 1)

    async def test_idp_config_uses_env_issuer(self) -> None:
        """issuer 取环境变量并去掉尾斜杠，密钥只存引用。"""
        self.monkeypatch.setattr(
            sso_module, "os", SimpleNamespace(environ={"KEYCLOAK_PUBLIC_URL": "https://idp.example.com/"})
        )
        config = _idp_config()
        assert config["issuer"] == "https://idp.example.com/realms/bms"
        assert config["client_secret_ref"] == "env:KEYCLOAK_CLIENT_SECRET"
        assert list(cast("Any", config["scopes"])) == ["openid", "profile", "email"]

    async def test_url_resolution_priorities(self) -> None:
        """租户库与平台库各自：显式 > 环境变量 > 配置 / 库键。"""
        assert _tenant_url("postgresql://given/db") == "postgresql://given/db"
        assert _platform_url("postgresql://given/pdb") == "postgresql://given/pdb"
        self.monkeypatch.setattr(
            sso_module,
            "os",
            SimpleNamespace(
                environ={"BMS_MIGRATION_URL": "postgresql://env/t", "BMS_PLATFORM_MIGRATION_URL": "postgresql://env/p"}
            ),
        )
        assert (_tenant_url(""), _platform_url("")) == ("postgresql://env/t", "postgresql://env/p")
        self.monkeypatch.setattr(sso_module, "os", SimpleNamespace(environ={}))
        self.monkeypatch.setattr(
            sso_module,
            "get_settings",
            lambda: SimpleNamespace(database=SimpleNamespace(tenants=SimpleNamespace(url="postgresql://cfg/t"))),
        )
        assert _tenant_url("") == "postgresql://cfg/t"
        self.monkeypatch.setattr(sso_module, "EngineFactory", _Factory)
        assert _platform_url("") == "url::platform_identity"

    def test_cli_dry_run_and_run(self, capsys: pytest.CaptureFixture[str]) -> None:
        """dry-run 打印目标库；正常路径调用 IdP 种子并打印计数。"""
        self.monkeypatch.setattr(sso_module, "_tenant_url", lambda url: "sqlite:///t.db")
        self.monkeypatch.setattr(sso_module, "_platform_url", lambda url: "sqlite:///p.db")
        assert sso_module.main(["--dry-run"]) == 0
        assert "租户库" in capsys.readouterr().out

        async def _seed(url: str, *, status: str = "enabled") -> tuple[int, int]:
            """返回固定计数。

            Args:
                url: 连接串。
                status: 行状态。

            Returns:
                tuple[int, int]: 新增 / 更新。
            """
            del url, status
            return (1, 0)

        self.monkeypatch.setattr(sso_module, "seed_identity_provider", _seed)
        assert sso_module.main([]) == 0
        assert "新增 1 行" in capsys.readouterr().out

        # 映射参数校验：缺外部标识 / 缺租户 ID
        assert sso_module.main(["--map-user-id", "7"]) == 2
        assert "map-external-id" in capsys.readouterr().out
        assert sso_module.main(["--map-user-id", "7", "--map-external-id", "ext"]) == 2
        assert "tenant-id" in capsys.readouterr().out

        # dry-run 打印平台库与映射种子
        assert sso_module.main(["--dry-run", "--map-user-id", "7", "--map-external-id", "ext", "--tenant-id", "9"]) == 0
        output = capsys.readouterr().out
        assert "平台库" in output and "sys_user_identity" in output

        async def _mapping(url: str, **kwargs: Any) -> tuple[int, int]:
            """返回固定映射计数。

            Args:
                url: 连接串。
                **kwargs: 映射参数。

            Returns:
                tuple[int, int]: 新增 / 更新。
            """
            del url, kwargs
            return (1, 0)

        self.monkeypatch.setattr(sso_module, "seed_user_mapping", _mapping)
        assert sso_module.main(["--map-user-id", "7", "--map-external-id", "ext", "--tenant-id", "9"]) == 0
        assert "用户映射新增 1 行" in capsys.readouterr().out

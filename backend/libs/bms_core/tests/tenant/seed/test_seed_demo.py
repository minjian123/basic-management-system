"""演示资产与产品数据分离（16-6）：声明分离、选种硬隔离与清单标记。

覆盖范围：
- `demo.toml` 独立声明演示租户 / 演示 IdP / 演示 OIDC 客户端，`environments=dev`；
- 平台声明与 `deploy/initdata` 数据文件不含演示资产（来源扫描）；
- 选种硬隔离：任何环境默认都不选 `demo-*`，`--with-demo` 才选；`--only demo-*` 未开开关拒绝；
- 数据包清单收录演示条目并标 `dev` / 不可渲染；
- 环境判定统一走 `BMS_ENV → [app].env → dev`。
"""

# pyright: reportPrivateUsage=false
# 理由：演示 SSO 直跑命令的 URL 解析（`_tenant_url` / `_platform_url`）是本模块行为，
# 用例直接驱动私有助手，避免为测试再造一层公开包装。

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import cast
from uuid import uuid4

import pytest
from sqlalchemy import delete

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.exceptions import ParamError
from bms_core.core.paths import resolve_backend_root
from bms_core.core.serialization import normalize_collections
from bms_core.db.sync import DbSession
from bms_core.models.identity.client import SysClient
from bms_core.models.identity.identity_provider import SysIdentityProvider
from bms_core.models.identity.user_identity import SysUserIdentity
from bms_core.models.tenant.tenant import SysTenant
from bms_core.registry.products import load_product_manifests
from bms_core.security.pbkdf2 import PBKDF2_ITERATIONS, Pbkdf2PasswordHasher
from bms_core.services.module_registry import seed_catalog_view
from bms_core.tenant.seed import demo as demo_module
from bms_core.tenant.seed import orchestrator
from bms_core.tenant.seed import sso as sso_module
from bms_core.tenant.seed import tenant as tenant_module
from bms_core.tenant.seed.orchestrator import (
    DEMO_SOURCE,
    SeedPrecheckError,
    resolve_environment,
    select_seeds,
)
from bms_core.tenant.seed.tenant import TenantSeed
from bms_core.testing import fixtures
from bms_core.testing import shared_db as shared_db_module
from bms_core.testing.case import UnitCase
from ops import seed_package

pytestmark = pytest.mark.kiwi_id(3539)

DEMO_NAMES = {"demo-tenant", "demo-idp", "demo-oidc-client"}
"""演示种子名单（三段声明）。"""

DEMO_MARKERS = ("演示租户", "示例租户", "bms-demo-client", "bms-demo-secret", "demo.bms.example.com")
"""平台声明 / 产品数据文件里不应出现的演示资产标记。"""


class TestDemoDeclarationSeparation(UnitCase):
    """演示声明独立成册，不进入平台 / 产品初始化数据。"""

    def _records(self):
        """装载本仓声明并返回合并视图。"""
        load_product_manifests(ConcurrentStableFrozenList())
        return seed_catalog_view()

    def test_demo_manifest_is_separate_and_marked_dev(self) -> None:
        """`demo.toml` 声明三条 code 种子，来源 demo、环境 dev、归属平台。"""
        records = self._records()
        demo = [record for record in records if record.source == DEMO_SOURCE]

        assert {record.name for record in demo} == DEMO_NAMES
        assert all(record.kind == "code" for record in demo)
        assert all(list(record.environments) == ["dev"] for record in demo)
        assert all(record.owner_level == "platform" for record in demo)
        assert {record.service for record in demo} == {"tenant", "identity"}
        assert {record.db_key for record in demo} == {"platform_tenant", "tenant_identity_demo"}

    def test_platform_seed_catalog_has_no_demo_tenant_seed(self) -> None:
        """平台声明不再有 `seed-tenant`（演示租户已迁出）。"""
        names = {record.name for record in self._records()}

        assert "seed-tenant" not in names
        assert names >= DEMO_NAMES

    def test_platform_declaration_and_datafiles_have_no_demo_assets(self) -> None:
        """平台 / 产品声明与 initdata 数据文件不含演示资产标记（T7）。"""
        root = resolve_backend_root("alembic.ini").parent
        candidates = [path for path in (root / "deploy/registry").glob("*.toml") if path.name != "demo.toml"]
        candidates.extend((root / "deploy/initdata").rglob("*.toml"))

        for path in candidates:
            text = path.read_text(encoding="utf-8")
            for marker in DEMO_MARKERS:
                assert marker not in text, f"{path} 出现演示资产标记：{marker}"

    def test_manifest_marks_demo_as_dev_and_not_renderable(self) -> None:
        """数据包清单收录演示种子，标 dev、不可渲染、带代码理由。"""
        payload = json.loads(seed_package.build_manifest_text())
        demo = [entry for entry in payload if entry["name"].startswith("demo-")]

        assert {entry["name"] for entry in demo} == DEMO_NAMES
        assert all(entry["kind"] == "code" for entry in demo)
        assert all(entry["environments"] == ["dev"] for entry in demo)
        assert all(entry["renderable"] is False for entry in demo)
        assert all(entry["code_reason"] for entry in demo)
        assert "seed-tenant" not in {entry["name"] for entry in payload}


class TestDemoSelectionIsolation(UnitCase):
    """演示种子硬隔离：只有 `--with-demo` 才参与选种。"""

    def _select(
        self,
        *,
        only: ConcurrentStableList[str] | None = None,
        environment: str = "",
        with_demo: bool = False,
    ):
        """按当前声明视图选种。"""
        return select_seeds(
            seed_catalog_view(),
            only=only or ConcurrentStableList(),
            skip=ConcurrentStableList(),
            require=ConcurrentStableList(),
            environment=environment,
            with_demo=with_demo,
        )

    def test_default_selection_excludes_demo_for_all_environments(self) -> None:
        """dev / test / prod / 未设环境：默认选种均不含 demo-*。"""
        self._load()
        for environment in ("dev", "test", "prod", ""):
            selected = self._select(environment=environment)
            assert all(record.source != DEMO_SOURCE for record in selected), environment

    def test_with_demo_includes_demo_in_dev_and_prod(self) -> None:
        """`--with-demo` 在 dev / prod 都包含演示种子。"""
        self._load()
        for environment in ("dev", "prod"):
            names = {record.name for record in self._select(environment=environment, with_demo=True)}
            assert names >= DEMO_NAMES, environment

    def test_only_demo_without_switch_is_rejected(self) -> None:
        """`--only demo-*` 未开 `--with-demo` → 退出码 3 的提示（点名开关）。"""
        self._load()
        with pytest.raises(SeedPrecheckError, match="--with-demo"):
            self._select(only=ConcurrentStableList(("demo-tenant",)), environment="prod")

    def test_only_demo_with_switch_is_selected(self) -> None:
        """`--only demo-*` 开 `--with-demo` 后按指名选中。"""
        self._load()
        selected = self._select(only=ConcurrentStableList(("demo-tenant",)), environment="prod", with_demo=True)

        assert [record.name for record in selected] == ["demo-tenant"]

    def test_environment_resolution_prefers_explicit_then_process_then_settings(self) -> None:
        """环境判定：显式 > 进程 BMS_ENV > 配置 app.env。"""
        self.monkeypatch.setenv("BMS_ENV", "test")
        assert resolve_environment("prod") == "prod"
        assert resolve_environment("") == "test"

        self.monkeypatch.delenv("BMS_ENV", raising=False)
        self.monkeypatch.setattr(orchestrator, "get_settings", lambda: SimpleNamespace(app=SimpleNamespace(env="dev")))
        assert resolve_environment("") == "dev"

    def _load(self) -> None:
        """装载本仓声明（幂等）。"""
        load_product_manifests(ConcurrentStableFrozenList())


class _Result:
    """最小查询结果替身（只实现 `scalar_one_or_none`）。"""

    def __init__(self, value: object) -> None:
        self._value = value

    def scalar_one_or_none(self) -> object:
        """返回预设值。"""
        return self._value


class _Session:
    """最小会话语义替身（记录新增行，不连库）。"""

    def __init__(self, existing: object | None = None) -> None:
        self._existing = existing
        self.added: ConcurrentStableList[object] = ConcurrentStableList()
        self.committed = False

    async def execute(self, statement: object) -> _Result:
        """返回预设的现存行（缺省无行）。"""
        del statement
        return _Result(self._existing)

    def add(self, row: object) -> None:
        """记录新增行。"""
        self.added.add(row)

    async def flush(self) -> None:
        """模拟 flush（无 IO）。"""
        return None

    async def commit(self) -> None:
        """标记已提交。"""
        self.committed = True


class TestDemoSeedEntries(UnitCase):
    """演示入口与通用播种函数的逻辑（不连库、不写演示数据）。"""

    def test_demo_idp_config_uses_env_or_default(self) -> None:
        """演示 IdP 配置：issuer 取环境变量，缺省回退本地地址。"""
        self.monkeypatch.delenv("KEYCLOAK_PUBLIC_URL", raising=False)
        assert demo_module.demo_idp_config()["issuer"] == "http://localhost:8090/realms/bms"

        self.monkeypatch.setenv("KEYCLOAK_PUBLIC_URL", "https://idp.example.com/")
        config = demo_module.demo_idp_config()
        assert config["issuer"] == "https://idp.example.com/realms/bms"
        assert config["client_id"] == "bms-backend"
        assert list(cast("ConcurrentStableList[str]", config["scopes"])) == ["openid", "profile", "email"]

    def test_placeholder_idp_config_is_neutral(self) -> None:
        """开通占位配置不含演示客户端标识与凭据。"""
        self.monkeypatch.delenv("KEYCLOAK_PUBLIC_URL", raising=False)
        config = sso_module.placeholder_idp_config()
        assert config["issuer"] == ""
        assert config["client_id"] == ""
        assert config["client_secret_ref"] == ""

        self.monkeypatch.setenv("KEYCLOAK_PUBLIC_URL", "https://idp.example.com/")
        assert sso_module.placeholder_idp_config()["issuer"] == "https://idp.example.com/realms/bms"

    async def test_demo_tenant_entry_writes_two_tenants(self) -> None:
        """演示租户入口写 demo / acme 注册行与库名对照行。"""
        session = _Session()
        await demo_module.seed_demo_tenants_entry(cast("DbSession", session), ConcurrentStableDict())

        codes = ConcurrentStableList(row.code for row in session.added if isinstance(row, SysTenant))
        assert codes.to_list() == ["demo", "acme"]
        assert len(session.added) == 4

    async def test_demo_idp_entry_is_enabled(self) -> None:
        """演示 IdP 入口写启用态行。"""
        session = _Session()
        await demo_module.seed_demo_idp_entry(cast("DbSession", session), ConcurrentStableDict())

        row = cast("SysIdentityProvider", session.added[0])
        assert row.idp_key == demo_module.DEMO_IDP_KEY
        assert row.status == "enabled"

    async def test_demo_client_entry_requires_secret(self) -> None:
        """演示客户端入口缺密钥时失败并点名环境变量。"""
        self.monkeypatch.delenv(demo_module.DEMO_CLIENT_SECRET_ENV, raising=False)
        with pytest.raises(ParamError, match=demo_module.DEMO_CLIENT_SECRET_ENV):
            await demo_module.seed_demo_client_entry(cast("DbSession", _Session()), ConcurrentStableDict())

    async def test_demo_client_entry_hashes_secret(self) -> None:
        """演示客户端入口只落密钥哈希。"""
        self.monkeypatch.setenv(demo_module.DEMO_CLIENT_SECRET_ENV, "s3cret")
        session = _Session()
        await demo_module.seed_demo_client_entry(cast("DbSession", session), ConcurrentStableDict())

        row = cast("SysClient", session.added[0])
        assert row.client_id == demo_module.DEMO_CLIENT_ID
        assert row.client_secret_hash != "s3cret"

    def test_tenant_main_dry_run_and_execute(self) -> None:
        """演示租户直跑：dry-run 只打印；正式档调写入。"""
        url = fixtures.shared_db_url("platform")

        def _resolve(_url: str) -> str:
            return url

        self.monkeypatch.setattr(demo_module, "resolve_url", _resolve)
        assert demo_module.tenant_main(ConcurrentStableList(["--dry-run"])) == 0

        async def _fake_seed_tenants(_url: str, _seeds: object) -> int:
            return 0

        self.monkeypatch.setattr(demo_module, "seed_tenants", _fake_seed_tenants)
        assert demo_module.tenant_main(ConcurrentStableList()) == 0

    async def test_upsert_tenant_insert_and_existing(self) -> None:
        """通用租户写入：缺失即插入；已存在即跳过。"""
        insert = _Session()
        await tenant_module.upsert_tenant(
            cast("DbSession", insert), TenantSeed(code="t6-new", name="测试", domain="t6.example.com")
        )
        assert len(insert.added) == 2

        existing = SimpleNamespace(id=1, code="demo")
        skip = _Session(existing)
        await tenant_module.upsert_tenant(
            cast("DbSession", skip), TenantSeed(code="demo", name="演示", domain="demo.example.com")
        )
        assert not skip.added

    async def test_compat_tenant_entry_seeds_demo_tenants(self) -> None:
        """共享测试库兼容入口：内部仍播种 demo / acme 注册行。"""
        session = _Session()
        await tenant_module.seed_tenants_entry(cast("DbSession", session), ConcurrentStableDict())

        assert len(session.added) == 4

    async def test_seed_tenants_from_loops_seeds(self) -> None:
        """批量写入按传入集合逐条执行。"""
        session = _Session()
        await tenant_module.seed_tenants_from(
            cast("DbSession", session),
            ConcurrentStableList(
                (
                    TenantSeed(code="t6-a", name="A", domain="a.example.com"),
                    TenantSeed(code="t6-b", name="B", domain="b.example.com"),
                )
            ),
        )
        assert len(session.added) == 4

    async def test_upsert_identity_provider_insert_update_no_change(self) -> None:
        """IdP 写入：新增 / 变更 / 无变化三分支。"""
        config = sso_module.placeholder_idp_config()
        insert = _Session()
        assert await sso_module.upsert_identity_provider(
            cast("DbSession", insert), idp_key="t6", name="T6", idp_type="oidc", config=config, status="disabled"
        ) == (1, 0)

        changed = SimpleNamespace(name="old", type="oidc", config="{}", status="disabled", sort=1)
        assert await sso_module.upsert_identity_provider(
            cast("DbSession", _Session(changed)),
            idp_key="t6",
            name="T6",
            idp_type="oidc",
            config=config,
            status="disabled",
        ) == (0, 1)

        same = SimpleNamespace(
            name="T6",
            type="oidc",
            config=json.dumps(normalize_collections(config), ensure_ascii=False),
            status="disabled",
            sort=10,
        )
        assert await sso_module.upsert_identity_provider(
            cast("DbSession", _Session(same)),
            idp_key="t6",
            name="T6",
            idp_type="oidc",
            config=config,
            status="disabled",
        ) == (0, 0)

    async def test_upsert_oidc_client_insert_update_no_change(self) -> None:
        """客户端写入：新增 / 密钥变更 / 无变化三分支。"""
        hasher = Pbkdf2PasswordHasher(iterations=PBKDF2_ITERATIONS)

        async def _upsert(session: DbSession, secret: str) -> tuple[int, int]:
            return await sso_module.upsert_oidc_client(
                session,
                client_id="t6-client",
                name="T6",
                redirect_uris=ConcurrentStableList(("http://localhost/cb",)),
                scopes=ConcurrentStableList(("openid",)),
                secret=secret,
            )

        insert = _Session()
        assert await _upsert(cast("DbSession", insert), "s3cret") == (1, 0)
        assert isinstance(insert.added[0], SysClient)

        changed = SimpleNamespace(
            name="old",
            redirect_uris="[]",
            grant_types="[]",
            scopes="[]",
            ip_whitelist="[]",
            status="disabled",
            client_secret_hash=hasher.hash("other"),
        )
        assert await _upsert(cast("DbSession", _Session(changed)), "s3cret") == (0, 1)

        same = SimpleNamespace(
            name="T6",
            redirect_uris=json.dumps(["http://localhost/cb"], ensure_ascii=False),
            grant_types=json.dumps(["authorization_code"], ensure_ascii=False),
            scopes=json.dumps(["openid"], ensure_ascii=False),
            ip_whitelist="[]",
            status="enabled",
            client_secret_hash=hasher.hash("s3cret"),
        )
        assert await _upsert(cast("DbSession", _Session(same)), "s3cret") == (0, 0)

    async def test_engine_wrappers_upsert_and_commit(self) -> None:
        """带引擎的通用入口：真实共享库建表、写入并提交（唯一键 + 收尾清理）。"""
        url = fixtures.shared_db_url("tenant")
        idp_key = f"t6-idp-{uuid4().hex[:8]}"
        client_id = f"t6-client-{uuid4().hex[:8]}"
        try:
            first = await sso_module.seed_identity_provider(
                url, status="disabled", idp_key=idp_key, name="T6", config=sso_module.placeholder_idp_config()
            )
            second = await sso_module.seed_identity_provider(
                url, status="disabled", idp_key=idp_key, name="T6", config=sso_module.placeholder_idp_config()
            )
            first_client = await sso_module.seed_client(
                url,
                client_id=client_id,
                name="T6",
                redirect_uris=ConcurrentStableList(("http://localhost/cb",)),
                scopes=ConcurrentStableList(("openid",)),
                secret="s3cret",
            )
            second_client = await sso_module.seed_client(
                url,
                client_id=client_id,
                name="T6",
                redirect_uris=ConcurrentStableList(("http://localhost/cb",)),
                scopes=ConcurrentStableList(("openid",)),
                secret="s3cret",
            )
            assert first == (1, 0)
            assert second == (0, 0)
            assert first_client == (1, 0)
            assert second_client == (0, 0)
        finally:
            async with shared_db_module.open_shared_session(url) as session:
                await session.execute(delete(SysIdentityProvider).where(SysIdentityProvider.idp_key == idp_key))
                await session.execute(delete(SysClient).where(SysClient.client_id == client_id))
                await session.commit()

    async def test_seed_user_mapping_insert_and_update(self) -> None:
        """用户映射：首次新增、同外部标识换用户即更新（收尾清理）。"""
        url = fixtures.shared_db_url("platform")
        external_id = f"t6-ext-{uuid4().hex[:8]}"
        try:
            first = await sso_module.seed_user_mapping(
                url, tenant_id="1", tenant_code="demo", user_id=1, external_id=external_id
            )
            second = await sso_module.seed_user_mapping(
                url, tenant_id="1", tenant_code="demo", user_id=2, external_id=external_id
            )
            assert first == (1, 0)
            assert second == (0, 1)
        finally:
            async with shared_db_module.open_shared_session(url) as session:
                await session.execute(delete(SysUserIdentity).where(SysUserIdentity.external_id == external_id))
                await session.commit()

    def test_sso_tenant_url_falls_back_to_settings(self) -> None:
        """演示 SSO 租户库 URL：未给参数 / 环境变量时回退配置模板。"""
        self.monkeypatch.delenv("BMS_MIGRATION_URL", raising=False)
        self.monkeypatch.setattr(
            sso_module,
            "get_settings",
            lambda: SimpleNamespace(database=SimpleNamespace(tenants=SimpleNamespace(url="db://tenant"))),
        )
        assert sso_module._tenant_url("") == "db://tenant"

    def test_sso_cli_url_resolution(self) -> None:
        """演示 SSO 直跑：参数解析与平台库 URL 解析。"""
        args = sso_module.build_parser().parse_args([])
        assert args.tenant == "demo"
        assert sso_module._tenant_url("explicit") == "explicit"
        self.monkeypatch.setenv("BMS_MIGRATION_URL", "env://tenant")
        assert sso_module._tenant_url("") == "env://tenant"

        assert sso_module._platform_url("explicit") == "explicit"
        self.monkeypatch.setenv("BMS_PLATFORM_MIGRATION_URL", "env://platform")
        assert sso_module._platform_url("") == "env://platform"
        self.monkeypatch.delenv("BMS_PLATFORM_MIGRATION_URL", raising=False)
        assert sso_module._platform_url("")

    def test_sso_main_dry_run_errors_and_execute(self) -> None:
        """演示 SSO 直跑：dry-run / 参数错误 / 正式档（写入函数替身）。"""
        self.monkeypatch.setenv("BMS_MIGRATION_URL", fixtures.shared_db_url("tenant"))
        self.monkeypatch.setenv("BMS_PLATFORM_MIGRATION_URL", fixtures.shared_db_url("platform"))
        assert sso_module.main(ConcurrentStableList(["--dry-run"])) == 0
        assert (
            sso_module.main(
                ConcurrentStableList(["--dry-run", "--map-user-id", "1", "--map-external-id", "x", "--tenant-id", "1"])
            )
            == 0
        )
        assert sso_module.main(ConcurrentStableList(["--map-user-id", "1"])) == 2
        assert sso_module.main(ConcurrentStableList(["--map-user-id", "1", "--map-external-id", "x"])) == 2

        async def _fake_idp(*args: object, **kwargs: object) -> tuple[int, int]:
            del args, kwargs
            return (0, 0)

        async def _fake_map(*args: object, **kwargs: object) -> tuple[int, int]:
            del args, kwargs
            return (0, 0)

        self.monkeypatch.setattr(sso_module, "seed_identity_provider", _fake_idp)
        self.monkeypatch.setattr(sso_module, "seed_user_mapping", _fake_map)
        assert (
            sso_module.main(ConcurrentStableList(["--map-user-id", "1", "--map-external-id", "x", "--tenant-id", "1"]))
            == 0
        )

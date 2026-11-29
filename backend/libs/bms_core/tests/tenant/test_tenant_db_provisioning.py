"""租户自助真实实现与开通编排（Kiwi 2627）：自愈、越权校验、建库建表种子、失败清理。

为什么这层要测：自助实现的两条路径决定「用户能看到哪些租户」——读路径自愈只补自有租户行（补多了
就是越权放宽），切换必须校验目标在可访问集合内（漏校验就是越权）。开通编排则是「一个租户能不能
起来」的唯一入口：任一步失败必须逆序清理已建库，否则留下半成品库让人误以为已就绪。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import ConfigError, TenantAccessDeniedError, TenantNotFoundError
from bms_core.db.tenant import DEMO_TENANT, TenantContext
from bms_core.services.module_registry import ModuleStatus
from bms_core.tenant import db as db_module
from bms_core.tenant import provisioning as provisioning_module
from bms_core.tenant.db import (
    DbTenantSelfService,
    DbTenantSelfServiceFactory,
    register_db_tenant_self_service,
)
from bms_core.tenant.membership import TenantMembershipTarget
from bms_core.tenant.provisioning import (
    _catalog_records,
    _resolve_urls,
    build_parser,
    enabled_tenant_services,
    main,
    provision_infrastructure,
)
from bms_core.testing.case import UnitCase, get_case_providers

pytestmark = pytest.mark.kiwi_id(2627)


def _target(tenant_id: int, code: str) -> TenantMembershipTarget:
    """构造可访问目标条目。

    Args:
        tenant_id: 目标租户主键。
        code: 目标租户编码。

    Returns:
        TenantMembershipTarget: 条目。
    """
    return TenantMembershipTarget(tenant_id=tenant_id, code=code, name=f"{code}-租户")


class _StubMembership:
    """关系数据源替身（记录调用，按预置返回）。"""

    def __init__(
        self,
        *,
        active: ConcurrentStableList[TenantMembershipTarget] | None = None,
        with_disabled: ConcurrentStableList[TenantMembershipTarget] | None = None,
    ) -> None:
        """初始化。

        Args:
            active: 有效目标集合。
            with_disabled: 含停用行的集合（自愈判据）。
        """
        self.active = active if active is not None else ConcurrentStableList[TenantMembershipTarget]()
        self.with_disabled = (
            with_disabled if with_disabled is not None else ConcurrentStableList[TenantMembershipTarget]()
        )
        self.calls = ConcurrentStableList[tuple[object, ...]]()
        self.ensured = ConcurrentStableList[dict[str, object]]()

    async def list_targets(
        self, *, tenant_id: int, user_id: int, include_disabled: bool = False
    ) -> ConcurrentStableList[TenantMembershipTarget]:
        """按是否含停用行返回预置集合。

        Args:
            tenant_id: 归属租户主键。
            user_id: 用户主键。
            include_disabled: 是否含停用行。

        Returns:
            ConcurrentStableList[TenantMembershipTarget]: 目标集合。
        """
        self.calls.add(("list", tenant_id, user_id, include_disabled))
        return self.with_disabled if include_disabled else self.active

    async def ensure(
        self, *, tenant_id: int, user_id: int, target_tenant_id: int, source: str
    ) -> TenantMembershipTarget:
        """记录自愈补建。

        Args:
            tenant_id: 归属租户主键。
            user_id: 用户主键。
            target_tenant_id: 目标租户主键。
            source: 写入来源。

        Returns:
            TenantMembershipTarget: 补建的条目。
        """
        self.ensured.add(
            {
                "tenant_id": tenant_id,
                "user_id": user_id,
                "target_tenant_id": target_tenant_id,
                "source": source,
            }
        )
        return _target(target_tenant_id, "self")


class _StubLookup:
    """租户源替身（按编码返回上下文或抛未命中）。"""

    def __init__(
        self,
        contexts: ConcurrentStableDict[str, TenantContext] | None = None,
        error: Exception | None = None,
    ) -> None:
        """初始化。

        Args:
            contexts: 编码 → 租户上下文。
            error: 非空时 `by_code` 恒抛该异常。
        """
        self.contexts = contexts if contexts is not None else ConcurrentStableDict[str, TenantContext]()
        self.error = error
        self.probed = ConcurrentStableList[str]()

    async def by_code(self, code: str) -> TenantContext:
        """按编码取租户上下文。

        Args:
            code: 租户编码。

        Returns:
            TenantContext: 租户上下文。

        Raises:
            Exception: 预置异常。
        """
        self.probed.add(code)
        if self.error is not None:
            raise self.error
        return self.contexts[code]


def _service(membership: _StubMembership, lookup: _StubLookup) -> DbTenantSelfService:
    """构造被测自助实现。

    Args:
        membership: 关系数据源替身。
        lookup: 租户源替身。

    Returns:
        DbTenantSelfService: 被测实例。
    """
    return DbTenantSelfService(membership=cast("Any", membership), tenants=cast("Any", lookup))


class TestMyTenants(UnitCase):
    """概览取数：无主体回落、读路径自愈、多租户标记。"""

    async def test_without_subject_and_code_returns_empty(self) -> None:
        """既无主体也无编码：返回空概览（不查任何数据源）。"""
        membership = _StubMembership()
        overview = await _service(membership, _StubLookup()).my_tenants()
        assert (len(overview.tenants), overview.current_code, overview.multi_tenant) == (0, None, False)
        assert len(membership.calls) == 0

    async def test_without_subject_uses_current_code(self) -> None:
        """无主体但有编码：按编码解析单租户（主键转字符串输出）。"""
        lookup = _StubLookup({"demo": TenantContext(code="demo", db_key="tenant_demo", name="演示", tenant_id=5)})
        overview = await _service(_StubMembership(), lookup).my_tenants(current_code="demo")
        assert [(item.id, item.code, item.name) for item in overview.tenants] == [("5", "demo", "演示")]
        assert (overview.current_code, overview.multi_tenant) == ("demo", False)

    async def test_lists_targets_and_marks_multi_tenant(self) -> None:
        """有主体时按关系数据源取列表，超过一条即多租户。"""
        membership = _StubMembership(
            active=ConcurrentStableList([_target(1, "alpha"), _target(2, "beta")]),
            with_disabled=ConcurrentStableList([_target(1, "alpha")]),
        )
        overview = await _service(membership, _StubLookup()).my_tenants(current_code="alpha", tenant_id=1, user_id=9)
        assert [item.code for item in overview.tenants] == ["alpha", "beta"]
        assert overview.multi_tenant is True
        assert membership.ensured == ConcurrentStableList()

    async def test_self_heals_only_when_own_row_absent(self) -> None:
        """自有租户行不存在时补建一次（来源 self_heal）；已存在则不补。"""
        membership = _StubMembership(active=ConcurrentStableList([_target(2, "beta")]))
        await _service(membership, _StubLookup()).my_tenants(current_code="alpha", tenant_id=1, user_id=9)
        assert list(membership.ensured) == [
            {"tenant_id": 1, "user_id": 9, "target_tenant_id": 1, "source": "self_heal"}
        ]
        reused = _StubMembership(
            active=ConcurrentStableList([_target(1, "alpha")]),
            with_disabled=ConcurrentStableList([_target(1, "alpha")]),
        )
        await _service(reused, _StubLookup()).my_tenants(current_code="alpha", tenant_id=1, user_id=9)
        assert reused.ensured == ConcurrentStableList()


class TestSwitch(UnitCase):
    """切换：越权校验、缺主体拒绝、结果语义。"""

    async def test_requires_login_subject(self) -> None:
        """缺主体即拒（先解析目标租户，再判主体）。"""
        lookup = _StubLookup({"beta": TenantContext(code="beta", db_key="tenant_beta", name="乙", tenant_id=2)})
        with pytest.raises(TenantAccessDeniedError, match="缺少登录主体"):
            await _service(_StubMembership(), lookup).switch("beta")
        assert list(lookup.probed) == ["beta"]

    async def test_rejects_inaccessible_target(self) -> None:
        """目标不在可访问集合内即拒（越权）。"""
        lookup = _StubLookup({"beta": TenantContext(code="beta", db_key="tenant_beta", name="乙", tenant_id=2)})
        membership = _StubMembership(
            active=ConcurrentStableList([_target(1, "alpha")]),
            with_disabled=ConcurrentStableList([_target(1, "alpha")]),
        )
        with pytest.raises(TenantAccessDeniedError, match="目标租户不可访问"):
            await _service(membership, lookup).switch("beta", tenant_id=1, user_id=9)

    async def test_returns_switch_semantics(self) -> None:
        """可访问时返回目标库键与「需重发令牌」语义（令牌签发归认证阶段）。"""
        lookup = _StubLookup({"beta": TenantContext(code="beta", db_key="tenant_beta", name="乙", tenant_id=2)})
        membership = _StubMembership(
            active=ConcurrentStableList([_target(1, "alpha"), _target(2, "beta")]),
            with_disabled=ConcurrentStableList([_target(1, "alpha")]),
        )
        result = await _service(membership, lookup).switch("beta", tenant_id=1, user_id=9)
        assert (result.tenant_code, result.db_key) == ("beta", "tenant_beta")
        assert (result.applied, result.mode, result.reissue_token, result.token) == (True, "token", True, None)

    async def test_propagates_not_found(self) -> None:
        """目标租户不存在时原样抛出（由解析链映射为 404 / 80001）。"""
        lookup = _StubLookup(error=TenantNotFoundError("租户不存在"))
        with pytest.raises(TenantNotFoundError):
            await _service(_StubMembership(), lookup).switch("ghost", tenant_id=1, user_id=9)


class TestFactoryAndRegistration(UnitCase):
    """工厂装配：从应用状态取依赖、按应用刷新、首次登记只做一次。"""

    async def test_brand_is_platform_default(self) -> None:
        """品牌取数未实现，维持平台默认。"""
        brand = await _service(_StubMembership(), _StubLookup()).brand(code="anything")
        assert brand.name == DEMO_TENANT.name

    async def test_factory_reads_app_state(self) -> None:
        """工厂从当前应用的 state 取关系数据源与租户源。"""
        membership = _StubMembership()
        lookup = _StubLookup({"alpha": TenantContext(code="alpha", db_key="tenant_alpha", name="甲", tenant_id=1)})
        app = SimpleNamespace(
            state=SimpleNamespace(tenant_membership=membership, tenant_source=lookup),
        )
        service = DbTenantSelfServiceFactory(cast("Any", app)).create()
        overview = await service.my_tenants(current_code="alpha")
        assert overview.current_code == "alpha"
        assert list(lookup.probed) == ["alpha"]

    async def test_bind_refreshes_app(self) -> None:
        """`bind` 后构造的实例改用新应用的状态（多应用进程口径）。"""
        old_app = SimpleNamespace(
            state=SimpleNamespace(tenant_membership=_StubMembership(), tenant_source=_StubLookup({}))
        )
        new_lookup = _StubLookup({"alpha": TenantContext(code="alpha", db_key="tenant_alpha", name="甲", tenant_id=1)})
        new_app = SimpleNamespace(state=SimpleNamespace(tenant_membership=_StubMembership(), tenant_source=new_lookup))
        factory = DbTenantSelfServiceFactory(cast("Any", old_app))
        factory.bind(cast("Any", new_app))
        overview = await factory.create().my_tenants(current_code="alpha")
        assert [item.code for item in overview.tenants] == ["alpha"]

    async def test_registration_happens_once_then_binds(self) -> None:
        """首次登记走插件注册，其后只刷新绑定（不重复注册）。"""
        registered = ConcurrentStableList[tuple[str, str]]()
        original = dict(db_module._FACTORY)
        self.monkeypatch.setattr(
            db_module,
            "register_plugin",
            lambda key, name, factory: registered.add((key, name)),
        )
        try:
            db_module._FACTORY.clear()
            first_app = SimpleNamespace(state=SimpleNamespace())
            register_db_tenant_self_service(cast("Any", first_app))
            second_app = SimpleNamespace(state=SimpleNamespace())
            register_db_tenant_self_service(cast("Any", second_app))
            assert list(registered) == [("tenant_self_service", "sql")]
            factory = cast("Any", db_module._FACTORY.get("factory"))
            assert factory._app is second_app
        finally:
            db_module._FACTORY.clear()
            db_module._FACTORY.update(original)


class TestProvisioningPlan(UnitCase):
    """开通编排的计划段：启用服务清单与连接串解析。"""

    async def test_enabled_services_include_enabled_catalog_services(self) -> None:
        """平台服务恒在首位，目录里启用的服务去重追加（停用与空键忽略）。"""
        self.monkeypatch.setattr(provisioning_module, "enabled_service_keys", lambda: ["platform"])
        self.monkeypatch.setattr(
            provisioning_module,
            "_catalog_records",
            lambda: ConcurrentStableList(
                [
                    SimpleNamespace(service_key="platform", status=ModuleStatus.ENABLED),
                    SimpleNamespace(service_key="catalog", status=ModuleStatus.ENABLED),
                    SimpleNamespace(service_key="sleeping", status=ModuleStatus.DISABLED),
                    SimpleNamespace(service_key="", status=ModuleStatus.ENABLED),
                ]
            ),
        )
        services = enabled_tenant_services()
        assert list(services) == ["platform", "catalog"]

    async def test_catalog_records_snapshot(self) -> None:
        """目录记录按当前快照返回。"""
        assert len(_catalog_records()) == len(provisioning_module.SERVICE_CATALOG)

    async def test_resolve_urls_follows_service_order(self) -> None:
        """连接串按库键派生，顺序与服务清单一致。"""
        keys = ConcurrentStableList[str]()

        class _Factory:
            """引擎工厂替身。"""

            def __init__(self, *args: object, **kwargs: object) -> None:
                """忽略配置参数。"""
                del args, kwargs

            def resolved_url(self, db_key: str) -> str:
                """记录库键并返回伪连接串。

                Args:
                    db_key: 数据源键。

                Returns:
                    str: 伪连接串。
                """
                keys.add(db_key)
                return f"url::{db_key}"

        self.monkeypatch.setattr(provisioning_module, "EngineFactory", _Factory)
        urls = _resolve_urls("acme", ConcurrentStableList(["platform", "catalog"]))
        assert [service for service, _url in urls] == ["platform", "catalog"]
        assert all(url.startswith("url::tenant_") and url.endswith("_acme") for _service, url in urls)


class TestProvisioningRun(UnitCase):
    """开通编排的执行段：建库建表、两套种子、失败逆序清理。"""

    def _patch(self, *, platform: bool = False, fail_at: str = "") -> ConcurrentStableList[Any]:
        """装齐编排依赖的替身，返回调用轨迹。

        Args:
            platform: 是否平台租户。
            fail_at: 在该环节注入失败（`create` / `schema` / `seed`）。

        Returns:
            ConcurrentStableList[tuple[object, ...]]: 调用轨迹。
        """
        trace = ConcurrentStableList[Any]()

        class _Factory:
            """引擎工厂替身。"""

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

        async def _create(target: Any) -> bool:
            """模拟建库（首个新建、其后已存在）。"""
            if fail_at == "create":
                raise RuntimeError("建库失败")
            trace.add(("create", target))
            return "platform" in str(target)

        async def _drop(target: Any) -> bool:
            """记录删库。"""
            trace.add(("drop", target))
            return True

        async def _schema(unit: str, datasource: str, url: str, *, target: str = "") -> object:
            """记录建表。"""
            if fail_at == "schema":
                raise RuntimeError("建表失败")
            trace.add(("schema", unit, datasource, target))
            return SimpleNamespace(total=1, created=1, existing=0)

        async def _seed_configs(_url: str) -> int:
            """模拟参数种子。"""
            if fail_at == "seed":
                raise RuntimeError("种子失败")
            trace.add(("seed_configs", _url))
            return 7

        async def _seed_user(**kwargs: Any) -> Any:
            """模拟管理员种子。"""
            trace.add(("seed_user", kwargs.get("username")))
            return SimpleNamespace(password="generated-pass" if not kwargs.get("password") else kwargs["password"])

        async def _seed_rbac(**kwargs: Any) -> Any:
            """模拟租户三权种子。"""
            trace.add(("seed_rbac", kwargs.get("tenant_url"), kwargs.get("platform_url"), kwargs.get("assign_user")))
            return SimpleNamespace(roles_created=3)

        async def _seed_platform(**kwargs: Any) -> Any:
            """模拟平台 RBAC 种子。"""
            trace.add(("seed_platform_rbac", kwargs.get("platform_code"), kwargs.get("assign_user")))
            return SimpleNamespace(roles_created=2)

        async def _seed_idp(url: str, *, status: str = "enabled") -> tuple[int, int]:
            """模拟 IdP 占位种子。"""
            trace.add(("seed_idp", url, status))
            return (0, 1)

        for name, replacement in (
            ("EngineFactory", _Factory),
            ("resolve_target", lambda url: f"target::{url}"),
            ("create_database", _create),
            ("drop_database", _drop),
            ("apply_unit_schema", _schema),
            ("_seed_configs", _seed_configs),
            ("seed_user", _seed_user),
            ("seed_rbac", _seed_rbac),
            ("seed_platform_rbac", _seed_platform),
            ("seed_identity_provider", _seed_idp),
            ("enabled_tenant_services", lambda: ConcurrentStableList(["platform", "catalog", "identity"])),
        ):
            self.monkeypatch.setattr(provisioning_module, name, replacement)
        return trace

    async def test_rejects_when_no_service_enabled(self) -> None:
        """无启用服务时立即拒（不为空清单建库）。"""
        self.monkeypatch.setattr(provisioning_module, "enabled_tenant_services", lambda: ConcurrentStableList())
        with pytest.raises(ConfigError, match="无已启用服务"):
            await provision_infrastructure(db_basis="acme")

    async def test_runs_full_pipeline(self) -> None:
        """建库 → 逐链建表 → 种子 → IdP，回填结果（仅新建库计入）。"""
        trace = self._patch()
        outcome = await provision_infrastructure(db_basis="acme")
        assert outcome.db_basis == "acme"
        assert list(outcome.created_databases) == ["platform"]
        assert outcome.services == ConcurrentStableList(["platform", "catalog", "identity"])
        assert (outcome.seeded, outcome.roles_created) == (7, 3)
        assert (outcome.admin_username, outcome.initial_password) == ("admin", "generated-pass")
        schema_units = [item[1] for item in trace if item[0] == "schema"]
        assert schema_units == ["platform", "catalog", "identity"]
        assert all(item[2] == "tenant" and item[3] == "tenant_acme" for item in trace if item[0] == "schema")
        assert ("seed_idp", "url::tenant_identity_acme", "disabled") in trace

    async def test_platform_tenant_uses_platform_rbac(self) -> None:
        """平台租户播平台 RBAC（不跑租户三权）。"""
        trace = self._patch()
        outcome = await provision_infrastructure(db_basis="acme", platform=True, admin_username="root")
        assert outcome.roles_created == 2
        assert any(item[0] == "seed_platform_rbac" and item[1] == "acme" for item in trace)
        assert not any(item[0] == "seed_rbac" for item in trace)

    async def test_tenant_runs_three_role_rbac_with_platform_url(self) -> None:
        """普通租户播三权角色，平台库连接串由引擎工厂派生、不绑定 bootstrap 账号。"""
        trace = self._patch()
        await provision_infrastructure(db_basis="acme")
        rbac = next(item for item in trace if item[0] == "seed_rbac")
        assert rbac[1] == "url::tenant_platform_acme"
        assert rbac[2] == "url::platform_platform"
        assert rbac[3] == ""

    async def test_failure_drops_created_databases_in_reverse(self) -> None:
        """中途失败：逆序清理本次新建的库后原样抛出。"""
        trace = self._patch(fail_at="schema")
        with pytest.raises(RuntimeError, match="建表失败"):
            await provision_infrastructure(db_basis="acme")
        assert [item[1] for item in trace if item[0] == "drop"] == ["target::url::tenant_platform_acme"]

    async def test_failure_during_create_leaves_nothing_to_drop(self) -> None:
        """建库阶段就失败：没有已建库可清理。"""
        trace = self._patch(fail_at="create")
        with pytest.raises(RuntimeError, match="建库失败"):
            await provision_infrastructure(db_basis="acme")
        assert not any(item[0] == "drop" for item in trace)


@pytest.mark.own_db("参数种子入口：只在 workdir 下的一次性 SQLite 文件上开会话（种子本身用替身）", scope="create")
class TestSeedConfigs(UnitCase):
    """参数种子入口：开会话、调种子、收尾释放引擎。"""

    async def test_runs_seed_in_session_and_disposes_engine(self) -> None:
        """种子在会话内执行并回填行数；会话异常也要释放引擎。"""
        seen = ConcurrentStableList[str]()

        async def _seed(session: Any) -> int:
            """记录会话存在并返回新增行数。

            Args:
                session: 数据库会话。

            Returns:
                int: 新增行数。
            """
            seen.add(type(session).__name__)
            return 4

        self.monkeypatch.setattr(provisioning_module, "seed_configs", _seed)
        # 连接串取共享库（种子被替身截断，不落任何行）；用例不自行拼连接串 / 不建库
        providers = get_case_providers()
        assert providers is not None
        assert await provisioning_module._seed_configs(providers.db_url("platform")) == 4
        assert seen == ConcurrentStableList(["AsyncSession"])


class TestProvisioningCli(UnitCase):
    """命令行出口：参数、dry-run、成功与失败码。"""

    async def test_parser_requires_code(self) -> None:
        """`--code` 必填，口令缺省为空、dry-run 缺省关。"""
        args = build_parser().parse_args(["--code", "acme"])
        assert (args.code, args.password, args.dry_run) == ("acme", "", False)
        with pytest.raises(SystemExit):
            build_parser().parse_args([])

    def test_dry_run_only_prints_plan(self, capsys: pytest.CaptureFixture[str]) -> None:
        """dry-run 只打印待建库数量，不建连。"""
        self.monkeypatch.setattr(
            provisioning_module, "enabled_tenant_services", lambda: ConcurrentStableList(["platform", "catalog"])
        )

        async def _explode(**kwargs: object) -> object:
            """建库入口不应被调用。

            Args:
                **kwargs: 关键字参数（未使用）。

            Raises:
                AssertionError: 恒抛。
            """
            del kwargs
            raise AssertionError("dry-run 不应建库")

        self.monkeypatch.setattr(provisioning_module, "provision_infrastructure", _explode)
        assert main(["--code", "acme", "--dry-run"]) == 0
        output = capsys.readouterr().out
        assert "待建库 2 个" in output
        assert "dry-run" in output

    def test_success_prints_password_once(self, capsys: pytest.CaptureFixture[str]) -> None:
        """成功时打印汇总与一次性口令。"""
        outcome = SimpleNamespace(
            services=ConcurrentStableList(["platform"]),
            created_databases=ConcurrentStableList(["platform"]),
            seeded=7,
            roles_created=3,
            admin_username="admin",
            initial_password="secret-once",
        )

        async def _run(**kwargs: object) -> object:
            """返回预置结果。

            Args:
                **kwargs: 关键字参数（未使用）。

            Returns:
                object: 预置结果。
            """
            del kwargs
            return outcome

        self.monkeypatch.setattr(provisioning_module, "provision_infrastructure", _run)
        assert main(["--code", "acme"]) == 0
        output = capsys.readouterr().out
        assert "系统参数 7 行" in output
        assert "secret-once" in output

    def test_failure_returns_one(self, capsys: pytest.CaptureFixture[str]) -> None:
        """失败时返回 1 并说明已清理。"""

        async def _fail(**kwargs: object) -> object:
            """恒抛。

            Args:
                **kwargs: 关键字参数（未使用）。

            Raises:
                RuntimeError: 恒抛。
            """
            del kwargs
            raise RuntimeError("boom")

        self.monkeypatch.setattr(provisioning_module, "provision_infrastructure", _fail)
        assert main(["--code", "acme"]) == 1
        assert "已清理已建库" in capsys.readouterr().out

    def test_success_without_password_skips_password_line(self, capsys: pytest.CaptureFixture[str]) -> None:
        """口令为空（运维自备）时不打印口令行。"""
        outcome = SimpleNamespace(
            services=ConcurrentStableList(["platform"]),
            created_databases=ConcurrentStableList(),
            seeded=0,
            roles_created=1,
            admin_username="admin",
            initial_password="",
        )

        async def _run(**kwargs: object) -> object:
            """返回预置结果。

            Args:
                **kwargs: 关键字参数（未使用）。

            Returns:
                object: 预置结果。
            """
            del kwargs
            return outcome

        self.monkeypatch.setattr(provisioning_module, "provision_infrastructure", _run)
        assert main(["--code", "acme", "--password", "given"]) == 0
        assert "口令" not in capsys.readouterr().out

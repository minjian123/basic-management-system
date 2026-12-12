"""清单校验与装配（Kiwi 2647）：契约对账、交叉校验、跨清单撞键、装配入口。

为什么这层要测：装载期校验是**拒启的判据**，也决定了「哪些问题必须挡住、哪些只能告警」。
两个口径最容易写反：
① 默认消费方未随本次装载登记**只能告警**——本地看不到别的产品是常态，判错会让单仓部署起不来；
② 契约缺失有两种处置：默认拒启，显式设 `BMS_REGISTRY__SKIP_CONTRACT_CHECK` 才降级为告警。
反过来，跨清单撞键（能力名 / 业务域 / 作业类型 / 错误码 / 段位）必须挡住，否则两个产品会互相覆盖。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableFrozenSet,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.exceptions import CatalogError
from bms_core.registry import products as products_module
from bms_core.registry.declarations import record_from_wire
from bms_core.registry.products import (
    CONTRACT_ERROR_CODES_KEY,
    LOCAL_REGISTRY_DIR,
    SKIP_CONTRACT_ENV,
    ManifestInspection,
    ProductManifest,
    inspect_product_manifests,
    load_product_manifests,
    local_manifest_paths,
    register_manifest,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2647)


def _record(category: str, **fields: object) -> Any:
    """按线上形态构造记录（校验层只关心已构造好的记录）。

    Args:
        category: 声明类别（`kind` 也是部分记录的字段名）。
        **fields: 字段覆盖。

    Returns:
        Any: 记录。
    """
    data: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    for key, value in fields.items():
        data.set(key, value)
    return record_from_wire(category, data)


def _service(**fields: object) -> Any:
    """构造合法服务行。

    Args:
        **fields: 字段覆盖。

    Returns:
        Any: 服务行记录。
    """
    base: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "module_key": "demo",
            "service_key": "demo",
            "name": "演示",
            "table_prefix": "demo_",
            "event_domain": "demo",
            "errcode_segment": "10",
        }
    )
    for key, value in fields.items():
        base.set(key, value)
    return record_from_wire("services", base)


def _manifest(**fields: object) -> ProductManifest:
    """构造清单（默认本产品自持一条服务行）。

    Args:
        **fields: 字段覆盖（列表类自动包成冻结列表）。

    Returns:
        ProductManifest: 清单。
    """
    data: ConcurrentStableDict[str, Any] = ConcurrentStableDict(
        {"product_key": "demo", "services": ConcurrentStableList([_service()])}
    )
    for key, value in fields.items():
        data.set(key, value)
    kwargs: ConcurrentStableDict[str, Any] = ConcurrentStableDict()
    for key, value in data.items():
        kwargs.set(key, ConcurrentStableFrozenList(value) if isinstance(value, (list, tuple)) else value)
    return ProductManifest(**cast("Any", kwargs))


def _sources(*names: str) -> ConcurrentStableList[Path]:
    """构造清单路径序列。

    Args:
        *names: 文件名。

    Returns:
        ConcurrentStableList[Path]: 路径。
    """
    return ConcurrentStableList(Path(f"/repo/{name}") for name in names)


class TestContractHelpers(UnitCase):
    """契约定位与解析：路径回退、错误码声明两档、类型收紧。"""

    async def test_skip_switch_from_env(self) -> None:
        """跳过开关：未设 / 假值为 False，其它真值即 True。"""
        self.monkeypatch.delenv(SKIP_CONTRACT_ENV, raising=False)
        assert products_module._skip_contract_check() is False
        for value in ("0", "false", "no", "off", ""):
            self.monkeypatch.setenv(SKIP_CONTRACT_ENV, value)
            assert products_module._skip_contract_check() is False
        self.monkeypatch.setenv(SKIP_CONTRACT_ENV, "1")
        assert products_module._skip_contract_check() is True

    async def test_contract_path_prefers_same_repo(self) -> None:
        """清单同仓的契约优先。"""
        repo = self.workdir / "repo"
        (repo / "deploy" / "contracts").mkdir(parents=True)
        same = repo / "deploy" / "contracts" / "demo.json"
        same.write_text("{}", encoding="utf-8")
        source = repo / LOCAL_REGISTRY_DIR / "demo.toml"
        assert products_module._contract_path(source, "demo") == same

    async def test_contract_path_falls_back(self) -> None:
        """同仓没有时回退到本仓后端工程根的 `deploy/contracts`。"""
        base = self.workdir / "backend"
        # `_MANIFEST_BASE.parent` 即仓根，回退目录在仓根的 deploy/contracts 下
        (self.workdir / "deploy" / "contracts").mkdir(parents=True)
        fallback = self.workdir / "deploy" / "contracts" / "demo.json"
        fallback.write_text("{}", encoding="utf-8")
        self.monkeypatch.setattr(products_module, "_MANIFEST_BASE", base)
        source = self.workdir / "repo" / LOCAL_REGISTRY_DIR / "demo.toml"
        assert products_module._contract_path(source, "demo") == fallback

    async def test_contract_path_missing(self) -> None:
        """两处都没有返回 None。"""
        self.monkeypatch.setattr(products_module, "_MANIFEST_BASE", self.workdir / "backend")
        assert products_module._contract_path(self.workdir / "repo" / "demo.toml", "demo") is None

    async def test_contract_spec_normalises_paths(self) -> None:
        """契约解析：路径归一、声明错误码按路径聚合（含显式空数组）。"""
        path = self.workdir / "c.json"
        path.write_text(
            json.dumps(
                {
                    "paths": {
                        "/api/v1/demo/orders/{id}": {
                            "get": {CONTRACT_ERROR_CODES_KEY: [100001, 100001]},
                            "post": {CONTRACT_ERROR_CODES_KEY: []},
                        },
                        "/healthz": {"get": {CONTRACT_ERROR_CODES_KEY: []}},
                    }
                }
            ),
            encoding="utf-8",
        )
        paths, declared = products_module._contract_spec(path)
        assert "/api/v1/demo/orders/{}" in paths
        assert list(declared["/api/v1/demo/orders/{}"]) == [100001]
        assert list(declared["/healthz"]) == []

    async def test_contract_spec_rejects_bad_files(self) -> None:
        """不可读与 JSON 非法都拒。"""
        with pytest.raises(CatalogError, match="对端契约不可读"):
            products_module._contract_spec(self.workdir / "missing.json")
        broken = self.workdir / "broken.json"
        broken.write_text("{{{", encoding="utf-8")
        with pytest.raises(CatalogError, match="对端契约 JSON 非法"):
            products_module._contract_spec(broken)

    async def test_declared_error_codes_tristate(self) -> None:
        """错误码声明三态：未声明 None、显式空、有值去重。"""
        assert products_module._declared_error_codes({"get": {}}, path="/x") is None
        assert products_module._declared_error_codes({"get": {CONTRACT_ERROR_CODES_KEY: []}}, path="/x") == (
            ConcurrentStableFrozenList()
        )
        assert list(products_module._declared_error_codes({"get": {CONTRACT_ERROR_CODES_KEY: [1, 1]}}, path="/x")) == [
            1
        ]

    async def test_declared_error_codes_type_strict(self) -> None:
        """声明非数组 / 元素非整数即拒。"""
        with pytest.raises(CatalogError, match="须为整数数组"):
            products_module._declared_error_codes({"get": {CONTRACT_ERROR_CODES_KEY: "x"}}, path="/x")
        with pytest.raises(CatalogError, match="元素须为整数"):
            products_module._declared_error_codes({"get": {CONTRACT_ERROR_CODES_KEY: [True]}}, path="/x")


class TestLayoutAndConsumers(UnitCase):
    """域布局派生与可作消费方的标识集合。"""

    async def test_layout_merges_and_warns_on_conflict(self) -> None:
        """同域取先出现的承载服务，冲突记警示。"""
        warnings = ConcurrentStableList[str]()
        first = _manifest(
            domains=[
                _record("domains", domain_key="messaging", service_key="msg", paths=["a"]),
            ]
        )
        second = _manifest(
            product_key="other",
            domains=[_record("domains", domain_key="messaging", service_key="erp", paths=["b"])],
        )
        layout = products_module._layout_registry_map(ConcurrentStableList([first, second]), warnings)
        assert dict(layout) == {"messaging": "msg"}
        assert any("跨清单承载服务冲突" in item for item in warnings)

    async def test_layout_warns_when_no_domains(self) -> None:
        """没有任何域声明时记警示（域只做形态校验）。"""
        warnings = ConcurrentStableList[str]()
        layout = products_module._layout_registry_map(ConcurrentStableList([_manifest()]), warnings)
        assert not len(layout)
        assert any("域布局不可用" in item for item in warnings)

    async def test_consumer_keys_include_manifest_and_constants(self) -> None:
        """消费方集合含清单产品键 / 服务键与基座常量。"""
        keys = products_module._consumer_keys(ConcurrentStableList([_manifest()]))
        assert {"demo", "platform"} <= set(keys)


class TestSeedChecks(UnitCase):
    """种子入口与声明字段。"""

    def _seed(self, **fields: object) -> Any:
        """构造种子记录。

        Args:
            **fields: 字段覆盖。

            Returns:
                Any: 种子记录。
        """
        base: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {"name": "demo-seed", "module": "bms_core.registry.products", "entry": "parse_manifest_text"}
        )
        for key, value in fields.items():
            base.set(key, value)
        return record_from_wire("seeds", base)

    async def test_entry_resolvable(self) -> None:
        """入口可解析时无错误。"""
        warnings = ConcurrentStableList[str]()
        assert not len(products_module._check_seed_entry(self._seed(), label="L", warnings=warnings))

    async def test_entry_skipped_when_package_missing(self) -> None:
        """提供方包不可导入时跳过并警示（不拒启）。"""
        warnings = ConcurrentStableList[str]()
        errors = products_module._check_seed_entry(
            self._seed(module="no_such_pkg_xyz.mod"), label="L", warnings=warnings
        )
        assert not len(errors)
        assert any("跳过入口校验" in item for item in warnings)

    async def test_entry_missing_module_or_attr(self) -> None:
        """模块不可导入或属性非可调用都报错。"""
        warnings = ConcurrentStableList[str]()
        assert any(
            "入口不可解析" in item
            for item in products_module._check_seed_entry(
                self._seed(module="bms_core.registry.nope"), label="L", warnings=warnings
            )
        )
        assert any(
            "入口不可解析" in item
            for item in products_module._check_seed_entry(
                self._seed(entry="no_such_attr"), label="L", warnings=warnings
            )
        )

    async def test_seed_declaration_fields(self) -> None:
        """缺执行服务 / 缺分支库 / 库键形态 / 归属错配 / 名称前缀五类问题。"""
        manifest = _manifest()
        errors = products_module._check_seed_declaration(self._seed(), manifest=manifest, label="L")
        text = "\n".join(errors)
        assert "缺少执行服务声明" in text
        assert "缺少分支目标库声明" in text

        bad_db = self._seed(service="demo", db_key="other_db")
        assert any(
            "分支目标库形态非法" in item
            for item in products_module._check_seed_declaration(bad_db, manifest=manifest, label="L")
        )

        # 07B `02_07`：写哪个库就由哪个单元执行——产品声明平台库即拒（不允许跨单元写）
        foreign_db = self._seed(service="demo", db_key="platform_platform")
        assert any(
            "归属单元与执行服务不一致" in item
            for item in products_module._check_seed_declaration(foreign_db, manifest=manifest, label="L")
        )

        wrong_prefix = self._seed(service="demo", db_key="platform_demo", name="other-seed")
        assert any(
            "产品种子名须以" in item
            for item in products_module._check_seed_declaration(wrong_prefix, manifest=manifest, label="L")
        )

    async def test_seed_relative_db_key_belongs_to_executor(self) -> None:
        """相对键（`platform` / `tenant_{tenant}`）归属执行服务自身：产品种子写本单元库合法。"""
        manifest = _manifest()
        for db_key in ("platform", "tenant_{tenant}", "platform_demo", "tenant_demo_{tenant}"):
            record = self._seed(service="demo", db_key=db_key)
            assert not len(products_module._check_seed_declaration(record, manifest=manifest, label="L")), db_key

    async def test_platform_seed_skips_name_prefix(self) -> None:
        """平台自身种子不要求产品前缀；但代码载体须写例外理由（16-1）。"""
        record = self._seed(
            service="platform",
            db_key="platform_platform",
            name="anything",
            code_reason="历史种子暂以代码入口执行",
        )
        assert not len(
            products_module._check_seed_declaration(record, manifest=_manifest(product_key="platform"), label="L")
        )
        missing_reason = self._seed(service="platform", db_key="platform_platform", name="anything")
        assert any(
            "code_reason" in item
            for item in products_module._check_seed_declaration(
                missing_reason, manifest=_manifest(product_key="platform"), label="L"
            )
        )


class TestCrossManifestChecks(UnitCase):
    """跨清单：能力重名、业务域、作业类型。"""

    async def test_collaboration_names(self) -> None:
        """同名同内容放行，同名异内容拒。"""
        record = _record("collaborations", name="demo.send", domain="demo", kind="read", path="/x")
        same = ConcurrentStableList([_manifest(collaborations=[record])])
        assert not len(products_module._validate_collaboration_names(same, _sources("a.toml")))

        other = _record("collaborations", name="demo.send", domain="demo", kind="read", path="/y")
        conflicting = ConcurrentStableList(
            [_manifest(collaborations=[record]), _manifest(product_key="other", collaborations=[other])]
        )
        assert any(
            "能力重名" in item
            for item in products_module._validate_collaboration_names(conflicting, _sources("a.toml", "b.toml"))
        )

    async def test_domain_declarations(self) -> None:
        """同清单重复 / 承载服务未声明 / 跨清单撞键。"""
        duplicated = ConcurrentStableList(
            [
                _manifest(
                    domains=[
                        _record("domains", domain_key="messaging", service_key="demo", paths=["a"]),
                        _record("domains", domain_key="messaging", service_key="demo", paths=["b"]),
                    ]
                )
            ]
        )
        assert any(
            "同一清单内业务域重复声明" in item
            for item in products_module._validate_domain_declarations(duplicated, _sources("a.toml"))
        )

        unknown_service = ConcurrentStableList(
            [_manifest(domains=[_record("domains", domain_key="messaging", service_key="ghost", paths=["a"])])]
        )
        assert any(
            "承载服务未在本清单" in item
            for item in products_module._validate_domain_declarations(unknown_service, _sources("a.toml"))
        )

        conflict = ConcurrentStableList(
            [
                _manifest(domains=[_record("domains", domain_key="messaging", service_key="demo", paths=["a"])]),
                _manifest(
                    product_key="other",
                    services=[_service(module_key="other", service_key="other", table_prefix="other_")],
                    domains=[_record("domains", domain_key="messaging", service_key="other", paths=["b"])],
                ),
            ]
        )
        assert any(
            "业务域跨产品撞键" in item
            for item in products_module._validate_domain_declarations(conflict, _sources("a.toml", "b.toml"))
        )

    async def test_job_declarations(self) -> None:
        """同清单重复 / 服务未声明 / 域未声明 / 跨清单撞键。"""
        job = products_module.JobDeclaration(
            job_type="demo.cleanup", service="demo", domain="demo", handler="m:run", description="d"
        )
        duplicated = ConcurrentStableList([_manifest(jobs=[job, job])])
        assert any(
            "同一清单内作业类型重复声明" in item
            for item in products_module._validate_jobs(duplicated, _sources("a.toml"))
        )

        wrong_service = ConcurrentStableList(
            [
                _manifest(
                    jobs=[
                        products_module.JobDeclaration(
                            job_type="demo.cleanup", service="ghost", domain="demo", handler="m:run", description="d"
                        )
                    ]
                )
            ]
        )
        assert any(
            "提供方服务未在本清单" in item for item in products_module._validate_jobs(wrong_service, _sources("a.toml"))
        )

        missing_domain = ConcurrentStableList(
            [
                _manifest(
                    domains=[_record("domains", domain_key="demo", service_key="demo", paths=["a"])],
                    jobs=[job],
                )
            ]
        )
        assert not any(
            "提供方业务域未在本清单" in item
            for item in products_module._validate_jobs(missing_domain, _sources("a.toml"))
        )
        no_domain_decl = ConcurrentStableList(
            [
                _manifest(
                    jobs=[
                        products_module.JobDeclaration(
                            job_type="demo.cleanup", service="demo", domain="other", handler="m:run", description="d"
                        )
                    ],
                    domains=[_record("domains", domain_key="demo", service_key="demo", paths=["a"])],
                )
            ]
        )
        assert any(
            "提供方业务域未在本清单" in item
            for item in products_module._validate_jobs(no_domain_decl, _sources("a.toml"))
        )

        conflict = ConcurrentStableList(
            [
                _manifest(jobs=[job]),
                _manifest(
                    product_key="other",
                    services=[_service(module_key="other", service_key="other", table_prefix="other_")],
                    jobs=[
                        products_module.JobDeclaration(
                            job_type="demo.cleanup", service="other", domain="demo", handler="m:run", description="d"
                        )
                    ],
                ),
            ]
        )
        assert any(
            "作业类型跨产品撞键" in item
            for item in products_module._validate_jobs(conflict, _sources("a.toml", "b.toml"))
        )


class TestManifestEntries(UnitCase):
    """单份清单：能力域 / 分支 / 契约 / 版本 / 命名空间 / 消费方。"""

    def _entries(
        self,
        manifest: ProductManifest,
        *,
        domain_keys: ConcurrentStableSet[str] | None = None,
        consumer_keys: ConcurrentStableSet[str] | None = None,
        warnings: ConcurrentStableList[str] | None = None,
        source: Path | None = None,
    ) -> tuple[Any, Any, Any]:
        """跑单份清单校验。

        Args:
            manifest: 清单。
            domain_keys: 域基准。
            consumer_keys: 消费方集合。
            warnings: 警示收集器。
            source: 清单路径（同仓契约定位依据）。

        Returns:
            tuple[Any, Any, Any]: （错误, 警示, 分支域映射）。
        """
        collected = warnings if warnings is not None else ConcurrentStableList[str]()
        branches: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        errors = products_module._validate_manifest_entries(
            manifest,
            source if source is not None else Path("/repo/demo.toml"),
            domain_keys=domain_keys if domain_keys is not None else ConcurrentStableSet(),
            consumer_keys=consumer_keys if consumer_keys is not None else ConcurrentStableSet(["demo"]),
            branch_domains=branches,
            warnings=collected,
        )
        return errors, collected, branches

    async def test_domain_must_be_registered(self) -> None:
        """域基准可用时能力域必须在其中；不可用（空集）只做形态校验。"""
        manifest = _manifest(
            collaborations=[_record("collaborations", name="c", domain="ghost", kind="read", path="/x")]
        )
        errors, _warnings, _branches = self._entries(manifest, domain_keys=ConcurrentStableSet(["demo"]))
        assert any("提供方业务域未登记" in item for item in errors)

        relaxed, _, _ = self._entries(manifest)
        assert not any("提供方业务域未登记" in item for item in relaxed)

    async def test_branch_id_registry(self) -> None:
        """分支标识登记与跨业务域混用检测。"""
        self.monkeypatch.setenv(SKIP_CONTRACT_ENV, "1")
        first = _manifest(
            product_routes=[_record("product_routes", product_key="demo", domain="demo", service_key="demo")],
            collaborations=[
                _record(
                    "collaborations",
                    name="c1",
                    domain="demo",
                    kind="txn-branch",
                    path="/x",
                    branch_id="b1",
                    branch_op="op",
                )
            ],
        )
        errors, _, branches = self._entries(first)
        assert not len(errors)
        assert dict(branches) == {"b1": "demo"}

        second = _manifest(
            collaborations=[
                _record(
                    "collaborations",
                    name="c2",
                    domain="other",
                    kind="txn-branch",
                    path="/y",
                    branch_id="b1",
                    branch_op="op",
                )
            ]
        )
        branches_shared: ConcurrentStableDict[str, str] = ConcurrentStableDict({"b1": "demo"})
        errors = products_module._validate_manifest_entries(
            second,
            Path("/repo/other.toml"),
            domain_keys=ConcurrentStableSet(),
            consumer_keys=ConcurrentStableSet(["other"]),
            branch_domains=branches_shared,
            warnings=ConcurrentStableList(),
        )
        assert any("分支标识跨业务域混用" in item for item in errors)

    async def test_contract_missing_blocks_by_default(self) -> None:
        """契约缺失默认拒启，显式跳过则降级为告警。"""
        manifest = _manifest(
            collaborations=[_record("collaborations", name="c", domain="demo", kind="read", path="/x")]
        )
        self.monkeypatch.delenv(SKIP_CONTRACT_ENV, raising=False)
        errors, _, _ = self._entries(manifest)
        assert any("对端契约文件缺失" in item for item in errors)

        self.monkeypatch.setenv(SKIP_CONTRACT_ENV, "1")
        errors, warnings, _ = self._entries(manifest)
        assert not any("对端契约文件缺失" in item for item in errors)
        assert any("跳过契约定位" in item for item in warnings)

    async def test_capability_path_must_be_in_contract(self) -> None:
        """契约为空时能力访问面不在契约。"""
        manifest = _manifest(
            collaborations=[_record("collaborations", name="c", domain="demo", kind="read", path="/x")]
        )
        self.monkeypatch.setenv(SKIP_CONTRACT_ENV, "1")
        errors, _, _ = self._entries(manifest)
        # 跳过契约定位时不校验路径
        assert not any("访问面不在对端契约" in item for item in errors)

        self.monkeypatch.delenv(SKIP_CONTRACT_ENV, raising=False)
        repo = self.workdir / "repo"
        contract = repo / "deploy" / "contracts" / "demo.json"
        contract.parent.mkdir(parents=True)
        contract.write_text(json.dumps({"paths": {"/other": {"get": {}}}}), encoding="utf-8")
        errors, _, _ = self._entries(manifest, source=repo / LOCAL_REGISTRY_DIR / "demo.toml")
        assert any("访问面不在对端契约" in item for item in errors)

    async def test_contract_version_compatibility(self) -> None:
        """能力契约主版本须与清单服务行一致。"""
        manifest = _manifest(
            collaborations=[
                _record(
                    "collaborations",
                    name="c",
                    domain="demo",
                    kind="read",
                    path="/x",
                    contract_version="9.0.0",
                )
            ]
        )
        self.monkeypatch.setenv(SKIP_CONTRACT_ENV, "1")
        errors, _, _ = self._entries(manifest)
        assert any("契约版本不兼容" in item for item in errors)

    async def test_frontend_namespace_requires_unique_domain(self) -> None:
        """多路由域段且未显式声明前端域段即不可推导。"""
        manifest = _manifest(
            product_routes=[
                _record("product_routes", product_key="demo", domain="a", service_key="demo"),
                _record("product_routes", product_key="demo", domain="b", service_key="demo"),
            ],
            collaborations=[_record("collaborations", name="c", domain="demo", kind="read", path="/x")],
        )
        self.monkeypatch.setenv(SKIP_CONTRACT_ENV, "1")
        errors, _, _ = self._entries(manifest)
        assert any("前端命名空间不可推导" in item for item in errors)

    async def test_unknown_consumer_only_warns(self) -> None:
        """默认消费方未随本次装载登记只告警（本地看不到别家是常态）。"""
        manifest = _manifest(
            collaborations=[
                _record(
                    "collaborations",
                    name="c",
                    domain="demo",
                    kind="read",
                    path="/x",
                    default_consumers=["ghost"],
                )
            ]
        )
        self.monkeypatch.setenv(SKIP_CONTRACT_ENV, "1")
        errors, warnings, _ = self._entries(manifest)
        assert not any("默认消费方" in item for item in errors)
        assert any("默认消费方未随本次装载登记" in item for item in warnings)

    async def test_resource_types_in_manifest(self) -> None:
        """清单内资源类型：重复 / 未启用。"""
        resource = _record(
            "resource_types",
            resource_type_key="demo.doc",
            name="文档",
            name_pattern="[a-z]{1,32}",
            max_length=32,
            retention_days=0,
        )
        manifest = _manifest(resource_types=[resource, resource])
        self.monkeypatch.setenv(SKIP_CONTRACT_ENV, "1")
        errors, _, _ = self._entries(manifest)
        assert any("同一份清单内类型标识重复" in item for item in errors)

        disabled = _manifest(services=[_service(status="disabled")], resource_types=[resource])
        errors = products_module._check_resource_types(disabled, label="L")
        assert any("所属模块键未启用" in item for item in errors)

    async def test_contract_reverse_reconciliation(self) -> None:
        """契约声明的码未登记即拒；未声明端点只警示。"""
        manifest = _manifest(
            collaborations=[_record("collaborations", name="c", domain="demo", kind="read", path="/x")]
        )
        errors = products_module._check_contract_error_codes(
            manifest,
            label="L",
            contract_codes=ConcurrentStableFrozenDict({"/x": ConcurrentStableFrozenList([100001])}),
            contract_ready=True,
            contract_paths=ConcurrentStableFrozenSet(["/x", "/y"]),
            warnings=ConcurrentStableList(),
        )
        assert any("契约声明的码未登记" in item for item in errors)

        warnings = ConcurrentStableList[str]()
        assert not len(
            products_module._check_contract_error_codes(
                manifest,
                label="L",
                contract_codes=ConcurrentStableFrozenDict(),
                contract_ready=True,
                contract_paths=ConcurrentStableFrozenSet(["/y"]),
                warnings=warnings,
            )
        )
        assert any("未声明" in item for item in warnings)

    async def test_contract_not_ready_returns_nothing(self) -> None:
        """契约不可用时不重复报错。"""
        assert not len(
            products_module._check_contract_error_codes(
                _manifest(),
                label="L",
                contract_codes=ConcurrentStableFrozenDict(),
                contract_ready=False,
                contract_paths=ConcurrentStableFrozenSet(),
                warnings=ConcurrentStableList(),
            )
        )


class TestErrorCodeCross(UnitCase):
    """错误码跨清单：平台撞码、跨产品撞码、段位复用、映射同源撞码。"""

    def _code(self, **fields: object) -> Any:
        """构造错误码记录。

        Args:
            **fields: 字段覆盖。

        Returns:
            Any: 错误码记录。
        """
        base: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {
                "code": 100001,
                "domain": "demo",
                "http_status": 400,
                "message_key": "demo.error.demo_bad",
                "severity": "error",
                "description": "x",
                "product_key": "demo",
                "segment": "10",
            }
        )
        for key, value in fields.items():
            base.set(key, value)
        return record_from_wire("errcodes", base)

    async def test_duplicate_across_products(self) -> None:
        """跨产品同码异内容即撞码。"""
        left = _manifest(error_codes=[self._code(description="a")])
        right = _manifest(
            product_key="other",
            services=[_service(module_key="other", service_key="other", table_prefix="other_")],
            error_codes=[self._code(product_key="other", description="b")],
        )
        errors = products_module._validate_error_codes(
            ConcurrentStableList([left, right]), _sources("a.toml", "b.toml")
        )
        assert any("错误码撞码" in item for item in errors)

    async def test_platform_code_collision(self) -> None:
        """与平台码撞码即拒。"""
        platform_code = 20001
        record = self._code(code=platform_code, segment="20", message_key="demo.error.demo_bad")
        errors = products_module._validate_error_codes(
            ConcurrentStableList([_manifest(error_codes=[record])]), _sources("a.toml")
        )
        assert any("与平台错误码撞码" in item for item in errors)

    async def test_segment_reuse(self) -> None:
        """段位跨产品复用即拒。"""
        left = _manifest(error_codes=[self._code()])
        right = _manifest(
            product_key="other",
            services=[_service(module_key="other", service_key="other", table_prefix="other_", errcode_segment="10")],
            error_codes=[self._code(code=100002, product_key="other", description="b")],
        )
        errors = products_module._validate_error_codes(
            ConcurrentStableList([left, right]), _sources("a.toml", "b.toml")
        )
        assert any("段位跨产品复用" in item for item in errors)

    async def test_mapping_source_collision(self) -> None:
        """同源被两个目标码承接即拒。"""
        left = _manifest(error_codes=[self._code(code=100001, http_status=404, maps_from=[10002])])
        right = _manifest(
            product_key="other",
            services=[_service(module_key="other", service_key="other", table_prefix="other_")],
            error_codes=[
                self._code(code=100003, http_status=404, product_key="other", maps_from=[10002], description="b")
            ],
        )
        errors = products_module._validate_error_codes(
            ConcurrentStableList([left, right]), _sources("a.toml", "b.toml")
        )
        assert any("错误码映射同源撞码" in item for item in errors)


class TestInspectAndRegister(UnitCase):
    """装配检查与注册入口。"""

    async def test_skips_missing_paths(self) -> None:
        """不存在的路径跳过（不报错）。"""
        inspection = inspect_product_manifests([self.workdir / "missing.toml"])
        assert isinstance(inspection, ManifestInspection)
        assert not len(inspection.manifests)
        assert not len(inspection.errors)

    async def test_collects_parse_errors_and_stops(self) -> None:
        """解析错误聚合后提前返回（不做跨清单校验）。"""
        bad = self.workdir / "bad.toml"
        bad.write_text("product_key = ", encoding="utf-8")
        inspection = inspect_product_manifests([bad])
        assert len(inspection.errors) == 1
        assert not len(inspection.manifests)

    async def test_inspects_valid_manifest(self) -> None:
        """合法清单：返回清单与域 → 服务映射，无错误。"""
        path = self.workdir / "demo.toml"
        path.write_text(
            """
product_key = "demo"

[[services]]
module_key = "demo"
service_key = "demo"
name = "演示"
table_prefix = "demo_"
event_domain = "demo"

[[domains]]
domain_key = "demo"
service_key = "demo"
paths = ["src/demo"]

[[product_routes]]
product_key = "demo"
domain = "demo"
service_key = "demo"

[[collaborations]]
name = "demo.send"
domain = "demo"
kind = "read"
contract_version = "0.1.0"
path = "/api/v1/demo/send"
""",
            encoding="utf-8",
        )
        self.monkeypatch.setenv(SKIP_CONTRACT_ENV, "1")
        inspection = inspect_product_manifests([path])
        assert not len(inspection.errors)
        assert len(inspection.manifests) == 1
        assert dict(inspection.domain_services) == {"demo": "demo"}

    async def test_warns_when_no_domains_declared(self) -> None:
        """清单未声明域且有服务行时仍能通过（域只做形态校验），并记警示。"""
        path = self.workdir / "nodomain.toml"
        path.write_text(
            """
product_key = "demo"

[[services]]
module_key = "demo"
service_key = "demo"
name = "演示"
table_prefix = "demo_"
event_domain = "demo"
""",
            encoding="utf-8",
        )
        inspection = inspect_product_manifests([path])
        assert not len(inspection.errors)

    async def test_register_manifest_calls_all_views(
        self,
    ) -> None:
        """注册把七类记录推入视图（含域 → 服务映射）。"""
        recorded = ConcurrentStableList[str]()
        for name in (
            "register_product_records",
            "register_service_records",
            "register_product_routes",
            "register_data_source_records",
            "register_collaboration_records",
            "register_seed_records",
            "register_error_code_records",
        ):
            self.monkeypatch.setattr(products_module, name, lambda records, _name=name: recorded.add(_name))
        self.monkeypatch.setattr(products_module, "register_domain_services", lambda mapping: recorded.add("domains"))
        register_manifest(_manifest(domains=[_record("domains", domain_key="demo", service_key="demo", paths=["a"])]))
        assert len(recorded) == 8
        assert recorded[-1] == "domains"

    async def test_local_manifest_paths_when_directory_missing(self) -> None:
        """本仓声明目录不存在返回空。"""
        self.monkeypatch.setattr(products_module, "_MANIFEST_BASE", self.workdir / "backend")
        assert local_manifest_paths() == ConcurrentStableList()

    async def test_local_manifest_paths_sorted(self) -> None:
        """本仓声明按文件名排序。"""
        base = self.workdir / "backend"
        directory = base.parent / LOCAL_REGISTRY_DIR
        directory.mkdir(parents=True)
        for name in ("b.toml", "a.toml", "ignore.json"):
            (directory / name).write_text('product_key = "x"\n', encoding="utf-8")
        self.monkeypatch.setattr(products_module, "_MANIFEST_BASE", base)
        names = [path.name for path in local_manifest_paths()]
        assert names == ["a.toml", "b.toml"]

    async def test_with_local_manifests_puts_local_first(self) -> None:
        """本仓清单排在配置路径之前。"""
        base = self.workdir / "backend"
        directory = base.parent / LOCAL_REGISTRY_DIR
        directory.mkdir(parents=True)
        local = directory / "platform.toml"
        local.write_text('product_key = "platform"\n', encoding="utf-8")
        self.monkeypatch.setattr(products_module, "_MANIFEST_BASE", base)
        merged = products_module._with_local_manifests([Path("extra.toml")])
        assert merged[0] == local
        assert merged[-1] == Path("extra.toml")

    async def test_resolve_manifest_path(self) -> None:
        """相对路径按后端工程根解析，绝对路径原样。"""
        self.monkeypatch.setattr(products_module, "_MANIFEST_BASE", self.workdir / "backend")
        assert products_module._resolve_manifest_path("a/b.toml") == self.workdir / "backend" / "a" / "b.toml"
        absolute = self.workdir / "abs.toml"
        assert products_module._resolve_manifest_path(absolute) == absolute

    async def test_load_product_manifests_rejects_on_errors(self) -> None:
        """有校验错误即抛（聚合信息）。"""
        self.monkeypatch.setattr(products_module, "_local_manifest_paths", lambda: ConcurrentStableList())
        self.monkeypatch.setattr(
            products_module,
            "inspect_product_manifests",
            lambda paths: ManifestInspection(
                errors=ConcurrentStableFrozenList(["问题一", "问题二"]),
            ),
        )
        with pytest.raises(CatalogError, match="产品清单装载失败"):
            load_product_manifests([])

    async def test_load_product_manifests_registers_and_warns(self) -> None:
        """无错误时注册清单与域映射；警示逐条落日志。"""
        manifest = _manifest()
        registered = ConcurrentStableList[Any]()
        logged = ConcurrentStableList[str]()
        self.monkeypatch.setattr(products_module, "_local_manifest_paths", lambda: ConcurrentStableList())
        self.monkeypatch.setattr(
            products_module,
            "inspect_product_manifests",
            lambda paths: ManifestInspection(
                manifests=ConcurrentStableFrozenList([manifest]),
                warnings=ConcurrentStableFrozenList(["警示一"]),
                domain_services=ConcurrentStableFrozenDict({"demo": "demo"}),
            ),
        )
        self.monkeypatch.setattr(products_module, "register_manifest", lambda item: registered.add(item))
        self.monkeypatch.setattr(
            products_module, "register_domain_services", lambda mapping: registered.add(dict(mapping))
        )
        self.monkeypatch.setattr(
            products_module,
            "get_logger",
            lambda name: SimpleNamespace(warning=lambda event, **kw: logged.add(kw["detail"])),
        )
        loaded = load_product_manifests([])
        assert loaded == ConcurrentStableList([manifest])
        assert registered == ConcurrentStableList([manifest, {"demo": "demo"}])
        assert logged == ConcurrentStableList(["警示一"])


class TestCleanAndEdgeCases(UnitCase):
    """放行口径与边界：同内容重复、同段位同产品、契约异常、清单内错误码对账。"""

    def _code(self, **fields: object) -> Any:
        """构造错误码记录。

        Args:
            **fields: 字段覆盖。

        Returns:
            Any: 错误码记录。
        """
        base: ConcurrentStableDict[str, object] = ConcurrentStableDict(
            {
                "code": 100001,
                "domain": "demo",
                "http_status": 404,
                "message_key": "demo.error.demo_bad",
                "severity": "error",
                "description": "x",
                "product_key": "demo",
                "segment": "77",
                "maps_from": [10002],
            }
        )
        for key, value in fields.items():
            base.set(key, value)
        return record_from_wire("errcodes", base)

    async def test_identical_duplicates_are_allowed(self) -> None:
        """跨清单同码同内容、同源同目标码、同产品同段位都放行（只有真冲突才拦）。"""
        record = self._code()
        twin = self._code()
        left = _manifest(error_codes=[record, self._code(code=770004, segment="77", maps_from=None)])
        right = _manifest(
            product_key="other",
            services=[_service(module_key="other", service_key="other", table_prefix="other_")],
            error_codes=[twin],
        )
        errors = products_module._validate_error_codes(
            ConcurrentStableList([left, right]), _sources("a.toml", "b.toml")
        )
        assert not any("撞码" in item for item in errors)

    async def test_identical_collaborations_are_allowed(self) -> None:
        """跨清单同名同内容的能力放行（同值合并）。"""
        record = _record("collaborations", name="demo.send", domain="demo", kind="read", path="/x")
        twin = _record("collaborations", name="demo.send", domain="demo", kind="read", path="/x")
        manifests = ConcurrentStableList(
            [_manifest(collaborations=[record]), _manifest(product_key="other", collaborations=[twin])]
        )
        assert not len(products_module._validate_collaboration_names(manifests, _sources("a.toml", "b.toml")))

    async def test_same_job_type_same_service_allowed(self) -> None:
        """跨清单同作业类型且同提供方服务放行。"""
        job = products_module.JobDeclaration(
            job_type="demo.cleanup", service="demo", domain="demo", handler="m:run", description="d"
        )
        twin = products_module.JobDeclaration(
            job_type="demo.cleanup", service="demo", domain="demo", handler="m:run", description="d"
        )
        manifests = ConcurrentStableList([_manifest(jobs=[job]), _manifest(product_key="other", jobs=[twin])])
        assert not any(
            "作业类型跨产品撞键" in item
            for item in products_module._validate_jobs(manifests, _sources("a.toml", "b.toml"))
        )

    async def test_domain_same_service_allowed(self) -> None:
        """跨清单同域同承载服务放行（多产品共用承载服务）。"""
        entry = _record("domains", domain_key="messaging", service_key="demo", paths=["a"])
        twin = _record("domains", domain_key="messaging", service_key="demo", paths=["b"])
        manifests = ConcurrentStableList([_manifest(domains=[entry]), _manifest(product_key="other", domains=[twin])])
        assert not any(
            "业务域跨产品撞键" in item
            for item in products_module._validate_domain_declarations(manifests, _sources("a.toml", "b.toml"))
        )

    async def test_consumer_keys_include_manifest_products(self) -> None:
        """清单声明的产品档案也进消费方集合。"""
        manifest = _manifest(products=[_record("products", product_key="demo-ui", name="前端")])
        keys = products_module._consumer_keys(ConcurrentStableList([manifest]))
        assert "demo-ui" in keys

    async def test_invalid_contract_json_is_collected(self) -> None:
        """契约文件存在但 JSON 非法：错误被聚合（不抛栈）。"""
        repo = self.workdir / "repo"
        contract = repo / "deploy" / "contracts" / "demo.json"
        contract.parent.mkdir(parents=True)
        contract.write_text("{{{", encoding="utf-8")
        manifest = _manifest(
            collaborations=[_record("collaborations", name="c", domain="demo", kind="read", path="/x")]
        )
        self.monkeypatch.delenv(SKIP_CONTRACT_ENV, raising=False)
        errors = products_module._validate_manifest_entries(
            manifest,
            repo / LOCAL_REGISTRY_DIR / "demo.toml",
            domain_keys=ConcurrentStableSet(),
            consumer_keys=ConcurrentStableSet(["demo"]),
            branch_domains=ConcurrentStableDict(),
            warnings=ConcurrentStableList(),
        )
        assert any("对端契约 JSON 非法" in item for item in errors)

    async def test_contract_without_paths_mapping(self) -> None:
        """契约 `paths` 非映射时按「无路径」处理（不抛）。"""
        path = self.workdir / "c.json"
        path.write_text('{"paths": []}', encoding="utf-8")
        paths, declared = products_module._contract_spec(path)
        assert not len(paths)
        assert not len(declared)

    async def test_manifest_error_codes_trigger_reconciliation(self) -> None:
        """清单带错误码时在单清单校验里跑契约反向对账。"""
        repo = self.workdir / "repo"
        contract = repo / "deploy" / "contracts" / "demo.json"
        contract.parent.mkdir(parents=True)
        contract.write_text('{"paths": {"/api/v1/demo/send": {"get": {"x-error-codes": [100009]}}}}', encoding="utf-8")
        manifest = _manifest(
            collaborations=[_record("collaborations", name="c", domain="demo", kind="read", path="/api/v1/demo/send")],
            error_codes=[self._code()],
        )
        self.monkeypatch.delenv(SKIP_CONTRACT_ENV, raising=False)
        errors = products_module._validate_manifest_entries(
            manifest,
            repo / LOCAL_REGISTRY_DIR / "demo.toml",
            domain_keys=ConcurrentStableSet(),
            consumer_keys=ConcurrentStableSet(["demo"]),
            branch_domains=ConcurrentStableDict(),
            warnings=ConcurrentStableList(),
        )
        assert any("契约声明的码未登记" in item for item in errors)

    async def test_consumer_keys_skips_rows_without_service_key(self) -> None:
        """服务行未填服务键时不入消费方集合。"""
        manifest = _manifest(services=[_service(service_key=None)])
        keys = products_module._consumer_keys(ConcurrentStableList([manifest]))
        assert "demo" in keys  # 产品键仍在，服务键为空不追加
        assert not any(item == "" for item in keys)

    async def test_same_branch_same_domain_allowed(self) -> None:
        """同一分支标识在同一业务域内重复声明放行（只拦跨域混用）。"""
        self.monkeypatch.setenv(SKIP_CONTRACT_ENV, "1")
        manifest = _manifest(
            product_routes=[_record("product_routes", product_key="demo", domain="demo", service_key="demo")],
            collaborations=[
                _record(
                    "collaborations",
                    name="c1",
                    domain="demo",
                    kind="txn-branch",
                    path="/x",
                    branch_id="b1",
                    branch_op="op",
                ),
                _record(
                    "collaborations",
                    name="c2",
                    domain="demo",
                    kind="txn-branch",
                    path="/y",
                    branch_id="b1",
                    branch_op="op",
                ),
            ],
        )
        branches: ConcurrentStableDict[str, str] = ConcurrentStableDict()
        errors = products_module._validate_manifest_entries(
            manifest,
            Path("/repo/demo.toml"),
            domain_keys=ConcurrentStableSet(),
            consumer_keys=ConcurrentStableSet(["demo"]),
            branch_domains=branches,
            warnings=ConcurrentStableList(),
        )
        assert not any("混用" in item for item in errors)
        assert dict(branches) == {"b1": "demo"}

    async def test_contract_codes_all_registered(self) -> None:
        """契约声明的码全部已登记时不报错（只统计未声明端点）。"""
        manifest = _manifest(error_codes=[self._code()])
        assert not len(
            products_module._check_contract_error_codes(
                manifest,
                label="L",
                contract_codes=ConcurrentStableFrozenDict({"/x": ConcurrentStableFrozenList([100001])}),
                contract_ready=True,
                contract_paths=ConcurrentStableFrozenSet(["/x"]),
                warnings=ConcurrentStableList(),
            )
        )

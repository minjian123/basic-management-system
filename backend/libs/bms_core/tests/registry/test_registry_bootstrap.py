"""注册表启动装配与投影（Kiwi 2644）：清单定位、上报与快照拉取、整表重建、form_key 清单校验。

为什么这层要测：注册是「产品自持声明 → 平台权威落地 → 各进程投影」的唯一通道，这里错一处就是全系统级别的偏差：
① 投影用**整表重建**而不是逐条增量——逐条增量遇到「同键换内容」会被视图层的安全口径拦下，
   投影直接失败（启动即拒）；写成增量就会在声明演进时炸；
② 常量键（平台内建产品 / 服务行 / 种子）必须**跳过登记**，否则代码常量与注册表两份事实源互相覆盖；
③ 退役项必须排除，但**停用项要保留**（作用域资源类型要区分「未注册」与「已停用」，失败码不同）；
④ 启动期任一步失败都要**抛出转拒启**，断链不能留到运行期。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.boundary.domains import DomainEntry
from bms_core.collaboration.usage import CapabilityUsage
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.core.exceptions import CatalogError
from bms_core.registry import boot as boot_module
from bms_core.registry import projection as projection_module
from bms_core.registry import remote as remote_module
from bms_core.registry.boot import bootstrap_declarations
from bms_core.registry.declarations import DECLARATION_KINDS, RegistrySnapshot, declaration_key
from bms_core.registry.forms import (
    FORM_CATALOG,
    FORM_KEY_PATTERN,
    FormKind,
    FormRecord,
    FormRegistry,
    FormStatus,
    merge_form_records,
)
from bms_core.registry.projection import project_registry
from bms_core.registry.remote import (
    DECLARATIONS_PATH,
    SNAPSHOT_PATH,
    apply_snapshot,
    fetch_declarations,
    report_declarations,
    snapshot_from_wire,
)
from bms_core.servicecall.base import ServiceRequest
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2644)


class _Response:
    """服务调用响应替身。"""

    def __init__(self, status_code: int = 200, body: object = None) -> None:
        """初始化。

        Args:
            status_code: HTTP 状态。
            body: 响应体。
        """
        self.status_code = status_code
        self._body = body

    def payload(self) -> object:
        """返回响应体。

        Returns:
            object: 响应体。
        """
        return self._body


class _Client:
    """服务间客户端替身（记录请求，按序返回预置响应）。"""

    def __init__(self, *responses: _Response) -> None:
        """初始化。

        Args:
            *responses: 预置响应（按序消费）。
        """
        self.responses = ConcurrentStableList(responses)
        self.requests = ConcurrentStableList[ServiceRequest]()
        self.cursor = 0

    async def call(self, request: ServiceRequest) -> _Response:
        """记录请求并返回下一条预置响应。

        Args:
            request: 服务调用请求。

        Returns:
            _Response: 预置响应。
        """
        self.requests.add(request)
        response = self.responses[self.cursor]
        self.cursor += 1
        return response


class _Recorder:
    """登记 / 复位函数替身集合（记录调用序与入参）。"""

    RESETTERS = (
        "reset_product_records",
        "reset_service_records",
        "reset_product_routes",
        "reset_data_source_records",
        "reset_collaboration_records",
        "reset_seed_records",
        "reset_error_code_records",
        "reset_capability_usages",
        "reset_scope_resource_types",
    )
    REGISTRARS = (
        "register_product_records",
        "register_service_records",
        "register_product_routes",
        "register_data_source_records",
        "register_collaboration_records",
        "register_seed_records",
        "register_error_code_records",
    )

    def __init__(self) -> None:
        """初始化调用记录表。"""
        self.calls = ConcurrentStableList[tuple[str, Any]]()

    def _reset(self, name: str) -> Any:
        """构造复位替身。

        Args:
            name: 函数名。

        Returns:
            Any: 替身函数。
        """

        def _fn() -> None:
            """记录复位调用。"""
            self.calls.add((name, None))

        return _fn

    def _register(self, name: str) -> Any:
        """构造登记替身。

        Args:
            name: 函数名。

        Returns:
            Any: 替身函数。
        """

        def _fn(records: Any) -> None:
            """记录登记调用与入参。

            Args:
                records: 记录序列。
            """
            self.calls.add((name, ConcurrentStableList(records)))

        return _fn

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """把全部替身装到投影模块上。

        Args:
            monkeypatch: 打桩器。
        """
        for name in self.RESETTERS:
            monkeypatch.setattr(projection_module, name, self._reset(name))
        for name in self.REGISTRARS:
            monkeypatch.setattr(projection_module, name, self._register(name))

    def names(self) -> ConcurrentStableList[str]:
        """取调用序（函数名）。

        Returns:
            ConcurrentStableList[str]: 函数名序列。
        """
        return ConcurrentStableList(name for name, _args in self.calls)

    def payload_of(self, name: str) -> Any:
        """取某函数最后一次调用的入参。

        Args:
            name: 函数名。

        Returns:
            Any: 入参（复位函数为 None）。
        """
        result: Any = None
        for called, args in self.calls:
            if called == name:
                result = args
        return result


def _snapshot(
    *,
    records: ConcurrentStableDict[str, ConcurrentStableList[Any]] | None = None,
    retired: ConcurrentStableDict[str, ConcurrentStableSet[str]] | None = None,
    owners: ConcurrentStableDict[str, ConcurrentStableDict[str, str]] | None = None,
) -> RegistrySnapshot:
    """构造注册表快照。

    Args:
        records: 各类记录。
        retired: 退役标记。
        owners: 声明方。

    Returns:
        RegistrySnapshot: 快照。
    """
    return RegistrySnapshot(
        records=records if records is not None else ConcurrentStableDict(),
        retired=retired if retired is not None else ConcurrentStableDict(),
        owners=owners if owners is not None else ConcurrentStableDict(),
    )


def _kind_records(**kinds: Any) -> ConcurrentStableDict[str, ConcurrentStableList[Any]]:
    """按类别构造记录表。

    Args:
        **kinds: 类别 → 记录序列。

    Returns:
        ConcurrentStableDict[str, ConcurrentStableList[Any]]: 记录表。
    """
    table: ConcurrentStableDict[str, ConcurrentStableList[Any]] = ConcurrentStableDict()
    for kind, items in kinds.items():
        table.set(kind, ConcurrentStableList(items))
    return table


class TestFormCatalog(UnitCase):
    """form_key 清单：内置清单口径、合并顺序、查询与离线校验。"""

    async def test_builtin_catalog_is_consistent(self) -> None:
        """内置清单校验通过，且每条都显式声明类型与数据源标识。"""
        registry = FormRegistry()
        assert not len(registry.validate())
        assert all(record.kind == FormKind.DICT.value for record in FORM_CATALOG)
        assert all(record.status == FormStatus.ENABLED.value for record in FORM_CATALOG)
        assert all(record.data_source_key for record in FORM_CATALOG)

    async def test_merge_keeps_order(self) -> None:
        """合并顺序：构建期清单在前、注入记录在后；默认注入为空。"""
        injected = ConcurrentStableList(
            [FormRecord(form_key="demo", table="demo_t", name="演示", data_source_key="demo")]
        )
        merged = merge_form_records(FORM_CATALOG, injected)
        assert len(merged) == len(FORM_CATALOG) + 1
        assert merged[-1].form_key == "demo"
        assert len(merge_form_records()) == len(FORM_CATALOG)

    async def test_registry_lookup(self) -> None:
        """按标识与表名查询；取不到返回 None；副本与键集合不共享内部状态。"""
        registry = FormRegistry()
        first = FORM_CATALOG[0]
        assert registry.get(first.form_key) is first
        assert registry.get("nope") is None
        assert registry.by_table(first.table) is first
        assert registry.by_table("nope") is None
        # `keys()` 返回基座集合类（插入序），不是 dict.keys()
        assert first.form_key in registry.keys()  # noqa: SIM118
        copied = registry.catalog_records()
        copied.clear()
        assert len(registry.catalog_records()) == len(FORM_CATALOG)

    async def test_validation_reports_every_problem(self) -> None:
        """离线校验逐类报问题：格式 / 重复 / 缺名 / 取值 / 数据源标识。"""
        records = ConcurrentStableList(
            [
                FormRecord(form_key="Bad-Key", table="t1", name="", kind="weird", status="weird"),
                FormRecord(form_key="dup", table="t2", name="甲", data_source_key="ok"),
                FormRecord(form_key="dup", table="t2", name="乙", data_source_key="ok"),
                FormRecord(form_key="3bad", table="Bad Table", name="丙", data_source_key="1bad"),
            ]
        )
        issues = FormRegistry(records).validate()
        text = "\n".join(issues)
        assert "表单标识格式非法" in text
        assert "表单标识重复" in text
        assert "表名格式非法" in text
        assert "表名重复登记" in text
        assert "名称缺失" in text
        assert "类型取值非法" in text
        assert "状态取值非法" in text
        assert "数据源标识格式非法" in text

    async def test_validation_flags_missing_data_source(self) -> None:
        """数据源标识缺失单独报（多对一映射缺了会让通用页面路由解析不到）。"""
        records = ConcurrentStableList([FormRecord(form_key="ok", table="ok_t", name="甲")])
        issues = FormRegistry(records).validate()
        assert any("数据源标识缺失" in item for item in issues)

    async def test_pattern_constant_matches_rules(self) -> None:
        """对外暴露的格式常量与实际校验同源。"""
        assert FORM_KEY_PATTERN == "^[a-z][a-z0-9_]*$"
        assert not FormRegistry(
            ConcurrentStableList([FormRecord(form_key="ok_1", table="ok_t", name="甲", data_source_key="ok")])
        ).validate()


class TestProjection(UnitCase):
    """投影：先复位再登记的整表重建、常量跳过、退役排除、停用保留。"""

    def _install(self) -> _Recorder:
        """装投影替身。

        Returns:
            _Recorder: 记录器。
        """
        recorder = _Recorder()
        recorder.install(cast("Any", self.monkeypatch))
        self.monkeypatch.setattr(projection_module, "register_capability_usages", self._usage_recorder(recorder))
        self.monkeypatch.setattr(projection_module, "register_scope_resource_types", self._scope_recorder(recorder))
        self.monkeypatch.setattr(
            "bms_core.services.module_registry.reset_domain_services", self._domain_reset(recorder)
        )
        self.monkeypatch.setattr(
            "bms_core.services.module_registry.register_domain_services", self._domain_register(recorder)
        )
        return recorder

    def _usage_recorder(self, recorder: _Recorder) -> Any:
        """构造使用声明的登记替身。

        Args:
            recorder: 记录器。

        Returns:
            Any: 替身函数。
        """

        def _fn(declarer: str, usages: Any) -> None:
            """记录声明方与声明列表。

            Args:
                declarer: 声明方。
                usages: 声明列表。
            """
            recorder.calls.add(("register_capability_usages", (declarer, ConcurrentStableList(usages))))

        return _fn

    def _scope_recorder(self, recorder: _Recorder) -> Any:
        """构造作用域资源类型的登记替身。

        Args:
            recorder: 记录器。

        Returns:
            Any: 替身函数。
        """

        def _fn(records: Any) -> None:
            """记录登记入参。

            Args:
                records: 记录序列。
            """
            recorder.calls.add(("register_scope_resource_types", ConcurrentStableList(records)))

        return _fn

    def _domain_reset(self, recorder: _Recorder) -> Any:
        """构造业务域复位替身。

        Args:
            recorder: 记录器。

        Returns:
            Any: 替身函数。
        """

        def _fn() -> None:
            """记录复位调用。"""
            recorder.calls.add(("reset_domain_services", None))

        return _fn

    def _domain_register(self, recorder: _Recorder) -> Any:
        """构造业务域登记替身。

        Args:
            recorder: 记录器。

        Returns:
            Any: 替身函数。
        """

        def _fn(mapping: Any) -> None:
            """记录映射。

            Args:
                mapping: 域 → 服务映射。
            """
            recorder.calls.add(("register_domain_services", ConcurrentStableDict(mapping)))

        return _fn

    async def test_empty_snapshot_only_resets(self) -> None:
        """空快照：九类视图全部复位，登记收到空列表。"""
        recorder = self._install()
        project_registry(_snapshot())
        names = recorder.names()
        for reset in _Recorder.RESETTERS:
            assert reset in names
        assert recorder.payload_of("register_product_records") == ConcurrentStableList()
        # 复位必须早于登记
        assert names.index("reset_product_records") < names.index("register_product_records")

    async def test_constant_keys_are_skipped(self) -> None:
        """代码常量已承载的产品键不重复登记（避免两份事实源互相覆盖）。"""
        recorder = self._install()
        constant = cast("Any", projection_module._constant_product_keys())
        taken = cast("Any", projection_module.PRODUCT_CATALOG)[0].product_key
        kept = SimpleNamespace(product_key="zz_new_product")
        project_registry(_snapshot(records=_kind_records(products=[SimpleNamespace(product_key=taken), kept])))
        assert constant is not None
        registered = cast("Any", recorder.payload_of("register_product_records"))
        assert [item.product_key for item in registered] == ["zz_new_product"]

    async def test_retired_records_are_excluded(self) -> None:
        """退役项不进视图（本次全量未声明即退役）。"""
        recorder = self._install()
        live = SimpleNamespace(domain="msg", route="/api/v1/msg/orders")
        retired = SimpleNamespace(domain="erp", route="/api/v1/erp/orders")
        key = declaration_key("product_routes", retired)
        project_registry(
            _snapshot(
                records=_kind_records(product_routes=[live, retired]),
                retired=ConcurrentStableDict({"product_routes": ConcurrentStableSet([key])}),
            )
        )
        registered = cast("Any", recorder.payload_of("register_product_routes"))
        assert [item.domain for item in registered] == ["msg"]

    async def test_disabled_records_are_kept(self) -> None:
        """停用项保留：作用域校验要区分「未注册」与「已停用」。"""
        recorder = self._install()
        disabled = SimpleNamespace(resource_type_key="demo.doc", status="disabled")
        project_registry(_snapshot(records=_kind_records(resource_types=[disabled])))
        assert [
            item.resource_type_key for item in cast("Any", recorder.payload_of("register_scope_resource_types"))
        ] == ["demo.doc"]

    async def test_usages_grouped_by_declarer(self) -> None:
        """使用声明按声明方分组登记，无声明方与非声明对象都跳过。"""
        recorder = self._install()
        project_registry(
            _snapshot(
                records=_kind_records(
                    usages=[
                        CapabilityUsage(name="a"),
                        CapabilityUsage(name="b"),
                        # 有业务键声明方为空：跳过（无声明方的使用声明无从归属）
                        CapabilityUsage(name="orphan"),
                        # 形态不合法的脏记录：按对象类型跳过（取键仍需 name 字段）
                        SimpleNamespace(name="dirty"),
                    ]
                ),
                owners=ConcurrentStableDict({"usages": ConcurrentStableDict({"a": "mdm", "b": "mdm", "dirty": "mdm"})}),
            )
        )
        calls = [args for name, args in recorder.calls if name == "register_capability_usages"]
        assert len(calls) == 1
        declarer, usages = calls[0]
        assert declarer == "mdm"
        assert [usage.name for usage in usages] == ["a", "b"]

    async def test_domains_projection_skips_dirty_and_retired(self) -> None:
        """业务域：脏数据（非域对象）先跳过再取键，退役项排除，有映射才登记。"""
        recorder = self._install()
        live = DomainEntry(domain_key="messaging", service_key="msg")
        retired = DomainEntry(domain_key="erp", service_key="erp")
        project_registry(
            _snapshot(
                records=_kind_records(domains=[live, object(), retired]),
                retired=ConcurrentStableDict({"domains": ConcurrentStableSet([declaration_key("domains", retired)])}),
            )
        )
        mapping = cast("Any", recorder.payload_of("register_domain_services"))
        assert dict(mapping) == {"messaging": "msg"}

    async def test_domains_without_valid_entries_are_not_registered(self) -> None:
        """全是脏数据时不登记（不写空映射，避免把真实映射清成空）。"""
        recorder = self._install()
        project_registry(_snapshot(records=_kind_records(domains=[object()])))
        assert recorder.payload_of("register_domain_services") is None
        assert "reset_domain_services" in recorder.names()


class TestRemote(UnitCase):
    """远端：上报回执、快照还原与拉取失败。"""

    async def test_report_success(self) -> None:
        """2xx 且 data 为对象即返回回执，警示逐条记日志。"""
        client = _Client(
            _Response(200, {"code": 0, "data": {"products": 1, "warnings": ["撞键：x"]}}),
        )
        result = await report_declarations(
            cast("Any", client), product_key="demo", service_key="identity", manifest_text="[x]"
        )
        assert result.get("products") == 1
        sent = client.requests[0]
        assert (sent.service, sent.method, sent.path) == ("platform", "PUT", DECLARATIONS_PATH)
        assert cast("Any", sent.json_body)["manifest_toml"] == "[x]"

    async def test_report_rejects_non_2xx(self) -> None:
        """非 2xx 即拒（平台拒收含校验 / 撞键明细）。"""
        client = _Client(_Response(409, {"code": 10003}))
        with pytest.raises(CatalogError, match="声明上报失败（409）"):
            await report_declarations(cast("Any", client), product_key="d", service_key="s", manifest_text="")

    async def test_report_rejects_bad_body(self) -> None:
        """响应体非对象或 data 非对象都拒（不让空回执冒充成功）。"""
        for body in (None, [], {"code": 0, "data": []}):
            client = _Client(_Response(200, body))
            with pytest.raises(CatalogError, match="声明上报响应非法"):
                await report_declarations(cast("Any", client), product_key="d", service_key="s", manifest_text="")

    def _wire(self) -> Any:
        """构造一份合法的快照响应体（十类各一行；内建 dict，与 JSON 解析产物同形）。

        Returns:
            Any: 响应体。
        """
        return {
            "snapshot_version": 1,
            "declarations": {kind: [{"product_key": "demo"}] for kind in DECLARATION_KINDS},
        }

    async def test_snapshot_from_wire(self) -> None:
        """快照还原：十类齐备，每类一行，声明方按行取。"""
        self.monkeypatch.setattr(remote_module, "record_from_wire", lambda kind, data: SimpleNamespace(kind=kind))
        self.monkeypatch.setattr(remote_module, "declaration_key", lambda kind, record: f"{kind}:key")
        self.monkeypatch.setattr(remote_module, "content_hash_of", lambda kind, record: "h")
        snapshot = await snapshot_from_wire(cast("Any", self._wire()))
        for kind in DECLARATION_KINDS:
            assert len(snapshot.of(kind)) == 1
            assert snapshot.owner_of(kind, f"{kind}:key") == "demo"
            assert snapshot.hash_of(kind, f"{kind}:key") == "h"

    async def test_snapshot_from_wire_rejects_bad_shapes(self) -> None:
        """三类结构非法：data 非对象、缺 declarations、某类非数组、行非对象。"""
        with pytest.raises(CatalogError, match="data 非对象"):
            await snapshot_from_wire(None)
        with pytest.raises(CatalogError, match="缺 declarations"):
            await snapshot_from_wire({"snapshot_version": 1})
        broken = self._wire()
        broken["declarations"][DECLARATION_KINDS[0]] = "not-a-list"
        with pytest.raises(CatalogError, match="段非数组"):
            await snapshot_from_wire(cast("Any", broken))
        dirty = self._wire()
        dirty["declarations"][DECLARATION_KINDS[0]] = [object()]
        with pytest.raises(CatalogError, match="含非对象行"):
            await snapshot_from_wire(cast("Any", dirty))

    async def test_fetch_success(self) -> None:
        """拉取成功：GET 快照路径并还原。"""
        self.monkeypatch.setattr(remote_module, "record_from_wire", lambda kind, data: SimpleNamespace(kind=kind))
        self.monkeypatch.setattr(remote_module, "declaration_key", lambda kind, record: f"{kind}:key")
        self.monkeypatch.setattr(remote_module, "content_hash_of", lambda kind, record: "h")
        client = _Client(_Response(200, {"code": 0, "data": self._wire()}))
        snapshot = await fetch_declarations(cast("Any", client))
        assert len(snapshot.of(DECLARATION_KINDS[0])) == 1
        assert client.requests[0].path == SNAPSHOT_PATH

    async def test_fetch_rejects_non_2xx(self) -> None:
        """拉取失败即拒（断链在启动期暴露）。"""
        with pytest.raises(CatalogError, match="快照拉取失败（503）"):
            await fetch_declarations(cast("Any", _Client(_Response(503, {}))))

    async def test_apply_snapshot_projects(self) -> None:
        """投影入口委托整表重建。"""
        recorded = ConcurrentStableList[Any]()
        self.monkeypatch.setattr(remote_module, "project_registry", lambda snapshot: recorded.add(snapshot))
        snapshot = _snapshot()
        apply_snapshot(snapshot)
        assert recorded == ConcurrentStableList([snapshot])


class TestBootstrap(UnitCase):
    """启动装配：四条跳过 / 拒启出口与正常上报投影链。"""

    def _app(self, *, register: bool = True, service: str = "identity", client: object | None = None) -> Any:
        """构造应用替身。

        Args:
            register: 启动期注册开关。
            service: 服务身份名。
            client: 服务间客户端。

        Returns:
            Any: 应用替身。
        """
        settings = SimpleNamespace(
            registry=SimpleNamespace(register_on_startup=register),
            app=SimpleNamespace(service=service),
        )
        if client is None:
            return SimpleNamespace(
                state=SimpleNamespace(settings=settings, service_identity=SimpleNamespace(name=service))
            )
        return SimpleNamespace(
            state=SimpleNamespace(
                settings=settings, service_identity=SimpleNamespace(name=service), service_client=client
            )
        )

    async def test_skips_when_switch_off(self) -> None:
        """开关关闭：直接返回，不做任何远端交互。"""
        touched = ConcurrentStableList[str]()
        self.monkeypatch.setattr(boot_module, "local_manifest_paths", lambda: touched.add("manifest"))
        await bootstrap_declarations(cast("Any", self._app(register=False)))
        assert not len(touched)

    async def test_platform_process_skips(self) -> None:
        """平台进程本身是权威源：不走 HTTP 上报。"""
        touched = ConcurrentStableList[str]()
        self.monkeypatch.setattr(boot_module, "local_manifest_paths", lambda: touched.add("manifest"))
        await bootstrap_declarations(cast("Any", self._app(service="platform")))
        assert not len(touched)

    async def test_missing_manifest_warns_and_skips(self) -> None:
        """本仓无本服务清单：告警跳过（区分「没声明」与「声明坏了」）。"""
        self.monkeypatch.setattr(boot_module, "local_manifest_paths", lambda: ConcurrentStableList())
        await bootstrap_declarations(cast("Any", self._app()))

    async def test_requires_service_client(self) -> None:
        """有清单但缺服务间客户端：按配置漂移拒启（不静默跳过上报）。"""
        path = self.workdir / "demo.toml"
        path.write_text("[x]\n", encoding="utf-8")
        self.monkeypatch.setattr(boot_module, "local_manifest_paths", lambda: ConcurrentStableList([path]))
        self.monkeypatch.setattr(
            boot_module, "parse_manifest_text", lambda text, source: SimpleNamespace(services=ConcurrentStableList())
        )
        self.monkeypatch.setattr(
            boot_module,
            "_manifest_path_for",
            lambda service: path,
        )
        self.monkeypatch.setattr(
            boot_module, "from_manifest", lambda manifest: SimpleNamespace(product_key="demo", service_key="identity")
        )
        with pytest.raises(CatalogError, match="缺少服务间调用客户端"):
            await bootstrap_declarations(cast("Any", self._app()))

    async def test_report_and_project(self) -> None:
        """正常链：读清单 → 上报 → 拉快照 → 投影。"""
        path = self.workdir / "demo.toml"
        path.write_text("[x]\n", encoding="utf-8")
        recorded = ConcurrentStableList[Any]()
        snapshot = _snapshot()
        self.monkeypatch.setattr(boot_module, "_manifest_path_for", lambda service: path)
        self.monkeypatch.setattr(boot_module, "parse_manifest_text", lambda text, source: SimpleNamespace())
        self.monkeypatch.setattr(
            boot_module, "from_manifest", lambda manifest: SimpleNamespace(product_key="demo", service_key="identity")
        )

        async def _report(client: Any, **kwargs: Any) -> ConcurrentStableDict[str, object]:
            """记录上报入参。

            Args:
                client: 客户端。
                **kwargs: 上报参数。

            Returns:
                ConcurrentStableDict[str, object]: 回执。
            """
            recorded.add(("report", kwargs))
            return ConcurrentStableDict({"products": 1})

        async def _fetch(client: Any) -> RegistrySnapshot:
            """记录拉取并返回快照。

            Args:
                client: 客户端。

            Returns:
                RegistrySnapshot: 快照。
            """
            recorded.add(("fetch", client))
            return snapshot

        self.monkeypatch.setattr(boot_module, "report_declarations", _report)
        self.monkeypatch.setattr(boot_module, "fetch_declarations", _fetch)
        self.monkeypatch.setattr(boot_module, "project_registry", lambda view: recorded.add(("project", view)))

        client = object()
        await bootstrap_declarations(cast("Any", self._app(client=client)))
        assert recorded[0][0] == "report"
        assert recorded[0][1]["product_key"] == "demo"
        assert recorded[1] == ("fetch", client)
        assert recorded[2] == ("project", snapshot)

    async def test_manifest_path_matching(self) -> None:
        """本仓清单定位：只有声明了本服务的清单才算命中。"""
        first = self.workdir / "one.toml"
        second = self.workdir / "two.toml"
        first.write_text("[x]\n", encoding="utf-8")
        second.write_text("[y]\n", encoding="utf-8")

        def _parse(text: str, source: str) -> Any:
            """按路径返回不同服务行。

            Args:
                text: 清单文本（未使用）。
                source: 清单路径。

            Returns:
                Any: 清单替身。
            """
            del text
            key = "identity" if source.endswith("two.toml") else "other"
            return SimpleNamespace(services=ConcurrentStableList([SimpleNamespace(service_key=key)]))

        self.monkeypatch.setattr(boot_module, "parse_manifest_text", _parse)
        self.monkeypatch.setattr(boot_module, "local_manifest_paths", lambda: ConcurrentStableList([first, second]))
        assert boot_module._manifest_path_for("identity") == second
        assert boot_module._manifest_path_for("missing") is None

"""清单解析（Kiwi 2646）：TOML 清单装载、十一段记录构造、类型收紧与归属校验。

为什么这层要测：清单是**产品自持声明的唯一入口**，解析层是「声明形状」的唯一闸口。
这里的取舍都踩过事故：类型不再静默转换（`true` 当整数、`"1"` 当整数都曾让指纹与库侧不一致）、
归属不符必须拒（产品档案 / 路由 / 服务行 / 数据源 / 能力写错产品键会落到别人名下）、
错误码段位取自服务行（手写段位会与平台码区冲突）。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false, reportUnnecessaryCast=false

from __future__ import annotations

from pathlib import Path

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.exceptions import CatalogError
from bms_core.registry import products as products_module
from bms_core.registry.products import (
    JOB_TYPE_RE,
    ProductManifest,
    load_product_manifest,
    parse_manifest_text,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2646)

FULL_MANIFEST = """
product_key = "demo"
domain_shared_paths = ["src/demo/shared.py"]

[[products]]
product_key = "demo"
name = "演示产品"
frontend_package_source = "demo-ui"

[[services]]
module_key = "demo"
service_key = "demo"
name = "演示服务"
table_prefix = "demo_"
business_code = "demo"
errcode_segment = "10"
event_domain = "demo"
service_group = "product"
service_version = "1.2.3"
contract_version = "1.2.3"
tenant_base = true

[[product_routes]]
product_key = "demo"
domain = "demo"
service_key = "demo"
description = "前端命名空间"

[[data_sources]]
data_source_key = "demo"
name = "演示字典"
data_source = "demo_dict"
allowlist = ["a", "b"]
cascade = true
strategies = ["select", "tree"]
quota_dimensions = ["storage"]
quota_unit = "MB"
quota_period = "month"
quota_soft_limit = 10
quota_hard_limit = 20

[[collaborations]]
name = "demo.send"
domain = "demo"
kind = "read"
contract_version = "1.0.0"
path = "/api/v1/demo/send"
default_consumers = ["mdm"]

[[seeds]]
name = "demo-seed"
module = "bms_core.tenant.seed.x"
entry = "seed_x_entry"
service = "demo"
db_key = "platform_platform"
op = "insert"
tables = { sys_config = "platform" }
after = ["other-seed"]
description = "说明"

[[errcodes]]
code = 100001
domain = "demo"
http_status = 400
message_key = "demo.error.demo_bad"
severity = "error"
description = "演示错误"

[[usages]]
name = "mdm.lookup"
degrade = "empty"
reason = "可降级"

[[domains]]
domain_key = "demo"
service_key = "demo"
status = "placement"
paths = ["src/demo"]
public_api = ["src/demo/api.py"]
name = "演示域"

[[jobs]]
job_type = "demo.cleanup"
service = "demo"
domain = "demo"
handler = "demo.tasks:run"
description = "清理"
timeout_seconds = 60
max_attempts = 2
backoff_seconds = 5
concurrency = 1

[[resource_types]]
key = "demo.doc"
name = "文档"
name_pattern = "[a-z]{1,32}"
max_length = 32
retention_days = 7
removal_policy = "purge"

[[option_sets]]
key = "demo_status"
name = "演示状态"
extensible = true

[[option_sets.items]]
value = "on"
label = "启用"
label_key = "demo.on"
color = "green"
disabled = false
sort = 1
"""


def _parse(text: str = FULL_MANIFEST) -> ProductManifest:
    """解析清单文本。

    Args:
        text: TOML 文本。

    Returns:
        ProductManifest: 清单。
    """
    return parse_manifest_text(text, source="demo.toml")


def _minimal(body: str, *, product_key: str = "demo") -> str:
    """拼一份最小清单（根键 + 片段）。

    Args:
        body: 片段（各段）。
        product_key: 产品键。

    Returns:
        str: TOML 文本。
    """
    return f'product_key = "{product_key}"\n{body}'


class TestFullManifest(UnitCase):
    """完整清单：十一段全部解析到位。"""

    async def test_all_segments_parsed(self) -> None:
        """每段条数与关键字段正确，未声明段为空。"""
        manifest = _parse()
        assert manifest.product_key == "demo"
        assert [record.product_key for record in manifest.products] == ["demo"]
        assert manifest.products[0].frontend_package_source == "demo-ui"

        service = manifest.services[0]
        assert (service.module_key, service.errcode_segment, service.tenant_base) == ("demo", "10", True)
        assert (service.service_version, service.contract_version) == ("1.2.3", "1.2.3")

        assert manifest.product_routes[0].domain == "demo"
        source = manifest.data_sources[0]
        assert (source.cascade, list(source.strategies), list(source.allowlist)) == (
            True,
            ["select", "tree"],
            ["a", "b"],
        )
        assert (source.quota_unit, source.quota_soft_limit, source.quota_hard_limit) == ("MB", 10, 20)

        collaboration = manifest.collaborations[0]
        # 清单未声明前端域段 → 装载期按唯一路由域段补齐
        assert collaboration.frontend_prefix == "demo"
        assert list(collaboration.default_consumers) == ["mdm"]

        seed = manifest.seeds[0]
        assert (seed.op, seed.source, dict(seed.tables)) == ("insert", "demo", {"sys_config": "platform"})
        assert list(seed.after) == ["other-seed"]

        error = manifest.error_codes[0]
        assert (error.code, error.segment, error.product_key, error.status) == (100001, "10", "demo", "enabled")

        assert manifest.usages[0].degrade == "empty"
        assert manifest.domains[0].status == "placement"
        assert list(manifest.domains[0].public_api) == ["src/demo/api.py"]
        assert manifest.jobs[0].timeout_seconds == 60
        assert manifest.resource_types[0].max_length == 32
        assert manifest.option_sets[0].extensible is True
        assert manifest.option_sets[0].items[0].label == "启用"
        assert list(manifest.domain_shared_paths) == ["src/demo/shared.py"]

    async def test_minimal_manifest_has_empty_segments(self) -> None:
        """只有根键时各段为空（缺省不报错）。"""
        manifest = _parse(_minimal(""))
        for kind in (
            "products",
            "services",
            "product_routes",
            "data_sources",
            "collaborations",
            "seeds",
            "error_codes",
            "usages",
            "domains",
            "jobs",
            "resource_types",
            "option_sets",
        ):
            assert not len(getattr(manifest, kind)), kind

    async def test_frontend_prefix_not_filled_when_routes_ambiguous(self) -> None:
        """路由域段不唯一时不补齐前端域段（由装载校验报不可推导）。"""
        text = _minimal(
            """
[[product_routes]]
product_key = "demo"
domain = "a"
service_key = "demo"

[[product_routes]]
product_key = "demo"
domain = "b"
service_key = "demo"

[[collaborations]]
name = "demo.send"
domain = "demo"
kind = "read"
contract_version = "1.0.0"
path = "/x"
"""
        )
        assert _parse(text).collaborations[0].frontend_prefix is None

    async def test_codes_collaboration_not_prefixed(self) -> None:
        """`codes` 类没有前端面，不补齐域名段。"""
        text = _minimal(
            """
[[product_routes]]
product_key = "demo"
domain = "demo"
service_key = "demo"

[[collaborations]]
name = "demo.codes"
domain = "demo"
kind = "codes"
contract_version = "1.0.0"
permission_codes = ["demo:create"]
"""
        )
        assert _parse(text).collaborations[0].frontend_prefix is None

    async def test_explicit_frontend_prefix_is_kept(self) -> None:
        """清单显式声明前端域段时不被覆盖。"""
        text = _minimal(
            """
[[product_routes]]
product_key = "demo"
domain = "route-domain"
service_key = "demo"

[[collaborations]]
name = "demo.send"
domain = "demo"
kind = "read"
contract_version = "1.0.0"
path = "/x"
frontend_prefix = "explicit"
"""
        )
        assert _parse(text).collaborations[0].frontend_prefix == "explicit"


class TestLoading(UnitCase):
    """文件装载与文本解析的入口口径。"""

    async def test_rejects_non_toml_suffix(self) -> None:
        """非 `.toml` 后缀直接拒（不再支持 json 兼容分支）。"""
        with pytest.raises(CatalogError, match="须为 toml 自持声明"):
            load_product_manifest(Path("demo.json"))

    async def test_unreadable_file(self) -> None:
        """文件不存在即拒（错误信息带路径）。"""
        with pytest.raises(CatalogError, match="产品清单不可读"):
            load_product_manifest(self.workdir / "missing.toml")

    async def test_invalid_toml_file(self) -> None:
        """文件内容非法 TOML 即拒。"""
        path = self.workdir / "bad.toml"
        path.write_text("this is not toml {{{", encoding="utf-8")
        with pytest.raises(CatalogError, match="TOML 非法"):
            load_product_manifest(path)

    async def test_invalid_toml_text(self) -> None:
        """文本非法 TOML 即拒（来源标识带进信息）。"""
        with pytest.raises(CatalogError, match="TOML 非法"):
            parse_manifest_text("{{{", source="remote.toml")

    async def test_missing_product_key(self) -> None:
        """缺根键即拒。"""
        with pytest.raises(CatalogError, match="缺少必填字段"):
            parse_manifest_text('[[products]]\nname = "x"\n')

    async def test_record_must_be_object(self) -> None:
        """记录非对象即拒（`_as_mapping`）。"""
        with pytest.raises(CatalogError, match="记录须为对象"):
            parse_manifest_text('product_key = "demo"\nproducts = ["x"]\n')


class TestOwnershipAndTypes(UnitCase):
    """归属校验与类型收紧（不静默转换）。"""

    async def test_product_record_owner_mismatch(self) -> None:
        """产品档案归属不符即拒。"""
        text = _minimal('[[products]]\nproduct_key = "other"\nname = "x"\n')
        with pytest.raises(CatalogError, match="产品档案归属不符"):
            _parse(text)

    async def test_route_owner_mismatch(self) -> None:
        """路由归属不符即拒。"""
        text = _minimal('[[product_routes]]\nproduct_key = "other"\ndomain = "d"\nservice_key = "demo"\n')
        with pytest.raises(CatalogError, match="路由归属不符"):
            _parse(text)

    async def test_service_owner_mismatch(self) -> None:
        """服务行归属不符即拒。"""
        text = _minimal(
            """
[[services]]
module_key = "demo"
name = "n"
table_prefix = "demo_"
event_domain = "demo"
product_key = "other"
"""
        )
        with pytest.raises(CatalogError, match="服务行产品归属不符"):
            _parse(text)

    async def test_data_source_owner_mismatch(self) -> None:
        """数据源归属不符即拒。"""
        text = _minimal(
            """
[[data_sources]]
data_source_key = "d"
name = "n"
data_source = "x"
product_key = "other"
"""
        )
        with pytest.raises(CatalogError, match="数据源产品归属不符"):
            _parse(text)

    async def test_collaboration_owner_mismatch(self) -> None:
        """能力归属不符即拒。"""
        text = _minimal(
            """
[[collaborations]]
name = "c"
domain = "demo"
kind = "read"
contract_version = "1.0.0"
path = "/x"
product_key = "other"
"""
        )
        with pytest.raises(CatalogError, match="能力产品归属不符"):
            _parse(text)

    async def test_service_requires_mandatory_fields(self) -> None:
        """服务行必填字段缺失即拒。"""
        text = _minimal('[[services]]\nmodule_key = "demo"\nname = "n"\n')
        with pytest.raises(CatalogError, match="缺少必填字段"):
            _parse(text)

    async def test_tenant_base_only_for_product_group(self) -> None:
        """恒开通声明只允许 product 分组（其余分组下语义不成立）。"""
        text = _minimal(
            """
[[services]]
module_key = "demo"
name = "n"
table_prefix = "demo_"
event_domain = "demo"
service_group = "platform"
tenant_base = true
"""
        )
        with pytest.raises(CatalogError, match="恒开通声明与分组不符"):
            _parse(text)

    async def test_bool_is_not_int(self) -> None:
        """布尔不算整数（`build_batch = true` 即拒）。"""
        text = _minimal(
            """
[[services]]
module_key = "demo"
name = "n"
table_prefix = "demo_"
event_domain = "demo"
build_batch = true
"""
        )
        with pytest.raises(CatalogError, match="须为整数"):
            _parse(text)

    async def test_string_array_items_must_be_strings(self) -> None:
        """字符串数组含非法项即拒。"""
        text = _minimal(
            """
[[seeds]]
name = "s"
module = "m"
entry = "e"
after = [1]
"""
        )
        with pytest.raises(CatalogError, match="须为字符串数组"):
            _parse(text)

    async def test_segment_must_be_unique_for_errcodes(self) -> None:
        """声明错误码时服务行段位须唯一。"""
        text = _minimal(
            """
[[services]]
module_key = "a"
name = "a"
table_prefix = "a_"
event_domain = "a"
errcode_segment = "10"

[[services]]
module_key = "b"
name = "b"
table_prefix = "b_"
event_domain = "b"
errcode_segment = "20"

[[errcodes]]
code = 100001
domain = "demo"
http_status = 400
message_key = "demo.error.demo_bad"
severity = "error"
description = "x"
"""
        )
        with pytest.raises(CatalogError, match="服务行段位须唯一"):
            _parse(text)

    async def test_errcodes_require_segment(self) -> None:
        """有错误码但服务行无段位即拒（段位不手写）。"""
        text = _minimal(
            """
[[services]]
module_key = "demo"
name = "n"
table_prefix = "demo_"
event_domain = "demo"

[[errcodes]]
code = 100001
domain = "demo"
http_status = 400
message_key = "demo.error.demo_bad"
severity = "error"
description = "x"
"""
        )
        with pytest.raises(CatalogError, match="服务行须声明 `errcode_segment`"):
            _parse(text)


class TestCollaborationElements(UnitCase):
    """能力：类别与要素匹配、状态与替代关系。"""

    def _collab(self, body: str) -> ProductManifest:
        """解析单条能力声明。

        Args:
            body: 能力记录片段。

        Returns:
            ProductManifest: 清单。
        """
        return _parse(_minimal(body))

    async def test_kind_must_be_known(self) -> None:
        """未知访问面类别即拒。"""
        body = '[[collaborations]]\nname = "c"\ndomain = "d"\nkind = "weird"\ncontract_version = "1.0.0"\n'
        with pytest.raises(CatalogError, match="kind 非法"):
            self._collab(body)

    async def test_contract_version_semver(self) -> None:
        """契约版本须为 semver。"""
        body = '[[collaborations]]\nname = "c"\ndomain = "d"\nkind = "read"\ncontract_version = "1.0"\npath = "/x"\n'
        with pytest.raises(CatalogError, match="contract_version 非 semver"):
            self._collab(body)

    async def test_status_must_be_known(self) -> None:
        """能力状态非法即拒。"""
        body = (
            '[[collaborations]]\nname = "c"\ndomain = "d"\nkind = "read"\n'
            'contract_version = "1.0.0"\npath = "/x"\nstatus = "weird"\n'
        )
        with pytest.raises(CatalogError, match="status 非法"):
            self._collab(body)

    async def test_branch_id_length_limit(self) -> None:
        """分支标识超长即拒。"""
        body = (
            '[[collaborations]]\nname = "c"\ndomain = "d"\nkind = "txn-branch"\n'
            f'contract_version = "1.0.0"\npath = "/x"\nbranch_id = "{"a" * 200}"\nbranch_op = "op"\n'
        )
        with pytest.raises(CatalogError, match="branch_id 超过"):
            self._collab(body)

    async def test_codes_need_permission_codes(self) -> None:
        """codes 类须声明权限码。"""
        body = '[[collaborations]]\nname = "c"\ndomain = "d"\nkind = "codes"\ncontract_version = "1.0.0"\n'
        with pytest.raises(CatalogError, match="codes 类须声明 permission_codes"):
            self._collab(body)

    async def test_codes_must_not_have_path(self) -> None:
        """codes 类不得声明访问面路径。"""
        body = (
            '[[collaborations]]\nname = "c"\ndomain = "d"\nkind = "codes"\n'
            'contract_version = "1.0.0"\npermission_codes = ["a:b"]\npath = "/x"\n'
        )
        with pytest.raises(CatalogError, match="codes 类不得声明访问面 path"):
            self._collab(body)

    async def test_non_codes_need_path(self) -> None:
        """非 codes 类必须有路径。"""
        body = '[[collaborations]]\nname = "c"\ndomain = "d"\nkind = "write"\ncontract_version = "1.0.0"\n'
        with pytest.raises(CatalogError, match="须声明访问面 path"):
            self._collab(body)

    async def test_txn_branch_needs_branch_fields(self) -> None:
        """事务分支类须同时声明 branch_id 与 branch_op。"""
        base = (
            '[[collaborations]]\nname = "c"\ndomain = "d"\nkind = "txn-branch"\n'
            'contract_version = "1.0.0"\npath = "/x"\n'
        )
        with pytest.raises(CatalogError, match="须声明 branch_id"):
            self._collab(base)
        with pytest.raises(CatalogError, match="须声明 branch_op"):
            self._collab(f'{base}branch_id = "b"\n')

    async def test_dataset_needs_data_source(self) -> None:
        """数据集类须声明数据源键。"""
        body = (
            '[[collaborations]]\nname = "c"\ndomain = "d"\nkind = "dataset"\ncontract_version = "1.0.0"\npath = "/x"\n'
        )
        with pytest.raises(CatalogError, match="须声明 data_source_key"):
            self._collab(body)

    async def test_deprecated_needs_replacement(self) -> None:
        """标记弃用的能力须给出替代能力名。"""
        body = (
            '[[collaborations]]\nname = "c"\ndomain = "d"\nkind = "read"\n'
            'contract_version = "1.0.0"\npath = "/x"\nstatus = "deprecated"\n'
        )
        with pytest.raises(CatalogError, match="须声明 replacement"):
            self._collab(body)


class TestSeedAndOptionSets(UnitCase):
    """种子与选项集的字段口径。"""

    async def test_seed_requires_fields(self) -> None:
        """种子必填（name / module / entry）缺失即拒。"""
        with pytest.raises(CatalogError, match="缺少必填字段"):
            _parse(_minimal('[[seeds]]\nname = "s"\n'))

    async def test_seed_status_must_be_known(self) -> None:
        """种子状态非法即拒。"""
        text = _minimal('[[seeds]]\nname = "s"\nmodule = "m"\nentry = "e"\nstatus = "weird"\n')
        with pytest.raises(CatalogError, match="status 非法"):
            _parse(text)

    async def test_seed_tables_values_must_be_strings(self) -> None:
        """目标表声明值须为自然键字符串。"""
        text = _minimal('[[seeds]]\nname = "s"\nmodule = "m"\nentry = "e"\ntables = { sys_config = 1 }\n')
        with pytest.raises(CatalogError, match="表名: 自然键"):
            _parse(text)

    async def test_option_set_requires_items(self) -> None:
        """选项集缺 `items` 数组即拒。"""
        with pytest.raises(CatalogError, match="选项集缺少 items 数组"):
            _parse(_minimal('[[option_sets]]\nkey = "k"\n'))

    async def test_option_set_item_requires_value(self) -> None:
        """选项项缺 `value` 即拒。"""
        text = _minimal('[[option_sets]]\nkey = "k"\n\n[[option_sets.items]]\nlabel = "x"\n')
        with pytest.raises(CatalogError, match="缺少必填字段"):
            _parse(text)


class TestErrorCodeRecords(UnitCase):
    """错误码：码位、段位、文案键、状态与映射承接。"""

    def _errcode(self, body: str) -> ProductManifest:
        """解析一条错误码声明（自带段位 10 的服务行）。

        Args:
            body: 错误码记录片段。

        Returns:
            ProductManifest: 清单。
        """
        service = (
            '[[services]]\nmodule_key = "demo"\nname = "n"\ntable_prefix = "demo_"\n'
            'event_domain = "demo"\nerrcode_segment = "10"\n'
        )
        return _parse(_minimal(service + body))

    async def test_code_and_status_must_be_int(self) -> None:
        """码与 HTTP 状态须为整数（TOML 字符串不静默转换）。"""
        template = (
            '[[errcodes]]\ncode = {code}\ndomain = "demo"\nhttp_status = {status}\n'
            'message_key = "demo.error.demo_bad"\nseverity = "error"\ndescription = "x"\n'
        )
        with pytest.raises(CatalogError, match="code 须为整数"):
            self._errcode(template.format(code='"100001"', status=400))
        with pytest.raises(CatalogError, match="http_status 须为整数"):
            self._errcode(template.format(code=100001, status='"400"'))

    async def test_must_be_six_digits(self) -> None:
        """产品码须为 6 位（5 位属平台码区）。"""
        with pytest.raises(CatalogError, match="须为 6 位"):
            self._errcode(
                '[[errcodes]]\ncode = 10001\ndomain = "demo"\nhttp_status = 400\n'
                'message_key = "demo.error.demo_bad"\nseverity = "error"\ndescription = "x"\n'
            )

    async def test_segment_must_match_code_prefix(self) -> None:
        """码前两位须与声明段一致。"""
        with pytest.raises(CatalogError, match="段位不符"):
            self._errcode(
                '[[errcodes]]\ncode = 200001\ndomain = "demo"\nhttp_status = 400\n'
                'message_key = "demo.error.demo_bad"\nseverity = "error"\ndescription = "x"\n'
            )

    async def test_domain_shape(self) -> None:
        """域须为小写标识符。"""
        with pytest.raises(CatalogError, match="domain 形态非法"):
            self._errcode(
                '[[errcodes]]\ncode = 100001\ndomain = "Demo-Bad"\nhttp_status = 400\n'
                'message_key = "demo.error.demo_bad"\nseverity = "error"\ndescription = "x"\n'
            )

    async def test_http_status_range(self) -> None:
        """HTTP 状态越界即拒。"""
        with pytest.raises(CatalogError, match="http_status 越界"):
            self._errcode(
                '[[errcodes]]\ncode = 100001\ndomain = "demo"\nhttp_status = 2000\n'
                'message_key = "demo.error.demo_bad"\nseverity = "error"\ndescription = "x"\n'
            )

    async def test_message_key_prefix(self) -> None:
        """文案键须为 `<产品>.error.<snake_case>`。"""
        with pytest.raises(CatalogError, match="message_key 须为"):
            self._errcode(
                '[[errcodes]]\ncode = 100001\ndomain = "demo"\nhttp_status = 400\n'
                'message_key = "other.error.demo_bad"\nseverity = "error"\ndescription = "x"\n'
            )
        with pytest.raises(CatalogError, match="message_key 须为"):
            self._errcode(
                '[[errcodes]]\ncode = 100001\ndomain = "demo"\nhttp_status = 400\n'
                'message_key = "demo.error.Bad-Key"\nseverity = "error"\ndescription = "x"\n'
            )

    async def test_severity_and_status(self) -> None:
        """严重级别与状态取值受限。"""
        with pytest.raises(CatalogError, match="severity 非法"):
            self._errcode(
                '[[errcodes]]\ncode = 100001\ndomain = "demo"\nhttp_status = 400\n'
                'message_key = "demo.error.demo_bad"\nseverity = "fatal"\ndescription = "x"\n'
            )
        with pytest.raises(CatalogError, match="status 非法"):
            self._errcode(
                '[[errcodes]]\ncode = 100001\ndomain = "demo"\nhttp_status = 400\n'
                'message_key = "demo.error.demo_bad"\nseverity = "error"\ndescription = "x"\nstatus = "retired"\n'
            )

    async def test_duplicate_code_rejected(self) -> None:
        """同清单重复声明同一码即拒。"""
        record = (
            '[[errcodes]]\ncode = 100001\ndomain = "demo"\nhttp_status = 400\n'
            'message_key = "demo.error.demo_bad"\nseverity = "error"\ndescription = "x"\n'
        )
        with pytest.raises(CatalogError, match="错误码重复声明"):
            self._errcode(record + record)

    async def test_maps_from_rules(self) -> None:
        """映射承接五类违规：形态 / 非 5 位 / 未登记 / 状态不一致 / 禁承接 / 重复。"""
        template = (
            '[[errcodes]]\ncode = 100001\ndomain = "demo"\nhttp_status = {status}\n'
            'message_key = "demo.error.demo_bad"\nseverity = "error"\ndescription = "x"\n'
            "maps_from = {sources}\n"
        )
        for sources, expected in (
            ('"x"', "须为整数数组"),
            ("[true]", "元素须为整数"),
            ("[1]", "源须为 5 位平台码"),
            ("[99999]", "源未在平台错误码登记"),
            ("[10002]", "映射不得改变状态语义"),
        ):
            with pytest.raises(CatalogError, match=expected):
                self._errcode(template.format(status=400, sources=sources))
        # 状态一致后才轮到「重复声明」判定（10002 → 404）
        with pytest.raises(CatalogError, match="重复声明同一源码"):
            self._errcode(template.format(status=404, sources="[10002, 10002]"))
        # 禁承接判定在状态一致之后：目标状态须与源一致（10000 → 500）才轮到它
        with pytest.raises(CatalogError, match="不得承接系统性失败码"):
            self._errcode(template.format(status=500, sources="[10000]"))

    async def test_maps_from_accepts_matching_platform_code(self) -> None:
        """状态一致且非禁承接的平台码可承接。"""
        manifest = self._errcode(
            '[[errcodes]]\ncode = 100001\ndomain = "demo"\nhttp_status = 404\n'
            'message_key = "demo.error.demo_bad"\nseverity = "error"\ndescription = "x"\n'
            "maps_from = [10002]\n"
        )
        assert list(manifest.error_codes[0].maps_from) == [10002]


class TestDomainJobUsage(UnitCase):
    """业务域、作业与使用声明的字段口径。"""

    async def test_domain_key_shape(self) -> None:
        """域标识形态非法即拒。"""
        with pytest.raises(CatalogError, match="标识须匹配"):
            _parse(_minimal('[[domains]]\ndomain_key = "Bad-Domain"\nservice_key = "demo"\npaths = ["a"]\n'))

    async def test_domain_status_and_paths(self) -> None:
        """状态取值受限；非 planned 状态须声明代码路径。"""
        with pytest.raises(CatalogError, match="状态非法"):
            _parse(
                _minimal('[[domains]]\ndomain_key = "demo"\nservice_key = "demo"\nstatus = "weird"\npaths = ["a"]\n')
            )
        with pytest.raises(CatalogError, match="须声明代码路径"):
            _parse(_minimal('[[domains]]\ndomain_key = "demo"\nservice_key = "demo"\n'))

    async def test_domain_public_api_at_most_one(self) -> None:
        """公共出口至多一个。"""
        with pytest.raises(CatalogError, match="public_api 至多 1 个"):
            _parse(
                _minimal(
                    '[[domains]]\ndomain_key = "demo"\nservice_key = "demo"\npaths = ["a"]\npublic_api = ["a", "b"]\n'
                )
            )

    async def test_planned_domain_without_paths(self) -> None:
        """planned 状态允许暂不声明路径。"""
        manifest = _parse(_minimal('[[domains]]\ndomain_key = "demo"\nservice_key = "demo"\nstatus = "planned"\n'))
        assert manifest.domains[0].status == "planned"

    async def test_job_rules(self) -> None:
        """作业：类型点分 / handler 形式 / 说明非空 / 状态 / 负载版本 / 数值约束。"""
        base = (
            '[[jobs]]\njob_type = "{job}"\nservice = "demo"\ndomain = "demo"\n'
            'handler = "{handler}"\ndescription = "{desc}"\n'
        )
        with pytest.raises(CatalogError, match="类型须为小写点分"):
            _parse(_minimal(base.format(job="badtype", handler="m:a", desc="d")))
        with pytest.raises(CatalogError, match="handler 须为"):
            _parse(_minimal(base.format(job="demo.job", handler="ma", desc="d")))
        with pytest.raises(CatalogError, match="handler 须为"):
            _parse(_minimal(base.format(job="demo.job", handler="m:a:b", desc="d")))
        with pytest.raises(CatalogError, match="description 不得为空"):
            _parse(_minimal(base.format(job="demo.job", handler="m:a", desc="   ")))
        with pytest.raises(CatalogError, match="状态非法"):
            _parse(_minimal(base.format(job="demo.job", handler="m:a", desc="d") + 'status = "weird"\n'))
        with pytest.raises(CatalogError, match="payload_version 须为"):
            _parse(_minimal(base.format(job="demo.job", handler="m:a", desc="d") + 'payload_version = "1.0"\n'))
        with pytest.raises(CatalogError, match="timeout_seconds 须为正整数"):
            _parse(_minimal(base.format(job="demo.job", handler="m:a", desc="d") + "timeout_seconds = 0\n"))
        with pytest.raises(CatalogError, match="backoff_seconds 须为非负整数"):
            _parse(_minimal(base.format(job="demo.job", handler="m:a", desc="d") + "backoff_seconds = -1\n"))

    async def test_job_type_pattern(self) -> None:
        """作业类型至少两段。"""
        assert JOB_TYPE_RE.match("file.cleanup_orphans")
        assert JOB_TYPE_RE.match("demo.job") is not None
        assert JOB_TYPE_RE.match("single") is None

    async def test_usage_degrade_mode(self) -> None:
        """使用声明的降级模式取值受限。"""
        with pytest.raises(CatalogError, match="degrade 非法"):
            _parse(_minimal('[[usages]]\nname = "x"\ndegrade = "weird"\n'))

    async def test_resource_type_requires_key_and_name(self) -> None:
        """资源类型必填（key / name）缺失即拒。"""
        with pytest.raises(CatalogError, match="缺少必填字段"):
            _parse(_minimal('[[resource_types]]\nkey = "demo.doc"\n'))

    async def test_resource_type_positive_length(self) -> None:
        """max_length 须为正整数。"""
        with pytest.raises(CatalogError, match="max_length 须为正整数"):
            _parse(_minimal('[[resource_types]]\nkey = "demo.doc"\nname = "x"\nmax_length = 0\n'))


class TestPrimitives(UnitCase):
    """底层解析原语的类型口径（不放宽、不静默转换）。"""

    async def test_strings_returns_empty_for_non_sequence(self) -> None:
        """非数组视为空（None / 字符串都不当数组）。"""
        assert products_module._strings(None, scope="s", key="k") == ConcurrentStableFrozenList()
        assert products_module._strings("abc", scope="s", key="k") == ConcurrentStableFrozenList()
        assert products_module._strings(["a"], scope="s", key="k") == ConcurrentStableFrozenList(["a"])

    async def test_int_and_bool_defaults(self) -> None:
        """缺省取 0 / False；合法整数原样返回；类型不符即拒。"""
        assert products_module._int_value(ConcurrentStableDict(), "n", scope="s") == 0
        assert products_module._int_value(ConcurrentStableDict({"n": 3}), "n", scope="s") == 3
        assert products_module._bool_value(ConcurrentStableDict(), "b", scope="s") is False
        with pytest.raises(CatalogError, match="须为整数"):
            products_module._int_value(ConcurrentStableDict({"n": "1"}), "n", scope="s")
        with pytest.raises(CatalogError, match="须为布尔"):
            products_module._bool_value(ConcurrentStableDict({"b": 1}), "b", scope="s")

    async def test_optional_int_empty_is_none(self) -> None:
        """可选整数：缺省 / 空串为 None，布尔与字符串即拒。"""
        assert products_module._optional_int(ConcurrentStableDict(), "n", scope="s") is None
        assert products_module._optional_int(ConcurrentStableDict({"n": ""}), "n", scope="s") is None
        assert products_module._optional_int(ConcurrentStableDict({"n": 5}), "n", scope="s") == 5
        with pytest.raises(CatalogError, match="须为整数"):
            products_module._optional_int(ConcurrentStableDict({"n": True}), "n", scope="s")

    async def test_str_list_rules(self) -> None:
        """字符串数组：None 空、非数组拒、元素非字符串拒。"""
        assert products_module._str_list(None, scope="s") == ConcurrentStableList()
        assert products_module._str_list(["a"], scope="s") == ConcurrentStableList(["a"])
        with pytest.raises(CatalogError, match="须为字符串数组"):
            products_module._str_list("abc", scope="s")
        with pytest.raises(CatalogError, match="元素须为字符串"):
            products_module._str_list([1], scope="s")

    async def test_records_rules(self) -> None:
        """记录数组：None 空、非数组拒、元素非对象拒。"""
        assert products_module._records(None, scope="s") == ConcurrentStableList()
        assert len(products_module._records([{"a": 1}], scope="s")) == 1
        with pytest.raises(CatalogError, match="须为数组"):
            products_module._records("abc", scope="s")
        with pytest.raises(CatalogError, match="记录须为对象"):
            products_module._records(["x"], scope="s")

    async def test_positive_and_non_negative_ints(self) -> None:
        """正整数与非负整数：缺省用默认值，越界即拒。"""
        assert products_module._positive_int(ConcurrentStableDict(), "n", 7, scope="s") == 7
        assert products_module._non_negative_int(ConcurrentStableDict(), "n", 7, scope="s") == 7
        assert products_module._non_negative_int(ConcurrentStableDict({"n": 0}), "n", 7, scope="s") == 0
        with pytest.raises(CatalogError, match="须为正整数"):
            products_module._positive_int(ConcurrentStableDict({"n": 0}), "n", 7, scope="s")
        with pytest.raises(CatalogError, match="须为非负整数"):
            products_module._non_negative_int(ConcurrentStableDict({"n": -1}), "n", 7, scope="s")

    async def test_require_rejects_empty_string(self) -> None:
        """必填字段的空串等同缺失。"""
        with pytest.raises(CatalogError, match="缺少必填字段"):
            products_module._require(ConcurrentStableDict({"k": ""}), "k", scope="s")

    async def test_optional_str_empty_is_none(self) -> None:
        """可选字符串：空串与缺省同义。"""
        assert products_module._optional_str(ConcurrentStableDict({"k": ""}), "k") is None
        assert products_module._optional_str(ConcurrentStableDict({"k": "v"}), "k") == "v"

    async def test_as_mapping_normalises_keys(self) -> None:
        """映射键统一字符串化。"""
        mapped = products_module._as_mapping({1: "a"})
        assert mapped.get("1") == "a"
        with pytest.raises(CatalogError, match="记录须为对象"):
            products_module._as_mapping(["x"])

    async def test_frozen_tables_conversion(self) -> None:
        """种子目标表转冻结映射（保序）。"""
        frozen = products_module._seed_tables({"a": "k1", "b": "k2"}, scope="s")
        assert isinstance(frozen, ConcurrentStableFrozenDict)
        assert list(frozen.items()) == [("a", "k1"), ("b", "k2")]
        assert products_module._seed_tables(None, scope="s") == ConcurrentStableFrozenDict()

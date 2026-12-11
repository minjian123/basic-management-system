"""产品表单声明（第十一类记录，Kiwi 3525）：清单解析、空段兼容、五类反例与视图注入。

为什么这层要测：`[[product_forms]]` 是产品表单 / 字段的**唯一声明入口**，解析层是「声明形状」的
闸口——业务码撞键会让两个产品抢同一张表单，字段类型越界会在落库后才暴露成渲染错误，
空字段数组则让平台落一张无字段的表单。这四类反例都必须在装载期拒启并定位到键名。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportAttributeAccessIssue=false

from __future__ import annotations

from dataclasses import replace

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.exceptions import CatalogError
from bms_core.registry import products as products_module
from bms_core.registry.declarations import (
    DeclarationPayload,
    RegistrySnapshot,
    _validate_declared_product_forms,
    declaration_wire,
    record_from_wire,
)
from bms_core.registry.products import ProductManifest, parse_manifest_text, register_manifest
from bms_core.services.module_registry import (
    product_form_record,
    product_forms_view,
    register_product_form_records,
    reset_product_form_records,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3525)

_BASE = """
product_key = "demo"

[[products]]
product_key = "demo"
name = "演示产品"

[[services]]
module_key = "demo"
service_key = "demo"
name = "演示服务"
table_prefix = "demo_"
business_code = "demo"
errcode_segment = "10"
event_domain = "demo"
service_group = "product"
service_version = "1.0.0"
contract_version = "1.0.0"
"""

_FORMS = """
[[product_forms]]
code = "demo_usage"
name = "演示用量"
form_key = "business"
component = ""
status = "enabled"

[[product_forms.fields]]
field_key = "topic_count"
name = "主题数"
type = "number"
sort = 1

[[product_forms.fields]]
field_key = "storage_bytes"
name = "存储"
type = "number"
sort = 2
"""


class TestProductFormsManifest(UnitCase):
    """清单第十一类记录的解析与校验。"""

    def test_parse_valid(self) -> None:
        """合法声明解析出业务码、表单与字段（缺省 status / component 归一）。"""
        manifest = parse_manifest_text(_BASE + _FORMS, source="demo.toml")

        assert len(manifest.product_forms) == 1
        form = manifest.product_forms[0]
        assert form.product_key == "demo"
        assert form.code == "demo_usage"
        assert form.form_key == "business"
        assert form.component is None
        assert form.status == "enabled"
        assert [field.field_key for field in form.fields] == ["topic_count", "storage_bytes"]
        assert [field.sort for field in form.fields] == [1, 2]
        assert {field.type for field in form.fields} == {"number"}

    def test_empty_segment_compatible(self) -> None:
        """清单不含该段时解析为空列表（既有产品清单不受影响）。"""
        manifest = parse_manifest_text(_BASE, source="demo.toml")

        assert len(manifest.product_forms) == 0

    def test_missing_required_field(self) -> None:
        """缺必填（`form_key`）即拒，信息定位到业务码。"""
        text = _BASE + _FORMS.replace('form_key = "business"\n', "")

        with pytest.raises(CatalogError, match="form_key"):
            parse_manifest_text(text, source="demo.toml")

    def test_duplicate_field_key(self) -> None:
        """同一表单内字段键重复即拒。"""
        text = _BASE + _FORMS.replace('field_key = "storage_bytes"', 'field_key = "topic_count"')

        with pytest.raises(CatalogError, match="字段键重复"):
            parse_manifest_text(text, source="demo.toml")

    def test_invalid_field_type(self) -> None:
        """字段类型不在字段类型注册表即拒，并列出可选类型。"""
        text = _BASE + _FORMS.replace('type = "number"\n', 'type = "unknown_kind"\n', 1)

        with pytest.raises(CatalogError, match="类型非法"):
            parse_manifest_text(text, source="demo.toml")

    def test_empty_fields(self) -> None:
        """字段数组为空即拒（空表单无意义）。"""
        text = _BASE + _FORMS.split("[[product_forms.fields]]")[0]

        with pytest.raises(CatalogError, match="未声明任何字段"):
            parse_manifest_text(text, source="demo.toml")

    def test_cross_product_conflict(self) -> None:
        """同一业务码被两个产品声明即拒（跨产品撞键）。"""
        first = parse_manifest_text(_BASE + _FORMS, source="demo.toml")
        other = _BASE.replace('product_key = "demo"', 'product_key = "other"').replace(
            'module_key = "demo"', 'module_key = "other"'
        )
        second = parse_manifest_text(other + _FORMS, source="other.toml")

        errors = products_module._validate_product_forms(
            ConcurrentStableList((first, second)),
            ConcurrentStableList((products_module.Path("demo.toml"), products_module.Path("other.toml"))),
        )

        assert any("业务码跨产品撞键" in error for error in errors)

    def test_same_product_redeclaration_tolerated(self) -> None:
        """同一产品重复声明同一业务码不判撞键（`_validate_product_forms` 的 owner 相同分支）。"""
        first = parse_manifest_text(_BASE + _FORMS, source="demo.toml")
        second = parse_manifest_text(_BASE + _FORMS, source="demo.toml")

        errors = products_module._validate_product_forms(
            ConcurrentStableList((first, second)),
            ConcurrentStableList((products_module.Path("demo.toml"), products_module.Path("demo.toml"))),
        )

        assert not len(errors)

    def test_register_manifest_injects_view(self) -> None:
        """装载即注入合并视图（种子按视图取声明）。"""
        reset_product_form_records()
        try:
            register_manifest(parse_manifest_text(_BASE + _FORMS, source="demo.toml"))

            codes = [record.code for record in product_forms_view()]
            assert codes == ["demo_usage"]
        finally:
            reset_product_form_records()

    def test_invalid_form_status(self) -> None:
        """表单状态越界即拒（只允许 enabled / disabled）。"""
        text = _BASE + _FORMS.replace(
            'status = "enabled"\n\n[[product_forms.fields]]', 'status = "on"\n\n[[product_forms.fields]]', 1
        )

        with pytest.raises(CatalogError, match="状态非法"):
            parse_manifest_text(text, source="demo.toml")

    def test_invalid_field_status(self) -> None:
        """字段状态越界即拒。"""
        text = _BASE + _FORMS.replace("sort = 1", 'sort = 1\nstatus = "on"')

        with pytest.raises(CatalogError, match="状态非法"):
            parse_manifest_text(text, source="demo.toml")

    def test_invalid_sort(self) -> None:
        """`sort` 非整数即拒（布尔也不算整数）。"""
        text = _BASE + _FORMS.replace("sort = 1", 'sort = "1"')

        with pytest.raises(CatalogError, match="sort 须为非负整数"):
            parse_manifest_text(text, source="demo.toml")

    def test_code_too_long(self) -> None:
        """业务码超长即拒（与列宽一致）。"""
        text = _BASE + _FORMS.replace('code = "demo_usage"', f'code = "d{"x" * 64}"')

        with pytest.raises(CatalogError, match="不超过 64 字符"):
            parse_manifest_text(text, source="demo.toml")

    def test_name_too_long(self) -> None:
        """业务码显示名超长即拒。"""
        text = _BASE + _FORMS.replace('name = "演示用量"', f'name = "{"名" * 129}"')

        with pytest.raises(CatalogError, match="显示名超过 128 字符"):
            parse_manifest_text(text, source="demo.toml")

    def test_form_key_too_long(self) -> None:
        """`form_key` 超长即拒。"""
        text = _BASE + _FORMS.replace('form_key = "business"', f'form_key = "{"f" * 65}"')

        with pytest.raises(CatalogError, match="form_key 超过 64 字符"):
            parse_manifest_text(text, source="demo.toml")

    def test_field_key_too_long(self) -> None:
        """字段键超长即拒。"""
        text = _BASE + _FORMS.replace('field_key = "topic_count"', f'field_key = "f{"x" * 64}"')

        with pytest.raises(CatalogError, match="字段键须匹配"):
            parse_manifest_text(text, source="demo.toml")

    def test_field_name_too_long(self) -> None:
        """字段名超长即拒。"""
        text = _BASE + _FORMS.replace('name = "主题数"', f'name = "{"名" * 129}"')

        with pytest.raises(CatalogError, match="字段名超过 128 字符"):
            parse_manifest_text(text, source="demo.toml")

    def test_record_lookup_misses(self) -> None:
        """按（产品键, 业务码）取不到时返回 None（消费方据此走降级）。"""
        reset_product_form_records()
        try:
            register_manifest(parse_manifest_text(_BASE + _FORMS, source="demo.toml"))

            hit = product_form_record("demo", "demo_usage")
            assert hit is not None
            assert hit.code == "demo_usage"
            assert product_form_record("demo", "not_declared") is None
            assert product_form_record("other", "demo_usage") is None
        finally:
            reset_product_form_records()


class TestProductManifestDefaults(UnitCase):
    """清单记录的缺省值。"""

    def test_manifest_without_forms_is_empty(self) -> None:
        """直接构造清单对象时该字段为空（向后兼容）。"""
        manifest = ProductManifest(product_key="demo")

        assert len(manifest.product_forms) == 0


class TestProductFormsProtocol(UnitCase):
    """第十一类声明的线格式往返与注册期校验。"""

    def test_wire_round_trip(self) -> None:
        """`declaration_wire()` → `record_from_wire()` 还原同一份声明（含字段明细）。"""
        manifest = parse_manifest_text(_BASE + _FORMS, source="demo.toml")
        record = manifest.product_forms[0]

        wire = declaration_wire("product_forms", record)
        restored = record_from_wire("product_forms", wire)

        assert restored == record
        # 字段项形态非法时跳过（不猜、不抛）：下发数据被外部改坏也只丢该字段
        broken = record_from_wire("product_forms", ConcurrentStableDict({"code": "demo_usage", "fields": ["x"]}))
        assert len(broken.fields) == 0

    def test_duplicate_code_in_view_rejected(self) -> None:
        """同一业务码装载两份不同声明即拒（合并视图拒绝择一）。"""
        reset_product_form_records()
        try:
            first = parse_manifest_text(_BASE + _FORMS, source="demo.toml").product_forms[0]
            register_product_form_records((first,))

            with pytest.raises(CatalogError, match="同业务码异值"):
                register_product_form_records((replace(first, name="另一个名字"),))
        finally:
            reset_product_form_records()

    def test_validation_rejects_bad_forms(self) -> None:
        """注册期五类反例：空业务码 / 同产品重复 / 跨产品撞键 / 空字段 / 字段键重复。"""
        base = parse_manifest_text(_BASE + _FORMS, source="demo.toml").product_forms[0]
        payload = DeclarationPayload(
            product_key="demo",
            service_key="demo",
            product_forms=ConcurrentStableFrozenList(
                (
                    replace(base, code=""),
                    replace(base, code="dup_code"),
                    replace(base, code="dup_code"),
                    replace(base, code="no_fields", fields=ConcurrentStableFrozenList()),
                    replace(
                        base,
                        code="dup_field",
                        fields=ConcurrentStableFrozenList(
                            (base.fields[0], base.fields[0]),
                        ),
                    ),
                    replace(base, code="taken"),
                )
            ),
        )
        snapshot = RegistrySnapshot(
            records=ConcurrentStableDict(
                {
                    "product_forms": ConcurrentStableList(
                        (replace(base, product_key="other", code="taken"),),
                    )
                }
            )
        )

        errors = _validate_declared_product_forms(payload, snapshot, label="产品 demo")
        text = "\n".join(errors)

        assert "业务码为空" in text
        assert "同一产品内业务码重复声明" in text
        assert "未声明任何字段" in text
        assert "字段键重复" in text
        assert "跨产品撞键" in text

"""表单动态校验真实实现（Kiwi 3181）：六类规则、必填跳过与选项集值域。

校验器读租户库的布局 / 属性 / 自建字段行，元数据经端口注入（平台库读面）。本用例用真库真会话
造属性行，并把「平台库表单元数据」以端口替身注入（只回字段清单，避免跨库依赖），逐条验证规则口径。
"""

from __future__ import annotations

# pyright: reportPrivateUsage=false, reportArgumentType=false
# 理由一（reportPrivateUsage）：本文件的最后两类用例直接调用校验器的**规则判定助手**
# （`_type_ok` / `_length_ok` / `_range_ok` / `_pattern_ok` / `_options_ok`）以覆盖「类型 × 值形态」的
# 各条真/假分支；这些助手不对外暴露，但经 `validate()` 逐条构造输入会把用例数放大数倍且可读性更差。
# 理由二（reportArgumentType）：元数据读面替身只实现校验器实际调用的 `load()`，快照字段按用例需要裁剪
# （协议完整形状由 `repositories/test_metadata.py` 的真实现用例保证），静态上不与 `FormMetadataPort` 同形。
from dataclasses import dataclass, field

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.formdesign.attrs import FieldAttrs
from bms_core.optionset.base import OptionItem
from bms_core.optionset.local import LocalOptionSetRegistry
from bms_core.optionset.manifest import ManifestOptionSet, OptionSetRecord
from bms_core.permission.field import BaseFieldPermissionProvider, FieldPermission
from bms_platform.domains.form_design.repositories.adapters import OptionSetAdapter
from bms_platform.domains.form_design.repositories.layout import (
    FieldAttrRepository,
    FieldExtRepository,
    FormLayoutRepository,
)
from bms_platform.domains.form_design.services.validator import LocalFormValidator
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3181)

_OPTION_SET_KEY = "bms.form_design.validator.status"
"""本用例独占的选项集标识。"""


@dataclass(frozen=True)
class _FieldView:
    """平台字段快照替身（校验器只读这五个字段）。"""

    field_key: str
    name: str
    type: str = "input"
    sort: int = 0
    status: str = "enabled"


@dataclass(frozen=True)
class _Snapshot:
    """表单元数据快照替身。"""

    form_code: str
    form_id: int
    fields: ConcurrentStableFrozenList[_FieldView] = field(
        default_factory=lambda: ConcurrentStableFrozenList[_FieldView]()
    )
    table_name: str | None = None


class _MetadataPort:
    """元数据读面替身：按构造快照回带（None 表示不可定制）。"""

    def __init__(self, snapshot: _Snapshot | None) -> None:
        """初始化。

        Args:
            snapshot: 快照（None 表示业务码不可定制）。
        """
        self._snapshot = snapshot

    async def load(self, form_code: str) -> _Snapshot | None:
        """回带构造时给定的快照。

        Args:
            form_code: 表单标识（替身忽略）。

        Returns:
            _Snapshot | None: 快照。
        """
        del form_code
        return self._snapshot


class _FieldPermissionProvider(BaseFieldPermissionProvider):
    """字段权限求值替身：按构造清单回带收窄项。"""

    auto_register = False

    def __init__(self, permissions: ConcurrentStableFrozenList[FieldPermission]) -> None:
        """初始化。

        Args:
            permissions: 收窄项清单。
        """
        self._permissions = permissions

    async def resolve(
        self, *, role_ids: ConcurrentStableSet[int], form_ids: ConcurrentStableSet[int]
    ) -> ConcurrentStableList[FieldPermission]:
        """回带构造时给定的收窄项。

        Args:
            role_ids: 角色集（替身忽略）。
            form_ids: 表单集（替身忽略）。

        Returns:
            ConcurrentStableList[FieldPermission]: 收窄项。
        """
        del role_ids, form_ids
        return ConcurrentStableList(self._permissions)


def _option_sets() -> OptionSetAdapter:
    """登记本用例的选项集并包成端口。

    Returns:
        OptionSetAdapter: 选项集端口。
    """
    registry = LocalOptionSetRegistry()
    registry.register(
        ManifestOptionSet(
            OptionSetRecord(
                option_set_key=_OPTION_SET_KEY,
                name="测试状态",
                items=ConcurrentStableFrozenList(
                    (OptionItem(value="enabled", label="启用"), OptionItem(value="disabled", label="停用"))
                ),
            )
        )
    )
    return OptionSetAdapter(registry)


class TestValidatorGates(PlatformTenantDbCase):
    """放行前提：不可定制 / 无任何配置。"""

    def _validator(
        self, *, form_id: int = 1, fields: ConcurrentStableFrozenList[_FieldView] | None = None
    ) -> LocalFormValidator:
        """构造校验器（元数据替身 + 真仓储 + 真选项集）。

        Args:
            form_id: 表单主键。
            fields: 平台字段清单（None 表示有一行占位字段）。

        Returns:
            LocalFormValidator: 校验器实例。
        """
        snapshot = _Snapshot(
            form_code="ns_form",
            form_id=form_id,
            fields=fields
            if fields is not None
            else ConcurrentStableFrozenList((_FieldView(field_key="name", name="名称"),)),
        )
        return LocalFormValidator(
            session=self.session,
            layouts=FormLayoutRepository(self.session),
            attrs=FieldAttrRepository(self.session),
            ext_fields=FieldExtRepository(self.session),
            metadata=_MetadataPort(snapshot),
            option_sets=_option_sets(),
            role_types=ConcurrentStableList((("custom", 1),)),
        )

    def _validator_without_metadata(self) -> LocalFormValidator:
        """构造「业务码不可定制」的校验器。

        Returns:
            LocalFormValidator: 校验器实例。
        """
        return LocalFormValidator(
            session=self.session,
            layouts=FormLayoutRepository(self.session),
            attrs=FieldAttrRepository(self.session),
            ext_fields=FieldExtRepository(self.session),
            metadata=_MetadataPort(None),
            option_sets=_option_sets(),
            role_types=ConcurrentStableList(),
        )

    async def test_unknown_form_passes(self) -> None:
        """业务码不可定制时完全放行（不阻断既有模块）。"""
        result = await self._validator_without_metadata().validate(
            self.slug("absent"), ConcurrentStableDict({"name": 1})
        )

        assert result.valid
        assert not result.errors

    async def test_no_layout_and_no_attrs_passes(self) -> None:
        """无任何布局 / 属性配置时完全放行。"""
        result = await self._validator().validate(self.slug("empty"), ConcurrentStableDict({"name": 1}))

        assert result.valid
        assert not result.errors

    async def test_describe_mentions_layout(self) -> None:
        """元信息描述说明实现口径（按生效布局 / 属性）。"""
        assert "布局" in self._validator().describe()

    async def test_required_error_reported_with_field_key(self) -> None:
        """属性行存在即进入校验：必填缺失报 `required` 且带字段键。"""
        form_code = self.slug("req")
        await self.create_form_field_attr(form_code=form_code, field_key="name", attrs={"required": True})

        result = await self._validator().validate(form_code, ConcurrentStableDict())

        assert not result.valid
        assert [(error.field_key, error.rule) for error in result.errors] == [("name", "required")]

    async def test_skip_required_keys(self) -> None:
        """显式跳过清单内的字段不报必填。"""
        form_code = self.slug("skip")
        await self.create_form_field_attr(form_code=form_code, field_key="name", attrs={"required": True})

        result = await self._validator().validate(
            form_code,
            ConcurrentStableDict(),
            skip_required_keys=ConcurrentStableFrozenList(("name",)),
        )

        assert result.valid


class TestValidatorRules(PlatformTenantDbCase):
    """六类规则的判定口径。"""

    async def test_number_field_rejects_text(self) -> None:
        """数值字段传字符串即 `type` 错误。"""
        form_code = self.slug("num")
        field_key = self.slug("num")
        await self.create_form_field_attr(form_code=form_code, field_key=field_key, attrs={})
        snapshot = _Snapshot(
            form_code=form_code,
            form_id=1,
            fields=ConcurrentStableFrozenList((_FieldView(field_key=field_key, name="数值", type="number"),)),
        )
        validator = LocalFormValidator(
            session=self.session,
            layouts=FormLayoutRepository(self.session),
            attrs=FieldAttrRepository(self.session),
            ext_fields=FieldExtRepository(self.session),
            metadata=_MetadataPort(snapshot),
            option_sets=_option_sets(),
            role_types=ConcurrentStableList((("custom", 1),)),
        )

        result = await validator.validate(form_code, ConcurrentStableDict({field_key: "abc"}))

        assert [(error.field_key, error.rule) for error in result.errors] == [(field_key, "type")]

    async def test_length_rule(self) -> None:
        """长度超上限报 `length`。"""
        form_code = self.slug("len")
        field_key = self.slug("len")
        await self.create_form_field_attr(
            form_code=form_code,
            field_key=field_key,
            attrs={"rules": [{"kind": "length", "min": 1, "max": 2}]},
        )
        snapshot = _Snapshot(
            form_code=form_code,
            form_id=1,
            fields=ConcurrentStableFrozenList((_FieldView(field_key=field_key, name="长度"),)),
        )
        validator = LocalFormValidator(
            session=self.session,
            layouts=FormLayoutRepository(self.session),
            attrs=FieldAttrRepository(self.session),
            ext_fields=FieldExtRepository(self.session),
            metadata=_MetadataPort(snapshot),
            option_sets=_option_sets(),
            role_types=ConcurrentStableList((("custom", 1),)),
        )

        too_long = await validator.validate(form_code, ConcurrentStableDict({field_key: "abc"}))
        fits = await validator.validate(form_code, ConcurrentStableDict({field_key: "ab"}))

        assert [(error.rule) for error in too_long.errors] == ["length"]
        assert fits.valid

    async def test_range_rule(self) -> None:
        """数值超范围报 `range`。"""
        form_code = self.slug("range")
        field_key = self.slug("range")
        await self.create_form_field_attr(
            form_code=form_code,
            field_key=field_key,
            attrs={"rules": [{"kind": "range", "min": 1, "max": 5}]},
        )
        snapshot = _Snapshot(
            form_code=form_code,
            form_id=1,
            fields=ConcurrentStableFrozenList((_FieldView(field_key=field_key, name="范围", type="number"),)),
        )
        validator = LocalFormValidator(
            session=self.session,
            layouts=FormLayoutRepository(self.session),
            attrs=FieldAttrRepository(self.session),
            ext_fields=FieldExtRepository(self.session),
            metadata=_MetadataPort(snapshot),
            option_sets=_option_sets(),
            role_types=ConcurrentStableList((("custom", 1),)),
        )

        out_of_range = await validator.validate(form_code, ConcurrentStableDict({field_key: 9}))
        in_range = await validator.validate(form_code, ConcurrentStableDict({field_key: 3}))

        assert [error.rule for error in out_of_range.errors] == ["range"]
        assert in_range.valid

    async def test_pattern_rule(self) -> None:
        """正则不匹配报 `pattern`（全匹配语义）。"""
        form_code = self.slug("pat")
        field_key = self.slug("pat")
        await self.create_form_field_attr(
            form_code=form_code,
            field_key=field_key,
            attrs={"rules": [{"kind": "pattern", "pattern": "[a-z]+"}]},
        )
        snapshot = _Snapshot(
            form_code=form_code,
            form_id=1,
            fields=ConcurrentStableFrozenList((_FieldView(field_key=field_key, name="正则"),)),
        )
        validator = LocalFormValidator(
            session=self.session,
            layouts=FormLayoutRepository(self.session),
            attrs=FieldAttrRepository(self.session),
            ext_fields=FieldExtRepository(self.session),
            metadata=_MetadataPort(snapshot),
            option_sets=_option_sets(),
            role_types=ConcurrentStableList((("custom", 1),)),
        )

        bad = await validator.validate(form_code, ConcurrentStableDict({field_key: "AB1"}))
        good = await validator.validate(form_code, ConcurrentStableDict({field_key: "abc"}))

        assert [error.rule for error in bad.errors] == ["pattern"]
        assert good.valid

    async def test_options_rule_uses_self_field_option_set(self) -> None:
        """自建字段的选项集值域校验（多选逐项）。"""
        form_code = self.slug("opt")
        row = await self.create_ext_field(
            form_code=form_code,
            suffix="opt",
            field_type="option_multi",
            option_set_key=_OPTION_SET_KEY,
        )
        await self.create_form_field_attr(form_code=form_code, field_key=row.field_key, attrs={})
        snapshot = _Snapshot(form_code=form_code, form_id=1)
        validator = LocalFormValidator(
            session=self.session,
            layouts=FormLayoutRepository(self.session),
            attrs=FieldAttrRepository(self.session),
            ext_fields=FieldExtRepository(self.session),
            metadata=_MetadataPort(snapshot),
            option_sets=_option_sets(),
            role_types=ConcurrentStableList((("custom", 1),)),
        )

        bad = await validator.validate(form_code, ConcurrentStableDict({row.field_key: ["nope"]}))
        good = await validator.validate(form_code, ConcurrentStableDict({row.field_key: ["enabled"]}))

        assert [error.rule for error in bad.errors] == ["options"]
        assert good.valid


class TestValidatorPermission(PlatformTenantDbCase):
    """字段权限叠加：不可见剔除、不可编辑跳过必填。"""

    def _validator(self, *, form_code: str, field_key: str) -> LocalFormValidator:
        """构造带字段权限替身的校验器。

        Args:
            form_code: 表单标识。
            field_key: 属性行的字段键。

        Returns:
            LocalFormValidator: 校验器实例。
        """
        snapshot = _Snapshot(
            form_code=form_code,
            form_id=1,
            fields=ConcurrentStableFrozenList(
                (_FieldView(field_key=field_key, name="名称"), _FieldView(field_key=self.slug("other"), name="其它"))
            ),
        )
        provider = _FieldPermissionProvider(
            ConcurrentStableFrozenList(
                (
                    FieldPermission(form_id=1, field_key=field_key, visible=False, editable=False),
                    FieldPermission(form_id=1, field_key=self.slug("other"), visible=True, editable=False),
                )
            )
        )
        return LocalFormValidator(
            session=self.session,
            layouts=FormLayoutRepository(self.session),
            attrs=FieldAttrRepository(self.session),
            ext_fields=FieldExtRepository(self.session),
            metadata=_MetadataPort(snapshot),
            option_sets=_option_sets(),
            field_permissions=provider,
            role_types=ConcurrentStableList((("custom", 1),)),
        )

    async def test_invisible_field_excluded(self) -> None:
        """不可见字段从校验清单剔除，其必填不报。"""
        form_code = self.slug("perm")
        field_key = self.slug("perm")
        await self.create_form_field_attr(form_code=form_code, field_key=field_key, attrs={"required": True})

        result = await self._validator(form_code=form_code, field_key=field_key).validate(
            form_code, ConcurrentStableDict()
        )

        assert result.valid

    async def test_uneditable_field_skips_required(self) -> None:
        """不可编辑字段的必填校验跳过（写时由权限侧拒绝）。"""
        form_code = self.slug("perm2")
        other_key = self.slug("other")
        await self.create_form_field_attr(form_code=form_code, field_key=other_key, attrs={"required": True})

        result = await self._validator(form_code=form_code, field_key=self.slug("perm")).validate(
            form_code, ConcurrentStableDict()
        )

        assert result.valid

    async def test_role_layer_attrs_win(self) -> None:
        """角色视图层有布局时按该层属性校验（属性与布局同层同源）。"""
        form_code = self.slug("perm3")
        field_key = self.slug("name")
        await self.create_form_layout(
            form_code=form_code,
            scope="role",
            role_id=1,
            layout_config={
                "main": {
                    "sections": [
                        {
                            "key": "s1",
                            "title": "基本信息",
                            "columns": 2,
                            "fields": [{"key": field_key}],
                        }
                    ]
                }
            },
        )
        await self.create_form_field_attr(
            form_code=form_code, field_key=field_key, scope="role", role_id=1, attrs={"required": True}
        )
        snapshot = _Snapshot(
            form_code=form_code,
            form_id=1,
            fields=ConcurrentStableFrozenList((_FieldView(field_key=field_key, name="名"),)),
        )
        validator = LocalFormValidator(
            session=self.session,
            layouts=FormLayoutRepository(self.session),
            attrs=FieldAttrRepository(self.session),
            ext_fields=FieldExtRepository(self.session),
            metadata=_MetadataPort(snapshot),
            option_sets=_option_sets(),
            role_types=ConcurrentStableList((("custom", 1),)),
        )

        result = await validator.validate(form_code, ConcurrentStableDict())

        assert [(error.field_key, error.rule) for error in result.errors] == [(field_key, "required")]

    async def test_non_required_rule_skips_empty_value(self) -> None:
        """非必填规则遇空值跳过（长度规则不把「未填」当违规）。"""
        form_code = self.slug("skip2")
        field_key = self.slug("name")
        await self.create_form_field_attr(
            form_code=form_code,
            field_key=field_key,
            attrs={"rules": [{"kind": "length", "min": 2, "max": 4}]},
        )
        snapshot = _Snapshot(
            form_code=form_code,
            form_id=1,
            fields=ConcurrentStableFrozenList((_FieldView(field_key=field_key, name="名"),)),
        )
        validator = LocalFormValidator(
            session=self.session,
            layouts=FormLayoutRepository(self.session),
            attrs=FieldAttrRepository(self.session),
            ext_fields=FieldExtRepository(self.session),
            metadata=_MetadataPort(snapshot),
            option_sets=_option_sets(),
            role_types=ConcurrentStableList((("custom", 1),)),
        )

        result = await validator.validate(form_code, ConcurrentStableDict())

        assert result.valid

    async def test_tenant_attrs_without_layout_layer(self) -> None:
        """租户层只有属性、无布局行时仍取该层属性（第二循环兜底）。"""
        form_code = self.slug("perm4")
        field_key = self.slug("name")
        await self.create_form_field_attr(
            form_code=form_code, field_key=field_key, scope="tenant", attrs={"required": True}
        )
        snapshot = _Snapshot(
            form_code=form_code,
            form_id=1,
            fields=ConcurrentStableFrozenList((_FieldView(field_key=field_key, name="名"),)),
        )
        validator = LocalFormValidator(
            session=self.session,
            layouts=FormLayoutRepository(self.session),
            attrs=FieldAttrRepository(self.session),
            ext_fields=FieldExtRepository(self.session),
            metadata=_MetadataPort(snapshot),
            option_sets=_option_sets(),
            role_types=ConcurrentStableList(),
        )

        result = await validator.validate(form_code, ConcurrentStableDict())

        assert [(error.field_key, error.rule) for error in result.errors] == [(field_key, "required")]

    async def test_visible_narrowing_keeps_field(self) -> None:
        """收窄项 `visible=True` 时不进不可见集合（字段照常校验）。"""
        form_code = self.slug("perm5")
        field_key = self.slug("name")
        await self.create_form_field_attr(form_code=form_code, field_key=field_key, attrs={"required": True})
        snapshot = _Snapshot(
            form_code=form_code,
            form_id=1,
            fields=ConcurrentStableFrozenList((_FieldView(field_key=field_key, name="名"),)),
        )
        provider = _FieldPermissionProvider(
            ConcurrentStableFrozenList((FieldPermission(form_id=1, field_key=field_key, visible=True, editable=True),))
        )
        validator = LocalFormValidator(
            session=self.session,
            layouts=FormLayoutRepository(self.session),
            attrs=FieldAttrRepository(self.session),
            ext_fields=FieldExtRepository(self.session),
            metadata=_MetadataPort(snapshot),
            option_sets=_option_sets(),
            field_permissions=provider,
            role_types=ConcurrentStableList((("custom", 1),)),
        )

        result = await validator.validate(form_code, ConcurrentStableDict())

        assert [(error.field_key, error.rule) for error in result.errors] == [(field_key, "required")]

    async def test_layers_without_snapshot_are_skipped(self) -> None:
        """只有角色层属性、租户与平台层无行时逐层跳过（不报错、不清空判定）。"""
        form_code = self.slug("perm6")
        field_key = self.slug("name")
        await self.create_form_field_attr(
            form_code=form_code, field_key=field_key, scope="role", role_id=9, attrs={"required": True}
        )
        snapshot = _Snapshot(
            form_code=form_code,
            form_id=1,
            fields=ConcurrentStableFrozenList((_FieldView(field_key=field_key, name="名"),)),
        )
        validator = LocalFormValidator(
            session=self.session,
            layouts=FormLayoutRepository(self.session),
            attrs=FieldAttrRepository(self.session),
            ext_fields=FieldExtRepository(self.session),
            metadata=_MetadataPort(snapshot),
            option_sets=_option_sets(),
            role_types=ConcurrentStableList(),
        )

        result = await validator.validate(form_code, ConcurrentStableDict())

        assert result.valid


class TestValidatorRuleHelpers(PlatformTenantDbCase):
    """规则判定助手（各类型的真 / 假两侧）。"""

    def _validator(self) -> LocalFormValidator:
        """构造一个不触库的校验器（只调规则帮手）。

        Returns:
            LocalFormValidator: 校验器实例。
        """
        return LocalFormValidator(
            session=self.session,
            layouts=FormLayoutRepository(self.session),
            attrs=FieldAttrRepository(self.session),
            ext_fields=FieldExtRepository(self.session),
            metadata=_MetadataPort(_Snapshot(form_code="ns_form", form_id=1)),
            option_sets=_option_sets(),
        )

    async def test_type_ok_each_kind(self) -> None:
        """文本 / 数值 / 开关 / 多选四类按实例判定，未知类型放行。"""
        validator = self._validator()

        assert validator._type_ok("text", "abc") is True
        assert validator._type_ok("text", 3) is False
        assert validator._type_ok("number", 3) is True
        assert validator._type_ok("number", True) is False
        assert validator._type_ok("switch", True) is True
        assert validator._type_ok("switch", "true") is False
        assert validator._type_ok("option_multi", ["a"]) is True
        assert validator._type_ok("option_multi", "a") is False
        assert validator._type_ok("option_multi", [1]) is False
        assert validator._type_ok("datetime", "任意") is True

    async def test_length_ok_bounds(self) -> None:
        """长度规则：字符串 / 数组按元素数，其它值放行；下限与上限两侧都判。"""
        validator = self._validator()

        assert validator._length_ok("ab", 1, 3) is True
        assert validator._length_ok("abcd", 1, 3) is False
        assert validator._length_ok("ab", 3, None) is False
        assert validator._length_ok(("a", "b"), 1, 3) is True
        assert validator._length_ok(3, 1, 3) is True

    async def test_range_ok_bounds(self) -> None:
        """范围规则：数值比大小，布尔与非数值放行。"""
        validator = self._validator()

        assert validator._range_ok(3, 1, 5) is True
        assert validator._range_ok(9, 1, 5) is False
        assert validator._range_ok(0, 1, None) is False
        assert validator._range_ok(True, 1, 5) is True
        assert validator._range_ok("x", 1, 5) is True

    async def test_pattern_ok_full_match(self) -> None:
        """正则全匹配；非字符串或无 pattern 放行。"""
        validator = self._validator()

        assert validator._pattern_ok("abc", "[a-z]+") is True
        assert validator._pattern_ok("ABC", "[a-z]+") is False
        assert validator._pattern_ok(1, "[a-z]+") is True
        assert validator._pattern_ok("任意", None) is True

    async def test_options_ok_single_and_multi(self) -> None:
        """选项集值域：单选比单值、多选逐项、无选项集来源放行。"""
        validator = self._validator()

        assert validator._options_ok("enabled", "option", None, FieldAttrs(option_set_key=_OPTION_SET_KEY)) is True
        assert validator._options_ok("nope", "option", None, FieldAttrs(option_set_key=_OPTION_SET_KEY)) is False
        assert (
            validator._options_ok(
                ["enabled", "disabled"], "option_multi", None, FieldAttrs(option_set_key=_OPTION_SET_KEY)
            )
            is True
        )
        assert (
            validator._options_ok(["nope"], "option_multi", None, FieldAttrs(option_set_key=_OPTION_SET_KEY)) is False
        )
        assert validator._options_ok("任意", "option", None, FieldAttrs()) is True

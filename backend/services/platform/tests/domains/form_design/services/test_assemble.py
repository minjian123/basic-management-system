"""表单生效布局组装（Kiwi 3177）：层级归集 → 三级解析 → 字段合并 → 权限剔除 → 空回退。

`assemble.py` 是渲染路径的纯函数层（不取库、不取应用），故本用例直接构造行对象与布局值对象，
逐条覆盖三级解析的各层命中、角色候选的两条落点、以及「布局引用被全部剔除后仍能下发」的边界。
"""

from __future__ import annotations

import json
from typing import cast

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.formdesign.attrs import FieldAttrs
from bms_core.formdesign.layout import (
    FormLayout,
    LayoutDetailColumn,
    LayoutDictAdvanced,
    LayoutFieldRef,
    LayoutGroup,
    LayoutMain,
    LayoutQuery,
    LayoutSection,
    empty_layout,
    is_layout_empty,
)
from bms_core.models.platform.form_design import SysFieldExt, SysFormFieldAttr, SysFormLayout
from bms_platform.domains.form_design.services.assemble import (
    AssembledLayout,
    LevelSnapshot,
    assemble_layout,
    collect_levels,
    merge_fields,
    pick_role_level,
    strip_invisible,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3177)

_FORM_CODE = "ns_form"

_EMPTY_HIDDEN: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList()
"""空不可见字段键（方法默认值用模块常量，避免签名里调构造触发 B008）。"""


def _section(
    *keys: str, key: str = "s1", groups: ConcurrentStableFrozenList[LayoutGroup] | None = None
) -> LayoutSection:
    """构造一个布局分区。

    Args:
        *keys: 分区内字段键（顺序即布局顺序）。
        key: 分区键。
        groups: 可选分组（缺省空）。

    Returns:
        LayoutSection: 布局分区。
    """
    return LayoutSection(
        key=key,
        title="分区",
        columns=2,
        fields=ConcurrentStableFrozenList(LayoutFieldRef(key=item) for item in keys),
        groups=groups if groups is not None else ConcurrentStableFrozenList(),
    )


def _layout(*sections: LayoutSection, **kwargs: object) -> FormLayout:
    """构造一个表单布局。

    Args:
        *sections: 分区（顺序即布局顺序）。
        **kwargs: `query` / `detail` / `dict_advanced` 可选部分。

    Returns:
        FormLayout: 布局值对象。
    """
    return FormLayout(
        main=LayoutMain(label_position="top", sections=ConcurrentStableFrozenList(sections)),
        query=kwargs.get("query"),  # type: ignore[arg-type]
        detail=kwargs.get("detail"),  # type: ignore[arg-type]
        dict_advanced=kwargs.get("dict_advanced"),  # type: ignore[arg-type]
    )


def _layout_row(*, scope: str, role_id: int = 0, layout: FormLayout | None) -> SysFormLayout:
    """构造一条布局行（未落库）。

    Args:
        scope: 层级。
        role_id: 角色主键。
        layout: 布局（None 表示空配置）。

    Returns:
        SysFormLayout: 布局行。
    """
    return SysFormLayout(
        form_code=_FORM_CODE,
        scope=scope,
        role_id=role_id,
        layout_config=json.dumps({"main": {"sections": []}} if layout is None else _to_config(layout)),
        status="enabled",
    )


def _to_config(layout: FormLayout) -> object:
    """把布局转成可写入行的配置字典。

    Args:
        layout: 布局。

    Returns:
        dict[str, object]: 配置（最小可用形态）。
    """
    from bms_core.formdesign.layout import layout_to_config

    return dict(layout_to_config(layout))


def _attr_row(*, scope: str, role_id: int = 0, field_key: str, required: bool = True) -> SysFormFieldAttr:
    """构造一条属性行（未落库）。

    Args:
        scope: 层级。
        role_id: 角色主键。
        field_key: 字段键。
        required: 是否必填。

    Returns:
        SysFormFieldAttr: 属性行。
    """
    return SysFormFieldAttr(
        form_code=_FORM_CODE,
        scope=scope,
        role_id=role_id,
        field_key=field_key,
        attrs=json.dumps({"required": required}),
    )


def _ext_row(*, field_key: str, sort: int = 0, status: str = "enabled", ddl_status: str = "active") -> SysFieldExt:
    """构造一条自建字段行（未落库）。

    Args:
        field_key: 字段键。
        sort: 排序。
        status: 启用状态。
        ddl_status: 建列生命周期。

    Returns:
        SysFieldExt: 自建字段行。
    """
    return SysFieldExt(
        form_code=_FORM_CODE,
        field_key=field_key,
        name=f"名-{field_key}",
        type="text",
        column_name=f"ext_{field_key}",
        table_name="sys_role",
        ddl_status=ddl_status,
        sort=sort,
        status=status,
    )


def _platform_fields(*keys: str) -> ConcurrentStableList[ConcurrentStableDict[str, object]]:
    """构造平台字段项清单。

    Args:
        *keys: 字段键。

    Returns:
        ConcurrentStableList[ConcurrentStableDict[str, object]]: 平台字段项。
    """
    return ConcurrentStableList(
        ConcurrentStableDict(
            {"key": key, "label": f"标-{key}", "type": "input", "group": "platform", "sort": 0, "status": "active"}
        )
        for key in keys
    )


class TestCollectLevels(PlatformUnitCase):
    """按层级归集库行。"""

    async def test_three_scopes_always_present(self) -> None:
        """三个层级键恒存在（无行也是空映射）。"""
        levels = collect_levels(layouts=ConcurrentStableList(), attr_rows=ConcurrentStableList())

        assert list(levels) == ["platform", "tenant", "role"]
        assert all(not scope_map for scope_map in levels.values())

    async def test_layout_and_attrs_joined_by_level(self) -> None:
        """同层同角色的布局与属性合并进同一快照。"""
        levels = collect_levels(
            layouts=ConcurrentStableList((_layout_row(scope="tenant", layout=_layout(_section("a"))),)),
            attr_rows=ConcurrentStableList((_attr_row(scope="tenant", field_key="a"),)),
        )

        snapshot = levels["tenant"].get(0)

        assert snapshot is not None
        assert snapshot.layout is not None
        assert list(snapshot.attrs) == ["a"]

    async def test_multiple_attrs_same_level_share_bucket(self) -> None:
        """同一层级多行属性归入同一桶（第二条复用已建桶，不覆盖首条）。"""
        levels = collect_levels(
            layouts=ConcurrentStableList(),
            attr_rows=ConcurrentStableList(
                (_attr_row(scope="tenant", field_key="a"), _attr_row(scope="tenant", field_key="b"))
            ),
        )

        snapshot = levels["tenant"].get(0)

        assert snapshot is not None
        assert list(snapshot.attrs) == ["a", "b"]

    async def test_attrs_without_layout_still_hit(self) -> None:
        """只有属性、无布局的层也要能命中（属性独立于布局存在）。"""
        levels = collect_levels(
            layouts=ConcurrentStableList(),
            attr_rows=ConcurrentStableList((_attr_row(scope="role", role_id=5, field_key="a"),)),
        )

        snapshot = levels["role"].get(5)

        assert snapshot is not None
        assert snapshot.layout is None
        assert list(snapshot.attrs) == ["a"]


class TestPickRoleLevel(PlatformUnitCase):
    """角色候选选取。"""

    async def test_empty_candidates(self) -> None:
        """无候选回（None, None）。"""
        assert pick_role_level(candidates=ConcurrentStableList()) == (None, None)

    async def test_priority_beats_role_id(self) -> None:
        """按角色类型优先级取：内置系统管理员优先于自定义角色。"""
        custom = _layout(_section("a"))
        system = _layout(_section("b"))

        picked = pick_role_level(
            candidates=ConcurrentStableList(
                (("custom", 1, custom), ("system", 9, system)),
            )
        )

        assert picked == (9, system)

    async def test_empty_layout_skipped(self) -> None:
        """空布局的角色视图跳过（继续下一候选）。"""
        picked = pick_role_level(candidates=ConcurrentStableList((("system", 9, empty_layout()),)))

        assert picked == (None, None)

    async def test_missing_layout_treated_as_empty(self) -> None:
        """布局为 None 的候选不参与命中。"""
        assert pick_role_level(candidates=ConcurrentStableList((("custom", 3, None),))) == (None, None)


class TestMergeFields(PlatformUnitCase):
    """平台字段与自建字段合并。"""

    async def test_order_by_sort_then_key(self) -> None:
        """合并后按 `sort` 升序、同序按字段键升序。"""
        merged = merge_fields(
            platform_fields=_platform_fields("b", "a"),
            ext_fields=ConcurrentStableList((_ext_row(field_key="c", sort=-1),)),
            attrs=ConcurrentStableDict(),
        )

        assert [item["key"] for item in merged] == ["c", "a", "b"]

    async def test_attrs_applied_to_both_sources(self) -> None:
        """属性按字段键叠加到平台字段与自建字段。"""
        merged = merge_fields(
            platform_fields=_platform_fields("a"),
            ext_fields=ConcurrentStableList((_ext_row(field_key="x"),)),
            attrs=ConcurrentStableDict({"a": FieldAttrs(required=True), "x": FieldAttrs(placeholder="请输入")}),
        )

        by_key = {str(item["key"]): item for item in merged}
        attrs_a = cast("ConcurrentStableDict[str, object]", by_key["a"]["attrs"])
        attrs_x = cast("ConcurrentStableDict[str, object]", by_key["x"]["attrs"])
        assert attrs_a["required"] is True
        assert attrs_x["placeholder"] == "请输入"

    async def test_ext_field_disabled_flags(self) -> None:
        """自建字段停用或建列未生效时标记不可拖入，状态原样带出。"""
        merged = merge_fields(
            platform_fields=ConcurrentStableList(),
            ext_fields=ConcurrentStableList(
                (
                    _ext_row(field_key="pending", ddl_status="pending"),
                    _ext_row(field_key="off", status="disabled"),
                    _ext_row(field_key="ok"),
                )
            ),
            attrs=ConcurrentStableDict(),
        )

        by_key = {item["key"]: item for item in merged}
        assert by_key["pending"]["disabled"] is True
        assert by_key["off"]["disabled"] is True
        assert by_key["ok"]["disabled"] is False
        assert by_key["ok"]["group"] == "tenant"

    async def test_platform_group_kept(self) -> None:
        """平台字段保留原分组与状态（不被自建字段口径覆盖）。"""
        merged = merge_fields(
            platform_fields=_platform_fields("a"),
            ext_fields=ConcurrentStableList(),
            attrs=ConcurrentStableDict(),
        )

        assert merged[0]["group"] == "platform"
        assert merged[0]["label"] == "标-a"


class TestStripInvisible(PlatformUnitCase):
    """权限剔除（布局全部引用）。"""

    async def test_no_hidden_returns_same_layout(self) -> None:
        """无不可见字段时原样返回同一对象。"""
        layout = _layout(_section("a"))

        assert strip_invisible(layout=layout, hidden_keys=ConcurrentStableFrozenList()) is layout

    async def test_section_and_group_refs_stripped(self) -> None:
        """分区内引用与分组引用都被剔除；分组剔空后整组消失。"""
        layout = _layout(
            _section(
                "a",
                "b",
                groups=ConcurrentStableFrozenList(
                    (
                        LayoutGroup(
                            key="g1", title="组一", fields=ConcurrentStableFrozenList((LayoutFieldRef(key="a"),))
                        ),
                        LayoutGroup(
                            key="g2",
                            title="组二",
                            fields=ConcurrentStableFrozenList((LayoutFieldRef(key="b"), LayoutFieldRef(key="c"))),
                        ),
                    )
                ),
            )
        )

        stripped = strip_invisible(layout=layout, hidden_keys=ConcurrentStableFrozenList(("a",)))

        section = stripped.main.sections[0]
        assert [ref.key for ref in section.fields] == ["b"]
        assert [group.key for group in section.groups] == ["g2"]
        assert [ref.key for ref in section.groups[0].fields] == ["b", "c"]

    async def test_query_detail_advanced_stripped(self) -> None:
        """查询区 / 明细列 / 字典高级查询一并剔除；剔空即置 None。"""
        layout = _layout(
            _section("a"),
            query=LayoutQuery(fields=ConcurrentStableFrozenList(("a", "b"))),
            detail=ConcurrentStableFrozenList((LayoutDetailColumn(key="a"), LayoutDetailColumn(key="c"))),
            dict_advanced=LayoutDictAdvanced(
                fields=ConcurrentStableFrozenList(("a",)),
                operators=ConcurrentStableFrozenList(("eq",)),
                columns=ConcurrentStableFrozenList(("a",)),
                scheme="default",
            ),
        )

        stripped = strip_invisible(layout=layout, hidden_keys=ConcurrentStableFrozenList(("a",)))

        assert stripped.query is not None
        assert list(stripped.query.fields) == ["b"]
        assert stripped.detail is not None
        assert [column.key for column in stripped.detail] == ["c"]
        assert stripped.dict_advanced is not None
        assert list(stripped.dict_advanced.fields) == []
        assert list(stripped.dict_advanced.columns) == []

    async def test_empty_parts_become_none(self) -> None:
        """查询区 / 明细 / 高级查询被剔空后置 None（前端按未配置处理）。"""
        layout = _layout(
            _section("a"),
            query=LayoutQuery(fields=ConcurrentStableFrozenList(("a",))),
            detail=ConcurrentStableFrozenList((LayoutDetailColumn(key="a"),)),
            dict_advanced=LayoutDictAdvanced(fields=ConcurrentStableFrozenList(("a",))),
        )

        stripped = strip_invisible(layout=layout, hidden_keys=ConcurrentStableFrozenList(("a",)))

        assert stripped.query is None
        assert stripped.detail is None
        assert stripped.dict_advanced is None


class TestAssembleLayout(PlatformUnitCase):
    """三级解析与下发形态。"""

    def _levels(
        self, **rows: ConcurrentStableList[SysFormLayout]
    ) -> ConcurrentStableDict[str, ConcurrentStableDict[int, LevelSnapshot]]:
        """按给定层级行归集。

        Args:
            **rows: 层级 → 布局行清单。

        Returns:
            ConcurrentStableDict[str, ConcurrentStableDict[int, LevelSnapshot]]: 层级归集。
        """
        flattened: ConcurrentStableList[SysFormLayout] = ConcurrentStableList()
        for items in rows.values():
            for item in items:
                flattened.add(item)
        return collect_levels(layouts=flattened, attr_rows=ConcurrentStableList())

    def _assemble(
        self,
        *,
        levels: ConcurrentStableDict[str, ConcurrentStableDict[int, LevelSnapshot]],
        level: str = "role",
        role_hint: tuple[int | None, FormLayout | None] = (None, None),
        hidden: ConcurrentStableFrozenList[str] = _EMPTY_HIDDEN,
    ) -> AssembledLayout:
        """按给定层级集合组装。

        Args:
            levels: 层级归集。
            level: 请求层级。
            role_hint: （角色主键, 角色布局）。
            hidden: 不可见字段键。

        Returns:
            AssembledLayout: 组装结果。
        """
        return assemble_layout(
            levels=levels,
            level=level,
            role_hint=role_hint,
            platform_fields=_platform_fields("a", "b"),
            ext_fields=ConcurrentStableList(),
            hidden_keys=hidden,
            permissions=ConcurrentStableDict(),
            option_sets=ConcurrentStableFrozenList(),
        )

    async def test_role_level_hit(self) -> None:
        """角色视图命中：来源角色、不回退。"""
        role_layout = _layout(_section("a"))
        levels = self._levels(role=ConcurrentStableList((_layout_row(scope="role", role_id=5, layout=role_layout),)))

        assembled = self._assemble(levels=levels, role_hint=(5, role_layout))

        assert (assembled.source, assembled.fallback) == ("role", False)
        assert [ref.key for ref in assembled.layout.main.sections[0].fields] == ["a"]

    async def test_role_hint_without_row_uses_hint_layout(self) -> None:
        """有角色布局但库里无对应行时仍按角色视图下发（属性为空）。"""
        role_layout = _layout(_section("b"))
        levels = self._levels()

        assembled = self._assemble(levels=levels, role_hint=(9, role_layout))

        assert (assembled.source, assembled.fallback) == ("role", False)

    async def test_role_row_with_attrs_only_falls_back_to_hint(self) -> None:
        """库里该角色只有属性行时取属性、布局用候选布局（不因缺布局行而跳级）。"""
        role_layout = _layout(_section("b"))
        levels = collect_levels(
            layouts=ConcurrentStableList(),
            attr_rows=ConcurrentStableList((_attr_row(scope="role", role_id=5, field_key="a"),)),
        )

        assembled = self._assemble(levels=levels, role_hint=(5, role_layout))

        assert (assembled.source, assembled.fallback) == ("role", False)
        assert [ref.key for ref in assembled.layout.main.sections[0].fields] == ["b"]

    async def test_role_row_with_empty_layout_falls_back_to_empty(self) -> None:
        """该角色有布局行但布局为空时按未配置处置，回退空栅格。"""
        role_layout = _layout(_section("b"))
        levels = collect_levels(
            layouts=ConcurrentStableList((_layout_row(scope="role", role_id=5, layout=empty_layout()),)),
            attr_rows=ConcurrentStableList(),
        )

        assembled = self._assemble(levels=levels, role_hint=(5, role_layout))

        assert (assembled.source, assembled.fallback) == ("empty", True)

    async def test_tenant_fallback(self) -> None:
        """无角色视图时回退租户覆盖。"""
        levels = self._levels(
            tenant=ConcurrentStableList((_layout_row(scope="tenant", layout=_layout(_section("a"))),))
        )

        assembled = self._assemble(levels=levels)

        assert (assembled.source, assembled.fallback) == ("tenant", False)

    async def test_platform_fallback_for_tenant_level(self) -> None:
        """请求层级为租户时依次看租户 → 平台。"""
        levels = self._levels(
            platform=ConcurrentStableList((_layout_row(scope="platform", layout=_layout(_section("a"))),))
        )

        assembled = self._assemble(levels=levels, level="tenant")

        assert (assembled.source, assembled.fallback) == ("platform", False)

    async def test_platform_only_level(self) -> None:
        """请求层级既非角色也非租户时只看平台层。"""
        levels = self._levels(
            tenant=ConcurrentStableList((_layout_row(scope="tenant", layout=_layout(_section("a"))),)),
            platform=ConcurrentStableList((_layout_row(scope="platform", layout=_layout(_section("b"))),)),
        )

        assembled = self._assemble(levels=levels, level="platform")

        assert assembled.source == "platform"
        assert [ref.key for ref in assembled.layout.main.sections[0].fields] == ["b"]

    async def test_empty_fallback_generates_default_grid(self) -> None:
        """三级皆空时按字段清单生成默认栅格，来源置空且回退标记为真。"""
        assembled = self._assemble(levels=self._levels())

        assert (assembled.source, assembled.fallback) == ("empty", True)
        assert not is_layout_empty(assembled.layout)
        assert [ref.key for ref in assembled.layout.main.sections[0].fields] == ["a", "b"]

    async def test_empty_layout_row_triggers_fallback(self) -> None:
        """库里有行但布局为空（等价未配置）时同样回退空布局。"""
        levels = self._levels(tenant=ConcurrentStableList((_layout_row(scope="tenant", layout=empty_layout()),)))

        assembled = self._assemble(levels=levels)

        assert (assembled.source, assembled.fallback) == ("empty", True)

    async def test_hidden_field_removed_from_fields(self) -> None:
        """不可见字段从合并清单与布局引用中一并剔除。"""
        levels = self._levels(
            tenant=ConcurrentStableList((_layout_row(scope="tenant", layout=_layout(_section("a", "b"))),))
        )

        assembled = self._assemble(levels=levels, hidden=ConcurrentStableFrozenList(("a",)))

        assert [item["key"] for item in assembled.fields] == ["b"]
        assert [ref.key for ref in assembled.layout.main.sections[0].fields] == ["b"]

    async def test_payload_carried_through(self) -> None:
        """权限标记与选项集快照原样带出，布局配置可取。"""
        permissions: ConcurrentStableDict[str, ConcurrentStableDict[str, object]] = ConcurrentStableDict(
            {"a": ConcurrentStableDict({"visible": False, "editable": True})}
        )
        option_sets: ConcurrentStableFrozenList[ConcurrentStableDict[str, object]] = ConcurrentStableFrozenList(
            (ConcurrentStableDict({"optionSetKey": "k", "items": ConcurrentStableList()}),)
        )

        assembled = assemble_layout(
            levels=self._levels(),
            level="role",
            role_hint=(None, None),
            platform_fields=_platform_fields("a"),
            ext_fields=ConcurrentStableList(),
            hidden_keys=ConcurrentStableFrozenList(),
            permissions=permissions,
            option_sets=option_sets,
        )

        assert dict(assembled.permissions) == {"a": {"visible": False, "editable": True}}
        assert list(assembled.option_sets) == list(option_sets)
        main = cast("ConcurrentStableDict[str, object]", assembled.layout_config()["main"])
        assert main["sections"]

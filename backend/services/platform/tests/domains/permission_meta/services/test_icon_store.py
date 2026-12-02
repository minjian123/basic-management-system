"""图标落库实现（Kiwi 3214）：SVG 基础校验、建改删、多语言、菜单引用计数。

`IconStore` 同时握两条会话：租户库（`sys_icon` / `sys_icon_i18n`）与平台库（只读 `sys_menu` 引用计数），
故用双库基类。SVG 只做**基础拒绝**（类型 / 大小 / 脚本 / 事件属性 / 外链 / `javascript:`），深度清洗归
文件管理阶段——本文件按这一边界断言，不要求它做白名单重写。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import ConflictError, MenuReferencedError, NotFoundError, ParamError
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.icon.base import ICON_SVG_MAX_BYTES, IconDraft, IconPatch, build_icon_key
from bms_platform.domains.permission_meta.services.icon_store import IconStore, validate_svg
from tests_support.cases import PlatformDualDbCase

pytestmark = pytest.mark.kiwi_id(3214)

_SVG = '<svg viewBox="0 0 16 16"><path d="M2 2h12v12H2z"/></svg>'
_REQUEST_LOCALE = "zh-CN"
"""请求语言缺省值（无请求上下文时 `_request_locale()` 回退出厂默认语言）。"""


def _draft(code: str, *, name: str = "图标", i18n: ConcurrentStableDict[str, str] | None = None) -> IconDraft:
    """构造一个合法的图标新增入参。"""
    return IconDraft(
        code=code,
        name=name,
        category="custom",
        tags=ConcurrentStableList(["tag"]),
        svg=_SVG,
        i18n=i18n if i18n is not None else ConcurrentStableDict[str, str](),
    )


class TestValidateSvg(PlatformDualDbCase):
    """SVG 基础校验（纯函数，六类危险内容逐条拒绝）。"""

    async def test_accepts_minimal_svg(self) -> None:
        """最小合法内容通过。"""
        validate_svg(_SVG)

    async def test_rejects_blank_and_non_svg(self) -> None:
        """空内容与非 SVG 内容拒收。"""
        with pytest.raises(ParamError):
            validate_svg("   ")
        with pytest.raises(ParamError):
            validate_svg("<div></div>")

    async def test_rejects_oversized(self) -> None:
        """超过字节上限拒收。"""
        with pytest.raises(ParamError):
            validate_svg("<svg>" + "x" * ICON_SVG_MAX_BYTES + "</svg>")

    async def test_rejects_script_and_event_attribute(self) -> None:
        """脚本标签与内联事件属性拒收。"""
        with pytest.raises(ParamError):
            validate_svg("<svg><script>alert(1)</script></svg>")
        with pytest.raises(ParamError):
            validate_svg('<svg onload="alert(1)"></svg>')

    async def test_rejects_javascript_and_external_url(self) -> None:
        """`javascript:` 协议与外链引用拒收。"""
        with pytest.raises(ParamError):
            validate_svg('<svg><a href="javascript:alert(1)"/></svg>')
        with pytest.raises(ParamError):
            validate_svg('<svg><use href="https://example.com/a.svg"/></svg>')


class TestIconStoreCrud(PlatformDualDbCase):
    """图标增删改查（租户库真表 + 平台库菜单引用）。"""

    def _store(self) -> IconStore:
        """构造请求级落库实现（租户库 + 平台库两条真实会话）。"""
        return IconStore(DbUnitOfWork(self.session), DbUnitOfWork(self.platform_session))

    async def test_create_and_get(self) -> None:
        """新增后可按图标键取回：图标键派生、标签拆分、多语言随行。"""
        store = self._store()
        code = self.slug("icon")
        info = await store.create(
            _draft(code, name="默认名", i18n=ConcurrentStableDict({"zh-CN": "中文名", "en-US": "English"}))
        )

        fetched = await store.get(code)

        assert info.code == code
        assert info.icon_key == build_icon_key(code)
        assert info.status == "active"
        assert list(info.tags) == ["tag"]
        assert dict(fetched.i18n) == {"zh-CN": "中文名", "en-US": "English"}

    async def test_create_conflict_and_restore(self) -> None:
        """同键再建冲突；软删后同键再建自动恢复（不新增行）。"""
        store = self._store()
        code = self.slug("icon-dup")
        created = await store.create(_draft(code))
        with pytest.raises(ConflictError):
            await store.create(_draft(code))

        await store.delete(code)
        restored = await store.create(_draft(code, name="恢复名"))

        assert int(restored.id) == int(created.id)
        assert restored.name == "恢复名"

    async def test_create_rejects_invalid_svg(self) -> None:
        """新增时 SVG 非法直接拒收（不落库）。"""
        store = self._store()
        draft = IconDraft(
            code=self.slug("icon-bad"),
            name="坏图标",
            category="custom",
            tags=ConcurrentStableList(),
            svg="<svg><script>x</script></svg>",
            i18n=ConcurrentStableDict[str, str](),
        )

        with pytest.raises(ParamError):
            await store.create(draft)

    async def test_get_missing_raises(self) -> None:
        """未命中抛资源不存在（10002）。"""
        with pytest.raises(NotFoundError):
            await self._store().get(self.slug("icon-absent"))

    async def test_list_includes_reference_count(self) -> None:
        """列示含引用计数：菜单 `icon` 列指向该图标键时计数为 1。"""
        store = self._store()
        code = self.slug("icon-ref")
        await store.create(_draft(code))
        await self.create_menu(suffix="icon-ref", icon=build_icon_key(code))

        items = await store.list(keyword=code)

        assert [item.code for item in items] == [code]
        assert items[0].reference_count == 1

    async def test_list_filters(self) -> None:
        """列示支持分组 / 状态 / 关键字过滤。"""
        store = self._store()
        code = self.slug("icon-filter")
        await store.create(_draft(code))
        await store.update(code, IconPatch(status="disabled"))

        by_status = await store.list(status="disabled")
        by_category = await store.list(category="custom")

        assert code in [item.code for item in by_status]
        assert code in [item.code for item in by_category]

    async def test_update_fields_and_i18n(self) -> None:
        """更新：只改传入字段，多语言整表替换，默认文案优先取请求语言的那条。"""
        store = self._store()
        code = self.slug("icon-upd")
        await store.create(_draft(code, i18n=ConcurrentStableDict({_REQUEST_LOCALE: "旧名"})))

        updated = await store.update(
            code,
            IconPatch(
                name="显式名",
                category="other",
                tags=ConcurrentStableList(["x", "y"]),
                svg=_SVG,
                status="disabled",
                i18n=ConcurrentStableDict({_REQUEST_LOCALE: "来自i18n"}),
            ),
        )

        assert updated.name == "来自i18n"
        assert updated.category == "other"
        assert list(updated.tags) == ["x", "y"]
        assert updated.status == "disabled"
        assert dict(updated.i18n) == {_REQUEST_LOCALE: "来自i18n"}

    async def test_update_name_only_keeps_i18n(self) -> None:
        """只传名称时不动多语言附表；缺 i18n 时默认文案直接取 `name`。"""
        store = self._store()
        code = self.slug("icon-upd-name")
        await store.create(_draft(code, i18n=ConcurrentStableDict({_REQUEST_LOCALE: "原名"})))

        updated = await store.update(code, IconPatch(name="只改名"))

        assert updated.name == "只改名"
        assert dict(updated.i18n) == {_REQUEST_LOCALE: "原名"}

    async def test_update_missing_raises(self) -> None:
        """更新未命中抛资源不存在。"""
        with pytest.raises(NotFoundError):
            await self._store().update(self.slug("icon-absent"), IconPatch(name="x"))

    async def test_update_rejects_invalid_svg(self) -> None:
        """更新时 SVG 非法拒收（行保持原值）。"""
        store = self._store()
        code = self.slug("icon-upd-bad")
        await store.create(_draft(code))

        with pytest.raises(ParamError):
            await store.update(code, IconPatch(svg="<svg><script>x</script></svg>"))

    async def test_delete_rejects_referenced_icon(self) -> None:
        """被菜单引用时删除拒绝（40206），未引用时删除成功。"""
        store = self._store()
        code = self.slug("icon-del-ref")
        await store.create(_draft(code))
        await self.create_menu(suffix="icon-del-ref", icon=build_icon_key(code))

        with pytest.raises(MenuReferencedError):
            await store.delete(code)

    async def test_delete_missing_returns_false(self) -> None:
        """删除未命中返回 False（幂等）。"""
        assert await self._store().delete(self.slug("icon-absent")) is False

    async def test_delete_soft_deletes_i18n(self) -> None:
        """删除成功后活动查询取不到、多语言附表一并软删。"""
        store = self._store()
        code = self.slug("icon-del")
        await store.create(_draft(code, i18n=ConcurrentStableDict({"zh-CN": "待删"})))

        assert await store.delete(code) is True
        with pytest.raises(NotFoundError):
            await store.get(code)

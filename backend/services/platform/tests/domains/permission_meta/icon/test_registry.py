"""图标注册表落库实现（Kiwi 3205）：请求上下文委托、缺上下文报错、五个委托方法。

注册表是**应用级单例**，真正的落库实现按请求上下文（`current_icon_store`）委托——这样单例不必持有
会话，能力仍可整体替换。本文件用「记录型业务端口替身」（`auto_register = False`，非引擎 / 会话替身）
验证委托语义与参数透传，落库行为由 `services/test_icon_store.py` 走真库覆盖。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import PluginError
from bms_core.icon.base import (
    IconDraft,
    IconInfo,
    IconPatch,
    current_icon_store,
    set_icon_store,
)
from bms_platform.domains.permission_meta.icon.registry import DB_ICON_PROVIDER, DbIconRegistry
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3205)

_CODE = "recorded_icon"


def _info(code: str = _CODE) -> IconInfo:
    """构造一个图标定义（替身与断言共用的固定值）。"""
    return IconInfo(
        id="1",
        code=code,
        name="记录图标",
        category="custom",
        tags=ConcurrentStableList(),
        svg="<svg></svg>",
        status="active",
        icon_key=f"custom:{code}",
        i18n=ConcurrentStableDict[str, str](),
        reference_count=0,
    )


class _RecordingIconStore:
    """记录调用的图标落库端口替身（业务端口，不是引擎 / 会话替身）。"""

    auto_register: bool = False

    def __init__(self) -> None:
        self.calls: ConcurrentStableList[tuple[str, object]] = ConcurrentStableList()
        self.info = _info()
        self.deleted = True

    async def list(
        self,
        *,
        category: str | None = None,
        status: str | None = None,
        keyword: str | None = None,
    ) -> ConcurrentStableList[IconInfo]:
        self.calls.add(("list", (category, status, keyword)))
        return ConcurrentStableList([self.info])

    async def get(self, code: str) -> IconInfo:
        self.calls.add(("get", code))
        return self.info

    async def create(self, draft: IconDraft) -> IconInfo:
        self.calls.add(("create", draft))
        return self.info

    async def update(self, code: str, patch: IconPatch) -> IconInfo:
        self.calls.add(("update", (code, patch)))
        return self.info

    async def delete(self, code: str) -> bool:
        self.calls.add(("delete", code))
        return self.deleted


class TestDbIconRegistry(PlatformUnitCase):
    """注册表只负责委托，落库与校验全部在请求级实现里。"""

    async def test_plugin_name_is_db(self) -> None:
        """注册表实现名为 `db`（配置 `[icon_registry].provider = "db"` 的解析目标）。"""
        assert DbIconRegistry.plugin_name == DB_ICON_PROVIDER
        assert DbIconRegistry().plugin_name == "db"

    async def test_requires_request_context(self) -> None:
        """没有任何请求上下文时，五个方法都抛 `PluginError`（不静默返回空）。"""
        registry = DbIconRegistry()
        with pytest.raises(PluginError):
            await registry.list()
        with pytest.raises(PluginError):
            await registry.get(_CODE)
        with pytest.raises(PluginError):
            await registry.create(
                IconDraft(code=_CODE, name="x", category="c", tags=ConcurrentStableList(), svg="<svg/>")
            )
        with pytest.raises(PluginError):
            await registry.update(_CODE, IconPatch())
        with pytest.raises(PluginError):
            await registry.delete(_CODE)

    async def test_delegates_list_with_filters(self) -> None:
        """列示：三个过滤参数原样透传，返回值直接来自落库实现。"""
        store = _RecordingIconStore()
        token = set_icon_store(store)
        try:
            items = await DbIconRegistry().list(category="custom", status="active", keyword="rec")
        finally:
            current_icon_store.reset(token)

        assert store.calls[0] == ("list", ("custom", "active", "rec"))
        assert list(items) == [store.info]

    async def test_delegates_get_and_create(self) -> None:
        """详情与新增：图标键 / 新增入参原样透传。"""
        store = _RecordingIconStore()
        draft = IconDraft(code=_CODE, name="记录图标", category="custom", tags=ConcurrentStableList(), svg="<svg/>")
        token = set_icon_store(store)
        try:
            registry = DbIconRegistry()
            info = await registry.get(_CODE)
            created = await registry.create(draft)
        finally:
            current_icon_store.reset(token)

        assert store.calls[0] == ("get", _CODE)
        assert store.calls[1] == ("create", draft)
        assert info is store.info
        assert created is store.info

    async def test_delegates_update_and_delete(self) -> None:
        """修改与删除：更新入参透传、删除返回落库实现的布尔值。"""
        store = _RecordingIconStore()
        patch = IconPatch(name="改名")
        token = set_icon_store(store)
        try:
            registry = DbIconRegistry()
            updated = await registry.update(_CODE, patch)
            deleted = await registry.delete(_CODE)
        finally:
            current_icon_store.reset(token)

        assert store.calls[0] == ("update", (_CODE, patch))
        assert store.calls[1] == ("delete", _CODE)
        assert updated is store.info
        assert deleted is True

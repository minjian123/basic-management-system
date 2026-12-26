"""帮助锚点索引缓存编解码（Kiwi 2918）。

为什么钉住：锚点索引是「每次页面帮助请求要做 5 组 SQL」的替代品，按元数据版本号缓存。三处错了会
让帮助入口失效且不报错：
① 缓存键含版本号（元数据写路径递增即天然失效），键里不能漏版本；
② 载荷用内部契约模型承载、结构校验交给 pydantic：脏缓存 / 旧结构一律解析失败返回 `None`，
   由调用方按未命中重建——手写逐字段校验必然会漏字段；
③ 装载必须「缓存优先、未命中 / 脏载荷回源重建并回填」，回源构造器只在真正未命中时调用。
"""

# pyright: reportPrivateUsage=false, reportIndexIssue=false, reportUnknownVariableType=false

from __future__ import annotations

import pytest

from bms_core.cache.memory import MemoryCacheRegion
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.help.index import (
    HELP_CACHE_DOMAIN,
    HelpAnchorIndex,
    HelpMenuAnchor,
    decode_help_anchor_index,
    encode_help_anchor_index,
    help_anchor_index_key,
    load_cached_help_anchor_index,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2918)


def _index() -> HelpAnchorIndex:
    """构造带五类锚点的索引。

    Returns:
        HelpAnchorIndex: 锚点索引。
    """
    return HelpAnchorIndex(
        menus=ConcurrentStableFrozenList(
            (HelpMenuAnchor(product="platform", module_key="user", help_key="platform:user:::", model_id=5),)
        ),
        forms=ConcurrentStableFrozenDict({"user.form": "platform:user:form::"}),
        fields=ConcurrentStableFrozenDict({("user.form", "name"): "platform:user:form:name:"}),
        buttons=ConcurrentStableFrozenDict({("user.form", "create"): "platform:user:form::create"}),
        actions=ConcurrentStableFrozenDict({"create": "platform::::create"}),
    )


class TestCacheKey(UnitCase):
    """缓存键：域 `help`，版本进业务段，不带租户位。"""

    def test_key_shape(self) -> None:
        """键形如 `bms:global:help:anchors:{version}`。"""
        assert HELP_CACHE_DOMAIN == "help"
        assert help_anchor_index_key(3) == "bms:global:help:anchors:3"

    def test_version_changes_key(self) -> None:
        """版本不同即不同键（旧版本键自然过期）。"""
        assert help_anchor_index_key(3) != help_anchor_index_key(4)


class TestCodec(UnitCase):
    """编解码：JSON 可往返，脏载荷按未命中。"""

    def test_round_trip(self) -> None:
        """五类锚点完整往返。"""
        source = _index()

        decoded = decode_help_anchor_index(encode_help_anchor_index(source))

        assert decoded is not None
        assert [item.model_id for item in decoded.menus] == [5]
        assert dict(decoded.forms) == dict(source.forms)
        assert dict(decoded.fields) == dict(source.fields)
        assert dict(decoded.buttons) == dict(source.buttons)
        assert dict(decoded.actions) == dict(source.actions)

    def test_payload_is_plain_containers(self) -> None:
        """载荷全部为内置容器与标量（可直接写 Redis）。"""
        payload = encode_help_anchor_index(_index())

        assert isinstance(payload, dict)
        menus = payload["menus"]

        assert isinstance(menus, list)
        assert isinstance(menus[0], dict)

    def test_empty_index_round_trip(self) -> None:
        """空索引往返后仍是空集合。"""
        decoded = decode_help_anchor_index(encode_help_anchor_index(HelpAnchorIndex()))

        assert decoded is not None
        assert not decoded.menus
        assert not decoded.forms

    def test_missing_segment_is_dirty(self) -> None:
        """缺段即整份判脏（不静默当空索引）。"""
        payload = encode_help_anchor_index(_index())
        del payload["actions"]

        assert decode_help_anchor_index(payload) is None

    def test_illegal_field_type_is_dirty(self) -> None:
        """段内字段类型不符判脏。"""
        payload = encode_help_anchor_index(_index())
        payload["menus"] = [{"product": "platform", "module_key": "user", "help_key": "x", "menu_pk": "not-int"}]

        assert decode_help_anchor_index(payload) is None

    def test_non_mapping_is_dirty(self) -> None:
        """非对象载荷判脏。"""
        assert decode_help_anchor_index(None) is None
        assert decode_help_anchor_index(["x"]) is None

    def test_unknown_segment_ignored(self) -> None:
        """不认识的段被忽略（向前兼容旧缓存）。"""
        payload = encode_help_anchor_index(_index())
        payload["future"] = {"x": 1}

        assert decode_help_anchor_index(payload) is not None

    def test_blank_value_is_dirty(self) -> None:
        """空串锚点判脏（min_length=1）。"""
        payload = encode_help_anchor_index(_index())
        payload["forms"] = [{"key": "user.form", "help_key": ""}]

        assert decode_help_anchor_index(payload) is None


class _LoadCase(UnitCase):
    """公共前置：内存缓存区 + 回源构造器调用计数。"""

    async def setup_layer(self) -> None:
        """建缓存区与计数。"""
        await super().setup_layer()
        self.cache = MemoryCacheRegion(domain=HELP_CACHE_DOMAIN)
        self.build_calls = 0

    async def build(self) -> HelpAnchorIndex:
        """回源构造器（记录调用次数）。

        Returns:
            HelpAnchorIndex: 新索引。
        """
        self.build_calls += 1
        return _index()


class TestLoadCached(_LoadCase):
    """装载：缓存优先，未命中 / 脏载荷回源重建并回填。"""

    async def test_miss_builds_and_caches(self) -> None:
        """首次未命中回源一次并写入缓存。"""
        loaded = await load_cached_help_anchor_index(self.cache, version=0, ttl=60, build=self.build)

        assert self.build_calls == 1
        assert [item.model_id for item in loaded.menus] == [5]
        assert await self.cache.aget(help_anchor_index_key(0)) is not None

    async def test_hit_skips_build(self) -> None:
        """二次装载命中缓存（不再回源）。"""
        await load_cached_help_anchor_index(self.cache, version=0, ttl=60, build=self.build)

        loaded = await load_cached_help_anchor_index(self.cache, version=0, ttl=60, build=self.build)

        assert self.build_calls == 1
        assert dict(loaded.forms) == dict(_index().forms)

    async def test_dirty_payload_rebuilds(self) -> None:
        """脏缓存回源重建并覆盖载荷。"""
        await self.cache.aset(help_anchor_index_key(0), {"menus": []}, 60)

        loaded = await load_cached_help_anchor_index(self.cache, version=0, ttl=60, build=self.build)

        assert self.build_calls == 1
        assert len(loaded.menus) == 1
        assert await self.cache.aget(help_anchor_index_key(0)) is not None

    async def test_new_version_is_separate_key(self) -> None:
        """版本推进后旧键不参与判定（重新回源）。"""
        await load_cached_help_anchor_index(self.cache, version=0, ttl=60, build=self.build)

        await load_cached_help_anchor_index(self.cache, version=1, ttl=60, build=self.build)

        assert self.build_calls == 2

    async def test_plain_dict_payload_accepted(self) -> None:
        """读穿信封内的普通 dict 载荷（Redis 往返后形态）也能解出索引。"""
        index = _index()
        payload = encode_help_anchor_index(index)
        await self.cache.aset(help_anchor_index_key(0), {"v": 0, "value": payload, "missing": False}, 60)

        loaded = await load_cached_help_anchor_index(self.cache, version=0, ttl=60, build=self.build)

        assert self.build_calls == 0
        assert isinstance(loaded.forms, ConcurrentStableFrozenDict)
        assert isinstance(loaded.menus, ConcurrentStableFrozenList)
        assert isinstance(ConcurrentStableList(loaded.menus), ConcurrentStableList)
        assert isinstance(ConcurrentStableDict(dict(loaded.actions)), ConcurrentStableDict)

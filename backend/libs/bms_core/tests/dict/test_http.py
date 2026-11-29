"""字典跨服务读出口（Kiwi 2769）：契约路径、参数透传、响应解析与降级、翻译分批。

为什么钉住：非 `platform` 服务不直连字典表，只能经这条出口取数/翻译。三条口径：① 失败一律降级成
「空结果 / 回退原值」，与 `null` 实现同语义（调用方无需区分）；② 翻译按条目 id 子集分批（避免超大字典
全量拉取），单批上限固定；③ 子集缓存只回填本次回源的 id，不整表覆盖。
"""
# pyright: reportArgumentType=false, reportAssignmentType=false, reportAttributeAccessIssue=false, reportCallIssue=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportOptionalSubscript=false, reportOperatorIssue=false, reportOptionalMemberAccess=false

from __future__ import annotations

import json
from collections.abc import Callable, Mapping

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.context import reset_current_tenant, set_current_tenant
from bms_core.core.exceptions import ServiceUnavailableError
from bms_core.dict import http as http_module
from bms_core.dict.base import DictBatchQuery, DictQuery, DictTranslateQuery, current_dict_locale
from bms_core.dict.cache import MemoryDictCacheRegion
from bms_core.dict.http import (
    ACCEPT_LANGUAGE_HEADER,
    TRANSLATE_IDS_CHUNK,
    HttpDataSource,
    HttpDictTranslator,
    data_source_path,
)
from bms_core.edge.headers import TENANT_ID_HEADER
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest, ServiceResponse
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2769)


class _RecordingClient(BaseServiceClient):
    """按回调出包并记录请求的客户端（不发起真实调用）。"""

    auto_register = False

    def __init__(self, responder: Callable[[ServiceRequest], ServiceResponse]) -> None:
        self._responder = responder
        self.requests: ConcurrentStableList[ServiceRequest] = ConcurrentStableList()

    async def call(self, request: ServiceRequest) -> ServiceResponse:
        """记录请求并由回调出包。"""
        self.requests.append(request)
        return self._responder(request)


def _plain(value: object) -> object:
    """把插入序集合类还原成 JSON 可序列化的普通结构（响应体按线上形态构造）。

    Args:
        value: 任意嵌套值。

    Returns:
        object: 普通 dict / list / 标量。
    """
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(item) for item in value]
    return value


def _ok(data: object) -> ServiceResponse:
    """构造 200 统一响应。

    Args:
        data: `data` 字段内容。

    Returns:
        ServiceResponse: 响应。
    """
    body = {"data": _plain(data)}
    return ServiceResponse(status_code=200, content=json.dumps(body, ensure_ascii=False).encode("utf-8"))


def _item(item_id: int, label: str, *, parent: int | None = None) -> ConcurrentStableDict[str, object]:
    """构造响应里的条目行。

    Args:
        item_id: 条目主键。
        label: 标签。
        parent: 上级条目 ID。

    Returns:
        ConcurrentStableDict[str, object]: 条目行。
    """
    return ConcurrentStableDict({"id": item_id, "value": f"v{item_id}", "label": label, "parent_id": parent})


class TestPathAndHeaders(UnitCase):
    """路径编码与调用头。"""

    def test_path_encodes_data_source_key(self) -> None:
        """字典类型码做 URL 编码（含特殊字符不破坏路径）。"""
        assert data_source_path("role") == "/api/v1/dicts/role"
        assert data_source_path("a b/c") == "/api/v1/dicts/a%20b%2Fc"

    async def test_headers_carry_locale_and_tenant(self) -> None:
        """`Accept-Language` 恒带；租户上下文存在时额外透传 `X-Tenant-Id`。"""
        client = _RecordingClient(lambda request: _ok({"items": []}))
        token_locale = current_dict_locale.set("en-US")
        token_tenant = set_current_tenant("t-acme")
        try:
            await HttpDataSource(client=client).by_type(DictQuery(data_source_key="role"))
        finally:
            current_dict_locale.reset(token_locale)
            reset_current_tenant(token_tenant)

        headers = client.requests[0].headers
        assert headers[ACCEPT_LANGUAGE_HEADER] == "en-US"
        assert headers[TENANT_ID_HEADER] == "t-acme"

    async def test_headers_without_tenant_context(self) -> None:
        """无租户上下文时不带租户头。"""
        client = _RecordingClient(lambda request: _ok({"items": []}))

        await HttpDataSource(client=client).by_type(DictQuery(data_source_key="role"))

        assert TENANT_ID_HEADER not in client.requests[0].headers


class TestByType(UnitCase):
    """单类型取数：参数透传、响应解析与降级。"""

    async def test_passes_all_query_parameters(self) -> None:
        """版本 / 关键字 / 父级 / id 子集 / 上限全部透传（id 子集逗号拼接）。"""
        client = _RecordingClient(lambda request: _ok({"items": []}))
        source = HttpDataSource(client=client)

        await source.by_type(
            DictQuery(
                data_source_key="role",
                version=3,
                keyword="管",
                parent_id=0,
                ids=ConcurrentStableList((5, 6)),
                limit=2001,
            )
        )

        query = client.requests[0].query
        assert (client.requests[0].method, client.requests[0].path) == ("GET", "/api/v1/dicts/role")
        assert dict(query) == {"version": "3", "keyword": "管", "parent_id": "0", "ids": "5,6", "limit": "2001"}

    async def test_omits_empty_parameters(self) -> None:
        """未传的参数不出现在查询串里。"""
        client = _RecordedClientFactory.plain()

        await HttpDataSource(client=client).by_type(DictQuery(data_source_key="role"))

        assert dict(client.requests[0].query) == {}

    async def test_parses_items_and_normalises_parent(self) -> None:
        """条目解析：`parent_id<=0` 归为顶层；非对象项跳过；缺省字段补齐。"""
        data = {
            "version": 2,
            "items": [_item(1, "甲", parent=0), _item(2, "乙", parent=1), "bad-row"],
            "has_more": True,
            "total": "3",
        }
        source = HttpDataSource(client=_RecordingClient(lambda request: _ok(data)))

        result = await source.by_type(DictQuery(data_source_key="role"))

        assert (result.version, result.has_more, result.total) == (2, True, 3)
        assert [(item.id, item.parent_id, item.color) for item in result.items or ()] == [(1, None, None), (2, 1, None)]

    async def test_non_integer_item_id_falls_back_to_zero(self) -> None:
        """条目 id 为布尔 / 非法文本时归 0（宽松取整不炸整批解析）。"""
        data = {"version": 1, "items": [{"id": True, "value": "v", "label": "甲"}, {"id": "x", "value": "w"}]}
        source = HttpDataSource(client=_RecordingClient(lambda request: _ok(data)))

        result = await source.by_type(DictQuery(data_source_key="role"))

        assert [item.id for item in result.items or ()] == [0, 0]
        assert [item.label for item in result.items or ()] == ["甲", ""]

    async def test_items_none_is_preserved(self) -> None:
        """响应 `items` 缺省时保持 `None`（版本一致语义不丢）。"""
        source = HttpDataSource(client=_RecordingClient(lambda request: _ok({"version": 9})))

        result = await source.by_type(DictQuery(data_source_key="role"))

        assert result.items is None
        assert result.version == 9


class TestDegrade(UnitCase):
    """降级：不可达 / 非 2xx / 响应体非法，一律空结果（`items=()`）。"""

    async def test_unreachable_degrades_to_empty_items(self) -> None:
        """对端不可达 → 版本 0、`items=()`。"""

        def _boom(request: ServiceRequest) -> ServiceResponse:
            raise ServiceUnavailableError("平台侧不可达")

        result = await HttpDataSource(client=_RecordingClient(_boom)).by_type(DictQuery(data_source_key="role"))

        assert (result.version, result.total, result.has_more) == (0, 0, False)
        assert list(result.items or ()) == []

    async def test_non_2xx_and_illegal_body_degrade(self) -> None:
        """非 2xx / 非 JSON / 缺 `data` 层都降级成空结果。"""
        for response in (
            ServiceResponse(status_code=500),
            ServiceResponse(status_code=200, content=b"not-json"),
            ServiceResponse(status_code=200, content=b'{"code":0}'),
        ):
            result = await HttpDataSource(client=_RecordingClient(lambda request, r=response: r)).by_type(
                DictQuery(data_source_key="role")
            )
            assert list(result.items or ()) == []


class TestBatch(UnitCase):
    """批量取数：一次请求多类型、`None` 项保留、缺项补空。"""

    async def test_parses_items_per_type(self) -> None:
        """按类型解析；`None`（版本一致）原样保留；响应缺项补空结果。"""
        data = {
            "version": 4,
            "items": {"role": {"items": [_item(1, "甲")], "total": 1}, "dept": None},
        }
        client = _RecordingClient(lambda request: _ok(data))

        result = await HttpDataSource(client=client).batch(
            DictBatchQuery(types=ConcurrentStableList(("role", "dept", "post")), version=3, locale="en-US")
        )

        assert result.version == 4
        assert result.items["dept"] is None
        assert result.items["role"] is not None
        assert result.items["role"].total == 1
        assert list(result.items["post"].items or ()) == []
        body = client.requests[0].json_body
        assert body is not None
        assert list(body["types"]) == ["role", "dept", "post"]
        assert client.requests[0].headers[ACCEPT_LANGUAGE_HEADER] == "en-US"

    async def test_non_mapping_type_value_is_skipped(self) -> None:
        """某类型的值既不是对象也不是 `None` 时跳过（按空结果补齐）。"""
        result = await HttpDataSource(
            client=_RecordingClient(lambda request: _ok({"version": 2, "items": {"role": "bad", "dept": None}}))
        ).batch(DictBatchQuery(types=ConcurrentStableList(("role", "dept"))))

        assert result.version == 2
        assert list(result.items["role"].items or ()) == []
        assert result.items["dept"] is None

    async def test_non_mapping_items_falls_back_to_empty_per_type(self) -> None:
        """`items` 不是对象时只补空结果（不误当成按类型结果）。"""
        result = await HttpDataSource(
            client=_RecordingClient(lambda request: _ok({"version": 5, "items": ["bad"]}))
        ).batch(DictBatchQuery(types=ConcurrentStableList(("role",))))

        assert result.version == 5
        assert list(result.items["role"].items or ()) == []

    async def test_degrade_fills_every_type(self) -> None:
        """降级时每个请求类型都补空结果（调用方逐类型读取不炸）。"""
        result = await HttpDataSource(client=_RecordingClient(lambda request: ServiceResponse(status_code=503))).batch(
            DictBatchQuery(types=ConcurrentStableList(("role", "dept")))
        )

        assert result.version == 0
        assert set(result.items) == {"role", "dept"}
        assert all(list(item.items or ()) == [] for item in result.items.values() if item is not None)


class TestTranslate(UnitCase):
    """翻译：按 id 子集回源、分批、缓存复用与回退原值。"""

    async def test_translates_and_falls_back_to_id(self) -> None:
        """命中项取 label，未命中的 id 回退字符串原值。"""
        client = _RecordingClient(lambda request: _ok({"items": [_item(1, "甲")]}))

        mapping = await HttpDictTranslator(client=client).translate(
            DictTranslateQuery(data_source_key="role", ids=ConcurrentStableList((1, 2)))
        )

        assert dict(mapping) == {1: "甲", 2: "2"}

    async def test_reuses_cached_subset(self) -> None:
        """缓存命中的 id 不再回源，只回源缺失项并回填缓存。"""
        cache = MemoryDictCacheRegion()
        await cache.aset_id_subset(None, "zh-CN", "role", ConcurrentStableDict({1: "甲"}))
        client = _RecordingClient(lambda request: _ok({"items": [_item(2, "乙")]}))

        mapping = await HttpDictTranslator(client=client, cache=cache).translate(
            DictTranslateQuery(data_source_key="role", ids=ConcurrentStableList((1, 2)))
        )

        assert dict(mapping) == {1: "甲", 2: "乙"}
        assert len(client.requests) == 1
        assert client.requests[0].query["ids"] == "2"
        assert dict(await cache.aid_subset(None, "zh-CN", "role", ConcurrentStableList((1, 2)))) == {
            1: "甲",
            2: "乙",
        }

    async def test_all_cached_skips_remote_call(self) -> None:
        """全部命中缓存时一次远程调用都不发。"""
        cache = MemoryDictCacheRegion()
        await cache.aset_id_subset(None, "zh-CN", "role", ConcurrentStableDict({1: "甲"}))
        client = _RecordingClient(lambda request: _ok({}))

        mapping = await HttpDictTranslator(client=client, cache=cache).translate(
            DictTranslateQuery(data_source_key="role", ids=ConcurrentStableList((1,)))
        )

        assert dict(mapping) == {1: "甲"}
        assert list(client.requests) == []

    async def test_batches_by_chunk_size(self) -> None:
        """超过单批上限即分批回源（批数 = 向上取整）。"""
        client = _RecordingClient(lambda request: _ok({"items": []}))
        ids = ConcurrentStableList(range(1, TRANSLATE_IDS_CHUNK + 2))

        await HttpDictTranslator(client=client).translate(DictTranslateQuery(data_source_key="role", ids=ids))

        assert len(client.requests) == 2
        assert TRANSLATE_IDS_CHUNK == 200

    async def test_items_none_keeps_fallback(self) -> None:
        """版本一致的响应（`items=None`）不回填、保持原值回退。"""
        client = _RecordingClient(lambda request: _ok({"items": None}))

        mapping = await HttpDictTranslator(client=client).translate(
            DictTranslateQuery(data_source_key="role", ids=ConcurrentStableList((3,)))
        )

        assert dict(mapping) == {3: "3"}

    async def test_configured_cache_without_hits_still_fetches(self) -> None:
        """配了缓存但子集未命中时照常回源（不因「有缓存」跳过取数）。"""
        cache = MemoryDictCacheRegion()
        client = _RecordingClient(lambda request: _ok({"items": [_item(1, "甲")]}))

        mapping = await HttpDictTranslator(client=client, cache=cache).translate(
            DictTranslateQuery(data_source_key="role", ids=ConcurrentStableList((1,)))
        )

        assert dict(mapping) == {1: "甲"}
        assert len(client.requests) == 1

    async def test_unrequested_ids_are_ignored(self) -> None:
        """响应里不在请求集合中的条目被丢弃（不把他人标签塞进结果）。"""
        client = _RecordingClient(lambda request: _ok({"items": [_item(1, "甲"), _item(99, "外")]}))

        mapping = await HttpDictTranslator(client=client).translate(
            DictTranslateQuery(data_source_key="role", ids=ConcurrentStableList((1,)))
        )

        assert dict(mapping) == {1: "甲"}

    async def test_unreachable_keeps_fallback(self) -> None:
        """对端不可达同样回退原值。"""

        def _boom(request: ServiceRequest) -> ServiceResponse:
            raise ServiceUnavailableError("不可达")

        mapping = await HttpDictTranslator(client=_RecordingClient(_boom)).translate(
            DictTranslateQuery(data_source_key="role", ids=ConcurrentStableList((4,)))
        )

        assert dict(mapping) == {4: "4"}

    def test_chunks_boundaries(self) -> None:
        """批大小为 0 / 入参为空即不再切分。"""
        assert list(http_module._chunks(ConcurrentStableList((1, 2)), 0)) == []  # pyright: ignore[reportPrivateUsage]
        assert list(http_module._chunks(ConcurrentStableList(()), 2)) == []  # pyright: ignore[reportPrivateUsage]
        assert list(http_module._chunks(ConcurrentStableList((1, 2, 3)), 2)) == [  # pyright: ignore[reportPrivateUsage]
            ConcurrentStableList((1, 2)),
            ConcurrentStableList((3,)),
        ]


class _RecordedClientFactory:
    """构造不带参数的记录型客户端（供「未传参数」用例复用）。"""

    @staticmethod
    def plain() -> _RecordingClient:
        """空 `items` 响应的客户端。

        Returns:
            _RecordingClient: 客户端。
        """
        return _RecordingClient(lambda request: _ok({"items": []}))

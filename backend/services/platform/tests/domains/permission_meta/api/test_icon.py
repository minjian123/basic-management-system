"""自定义图标端点（Kiwi 3203）：清单与详情与增改删、图标键校验、引用拒绝、幂等头。

测试装配态 `[icon_registry].provider` 由应用工厂置为 `db`（请求级落库实现），故这里是**真实落库**：
图标写租户库 `sys_icon`，引用计数读平台库 `sys_menu`——用双库会话基类。
"""

# pyright: reportArgumentType=false, reportOptionalMemberAccess=false
# 理由：端点返回的 `ApiResponse.data` 在静态层是可空载荷（实际成功响应必带），用例直读其字段；另有两处把
# 「记录型替身」传给按协议声明的构造参数（替身形状由本文件定义，语义等价）。

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.icon.base import BaseIconRegistry, IconDraft, IconInfo, IconPatch, build_icon_key
from bms_core.idempotency.base import IdempotencyStore
from bms_core.schemas.icon import IconCreateRequest, IconUpdateRequest
from bms_platform.domains.permission_meta.api.icon import create_icon, delete_icon, update_icon
from tests_support.cases import PlatformDualSessionCase, PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3203)

_ICON_API = "/api/v1/icons"
_SVG = '<svg viewBox="0 0 16 16"><path d="M2 2h12v12H2z"/></svg>'
_FORBIDDEN_SVG = "<svg><script>alert(1)</script></svg>"
_REPLAY_CODE = "replay_icon"


def _info(code: str = _REPLAY_CODE) -> IconInfo:
    """构造一个图标定义（替身与断言共用的固定值）。"""
    return IconInfo(
        id="1",
        code=code,
        name="幂等图标",
        category="custom",
        tags=ConcurrentStableList(),
        svg=_SVG,
        status="active",
        icon_key=build_icon_key(code),
        i18n=ConcurrentStableDict[str, str](),
        reference_count=0,
    )


class _RecordingRegistry(BaseIconRegistry):
    """图标注册表替身：五个方法固定返回同一个定义（只验幂等短路，不落库）。"""

    auto_register: bool = False

    def __init__(self, info: IconInfo) -> None:
        """初始化。

        Args:
            info: 固定返回的图标定义。
        """
        self._info = info

    async def list(
        self, *, category: str | None = None, status: str | None = None, keyword: str | None = None
    ) -> ConcurrentStableList[IconInfo]:
        """恒返回单条清单。"""
        del category, status, keyword
        return ConcurrentStableList([self._info])

    async def get(self, code: str) -> IconInfo:
        """恒返回固定定义。"""
        del code
        return self._info

    async def create(self, draft: IconDraft) -> IconInfo:
        """恒返回固定定义。"""
        del draft
        return self._info

    async def update(self, code: str, patch: IconPatch) -> IconInfo:
        """恒返回固定定义。"""
        del code, patch
        return self._info

    async def delete(self, code: str) -> bool:
        """恒返回 True。"""
        del code
        return True


class _ReplayIdempotency(IdempotencyStore):
    """幂等存储替身：`begin` 恒假、`load` 回带首次结果（覆盖「重复提交复用」三个接口）。"""

    auto_register: bool = False

    def __init__(  # bare-collections:allow - 幂等契约载荷是内置 dict
        self, payload: dict[str, object]
    ) -> None:
        """初始化。

        Args:
            payload: 首次结果载荷。
        """
        self._payload = payload
        self.saved: ConcurrentStableList[tuple[str, ConcurrentStableDict[str, object]]] = ConcurrentStableList()

    async def begin(self, key: str, *, ttl: int = 60) -> bool:
        """恒返回 False（键已被首次请求占用）。"""
        del key, ttl
        return False

    async def load(self, key: str) -> dict[str, object] | None:  # bare-collections:allow - 幂等契约载荷是内置 dict
        """回带首次结果。"""
        del key
        return dict(self._payload)

    async def save(  # bare-collections:allow - 幂等契约载荷是内置 dict
        self, key: str, payload: dict[str, object], *, ttl: int = 60
    ) -> None:
        """记录写入（命中分支不会调用它，保留以备断言）。"""
        del ttl
        self.saved.add((key, ConcurrentStableDict(payload)))


class TestIconApi(PlatformDualSessionCase):
    """五个端点（清单 / 详情 / 新增 / 更新 / 删除）。"""

    async def test_list_reports_reference_count(self) -> None:
        """清单：按关键字收敛到自己那行，并回带菜单引用计数。"""
        icon = await self.create_icon(suffix="api-icon")
        await self.create_menu(suffix="api-icon", icon=build_icon_key(icon.code))

        response = await self.http.get(_ICON_API, params={"keyword": icon.code})
        items = response.json()["data"]["icons"]

        assert [item["code"] for item in items] == [icon.code]
        assert items[0]["reference_count"] == 1
        assert items[0]["icon_key"] == build_icon_key(icon.code)

    async def test_get_hit_and_missing(self) -> None:
        """详情命中；未命中 10002。"""
        icon = await self.create_icon(suffix="api-icon-get")

        found = await self.http.get(f"{_ICON_API}/{icon.code}")
        absent = await self.http.get(f"{_ICON_API}/{self.slug('api-icon-absent')}")

        assert found.json()["data"]["code"] == icon.code
        assert absent.json()["code"] == 10002

    async def test_get_rejects_bad_code(self) -> None:
        """图标键形态非法（10001）。"""
        response = await self.http.get(f"{_ICON_API}/Bad-Code")

        assert response.json()["code"] == 10001

    async def test_create_and_conflict(self) -> None:
        """新增成功；同键再建 10003。"""
        payload = {
            "code": self.slug("api-icon-new"),
            "name": "端点图标",
            "category": "custom",
            "tags": ["t1"],
            "svg": _SVG,
            "i18n": {"zh-CN": "中文名"},
        }

        created = await self.http.post(_ICON_API, json=payload)
        conflict = await self.http.post(_ICON_API, json=payload)

        assert created.json()["data"]["code"] == self.slug("api-icon-new")
        assert created.json()["data"]["i18n"]["zh-CN"] == "中文名"
        assert conflict.json()["code"] == 10003

    async def test_create_rejects_bad_code_and_svg(self) -> None:
        """键非法与 SVG 危险内容都被拒（10001）。"""
        bad_code = await self.http.post(
            _ICON_API, json={"code": "Bad-Code", "name": "x", "category": "custom", "svg": _SVG}
        )
        bad_svg = await self.http.post(
            _ICON_API,
            json={"code": self.slug("api-icon-bad-svg"), "name": "x", "category": "custom", "svg": _FORBIDDEN_SVG},
        )

        assert bad_code.json()["code"] == 10001
        assert bad_svg.json()["code"] == 10001

    async def test_create_with_idempotency_key(self) -> None:
        """带幂等头提交：首次照常落库并回带图标定义。"""
        response = await self.http.post(
            _ICON_API,
            headers={"Idempotency-Key": f"{self.slug('idem')}-api"},
            json={"code": self.slug("api-icon-idem"), "name": "幂等图标", "category": "custom", "svg": _SVG},
        )

        assert response.json()["data"]["code"] == self.slug("api-icon-idem")

    async def test_update_partial_and_missing(self) -> None:
        """更新只改传入字段；未命中 10002。"""
        icon = await self.create_icon(suffix="api-icon-upd")

        updated = await self.http.put(
            f"{_ICON_API}/{icon.code}", json={"name": "改名", "status": "disabled", "tags": ["a", "b"]}
        )
        absent = await self.http.put(f"{_ICON_API}/{self.slug('api-icon-absent')}", json={"name": "无"})

        assert updated.json()["data"]["name"] == "改名"
        assert updated.json()["data"]["status"] == "disabled"
        assert updated.json()["data"]["tags"] == ["a", "b"]
        assert absent.json()["code"] == 10002

    async def test_delete_blocked_by_menu_reference(self) -> None:
        """被菜单引用时删除 40206。"""
        icon = await self.create_icon(suffix="api-icon-ref")
        await self.create_menu(suffix="api-icon-ref", icon=build_icon_key(icon.code))

        response = await self.http.delete(f"{_ICON_API}/{icon.code}")

        assert response.json()["code"] == 40206

    async def test_delete_hit_and_missing(self) -> None:
        """删除命中返回 deleted=true；未命中返回 deleted=false（幂等）。"""
        icon = await self.create_icon(suffix="api-icon-del")

        deleted = await self.http.delete(f"{_ICON_API}/{icon.code}")
        again = await self.http.delete(f"{_ICON_API}/{self.slug('api-icon-absent')}")

        assert deleted.json()["data"]["deleted"] is True
        assert again.json()["data"]["deleted"] is False


class TestIconIdempotency(PlatformUnitCase):
    """幂等命中：三个写接口都直接回放首次结果（装配态幂等存储不可复现，故直调端点 + 业务端口替身）。"""

    async def test_create_replays_cached_result(self) -> None:
        """新增：幂等键已占用时回放首次结果，不再委托注册表落库。"""
        info = _info()
        store = _ReplayIdempotency(info.model_dump(mode="json"))

        response = await create_icon(
            registry=_RecordingRegistry(info),
            idempotency=store,
            tenant=None,
            req=IconCreateRequest(code=_REPLAY_CODE, name="幂等图标", category="custom", svg=_SVG),
            idempotency_key="replay-create",
        )

        assert response.data.code == _REPLAY_CODE
        assert not store.saved

    async def test_update_replays_cached_result(self) -> None:
        """更新：幂等键已占用时回放首次结果。"""
        info = _info()
        store = _ReplayIdempotency(info.model_dump(mode="json"))

        response = await update_icon(
            registry=_RecordingRegistry(info),
            idempotency=store,
            tenant=None,
            code=_REPLAY_CODE,
            req=IconUpdateRequest(name="改名"),
            idempotency_key="replay-update",
        )

        assert response.data.name == "幂等图标"
        assert not store.saved

    async def test_delete_replays_cached_result(self) -> None:
        """删除：幂等键已占用时回放首次结果（deleted 与首次一致）。"""
        store = _ReplayIdempotency({"deleted": True})

        response = await delete_icon(
            registry=_RecordingRegistry(_info()),
            idempotency=store,
            tenant=None,
            code=_REPLAY_CODE,
            idempotency_key="replay-delete",
        )

        assert response.data.deleted is True
        assert not store.saved

    async def test_update_saves_first_result(self) -> None:
        """更新：幂等键首次占用时照常落库并写回首次结果。"""
        info = _info()
        store = _FirstRunIdempotency()

        response = await update_icon(
            registry=_RecordingRegistry(info),
            idempotency=store,
            tenant=None,
            code=_REPLAY_CODE,
            req=IconUpdateRequest(name="改名"),
            idempotency_key="first-update",
        )

        assert response.data.code == _REPLAY_CODE
        assert len(list(store.saved)) == 1

    async def test_delete_saves_first_result(self) -> None:
        """删除：幂等键首次占用时照常删除并写回首次结果。"""
        store = _FirstRunIdempotency()

        response = await delete_icon(
            registry=_RecordingRegistry(_info()),
            idempotency=store,
            tenant=None,
            code=_REPLAY_CODE,
            idempotency_key="first-delete",
        )

        assert response.data.deleted is True
        assert len(list(store.saved)) == 1

    async def test_create_miss_then_saves(self) -> None:
        """新增：幂等键占用但取不到结果时照常落库并写回。"""
        info = _info()
        store = _MissIdempotency()

        response = await create_icon(
            registry=_RecordingRegistry(info),
            idempotency=store,
            tenant=None,
            req=IconCreateRequest(code=_REPLAY_CODE, name="幂等图标", category="custom", svg=_SVG),
            idempotency_key="miss-create",
        )

        assert response.data.code == _REPLAY_CODE
        assert len(list(store.saved)) == 1

    async def test_update_miss_then_saves(self) -> None:
        """更新：幂等键占用但取不到结果时照常落库并写回。"""
        store = _MissIdempotency()

        response = await update_icon(
            registry=_RecordingRegistry(_info()),
            idempotency=store,
            tenant=None,
            code=_REPLAY_CODE,
            req=IconUpdateRequest(name="改名"),
            idempotency_key="miss-update",
        )

        assert response.data.code == _REPLAY_CODE
        assert len(list(store.saved)) == 1

    async def test_delete_miss_then_saves(self) -> None:
        """删除：幂等键占用但取不到结果时照常删除并写回。"""
        store = _MissIdempotency()

        response = await delete_icon(
            registry=_RecordingRegistry(_info()),
            idempotency=store,
            tenant=None,
            code=_REPLAY_CODE,
            idempotency_key="miss-delete",
        )

        assert response.data.deleted is True
        assert len(list(store.saved)) == 1


class _MissIdempotency(IdempotencyStore):
    """幂等存储替身：`begin` 恒假（键被占）但 `load` 取不到结果（覆盖「继续执行并写回」分支）。"""

    auto_register: bool = False

    def __init__(self) -> None:
        """初始化。"""
        self.saved: ConcurrentStableList[tuple[str, ConcurrentStableDict[str, object]]] = ConcurrentStableList()

    async def begin(self, key: str, *, ttl: int = 60) -> bool:
        """恒返回 False（键已被占用）。"""
        del key, ttl
        return False

    async def load(self, key: str) -> dict[str, object] | None:  # bare-collections:allow - 幂等契约载荷是内置 dict
        """恒返回 None（首次结果已过期 / 丢失）。"""
        del key
        return None

    async def save(  # bare-collections:allow - 幂等契约载荷是内置 dict
        self, key: str, payload: dict[str, object], *, ttl: int = 60
    ) -> None:
        """记录写入。"""
        del ttl
        self.saved.add((key, ConcurrentStableDict(payload)))


class _FirstRunIdempotency(IdempotencyStore):
    """幂等存储替身：`begin` 恒真（首次占用）、`load` 恒空、`save` 记录写入。"""

    auto_register: bool = False

    def __init__(self) -> None:
        """初始化。"""
        self.saved: ConcurrentStableList[tuple[str, ConcurrentStableDict[str, object]]] = ConcurrentStableList()

    async def begin(self, key: str, *, ttl: int = 60) -> bool:
        """恒返回 True（首次占用）。"""
        del key, ttl
        return True

    async def load(self, key: str) -> dict[str, object] | None:  # bare-collections:allow - 幂等契约载荷是内置 dict
        """恒返回 None（首次请求还没有结果）。"""
        del key
        return None

    async def save(  # bare-collections:allow - 幂等契约载荷是内置 dict
        self, key: str, payload: dict[str, object], *, ttl: int = 60
    ) -> None:
        """记录写入。"""
        del ttl
        self.saved.add((key, ConcurrentStableDict(payload)))

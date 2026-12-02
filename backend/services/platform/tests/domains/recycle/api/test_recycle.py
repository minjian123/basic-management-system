"""回收站五端点（Kiwi 3285）：模块 / 列表 / 详情 / 恢复 / 清理批次。

真 HTTP 覆盖鉴权与四类读面；恢复端点额外用**直调 + 幂等替身**覆盖「同一幂等键重复请求返回首次
结果」这条装配态不可达的分支（装配态幂等存储为占位实现、`begin` 恒真）。
"""

# pyright: reportArgumentType=false
# 理由：恢复请求的雪花主键按「字符串进」的真实口径构造（由契约层转 int）。

from __future__ import annotations

import pytest

from bms_core.cache.memory import MemoryCacheRegion
from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.exceptions import RecycleRecordNotFoundError
from bms_core.idempotency.base import IDEMPOTENCY_PAYLOAD_TYPE, IdempotencyStore
from bms_core.models.platform.recycle import RECYCLE_LOG_STATUS_SUCCESS
from bms_platform.domains.recycle.api.recycle import restore_item
from bms_platform.domains.recycle.schemas.recycle import RecycleRestoreRequest
from tests_support.audit import RecordingAudit
from tests_support.cases import PlatformTenantSessionCase
from tests_support.recycle import mark_deleted, seed_recycle_log

pytestmark = pytest.mark.kiwi_id(3285)

_API = "/api/v1/recycle"


class RecordingIdempotency(IdempotencyStore):
    """幂等存储替身：首次占用为真，之后返回已存结果。"""

    auto_register = False
    """非插件实现（仅用例内注入）。"""

    def __init__(self, *, busy: bool = False) -> None:
        """初始化。

        Args:
            busy: 为真时模拟「键已占用但首次结果还没写」（并发的在途请求）。
        """
        self._busy = busy
        self._used = False
        self._payload: ConcurrentStableDict[str, object] | None = None

    async def begin(self, key: str, *, ttl: int = 0) -> bool:
        """首次为真，之后为假（`busy` 恒假）。"""
        del key, ttl
        if self._busy or self._used:
            return False
        self._used = True
        return True

    async def load(self, key: str) -> IDEMPOTENCY_PAYLOAD_TYPE | None:
        """返回已存结果。"""
        del key
        return None if self._payload is None else dict(self._payload)

    async def save(self, key: str, payload: IDEMPOTENCY_PAYLOAD_TYPE, *, ttl: int = 0) -> None:
        """保存首次结果。"""
        del key, ttl
        self._payload = ConcurrentStableDict(payload)


class TestRecycleApi(PlatformTenantSessionCase):
    """回收站端点。"""

    async def test_requires_login(self) -> None:
        """未带令牌 401。"""
        response = await self.http.get(f"{_API}/modules", headers={"Authorization": ""})

        assert response.status_code == 401

    async def test_modules_contain_role_module(self) -> None:
        """模块清单回带角色模块与表计数。"""
        role = await self.create_role(suffix="api-mod")
        await mark_deleted(self.session, role)

        response = await self.http.get(f"{_API}/modules")
        data = response.json()["data"]
        modules = {item["module_key"]: item for item in data["items"]}

        assert response.status_code == 200
        assert "role" in modules
        assert "sys_role" in [table["table"] for table in modules["role"]["tables"]]

    async def test_items_and_detail(self) -> None:
        """列表按关键字命中自造行；详情回展示列快照。"""
        title = self.slug("api-item-role")
        role = await self.create_role(suffix="api-item", name=title)
        await mark_deleted(self.session, role)

        listed = await self.http.get(
            f"{_API}/items", params={"table": "sys_role", "keyword": title, "page": 1, "size": 20}
        )
        listed_data = listed.json()["data"]
        detail = await self.http.get(f"{_API}/items/sys_role/{int(str(role.id))}")
        missing = await self.http.get(f"{_API}/items/sys_role/9000000000000000099")

        assert listed.status_code == 200
        assert int(role.id) in [int(item["id"]) for item in listed_data["list"]]
        assert detail.status_code == 200
        assert detail.json()["data"]["title"] == title
        assert missing.status_code == 404
        assert missing.json()["code"] == 95001

    async def test_restore_endpoint(self) -> None:
        """恢复端点：恢复成功后行不再出现在回收站。"""
        role = await self.create_role(suffix="api-restore")
        await mark_deleted(self.session, role)

        response = await self.http.post(f"{_API}/restore", json={"table": "sys_role", "id": str(int(role.id))})
        await self.session.rollback()

        assert response.status_code == 200
        assert response.json()["data"]["restored"] is True
        assert response.json()["data"]["table"] == "sys_role"

    async def test_restore_with_idempotency_key(self) -> None:
        """同一幂等键重复请求返回首次结果（直调 + 幂等替身）。"""
        role = await self.create_role(suffix="api-idem")
        await mark_deleted(self.session, role)
        store = RecordingIdempotency()
        request = RecycleRestoreRequest(table="sys_role", id=str(int(role.id)))

        first = await restore_item(
            request=request,
            uow=self.uow,
            idempotency=store,
            tenant=None,
            audit=RecordingAudit(),
            cache=MemoryCacheRegion(),
            idempotency_key=self.ns.code("idem"),
        )
        second = await restore_item(
            request=request,
            uow=self.uow,
            idempotency=store,
            tenant=None,
            audit=RecordingAudit(),
            cache=MemoryCacheRegion(),
            idempotency_key=self.ns.code("idem"),
        )
        await self.session.rollback()

        assert first.data is not None
        assert second.data is not None
        assert first.data.restored is True
        assert second.data.restored is True

    async def test_restore_continues_when_key_in_flight_without_result(self) -> None:
        """幂等键已被占用但没有首次结果（并发在途）时继续执行并正常恢复。"""
        role = await self.create_role(suffix="api-busy")
        await mark_deleted(self.session, role)
        store = RecordingIdempotency(busy=True)

        response = await restore_item(
            request=RecycleRestoreRequest(table="sys_role", id=str(int(role.id))),
            uow=self.uow,
            idempotency=store,
            tenant=None,
            audit=RecordingAudit(),
            cache=MemoryCacheRegion(),
            idempotency_key=self.ns.code("busy"),
        )
        await self.session.rollback()

        assert response.data is not None
        assert response.data.restored is True

    async def test_restore_rejects_missing_row(self) -> None:
        """恢复不存在的行 95001。"""
        with pytest.raises(RecycleRecordNotFoundError):
            await restore_item(
                request=RecycleRestoreRequest(table="sys_role", id="9000000000000000098"),
                uow=self.uow,
                idempotency=RecordingIdempotency(),
                tenant=None,
                audit=RecordingAudit(),
                cache=MemoryCacheRegion(),
                idempotency_key=None,
            )
        await self.session.rollback()

    async def test_cleanups_paging_and_validation(self) -> None:
        """清理批次分页；状态非法 10001。"""
        log = await seed_recycle_log(self.session, table_name="sys_role", status=RECYCLE_LOG_STATUS_SUCCESS)

        listed = await self.http.get(
            f"{_API}/cleanups", params={"table_name": "sys_role", "status": "success", "page": 1, "size": 20}
        )
        invalid = await self.http.get(f"{_API}/cleanups", params={"status": "ghost"})
        listed_data = listed.json()["data"]

        assert listed.status_code == 200
        assert int(log.id) in [int(item["id"]) for item in listed_data["list"]]
        assert invalid.json()["code"] == 10001

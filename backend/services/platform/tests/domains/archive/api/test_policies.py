"""归档策略端点（Kiwi 3257）：分页、增改删与手动触发。

口径（14_01）：
- 权限三分：`archive:query`（读）/ `archive:manage`（增改删）/ `archive:trigger`（手动触发）；
- 增改走服务层同一套校验（目标 / 批次 / 登记表 / 审计分片特批），故**真实写入类用例各分配一张
  已登记表**并在收尾删掉自造行；
- 手动触发只把作业入队（`platform.archive.run`），不在这里执行归档；停用策略不可触发（`93007`）。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.models.platform.archive import SysArchivePolicy
from tests_support.archive import policy_table, seed_policy
from tests_support.cases import PlatformSessionCase

pytestmark = pytest.mark.kiwi_id(3257)

_API = "/api/v1/archive/policies"


class _PolicyApiCase(PlatformSessionCase):
    """端点用例公共构造（平台库会话 + 应用客户端 + 收尾删自造策略）。"""

    _created: ConcurrentStableList[SysArchivePolicy] = ConcurrentStableList()

    async def setup_layer(self) -> None:
        """前置：清空自造策略登记（收尾统一删）。"""
        await super().setup_layer()
        self._created.clear()

    async def cleanup_layer(self) -> None:
        """后置：硬删自造策略（按主键重取，避免已删行再删报错）。"""
        for policy in self._created:
            fresh = await self.session.get(SysArchivePolicy, int(policy.id))
            if fresh is not None:
                await self.session.delete(fresh)
        await self.session.commit()
        await super().cleanup_layer()

    async def create_policy(self, table_name: str) -> ConcurrentStableDict[str, object]:
        """经端点新增策略并登记收尾清理。"""
        response = await self.http.post(
            _API,
            json={"table_name": table_name, "time_field": "created_at", "threshold_days": 30},
        )
        data = response.json()["data"]
        stored = await self.session.get(SysArchivePolicy, int(data["id"]))
        if stored is not None:
            self._created.add(stored)
        return ConcurrentStableDict(dict(data))


class TestPolicyQueryApi(_PolicyApiCase):
    """分页查询。"""

    async def test_list_filters_by_table(self) -> None:
        """按表名筛选收敛到本用例策略。"""
        table_name = self.slug("api-list")
        await seed_policy(self.session, table_name=table_name)

        response = await self.http.get(_API, params={"page": 1, "size": 10, "table_name": table_name})
        data = response.json()["data"]

        assert data["total"] == 1
        assert data["list"][0]["table_name"] == table_name
        assert data["list"][0]["id"] == str(int(data["list"][0]["id"]))


class TestPolicyWriteApi(_PolicyApiCase):
    """新增 / 修改 / 删除。"""

    async def test_create_and_duplicate(self) -> None:
        """新增成功回带条目；同表再建 93001。"""
        table_name = policy_table(8)

        created = await self.create_policy(table_name)
        duplicate = await self.http.post(_API, json={"table_name": table_name, "time_field": "created_at"})

        assert created["table_name"] == table_name
        assert isinstance(created["batch_size"], int)
        assert duplicate.json()["code"] == 93001

    async def test_create_rejects_bad_table(self) -> None:
        """未登记表（10001）。"""
        response = await self.http.post(_API, json={"table_name": self.slug("api-absent"), "time_field": "created_at"})

        assert response.json()["code"] == 10001

    async def test_update_and_conflict(self) -> None:
        """修改成功（版本 +1）；版本不匹配 10004；不存在 93005。"""
        policy = await seed_policy(self.session, table_name=policy_table(9))
        version = int(policy.version)

        updated = await self.http.put(
            f"{_API}/{int(policy.id)}", json={"threshold_days": 5, "remark": "端点改", "version": version}
        )
        stale = await self.http.put(f"{_API}/{int(policy.id)}", json={"threshold_days": 6, "version": version})
        missing = await self.http.put(f"{_API}/9000000000000000081", json={"threshold_days": 6, "version": 1})

        data = updated.json()["data"]
        assert data["threshold_days"] == 5
        assert data["remark"] == "端点改"
        assert data["version"] == version + 1
        assert stale.json()["code"] == 10004
        assert missing.json()["code"] == 93005

    async def test_delete_requires_disabled(self) -> None:
        """启用中不可删（10001）；停用后可删并回带删除结果。"""
        enabled = await seed_policy(self.session, table_name=self.slug("api-del-on"))
        disabled = await seed_policy(self.session, table_name=self.slug("api-del-off"), status="disabled")

        refused = await self.http.delete(f"{_API}/{int(enabled.id)}")
        deleted = await self.http.delete(f"{_API}/{int(disabled.id)}")

        assert refused.json()["code"] == 10001
        assert deleted.json()["data"]["deleted"] is True

    async def test_delete_missing(self) -> None:
        """策略不存在（93005）。"""
        response = await self.http.delete(f"{_API}/9000000000000000082")

        assert response.json()["code"] == 93005


class TestPolicyTriggerApi(_PolicyApiCase):
    """手动触发。"""

    async def test_trigger_enqueues_job(self) -> None:
        """启用策略可触发：回带作业主键与策略主键（只入队，不在此执行）。"""
        policy = await seed_policy(self.session, table_name=self.slug("api-trigger"), threshold_days=100_000)

        response = await self.http.post(f"{_API}/{int(policy.id)}/trigger")
        data = response.json()["data"]

        assert data["policy_id"] == str(int(policy.id))
        assert data["job_id"] == str(int(data["job_id"]))

    async def test_trigger_rejects_disabled_and_missing(self) -> None:
        """停用策略不可触发（93007）；不存在 93005。"""
        disabled = await seed_policy(self.session, table_name=self.slug("api-trigger-off"), status="disabled")

        refused = await self.http.post(f"{_API}/{int(disabled.id)}/trigger")
        missing = await self.http.post(f"{_API}/9000000000000000083/trigger")

        assert refused.json()["code"] == 93007
        assert missing.json()["code"] == 93005

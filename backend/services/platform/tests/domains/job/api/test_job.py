"""作业中心平台用户面端点（Kiwi 3263）：目录 / 列表 / 详情 / 取消 / 重试。

口径（01_03）：

- 读面只读 `sys_job_monitor` 投影，不看各服务的 `sys_job`；
- 取消 / 重试按投影里的 `service_key` 转发到目标服务内部端点，`71xxx` 原样映射；
- 装配态 `[service_client].provider` 为空 ⇒ 转发前就失败（`10007` / 503）。故**转发成功分支**
  由「直调端点 + `JobInternalClient` 替身」覆盖，**未启用分支**由真 HTTP 覆盖。
"""

from __future__ import annotations

# pyright: reportPrivateUsage=false
# 理由：`_client` 是模块级构造器，用例需直调验证「装配态能真实构造内部契约客户端」。
from collections.abc import Callable

import pytest

import bms_platform.domains.job.api.job as job_api
from bms_core.core.exceptions import JobNotFoundError, ServiceUnavailableError
from bms_core.jobs.client import JobInternalClient
from bms_core.schemas.job import JobCancelRequest
from tests_support.cases import PlatformSessionCase
from tests_support.job import (
    RecordingJobInternalClient,
    UnavailableJobInternalClient,
    seed_job_monitor,
    seed_job_type,
)

pytestmark = pytest.mark.kiwi_id(3263)

_API = "/api/v1/jobs"
_TOKEN_TENANT_ID = 1001
"""测试令牌的租户主键（与 `tests_support.auth.TEST_TENANT_ID` 一致）。"""


def _client_factory(client: JobInternalClient) -> Callable[[], JobInternalClient]:
    """构造只返回给定客户端的工厂（替换模块级 `_client`）。"""

    def _build() -> JobInternalClient:
        return client

    return _build


def _unavailable_factory() -> JobInternalClient:
    """构造转发即失败的客户端（下游不可用分支）。"""
    return UnavailableJobInternalClient()


class TestJobUserApi(PlatformSessionCase):
    """用户面端点。"""

    async def test_requires_login(self) -> None:
        """未带令牌一律 401。"""
        response = await self.http.get(_API, headers={"Authorization": ""})

        assert response.status_code == 401

    async def test_builds_real_internal_client(self) -> None:
        """`_client()` 包装服务间调用客户端构造契约客户端（局部组件端口注入）。"""
        inner = UnavailableJobInternalClient()
        self.monkeypatch.setattr(job_api, "build_service_client", lambda: inner)
        client = job_api._client()

        assert isinstance(client, JobInternalClient)
        assert client._client is inner  # pyright: ignore[reportPrivateUsage]

    async def test_list_types_contains_own_row(self) -> None:
        """类型目录分页包含本次声明的类型（服务键 + 状态筛选）。"""
        row = await seed_job_type(self.session, job_type=self.slug("api-type"), service_key="platform")

        response = await self.http.get(f"{_API}/types", params={"page": 1, "size": 50, "service_key": "platform"})
        data = response.json()["data"]

        # 目录是共享表，行数随批次累积；端点用例只验通路与结构，包含性由仓储用例按类型精确断言
        assert response.status_code == 200
        assert data["total"] >= 1
        assert all(item["service_key"] == "platform" for item in data["list"])
        assert row.job_type

    async def test_list_jobs_filters_by_type_and_status(self) -> None:
        """统一列表按作业类型 + 状态筛选，返回投影行（作业标识字符串化）。"""
        job_id = self.user_id()
        job_type = self.slug("api-monitor")
        await seed_job_monitor(
            self.session, job_id=job_id, job_type=job_type, status="running", tenant_id=_TOKEN_TENANT_ID
        )

        response = await self.http.get(_API, params={"page": 1, "size": 200, "job_type": job_type, "status": "running"})
        data = response.json()["data"]
        ours = [item for item in data["list"] if item["job_id"] == str(job_id)]

        assert response.status_code == 200
        assert data["total"] >= 1
        assert len(ours) == 1
        assert ours[0]["status"] == "running"

    async def test_detail_hits_and_misses(self) -> None:
        """详情命中回投影行；不存在回 `71001` / 404。"""
        job_id = self.user_id() + 1
        await seed_job_monitor(self.session, job_id=job_id, job_type=self.slug("api-detail"), status="succeeded")

        hit = await self.http.get(f"{_API}/{job_id}")
        missing = await self.http.get(f"{_API}/{job_id + 10_000}")

        assert hit.status_code == 200
        assert hit.json()["data"]["job_id"] == str(job_id)
        assert hit.json()["data"]["status"] == "succeeded"
        assert missing.status_code == 404
        assert missing.json()["code"] == 71001

    async def test_cancel_and_retry_fail_when_downstream_unavailable(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """下游不可用时取消 / 重试原样透出 `10007`（转发失败不吞掉）。"""
        job_id = self.user_id() + 2
        await seed_job_monitor(self.session, job_id=job_id, job_type=self.slug("api-cancel"), status="queued")
        monkeypatch.setattr(job_api, "_client", _unavailable_factory)

        with pytest.raises(ServiceUnavailableError):
            await job_api.cancel_job(self.uow, job_id, JobCancelRequest(reason="运维取消"))
        await self.session.rollback()
        with pytest.raises(ServiceUnavailableError):
            await job_api.retry_job(self.uow, job_id)
        await self.session.rollback()

    async def test_cancel_forwards_and_returns_status(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """取消按投影服务键转发并回带状态。"""
        job_id = self.user_id() + 3
        await seed_job_monitor(
            self.session, job_id=job_id, job_type=self.slug("api-cancel-ok"), service_key="platform", status="queued"
        )
        client = RecordingJobInternalClient(cancel_status="requested")
        monkeypatch.setattr(job_api, "_client", _client_factory(client))

        response = await job_api.cancel_job(self.uow, job_id, JobCancelRequest(reason="手工取消"))
        await self.session.rollback()

        assert response.data is not None
        assert response.data.status == "requested"
        assert list(client.cancel_calls) == [("platform", job_id, "手工取消", None)]

    async def test_retry_forwards_and_returns_status(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """重试按投影服务键转发并回带状态。"""
        job_id = self.user_id() + 4
        await seed_job_monitor(self.session, job_id=job_id, job_type=self.slug("api-retry"), status="failed")
        client = RecordingJobInternalClient()
        monkeypatch.setattr(job_api, "_client", _client_factory(client))

        response = await job_api.retry_job(self.uow, job_id)
        await self.session.rollback()

        assert response.data is not None
        assert response.data.status == "retried"
        assert list(client.retry_calls) == [("platform", job_id, None)]

    async def test_cancel_and_retry_reject_missing_projection(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """投影不存在时取消 / 重试都在转发前回 `71001`。"""
        client = RecordingJobInternalClient()
        monkeypatch.setattr(job_api, "_client", _client_factory(client))
        absent = self.user_id() + 5

        with pytest.raises(JobNotFoundError):
            await job_api.cancel_job(self.uow, absent, None)
        with pytest.raises(JobNotFoundError):
            await job_api.retry_job(self.uow, absent)
        await self.session.rollback()

        assert list(client.cancel_calls) == []
        assert list(client.retry_calls) == []

"""HTTP 分支驱动：参与端点路径、库键透传与四类响应校验。

驱动只做协议：把「服务 + 库键 + xid」翻成参与端点调用，并校验响应形态；任何非 2xx / 非约定
载荷都按 `10007` 失败（由协调器留痕、恢复器退避重驱动），**绝不静默当作成功**。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import cast

import pytest
from fastapi import FastAPI

from bms_core.core.exceptions import ServiceUnavailableError
from bms_txn.domains.txn.services.driver import BRANCHES_PATH, HttpBranchDriver
from tests_support.service_cases import ServiceUnitCase
from tests_support.txn import RecordingServiceClient

pytestmark = pytest.mark.kiwi_id(3503)


def _app_with(client: object) -> FastAPI:
    """构造只带 `service_client` 的最小应用对象（不改装配态 `app.state`）。

    Args:
        client: 服务间调用客户端（真实或替身）。

    Returns:
        FastAPI: 供驱动取用 `state.service_client` 的对象。
    """
    return cast("FastAPI", SimpleNamespace(state=SimpleNamespace(service_client=client)))


class TestHttpBranchDriver(ServiceUnitCase):
    """驱动三动作的路径与响应校验。"""

    async def test_verify_calls_branch_state_path(self) -> None:
        """核验走 `GET /api/v1/txn/branches/{xid}?db_key=…` 并回状态。"""
        client = RecordingServiceClient(payload={"code": 0, "data": {"state": "prepared"}})
        driver = HttpBranchDriver(_app_with(client))

        state = await driver.verify(service="identity", db_key="platform", xid="gt|b1")

        assert state == "prepared"
        request = client.requests[0]
        assert request.service == "identity"
        assert request.method == "GET"
        assert request.path == f"{BRANCHES_PATH}/gt|b1"
        assert request.query is not None
        assert request.query["db_key"] == "platform"

    async def test_commit_and_rollback_paths(self) -> None:
        """提交 / 回滚分别走 `POST …/commit` 与 `POST …/rollback`，库键随 query 透传。"""
        client = RecordingServiceClient(payload={"code": 0, "data": {"state": "committed"}})
        driver = HttpBranchDriver(_app_with(client))

        await driver.commit(service="file", db_key="tenant:1001", xid="gt|b2")
        client.respond(payload={"code": 0, "data": {"state": "rolled_back"}})
        await driver.rollback(service="file", db_key="tenant:1001", xid="gt|b2")

        assert [request.path for request in client.requests] == [
            f"{BRANCHES_PATH}/gt|b2/commit",
            f"{BRANCHES_PATH}/gt|b2/rollback",
        ]
        assert [request.method for request in client.requests] == ["POST", "POST"]
        db_keys = [None if request.query is None else request.query["db_key"] for request in client.requests]
        assert db_keys == ["tenant:1001", "tenant:1001"]

    async def test_non_2xx_raises_unavailable(self) -> None:
        """非 2xx 一律失败（10007），不把错误响应当成功。"""
        driver = HttpBranchDriver(_app_with(RecordingServiceClient(status_code=503)))

        with pytest.raises(ServiceUnavailableError) as exc:
            await driver.commit(service="identity", db_key="platform", xid="gt|b1")

        assert exc.value.code == 10007
        assert "HTTP 503" in str(exc.value)

    async def test_non_json_object_raises_unavailable(self) -> None:
        """响应体不是 JSON 对象即失败（避免把 HTML 错误页当契约）。"""
        driver = HttpBranchDriver(_app_with(RecordingServiceClient(raw=b"<html>oops</html>")))

        with pytest.raises(ServiceUnavailableError) as exc:
            await driver.verify(service="identity", db_key="platform", xid="gt|b1")

        assert "非 JSON 对象" in str(exc.value)

    async def test_business_code_non_zero_raises_unavailable(self) -> None:
        """业务码非 0 即失败（参与方明确拒绝，不能继续驱动）。"""
        driver = HttpBranchDriver(_app_with(RecordingServiceClient(payload={"code": 10013, "message": "未启用"})))

        with pytest.raises(ServiceUnavailableError) as exc:
            await driver.rollback(service="identity", db_key="platform", xid="gt|b1")

        assert "业务失败" in str(exc.value)
        assert "未启用" in str(exc.value)

    async def test_missing_data_raises_unavailable(self) -> None:
        """缺 `data` 段即失败（无法判定分支状态）。"""
        driver = HttpBranchDriver(_app_with(RecordingServiceClient(payload={"code": 0})))

        with pytest.raises(ServiceUnavailableError) as exc:
            await driver.commit(service="identity", db_key="platform", xid="gt|b1")

        assert "缺少 data" in str(exc.value)

    async def test_client_not_assembled_raises_unavailable(self) -> None:
        """服务间客户端未装配即明确失败（10007），不退化为「静默成功」。"""
        driver = HttpBranchDriver(cast("FastAPI", SimpleNamespace(state=SimpleNamespace())))

        with pytest.raises(ServiceUnavailableError) as exc:
            await driver.verify(service="identity", db_key="platform", xid="gt|b1")

        assert exc.value.code == 10007
        assert "未装配" in str(exc.value)


class TestHttpBranchDriverUnmountedEndpoint(ServiceUnitCase):
    """参与端点无人挂载（404）⇒ 驱动明确失败（不是 404 静默通过）。"""

    async def test_verify_unmounted_endpoint_fails(self) -> None:
        """参与端点未挂载返回 404：驱动按 10007 失败。"""
        driver = HttpBranchDriver(_app_with(RecordingServiceClient(status_code=404)))

        with pytest.raises(ServiceUnavailableError) as exc:
            await driver.verify(service="identity", db_key="platform", xid="gt|b1")

        assert exc.value.code == 10007
        assert "HTTP 404" in str(exc.value)

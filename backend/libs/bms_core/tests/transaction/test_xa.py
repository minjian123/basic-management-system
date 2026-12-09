"""XA 管理器门面与参与方（Kiwi 2834）：TM 调用 / 响应解析 / 工厂代理 / 未登记操作否决。

为什么钉住：这是调用方与 TM 之间唯一的协议面，三处错一条就会「事务看着提交了其实没提交」——
① 四动作的路径与方法写反（提交发成回滚），业务侧毫无感知；
② 响应判定只看 HTTP 不看业务码（TM 明确拒绝时被当成功），分支实际停在 `active`；
③ 快照解析过严（缺可选字段就抛）或过松（缺标识也当成功），前者让正常事务误判失败，后者掩盖协议错。
参与方侧则要保证「未登记的 `op` 整体否决」——绝不能部分执行后才发现少了一个操作。
"""

# pyright: reportPrivateUsage=false, reportArgumentType=false, reportUnknownArgumentType=false, reportUnknownMemberType=false, reportAttributeAccessIssue=false

from __future__ import annotations

import json
from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.core.config import Settings
from bms_core.core.exceptions import ServiceUnavailableError, TransactionUnavailableError
from bms_core.servicecall.base import BaseServiceClient, ServiceRequest, ServiceResponse
from bms_core.testing.case import UnitCase
from bms_core.transaction.base import (
    BRANCH_REJECTED,
    TM_SERVICE_NAME,
    TRANSACTION_MANAGER_KEY,
    TRANSACTION_PARTICIPANT_KEY,
    BranchHandlerRegistry,
    BranchOp,
    BranchSpec,
)
from bms_core.transaction.xa import (
    GLOBAL_TXN_PATH,
    XA_PLUGIN_NAME,
    XaTransactionManager,
    XaTransactionManagerFactory,
    XaTransactionParticipant,
    XaTransactionParticipantFactory,
    _LazyEngineRegistry,
    _matches_recovered,
    _recovered_text,
)

pytestmark = pytest.mark.kiwi_id(2834)


class _RecordingServiceClient(BaseServiceClient):
    """服务间调用替身：记录请求并回预设响应（业务端口替身，非引擎 / 会话替身）。"""

    auto_register = False
    plugin_name = "recording"

    def __init__(self, response: ServiceResponse) -> None:
        """初始化。

        Args:
            response: 预设响应。
        """
        self.response = response
        self.calls: ConcurrentStableList[ServiceRequest] = ConcurrentStableList()

    async def call(self, request: ServiceRequest) -> ServiceResponse:
        """记录请求并回预设响应。

        Args:
            request: 调用请求。

        Returns:
            ServiceResponse: 预设响应。
        """
        self.calls.add(request)
        return self.response


class _RecordingEngines:
    """同步引擎提供者替身：只记录取用参数并回标记对象（不建引擎、不建连）。"""

    def __init__(self) -> None:
        """初始化。"""
        self.calls: ConcurrentStableList[tuple[str, bool]] = ConcurrentStableList()
        self.engine = SimpleNamespace(kind="sync-engine")

    async def get_sync(self, db_key: str = "platform", *, read_only: bool = False) -> Any:
        """记录取用并回标记对象。

        Args:
            db_key: 数据源键。
            read_only: 是否只读。

        Returns:
            Any: 标记对象。
        """
        self.calls.add((db_key, read_only))
        return self.engine


def _envelope(data: object, *, code: int = 0, status: int = 200) -> ServiceResponse:
    """构造 TM 响应（统一信封 `{code, message, data}`）。

    Args:
        data: 业务载荷。
        code: 业务码。
        status: HTTP 状态码。

    Returns:
        ServiceResponse: 响应。
    """
    payload: object = dict(cast("Mapping[str, object]", data)) if isinstance(data, Mapping) else data
    body = json.dumps({"code": code, "message": "ok", "data": payload}).encode()
    return ServiceResponse(status_code=status, content=body)


def _snapshot(**overrides: object) -> ConcurrentStableDict[str, object]:
    """构造快照载荷。

    Args:
        **overrides: 字段覆盖。

    Returns:
        ConcurrentStableDict[str, object]: 快照载荷。
    """
    payload: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "global_txn_id": "1001",
            "caller_service": "platform",
            "state": "active",
            "branches": [
                {
                    "branch_id": "b1",
                    "service": "platform",
                    "db_key": "platform",
                    "xid": "1001|b1",
                    "state": "active",
                    "retry_count": 2,
                }
            ],
        }
    )
    for name, value in overrides.items():
        payload.set(name, value)
    return payload


class TestManagerPaths(UnitCase):
    """四动作的路径 / 方法 / 载荷与快照解析。"""

    async def test_begin_posts_branches_to_tm(self) -> None:
        """开启：`POST /api/v1/txn/global`，目标服务 `txn`，分支声明随载荷下发。"""
        client = _RecordingServiceClient(_envelope(_snapshot()))
        manager = XaTransactionManager(client)

        snapshot = await manager.begin(
            caller_service="platform",
            branches=ConcurrentStableList((BranchSpec(branch_id="b1", service="platform", db_key="platform"),)),
        )

        assert manager.enabled is True
        request = client.calls[0]
        assert (request.service, request.method, request.path) == (TM_SERVICE_NAME, "POST", GLOBAL_TXN_PATH)
        assert request.json_body is not None
        assert request.json_body["branches"] == [{"branch_id": "b1", "service": "platform", "db_key": "platform"}]
        assert snapshot.global_txn_id == "1001"
        assert snapshot.branches[0].xid == "1001|b1"
        assert snapshot.branches[0].retry_count == 2

    async def test_begin_passes_timeout_when_given(self) -> None:
        """开启：显式超时随载荷下发。"""
        client = _RecordingServiceClient(_envelope(_snapshot()))
        manager = XaTransactionManager(client)

        await manager.begin(caller_service="platform", branches=ConcurrentStableList(), timeout_seconds=12.5)

        assert client.calls[0].json_body is not None
        assert client.calls[0].json_body["timeout_seconds"] == 12.5

    @pytest.mark.parametrize(
        ("action", "method", "suffix"),
        [("commit", "POST", "/commit"), ("rollback", "DELETE", ""), ("status", "GET", "")],
    )
    async def test_driven_actions_use_expected_paths(self, action: str, method: str, suffix: str) -> None:
        """提交发 `POST .../commit`、回滚发 `DELETE`、查询发 `GET`（同一基路径）。"""
        client = _RecordingServiceClient(_envelope(_snapshot(state="committed")))
        manager = XaTransactionManager(client)

        await getattr(manager, action)("1001")

        request = client.calls[0]
        assert (request.method, request.path) == (method, f"{GLOBAL_TXN_PATH}/1001{suffix}")


class TestManagerRejections(UnitCase):
    """TM 响应拒绝口径。"""

    async def test_non_2xx_is_service_unavailable(self) -> None:
        """传输层非 2xx ⇒ `10007`（下游不可用）。"""
        manager = XaTransactionManager(_RecordingServiceClient(_envelope(None, status=503)))

        with pytest.raises(ServiceUnavailableError) as exc:
            await manager.status("1001")

        self.assert_error(exc.value, code=10007)

    async def test_non_object_payload_is_transaction_unavailable(self) -> None:
        """响应体不是 JSON 对象（代理页 / 文本）⇒ `10013`。"""
        manager = XaTransactionManager(_RecordingServiceClient(ServiceResponse(status_code=200, content=b"<html>")))

        with pytest.raises(TransactionUnavailableError):
            await manager.status("1001")

    async def test_business_failure_is_service_unavailable(self) -> None:
        """业务码非 0（TM 明确拒绝）⇒ `10007`，不得当成功。"""
        manager = XaTransactionManager(_RecordingServiceClient(_envelope(None, code=10013)))

        with pytest.raises(ServiceUnavailableError):
            await manager.status("1001")

    @pytest.mark.parametrize("data", [None, []])
    async def test_missing_data_is_transaction_unavailable(self, data: object) -> None:
        """响应缺 `data` 或其不是对象 ⇒ `10013`。"""
        manager = XaTransactionManager(_RecordingServiceClient(_envelope(data)))

        with pytest.raises(TransactionUnavailableError):
            await manager.status("1001")

    async def test_snapshot_without_identity_is_rejected(self) -> None:
        """快照缺全局事务标识 / 状态 ⇒ `10013`。"""
        manager = XaTransactionManager(_RecordingServiceClient(_envelope({"state": "active"})))

        with pytest.raises(TransactionUnavailableError):
            await manager.status("1001")

    async def test_branch_list_is_tolerant(self) -> None:
        """分支清单缺省 / 非列表按空；列表内非对象项跳过；缺字段回落空串。"""
        manager = XaTransactionManager(_RecordingServiceClient(_envelope({"global_txn_id": "1", "state": "active"})))
        assert list((await manager.status("1001")).branches) == []

        tolerant = XaTransactionManager(
            _RecordingServiceClient(
                _envelope({"global_txn_id": "1", "state": "active", "caller_service": 7, "branches": [1, {}]})
            )
        )
        snapshot = await tolerant.status("1001")

        assert snapshot.caller_service == ""
        assert [(ref.branch_id, ref.retry_count) for ref in snapshot.branches] == [("", 0)]


class TestFactories(UnitCase):
    """工厂与延迟取用代理。"""

    async def test_manager_factory_forwards_through_adapter(self) -> None:
        """管理器工厂经应用 state 延迟取服务间客户端，调用照常转发。"""
        client = _RecordingServiceClient(_envelope(_snapshot()))
        app = SimpleNamespace(state=SimpleNamespace(service_client=client))

        manager = XaTransactionManagerFactory(Settings(), cast("Any", app)).create()

        snapshot = await manager.status("1001")

        assert manager.plugin_name == XA_PLUGIN_NAME
        assert manager.plugin_key == TRANSACTION_MANAGER_KEY
        assert snapshot.global_txn_id == "1001"
        assert len(client.calls) == 1

    async def test_participant_factory_uses_app_registry_when_present(self) -> None:
        """参与方工厂：应用 state 上有分支处理器就复用，没有则新建空注册表。"""
        registry = BranchHandlerRegistry()
        wired = SimpleNamespace(state=SimpleNamespace(branch_handlers=registry))
        bare = SimpleNamespace(state=SimpleNamespace())

        participant = XaTransactionParticipantFactory(Settings(), cast("Any", wired)).create()
        fallback = XaTransactionParticipantFactory(Settings(), cast("Any", bare)).create()

        assert participant.plugin_name == XA_PLUGIN_NAME
        assert participant.plugin_key == TRANSACTION_PARTICIPANT_KEY
        assert participant.enabled is True
        assert fallback.enabled is True

    async def test_lazy_engine_registry_forwards_to_app_state(self) -> None:
        """引擎注册表代理把取用转发到应用装配的注册表（延迟取用）。"""
        engines = _RecordingEngines()
        app = SimpleNamespace(state=SimpleNamespace(engine_registry=engines))

        engine = await _LazyEngineRegistry(cast("Any", app)).get_sync("platform", read_only=True)

        assert engine is engines.engine
        assert list(engines.calls) == [("platform", True)]


class TestParticipantRejection(UnitCase):
    """参与方：未登记操作整体否决（不触引擎）。"""

    def _participant(self, registry: BranchHandlerRegistry | None = None) -> XaTransactionParticipant:
        """构造参与方（引擎提供者故意留空：否决路径不应触碰引擎）。

        Args:
            registry: 分支处理器注册表。

        Returns:
            XaTransactionParticipant: 参与方实例。
        """
        return XaTransactionParticipant(cast("Any", None), registry or BranchHandlerRegistry())

    async def test_unregistered_op_is_rejected(self) -> None:
        """`op` 未登记即回 `rejected`（整体否决，不做部分执行）。"""
        participant = self._participant()
        ops = ConcurrentStableList((BranchOp(op="absent.op", args=ConcurrentStableFrozenDict()),))

        state = await participant.execute_branch(xid="1|b1", db_key="platform", ops=ops)

        assert state == BRANCH_REJECTED

    async def test_stats_variant_rejects_with_zero_stats(self) -> None:
        """统计变体同样否决：单操作未登记、多操作不采集统计，两条分支都回零统计。"""
        participant = self._participant()
        single = ConcurrentStableList((BranchOp(op="absent.op", args=ConcurrentStableFrozenDict()),))
        double = ConcurrentStableList(
            (
                BranchOp(op="absent.one", args=ConcurrentStableFrozenDict()),
                BranchOp(op="absent.two", args=ConcurrentStableFrozenDict()),
            )
        )

        single_state, single_stats = await participant.execute_branch_with_stats(
            xid="1|b1", db_key="platform", ops=single
        )
        double_state, double_stats = await participant.execute_branch_with_stats(
            xid="1|b2", db_key="platform", ops=double
        )

        assert (single_state, double_state) == (BRANCH_REJECTED, BRANCH_REJECTED)
        assert (single_stats.created, double_stats.created) == (0, 0)

    async def test_stats_probe_registration_is_kept(self) -> None:
        """统计探针按操作名登记（种子编排用）。"""
        participant = self._participant()
        probe = SimpleNamespace()

        participant.register_stats_probe("seed.op", cast("Any", probe))

        assert participant._stats_probes.get("seed.op") is probe


class TestDialectHelpers(UnitCase):
    """悬挂分支的文本归一与方言感知比对。"""

    async def test_recovered_text_normalizes(self) -> None:
        """bytes / bytearray 解码，其余按 `str()`（MySQL / 达梦 / PostgreSQL 各不同）。"""
        assert _recovered_text(b"xa-1") == "xa-1"
        assert _recovered_text(bytearray(b"xa-1")) == "xa-1"
        assert _recovered_text("xa-1") == "xa-1"
        assert _recovered_text(5) == "5"

    async def test_matches_by_dialect_hook(self) -> None:
        """方言提供 `matches_recovered_xid` 时以它为准（达梦的可回放载体）。"""

        def _matcher(xid: str, item: object) -> bool:
            """方言比对钩子（达梦按可回放载体匹配）。"""
            del xid
            return item == "carrier"

        engine = SimpleNamespace(dialect=SimpleNamespace(matches_recovered_xid=_matcher))

        assert _matches_recovered(cast("Any", engine), "1|b1", "carrier") is True
        assert _matches_recovered(cast("Any", engine), "1|b1", "other") is False

    async def test_matches_by_bytes_or_text(self) -> None:
        """MySQL 按 bytes、PostgreSQL 按文本比对。"""
        engine = SimpleNamespace(dialect=SimpleNamespace())

        assert _matches_recovered(cast("Any", engine), "1|b1", b"1|b1") is True
        assert _matches_recovered(cast("Any", engine), "1|b1", b"9|b9") is False
        assert _matches_recovered(cast("Any", engine), "1|b1", "1|b1") is True
        assert _matches_recovered(cast("Any", engine), "1|b1", "9|b9") is False


class TestReleasePreparedConnection(UnitCase):
    """已 PREPARE 分支的连接释放：失效丢弃，收尾不再尝试两阶段回滚。"""

    async def test_release_invalidates_instead_of_detaching(self) -> None:
        """释放走公开 API `invalidate()`（失效不回池），不再直接摸底层 DBAPI 连接。"""
        record: ConcurrentStableList[str] = ConcurrentStableList()

        class _Connection:
            """连接替身：记录失效 / 关闭，且不提供 `connection` 私有通路。"""

            def invalidate(self) -> None:
                record.add("invalidate")

            def close(self) -> None:
                record.add("close")

        await XaTransactionParticipant._release_prepared(_Connection())

        assert list(record) == ["invalidate"]

    async def test_safe_close_swallows_close_failure(self) -> None:
        """统一收尾的关闭失败不向上传播（清理不得掩盖原始异常）。"""

        class _BrokenConnection:
            """连接替身：关闭即抛（已失效连接二次关闭的常见形态）。"""

            def close(self) -> None:
                raise RuntimeError("关闭失败")

        await XaTransactionParticipant._safe_close(_BrokenConnection())

"""测试基类体系（Kiwi 2317）：生命周期 / 分层记录 / 接线 / 能力层报错。

重写口径：被测对象是 `Case` 的模板契约，属**纯单元**——`db_kind` / `service_key` 留空，
不碰共享库、不装配应用；需要接线的路径用假 `CaseProviders` 注入，收尾复位。
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.testing.case import (
    ApiCase,
    Case,
    CaseProviders,
    DbCase,
    UnitCase,
    get_case_providers,
    register_case_providers,
)

pytestmark = pytest.mark.kiwi_id(2317)


class _Recorder(UnitCase):
    """记录分层钩子调用顺序的替身。"""

    def __init__(self) -> None:
        """初始化调用记录。"""
        self.calls: ConcurrentStableList[str] = ConcurrentStableList()

    async def setup_layer(self) -> None:
        """记录分层装配。"""
        await super().setup_layer()
        self.calls.add("setup_layer")

    async def assert_invariants(self) -> None:
        """记录不变量断言。"""
        self.calls.add("assert_invariants")

    async def cleanup_layer(self) -> None:
        """记录分层清理。"""
        self.calls.add("cleanup_layer")


async def test_lifecycle_order_and_namespace() -> None:
    """生命周期：setup_layer → assert_invariants → cleanup_layer；命名空间与分层记录就绪。"""
    case = _Recorder()
    case.nodeid = "tests/test_case.py::test_x"

    await case.asyncSetUp()
    try:
        assert case.ns.prefix.startswith("w")
        assert len(case.ns.prefix) == 10
        assert tuple(case.layers) == (f"ns={case.ns.prefix}",)
    finally:
        await case.asyncTearDown()

    assert tuple(case.calls) == ("setup_layer", "assert_invariants", "cleanup_layer")


async def test_cleanup_runs_when_invariants_fail() -> None:
    """不变量失败：cleanup_layer 仍执行（finally 语义），异常照抛。"""

    class _Broken(_Recorder):
        async def assert_invariants(self) -> None:
            self.calls.add("assert_invariants")
            raise AssertionError("不变量失败")

    case = _Broken()
    await case.asyncSetUp()

    with pytest.raises(AssertionError, match="不变量失败"):
        await case.asyncTearDown()

    assert tuple(case.calls) == ("setup_layer", "assert_invariants", "cleanup_layer")


async def test_identity_and_config_go_through_providers() -> None:
    """身份与参数经 `CaseProviders` 生效，并记进 `layers`（出厂问题能定位到层）。"""
    calls: ConcurrentStableList[object] = ConcurrentStableList()

    @asynccontextmanager
    async def _config(values: Mapping[str, object]) -> AsyncGenerator[None]:
        calls.add(("config", tuple(sorted(values))))
        yield

    async def _identity(name: str) -> None:
        calls.add(("identity", name))

    def _db_url(kind: str) -> str:
        raise AssertionError(f"本用例不该取库：{kind}")

    def _headers() -> Mapping[str, str]:
        return {"Authorization": "Bearer probe"}

    saved = get_case_providers()
    register_case_providers(CaseProviders(db_url=_db_url, identity=_identity, config=_config, headers=_headers))
    try:

        class _Declared(UnitCase):
            identity = "system_admin"
            config = ConcurrentStableFrozenDict({"a.b": 1})

        case = _Declared()
        await case.asyncSetUp()
        await case.asyncTearDown()

        assert ("identity", "system_admin") in calls
        assert ("config", ("a.b",)) in calls
        assert any(layer.startswith("identity=") for layer in case.layers)
        assert any(layer.startswith("config=") for layer in case.layers)
    finally:
        if saved is not None:
            register_case_providers(saved)


async def test_api_case_without_service_key_reports_config_error() -> None:
    """能力层：没声明 `service_key` 却要客户端，属配置错误——显式报错，不静默返回空壳。"""
    case = ApiCase()
    case.nodeid = "t.py::a"
    await case.asyncSetUp()
    try:
        with pytest.raises(RuntimeError, match="service_key"):
            _ = case.http
    finally:
        await case.asyncTearDown()


async def test_db_kind_opens_session_and_records_layer(tmp_path: Path) -> None:
    """声明 `db_kind` 时基类开好会话：会话可用，`layers` 记下库类型。"""
    url = f"sqlite+aiosqlite:///{(tmp_path / 'probe.db').as_posix()}"
    saved = get_case_providers()

    async def _identity(name: str) -> None:
        raise AssertionError(f"本用例不该授权：{name}")

    @asynccontextmanager
    async def _config(values: Mapping[str, object]) -> AsyncGenerator[None]:
        raise AssertionError(f"本用例不该改参数：{values}")
        yield  # pragma: no cover - 上句必抛，仅为生成器形状

    register_case_providers(
        CaseProviders(db_url=lambda kind: url, identity=_identity, config=_config, headers=lambda: {})
    )
    try:

        class _Db(DbCase):
            pass

        case = _Db()
        case.nodeid = "t.py::db"
        await case.asyncSetUp()
        try:
            from sqlalchemy import text

            result = await case.db.execute(text("SELECT 1"))
            assert result.scalar_one() == 1
            assert f"db={DbCase.db_kind}" in case.layers
        finally:
            await case.asyncTearDown()
    finally:
        if saved is not None:
            register_case_providers(saved)


def test_capability_layer_defaults() -> None:
    """能力层默认声明：根系不取库 / 不取应用；`DbCase` 默认平台库。"""
    assert Case.db_kind is None
    assert Case.service_key is None
    assert DbCase.db_kind == "platform"

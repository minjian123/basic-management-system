"""能力取用模型与写路径判定（Kiwi 3035）。

为什么钉住：`CapabilityEndpoint` 是消费方**唯一**的能力取用返回模型——写路径判定错了会让
「写 / 强一致能力不得声明降级」的校验失效，`access_url()` 拼错了会让全部跨产品调用落到错地址。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false

from __future__ import annotations

import dataclasses

import pytest

from bms_core.collaboration.base import (
    WRITE_KINDS,
    CapabilityEndpoint,
    CapabilityMode,
    CapabilityTarget,
)
from bms_core.core.concurrent import ConcurrentStableFrozenList
from bms_core.core.exceptions import ParamError
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3035)


def _target(*, base_url: str = "http://svc.local:8000", mode: str = CapabilityMode.REMOTE) -> CapabilityTarget:
    """构造解析目标（只覆盖本文件关心的字段）。

    Args:
        base_url: 基址。
        mode: 部署模式。

    Returns:
        CapabilityTarget: 解析目标。
    """
    return CapabilityTarget(mode=mode, unit_key="core", service_key="identity", base_url=base_url)


def _endpoint(*, kind: str, path: str | None = "/api/v1/identity/users/{user_id}") -> CapabilityEndpoint:
    """构造能力取用结果。

    Args:
        kind: 访问面类别。
        path: 访问面路径模板。

    Returns:
        CapabilityEndpoint: 取用结果。
    """
    return CapabilityEndpoint(
        name="bms.identity.user.read",
        domain="identity",
        kind=kind,
        contract_version="1.0.0",
        target=_target(),
        path=path,
    )


class TestCapabilityMode(UnitCase):
    """部署模式取值与写路径类别。"""

    def test_modes_are_fixed_three(self) -> None:
        """三种部署模式取值固定（跨进程 / 同承载集合 / 同进程）。"""
        assert CapabilityMode.REMOTE == "remote"
        assert CapabilityMode.COLOCATED == "colocated"
        assert CapabilityMode.LOCAL == "local"

    def test_write_kinds_cover_write_and_txn_branch(self) -> None:
        """写 / 强一致类别为写与事务分支两项，且为不可变清单。"""
        assert list(WRITE_KINDS) == ["write", "txn-branch"]
        assert isinstance(WRITE_KINDS, ConcurrentStableFrozenList)
        with pytest.raises(TypeError):
            WRITE_KINDS.add("read")


class TestCapabilityTarget(UnitCase):
    """解析目标值对象。"""

    def test_db_keys_default_empty(self) -> None:
        """未由拓扑解析时库键为空集（消费方沿用按服务键派生）。"""
        target = _target()

        assert not target.db_keys
        assert target.unit_key == "core"
        assert target.service_key == "identity"

    def test_db_keys_are_frozen(self) -> None:
        """库键可显式给出且不可变。"""
        target = CapabilityTarget(
            mode=CapabilityMode.REMOTE,
            unit_key="dom-core",
            service_key="platform",
            base_url="http://dom-core:8000",
            db_keys=ConcurrentStableFrozenList[str](("platform_dom-core",)),
        )

        assert list(target.db_keys) == ["platform_dom-core"]

    def test_target_is_frozen(self) -> None:
        """值对象一经构造不可改写（消费方只读）。"""
        target = _target()

        with pytest.raises(dataclasses.FrozenInstanceError):
            target.unit_key = "other"  # type: ignore[misc]


class TestCapabilityEndpoint(UnitCase):
    """取用结果：写路径判定 / 访问面地址 / 冻结语义。"""

    @pytest.mark.parametrize(
        ("kind", "expected"), (("write", True), ("txn-branch", True), ("read", False), ("codes", False))
    )
    def test_is_write_path(self, kind: str, expected: bool) -> None:
        """写与事务分支属写路径；读与码表不是。"""
        assert _endpoint(kind=kind).is_write_path is expected

    def test_access_url_joins_base_and_path(self) -> None:
        """访问面地址 = 基址（去尾斜杠）+ 路径模板。"""
        endpoint = _endpoint(kind="read")

        assert endpoint.access_url() == "http://svc.local:8000/api/v1/identity/users/{user_id}"

    def test_access_url_strips_trailing_slash(self) -> None:
        """基址带尾斜杠时不产生双斜杠。"""
        endpoint = CapabilityEndpoint(
            name="bms.identity.user.read",
            domain="identity",
            kind="read",
            contract_version="1.0.0",
            target=_target(base_url="http://svc.local:8000/"),
            path="/api/v1/identity/users",
        )

        assert endpoint.access_url() == "http://svc.local:8000/api/v1/identity/users"

    def test_access_url_rejects_codes_without_path(self) -> None:
        """码表类能力无访问面：取地址即拒（不得据此发起调用）。"""
        endpoint = _endpoint(kind="codes", path=None)

        with pytest.raises(ParamError) as exc:
            endpoint.access_url()

        self.assert_error(exc.value, code=10001)
        assert "无访问面" in str(exc.value)

    def test_permission_codes_default_empty(self) -> None:
        """业务码集合缺省为空集。"""
        assert not _endpoint(kind="read").permission_codes

    def test_endpoint_is_frozen(self) -> None:
        """取用结果不可改写。"""
        endpoint = _endpoint(kind="read")

        with pytest.raises(dataclasses.FrozenInstanceError):
            endpoint.kind = "write"  # type: ignore[misc]

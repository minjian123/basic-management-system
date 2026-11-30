"""跨产品域分支换算（Kiwi 3084）：分支三要素、分支动作名与内部写请求构造。

用户保存与角色保存共用同一套换算：分支标识 / 承载服务 / 租户库键必须来自同一份能力声明，
声明漂移即 fail-closed（否则一条事务会被拆成两个参与者，或同一事务内撞标识）。
"""

from __future__ import annotations

from collections.abc import Iterable

import pytest

from bms_core.collaboration.base import CapabilityEndpoint, CapabilityTarget
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.exceptions import CatalogError
from bms_core.db.keys import TENANT_DB_KEY_PREFIX, build_tenant_db_key
from bms_platform.services.user_role_branch import UserRoleBranch, branch_op, branch_target, internal_write_request
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3084)

_PLATFORM_DB_KEY = f"{TENANT_DB_KEY_PREFIX}demo"


def _endpoint(
    *,
    name: str = "mdm.mdm.user-roles",
    service_key: str = "mdm",
    branch_id: str | None = "mdm-user",
    branch_op_name: str | None = "user.assign",
    db_keys: Iterable[str] = (),
) -> CapabilityEndpoint:
    """构造一条能力取用结果（只填本模块用到的字段）。

    Args:
        name: 能力名。
        service_key: 承载服务键。
        branch_id: 事务分支标识。
        branch_op_name: 分支动作名。
        db_keys: 拓扑解析出的库键。

    Returns:
        CapabilityEndpoint: 能力取用结果。
    """
    return CapabilityEndpoint(
        name=name,
        domain="mdm",
        kind="txn-branch",
        contract_version="1",
        target=CapabilityTarget(
            mode="process",
            unit_key=service_key,
            service_key=service_key,
            base_url=f"http://{service_key}.internal",
            db_keys=ConcurrentStableFrozenList(db_keys),
        ),
        path="/api/v1/internal/users/{user_id}/assignments",
        branch_id=branch_id,
        branch_op=branch_op_name,
    )


class TestBranchTarget(PlatformUnitCase):
    """分支三要素的取法。"""

    def test_consistent_declarations_make_one_branch(self) -> None:
        """同一保存请求的多段一致 ⇒ 一个分支；库键按承载服务回退派生。"""
        branch = branch_target(
            ConcurrentStableList((_endpoint(), _endpoint(name="mdm.mdm.user-depts", branch_op_name="dept.assign"))),
            platform_db_key=_PLATFORM_DB_KEY,
        )

        assert isinstance(branch, UserRoleBranch)
        assert branch.branch_id == "mdm-user"
        assert branch.service_key == "mdm"
        assert branch.db_key == build_tenant_db_key("demo", service="mdm")

    def test_declared_db_key_wins(self) -> None:
        """拓扑解析给了库键就取之（不再按服务键派生）。"""
        branch = branch_target(
            ConcurrentStableList((_endpoint(db_keys=("tenant_mdm_t9",)),)),
            platform_db_key=_PLATFORM_DB_KEY,
        )

        assert branch.db_key == "tenant_mdm_t9"

    def test_different_branch_ids_rejected(self) -> None:
        """分支标识不唯一 ⇒ 拒绝（同一请求不能拆成两个参与者）。"""
        with pytest.raises(CatalogError, match="branch_id"):
            branch_target(
                ConcurrentStableList((_endpoint(), _endpoint(branch_id="mdm-dept"))),
                platform_db_key=_PLATFORM_DB_KEY,
            )

    def test_different_service_keys_rejected(self) -> None:
        """承载服务不唯一 ⇒ 拒绝。"""
        with pytest.raises(CatalogError, match="service_key"):
            branch_target(
                ConcurrentStableList((_endpoint(), _endpoint(service_key="mdm2"))),
                platform_db_key=_PLATFORM_DB_KEY,
            )

    def test_missing_branch_id_rejected(self) -> None:
        """写 / 强一致能力必须声明分支标识，缺失即拒。"""
        with pytest.raises(CatalogError, match="branch_id"):
            branch_target(
                ConcurrentStableList((_endpoint(branch_id=None),)),
                platform_db_key=_PLATFORM_DB_KEY,
            )

    def test_missing_branch_op_rejected(self) -> None:
        """分支动作名缺失即声明不全，fail-closed。"""
        with pytest.raises(CatalogError, match="branch_op"):
            branch_op(_endpoint(branch_op_name=None))

    def test_branch_op_returned(self) -> None:
        """分支动作名按声明原样返回。"""
        assert branch_op(_endpoint()) == "user.assign"


class TestInternalWriteRequest(PlatformUnitCase):
    """内部写通道请求的构造口径。"""

    def test_method_path_and_body(self) -> None:
        """方法固定 PUT，路径按模板渲染，请求体原样透传。"""
        request = internal_write_request(
            _endpoint(),
            params=ConcurrentStableFrozenDict({"user_id": 7}),
            body=ConcurrentStableDict({"role_ids": [1, 2]}),
            idempotency_key=None,
            tenant_id="1001",
        )

        assert request.service == "mdm"
        assert request.method == "PUT"
        assert request.path.endswith("/users/7/assignments")
        assert request.base_url == "http://mdm.internal"
        assert request.headers is not None
        assert "Idempotency-Key" not in dict(request.headers)
        assert request.json_body is not None
        assert dict(request.json_body) == {"role_ids": [1, 2]}

    def test_idempotency_key_passed_through_form_header(self) -> None:
        """非空幂等键经请求头透传。"""
        request = internal_write_request(
            _endpoint(),
            params=ConcurrentStableFrozenDict({"user_id": "7"}),
            body=ConcurrentStableDict(),
            idempotency_key="op-1",
            tenant_id=None,
        )

        assert request.headers is not None
        assert request.headers.get("Idempotency-Key") == "op-1"
        assert request.tenant_id is None

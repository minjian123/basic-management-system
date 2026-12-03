"""全局事务开启请求契约：分支声明与超时边界。

契约是 TM 对外唯一入口形态：分支标识进 XA `bqual`（≤16 字节）、服务键进寻址、库键不透明透传；
发起方一律取自服务身份，**不由请求体声明**（多出来的字段直接拒收）。
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableList
from bms_txn.domains.txn.schemas.ledger import BeginGlobalTxnRequest, BranchSpecRequest
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3496)


class TestBranchSpecRequest(ServiceUnitCase):
    """分支声明三字段的边界。"""

    async def test_valid_branch_spec(self) -> None:
        """三字段齐全即通过，取值原样保留。"""
        spec = BranchSpecRequest(branch_id="b1", service="identity", db_key="platform")

        assert spec.branch_id == "b1"
        assert spec.service == "identity"
        assert spec.db_key == "platform"

    async def test_branch_id_length_bounds(self) -> None:
        """分支标识 1~16 字符（上限来自 XA `bqual`），越界两种都拒。"""
        assert BranchSpecRequest(branch_id="b" * 16, service="identity", db_key="platform").branch_id == "b" * 16

        with pytest.raises(ValidationError):
            BranchSpecRequest(branch_id="", service="identity", db_key="platform")
        with pytest.raises(ValidationError):
            BranchSpecRequest(branch_id="b" * 17, service="identity", db_key="platform")

    async def test_service_and_db_key_bounds(self) -> None:
        """服务键 ≤64、库键 ≤128，超长一律拒（避免寻址串被截断）。"""
        assert BranchSpecRequest(branch_id="b1", service="s" * 64, db_key="d" * 128).db_key == "d" * 128

        with pytest.raises(ValidationError):
            BranchSpecRequest(branch_id="b1", service="s" * 65, db_key="platform")
        with pytest.raises(ValidationError):
            BranchSpecRequest(branch_id="b1", service="identity", db_key="d" * 129)

    async def test_service_and_db_key_required(self) -> None:
        """服务键与库键缺一即拒（分支无法寻址）。"""
        with pytest.raises(ValidationError):
            BranchSpecRequest.model_validate({"branch_id": "b1", "db_key": "platform"})
        with pytest.raises(ValidationError):
            BranchSpecRequest.model_validate({"branch_id": "b1", "service": "identity"})


class TestBeginGlobalTxnRequest(ServiceUnitCase):
    """开启请求：分支清单与超时。"""

    async def test_branches_default_to_empty_stable_list(self) -> None:
        """不传分支清单时是空插入序列表（必填性由协调器校验，不在契约层重复）。"""
        request = BeginGlobalTxnRequest()

        assert isinstance(request.branches, ConcurrentStableList)
        assert list(request.branches) == []
        assert request.timeout_seconds is None

    async def test_branches_preserve_order(self) -> None:
        """分支清单按声明顺序保序，元素转换为声明契约。"""
        request = BeginGlobalTxnRequest.model_validate(
            {
                "branches": [
                    {"branch_id": "b2", "service": "identity", "db_key": "tenant:1001"},
                    {"branch_id": "b1", "service": "file", "db_key": "platform"},
                ]
            }
        )

        assert [item.branch_id for item in request.branches] == ["b2", "b1"]
        assert all(isinstance(item, BranchSpecRequest) for item in request.branches)

    async def test_timeout_must_be_positive(self) -> None:
        """超时必须为正数（0 与负数拒）；正数原样保留。"""
        assert BeginGlobalTxnRequest(timeout_seconds=1.5).timeout_seconds == 1.5

        with pytest.raises(ValidationError):
            BeginGlobalTxnRequest(timeout_seconds=0)
        with pytest.raises(ValidationError):
            BeginGlobalTxnRequest(timeout_seconds=-1)

    async def test_caller_service_not_declared(self) -> None:
        """发起方由服务身份带来：请求体多写 `caller_service` 即拒收（extra=forbid）。"""
        with pytest.raises(ValidationError):
            BeginGlobalTxnRequest.model_validate({"branches": [], "caller_service": "identity"})

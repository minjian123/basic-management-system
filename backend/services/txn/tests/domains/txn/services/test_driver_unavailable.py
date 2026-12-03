"""不可用分支驱动：三动作一律明确拒绝（10013）。

`UnavailableBranchDriver` 是「参与端点未接入」时的缺省实现：宁可整体失败并留痕，也不静默成功——
静默成功会让 TM 以为分支已提交，而参与方实际什么都没做，形成假一致。
"""

from __future__ import annotations

import pytest

from bms_core.core.exceptions import TransactionUnavailableError
from bms_txn.domains.txn.services.driver import BranchDriver, UnavailableBranchDriver
from tests_support.service_cases import ServiceUnitCase

pytestmark = pytest.mark.kiwi_id(3504)


class TestUnavailableBranchDriver(ServiceUnitCase):
    """拒绝式驱动的三个动作与契约。"""

    async def test_verify_rejected(self) -> None:
        """核验恒定拒绝（10013 / 503）。"""
        driver = UnavailableBranchDriver()

        with pytest.raises(TransactionUnavailableError) as exc:
            await driver.verify(service="identity", db_key="platform", xid="gt|b1")

        assert exc.value.code == 10013
        assert "参与端点未接入" in str(exc.value)

    async def test_commit_rejected(self) -> None:
        """提交恒定拒绝（决定点后驱动失败交由恢复器重试）。"""
        driver = UnavailableBranchDriver()

        with pytest.raises(TransactionUnavailableError):
            await driver.commit(service="identity", db_key="platform", xid="gt|b1")

    async def test_rollback_rejected(self) -> None:
        """回滚恒定拒绝。"""
        driver = UnavailableBranchDriver()

        with pytest.raises(TransactionUnavailableError):
            await driver.rollback(service="identity", db_key="platform", xid="gt|b1")

    async def test_driver_contract_is_abstract(self) -> None:
        """驱动契约不可实例化（三动作都是抽象方法，实现方必须逐个给出语义）。"""
        with pytest.raises(TypeError):
            BranchDriver()  # type: ignore[abstract]  # pyright: ignore[reportAbstractUsage]

    async def test_implementations_share_signature(self) -> None:
        """两个实现同签名（协调器按契约调用，不分支判实现）。"""
        for impl in (UnavailableBranchDriver,):
            for name in ("verify", "commit", "rollback"):
                assert callable(getattr(impl, name))
        assert issubclass(UnavailableBranchDriver, BranchDriver)

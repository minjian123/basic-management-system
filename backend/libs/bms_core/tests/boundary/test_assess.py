"""表级越界判定（Kiwi 2723）：放行面与越界面。

为什么钉住：它是静态校验与运行时守卫**同一份**判定源，放行面写宽了就是越权漏洞，写窄了就是误拦。
放行面只有五种：未登记表（无归属可判）、基础设施表（每服务自有）、本服务表、本业务域表、只读例外命中；
其余一律越界。域维度优先于服务维（合并部署下同进程同库仍要拦），且**写侧无例外**——例外只对 `read` 生效。
"""

from __future__ import annotations

import pytest

from bms_core.boundary.assess import OwnershipViolation, assess_statement, assess_table
from bms_core.boundary.exceptions import OwnershipException
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2723)


def _exception(*, service: str = "txn", target_prefix: str = "sys_", domain: str = "") -> OwnershipException:
    """构造一条只读例外登记。

    Args:
        service: 消费方服务。
        target_prefix: 目标表名或前缀。
        domain: 消费方业务域。

    Returns:
        OwnershipException: 例外登记。
    """
    return OwnershipException(
        service=service,
        target_prefix=target_prefix,
        access="read",
        exit="readonly_projection",
        consumer="报表导出",
        reason="只读取数",
        alternative="后续改走契约 DTO",
        expiry="报表服务上线后移除",
        registered_at="2026-01-01",
        domain=domain,
    )


class TestServiceDimension(UnitCase):
    """服务维判定（不传 `domain`）。"""

    async def test_unregistered_table_is_allowed(self) -> None:
        """未登记表放行（无归属可判，声明场景由静态校验拦截）。"""
        assert assess_table("bms_unknown_table", service="platform", operation="read") is None

    async def test_infrastructure_table_is_allowed(self) -> None:
        """基础设施表每服务自有（发件箱等），不参与跨服务判定。"""
        assert assess_table("sys_outbox", service="txn", operation="write") is None

    async def test_own_service_table_is_allowed(self) -> None:
        """本服务表放行。"""
        assert assess_table("sys_user", service="platform", operation="write") is None

    async def test_other_service_table_is_violation(self) -> None:
        """他服务表越界，违规项带齐表名 / 前缀 / 归属 / 操作 / 归属域。"""
        violation = assess_table("sys_user", service="txn", operation="write")

        assert isinstance(violation, OwnershipViolation)
        assert violation.table == "sys_user"
        assert violation.prefix == "sys_"
        assert violation.owner == "platform"
        assert violation.operation == "write"
        assert violation.owner_domain == "user"
        assert violation.domain == ""

    async def test_read_exception_allows_only_reads(self) -> None:
        """只读例外命中读操作放行，写操作仍越界（写侧硬禁无例外）。"""
        exceptions = [_exception()]

        assert assess_table("sys_user", service="txn", operation="read", exceptions=exceptions) is None
        violation = assess_table("sys_user", service="txn", operation="write", exceptions=exceptions)
        assert isinstance(violation, OwnershipViolation)

    async def test_exception_matches_table_prefix(self) -> None:
        """例外目标可按表前缀匹配（`sys_` 覆盖一族表）。"""
        assert (
            assess_table("sys_role", service="txn", operation="read", exceptions=[_exception(target_prefix="sys_role")])
            is None
        )
        assert (
            assess_table("sys_menu", service="txn", operation="read", exceptions=[_exception(target_prefix="sys_role")])
            is not None
        )


class TestDomainDimension(UnitCase):
    """域维判定（传 `domain`）。"""

    async def test_same_domain_is_allowed(self) -> None:
        """同域放行（合并部署下域边界仍成立）。"""
        assert assess_table("sys_user", service="platform", operation="read", domain="user") is None

    async def test_cross_domain_is_violation(self) -> None:
        """跨域越界：违规项带访问方域与归属域。"""
        violation = assess_table("sys_user", service="platform", operation="read", domain="role")

        assert isinstance(violation, OwnershipViolation)
        assert violation.domain == "role"
        assert violation.owner_domain == "user"
        assert violation.owner == "platform"

    async def test_domainless_and_unregistered_are_allowed(self) -> None:
        """不归域表（空串）与未登记表在域维同样放行。"""
        assert assess_table("sys_outbox", service="platform", operation="read", domain="role") is None
        assert assess_table("bms_unknown_table", service="platform", operation="read", domain="role") is None

    async def test_domain_exception_allows_cross_domain_read(self) -> None:
        """例外可按业务域匹配（域维度登记）。"""
        exceptions = [_exception(service="other", domain="role")]

        assert (
            assess_table("sys_user", service="platform", operation="read", domain="role", exceptions=exceptions) is None
        )


class TestStatement(UnitCase):
    """语句级判定：逐表判定后汇总。"""

    async def test_reports_only_offending_tables(self) -> None:
        """只汇总越界表（本服务表不产生条目）。"""
        violations = assess_statement("select * from txn_global join sys_user on 1=1", service="platform")

        assert [item.table for item in violations] == ["txn_global"]
        assert violations[0].operation == "read"

    async def test_clean_statement_has_no_violation(self) -> None:
        """全为自有表时无越界。"""
        assert len(assess_statement("select * from sys_user", service="platform")) == 0

    async def test_domain_mode_passes_through(self) -> None:
        """域维判定同样逐表生效。"""
        violations = assess_statement("select * from sys_role", service="platform", domain="user")

        assert [item.table for item in violations] == ["sys_role"]

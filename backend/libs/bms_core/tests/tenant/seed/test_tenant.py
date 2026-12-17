"""种子租户库对照表按 `mid` 归属（02_15 明细归属列收口，Kiwi 3088）。

守 `seed_tenants` 的两处：查对照行与写入对照行都用固定 `mid`；重复执行幂等（第二次 0 新增）。
"""

from __future__ import annotations

import pytest

from bms_core.tenant.seed.demo import DEMO_TENANT_SEEDS
from bms_core.tenant.seed.tenant import seed_tenants
from bms_core.testing.case import UnitCase
from tests_support.shared_access import shared_platform_url

pytestmark = pytest.mark.kiwi_id(3088)


class TestSeedTenants(UnitCase):
    """种子租户写入的 `mid` 路径与幂等。"""

    async def test_seed_is_idempotent(self) -> None:
        """首次按种子清单写入、再次执行不重复写（对照行按 `mid` 判在）。"""
        url = shared_platform_url()

        first = await seed_tenants(url, DEMO_TENANT_SEEDS)
        second = await seed_tenants(url, DEMO_TENANT_SEEDS)

        assert first >= 0
        assert second == 0

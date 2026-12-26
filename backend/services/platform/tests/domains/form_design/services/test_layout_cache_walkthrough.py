"""表单定制失效侧回归（Kiwi 3660；01_02）。"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportArgumentType=false

from __future__ import annotations

from typing import Any, cast

import pytest

from bms_core.cache.memory import MemoryCacheRegion
from bms_platform.domains.form_design.services.layout import CACHE_DOMAIN, FormDesignService
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3660)


class TestFormCacheWalkthrough(PlatformTenantDbCase):
    """表单失效：先删布局 / 字段键并递增版本键（本轮不补读缓存）。"""

    async def test_invalidate_deletes_keys_and_bumps_version(self) -> None:
        """失效删除 layout / fields 键并使版本键递增。"""
        cache = MemoryCacheRegion(domain=CACHE_DOMAIN)
        service = FormDesignService(
            session=self.session,
            uow=self.uow,
            layouts=cast("Any", None),
            attrs=cast("Any", None),
            ext_fields=cast("Any", None),
            ext_i18n=cast("Any", None),
            metadata=cast("Any", None),
            permissions=None,
            roles=None,
            option_sets=cast("Any", None),
            cache=cache,
            outbox=cast("Any", None),
            tenant="ns_tenant",
        )
        code = self.slug("form")
        layout_key = cache.build_key(f"layout:{code}", tenant="ns_tenant")
        fields_key = cache.build_key(f"fields:{code}", tenant="ns_tenant")
        version_key = cache.build_key("version", tenant="ns_tenant")
        await cache.aset(layout_key, {"main": {}}, 60)
        await cache.aset(fields_key, {"name": {}}, 60)

        await service.invalidate_form(code)

        assert await cache.aget(layout_key) is None
        assert await cache.aget(fields_key) is None
        assert await cache.aget(version_key) == 1

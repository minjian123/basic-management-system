"""db 库键与库名派生（Kiwi 2611）：键形态、归属校验、库名派生与库数量统计。

为什么这层要逐条钉住：库键是「数据所有权」的唯一语法载体——键形态放宽一点，跨服务读写就
变成合法调用（10008 拦不住）；库名派生放宽一点，库名就回到业务代码自拼的老路。故这里把
「三种键形态 + 归属校验 + 前缀派生 + 形态校验」的每条分支都跑出来，断言的是**拒绝**而非通过。
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import ConfigError, DataOwnershipError
from bms_core.db import keys as keys_module
from bms_core.db.inventory import DbCount, db_count_rows, db_counts_by_kind, db_counts_from_keys
from bms_core.db.keys import (
    ARCHIVE_DATABASE,
    ARCHIVE_DB_KEY,
    DEFAULT_DATABASE_NAME_PREFIX,
    PLATFORM_DB_KEY,
    DbKey,
    archive_database_name,
    build_platform_db_key,
    build_tenant_db_key,
    database_name,
    parse_db_key,
    platform_database_name,
    resolve_db_key,
    tenant_database_name,
)
from bms_core.db.routing import READ_BINDING, SAFE_METHODS, WRITE_BINDING, is_read_method
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2611)

CURRENT_UNIT = "platform"
"""已登记的服务标识（服务目录必有），用于构造全限定键。"""

OTHER_UNIT = "identity"
"""另一个已登记服务标识（越界判定用）。"""


class TestKeyShapes(UnitCase):
    """键构造与解析：三形态、歧义消解、非法形态拒绝。"""

    async def test_build_platform_and_tenant_keys(self) -> None:
        """相对键与全限定键的构造口径；库名基为空即拒。"""
        assert build_platform_db_key() == PLATFORM_DB_KEY
        assert build_platform_db_key(OTHER_UNIT) == f"platform_{OTHER_UNIT}"
        assert build_tenant_db_key("demo") == "tenant_demo"
        assert build_tenant_db_key("demo", service=OTHER_UNIT) == f"tenant_{OTHER_UNIT}_demo"
        with pytest.raises(ConfigError, match="库名基不得为空"):
            build_tenant_db_key("")

    async def test_parse_platform_and_archive(self) -> None:
        """平台相对键 / 全限定键 / 归档键；缺服务段的平台键即拒。"""
        assert parse_db_key(PLATFORM_DB_KEY).kind == "platform"
        assert parse_db_key(ARCHIVE_DB_KEY).kind == "archive"
        assert parse_db_key(ARCHIVE_DB_KEY).tenant_code is None
        qualified = parse_db_key(f"platform_{OTHER_UNIT}")
        assert qualified.kind == "platform"
        assert qualified.service == OTHER_UNIT
        assert qualified.is_qualified is True
        assert parse_db_key(PLATFORM_DB_KEY).is_qualified is False
        with pytest.raises(ConfigError, match="平台库全限定键缺少服务标识"):
            parse_db_key("platform_")

    async def test_parse_tenant_relative_and_qualified(self) -> None:
        """`tenant_` 之后首段命中已知服务才是全限定键，否则整体是租户编码。"""
        relative = parse_db_key("tenant_demo")
        assert relative.kind == "tenant"
        assert relative.service is None
        assert relative.tenant_code == "demo"
        qualified = parse_db_key(f"tenant_{OTHER_UNIT}_demo")
        assert qualified.service == OTHER_UNIT
        assert qualified.tenant_code == "demo"
        unknown_head = parse_db_key("tenant_unknown-x_demo")
        assert unknown_head.service is None
        assert unknown_head.tenant_code == "unknown-x_demo"
        missing_code = parse_db_key("tenant_no-tail")
        assert missing_code.tenant_code == "no-tail"
        with pytest.raises(ConfigError, match="租户库键缺少编码"):
            parse_db_key("tenant_")

    async def test_parse_rejects_illegal_and_blank(self) -> None:
        """空键与非法形态一律拒（错误信息列出允许形态）。"""
        with pytest.raises(ConfigError, match="数据源键不得为空"):
            parse_db_key("   ")
        with pytest.raises(ConfigError, match="非法的数据源键"):
            parse_db_key("shard_01")

    async def test_known_service_cache_can_be_cleared(self) -> None:
        """清空已知服务缓存后仍能重新识别全限定键（产品清单装载后调用同一入口）。"""
        keys_module.clear_known_service_keys()
        assert parse_db_key(f"tenant_{OTHER_UNIT}_demo").service == OTHER_UNIT


class TestDatabaseNames(UnitCase):
    """库名派生：前缀参数化、服务段去重、形态校验。"""

    async def test_platform_database_name(self) -> None:
        """平台服务库名 `{prefix}_{service}`；前缀与服务同名时去重。"""
        assert platform_database_name(OTHER_UNIT) == f"{DEFAULT_DATABASE_NAME_PREFIX}_{OTHER_UNIT}"
        assert platform_database_name(OTHER_UNIT, prefix=OTHER_UNIT) == OTHER_UNIT
        assert platform_database_name(OTHER_UNIT, prefix="demo") == f"demo_{OTHER_UNIT}"

    async def test_tenant_database_name(self) -> None:
        """服务租户库名 `{prefix}_{service}_{db_basis}`；库名基为空即拒。"""
        assert tenant_database_name(OTHER_UNIT, "demo") == f"{DEFAULT_DATABASE_NAME_PREFIX}_{OTHER_UNIT}_demo"
        assert tenant_database_name(OTHER_UNIT, "demo", prefix=OTHER_UNIT) == f"{OTHER_UNIT}_demo"
        with pytest.raises(ConfigError, match="库名基不得为空"):
            tenant_database_name(OTHER_UNIT, "")

    async def test_archive_database_name(self) -> None:
        """归档库名 `{prefix}_archive`（缺省前缀与自定义前缀）。"""
        assert archive_database_name() == ARCHIVE_DATABASE
        assert archive_database_name(prefix="demo") == "demo_archive"

    async def test_database_name_by_key(self) -> None:
        """按库键派生库名：归档 / 平台 / 租户三态；相对键缺部署单元即拒。"""
        assert database_name(DbKey(raw=ARCHIVE_DB_KEY, kind="archive")) == ARCHIVE_DATABASE
        platform = database_name(DbKey(raw=PLATFORM_DB_KEY, kind="platform"), unit=CURRENT_UNIT)
        assert platform == f"{DEFAULT_DATABASE_NAME_PREFIX}_{CURRENT_UNIT}"
        tenant = database_name(
            DbKey(raw="tenant_demo", kind="tenant", tenant_code="demo"), unit=CURRENT_UNIT, prefix="demo"
        )
        assert tenant == f"demo_{CURRENT_UNIT}_demo"
        qualified = database_name(DbKey(raw=f"platform_{OTHER_UNIT}", kind="platform", service=OTHER_UNIT))
        assert qualified == f"{DEFAULT_DATABASE_NAME_PREFIX}_{OTHER_UNIT}"
        alias = database_name(DbKey(raw=PLATFORM_DB_KEY, kind="platform"), service=CURRENT_UNIT)
        assert alias == f"{DEFAULT_DATABASE_NAME_PREFIX}_{CURRENT_UNIT}"
        with pytest.raises(ConfigError, match="为相对键，派生库名需要部署单元标识"):
            database_name(DbKey(raw=PLATFORM_DB_KEY, kind="platform"))

    async def test_database_name_rejects_illegal_form(self) -> None:
        """服务标识为空或库名形态非法即拒（防拼接注入）。"""
        with pytest.raises(ConfigError, match="服务标识不得为空"):
            platform_database_name("")
        with pytest.raises(ConfigError, match="库名形态非法"):
            platform_database_name("bad-name")
        with pytest.raises(ConfigError, match="库名形态非法"):
            tenant_database_name("platform", "bad name")


class TestResolveOwnership(UnitCase):
    """归属校验：相对键恒属当前单元，全限定键越界即拒（运维豁免只放宽归属）。"""

    async def test_relative_key_needs_no_owner(self) -> None:
        """相对键不带服务段，不做归属判定。"""
        assert resolve_db_key("tenant_demo", unit=CURRENT_UNIT).service is None
        assert resolve_db_key(ARCHIVE_DB_KEY).kind == "archive"

    async def test_qualified_key_for_current_unit_passes(self) -> None:
        """全限定键的服务段等于当前单元即通过；`service` 别名等价于 `unit`。"""
        assert resolve_db_key(f"platform_{CURRENT_UNIT}", unit=CURRENT_UNIT).service == CURRENT_UNIT
        assert resolve_db_key(f"platform_{CURRENT_UNIT}", service=CURRENT_UNIT).service == CURRENT_UNIT

    async def test_cross_unit_key_is_rejected(self) -> None:
        """越界访问他单元库抛数据所有权错误（10008）。"""
        with pytest.raises(DataOwnershipError, match="禁止访问他单元数据库"):
            resolve_db_key(f"platform_{OTHER_UNIT}", unit=CURRENT_UNIT)

    async def test_cross_unit_allowed_for_ops(self) -> None:
        """运维通道显式豁免后可解析他单元键（仅放宽归属，不放宽形态）。"""
        resolved = resolve_db_key(f"platform_{OTHER_UNIT}", unit=CURRENT_UNIT, allow_cross_service=True)
        assert resolved.service == OTHER_UNIT

    async def test_unknown_unit_is_rejected(self) -> None:
        """全限定键的服务段未登记即拒（形态错误，不是归属错误）。"""
        with pytest.raises(ConfigError, match="的单元标识未登记"):
            resolve_db_key("platform_no-such-unit", unit=CURRENT_UNIT, allow_cross_service=True)


class TestReadMethodRouting(UnitCase):
    """只读方法判定与绑定键常量。"""

    async def test_read_method_detection(self) -> None:
        """GET / HEAD / OPTIONS（大小写不敏感）为只读；其余与 None 为写。"""
        assert WRITE_BINDING == "default"
        assert READ_BINDING == "replica"
        assert {"GET", "HEAD", "OPTIONS"} == SAFE_METHODS
        for method in ("GET", "get", "Head", "options"):
            assert is_read_method(method) is True
        for method in ("POST", "PUT", "DELETE", "PATCH", None, ""):
            assert is_read_method(method) is False


class TestInventory(UnitCase):
    """库数量统计：预期口径（服务 × 租户）与活跃口径（按库键类别）。"""

    async def test_db_count_derivations(self) -> None:
        """平台 = 服务数；租户 = 服务数 × 租户数；归档恒 1；总数与文案含分类明细。"""
        count = DbCount(services=2, tenants=3)
        assert count.platform == 2
        assert count.tenant == 6
        assert count.archive == 1
        assert count.total == 9
        assert count.describe() == "共 9 个库（平台服务库 2、服务租户库 6、归档库 1）"

    async def test_db_count_rows_counts_enabled_units(self) -> None:
        """按服务集合与租户集合的长度计算预期库数。"""
        count = db_count_rows(ConcurrentStableList(["platform", OTHER_UNIT]), ConcurrentStableList(["demo", "acme"]))
        assert (count.services, count.tenants) == (2, 2)

    async def test_counts_by_kind_ignores_illegal_keys(self) -> None:
        """按库键类别统计；历史非法键忽略（记账路径不因旧形态失败）。"""
        counts = db_counts_by_kind(ConcurrentStableList([PLATFORM_DB_KEY, "tenant_demo", "tenant_acme", "shard_x"]))
        assert counts == {"platform": 1, "tenant": 2}

    async def test_counts_from_keys_maps_kinds(self) -> None:
        """活跃口径折算：平台数 / 租户数分别取自对应类别，归档不计入。"""
        count = db_counts_from_keys(ConcurrentStableList([PLATFORM_DB_KEY, "tenant_demo", ARCHIVE_DB_KEY]))
        assert (count.platform, count.tenant, count.total) == (1, 1, 3)

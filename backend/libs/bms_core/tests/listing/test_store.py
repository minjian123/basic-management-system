"""查询方案落库存储（Kiwi 2737）：真实库上的 CRUD、可见性与三级默认解析。

为什么钉住：这是「谁看得到哪份方案」的唯一实现。四条口径错一条就出事故：① 个人方案只能本人可见
（`scope=user` 且 `owner_id` 不符即不可见），租户 / 平台方案全租户可见；② 软删除行既不返回也不再参与
唯一键与默认解析；③ 默认解析按 个人 > 租户 > 平台 取首个（同级按更新时间倒序）；④ 更新不存在的方案
必须报 `NotFoundError` 而不是静默插入。

数据按命名空间自造（`self.ns` 前缀），只用自己造的行做断言，不清他人数据、不假设库为空。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.config import Settings
from bms_core.core.context import reset_current_user_id, set_current_user_id
from bms_core.core.exceptions import NotFoundError
from bms_core.db.engine import EngineFactory
from bms_core.db.registry import EngineRegistry
from bms_core.db.session import session_scope
from bms_core.listing.base import BaseQuerySchemeStore, QueryScheme, QuerySchemeScope, QuerySchemeTarget
from bms_core.listing.models import SysQueryScheme
from bms_core.listing.store import SqlQuerySchemeStore
from bms_core.testing.case import DbCase, UnitCase

pytestmark = pytest.mark.kiwi_id(2737)


def _settings() -> Settings:
    """构造指向测试租户库的配置（真引擎、真会话）。

    地址取自测试基座的库地址提供者（与 `DbCase` 同源），保证并行档（PostgreSQL）与收尾串行档
    （SQLite）都指向本次运行的真实租户库，不在用例里硬编码连接串。

    Returns:
        Settings: 应用配置。
    """
    from bms_core.testing.case import _providers  # pyright: ignore[reportPrivateUsage]

    url = _providers().db_url("tenant")
    return Settings.model_validate(
        {
            "database": {
                "platform": {"url": url, "url_template": ""},
                "tenants": {"url": url, "url_template": ""},
                "archive": {"url": url},
            }
        }
    )


class _StoreCase(DbCase):
    """公共前置：真引擎注册表 + 存储实例 + 当前用户上下文。"""

    db_kind = "tenant"

    async def setup_layer(self) -> None:
        """建注册表与存储（引擎随用例释放）。"""
        await super().setup_layer()
        self.registry = EngineRegistry(EngineFactory(_settings()))
        self.store = SqlQuerySchemeStore(engines=self.registry)
        self.token = set_current_user_id(9001)

    async def cleanup_layer(self) -> None:
        """释放引擎与上下文。"""
        reset_current_user_id(self.token)
        await self.registry.aclose()
        await super().cleanup_layer()

    def named(self, suffix: str) -> str:
        """按命名空间生成方案名。

        Args:
            suffix: 名称后缀。

        Returns:
            str: 带命名空间前缀的名称。
        """
        return f"{self.ns.prefix}-{suffix}"


class TestCrud(_StoreCase):
    """增删改查与可见性。"""

    async def test_create_get_and_delete(self) -> None:
        """新建返回带主键的契约；读回一致；软删除后不可见且再删返回 False。"""
        created = await self.store.save(
            QueryScheme(
                name=self.named("create"),
                target=QuerySchemeTarget.BUSINESS,
                field_key="bms.user",
                conditions=ConcurrentStableDict({"dept_id": 1}),
            )
        )

        assert created.id is not None
        assert created.conditions == {"dept_id": 1}

        fetched = await self.store.get(created.id)
        assert fetched is not None
        assert fetched.name == self.named("create")

        assert await self.store.delete(created.id) is True
        assert await self.store.get(created.id) is None
        assert await self.store.delete(created.id) is False

    async def test_update_existing_and_missing(self) -> None:
        """更新既有方案生效；更新不存在的主键报 `NotFoundError`。"""
        created = await self.store.save(
            QueryScheme(name=self.named("update"), target=QuerySchemeTarget.BUSINESS, field_key="bms.user")
        )
        assert created.id is not None

        updated = await self.store.save(
            QueryScheme(
                id=created.id,
                name=self.named("renamed"),
                target=QuerySchemeTarget.BUSINESS,
                field_key="bms.user",
                is_default=True,
            )
        )

        assert updated.name == self.named("renamed")
        assert updated.is_default is True

        with pytest.raises(NotFoundError, match="查询方案不存在"):
            await self.store.save(
                QueryScheme(id=created.id + 100000, name=self.named("ghost"), target=QuerySchemeTarget.BUSINESS)
            )

    async def test_list_only_shows_own_personal_schemes(self) -> None:
        """个人方案只本人可见，租户方案全员可见。"""
        await self.store.save(
            QueryScheme(
                name=self.named("mine"),
                target=QuerySchemeTarget.BUSINESS,
                field_key="bms.user",
                owner_id=9001,
            )
        )
        await self.store.save(
            QueryScheme(
                name=self.named("others"),
                target=QuerySchemeTarget.BUSINESS,
                field_key="bms.user",
                owner_id=9002,
            )
        )
        await self.store.save(
            QueryScheme(
                name=self.named("tenant"),
                scope=QuerySchemeScope.TENANT,
                target=QuerySchemeTarget.BUSINESS,
                field_key="bms.user",
            )
        )

        listed = [item.name for item in await self.store.list(QuerySchemeTarget.BUSINESS, field_key="bms.user")]

        assert self.named("mine") in listed
        assert self.named("tenant") in listed
        assert self.named("others") not in listed

    async def test_list_filters_by_target_and_field(self) -> None:
        """目标 / 表单维度参与过滤（字典条目方案不混进列表筛选）。"""
        await self.store.save(
            QueryScheme(
                name=self.named("items"),
                target=QuerySchemeTarget.ITEMS,
                data_source_key="bms.user",
            )
        )

        listed = [item.name for item in await self.store.list(QuerySchemeTarget.BUSINESS, field_key="bms.user")]

        assert self.named("items") not in listed

    async def test_list_without_form_dimension(self) -> None:
        """不指定表单维度时按目标全量列（字典高级查询场景）。"""
        await self.store.save(
            QueryScheme(
                name=self.named("no-form"),
                target=QuerySchemeTarget.BUSINESS,
                field_key="bms.other",
            )
        )

        listed = [item.name for item in await self.store.list(QuerySchemeTarget.BUSINESS)]

        assert self.named("no-form") in listed

    async def test_unknown_scope_falls_back_to_user(self) -> None:
        """库里出现未知作用域时按个人方案兜底（脏数据不让整页崩）。"""
        async with session_scope(self.registry) as session:
            session.add(
                SysQueryScheme(
                    name=self.named("dirty"),
                    scope="ghost",
                    target=QuerySchemeTarget.BUSINESS.value,
                    field_key="bms.ghost",
                )
            )
            await session.commit()

        listed = [
            item
            for item in await self.store.list(QuerySchemeTarget.BUSINESS, field_key="bms.ghost")
            if item.name == self.named("dirty")
        ]

        assert len(listed) == 1
        assert listed[0].scope is QuerySchemeScope.USER


class TestResolveDefault(_StoreCase):
    """默认方案三级优先级。"""

    async def test_personal_wins_over_tenant_and_platform(self) -> None:
        """个人 > 租户 > 平台（同级取更新时间倒序首个）。"""
        await self.store.save(
            QueryScheme(
                name=self.named("platform"),
                scope=QuerySchemeScope.PLATFORM,
                target=QuerySchemeTarget.BUSINESS,
                field_key="bms.order",
                is_default=True,
            )
        )
        await self.store.save(
            QueryScheme(
                name=self.named("tenant"),
                scope=QuerySchemeScope.TENANT,
                target=QuerySchemeTarget.BUSINESS,
                field_key="bms.order",
                is_default=True,
            )
        )
        await self.store.save(
            QueryScheme(
                name=self.named("mine"),
                target=QuerySchemeTarget.BUSINESS,
                field_key="bms.order",
                owner_id=9001,
                is_default=True,
            )
        )

        resolved = await self.store.resolve_default(QuerySchemeTarget.BUSINESS, field_key="bms.order")

        assert resolved is not None
        assert resolved.name == self.named("mine")

    async def test_resolve_without_form_dimension(self) -> None:
        """不指定表单维度时按目标解析默认（字典高级查询场景）。"""
        await self.store.save(
            QueryScheme(
                name=self.named("any"),
                scope=QuerySchemeScope.TENANT,
                target=QuerySchemeTarget.BUSINESS,
                field_key="bms.any",
                is_default=True,
            )
        )

        assert await self.store.resolve_default(QuerySchemeTarget.BUSINESS) is not None

    async def test_no_default_returns_none(self) -> None:
        """无默认方案时返回 None（前端回落缺省筛选）。"""
        assert await self.store.resolve_default(QuerySchemeTarget.BUSINESS, field_key="bms.none") is None

    async def test_deleted_default_is_ignored(self) -> None:
        """已软删的默认方案不再参与解析。"""
        created = await self.store.save(
            QueryScheme(
                name=self.named("gone"),
                scope=QuerySchemeScope.TENANT,
                target=QuerySchemeTarget.ITEMS,
                data_source_key="bms.menu",
                field_key="bms.menu",
                is_default=True,
            )
        )
        assert created.id is not None
        assert await self.store.delete(created.id) is True

        assert await self.store.resolve_default(QuerySchemeTarget.ITEMS, field_key="bms.menu") is None


class TestStoreIdentity(UnitCase):
    """存储实现身份：插件名与端口归属。"""

    async def test_is_store_port(self) -> None:
        """实现承接存储端口（装配按 `[query_scheme_store].provider` 解析到它）。"""
        assert issubclass(SqlQuerySchemeStore, BaseQuerySchemeStore)
        assert SqlQuerySchemeStore.plugin_key == "query_scheme_store"

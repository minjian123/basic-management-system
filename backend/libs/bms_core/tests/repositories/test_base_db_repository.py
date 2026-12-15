"""数据库仓储实现（Kiwi 2753）：CRUD、原子插入/更新/软删、键集分页与租户写入口径。

为什么钉住：这是所有服务仓储的唯一实现骨架，错一条就出数据事故：
① 读写都在作用域内（软删行默认不可见，物理删除出口才能穿透）；
② 原子原语（`insert_if_absent` / `update_where` / `soft_delete_where`）把「查了再写」压成单条语句，
   并发启动不产生重复行、整批替换不撞乐观锁；
③ 写入白名单禁掉系统列（`id` / 版本 / 审计四件套），租户列只许「创建时注入、禁改」；
④ 作用域条件按列类型归一，归不了的一律**永假**并上报（绝不放大可见范围）；
⑤ 乐观锁冲突转 409 业务错。
"""
# pyright: reportArgumentType=false, reportAssignmentType=false, reportAttributeAccessIssue=false, reportCallIssue=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

import hashlib
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.context import current_tenant_context_var, set_current_user_id
from bms_core.core.exceptions import ConfigError
from bms_core.db.tenant import TenantContext
from bms_core.models.platform.capability_grant import SysCapabilityGrant
from bms_core.models.platform.catalog import SysModuleI18n
from bms_core.models.platform.job import SysJobMonitor
from bms_core.repositories import base_db_repository as db_repo_module
from bms_core.repositories.base_db_repository import BaseDbRepository
from bms_core.schemas.pagination import BaseCursorQuery, BasePageQuery
from bms_core.schemas.sorting import SortSpec
from bms_core.scope.base import ScopeCondition
from bms_core.testing.case import DbCase, UnitCase

pytestmark = pytest.mark.kiwi_id(2753)


class _I18nRepo(BaseDbRepository[SysModuleI18n]):
    """以模块名附表为操作对象的仓储（用例用最小真实模型）。"""

    model = SysModuleI18n


class _TenantRepo(BaseDbRepository[SysJobMonitor]):
    """带租户列的目标（用于验证租户写入口径，不落库）。"""

    model = SysJobMonitor
    tenant_scoped = True


class _BrokenTenantRepo(BaseDbRepository[SysModuleI18n]):
    """声明租户隔离但模型无 `tenant_id` 列（配置错）。"""

    model = SysModuleI18n
    tenant_scoped = True


class _CapabilityRepo(BaseDbRepository[SysCapabilityGrant]):
    """以能力授权表为操作对象（非空复合唯一、不软删）。"""

    model = SysCapabilityGrant
    soft_delete_enabled = False


class _RepoCase(DbCase):
    """公共前置：命名空间化的主表 ID 与自建行清理。"""

    db_kind = "platform"

    async def setup_layer(self) -> None:
        """派生命名空间化的模块 ID 并固定操作人。"""
        await super().setup_layer()
        digest = hashlib.sha1(self.ns.prefix.encode("utf-8")).hexdigest()
        self.owner_id = int(digest[:12], 16) % 10**15 + 10**15
        self.repo = _I18nRepo(self.db)
        set_current_user_id(7)

    async def cleanup_layer(self) -> None:
        """软删本用例写入的行（不动他人数据）。"""
        statement = select(SysModuleI18n).where(SysModuleI18n.mid == self.owner_id, SysModuleI18n.deleted_at.is_(None))
        for row in (await self.db.execute(statement)).scalars().all():
            row.soft_delete()
        await self.db.flush()
        await super().cleanup_layer()

    async def seed(self, name: str, locale: str = "zh-CN") -> SysModuleI18n:
        """写入一行附表。

        Args:
            name: 文案。
            locale: 语言标识。

        Returns:
            SysModuleI18n: 行。
        """
        row = SysModuleI18n(mid=self.owner_id, locale=locale, name=name)
        self.db.add(row)
        await self.db.flush()
        return row


class TestQueries(_RepoCase):
    """读路径：作用域过滤与分页。"""

    async def test_list_and_count(self) -> None:
        """列表按 ID 升序；计数与列表一致。"""
        first = await self.seed("甲")
        second = await self.seed("乙", locale="en-US")

        listed = await self.repo.list()

        assert [row.id for row in listed] == [first.id, second.id]
        assert await self.repo.count() == 2

    async def test_get_and_exists(self) -> None:
        """按 ID 取行；存在判定与 get 一致。"""
        row = await self.seed("甲")

        assert (await self.repo.get(row.id)) is not None
        assert await self.repo.exists(row.id) is True
        assert await self.repo.get(row.id + 999999) is None
        assert await self.repo.exists(row.id + 999999) is False

    async def test_soft_deleted_rows_are_invisible(self) -> None:
        """软删行默认不可见；物理删除出口可穿透。"""
        row = await self.seed("甲")
        await self.repo.soft_delete(row.id)

        assert await self.repo.get(row.id) is None
        assert await self.repo.count() == 0

    async def test_list_page_and_cursor(self) -> None:
        """页码分页切片；键集分页按游标续查。"""
        rows = [await self.seed(f"n{index}") for index in range(3)]

        page = await self.repo.list_page(BasePageQuery(page=2, size=2))
        assert [row.id for row in page] == [rows[2].id]

        query = BaseCursorQuery(limit=1, order_by="id", order=ConcurrentStableList(["asc"]))
        head = await self.repo.list_cursor(query)
        token = self.repo.build_cursor(query, head)
        assert token is not None
        later = await self.repo.list_cursor(
            BaseCursorQuery(limit=5, order_by="id", order=ConcurrentStableList(["asc"]), cursor=token)
        )
        assert all(row.id > head[-1].id for row in later)

    async def test_sort_whitelist_and_unknown_field(self) -> None:
        """排序字段经白名单解析：合法列生效、非映射列被忽略。"""
        await self.seed("甲")

        assert self.repo._sort_column("name") is not None  # pyright: ignore[reportPrivateUsage]
        assert self.repo._sort_column("ghost") is None  # pyright: ignore[reportPrivateUsage]

        listed = await self.repo.list(sort=ConcurrentStableList([SortSpec(field="ghost")]))
        assert len(listed) == 1


class TestWrites(_RepoCase):
    """写路径：创建、更新、删除。"""

    async def test_create_assigns_id_and_audit(self) -> None:
        """创建即落库（雪花 ID 与审计列由事件补齐）。"""
        created = await self.repo.create(mid=self.owner_id, locale="zh-CN", name="甲")

        assert created.id is not None
        assert created.created_at is not None
        assert created.created_by == 7

    async def test_create_rejects_blocked_and_unknown_fields(self) -> None:
        """系统列不可手写；未知字段直接拒绝。"""
        with pytest.raises(ConfigError, match="不可经仓储写入"):
            await self.repo.create(mid=self.owner_id, version=1)
        with pytest.raises(ConfigError, match="字段不存在"):
            await self.repo.create(mid=self.owner_id, ghost=1)

    async def test_update_and_missing(self) -> None:
        """更新既有行生效；不存在返回 None。"""
        row = await self.seed("甲")

        updated = await self.repo.update(row.id, name="乙")

        assert updated is not None and updated.name == "乙"
        assert await self.repo.update(row.id + 999999, name="丙") is None

    async def test_update_rejects_blocked_field(self) -> None:
        """更新同样禁写系统列。"""
        row = await self.seed("甲")

        with pytest.raises(ConfigError, match="不可经仓储写入"):
            await self.repo.update(row.id, deleted_at=None)

    async def test_delete_dispatches_by_soft_delete_flag(self) -> None:
        """默认软删；关闭软删后走物理删除。"""

        class _Hard(_I18nRepo):
            soft_delete_enabled = False

        row = await self.seed("甲")

        assert await self.repo.delete(row.id) is True
        assert (await self.repo.get(row.id)) is None

        hard_row = await self.seed("乙", locale="en-US")
        assert await _Hard(self.db).delete(hard_row.id) is True

    async def test_soft_and_hard_delete_missing(self) -> None:
        """不存在的行删除返回 False。"""
        assert await self.repo.soft_delete(999999999) is False
        assert await self.repo.hard_delete(999999999) is False

    async def test_hard_delete_penetrates_soft_delete(self) -> None:
        """物理删除可清理已软删的行（回收站出口）。"""
        row = await self.seed("甲")
        await self.repo.soft_delete(row.id)

        assert await self.repo.hard_delete(row.id) is True


class TestAtomicPrimitives(_RepoCase):
    """原子原语：插入 / 覆盖 / 批量软删。"""

    async def test_insert_if_absent_inserts_once(self) -> None:
        """首次插入成功，同键再插跳过（并发启动不产生重复行）。"""
        values = ConcurrentStableDict({"mid": self.owner_id, "locale": "zh-CN", "name": "甲"})
        match = ConcurrentStableList([SysModuleI18n.mid == self.owner_id, SysModuleI18n.locale == "zh-CN"])

        await self.repo.insert_if_absent(values, match=match)
        assert await self.repo.count() == 1
        await self.repo.insert_if_absent(values, match=match)
        assert await self.repo.count() == 1

    async def test_insert_if_absent_swallows_unique_conflict(self) -> None:
        """唯一键冲突在保存点内吞并返回 False，外层事务保持可用（并发插入兜底）。"""
        repo = _CapabilityRepo(self.db)
        capability = f"{self.ns.prefix}cap"
        consumer = f"{self.ns.prefix}cons"
        values = ConcurrentStableDict(
            {
                "capability_name": capability,
                "consumer_key": consumer,
                "source": "manual",
                "status": "enabled",
            }
        )
        pair = ConcurrentStableList(
            [SysCapabilityGrant.capability_name == capability, SysCapabilityGrant.consumer_key == consumer]
        )
        try:
            await repo.insert_if_absent(values, match=pair)
            first = (await self.db.execute(select(SysCapabilityGrant).where(*pair))).scalars().all()
            assert len(first) == 1

            # 故意用恒假 match 绕过 NOT EXISTS，落到数据库唯一约束抛 IntegrityError
            conflict = await repo.insert_if_absent(values, match=ConcurrentStableList([SysCapabilityGrant.id == 0]))
            assert conflict is False

            after = (await self.db.execute(select(SysCapabilityGrant).where(*pair))).scalars().all()
            assert len(after) == 1
            second_values = ConcurrentStableDict(
                {"capability_name": capability, "consumer_key": f"{consumer}2", "source": "manual", "status": "enabled"}
            )
            await repo.insert_if_absent(
                second_values,
                match=ConcurrentStableList(
                    [
                        SysCapabilityGrant.capability_name == capability,
                        SysCapabilityGrant.consumer_key == f"{consumer}2",
                    ]
                ),
            )
            both = (
                (
                    await self.db.execute(
                        select(SysCapabilityGrant).where(SysCapabilityGrant.capability_name == capability)
                    )
                )
                .scalars()
                .all()
            )
            assert len(both) == 2
        finally:
            await self.db.execute(delete(SysCapabilityGrant).where(SysCapabilityGrant.capability_name == capability))
            await self.db.flush()

    async def test_insert_if_absent_skips_none_values(self) -> None:
        """显式 `None` 不写进插入投影，沿用模型列默认值。"""
        values = ConcurrentStableDict({"mid": self.owner_id, "locale": "en-US", "name": "甲", "parent_id": None})
        match = ConcurrentStableList([SysModuleI18n.mid == self.owner_id, SysModuleI18n.locale == "en-US"])

        await self.repo.insert_if_absent(values, match=match)

        assert await self.repo.count() == 1

    async def test_insert_if_absent_rejects_system_columns(self) -> None:
        """系统列与未知列都不可经原子插入写入。"""
        match = ConcurrentStableList([SysModuleI18n.mid == self.owner_id])

        with pytest.raises(ConfigError, match="不可经原子插入写入"):
            await self.repo.insert_if_absent(ConcurrentStableDict({"mid": self.owner_id, "version": 1}), match=match)
        with pytest.raises(ConfigError, match="字段不存在"):
            await self.repo.insert_if_absent(ConcurrentStableDict({"ghost": 1}), match=match)

    async def test_update_where_overwrites(self) -> None:
        """原子覆盖命中行并自增版本（会话未加载该行时才走 Core 覆盖语义）。"""
        row = await self.seed("甲")
        item_id, name = row.id, row.name
        self.db.expunge(row)
        match = ConcurrentStableList([SysModuleI18n.id == item_id])

        affected = await self.repo.update_where(match, values=ConcurrentStableDict({"name": "乙"}))

        assert affected == 1
        refreshed = await self.repo.get(item_id)
        assert refreshed is not None
        assert (name, refreshed.name) == ("甲", "乙")

    async def test_update_where_rejects_blocked_field(self) -> None:
        """原子覆盖同样禁写系统列。"""
        match = ConcurrentStableList([SysModuleI18n.mid == self.owner_id])

        with pytest.raises(ConfigError, match="不可经原子更新写入"):
            await self.repo.update_where(match, values=ConcurrentStableDict({"deleted_at": None}))

    async def test_soft_delete_where(self) -> None:
        """按条件批量软删；无匹配行时返回 0（并发下正常）。"""
        row = await self.seed("甲")
        match = ConcurrentStableList([SysModuleI18n.id == row.id])

        assert await self.repo.soft_delete_where(match) == 1
        assert await self.repo.soft_delete_where(match) == 0


class TestScopeConditions(_RepoCase):
    """作用域条件翻译。"""

    async def test_supported_operators_build(self) -> None:
        """等值 / 集合 / 子串 / 空值判定都能翻译为 SQL 条件。"""
        for condition in (
            ScopeCondition("mid", "eq", self.owner_id),
            ScopeCondition("mid", "in", [self.owner_id]),
            ScopeCondition("name", "like", "甲"),
            ScopeCondition("parent_id", "is_null", None),
        ):
            assert self.repo._condition_expression(condition) is not None  # pyright: ignore[reportPrivateUsage]

    async def test_unknown_operator_is_config_error(self) -> None:
        """未支持的操作符即配置错（不静默放行）。"""
        with pytest.raises(ConfigError, match="操作符不受支持"):
            self.repo._condition_expression(ScopeCondition("name", "regex", "x"))  # pyright: ignore[reportPrivateUsage]

    async def test_uncoercible_value_becomes_false(self) -> None:
        """值按列类型归一时失败即永假并上报（从严不放大范围）。"""
        expression = self.repo._condition_expression(  # pyright: ignore[reportPrivateUsage]
            ScopeCondition("mid", "eq", "not-a-number")
        )

        assert "false" in str(expression).lower() or "0" in str(expression)

    async def test_unknown_field_is_config_error(self) -> None:
        """非映射列即配置错。"""
        with pytest.raises(ConfigError, match="字段不存在"):
            self.repo._condition_expression(ScopeCondition("ghost", "eq", 1))  # pyright: ignore[reportPrivateUsage]

    async def test_attribute_keys_cover_model_and_foreign_model(self) -> None:
        """同模型走缓存集合、异模型即时解析（多表共用仓储）。"""
        assert "mid" in self.repo._attribute_keys(SysModuleI18n)  # pyright: ignore[reportPrivateUsage]
        assert "tenant_id" in self.repo._attribute_keys(SysJobMonitor)  # pyright: ignore[reportPrivateUsage]


class TestOperatorInternals(UnitCase):
    """操作符构造器与值归一（纯函数，逐条钉住非法形态）。"""

    async def test_in_requires_sequence(self) -> None:
        """`in` 的值必须是序列 / 集合，字符串与标量都拒。"""
        column = SysModuleI18n.mid

        with pytest.raises(ConfigError, match="须为序列"):
            db_repo_module._build_in(column, 1)  # pyright: ignore[reportPrivateUsage]
        with pytest.raises(ConfigError, match="须为序列"):
            db_repo_module._build_in(column, "12")  # pyright: ignore[reportPrivateUsage]

    async def test_in_empty_sequence_is_always_false(self) -> None:
        """空集合恒假（与内存基线 `any(...)` 同义，不放大范围）。"""
        expression = db_repo_module._build_in(SysModuleI18n.mid, [])  # pyright: ignore[reportPrivateUsage]

        assert "false" in str(expression).lower()

    async def test_like_requires_text(self) -> None:
        """`like` 模式必须是字符串。"""
        with pytest.raises(ConfigError, match="须为字符串"):
            db_repo_module._build_like(SysModuleI18n.name, 1)  # pyright: ignore[reportPrivateUsage]

    async def test_between_shapes(self) -> None:
        """`between` 只接受二元列表 / 元组。"""
        column = SysModuleI18n.mid

        with pytest.raises(ConfigError, match="须为二元序列"):
            db_repo_module._build_between(column, "12")  # pyright: ignore[reportPrivateUsage]
        with pytest.raises(ConfigError, match="须为二元序列"):
            db_repo_module._build_between(column, [1])  # pyright: ignore[reportPrivateUsage]
        assert db_repo_module._build_between(column, (1, 2)) is not None  # pyright: ignore[reportPrivateUsage]

    async def test_python_type_is_none_for_exotic_column(self) -> None:
        """列类型拿不到 `python_type` 时不做归一（返回 None）。"""
        exotic = SimpleNamespace(type=SimpleNamespace())

        assert db_repo_module._python_type(exotic) is None  # pyright: ignore[reportPrivateUsage]

    async def test_coerce_member_branches(self) -> None:
        """单值归一：空值 / 布尔 / 整数 / 浮点 / 文本 / 其它类型 / 失败。"""
        assert db_repo_module._coerce_member(None, int) == (None, True)  # pyright: ignore[reportPrivateUsage]
        assert db_repo_module._coerce_member(True, int) == (True, True)  # pyright: ignore[reportPrivateUsage]
        assert db_repo_module._coerce_member(3, int) == (3, True)  # pyright: ignore[reportPrivateUsage]
        assert db_repo_module._coerce_member("3", int) == (3, True)  # pyright: ignore[reportPrivateUsage]
        assert db_repo_module._coerce_member("x", int) == ("x", False)  # pyright: ignore[reportPrivateUsage]
        assert db_repo_module._coerce_member(2, float) == (2.0, True)  # pyright: ignore[reportPrivateUsage]
        assert db_repo_module._coerce_member("2.5", float) == (2.5, True)  # pyright: ignore[reportPrivateUsage]
        assert db_repo_module._coerce_member("x", float) == ("x", False)  # pyright: ignore[reportPrivateUsage]
        assert db_repo_module._coerce_member(5, str) == ("5", True)  # pyright: ignore[reportPrivateUsage]
        assert db_repo_module._coerce_member(5, None) == (5, True)  # pyright: ignore[reportPrivateUsage]
        assert db_repo_module._coerce_member(5, dict) == (5, True)  # pyright: ignore[reportPrivateUsage]

    async def test_coerce_value_skips_and_rejects(self) -> None:
        """`like` / 空值算子不归一；`in` 逐元素归一失败即整体失败。"""
        column = SysModuleI18n.mid

        assert db_repo_module._coerce_value(column, "like", 1) == (1, True)  # pyright: ignore[reportPrivateUsage]
        assert db_repo_module._coerce_value(column, "is_null", None) == (None, True)  # pyright: ignore[reportPrivateUsage]
        assert db_repo_module._coerce_value(column, "in", ["1", "2"])[1] is True  # pyright: ignore[reportPrivateUsage]
        assert db_repo_module._coerce_value(column, "in", ["1", "x"])[1] is False  # pyright: ignore[reportPrivateUsage]
        assert db_repo_module._coerce_value(column, "in", 1)[1] is True  # pyright: ignore[reportPrivateUsage]
        assert db_repo_module._coerce_value(column, "between", "12")[1] is True  # pyright: ignore[reportPrivateUsage]
        assert db_repo_module._coerce_value(column, "between", [1])[1] is True  # pyright: ignore[reportPrivateUsage]
        assert db_repo_module._coerce_value(column, "between", ["1", "x"])[1] is False  # pyright: ignore[reportPrivateUsage]
        assert db_repo_module._coerce_value(column, "between", ["1", "2"]) == ((1, 2), True)  # pyright: ignore[reportPrivateUsage]
        assert db_repo_module._coerce_value(column, "eq", "abc")[1] is False  # pyright: ignore[reportPrivateUsage]


class TestTenantWrite(_RepoCase):
    """租户写入口径（不落库，只验字段处理）。"""

    async def test_requires_tenant_column(self) -> None:
        """声明租户隔离但模型无 `tenant_id` 列即配置错。"""
        token = current_tenant_context_var.set(TenantContext(code="t1", db_key="tenant_t1", name="t1", tenant_id=5))
        try:
            with pytest.raises(ConfigError, match="无 tenant_id 列"):
                _BrokenTenantRepo(self.db)._write_values(  # pyright: ignore[reportPrivateUsage]
                    ConcurrentStableDict(), creating=True
                )
        finally:
            current_tenant_context_var.reset(token)

    async def test_creates_with_context_tenant(self) -> None:
        """创建时缺省注入上下文租户。"""
        token = current_tenant_context_var.set(TenantContext(code="t1", db_key="tenant_t1", name="t1", tenant_id=5))
        try:
            payload = _TenantRepo(self.db)._write_values(  # pyright: ignore[reportPrivateUsage]
                ConcurrentStableDict(), creating=True
            )
        finally:
            current_tenant_context_var.reset(token)

        assert payload["tenant_id"] == 5

    async def test_explicit_mismatched_tenant_is_rejected(self) -> None:
        """显式给的租户与上下文不符即拒（不允许代他人写入）。"""
        token = current_tenant_context_var.set(TenantContext(code="t1", db_key="tenant_t1", name="t1", tenant_id=5))
        try:
            with pytest.raises(ConfigError, match="与当前租户不一致"):
                _TenantRepo(self.db)._write_values(  # pyright: ignore[reportPrivateUsage]
                    ConcurrentStableDict({"tenant_id": 6}), creating=True
                )
        finally:
            current_tenant_context_var.reset(token)

    async def test_explicit_null_tenant_is_injected(self) -> None:
        """显式给 `None` 视为未给，按上下文注入。"""
        token = current_tenant_context_var.set(TenantContext(code="t1", db_key="tenant_t1", name="t1", tenant_id=5))
        try:
            payload = _TenantRepo(self.db)._write_values(  # pyright: ignore[reportPrivateUsage]
                ConcurrentStableDict({"tenant_id": None}), creating=True
            )
        finally:
            current_tenant_context_var.reset(token)

        assert payload["tenant_id"] == 5

    async def test_explicit_matching_tenant_passes(self) -> None:
        """显式租户与上下文一致即放行（不重复注入）。"""
        token = current_tenant_context_var.set(TenantContext(code="t1", db_key="tenant_t1", name="t1", tenant_id=5))
        try:
            payload = _TenantRepo(self.db)._write_values(  # pyright: ignore[reportPrivateUsage]
                ConcurrentStableDict({"tenant_id": 5}), creating=True
            )
        finally:
            current_tenant_context_var.reset(token)

        assert payload["tenant_id"] == 5

    async def test_update_without_tenant_field_passes(self) -> None:
        """更新未触碰租户列时原样通过（只在创建时注入）。"""
        token = current_tenant_context_var.set(TenantContext(code="t1", db_key="tenant_t1", name="t1", tenant_id=5))
        try:
            payload = _TenantRepo(self.db)._write_values(  # pyright: ignore[reportPrivateUsage]
                ConcurrentStableDict(), creating=False
            )
        finally:
            current_tenant_context_var.reset(token)

        assert "tenant_id" not in payload

    async def test_update_cannot_move_tenant(self) -> None:
        """更新禁改租户列（跨租户搬移）。"""
        token = current_tenant_context_var.set(TenantContext(code="t1", db_key="tenant_t1", name="t1", tenant_id=5))
        try:
            with pytest.raises(ConfigError, match="禁止修改 tenant_id"):
                _TenantRepo(self.db)._write_values(  # pyright: ignore[reportPrivateUsage]
                    ConcurrentStableDict({"tenant_id": 5}), creating=False
                )
        finally:
            current_tenant_context_var.reset(token)

    async def test_without_context_passes_through(self) -> None:
        """无租户上下文时不注入（平台级写入）。"""
        payload = _TenantRepo(self.db)._write_values(  # pyright: ignore[reportPrivateUsage]
            ConcurrentStableDict(), creating=True
        )

        assert "tenant_id" not in payload

    async def test_non_tenant_repository_passes_through(self) -> None:
        """未声明租户隔离的仓储不做任何租户处理。"""
        payload = self.repo._write_values(  # pyright: ignore[reportPrivateUsage]
            ConcurrentStableDict({"name": "甲"}), creating=True
        )

        assert "tenant_id" not in payload

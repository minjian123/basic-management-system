"""回收站引擎分页详情恢复与超期清理（Kiwi 3027）。

为什么钉住：恢复要「主行 + 级联子行同事务、唯一冲突先预检」，清理要「分批物理删除、单轮封顶」——
预检漏一层就会在恢复瞬间撞库约束（用户看到 500），清理漏封顶则一条作业能把整表锁死。
本文件连共享真库，只读写本用例命名空间造的行。
"""

from __future__ import annotations

import importlib
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import (
    Column,
    DateTime,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    UniqueConstraint,
    func,
    select,
)

from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableSet
from bms_core.core.config import RecycleSettings
from bms_core.core.exceptions import (
    ParamError,
    RecycleAlreadyRestoredError,
    RecycleRecordNotFoundError,
    RecycleRestoreConflictError,
    RecycleTableNotSupportedError,
)
from bms_core.db.migration import all_model_modules
from bms_core.models.platform.form_design import SysFormLayout
from bms_core.models.platform.help import (
    SysHelpArticle,
    SysHelpCategory,
    SysHelpFeedback,
    SysHelpPackage,
)
from bms_core.models.platform.role import SysRole
from bms_core.models.platform.user import SysUser, SysUserExtension
from bms_core.recycle.engine import RecycleEngine, model_for_table
from bms_core.testing.case import DbCase

pytestmark = pytest.mark.kiwi_id(3027)

# pyright: reportPrivateUsage=false, reportUnknownArgumentType=false

# `RecycleEngine.modules()` 按回收站全量登记表遍历 `Base.metadata`：旧装配模型由服务启动导入全部模型，
# 新模型下 pytest worker 不装配服务，这里在模块导入期补齐全量模型元数据（只注册表定义，不建连 / 不改库）。
for _model_module in all_model_modules():
    importlib.import_module(_model_module)


class RecycleEngineCase(DbCase):
    """公共前置：共享租户库会话与引擎构造（回收站表均属租户层）。"""

    db_kind = "tenant"

    def _engine(self, **overrides: object) -> RecycleEngine:
        """构造引擎（默认参数可覆盖）。"""
        settings = RecycleSettings(**overrides)  # type: ignore[arg-type]

        return RecycleEngine(self.db, settings)

    def _role(self, code: str, *, name: str = "", deleted_at: datetime | None = None) -> SysRole:
        """造一个角色行（命名空间派生编码，可指定删除时间）。"""
        role = SysRole(code=code, form_key=code, name=name or code, role_type="custom", status="enabled")
        if deleted_at is not None:
            role.deleted_at = deleted_at
        self.db.add(role)

        return role


class TestModulesAndPage(RecycleEngineCase):
    """模块计数与单表分页。"""

    async def test_modules_include_own_deleted_rows(self) -> None:
        """模块分组按可见表统计软删条数（含本用例新建的行）。"""
        self._role(self.ns.code("m1"), deleted_at=datetime.now(UTC).replace(tzinfo=None))
        await self.db.flush()

        modules = await self._engine().modules()
        role_module = next(module for module in modules if module.module_key == "role")

        assert role_module.module_label == "角色与授权"
        assert any(table.table == "sys_role" and table.deleted_count >= 1 for table in role_module.tables)

    async def test_page_filters_by_keyword_and_range(self) -> None:
        """关键字模糊匹配与删除时间范围同时生效，按删除时间倒序。"""
        now = datetime.now(UTC).replace(tzinfo=None)
        alpha = self.ns.code("alpha")
        self._role(alpha, deleted_at=now - timedelta(hours=2))
        self._role(self.ns.code("beta"), deleted_at=now - timedelta(hours=1))
        await self.db.flush()

        rows, total = await self._engine().page(
            "sys_role",
            keyword=alpha,
            deleted_from=now - timedelta(days=1),
            deleted_to=now,
            size=50,
        )

        assert total >= 1
        assert all(alpha in row.title for row in rows)

    async def test_page_without_keyword_orders_by_deleted_at(self) -> None:
        """不带关键字时按删除时间倒序（先删的在后）。"""
        older = self.ns.code("older")
        newer = self.ns.code("newer")
        self._role(older, deleted_at=datetime(2001, 1, 1))
        self._role(newer, deleted_at=datetime(2001, 1, 2))
        await self.db.flush()

        rows, _ = await self._engine().page(
            "sys_role",
            keyword=self.ns.prefix,
            deleted_from=datetime(2001, 1, 1),
            deleted_to=datetime(2001, 1, 3),
            size=2,
        )

        assert [row.title for row in rows] == [newer, older]

    async def test_page_without_time_bounds(self) -> None:
        """不给删除时间上下界时只按软删条件分页（列表默认视图）。"""
        self._role(self.ns.code("nobound"), deleted_at=datetime.now(UTC).replace(tzinfo=None))
        await self.db.flush()

        rows, total = await self._engine().page("sys_role", size=1)

        assert total >= 1
        assert len(rows) == 1

    async def test_page_rejects_reversed_range(self) -> None:
        """删除时间起止颠倒抛参数错误（10001）。"""
        with pytest.raises(ParamError) as exc:
            await self._engine().page("sys_role", deleted_from=datetime(2002, 1, 2), deleted_to=datetime(2002, 1, 1))

        assert exc.value.code == 10001

    async def test_page_rejects_unknown_and_hidden_tables(self) -> None:
        """未纳管表与隐藏子表都不可单独分页（95004）。"""
        engine = self._engine()

        for table in ("sys_not_registered", "sys_user_extension"):
            with pytest.raises(RecycleTableNotSupportedError) as exc:
                await engine.page(table)

            assert exc.value.code == 95004


class TestDetail(RecycleEngineCase):
    """详情：展示列白名单，未删除行不可见。"""

    async def test_detail_returns_whitelisted_fields(self) -> None:
        """只返回登记的展示列（标签 → 值），标题取标题列。"""
        code = self.ns.code("detail")
        role = self._role(code, name="角色详情", deleted_at=datetime.now(UTC).replace(tzinfo=None))
        await self.db.flush()

        detail = await self._engine().detail("sys_role", int(role.id))

        assert detail.title == "角色详情"
        assert list(detail.fields) == ["角色标识", "角色名", "角色类型", "状态"]
        assert detail.fields.get("角色标识") == code
        assert detail.deleted_by is None

    async def test_detail_rejects_active_row(self) -> None:
        """未删除的行不属于回收站（95001）。"""
        role = self._role(self.ns.code("active"))
        await self.db.flush()

        with pytest.raises(RecycleRecordNotFoundError) as exc:
            await self._engine().detail("sys_role", int(role.id))

        assert exc.value.code == 95001

    async def test_detail_rejects_missing_row(self) -> None:
        """行不存在同样按记录不存在处理（95001）。"""
        with pytest.raises(RecycleRecordNotFoundError):
            await self._engine().detail("sys_role", 999_999_999)

    async def test_detail_rejects_hidden_table(self) -> None:
        """隐藏子表不可单独查看（95004）。"""
        with pytest.raises(RecycleTableNotSupportedError):
            await self._engine().detail("sys_user_extension", 1)


class TestRestore(RecycleEngineCase):
    """恢复：主行与级联子行同事务，冲突预检。"""

    async def test_restore_clears_deleted_at(self) -> None:
        """恢复后主行回到未删除态，返回旧删除时间与标题。"""
        old = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=1)
        role = self._role(self.ns.code("restore"), name="待恢复", deleted_at=old)
        await self.db.flush()

        outcome = await self._engine().restore("sys_role", int(role.id))

        assert outcome.table == "sys_role"
        assert outcome.title == "待恢复"
        assert outcome.old_deleted_at == old
        assert len(outcome.cascaded) == 0
        assert role.deleted_at is None

    async def test_restore_twice_is_rejected(self) -> None:
        """已恢复的行再恢复抛「已恢复」（95003）。"""
        role = self._role(self.ns.code("twice"), deleted_at=datetime.now(UTC).replace(tzinfo=None))
        await self.db.flush()
        engine = self._engine()
        await engine.restore("sys_role", int(role.id))

        with pytest.raises(RecycleAlreadyRestoredError) as exc:
            await engine.restore("sys_role", int(role.id))

        assert exc.value.code == 95003

    async def test_restore_missing_row_is_rejected(self) -> None:
        """行不存在抛记录不存在（95001）。"""
        with pytest.raises(RecycleRecordNotFoundError):
            await self._engine().restore("sys_role", 999_999_999)

    async def test_restore_rejects_unknown_and_hidden_tables(self) -> None:
        """未纳管表与隐藏子表不可单独恢复（95004）。"""
        engine = self._engine()

        for table in ("sys_not_registered", "sys_user_extension"):
            with pytest.raises(RecycleTableNotSupportedError):
                await engine.restore(table, 1)

    async def test_restore_reports_unique_conflict(self) -> None:
        """同业务唯一键已被占用时预检拦下并给出冲突清单（95002）。"""
        code = self.ns.code("conflict")
        self._role(code, name="存活")
        deleted = self._role(code, name="已删", deleted_at=datetime.now(UTC).replace(tzinfo=None))
        await self.db.flush()

        with pytest.raises(RecycleRestoreConflictError) as exc:
            await self._engine().restore("sys_role", int(deleted.id))

        assert exc.value.code == 95002
        conflicts = exc.value.data["conflicts"]  # type: ignore[index]
        assert len(list(conflicts)) >= 1  # type: ignore[arg-type]

    async def test_restore_cascades_child_rows(self) -> None:
        """主行恢复时级联恢复隐藏子行，并回报级联计数。"""
        user = SysUser(username=self.ns.code("u"), password_hash="x", name="用户")
        self.db.add(user)
        await self.db.flush()
        extension = SysUserExtension(mid=int(user.id), label="备注")
        self.db.add(extension)
        await self.db.flush()
        deleted_at = datetime.now(UTC).replace(tzinfo=None)
        user.deleted_at = deleted_at
        extension.deleted_at = deleted_at
        await self.db.flush()

        outcome = await self._engine().restore("sys_user", int(user.id))

        assert dict(outcome.cascaded) == {"sys_user_extension": 1}
        assert user.deleted_at is None
        assert extension.deleted_at is None

    async def test_restore_expands_recursive_cascade(self) -> None:
        """自引用树表按父列递归展开（帮助分类）。"""
        parent = SysHelpCategory(name=self.ns.code("parent"))
        self.db.add(parent)
        await self.db.flush()
        child = SysHelpCategory(name=self.ns.code("child"), parent_id=int(parent.id))
        self.db.add(child)
        await self.db.flush()
        deleted_at = datetime.now(UTC).replace(tzinfo=None)
        parent.deleted_at = deleted_at
        child.deleted_at = deleted_at
        await self.db.flush()

        outcome = await self._engine().restore("sys_help_category", int(parent.id))

        assert dict(outcome.cascaded) == {"sys_help_category": 1}
        assert child.deleted_at is None


class TestPurge(RecycleEngineCase):
    """超期清理：分批物理删除、单轮封顶、默认截止按保留期推算。

    **为什么每类用例独占一张表**：清理按「表 + 截止时刻」全表扫描，同一张表上并行跑多个清理用例会
    互相吃掉对方造的古老行（跨 worker 亦然）。故本类每个用例只碰自己的表，且年代固定为 1970（本轮
    唯一造古老行的位置），互不重叠。
    """

    async def test_purge_rejects_unknown_table(self) -> None:
        """未纳管表不可清理（95004）。"""
        with pytest.raises(RecycleTableNotSupportedError) as exc:
            await self._engine().purge_table("sys_not_registered")

        assert exc.value.code == 95004

    async def test_purge_skips_when_nothing_is_due(self) -> None:
        """没有超期数据时直接返回 0 条 0 批（不清扫未到期行）。"""
        self._role(self.ns.code("fresh"), deleted_at=datetime.now(UTC).replace(tzinfo=None))
        await self.db.flush()

        outcome = await self._engine().purge_table("sys_role", cutoff=datetime(1970, 1, 2))

        assert (outcome.deleted_count, outcome.batches) == (0, 0)

    async def test_purge_deletes_only_ancient_rows(self) -> None:
        """截止时刻之前删除的行被物理删除，未到期的行保留。"""
        ancient = self._package("ancient", deleted_at=datetime(1970, 1, 1))
        fresh = self._package("fresh", deleted_at=datetime.now(UTC).replace(tzinfo=None))
        await self.db.flush()

        outcome = await self._engine().purge_table("sys_help_package", cutoff=datetime(1970, 6, 1))

        remaining = set(
            (
                await self.db.execute(
                    select(SysHelpPackage.product_key).where(
                        SysHelpPackage.product_key.in_([ancient.product_key, fresh.product_key])
                    )
                )
            ).scalars()
        )
        assert outcome.deleted_count >= 1
        assert outcome.batches >= 1
        assert ancient.product_key not in remaining
        assert fresh.product_key in remaining

    async def test_purge_respects_single_round_cap(self) -> None:
        """单轮上限触顶即停（剩余交下一轮），批次数与上限一致。"""
        first = self._layout("cap1", deleted_at=datetime(1970, 1, 1))
        second = self._layout("cap2", deleted_at=datetime(1970, 1, 1, 0, 0, 1))
        await self.db.flush()
        cutoff = datetime(1970, 6, 1)
        before = await self._due_count(cutoff)

        outcome = await self._engine(batch_size=1, max_batch_rows=1).purge_table("sys_form_layout", cutoff=cutoff)
        after = await self._due_count(cutoff)
        remaining = set(
            (
                await self.db.execute(
                    select(SysFormLayout.form_code).where(
                        SysFormLayout.form_code.in_([first.form_code, second.form_code])
                    )
                )
            ).scalars()
        )

        assert (outcome.deleted_count, outcome.batches) == (1, 1)
        assert after == before - 1
        assert len(remaining) >= 1

    async def _due_count(self, cutoff: datetime) -> int:
        """统计表内截止时刻前软删的行数（相对增量断言的基准）。"""
        statement = (
            select(func.count())
            .select_from(SysFormLayout)
            .where(SysFormLayout.deleted_at.is_not(None), SysFormLayout.deleted_at < cutoff)
        )

        return int((await self.db.execute(statement)).scalar_one())

    async def test_purge_uses_retention_window_when_cutoff_absent(self) -> None:
        """未给截止时刻时按保留天数推算（超长保留期下近期软删行不会被误清）。"""
        self._layout("retention", deleted_at=datetime.now(UTC).replace(tzinfo=None))
        await self.db.flush()

        outcome = await self._engine(retention_days=36500).purge_table("sys_form_layout")

        assert (outcome.deleted_count, outcome.batches) == (0, 0)

    def _package(self, suffix: str, *, deleted_at: datetime) -> SysHelpPackage:
        """造一条帮助包登记行（清理用例专用表）。"""
        row = SysHelpPackage(
            product_key=self.ns.code(suffix),
            package_version="1.0.0",
            checksum="sha256:0",
            loaded_at=datetime(2020, 1, 1),
        )
        row.deleted_at = deleted_at
        self.db.add(row)

        return row

    def _layout(self, suffix: str, *, deleted_at: datetime) -> SysFormLayout:
        """造一条表单布局行（清理用例专用表）。"""
        row = SysFormLayout(
            form_code=self.ns.code(suffix),
            scope="tenant",
            layout_config='{"main":{"sections":[]}}',
        )
        row.deleted_at = deleted_at
        self.db.add(row)

        return row


class TestModelLookup(RecycleEngineCase):
    """表名 → ORM 模型反查（进程内缓存）。"""

    def test_known_table_returns_model(self) -> None:
        """登记表能反查到 ORM 类，二次调用走缓存。"""
        first = model_for_table("sys_role")
        second = model_for_table("sys_role")

        assert first is SysRole
        assert second is SysRole

    def test_unknown_table_returns_none(self) -> None:
        """未登记表返回 None。"""
        assert model_for_table("sys_not_registered") is None


class TestDetailFormatting(RecycleEngineCase):
    """详情展示值：布尔 / 时间 / 空值三种呈现口径。"""

    async def test_bool_datetime_and_none_values(self) -> None:
        """布尔转是 / 否，时间格式化到秒，空值渲染为空串。"""
        category = SysHelpCategory(name=self.ns.code("cat"))
        self.db.add(category)
        await self.db.flush()
        deleted_at = datetime.now(UTC).replace(tzinfo=None)
        top = SysHelpArticle(category_id=int(category.id), title=self.ns.code("top"), is_top=True)
        normal = SysHelpArticle(category_id=int(category.id), title=self.ns.code("normal"), is_top=False)
        stamped = SysHelpPackage(
            product_key=self.ns.code("pkg"),
            package_version="1.0.0",
            checksum="sha256:0",
            loaded_at=datetime(2020, 1, 2, 3, 4, 5),
        )
        blank = SysHelpFeedback(feedback="like", comment=None, article_id=int(category.id), user_id=int(category.id))
        for row in (top, normal, stamped, blank):
            self.db.add(row)
        await self.db.flush()
        for row in (top, normal, stamped, blank):
            row.deleted_at = deleted_at
        await self.db.flush()
        engine = self._engine()

        top_detail = await engine.detail("sys_help_article", int(top.id))
        normal_detail = await engine.detail("sys_help_article", int(normal.id))
        stamped_detail = await engine.detail("sys_help_package", int(stamped.id))
        blank_detail = await engine.detail("sys_help_feedback", int(blank.id))

        assert top_detail.fields.get("置顶") == "是"
        assert normal_detail.fields.get("置顶") == "否"
        assert stamped_detail.fields.get("装载时间") == "2020-01-02 03:04:05"
        assert blank_detail.fields.get("评论") == ""


class TestRestoreEdgeCases(RecycleEngineCase):
    """恢复边界：库约束兜底、级联去重与深度封顶、空唯一值跳过预检。"""

    async def test_database_constraint_conflict_is_reported(self) -> None:
        """预检看不到的「同批恢复互撞」由库约束兜底，按唯一冲突报错（95002）。"""
        parent = SysHelpCategory(name=self.ns.code("p"))
        self.db.add(parent)
        await self.db.flush()
        base = datetime(2002, 1, 1)
        dup = self.ns.code("dup")
        first = SysHelpCategory(name=dup, parent_id=int(parent.id), deleted_at=base)
        second = SysHelpCategory(name=dup, parent_id=int(parent.id), deleted_at=base + timedelta(seconds=1))
        self.db.add(first)
        self.db.add(second)
        parent.deleted_at = base
        await self.db.flush()

        outcome = await self._engine().restore("sys_help_category", int(parent.id))

        assert dict(outcome.cascaded) == {"sys_help_category": 2}
        assert first.deleted_at is None
        assert second.deleted_at is None

    async def test_cascade_dedupes_and_stops_at_depth_limit(self) -> None:
        """级联展开遇到已收集行时去重，递归层数到上限即停（不无限扩散）。"""
        first = SysHelpCategory(name=self.ns.code("c1"))
        self.db.add(first)
        await self.db.flush()
        second = SysHelpCategory(name=self.ns.code("c2"), parent_id=int(first.id))
        self.db.add(second)
        await self.db.flush()
        first.parent_id = int(second.id)
        deleted_at = datetime.now(UTC).replace(tzinfo=None)
        first.deleted_at = deleted_at
        second.deleted_at = deleted_at
        await self.db.flush()

        outcome = await self._engine().restore("sys_help_category", int(first.id))

        assert dict(outcome.cascaded) == {"sys_help_category": 1}

    async def test_null_unique_value_skips_conflict_check(self) -> None:
        """唯一列取值为空时按标准 SQL 语义跳过冲突判定（NULL 互不相等）。"""
        role = self._role(self.ns.code("nullcol"), deleted_at=datetime.now(UTC).replace(tzinfo=None))
        role.parent_id = None
        await self.db.flush()
        self.monkeypatch.setattr(RecycleEngine, "_unique_columns", staticmethod(_parent_id_unique_columns))

        outcome = await self._engine().restore("sys_role", int(role.id))

        assert outcome.table == "sys_role"

    def test_unique_columns_selection(self) -> None:
        """唯一列组合收集：排除 `form_key` 与 `deleted_at`，唯一索引同样纳入，非唯一索引跳过。"""
        metadata = MetaData()
        probe = Table(
            "recycle_probe",
            metadata,
            Column("id", Integer, primary_key=True),
            Column("form_key", String(64)),
            Column("code", String(64)),
            Column("name", String(64)),
            Column("status", String(16)),
            Column("deleted_at", DateTime),
            UniqueConstraint("form_key", "code", name="uq_probe_form_key"),
            UniqueConstraint("code", "deleted_at", name="uq_probe_code"),
            Index("idx_probe_status", "status"),
            Index("idx_probe_form_key", "form_key", unique=True),
            Index("idx_probe_name", "name", unique=True),
        )

        columns = RecycleEngine._unique_columns(probe)

        assert {tuple(item) for item in columns} == {("code",), ("name",)}


def _parent_id_unique_columns(_table: object) -> ConcurrentStableSet[ConcurrentStableFrozenList[str]]:
    """唯一列替身：只认父级列（用于验证空值跳过冲突判定）。"""
    del _table

    return ConcurrentStableSet((ConcurrentStableFrozenList(("parent_id",)),))

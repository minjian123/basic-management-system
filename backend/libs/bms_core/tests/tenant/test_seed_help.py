"""帮助内容与锚点装载（Kiwi 2633）：内容种子与整批原子校验。

为什么这层要测：帮助内容种子是「新租户有没有帮助中心」的来源，口径是只增不改 + **租户已自建就不掺沙**；
锚点装载则是产品声明 help_key 的落库通道——**整批原子**必须守住，否则一批里一个有问题的声明会让
其余几十个锚点半写，回滚后状态更难判断。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false, reportUnknownArgumentType=false, reportUnknownVariableType=false, reportUnknownLambdaType=false, reportAttributeAccessIssue=false, reportArgumentType=false

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.core.exceptions import MenuHelpKeyInvalidError
from bms_core.help.anchors import HelpAnchorKind
from bms_core.models.outbox import SysOutbox
from bms_core.models.platform.help import (
    SysHelpArticle,
    SysHelpArticleI18n,
    SysHelpArticleTarget,
    SysHelpCategory,
)
from bms_core.models.platform.menu_form import SysButton, SysField, SysForm, SysMenu
from bms_core.models.platform.permission_meta import SysAction, SysBusiness, SysPermission
from bms_core.tenant.seed import help as help_module
from bms_core.tenant.seed import help_anchor as anchor_module
from bms_core.tenant.seed.help import (
    HELP_SEED_ARTICLES,
    HELP_SEED_CATEGORIES,
    SEED_LOCALE_EN,
    SEED_LOCALE_ZH,
    HelpSeedOutcome,
    seed_help_content,
    seed_help_entry,
)
from bms_core.tenant.seed.help_anchor import (
    HelpAnchorApplyResult,
    HelpAnchorDeclaration,
    _describe,
    apply_help_anchor_declarations,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2633)


@pytest.mark.own_db("连接串构造：只拼 workdir 下的一次性 SQLite 路径，不建库不建连", scope="memory")
def _url(path: Any) -> str:
    """一次性 SQLite 文件库连接串。

    Args:
        path: 库文件路径。

    Returns:
        str: 连接串。
    """
    return f"sqlite+aiosqlite:///{path.as_posix()}"


class TestHelpSpecs(UnitCase):
    """种子清单口径：分类唯一、文章分类都在清单内、双语文案齐备。"""

    async def test_categories_and_articles_are_consistent(self) -> None:
        """分类名唯一；文章的 category_name 都指向已声明分类；英中文案非空。"""
        names = [spec.name for spec in HELP_SEED_CATEGORIES]
        assert len(names) == len(set(names))
        assert all(spec.category_name in names for spec in HELP_SEED_ARTICLES)
        assert all(spec.title and spec.content and spec.title_en and spec.content_en for spec in HELP_SEED_ARTICLES)
        assert (SEED_LOCALE_ZH, SEED_LOCALE_EN) == ("zh-CN", "en-US")

    async def test_outcome_defaults(self) -> None:
        """结果对象默认全 0。"""
        outcome = HelpSeedOutcome()
        assert (outcome.created_categories, outcome.created_articles, outcome.created_texts) == (0, 0, 0)


@pytest.mark.own_db(
    "帮助内容种子：只在 workdir 下的一次性 SQLite 文件建分类 / 文章 / 文案 / 锚点四张表", scope="create"
)
class TestSeedHelp(UnitCase):
    """内容写入：首次计数、二次幂等、租户已自建则跳过。"""

    async def _factory(self, name: str) -> async_sessionmaker[AsyncSession]:
        """建库并返回会话工厂（四张表）。

        Args:
            name: 库文件名。

        Returns:
            async_sessionmaker[AsyncSession]: 会话工厂。
        """
        engine = create_async_engine(_url(self.workdir / name), poolclass=NullPool)
        self._engines = getattr(self, "_engines", [])
        self._engines.append(engine)
        async with engine.begin() as connection:
            await connection.run_sync(SysHelpCategory.__table__.create)
            await connection.run_sync(SysHelpArticle.__table__.create)
            await connection.run_sync(SysHelpArticleI18n.__table__.create)
            await connection.run_sync(SysHelpArticleTarget.__table__.create)
            await connection.run_sync(SysOutbox.__table__.create)
        return async_sessionmaker(engine, expire_on_commit=False)

    async def _dispose(self) -> None:
        """释放本用例建的全部引擎。"""
        for engine in cast("list[Any]", getattr(self, "_engines", [])):
            await engine.dispose()

    async def test_first_run_then_idempotent(self) -> None:
        """首次写分类 / 文章 / 双语文案，二次全 0。"""
        factory = await self._factory("help.db")
        try:
            async with factory() as session:
                outcome = await seed_help_content(session)
                await session.commit()
            assert outcome.created_categories == len(HELP_SEED_CATEGORIES)
            assert outcome.created_articles == len(HELP_SEED_ARTICLES)
            assert outcome.created_texts == len(HELP_SEED_ARTICLES) * 2
            async with factory() as session:
                second = await seed_help_content(session)
                await session.commit()
            assert (second.created_categories, second.created_articles, second.created_texts) == (0, 0, 0)
        finally:
            await self._dispose()

    async def test_global_targets_are_written(self) -> None:
        """带 global_target 的文章写一条全局锚点。"""
        factory = await self._factory("help_targets.db")
        try:
            async with factory() as session:
                await seed_help_content(session)
                await session.commit()
                targets = (await session.execute(select(SysHelpArticleTarget))).scalars().all()
            assert len(targets) == len([spec for spec in HELP_SEED_ARTICLES if spec.global_target])
            assert all(item.target_type == "global" and item.target_key == "" for item in targets)
        finally:
            await self._dispose()

    async def test_tenant_articles_block_seeding_per_category(self) -> None:
        """分类下已有租户自建文章时，该分类不再写种子文章。"""
        factory = await self._factory("help_tenant.db")
        try:
            spec = HELP_SEED_ARTICLES[0]
            async with factory() as session:
                category = SysHelpCategory(parent_id=0, name=spec.category_name, sort=1, status="enabled")
                session.add(category)
                await session.flush()
                session.add(
                    SysHelpArticle(
                        category_id=int(category.id),
                        title="租户自己写的",
                        content="内容",
                        status="published",
                        is_top=False,
                        source="tenant",
                        generated_by="manual",
                        view_count=0,
                        helpful_count=0,
                        unhelpful_count=0,
                    )
                )
                await session.commit()
            async with factory() as session:
                outcome = await seed_help_content(session)
                await session.commit()
            skipped = len([item for item in HELP_SEED_ARTICLES if item.category_name == spec.category_name])
            assert outcome.created_articles == len(HELP_SEED_ARTICLES) - skipped
        finally:
            await self._dispose()

    async def test_entry_delegates(self) -> None:
        """分支入口委托种子本体。"""
        calls = []

        async def _fake(session: Any) -> HelpSeedOutcome:
            """记录调用。"""
            calls.append(session)
            return HelpSeedOutcome()

        self.monkeypatch.setattr(help_module, "seed_help_content", _fake)
        marker = object()
        await seed_help_entry(cast("Any", marker), cast("Any", {}))
        assert calls == [marker]


class TestDeclarationDescribe(UnitCase):
    """声明摘要格式（错误信息定位用）。"""

    async def test_describe_includes_all_fields(self) -> None:
        """摘要带节点类型与已给出的自然键片段。"""
        declaration = HelpAnchorDeclaration(
            kind=HelpAnchorKind.FIELD,
            help_key="platform:demo:user:::name",
            declaring_product="platform",
            business_code="demo",
            field_key="name",
        )
        text = _describe(declaration)
        assert text.startswith("field(")
        assert "business=demo" in text and "field=name" in text
        assert "help_key" not in text  # 只拼自然键片段
        menu = HelpAnchorDeclaration(
            kind=HelpAnchorKind.MENU, help_key="k", declaring_product="platform", menu_path="/sys/users"
        )
        assert "path=/sys/users" in _describe(menu)
        button = HelpAnchorDeclaration(
            kind=HelpAnchorKind.BUTTON,
            help_key="k",
            declaring_product="platform",
            business_code="demo",
            action_code="create",
        )
        assert "action=create" in _describe(button)
        assert HelpAnchorApplyResult(created=0, updated=0, unchanged=0).created == 0


class TestApplyAnchorDeclarations(UnitCase):
    """锚点装载：四类违规聚合、整批原子、三态计数。"""

    def _declaration(self, key: str = "platform:demo:user:::name") -> HelpAnchorDeclaration:
        """构造一条字段锚点声明。

        Args:
            key: help_key 原值。

        Returns:
            HelpAnchorDeclaration: 声明。
        """
        return HelpAnchorDeclaration(
            kind=HelpAnchorKind.FIELD,
            help_key=key,
            declaring_product="platform",
            business_code="demo",
            field_key="name",
        )

    def _patch(
        self,
        *,
        targets: ConcurrentStableList[Any] | None = None,
        conflict: Any | None = None,
        conflict_key: str = "",
        invalid_keys: ConcurrentStableSet[str] | None = None,
    ) -> None:
        """装齐校验依赖的替身。

        Args:
            targets: 依次返回的目标行（None 表示未命中）。
            conflict: `find_help_key_conflict` 的返回值（仅对 `conflict_key` 生效）。
            conflict_key: 触发冲突的 help_key。
            invalid_keys: 这些原值会被判非法。
        """
        bad = invalid_keys if invalid_keys is not None else ConcurrentStableSet[str]()
        queue = targets if targets is not None else ConcurrentStableList()

        def _validate(raw: str | None, *, kind: Any, declaring_product: str | None = None) -> str | None:
            """校验替身（非法集合外原样返回）。

            Args:
                raw: 原值。
                kind: 节点类型。
                declaring_product: 声明方。

            Returns:
                str | None: 归一值。

            Raises:
                MenuHelpKeyInvalidError: 命中非法集合。
            """
            del kind, declaring_product
            if raw is not None and raw in bad:
                raise MenuHelpKeyInvalidError(f"格式非法：{raw}", data=ConcurrentStableList([raw]))
            if not raw:
                return None
            return raw

        cursor = ConcurrentStableDict({"index": 0})

        async def _resolve(session: Any, declaration: Any) -> Any:
            """按队列顺序返回目标行。

            Args:
                session: 会话。
                declaration: 声明。

            Returns:
                Any: 目标行或 None。
            """
            del session, declaration
            index = cursor.get("index", 0)
            if index >= len(queue):
                return None
            cursor.set("index", index + 1)
            return queue[index]

        async def _conflict(session: Any, value: str, *, exclude_kind: Any, exclude_id: int) -> Any:
            """按键返回预置冲突。

            Args:
                session: 会话。
                value: 归一后的 help_key。
                exclude_kind: 排除的节点类型。
                exclude_id: 排除的行主键。

            Returns:
                Any: 冲突对象或 None。
            """
            del session, exclude_kind, exclude_id
            return conflict if value == conflict_key else None

        self.monkeypatch.setattr(anchor_module, "validate_help_key", _validate)
        self.monkeypatch.setattr(anchor_module, "_resolve_target", _resolve)
        self.monkeypatch.setattr(anchor_module, "find_help_key_conflict", _conflict)

    def _session(self) -> Any:
        """会话替身（只记录 flush 次数）。

        Returns:
            Any: 会话替身。
        """

        class _Session:
            """最小会话替身。"""

            def __init__(self) -> None:
                """初始化刷新计数。"""
                self.flushes = 0

            async def flush(self) -> None:
                """记录刷新。"""
                self.flushes += 1

        return _Session()

    async def test_counts_three_states(self) -> None:
        """原值为空计新增、不同计覆盖、相同计跳过；只有写入才 flush。"""
        created_target = SimpleNamespace(id=1, help_key=None)
        updated_target = SimpleNamespace(id=2, help_key="old")
        same_target = SimpleNamespace(id=3, help_key="k3")
        self._patch(targets=ConcurrentStableList([created_target, updated_target, same_target]))
        session = self._session()
        declarations = ConcurrentStableList([self._declaration("k1"), self._declaration("k2"), self._declaration("k3")])
        result = await apply_help_anchor_declarations(session, declarations)
        assert (result.created, result.updated, result.unchanged) == (1, 1, 1)
        assert session.flushes == 1
        assert (created_target.help_key, updated_target.help_key) == ("k1", "k2")

    async def test_all_unchanged_skips_flush(self) -> None:
        """全部无变化时不刷新（零写入）。"""
        self._patch(targets=ConcurrentStableList([SimpleNamespace(id=1, help_key="k1")]))
        session = self._session()
        result = await apply_help_anchor_declarations(session, ConcurrentStableList([self._declaration("k1")]))
        assert (result.created, result.updated, result.unchanged) == (0, 0, 1)
        assert session.flushes == 0

    async def test_collects_all_violations_before_writing(self) -> None:
        """四类违规一次性聚合，且整批不写（原子）。"""
        invalid = ConcurrentStableSet(["bad-key"])
        dup_target = SimpleNamespace(id=8, help_key=None)
        untouched = SimpleNamespace(id=9, help_key=None)
        self._patch(
            targets=ConcurrentStableList([dup_target, None, untouched]),
            conflict=SimpleNamespace(table="sys_menu", model_id=7),
            conflict_key="conflicting",
            invalid_keys=invalid,
        )
        # 声明顺序：bad-key（非法）→ ""（空值）→ dup（重复）→ dup（重复）→ missing（未命中）→ conflicting（冲突）
        session = self._session()
        declarations = ConcurrentStableList(
            [
                self._declaration("bad-key"),
                self._declaration(""),
                self._declaration("dup"),
                self._declaration("dup"),
                self._declaration("missing"),
                self._declaration("conflicting"),
            ]
        )
        with pytest.raises(MenuHelpKeyInvalidError) as captured:
            await apply_help_anchor_declarations(session, declarations)
        issues = cast("Any", captured.value).data
        assert len(issues) == 5
        assert any("格式非法" in item for item in issues)
        assert any("必须给出 help_key" in item for item in issues)
        assert any("批内 help_key 重复" in item for item in issues)
        assert any("目标元数据不存在" in item for item in issues)
        assert any("已被 sys_menu#7 占用" in item for item in issues)
        assert untouched.help_key is None
        assert session.flushes == 0


@pytest.mark.own_db(
    "锚点目标解析：只在 workdir 下的一次性 SQLite 文件建菜单 / 业务 / 表单 / 字段 / 动作 / 权限 / 按钮七张表",
    scope="create",
)
class TestResolveTarget(UnitCase):
    """按自然键定位目标行：五类节点与各类早退分支。"""

    async def _session(self) -> tuple[AsyncSession, Any]:
        """建库、灌入最小元数据并返回会话与引擎。

        Returns:
            tuple[AsyncSession, Any]: 会话与引擎（调用方负责关闭）。
        """
        engine = create_async_engine(_url(self.workdir / "anchors.db"), poolclass=NullPool)
        tables = [
            SysMenu.__table__,
            SysBusiness.__table__,
            SysForm.__table__,
            SysField.__table__,
            SysAction.__table__,
            SysPermission.__table__,
            SysButton.__table__,
        ]
        async with engine.begin() as connection:
            for table in tables:
                await connection.run_sync(table.create)
        session = AsyncSession(engine, expire_on_commit=False)
        business = SysBusiness(code="demo", name="演示业务")
        bare_business = SysBusiness(code="bare", name="无表单业务")
        action = SysAction(code="create", name="新建")
        session.add_all([business, bare_business, action])
        await session.flush()
        form = SysForm(business_id=int(business.id))
        bare_form = SysForm(business_id=int(bare_business.id))
        menu = SysMenu(path="/sys/users", name="用户")
        session.add_all([form, bare_form, menu])
        await session.flush()
        session.add_all(
            [
                SysField(form_id=int(form.id), field_key="name", name="名称", type="string"),
                SysPermission(business_id=int(business.id), action_id=int(action.id)),
            ]
        )
        await session.flush()
        permission = (
            await session.execute(select(SysPermission).where(SysPermission.action_id == int(action.id)))
        ).scalar_one()
        session.add(SysButton(form_id=int(form.id), permission_id=int(permission.id), name="新建按钮"))
        await session.commit()
        return session, engine

    async def test_menu_and_action(self) -> None:
        """菜单按路径、动作按码；缺自然键与未命中都返回 None。"""
        session, engine = await self._session()
        try:
            assert (await anchor_module._resolve_target(session, _menu("/sys/users"))) is not None
            assert (await anchor_module._resolve_target(session, _menu(None))) is None
            assert (await anchor_module._resolve_target(session, _menu("/nope"))) is None
            assert (await anchor_module._resolve_target(session, _action("create"))) is not None
            assert (await anchor_module._resolve_target(session, _action(None))) is None
            assert (await anchor_module._resolve_target(session, _action("nope"))) is None
        finally:
            await session.close()
            await engine.dispose()

    async def test_form_requires_business_and_form(self) -> None:
        """表单：缺业务码、业务未命中、业务无表单都返回 None，命中返回表单行。"""
        session, engine = await self._session()
        try:
            assert (await anchor_module._resolve_target(session, _form(None))) is None
            assert (await anchor_module._resolve_target(session, _form("nope"))) is None
            # 业务存在但没有表单行
            session.add(SysBusiness(code="lonely", name="无表单业务"))
            await session.commit()
            assert (await anchor_module._resolve_target(session, _form("lonely"))) is None
            target = await anchor_module._resolve_target(session, _form("bare"))
            assert target is not None
        finally:
            await session.close()
            await engine.dispose()

    async def test_field_requires_key(self) -> None:
        """字段：缺字段键与未命中都返回 None，命中返回值。"""
        session, engine = await self._session()
        try:
            assert (await anchor_module._resolve_target(session, _field(None))) is None
            assert (await anchor_module._resolve_target(session, _field("nope"))) is None
            hit = await anchor_module._resolve_target(session, _field("name"))
            assert cast("Any", hit).field_key == "name"
        finally:
            await session.close()
            await engine.dispose()

    async def test_button_requires_action_permission_and_button(self) -> None:
        """按钮：缺动作码、动作未命中、无权限、无按钮都返回 None，命中返回按钮行。"""
        session, engine = await self._session()
        try:
            assert (await anchor_module._resolve_target(session, _button(None))) is None
            assert (await anchor_module._resolve_target(session, _button("nope"))) is None
            # 另一个业务 + 动作组合没有权限行
            assert (await anchor_module._resolve_target(session, _button("create", business="bare"))) is None
            hit = await anchor_module._resolve_target(session, _button("create"))
            assert cast("Any", hit).name == "新建按钮"
        finally:
            await session.close()
            await engine.dispose()


def _menu(path: str | None) -> HelpAnchorDeclaration:
    """构造菜单声明。

    Args:
        path: 菜单路径。

    Returns:
        HelpAnchorDeclaration: 声明。
    """
    return HelpAnchorDeclaration(kind=HelpAnchorKind.MENU, help_key="k", declaring_product="platform", menu_path=path)


def _action(code: str | None) -> HelpAnchorDeclaration:
    """构造动作声明。

    Args:
        code: 动作码。

    Returns:
        HelpAnchorDeclaration: 声明。
    """
    return HelpAnchorDeclaration(
        kind=HelpAnchorKind.ACTION, help_key="k", declaring_product="platform", action_code=code
    )


def _form(business: str | None) -> HelpAnchorDeclaration:
    """构造表单声明。

    Args:
        business: 业务码。

    Returns:
        HelpAnchorDeclaration: 声明。
    """
    return HelpAnchorDeclaration(
        kind=HelpAnchorKind.FORM, help_key="k", declaring_product="platform", business_code=business
    )


def _field(field_key: str | None) -> HelpAnchorDeclaration:
    """构造字段声明（业务固定 demo）。

    Args:
        field_key: 字段键。

    Returns:
        HelpAnchorDeclaration: 声明。
    """
    return HelpAnchorDeclaration(
        kind=HelpAnchorKind.FIELD,
        help_key="k",
        declaring_product="platform",
        business_code="demo",
        field_key=field_key,
    )


def _button(code: str | None, *, business: str = "demo") -> HelpAnchorDeclaration:
    """构造按钮声明。

    Args:
        code: 动作码。
        business: 业务码。

    Returns:
        HelpAnchorDeclaration: 声明。
    """
    return HelpAnchorDeclaration(
        kind=HelpAnchorKind.BUTTON,
        help_key="k",
        declaring_product="platform",
        business_code=business,
        action_code=code,
    )

"""帮助域造数助手（只造数、不建表）：帮助六表由初始化通道建好，本模块只写自己的行。

隔离口径（《测试规范》§4 / `tests_support/README.md` R2）：

- **不建表、不建库、不删库**：结构变更只归初始化通道（2026-11-28 拍板），本模块既不 `create_all`
  也不开自己的引擎——会话一律由调用方传入（用例基类的租户库 / 平台库会话）；
- **只写自己的行**：分类名 / 标题 / 产品键 / 动作码一律由用例命名空间派生，清理只删自己造的行；
- **写入即提交**：服务侧另开事务读取，未提交的行它看不到（第 67 批实测踩坑）。

落点是「一处造数、多处复用」：用例只声明业务意图与断言，不重复写建行代码。
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select

from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.db.session import DbSession
from bms_core.help.anchors import PLATFORM_PRODUCT_KEY
from bms_core.help.values import (
    ARTICLE_SOURCE_TENANT,
    ARTICLE_STATUS_PUBLISHED,
    GENERATED_BY_MANUAL,
    PACKAGE_STATUS_LOADED,
)
from bms_core.models.platform.help import (
    SysHelpArticle,
    SysHelpArticleI18n,
    SysHelpArticleTarget,
    SysHelpCategory,
    SysHelpFeedback,
    SysHelpPackage,
)
from bms_core.models.platform.permission_meta import SysAction

__all__ = [
    "DEFAULT_CHECKSUM",
    "action_help_key",
    "create_action_anchor",
    "drop_action_anchor",
    "seed_article",
    "seed_category",
    "seed_feedback",
    "seed_package",
]

DEFAULT_CHECKSUM = "sha256:" + "0" * 64
"""造包登记行用的占位校验和（形态合法即可：装载器只校验文件层，不回溯库里这一列）。"""

_TARGETS: ConcurrentStableFrozenList[tuple[str, str]] = ConcurrentStableFrozenList()
"""空目标集合（默认值用模块常量，避免签名里调构造触发 B008）。"""

_LOCALES: ConcurrentStableFrozenList[tuple[str, str, str]] = ConcurrentStableFrozenList()
"""空语言文案集合（同上）。"""


def _utc_now() -> datetime:
    """当前 UTC 时间（naive，落 `DATETIME` 列）。

    Returns:
        datetime: UTC 当前时间（微秒截零）。
    """
    return datetime.now(UTC).replace(tzinfo=None, microsecond=0)


def action_help_key(code: str) -> str:
    """按动作码派生五段式锚点（动作码形态：首段 `platform`、末段为码）。

    Args:
        code: 动作码（须为 `[a-z][a-z0-9_]*`，用例命名空间前缀即满足）。

    Returns:
        str: `platform::::{code}`。
    """
    return f"{PLATFORM_PRODUCT_KEY}::::{code}"


async def seed_category(
    session: DbSession,
    *,
    name: str,
    parent_id: int = 0,
    sort: int = 0,
    status: str = "enabled",
) -> SysHelpCategory:
    """造一个帮助分类并提交。

    Args:
        session: 租户库会话。
        name: 分类名（调用方负责命名空间唯一）。
        parent_id: 上级分类主键（0 = 根）。
        sort: 同级排序。
        status: 状态（`enabled` / `disabled`）。

    Returns:
        SysHelpCategory: 已落库的分类行。
    """
    row = SysHelpCategory(parent_id=parent_id, name=name, sort=sort, status=status)
    session.add(row)
    await session.commit()
    return row


async def seed_article(
    session: DbSession,
    *,
    category_id: int,
    title: str,
    content: str = "<p>帮助正文</p>",
    status: str = ARTICLE_STATUS_PUBLISHED,
    source: str = ARTICLE_SOURCE_TENANT,
    is_top: bool = False,
    package_id: int | None = None,
    source_key: str | None = None,
    local_override: bool = False,
    generated_by: str = GENERATED_BY_MANUAL,
    ai_model: str | None = None,
    reviewed_by: str | None = None,
    publish_at: datetime | None = None,
    view_count: int = 0,
    helpful_count: int = 0,
    unhelpful_count: int = 0,
    targets: ConcurrentStableFrozenList[tuple[str, str]] = _TARGETS,
    locales: ConcurrentStableFrozenList[tuple[str, str, str]] = _LOCALES,
) -> SysHelpArticle:
    """造一篇帮助文章（含多语言附表与目标行）并提交。

    Args:
        session: 租户库会话。
        category_id: 所属分类主键。
        title: 主表标题（默认语言快照）。
        content: 主表正文 HTML。
        status: 状态（`draft` / `published` / `offline`）。
        source: 来源（`builtin` / `product` / `tenant`）。
        is_top: 是否置顶。
        package_id: 来源包登记主键（租户自建为 None）。
        source_key: 包内稳定键（租户自建为 None）。
        local_override: 是否已被租户本地编辑。
        generated_by: 生成方式（`manual` / `ai`）。
        ai_model: AI 模型。
        reviewed_by: 审核人。
        publish_at: 发布时间（None 且已发布时按当前时刻补齐）。
        view_count: 阅读数初值。
        helpful_count: 有帮助数初值。
        unhelpful_count: 无帮助数初值。
        targets: 目标集合 `[(类型, 键)]`。
        locales: 语言文案 `[(语言, 标题, 正文)]`；为空时按默认语言补一行。

    Returns:
        SysHelpArticle: 已落库的文章行。
    """
    published_at = publish_at
    if published_at is None and status == ARTICLE_STATUS_PUBLISHED:
        published_at = _utc_now()
    row = SysHelpArticle(
        category_id=category_id,
        title=title,
        content=content,
        status=status,
        is_top=is_top,
        source=source,
        package_id=package_id,
        source_key=source_key,
        local_override=local_override,
        generated_by=generated_by,
        ai_model=ai_model,
        reviewed_by=reviewed_by,
        publish_at=published_at,
        view_count=view_count,
        helpful_count=helpful_count,
        unhelpful_count=unhelpful_count,
    )
    session.add(row)
    await session.flush()
    article_id = int(row.id)
    texts: ConcurrentStableList[tuple[str, str, str]] = ConcurrentStableList(locales)
    if not texts:
        texts.add(("zh-CN", title, content))
    for locale, item_title, item_content in texts:
        session.add(SysHelpArticleI18n(mid=article_id, locale=locale, title=item_title, content=item_content))
    for target_type, target_key in targets:
        session.add(SysHelpArticleTarget(article_id=article_id, target_type=target_type, target_key=target_key))
    await session.commit()
    return row


async def seed_package(
    session: DbSession,
    *,
    product_key: str,
    version: str = "1.0.0",
    status: str = PACKAGE_STATUS_LOADED,
    article_count: int = 1,
    checksum: str = DEFAULT_CHECKSUM,
    generated_at: datetime | None = None,
) -> SysHelpPackage:
    """造一条帮助包登记行并提交。

    Args:
        session: 租户库会话。
        product_key: 产品键（调用方负责命名空间唯一）。
        version: 包版本 `X.Y.Z`。
        status: 包状态（`loaded` / `outdated` / `unloaded`）。
        article_count: 清单文章数。
        checksum: 校验和（形态 `sha256:<64 位小写十六进制>`）。
        generated_at: 清单生成时间（UTC）。

    Returns:
        SysHelpPackage: 已落库的包登记行。
    """
    row = SysHelpPackage(
        product_key=product_key,
        package_version=version,
        schema_version=1,
        checksum=checksum,
        article_count=article_count,
        generated_at=generated_at,
        loaded_at=_utc_now(),
        status=status,
    )
    session.add(row)
    await session.commit()
    return row


async def seed_feedback(
    session: DbSession,
    *,
    article_id: int,
    user_id: int,
    feedback: str = "helpful",
    comment: str | None = None,
) -> SysHelpFeedback:
    """造一条阅读反馈并提交。

    Args:
        session: 租户库会话。
        article_id: 文章主键。
        user_id: 反馈人主键（调用方负责命名空间唯一）。
        feedback: 反馈类型（`helpful` / `unhelpful`）。
        comment: 评论。

    Returns:
        SysHelpFeedback: 已落库的反馈行。
    """
    row = SysHelpFeedback(article_id=article_id, user_id=user_id, feedback=feedback, comment=comment)
    session.add(row)
    await session.commit()
    return row


async def create_action_anchor(
    session: DbSession,
    *,
    form_key: str,
    code: str,
    help_key: str | None = None,
) -> SysAction:
    """在平台库造一个带锚点的动作码（目标校验的正向探针）并提交。

    Args:
        session: 平台库会话。
        form_key: 表单标识（`sys_action` 上全局唯一，调用方负责命名空间唯一）。
        code: 动作码（同全局唯一）。
        help_key: 五段式锚点（None 时按动作码形态派生）。

    Returns:
        SysAction: 已落库的动作码行。
    """
    row = SysAction(
        form_key=form_key,
        code=code,
        name=code,
        status="enabled",
        help_key=action_help_key(code) if help_key is None else help_key,
    )
    session.add(row)
    await session.commit()
    return row


async def drop_action_anchor(session: DbSession, code: str) -> None:
    """硬删本用例造的动作码（只删自己的行，避免污染共享平台库的锚点清单）。

    Args:
        session: 平台库会话。
        code: 动作码。
    """
    rows = (await session.execute(select(SysAction).where(SysAction.code == code))).scalars().all()
    for row in rows:
        await session.delete(row)
    await session.commit()

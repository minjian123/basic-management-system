"""国际化域造数助手（只造数、不建表、不自建会话）。

隔离口径（《测试规范》§4 / `tests_support/README.md` R2）：

- **不建表、不建库、不删库**：`sys_i18n_locale` / `sys_i18n_message`（租户库）由初始化通道
  建好并播种平台默认清单与语言包，本模块只造用例自己的行；
- **只写自己的行**：语言标识由用例 `locale_code()` 派生（IETF 私有形态 `qab-a1b2c3`，命名空间
  hex 保证唯一），文案 key 由 `slug()` 点分派生；不改 `zh-CN` / `en-US` 种子行；
- **不造默认语言**：`is_default=True` 会触发「清其它行默认标记」的全局副作用（`clear_default`），
  在共享库上等于改他人数据——故本模块**不提供**该能力，默认语言相关分支一律操作种子行（被拒
  即无写入）或走仓储替身；
- **写入即提交**：服务侧另开事务读取，未提交的行它看不到。
"""

from __future__ import annotations

from bms_core.db.session import DbSession
from bms_core.models.platform.i18n import SysI18nLocale, SysI18nMessage

__all__ = ["seed_locale", "seed_message"]


async def seed_locale(
    session: DbSession,
    *,
    code: str,
    name: str | None = None,
    rtl: bool = False,
    status: str = "enabled",
    sort: int = 0,
    is_overridden: bool = True,
) -> SysI18nLocale:
    """造一条语言清单行（租户库）并提交（**恒非默认语言**）。

    Args:
        session: 租户库会话。
        code: 语言标识（IETF 形态，调用方负责命名空间唯一）。
        name: 语言名称（缺省取语言标识）。
        rtl: 是否从右到左。
        status: 状态（`enabled` / `disabled`）。
        sort: 排序（升序）。
        is_overridden: 是否覆盖态（`false` = 平台默认行）。

    Returns:
        SysI18nLocale: 已落库的语言行。
    """
    row = SysI18nLocale(
        code=code,
        name=name or code,
        rtl=rtl,
        status=status,
        is_default=False,
        sort=sort,
        is_overridden=is_overridden,
    )
    session.add(row)
    await session.commit()
    return row


async def seed_message(
    session: DbSession,
    *,
    msg_key: str,
    locale: str,
    value: str = "",
    remark: str | None = None,
    status: str = "enabled",
    is_overridden: bool = True,
) -> SysI18nMessage:
    """造一条语言包文案行（租户库）并提交。

    Args:
        session: 租户库会话。
        msg_key: 文案 key（点分小写，至少两段）。
        locale: 语言标识。
        value: 该语言文案（空白即视为缺失）。
        remark: 备注。
        status: 状态（`enabled` / `disabled`）。
        is_overridden: 是否覆盖态（`false` = 平台默认文案，删除保护 `44008` 只认它）。

    Returns:
        SysI18nMessage: 已落库的文案行。
    """
    row = SysI18nMessage(
        msg_key=msg_key,
        name=msg_key,
        locale=locale,
        value=value,
        remark=remark,
        status=status,
        is_overridden=is_overridden,
    )
    session.add(row)
    await session.commit()
    return row

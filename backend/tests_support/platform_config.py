"""系统参数域造数助手（只造数、不建表、不自建会话）。

隔离口径（《测试规范》§4 / `tests_support/README.md` R2）：

- **不建表、不建库、不删库**：`sys_config`（租户库）由初始化通道建好；平台默认参数由种子
  写入（`is_overridden=false`），本模块只造用例自己的行；
- **只写自己的行**：参数键由用例按「命名空间下划线形态 + 点分」派生（如 `w0ab_cfg.max_age`），
  不与种子键（`captcha.*` / `ai.*` 等）相撞；
- **写入即提交**：服务侧另开事务读取，未提交的行它看不到。

`is_overridden` 是**业务语义开关**（`false` = 平台默认值行，`true` = 租户覆盖或自建行），
故造数必须能显式指定：删除保护（`40506`）与重置幂等（未覆盖直接返回）两条分支都只认 `false`。
"""

from __future__ import annotations

from bms_core.config.models import SysConfig
from bms_core.db.session import DbSession

__all__ = ["seed_config"]


async def seed_config(
    session: DbSession,
    *,
    config_key: str,
    value: str = "",
    name: str | None = None,
    remark: str | None = None,
    status: str = "enabled",
    is_overridden: bool = True,
) -> SysConfig:
    """造一条系统参数行（租户库）并提交。

    Args:
        session: 租户库会话。
        config_key: 参数键（点分小写，调用方负责命名空间唯一）。
        value: 参数值（文本承载）。
        name: 参数名称（缺省取参数键）。
        remark: 备注。
        status: 状态（`enabled` / `disabled`）。
        is_overridden: 是否覆盖态（`false` = 平台默认值行）。

    Returns:
        SysConfig: 已落库的参数行。
    """
    row = SysConfig(
        config_key=config_key,
        value=value,
        name=name or config_key,
        remark=remark,
        status=status,
        is_overridden=is_overridden,
    )
    session.add(row)
    await session.commit()
    return row

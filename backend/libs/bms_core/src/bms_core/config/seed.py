"""系统参数平台默认种子：向租户库幂等写入平台默认参数（含验证码场景策略键）。

- **唯一源**：参数清单在 `deploy/initdata/tenant/platform/seed-config.toml`（16-1 第三批起），
  本模块只加载它供重置与快照接口使用；不得在代码里维护第二份参数表。
- **幂等与升级**：执行器按 `code` 判存——缺失则插入；存在且 `is_overridden=false` 则按清单刷新
  `value` / `remark`（平台默认随发版演进可下发到未覆盖租户）；**已覆盖行（`is_overridden=true`）
  由数据文件的行级条件 `update_when` 整行跳过，永不覆盖**。
- 可重复执行（`ops/seed_config.py` 与租户开通编排共用）。
- 平台默认来源：概要 10 §6.3、《验证码与账号治理》需求 03-8、会话 / 文件 / AI 开关与菜单 / 角色域键；
  键名点分小写（《命名规范》）。
- 缺省回落：消费方以代码默认表兜底；本种子只投放「平台默认值」供按租户覆盖。
"""

from dataclasses import dataclass

from sqlalchemy import func, select

from bms_core.config.models import SysConfig
from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.exceptions import ConfigError
from bms_core.core.logging import get_logger
from bms_core.core.objects import BaseValueObject
from bms_core.db.sync import DbSession
from bms_core.seed.datafile import DataFileError, data_seed_path, load_data_file

__all__ = ["DEFAULT_FILE_WHITELIST", "PLATFORM_CONFIG_DEFAULTS", "SeedConfig", "seed_configs"]

_LOGGER = get_logger("bms")

SEED_CONFIG_DATA_FILE = "tenant/platform/seed-config.toml"
"""参数默认值数据文件（相对 `deploy/initdata/`）。"""

SEED_CONFIG_POLICY = "correct"
"""参数种子的幂等口径（命中即校正，已覆盖行由行级条件跳过）。"""

SEED_CONFIG_PRESERVE: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList(
    ("form_key", "name", "status", "is_overridden")
)
"""参数种子的保留列（运营可改、平台默认不覆盖）。"""


@dataclass(frozen=True)
class SeedConfig(BaseValueObject):
    """平台默认参数项。"""

    config_key: str
    value: str
    remark: str = ""


def _load_config_defaults() -> ConcurrentStableList[SeedConfig]:
    """从数据文件加载平台默认参数（导入期一次；数据文件缺失即拒启）。

    Returns:
        ConcurrentStableList[SeedConfig]: 参数默认项（文件顺序）。

    Raises:
        ConfigError: 数据文件缺失 / 非法，或目标表 / 参数键不合法。
    """
    try:
        package = load_data_file(data_seed_path(SEED_CONFIG_DATA_FILE))
    except DataFileError as exc:
        raise ConfigError(f"系统参数数据文件非法：{exc}") from exc
    defaults: ConcurrentStableList[SeedConfig] = ConcurrentStableList()
    for row in package.rows:
        if row.table != "sys_config":
            raise ConfigError(f"系统参数数据文件目标表非法：{row.table}（应为 sys_config）")
        config_key = str(row.key.get("code") or "").strip()
        if not config_key:
            raise ConfigError("系统参数数据文件缺少参数键（key.code）")
        defaults.add(
            SeedConfig(
                config_key=config_key,
                value=str(row.values.get("value") or ""),
                remark=str(row.values.get("remark") or ""),
            )
        )
    return defaults


PLATFORM_CONFIG_DEFAULTS: ConcurrentStableList[SeedConfig] = _load_config_defaults()
"""平台默认参数项（唯一来源：`seed-config.toml`；后续模块键顺延追加）。"""

DEFAULT_FILE_WHITELIST = next(
    item.value for item in PLATFORM_CONFIG_DEFAULTS if item.config_key == "file.upload.whitelist"
)
"""文件上传类型白名单缺省值（与数据文件 `file.upload.whitelist` 同源；文件域代码默认回落）。"""


async def seed_configs(session: DbSession) -> int:
    """幂等写入平台默认参数（返回新增行数；未覆盖行按清单刷新，已覆盖行不动）。

    本函数是**初始化通道的薄封装**：按同一数据文件调用通用执行器，并在内部提交
    （测试库初始化 / 租户开通的既有调用方依赖提交语义）；编排路径直接走执行器、不经过本函数。

    Args:
        session: 租户库会话（异步会话或同步门面；调用方负责引擎与租户）。

    Returns:
        int: 新增行数（刷新条数只记日志，不改变返回值语义）。
    """
    from bms_core.seed.executor import run_data_package

    keys = ConcurrentStableList(item.config_key for item in PLATFORM_CONFIG_DEFAULTS)
    before = await _count_existing(session, keys)
    await run_data_package(
        session,
        data_file=SEED_CONFIG_DATA_FILE,
        policy=SEED_CONFIG_POLICY,
        preserve=SEED_CONFIG_PRESERVE,
    )
    after = await _count_existing(session, keys)
    await session.commit()
    created = max(after - before, 0)
    if after > before:
        _LOGGER.info("config_platform_default_created", count=created)
    return created


async def _count_existing(session: DbSession, keys: ConcurrentStableList[str]) -> int:
    """统计参数键当前的活跃行数（用于返回新增行数）。

    Args:
        session: 租户库会话。
        keys: 参数键清单。

    Returns:
        int: 活跃行数。
    """
    statement = (
        select(func.count())
        .select_from(SysConfig)
        .where(SysConfig.config_key.in_(keys), SysConfig.deleted_at.is_(None))
    )
    return int((await session.execute(statement)).scalar_one())

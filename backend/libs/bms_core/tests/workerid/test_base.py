"""WorkerId 注册契约（Kiwi 2740）：键口径、持有者令牌、就绪校验与生效落地。

为什么钉住：雪花 ID 的 40 位机器段只能靠「进程独占一个号」保证唯一。三件事必须钉死：
① 键口径（`{前缀}:{环境}:{单元}:worker_id:v2:{号}`）——环境 / 单元段错位会让两套部署互相抢号；
② 持有者令牌（`服务|主机|进程|uuid`）——释放时比对令牌，迟到释放不会误删别人的租约；
③ 就绪校验——生产环境仍为 0 必须**拒启**（多进程同时从 0 起号会撞 ID），非生产允许 0。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList
from bms_core.core.config import Settings
from bms_core.core.exceptions import ConfigError
from bms_core.testing.case import UnitCase
from bms_core.workerid.base import (
    SOURCE_CONFIG,
    SOURCE_FALLBACK,
    SOURCE_NONE,
    SOURCE_REGISTRY,
    WORKER_ID_PLUGIN_KEY,
    WORKER_ID_POOL_MAX,
    WORKER_ID_POOL_MIN,
    BaseWorkerIdRegistry,
    build_holder_token,
    build_worker_id_key,
    build_worker_id_prefix,
    worker_id_unit,
)

pytestmark = pytest.mark.kiwi_id(2740)


def _settings(**sections: object) -> Settings:
    """构造一份测试配置（缺省：dev / platform / unit1 / 未取号）。

    Args:
        **sections: 按配置分区覆盖（`app` / `redis` / `worker_id`）。

    Returns:
        Settings: 应用配置。
    """
    payload: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "app": {"env": "dev", "service": "platform", "unit": "unit1", "worker_id": 0},
            "redis": {"key_prefix": "bms"},
            "worker_id": {"enabled": True, "provider": "redis"},
        }
    )
    payload.update(sections)
    return Settings.model_validate(dict(payload))


class _RecordingRegistry(BaseWorkerIdRegistry):
    """记录取号 / 释放次数的端口实现（验证生命周期转调）。"""

    def __init__(self, settings: Settings) -> None:
        """初始化。

        Args:
            settings: 应用配置。
        """
        super().__init__(settings)
        self.calls: ConcurrentStableFrozenList[str] = ConcurrentStableFrozenList()

    def acquire(self) -> None:
        """记录取号。"""
        self.calls = ConcurrentStableFrozenList([*self.calls, "acquire"])

    def release(self) -> None:
        """记录释放。"""
        self.calls = ConcurrentStableFrozenList([*self.calls, "release"])


class TestConstants(UnitCase):
    """常量口径。"""

    async def test_pool_and_sources(self) -> None:
        """号池 `1 ~ 2^40-1`（0 保留为未注册哨兵）；四种来源标注取值固定。"""
        assert (WORKER_ID_POOL_MIN, WORKER_ID_POOL_MAX) == (1, 2**40 - 1)
        assert (SOURCE_REGISTRY, SOURCE_CONFIG, SOURCE_FALLBACK, SOURCE_NONE) == ("registry", "config", "fallback", "")
        assert WORKER_ID_PLUGIN_KEY == "worker_id_registry"


class TestKeyShape(UnitCase):
    """键与令牌形态。"""

    async def test_unit_falls_back_to_service_then_default(self) -> None:
        """单元段：`[app].unit` → `[app].service` → `default`。"""
        assert worker_id_unit(_settings()) == "unit1"
        assert worker_id_unit(_settings(app={"unit": "", "service": "txn"})) == "txn"
        assert worker_id_unit(_settings(app={"unit": "", "service": ""})) == "default"

    async def test_prefix_and_key(self) -> None:
        """键前缀含环境与单元段；号追加在后（`v2` 版本段保证新旧口径不混）。"""
        # CI 注入 `BMS_ENV=test` 时生效环境优先于入参 `[app].env`；本用例固定验证 dev 口径。
        self.monkeypatch.setenv("BMS_ENV", "dev")
        settings = _settings()

        assert build_worker_id_prefix(settings) == "bms:dev:unit1:worker_id:v2:"
        assert build_worker_id_key(settings, 7) == "bms:dev:unit1:worker_id:v2:7"

    async def test_holder_token_shape_and_uniqueness(self) -> None:
        """令牌为 `服务|主机|进程|uuid`，两次生成必不同（同进程重占号也算新持有者）。"""
        settings = _settings()
        first = build_holder_token(settings)

        assert first.count("|") == 3
        assert first.startswith("platform|")
        assert build_holder_token(settings) != first


class TestPort(UnitCase):
    """端口：标识、初始状态、就绪校验与生效落地。"""

    async def test_identity_and_initial_state(self) -> None:
        """初始未取号：号为 0、来源为空、无持有键。"""
        registry = _RecordingRegistry(_settings())

        assert (registry.worker_id, registry.source, registry.key_name) == (0, "", None)
        assert BaseWorkerIdRegistry.plugin_key == WORKER_ID_PLUGIN_KEY

    async def test_production_without_id_refuses_to_start(self) -> None:
        """生产环境仍为 0 即拒启（多进程同号会撞雪花 ID）。"""
        self.monkeypatch.setenv("BMS_ENV", "prod")

        with pytest.raises(ConfigError, match="生产环境未能分配 WorkerId"):
            _RecordingRegistry(_settings(app={"env": "prod"})).assert_ready()

    async def test_production_with_id_or_non_production_passes(self) -> None:
        """生产已取号放行；非生产不校验。"""
        prod = _RecordingRegistry(_settings(app={"env": "prod"}))
        prod._apply(5, SOURCE_REGISTRY, None)  # pyright: ignore[reportPrivateUsage]
        prod.assert_ready()

        _RecordingRegistry(_settings()).assert_ready()

    async def test_apply_records_three_fields(self) -> None:
        """生效落地同时记录号 / 来源 / 持有键。"""
        registry = _RecordingRegistry(_settings())

        registry._apply(9, SOURCE_CONFIG, "bms:dev:unit1:worker_id:v2:9")  # pyright: ignore[reportPrivateUsage]

        assert (registry.worker_id, registry.source, registry.key_name) == (
            9,
            SOURCE_CONFIG,
            "bms:dev:unit1:worker_id:v2:9",
        )

    async def test_lifecycle_delegates_to_acquire_and_release(self) -> None:
        """插件生命周期：`setup` 即取号、`aclose` 即释放（应用内不需另写一套）。"""
        registry = _RecordingRegistry(_settings())

        await registry.setup()
        await registry.aclose()

        assert list(registry.calls) == ["acquire", "release"]

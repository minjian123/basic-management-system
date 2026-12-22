"""WorkerId 旁路实现（Kiwi 2741）：直接用配置值、无租约。

为什么钉住：单测公共夹具与「应急旁路」都装它。语义必须是「采用 `[app].worker_id` 并停下」——
它若去连 Redis，单测会因外部依赖变成慢测；它若在幂等调用时反复 reconfigure，
同一进程的 ID 生成器会被来回改号。生产环境仍为 0 时与启用态同一判据：拒启。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.config import Settings
from bms_core.core.exceptions import ConfigError
from bms_core.testing.case import UnitCase
from bms_core.workerid.base import SOURCE_CONFIG, SOURCE_NONE, BaseWorkerIdRegistry
from bms_core.workerid.null import NullWorkerIdRegistry

pytestmark = pytest.mark.kiwi_id(2741)


def _settings(**app: object) -> Settings:
    """构造配置（缺省 dev / 未配置号）。

    Args:
        **app: `[app]` 段覆盖项。

    Returns:
        Settings: 应用配置。
    """
    values: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {"env": "dev", "service": "platform", "worker_id": 0}
    )
    values.update(app)
    return Settings.model_validate({"app": dict(values)})


class TestNullRegistry(UnitCase):
    """旁路实现的取号 / 释放 / 就绪。"""

    async def setup_layer(self) -> None:
        """旁路取号同样重设进程级雪花生成器 WorkerId；用例结束由 `monkeypatch` 恢复快照值。"""
        await super().setup_layer()
        from bms_core.core.id import id_generator

        self.monkeypatch.setattr(id_generator, "_worker_id", id_generator._worker_id)  # pyright: ignore[reportPrivateUsage]

    async def test_acquire_uses_configured_value(self) -> None:
        """直接采用 `[app].worker_id`，来源标 `config`、不持有租约键。"""
        registry = NullWorkerIdRegistry(_settings(worker_id=6))

        registry.acquire()

        assert (registry.worker_id, registry.source, registry.key_name) == (6, SOURCE_CONFIG, None)
        assert isinstance(registry, BaseWorkerIdRegistry)

    async def test_acquire_is_idempotent(self) -> None:
        """重复取号不再改动（避免反复 reconfigure 生成器）。"""
        registry = NullWorkerIdRegistry(_settings(worker_id=6))
        registry.acquire()

        registry._apply(1, SOURCE_CONFIG, None)  # pyright: ignore[reportPrivateUsage]
        registry.acquire()

        assert registry.worker_id == 1

    async def test_release_clears_source(self) -> None:
        """释放只清来源标记（无租约可删），号保留供排障查看。"""
        registry = NullWorkerIdRegistry(_settings(worker_id=6))
        registry.acquire()

        registry.release()

        assert registry.source == SOURCE_NONE
        assert registry.worker_id == 6

    async def test_production_without_id_refuses_to_start(self) -> None:
        """生产环境且仍未取到号即拒启（与启用态同一判据）。"""
        self.monkeypatch.setenv("BMS_ENV", "prod")

        with pytest.raises(ConfigError):
            NullWorkerIdRegistry(_settings(env="prod")).assert_ready()

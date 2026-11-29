"""任务占位实现（Kiwi 2886）。

为什么钉住：占位任务的作用是「让未接调度器的部署仍能解析到任务实现而不拒启」。
它必须固定任务名 `null_task`、执行体空操作返回 None——若占位实现真去做事（或抛错），
未接入真实调度器的环境会在装配成功后立刻产生副作用或错误日志。
"""

from __future__ import annotations

import pytest

from bms_core.core.capability import BaseNullObject
from bms_core.tasks.null import NullTask
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2886)


class TestNullTask(UnitCase):
    """占位任务：名称固定、执行体空操作。"""

    def test_name_is_fixed(self) -> None:
        """任务名固定 `null_task`（与 `sys_task.name` 口径一致）。"""
        assert NullTask().name == "null_task"

    def test_run_is_noop(self) -> None:
        """执行体忽略入参并返回 None（不产生副作用）。"""
        task = NullTask()

        assert task.run() is None
        assert task.run(1, "two", key="value") is None

    def test_is_null_object(self) -> None:
        """标记为占位实现（启动校验与清单可见）。"""
        assert isinstance(NullTask(), BaseNullObject)

    def test_keeps_contract_keys(self) -> None:
        """保留能力域键、实现名与缺省队列（不得另起插件键绕开装配）。"""
        task = NullTask()

        assert (task.key, task.plugin_key, task.plugin_name) == ("task", "task", "null")
        assert task.queue == "default"

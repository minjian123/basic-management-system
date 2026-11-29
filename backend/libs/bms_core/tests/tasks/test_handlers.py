"""任务执行体白名单登记与解析（Kiwi 2882）。

为什么钉住：任务定义是**库里可编辑**的数据，执行体路径若不设白名单，一条 `sys_task` 记录就能让
调度器导入并执行任意代码路径。白名单判定必须在「不导入模块」的前提下完成（创建 / 更新接口就用它），
且前缀比对要防撞名（`bms_core.tasks.builtinx` 不得被 `bms_core.tasks.builtin` 前缀放行）。
"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.exceptions import TaskHandlerNotRegisteredError
from bms_core.tasks.builtin import BUILTIN_TASK_SPECS
from bms_core.tasks.handlers import builtin_handlers, is_allowed_handler, resolve_handler
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2882)

_PREFIXES: ConcurrentStableList[str] = ConcurrentStableList(["bms_core.tasks.builtin"])
"""内置执行体允许前缀（与配置缺省一致）。"""


class TestBuiltinHandlers(UnitCase):
    """内置执行体注册表：任务代码 → 点分路径。"""

    def test_covers_every_builtin_spec(self) -> None:
        """清单里的每条内置任务都有对应执行体路径。"""
        handlers = builtin_handlers()

        assert len(handlers) == len(BUILTIN_TASK_SPECS)
        assert handlers.get("cleanup_orphan_parts") == "bms_core.tasks.builtin:run_cleanup_orphan_parts"

    def test_returns_insertion_ordered_copy(self) -> None:
        """返回插入序映射（与清单顺序一致，便于对账）。"""
        handlers = builtin_handlers()

        assert list(handlers.keys()) == [spec.code for spec in BUILTIN_TASK_SPECS]


class TestIsAllowedHandler(UnitCase):
    """静态白名单判定：不导入模块。"""

    def test_exact_module_matches(self) -> None:
        """模块名与允许前缀完全相等算命中。"""
        assert is_allowed_handler("bms_core.tasks.builtin:run", _PREFIXES) is True

    def test_submodule_matches(self) -> None:
        """子模块（前缀 + 点）算命中。"""
        assert is_allowed_handler("bms_core.tasks.builtin.extra:run", _PREFIXES) is True

    def test_lookalike_prefix_is_rejected(self) -> None:
        """撞名模块（前缀后无点）不得放行。"""
        assert is_allowed_handler("bms_core.tasks.builtinx:run", _PREFIXES) is False

    def test_other_module_is_rejected(self) -> None:
        """白名单外模块一律拒绝。"""
        assert is_allowed_handler("os:system", _PREFIXES) is False

    def test_malformed_path_is_rejected(self) -> None:
        """缺分隔符 / 缺模块 / 缺属性 / 多分隔符 / 模块名含非法字符都判 False。"""
        for path in ("module", ":attr", "module:", "m:a:b", "m-1:a"):
            assert is_allowed_handler(path, _PREFIXES) is False

    def test_empty_prefix_list_rejects_everything(self) -> None:
        """前缀清单为空时不放行任何执行体（未配置即全禁）。"""
        assert is_allowed_handler("bms_core.tasks.builtin:run", ConcurrentStableList()) is False


class TestResolveHandler(UnitCase):
    """解析执行体：白名单 → 导入 → 可调用校验。"""

    def test_resolves_builtin_handler(self) -> None:
        """内置执行体解析为可调用对象（与清单同源）。"""
        resolved = resolve_handler("bms_core.tasks.builtin:run_cleanup_orphan_parts", _PREFIXES)

        assert callable(resolved)

    def test_rejects_handler_outside_whitelist(self) -> None:
        """白名单外路径直接拒绝（不做导入尝试）。"""
        with pytest.raises(TaskHandlerNotRegisteredError) as exc:
            resolve_handler("os:system", _PREFIXES)

        self.assert_error(exc.value, code=70003, message="不在白名单内")

    def test_rejects_unimportable_module(self) -> None:
        """模块不可导入时转统一错误码（不泄露导入异常类型）。"""
        with pytest.raises(TaskHandlerNotRegisteredError) as exc:
            resolve_handler("bms_core.tasks.builtin.not_exist:run", _PREFIXES)

        self.assert_error(exc.value, code=70003, message="模块不可导入")

    def test_rejects_missing_attribute(self) -> None:
        """属性不存在时拒绝。"""
        with pytest.raises(TaskHandlerNotRegisteredError) as exc:
            resolve_handler("bms_core.tasks.builtin:not_a_handler", _PREFIXES)

        self.assert_error(exc.value, code=70003, message="不可调用")

    def test_rejects_non_callable_attribute(self) -> None:
        """属性存在但不可调用（常量表）时同样拒绝。"""
        with pytest.raises(TaskHandlerNotRegisteredError) as exc:
            resolve_handler("bms_core.tasks.builtin:BUILTIN_TASK_SPECS", _PREFIXES)

        self.assert_error(exc.value, code=70003, message="不可调用")

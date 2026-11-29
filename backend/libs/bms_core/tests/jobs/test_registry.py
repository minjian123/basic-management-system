"""作业处理器注册表与声明对账（Kiwi 2894）。

为什么钉住：注册表是「作业类型 → 代码」的唯一登记点，两处错了都会在运行期才暴露——
① 登记校验放宽（类型为空 / 与注册键不一致 / 重复登记）会让同一类型被两个实现争用，
   实际执行的是后注册的那个，排障时看代码完全对不上；
② 声明对账必须区分**阻断项**（声明有、代码无）与**告警项**（代码有、声明无）——前者拒启，
   后者只提示，若混为一谈则要么漏装实现、要么因一条告警拒启整个服务。
"""

from __future__ import annotations

import sys
from types import ModuleType
from typing import Any, cast

import pytest

from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.exceptions import JobHandlerNotRegisteredError, JobTypeNotRegisteredError
from bms_core.jobs.base import BaseJobHandler, JobContext, JobResult
from bms_core.jobs.registry import JobHandlerRegistry, resolve_handler_path
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2894)

_MODULE_NAME = "t59_demo_handlers"
"""用例注入的假模块名（只为让 `import_module` 命中，不落文件）。"""


class _DemoHandler(BaseJobHandler):
    """演示处理器（作业类型 `demo`）。"""

    auto_register = False
    job_type = "demo"

    async def run(self, ctx: JobContext) -> JobResult:
        """执行体（本文件不真正执行）。"""
        del ctx
        return JobResult.success()


class _OtherHandler(BaseJobHandler):
    """另一个处理器（作业类型 `other`）。"""

    auto_register = False
    job_type = "other"

    async def run(self, ctx: JobContext) -> JobResult:
        """执行体（本文件不真正执行）。"""
        del ctx
        return JobResult.success()


def _install_module(*, attr: object = "", name: str = "demo_handler") -> ModuleType:
    """构造并注入假模块（`sys.modules` 命中即视为可导入）。

    Args:
        attr: 模块属性值（默认处理器实例）。
        name: 属性名。

    Returns:
        ModuleType: 已注入的模块。
    """
    module = ModuleType(_MODULE_NAME)
    setattr(module, name, _DemoHandler() if attr == "" else attr)
    return module


class TestRegister(UnitCase):
    """登记校验：空类型、非基类、键不一致、重复登记。"""

    def test_register_and_get(self) -> None:
        """登记后可取回同一实例。"""
        registry = JobHandlerRegistry()
        handler = _DemoHandler()

        registry.register("demo", handler)

        assert registry.get("demo") is handler
        assert registry.has("demo") is True
        assert registry.has("other") is False

    def test_empty_job_type_is_rejected(self) -> None:
        """作业类型为空即拒绝。"""
        with pytest.raises(JobHandlerNotRegisteredError) as exc:
            JobHandlerRegistry().register("", _DemoHandler())

        self.assert_error(exc.value, code=71006, message="作业类型不得为空")

    def test_non_handler_is_rejected(self) -> None:
        """未继承处理器基类的对象被拒绝。"""
        with pytest.raises(JobHandlerNotRegisteredError) as exc:
            JobHandlerRegistry().register("demo", cast("Any", object()))

        self.assert_error(exc.value, code=71006, message="未继承 BaseJobHandler")

    def test_job_type_mismatch_is_rejected(self) -> None:
        """处理器声明的类型与注册键不一致即拒绝。"""
        with pytest.raises(JobHandlerNotRegisteredError) as exc:
            JobHandlerRegistry().register("other", _DemoHandler())

        self.assert_error(exc.value, code=71006, message="不一致")

    def test_same_instance_reregister_is_idempotent(self) -> None:
        """同一实例重复登记幂等（装配期多次装载不报错）。"""
        registry = JobHandlerRegistry()
        handler = _DemoHandler()

        registry.register("demo", handler)
        registry.register("demo", handler)

        assert registry.get("demo") is handler

    def test_different_instance_for_same_type_is_rejected(self) -> None:
        """同类型换一个实现即拒绝（不允许静默覆盖）。"""
        registry = JobHandlerRegistry()
        registry.register("demo", _DemoHandler())

        with pytest.raises(JobHandlerNotRegisteredError) as exc:
            registry.register("demo", _DemoHandler())

        self.assert_error(exc.value, code=71006, message="重复登记")

    def test_load_registers_all(self) -> None:
        """批量装载按映射逐条登记。"""
        registry = JobHandlerRegistry()

        registry.load(ConcurrentStableDict({"demo": _DemoHandler(), "other": _OtherHandler()}))

        assert list(registry.job_types()) == ["demo", "other"]


class TestLookup(UnitCase):
    """查询与副本：未注册报错、副本不被外部改坏。"""

    def test_missing_type_is_rejected(self) -> None:
        """未注册类型取值报 71002。"""
        with pytest.raises(JobTypeNotRegisteredError) as exc:
            JobHandlerRegistry().get("demo")

        self.assert_error(exc.value, code=71002, message="未在本服务注册")

    def test_handlers_returns_copy(self) -> None:
        """映射副本不影响内部登记（防消费方就地改写）。"""
        registry = JobHandlerRegistry()
        registry.register("demo", _DemoHandler())

        snapshot = registry.handlers()
        snapshot.set("other", _OtherHandler())

        assert registry.has("other") is False
        assert snapshot.get("demo") is not None


class TestReconcile(UnitCase):
    """声明对账：阻断项与告警项分开。"""

    def test_missing_code_is_error(self) -> None:
        """声明存在但代码侧缺失 → 阻断项。"""
        registry = JobHandlerRegistry()

        errors, warnings = registry.reconcile(ConcurrentStableDict({"demo": "m:X"}))

        assert any("handler 缺失" in item for item in errors)
        assert not warnings

    def test_path_mismatch_is_error(self) -> None:
        """声明路径与代码侧不一致 → 阻断项。"""
        registry = JobHandlerRegistry()
        registry.register("demo", _DemoHandler())

        errors, _ = registry.reconcile(ConcurrentStableDict({"demo": "wrong.module:Wrong"}))

        assert any("路径与代码侧不一致" in item for item in errors)

    def test_path_match_passes(self) -> None:
        """声明路径与代码侧一致（或为空）时无阻断项。"""
        registry = JobHandlerRegistry()
        registry.register("demo", _DemoHandler())
        actual = f"{type(_DemoHandler()).__module__}:{type(_DemoHandler()).__qualname__}"

        errors, warnings = registry.reconcile(ConcurrentStableDict({"demo": actual}))

        assert not errors
        assert not warnings

    def test_undeclared_code_is_warning(self) -> None:
        """代码侧有、声明里没有 → 告警项（不阻断启动，CI 兜底）。"""
        registry = JobHandlerRegistry()
        registry.register("demo", _DemoHandler())

        errors, warnings = registry.reconcile(ConcurrentStableDict())

        assert not errors
        assert any("未在清单声明" in item for item in warnings)


class TestResolvePath(UnitCase):
    """按声明路径解析处理器：格式、导入、实例化与类型校验。"""

    def test_returns_existing_instance(self) -> None:
        """模块属性已是处理器实例时直接返回。"""
        self.monkeypatch.setitem(sys.modules, _MODULE_NAME, _install_module())

        resolved = resolve_handler_path(f"{_MODULE_NAME}:demo_handler")

        assert isinstance(resolved, _DemoHandler)

    def test_instantiates_handler_class(self) -> None:
        """模块属性是处理器类时实例化后返回。"""
        self.monkeypatch.setitem(sys.modules, _MODULE_NAME, _install_module(attr=_DemoHandler))

        resolved = resolve_handler_path(f"{_MODULE_NAME}:demo_handler")

        assert isinstance(resolved, _DemoHandler)

    def test_malformed_path_is_rejected(self) -> None:
        """缺分隔符 / 缺模块 / 多分隔符都拒绝。"""
        for path in ("module", ":attr", "m:a:b"):
            with pytest.raises(JobHandlerNotRegisteredError) as exc:
                resolve_handler_path(path)

            self.assert_error(exc.value, code=71006, message="module:attr")

    def test_unimportable_module_is_rejected(self) -> None:
        """模块不可导入时转统一错误码。"""
        with pytest.raises(JobHandlerNotRegisteredError) as exc:
            resolve_handler_path("bms_core.jobs.not_exist_59:handler")

        self.assert_error(exc.value, code=71006, message="模块不可导入")

    def test_missing_attribute_is_rejected(self) -> None:
        """属性不存在时拒绝。"""
        self.monkeypatch.setitem(sys.modules, _MODULE_NAME, _install_module())

        with pytest.raises(JobHandlerNotRegisteredError) as exc:
            resolve_handler_path(f"{_MODULE_NAME}:not_exists")

        self.assert_error(exc.value, code=71006, message="属性不存在")

    def test_non_callable_attribute_is_rejected(self) -> None:
        """属性存在但不可调用（常量）时拒绝。"""
        self.monkeypatch.setitem(sys.modules, _MODULE_NAME, _install_module(attr=42))

        with pytest.raises(JobHandlerNotRegisteredError) as exc:
            resolve_handler_path(f"{_MODULE_NAME}:demo_handler")

        self.assert_error(exc.value, code=71006, message="不可调用")

    def test_constructor_failure_is_rejected(self) -> None:
        """实例化抛错时转统一错误码（不泄露原始异常类型）。"""
        module = _install_module()

        class _Broken(BaseJobHandler):
            auto_register = False
            job_type = "broken"

            def __init__(self) -> None:
                raise RuntimeError("boom")

            async def run(self, ctx: JobContext) -> JobResult:
                del ctx
                return JobResult.success()

        setattr(module, "broken", _Broken)  # noqa: B010 - 动态模块需要按名挂属性
        self.monkeypatch.setitem(sys.modules, _MODULE_NAME, module)

        with pytest.raises(JobHandlerNotRegisteredError) as exc:
            resolve_handler_path(f"{_MODULE_NAME}:broken")

        self.assert_error(exc.value, code=71006, message="无法实例化")

    def test_wrong_base_class_is_rejected(self) -> None:
        """可调用但实例不是处理器基类时拒绝。"""
        self.monkeypatch.setitem(sys.modules, _MODULE_NAME, _install_module(attr=dict))

        with pytest.raises(JobHandlerNotRegisteredError) as exc:
            resolve_handler_path(f"{_MODULE_NAME}:demo_handler")

        self.assert_error(exc.value, code=71006, message="未继承 BaseJobHandler")

    def test_from_declarations_builds_registry(self) -> None:
        """按声明清单一次性构造注册表。"""
        self.monkeypatch.setitem(sys.modules, _MODULE_NAME, _install_module())

        registry = JobHandlerRegistry.from_declarations([("demo", f"{_MODULE_NAME}:demo_handler")])

        assert registry.has("demo") is True

"""测试结构护栏（Kiwi 2580）：继承链、夹具边界、唯一驱动——**静态**扫全仓测试树。

为什么要有它：测试基类体系的价值在「结构可审计」，而结构一旦没人查，就会退回
「裸函数 + 自造夹具」。本文件是《[测试基类治理台账](bms文档/设计/基类体系/测试基类治理台账.md)》
§4 两项待办的落地：**用例继承自检**与**驱动唯一性断言**，另加夹具边界与「服务不得直连能力层」。

判定全部走 `ast`（不导入被测文件），因此对语法错误之外的任何写法都成立；违规一次列全，
不在第一个违规处停下——修的时候一轮改完。
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest

from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenSet,
    ConcurrentStableList,
    ConcurrentStableSet,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2580)

_BACKEND = Path(__file__).resolve().parents[4]
"""`backend/` 目录（本文件位于 `backend/libs/bms_core/tests/testing/`）。"""

_CASE_MODULE = _BACKEND / "libs" / "bms_core" / "src" / "bms_core" / "testing" / "case.py"
"""根系与能力层的唯一落点（`asyncSetUp` 全仓只在这里定义）。"""

_CAPABILITY_BASES = ConcurrentStableFrozenSet({"Case", "UnitCase", "DbCase", "ApiCase", "FlowCase"})
"""能力层类名：基座用例可直接继承，服务用例只能经服务中间层间接继承。"""

_TESTS_SUPPORT_CASE_MODULES = (
    _BACKEND / "tests_support" / "cases.py",
    _BACKEND / "tests_support" / "service_cases.py",
)
"""服务中间层落点（服务用例必须从这里的类派生）。

两簇分文件（第 78 批拍板）：`cases.py` 承载 platform 的十二个中间层类，`service_cases.py` 承载
其余服务（search / ai / report / file / tenant / notification / identity）的中间层类——`cases.py`
已 1,300+ 行，继续堆会让两簇关注点混在一起。护栏取两处并集，判定口径不变。
"""

_SERVICE_TESTS_ROOTS = ("services",)
"""服务侧测试根（相对 `backend/`）：不得直接继承能力层。"""

_FIXTURE_DECORATORS = ConcurrentStableFrozenSet({"pytest.fixture", "pytest_asyncio.fixture"})
"""用例文件里禁止出现的夹具声明（业务资源只在基类）。"""

_DRIVER = "case_lifecycle"
"""全仓唯一的驱动夹具名。"""


_SKIP_DIRS = frozenset({"__pycache__", "node_modules", "tmp", "build", "dist"})
"""不参与扫描的目录名（缓存目录按「点开头」统一跳过）。"""


def _iter_python_files(root: Path, *, name_glob: str) -> ConcurrentStableList[Path]:
    """递归列出符合条件的源码文件（跳过缓存、临时目录与虚拟环境）。"""
    files: ConcurrentStableList[Path] = ConcurrentStableList()
    for path in sorted(root.rglob(name_glob)):
        if any(part.startswith(".") or part in _SKIP_DIRS for part in path.relative_to(root).parts):
            continue
        files.append(path)
    return files


def _parse(path: Path) -> ast.Module:
    """解析源码（UTF-8；语法错误按用例失败处理，由 pytest 报出文件与行）。"""
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _decorator_name(node: ast.expr) -> str:
    """取装饰器的点分名（`pytest.fixture(...)` → `pytest.fixture`）。"""
    target = node.func if isinstance(node, ast.Call) else node
    if isinstance(target, ast.Attribute):
        parts: ConcurrentStableList[str] = ConcurrentStableList([target.attr])
        current: ast.expr = target.value
        while isinstance(current, ast.Attribute):
            parts.append(current.attr)
            current = current.value
        if isinstance(current, ast.Name):
            parts.append(current.id)
        return ".".join(reversed(parts))
    if isinstance(target, ast.Name):
        return target.id
    return ""


def _class_names(tree: ast.Module) -> ConcurrentStableDict[str, ConcurrentStableList[str]]:
    """本模块内「类名 → 直接基类名」映射（只取最后一段，够用于继承链回溯）。"""
    mapping: ConcurrentStableDict[str, ConcurrentStableList[str]] = ConcurrentStableDict()
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            mapping[node.name] = ConcurrentStableList(
                base.attr if isinstance(base, ast.Attribute) else base.id
                for base in node.bases
                if isinstance(base, (ast.Attribute, ast.Name))
            )
    return mapping


def _reaches_case(
    name: str,
    local: ConcurrentStableDict[str, ConcurrentStableList[str]],
    known: ConcurrentStableFrozenSet[str],
) -> bool:
    """类名沿本模块继承链是否最终落到 `known` 中的某个基类（含自身）。"""
    seen: ConcurrentStableSet[str] = ConcurrentStableSet()
    pending: ConcurrentStableList[str] = ConcurrentStableList([name])
    while pending:
        current = pending.pop()
        if current in known:
            return True
        if current in seen:
            continue
        seen.add(current)
        pending.update(local.get(current, ConcurrentStableList()))
    return False


def _module_level_tests(tree: ast.Module) -> ConcurrentStableList[str]:
    """模块级（非类内）`test_*` 函数名。"""
    names: ConcurrentStableList[str] = ConcurrentStableList()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
            names.append(node.name)
    return names


def _fixture_functions(tree: ast.Module) -> ConcurrentStableList[str]:
    """声明了 pytest 夹具的函数名（模块级与类内都算）。"""
    names: ConcurrentStableList[str] = ConcurrentStableList()
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if any(_decorator_name(item) in _FIXTURE_DECORATORS for item in node.decorator_list):
            names.append(node.name)
    return names


def _reset_methods(tree: ast.Module) -> ConcurrentStableList[str]:
    """自定义生命周期方法的函数名（全仓只允许 `case.py` 里那一份）。"""
    names: ConcurrentStableList[str] = ConcurrentStableList()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in ("asyncSetUp", "asyncTearDown"):
            names.append(node.name)
    return names


def _test_classes(tree: ast.Module) -> ConcurrentStableList[str]:
    """用例类名（`Test*`）。"""
    return ConcurrentStableList(
        node.name for node in tree.body if isinstance(node, ast.ClassDef) and node.name.startswith("Test")
    )


def _direct_bases(tree: ast.Module, class_name: str) -> ConcurrentStableList[str]:
    """取某用例类的直接基类名。"""
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            return ConcurrentStableList(
                base.attr if isinstance(base, ast.Attribute) else base.id
                for base in node.bases
                if isinstance(base, (ast.Attribute, ast.Name))
            )
    return ConcurrentStableList()


def _is_service_test(path: Path) -> bool:
    """是否属于服务侧测试（`backend/services/<服务>/tests/...`）。"""
    relative = path.relative_to(_BACKEND)
    return bool(relative.parts) and relative.parts[0] in _SERVICE_TESTS_ROOTS


class TestCaseStructure(UnitCase):
    """全仓测试树的四条结构规则。"""

    async def test_no_bare_test_functions(self) -> None:
        """规则一：用例必须是基类方法——`test_*.py` 里不得有模块级 `test_*` 函数。"""
        violations: ConcurrentStableList[str] = ConcurrentStableList()
        for path in _iter_python_files(_BACKEND, name_glob="test_*.py"):
            for name in _module_level_tests(_parse(path)):
                violations.add(f"{path.relative_to(_BACKEND).as_posix()}::{name}")

        assert not violations, "裸函数用例（应改为继承 Case 的类方法）：\n" + "\n".join(violations)

    async def test_no_fixtures_in_case_files(self) -> None:
        """规则二：业务资源只在基类——`test_*.py` 不得声明任何 pytest 夹具。"""
        violations: ConcurrentStableList[str] = ConcurrentStableList()
        for path in _iter_python_files(_BACKEND, name_glob="test_*.py"):
            for name in _fixture_functions(_parse(path)):
                violations.add(f"{path.relative_to(_BACKEND).as_posix()}::{name}")

        assert not violations, "用例文件自带夹具（应上提到基类或服务中间层）：\n" + "\n".join(violations)

    async def test_lifecycle_is_defined_once(self) -> None:
        """规则三：驱动唯一性——`asyncSetUp` / `asyncTearDown` 全仓只有 `case.py` 一份。"""
        violations: ConcurrentStableList[str] = ConcurrentStableList()
        for path in _iter_python_files(_BACKEND, name_glob="*.py"):
            if path == _CASE_MODULE:
                continue
            for name in _reset_methods(_parse(path)):
                violations.add(f"{path.relative_to(_BACKEND).as_posix()}::{name}")

        assert not violations, "重复定义生命周期（只允许 case.py 一份）：\n" + "\n".join(violations)

        case_tree = _parse(_CASE_MODULE)
        assert sorted(_reset_methods(case_tree)) == ["asyncSetUp", "asyncTearDown"]

    async def test_every_case_class_inherits_chain(self) -> None:
        """规则四：每个 `Test*` 类都必须（沿本模块链）落到基类家族；服务侧不得直连能力层。"""
        middle: ConcurrentStableList[str] = ConcurrentStableList()
        for module in _TESTS_SUPPORT_CASE_MODULES:
            middle.update(_class_names(_parse(module)))
        known = ConcurrentStableFrozenSet(_CAPABILITY_BASES) | ConcurrentStableFrozenSet(middle)
        missing: ConcurrentStableList[str] = ConcurrentStableList()
        bypass: ConcurrentStableList[str] = ConcurrentStableList()
        for path in _iter_python_files(_BACKEND, name_glob="test_*.py"):
            tree = _parse(path)
            local = _class_names(tree)
            relative = path.relative_to(_BACKEND).as_posix()
            for class_name in _test_classes(tree):
                if not _reaches_case(class_name, local, known):
                    missing.add(f"{relative}::{class_name}")
                    continue
                if _is_service_test(path):
                    direct = _direct_bases(tree, class_name)
                    if any(base in _CAPABILITY_BASES for base in direct):
                        bypass.add(f"{relative}::{class_name}({', '.join(direct)})")

        assert not missing, "用例类未接入继承链（基类名不在能力层 / 服务中间层内）：\n" + "\n".join(missing)
        assert not bypass, "服务用例直连能力层（必须经 tests_support.cases 中间层）：\n" + "\n".join(bypass)

    async def test_driver_fixture_is_unique(self) -> None:
        """规则五：驱动唯一——`case_lifecycle` 只允许在基座插件里定义一份。"""
        plugin = _BACKEND / "libs" / "bms_core" / "src" / "bms_core" / "testing" / "plugin.py"
        definitions: ConcurrentStableList[str] = ConcurrentStableList()
        for path in _iter_python_files(_BACKEND, name_glob="*.py"):
            tree = _parse(path)
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == _DRIVER:
                    definitions.add(path.relative_to(_BACKEND).as_posix())

        assert tuple(definitions) == (plugin.relative_to(_BACKEND).as_posix(),)

    async def test_guard_itself_sees_the_tree(self) -> None:
        """自检：扫描确实覆盖到用例（防止路径算错后「零违规」假绿）。"""
        files = _iter_python_files(_BACKEND, name_glob="test_*.py")
        classes: Any = [name for path in files for name in _test_classes(_parse(path))]

        assert len(files) > 10
        assert len(classes) >= len(files)

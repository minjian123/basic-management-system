"""无声明降级扫描器判定（Kiwi 3039）。

为什么钉住：扫描器是「消费方不得自写降级」的唯一机器判据——漏判会让静默吞错的 except 长期存在，
误判会让正常兜底写法被迫加豁免，护栏随之失效。这里只对人造样本断言，结论不随他人代码变动。
"""

# pyright: reportPrivateUsage=false, reportUnknownMemberType=false

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from bms_core.collaboration.guard import fetch_python_files, find_undeclared_degradations
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3039)


def _write(directory: Path, name: str, source: str) -> Path:
    """写一份样本源码。

    Args:
        directory: 样本目录。
        name: 文件名。
        source: 源码文本。

    Returns:
        Path: 落盘路径。
    """
    path = directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(source).lstrip("\n"), encoding="utf-8", newline="\n")
    return path


class TestFetchPythonFiles(UnitCase):
    """扫描目标展开。"""

    def test_directory_recursion_is_sorted_and_files_kept(self) -> None:
        """目录递归取全部 `.py`（按路径排序），显式文件原样保留。"""
        directory = self.workdir / "scan"
        nested = _write(directory, "pkg/b.py", "X = 1\n")
        top = _write(directory, "a.py", "Y = 2\n")
        other = _write(self.workdir, "outside.py", "Z = 3\n")

        found = fetch_python_files([directory, top, other])

        assert list(found) == [top, nested, other]

    def test_same_path_twice_is_deduplicated(self) -> None:
        """同一路径重复给出只出现一次。"""
        path = _write(self.workdir, "dup.py", "X = 1\n")

        found = fetch_python_files([path, path])

        assert list(found) == [path]


class TestFindUndeclaredDegradations(UnitCase):
    """三类无声明降级写法与误判边界。"""

    def test_detects_except_pass(self) -> None:
        """处理器体只有 pass：失败被静默吞掉。"""
        path = _write(
            self.workdir,
            "pass_case.py",
            """
            def load():
                try:
                    return 1
                except ValueError:
                    pass
            """,
        )

        found = find_undeclared_degradations([path])

        assert list(found) == [f"{path}:5:except-pass"]

    @pytest.mark.parametrize("empty", ("[]", "()", "{}", "set()", "ConcurrentStableList()"))
    def test_detects_except_empty_return(self, empty: str) -> None:
        """处理器体直接返回空集合。"""
        path = _write(
            self.workdir,
            "empty_return.py",
            f"""
            def load():
                try:
                    return 1
                except ValueError:
                    return {empty}
            """,
        )

        found = find_undeclared_degradations([path])

        assert list(found) == [f"{path}:5:except-empty-return"]

    def test_detects_or_empty_fallback(self) -> None:
        """处理器体内 `x or <空集合>` 兜底。"""
        path = _write(
            self.workdir,
            "or_empty.py",
            """
            def load(cache):
                try:
                    return cache.get("k")
                except ValueError:
                    value = cache.get("fallback") or {}
                    return value
            """,
        )

        found = find_undeclared_degradations([path])

        assert list(found) == [f"{path}:5:except-or-empty"]

    def test_plain_handler_is_not_flagged(self) -> None:
        """有日志与显式返回值的处理器不算无声明降级。"""
        path = _write(
            self.workdir,
            "clean.py",
            """
            def load():
                try:
                    return 1
                except ValueError:
                    return {"error": "fallback"}
            """,
        )

        assert not find_undeclared_degradations([path])

    def test_non_empty_collection_call_is_not_flagged(self) -> None:
        """带参数的集合构造不是「空集合」（如 `dict(a=1)`）。"""
        path = _write(
            self.workdir,
            "kwargs.py",
            """
            def load():
                try:
                    return 1
                except ValueError:
                    return dict(a=1)
            """,
        )

        assert not find_undeclared_degradations([path])

    def test_results_are_sorted_by_path_and_line(self) -> None:
        """命中清单按路径与行号排序（同一文件多命中可稳定比对）。"""
        first = _write(
            self.workdir,
            "a_first.py",
            """
            def load():
                try:
                    return 1
                except ValueError:
                    pass
                except KeyError:
                    return []
            """,
        )
        second = _write(
            self.workdir,
            "b_second.py",
            """
            def load():
                try:
                    return 1
                except ValueError:
                    pass
            """,
        )

        found = find_undeclared_degradations([second, first])

        assert list(found) == [
            f"{first}:5:except-pass",
            f"{first}:7:except-empty-return",
            f"{second}:5:except-pass",
        ]

    def test_attribute_and_subscript_callees_are_classified(self) -> None:
        """属性调用按末段名判定，下标取出的可调用者无法识别（不误判为集合构造）。"""
        path = _write(
            self.workdir,
            "callees.py",
            """
            def by_attribute(mod):
                try:
                    return 1
                except ValueError:
                    return mod.ConcurrentStableList()
            def by_subscript(fns):
                try:
                    return 1
                except ValueError:
                    return fns[0]()
            def plain_fallback(value, fallback):
                try:
                    return 1
                except ValueError:
                    return value or fallback
            """,
        )

        found = find_undeclared_degradations([path])

        assert list(found) == [f"{path}:5:except-empty-return"]

    def test_syntax_error_is_not_swallowed(self) -> None:
        """护栏自身不吞语法错误（否则整份文件静默漏扫）。"""
        path = _write(self.workdir, "broken.py", "def load(:\n    pass\n")

        with pytest.raises(SyntaxError):
            find_undeclared_degradations([path])

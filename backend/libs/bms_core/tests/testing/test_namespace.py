"""命名空间助手（Kiwi 2399）：前缀派生 / 编码与 LIKE / 断言限定 / 相对增量 / 映射登记。

重写口径：被测对象是「单库叠加」的地基工具，属**纯单元**——不碰共享库、不装配应用，
每个用例只依赖根系递进来的 `tmp_path` 与 `monkeypatch`。
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.testing import namespace as ns_module
from bms_core.testing.case import UnitCase
from bms_core.testing.namespace import Namespace, assert_delta, assert_scoped, prefix_for, scoped

pytestmark = pytest.mark.kiwi_id(2399)


class TestPrefix(UnitCase):
    """前缀形态与稳定性。"""

    async def test_shape_is_worker_bit_plus_eight_hex(self) -> None:
        """前缀形态：`w{worker 位}{8 位十六进制}`，共 10 位；同 nodeid 稳定、不同 nodeid 不同。"""
        first = prefix_for("tests/test_a.py::test_x")

        assert len(first) == 10
        assert first[0] == "w"
        assert first == prefix_for("tests/test_a.py::test_x")
        assert first != prefix_for("tests/test_a.py::test_y")

    async def test_worker_bit_keeps_single_digit(self) -> None:
        """worker 位：串行取 0；`gwN` 取 `N % 10`；非 `gwN` 形态按串行处理。"""
        self.monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
        assert prefix_for("t.py::a")[1] == "0"

        for worker, expected in (("gw3", "3"), ("gw9", "9"), ("gw13", "3"), ("gw10", "0")):
            self.monkeypatch.setenv("PYTEST_XDIST_WORKER", worker)
            assert prefix_for("t.py::a")[1] == expected, worker

        self.monkeypatch.setenv("PYTEST_XDIST_WORKER", "worker-1")
        assert prefix_for("t.py::a")[1] == "0"

    async def test_changes_when_session_salt_changes(self) -> None:
        """跨会话必须不同：换盐后同一 nodeid 派生出不同前缀（否则复用共享库会撞自己上一轮的主键）。"""
        nodeid = "tests/test_a.py::test_x"
        salt = ns_module._SESSION_SALT  # pyright: ignore[reportPrivateUsage]
        before = prefix_for(nodeid)
        try:
            self.monkeypatch.setattr(ns_module, "_SESSION_SALT", salt ^ 0xFFFFFFFF)
            after = prefix_for(nodeid)
        finally:
            self.monkeypatch.setattr(ns_module, "_SESSION_SALT", salt)

        assert before != after
        assert prefix_for(nodeid) == before


class TestNamespaceValue(UnitCase):
    """命名空间值对象：编码 / LIKE / 归属 / 合法性。"""

    async def test_code_like_owns_and_repr(self) -> None:
        """编码 / LIKE / 归属 / `repr`：归属只认「本前缀 + 连字符」，非字符串一律不属于。"""
        ns = Namespace("w0a1b2c3d4")

        assert ns.code("acme") == "w0a1b2c3d4-acme"
        assert ns.like() == "w0a1b2c3d4%"
        assert ns.owns("w0a1b2c3d4-acme") is True
        assert ns.owns("w0a1b2c3d4-") is True
        assert ns.owns("acme") is False
        assert ns.owns("w0a1b2c3d4") is False
        assert ns.owns(None) is False
        assert repr(ns) == "Namespace('w0a1b2c3d4')"

    async def test_rejects_illegal_prefix(self) -> None:
        """非法前缀直接抛错（不静默截断，否则会撞键）。"""
        for illegal in ("bad-prefix", "w0A1B2C3D4", "w0" + "a" * 20):
            with pytest.raises(ValueError, match="命名空间前缀非法"):
                Namespace(illegal)

    async def test_code_suffix_rules_and_length_boundary(self) -> None:
        """后缀规则：首字符为小写字母 / 数字，总长 ≤32；空串 / 大写 / 空格 / 下划线开头 / 超长均拒。"""
        ns = Namespace("w0a1b2c3d4")

        assert ns.code("a" * 32).endswith("-" + "a" * 32)
        assert ns.code("0_ok-x").endswith("-0_ok-x")

        for illegal in ("", "A", "Bad Suffix", "_lead", "a" * 33):
            with pytest.raises(ValueError, match="命名空间后缀非法"):
                ns.code(illegal)


class TestQueryScoping(UnitCase):
    """查询限定与断言限定。"""

    async def test_scoped_appends_like_filter_to_statement(self) -> None:
        """`scoped`：对语句追加 `.where(column.like(前缀%))`，列上收到的模式同值。"""

        class _Column:
            def __init__(self) -> None:
                self.patterns: ConcurrentStableList[str] = ConcurrentStableList()

            def like(self, pattern: str) -> str:
                self.patterns.append(pattern)
                return pattern

        class _Statement:
            def __init__(self) -> None:
                self.wheres: ConcurrentStableList[str] = ConcurrentStableList()

            def where(self, condition: str) -> _Statement:
                self.wheres.append(condition)
                return self

        column = _Column()
        statement: Any = _Statement()
        result = scoped(statement, column, Namespace("w0a1b2c3d4"))

        assert result is statement
        assert tuple(statement.wheres) == ("w0a1b2c3d4%",)
        assert tuple(column.patterns) == ("w0a1b2c3d4%",)

    async def test_assert_scoped_accepts_own_rows_in_both_shapes(self) -> None:
        """断言限定：字典行与 ORM 对象都支持，且 `field` 可指定。"""
        ns = Namespace("w0a1b2c3d4")

        class _Row:
            def __init__(self, code: str) -> None:
                self.code = code

        assert_scoped(
            ConcurrentStableList([{"code": ns.code("a")}, {"code": ns.code("b")}]),
            ns,
        )
        assert_scoped(ConcurrentStableList([_Row(ns.code("a"))]), ns)

        class _Other:
            def __init__(self, name: str) -> None:
                self.name = name

        assert_scoped(ConcurrentStableList([_Other(ns.code("a"))]), ns, field="name")

    async def test_assert_scoped_reports_strangers_with_hint(self) -> None:
        """混入他人数据必须报错，且提示改成 `ns.code()` + `scoped()`（可执行的修复指引）。"""
        ns = Namespace("w0a1b2c3d4")

        with pytest.raises(AssertionError, match="非本命名空间") as excinfo:
            assert_scoped(ConcurrentStableList([{"code": ns.code("a")}, {"code": "acme"}]), ns)
        message = str(excinfo.value)
        assert "acme" in message
        assert "ns.code()" in message and "scoped()" in message

        with pytest.raises(AssertionError, match="非本命名空间"):
            assert_scoped(ConcurrentStableList([{"other": "acme"}]), ns)

    async def test_assert_delta_accepts_only_expected_increment(self) -> None:
        """相对增量：默认 +1，可指定；不符时消息里带 before/after。"""
        assert_delta(10, 11)
        assert_delta(10, 13, expected=3)

        with pytest.raises(AssertionError, match="计数增量不符") as excinfo:
            assert_delta(10, 13)
        assert "before=10" in str(excinfo.value) and "after=13" in str(excinfo.value)


class TestNamespaceRegistry(UnitCase):
    """「前缀 → nodeid」映射登记（只服务排查，写失败不影响结论）。"""

    async def test_for_test_records_mapping_under_project_root(self) -> None:
        """`for_test`：按 nodeid 生成命名空间，并把「前缀 → nodeid」追加到映射文件。"""
        self.monkeypatch.setattr(ns_module, "project_root", lambda: self.workdir)
        self.monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)

        class _Node:
            nodeid = "tests/test_demo.py::test_x"

        class _Request:
            node = _Node()

        namespace = ns_module.for_test(_Request())  # type: ignore[arg-type]

        assert namespace.prefix == prefix_for("tests/test_demo.py::test_x")
        lines = (self.workdir / ".cache/test/namespace-map.jsonl").read_text(encoding="utf-8").splitlines()
        assert json.loads(lines[-1]) == {"prefix": namespace.prefix, "nodeid": "tests/test_demo.py::test_x"}

    async def test_record_swallows_oserror(self) -> None:
        """映射只服务排查：写失败不得影响用例结论（吞 `OSError`，不抛）。"""
        self.monkeypatch.chdir(self.workdir)

        def _boom(*args: Any, **kwargs: Any) -> Any:
            raise OSError("disk full")

        self.monkeypatch.setattr(ns_module, "map_path", _boom)
        ns_module._record("w0a1b2c3d4", "tests/test_demo.py::test_x")  # pyright: ignore[reportPrivateUsage]

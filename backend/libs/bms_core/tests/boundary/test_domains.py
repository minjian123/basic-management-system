"""域布局声明与基线（Kiwi 2726）：载入 / 校验 / 路径展开 / 基线写出。

为什么钉住：域布局是「路径 → 业务域」的唯一索引，域级护栏、静态越界校验与指标归因都按它取域；
它一旦把两个域指到同一文件、或把域外骨架面混进域路径，判定就会给出「既属于我又属于他」的结论，
而这类错误在数据上表现为**护栏误报**，最容易被人用「加白名单」掩盖。基线则要求只减不增：
`dump_baseline` 的稳定排序保证每次回写不产生无关 diff，否则「只减不增」的评审根本无法进行。
"""
# pyright: reportArgumentType=false, reportAttributeAccessIssue=false, reportCallIssue=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bms_core.boundary.domains import (
    BASELINE_KINDS,
    DEFAULT_BASELINE_RELATIVE,
    DEFAULT_LAYOUT_RELATIVE,
    DOMAIN_STATUSES,
    BaselineEntry,
    DomainEntry,
    DomainLayout,
    dump_baseline,
    load_baseline,
    load_layout,
)
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2726)


def _entry(**overrides: object) -> DomainEntry:
    """构造一条域布局条目。

    Args:
        **overrides: 覆盖字段。

    Returns:
        DomainEntry: 域布局条目。
    """
    values: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {"domain_key": "alpha", "service_key": "platform", "status": "placement"}
    )
    values.update(overrides)
    return DomainEntry(**dict(values))


def _baseline(**overrides: object) -> BaselineEntry:
    """构造一条基线条目。

    Args:
        **overrides: 覆盖字段。

    Returns:
        BaselineEntry: 基线条目。
    """
    values: ConcurrentStableDict[str, object] = ConcurrentStableDict(
        {
            "kind": "import",
            "domain": "alpha",
            "target": "beta",
            "file": "a.py",
            "fingerprint": "abc",
        }
    )
    values.update(overrides)
    return BaselineEntry(**dict(values))


def _touch(root: Path, *relative: str) -> None:
    """在工作目录里建空文件。

    Args:
        root: 工作目录。
        *relative: 相对路径。
    """
    for item in relative:
        path = root / item
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")


class TestConstants(UnitCase):
    """常量口径。"""

    async def test_defaults(self) -> None:
        """默认声明路径、状态与基线种类清单。"""
        assert DEFAULT_LAYOUT_RELATIVE == "deploy/boundaries/domain_layout.json"
        assert DEFAULT_BASELINE_RELATIVE == "deploy/boundaries/domain_boundary_baseline.json"
        assert list(DOMAIN_STATUSES) == ["placement", "legacy", "planned"]
        assert list(BASELINE_KINDS) == ["import", "table_ref", "table_declare"]


class TestDomainEntry(UnitCase):
    """布局条目的解析与回写。"""

    async def test_from_row_defaults(self) -> None:
        """缺省状态为 `legacy`、公共出口为空、路径规范化。"""
        entry = DomainEntry.from_row(
            {"domain_key": "alpha", "service_key": "platform", "paths": ["./src/a.py", "src\\b.py"]}
        )

        assert entry.status == "legacy"
        assert list(entry.paths) == ["src/a.py", "src/b.py"]
        assert len(entry.public_api) == 0
        assert entry.name == ""

    async def test_from_row_reads_optional_fields(self) -> None:
        """公共出口与显示名可显式声明。"""
        entry = DomainEntry.from_row(
            {
                "domain_key": "alpha",
                "service_key": "platform",
                "status": "placement",
                "paths": ["src/a.py"],
                "public_api": ["api"],
                "name": "甲域",
            }
        )

        assert list(entry.public_api) == ["api"]
        assert entry.name == "甲域"

    async def test_from_row_rejects_illegal_status(self) -> None:
        """状态不在清单内即报错（错值会让域级判定整片失效）。"""
        with pytest.raises(ValueError, match="状态非法"):
            DomainEntry.from_row({"domain_key": "alpha", "service_key": "platform", "status": "ghost"})

    async def test_from_row_rejects_missing_required(self) -> None:
        """必填字段缺失即报错。"""
        with pytest.raises(ValueError, match="字段缺失或为空"):
            DomainEntry.from_row({"service_key": "platform"})

    async def test_from_row_rejects_non_object(self) -> None:
        """条目非对象即报错。"""
        with pytest.raises(ValueError, match="条目须为对象"):
            DomainEntry.from_row(["alpha"])

    async def test_from_row_rejects_bad_paths(self) -> None:
        """路径非数组 / 元素非字符串即报错。"""
        with pytest.raises(ValueError, match="须为数组"):
            DomainEntry.from_row({"domain_key": "alpha", "service_key": "platform", "paths": "src/a.py"})
        with pytest.raises(ValueError, match="元素须为非空字符串"):
            DomainEntry.from_row({"domain_key": "alpha", "service_key": "platform", "paths": [1]})

    async def test_to_dict(self) -> None:
        """回写声明形态；显示名仅在非空时出现。"""
        assert "name" not in _entry().to_dict()
        assert _entry(name="甲域").to_dict().get("name") == "甲域"


class TestBaselineEntry(UnitCase):
    """基线条目的解析与回写。"""

    async def test_round_trip(self) -> None:
        """解析 → 回写字段一致。"""
        entry = BaselineEntry.from_row(
            {"kind": "table_ref", "domain": "alpha", "target": "beta", "file": "a.py", "fingerprint": "fp"}
        )

        assert entry.kind == "table_ref"
        assert dict(entry.to_dict()) == {
            "kind": "table_ref",
            "domain": "alpha",
            "target": "beta",
            "file": "a.py",
            "fingerprint": "fp",
        }

    async def test_rejects_illegal_kind(self) -> None:
        """种类不在清单内即报错。"""
        with pytest.raises(ValueError, match="种类非法"):
            BaselineEntry.from_row(
                {"kind": "ghost", "domain": "alpha", "target": "beta", "file": "a.py", "fingerprint": "fp"}
            )

    async def test_rejects_missing_field(self) -> None:
        """必填字段缺失即报错。"""
        with pytest.raises(ValueError, match="字段缺失或为空"):
            BaselineEntry.from_row({"kind": "import", "domain": "alpha"})


class TestLayoutQueries(UnitCase):
    """布局查询：域标识、承载服务、公共出口、路径定位。"""

    async def test_basic_accessors(self) -> None:
        """条目 / 域外路径快照与域标识集合按声明序。"""
        layout = DomainLayout(
            ConcurrentStableList([_entry(), _entry(domain_key="beta")]),
            ConcurrentStableList(["./shared/x.py"]),
        )

        assert len(layout.entries) == 2
        assert list(layout.shared_paths) == ["shared/x.py"]
        assert list(layout.domain_keys()) == ["alpha", "beta"]

    async def test_service_and_public_api_lookup(self) -> None:
        """按域取承载服务与公共出口；未登记返回 None / 空集。"""
        layout = DomainLayout(ConcurrentStableList([_entry(public_api=["api"])]), ConcurrentStableList())

        assert layout.service_of("alpha") == "platform"
        assert layout.service_of("ghost") is None
        assert list(layout.public_api_of("alpha")) == ["api"]
        assert len(layout.public_api_of("ghost")) == 0
        assert layout.entry_of("alpha") is not None
        assert layout.entry_of("ghost") is None

    async def test_domain_services_mapping(self) -> None:
        """域 → 承载服务映射（表归属双字段一致性校验用）。"""
        layout = DomainLayout(
            ConcurrentStableList([_entry(), _entry(domain_key="beta", service_key="txn")]), ConcurrentStableList()
        )

        assert dict(layout.domain_services()) == {"alpha": "platform", "beta": "txn"}

    async def test_domain_of_path(self) -> None:
        """路径命中域返回域标识，未声明返回 None（域外路径亦为 None）。"""
        layout = DomainLayout(ConcurrentStableList([_entry(paths=["src/a.py"])]), ConcurrentStableList(["src/b.py"]))

        assert layout.domain_of("./src/a.py") == "alpha"
        assert layout.domain_of("src/b.py") is None


class TestLayoutFiles(UnitCase):
    """展开声明：域索引、域外文件与冲突问题。"""

    async def test_shared_files_expand_glob(self) -> None:
        """域外路径展开为文件集合（支持 glob）。"""
        _touch(self.workdir, "shared/x.py", "shared/y.py", "shared/deep/z.py")
        layout = DomainLayout(ConcurrentStableList(), ConcurrentStableList(["shared/**/*.py"]))

        assert layout.shared_files(self.workdir) == {"shared/x.py", "shared/y.py", "shared/deep/z.py"}

    async def test_resolve_files_maps_and_reports(self) -> None:
        """域路径展开为「文件 → 域」；未命中与重复归属各记一条问题。"""
        _touch(self.workdir, "alpha/a.py", "beta/b.py")
        layout = DomainLayout(
            ConcurrentStableList(
                [
                    _entry(paths=["alpha/*.py", "ghost/*.py"]),
                    _entry(domain_key="beta", paths=["alpha/a.py", "beta/*.py"]),
                ]
            ),
            ConcurrentStableList(),
        )
        mapping, problems = layout.resolve_files(self.workdir)

        assert mapping.get("alpha/a.py") == "alpha"
        assert mapping.get("beta/b.py") == "beta"
        assert any("路径未命中文件" in item for item in problems)
        assert any("同时归属" in item for item in problems)

    async def test_validate_reports_each_problem(self) -> None:
        """语义校验覆盖：空域、域外路径同名、展开后与域路径重叠。"""
        _touch(self.workdir, "alpha/a.py", "beta/b.py", "shared/c.py")
        layout = DomainLayout(
            ConcurrentStableList(
                [
                    _entry(status="legacy", paths=["alpha/*.py"]),
                    _entry(domain_key="beta", paths=["beta/*.py", "shared/c.py"]),
                    _entry(domain_key="gamma", paths=[]),
                ]
            ),
            ConcurrentStableList(["shared/c.py", "shared/*.py"]),
        )
        problems = layout.validate(self.workdir)

        assert any("未声明代码路径" in item for item in problems)
        assert any("同时登记为域外路径" in item for item in problems)
        assert any("同时归属域与域外路径" in item for item in problems)

    async def test_validate_reports_duplicate_and_unmatched(self) -> None:
        """同一路径声明给两个域、声明路径不存在、域外路径不存在都报问题。"""
        _touch(self.workdir, "alpha/a.py")
        layout = DomainLayout(
            ConcurrentStableList(
                [
                    _entry(paths=["alpha/*.py"]),
                    _entry(domain_key="beta", paths=["alpha/*.py", "ghost/*.py"]),
                ]
            ),
            ConcurrentStableList(["absent/*.py"]),
        )
        problems = layout.validate(self.workdir)

        assert any("同时归属" in item for item in problems)
        assert any("路径未命中文件" in item for item in problems)
        assert any("域外路径未命中文件" in item for item in problems)

    async def test_validate_accepts_clean_layout(self) -> None:
        """无问题的布局返回空清单。"""
        _touch(self.workdir, "alpha/a.py")
        layout = DomainLayout(ConcurrentStableList([_entry(paths=["alpha/*.py"])]), ConcurrentStableList())

        assert len(layout.validate(self.workdir)) == 0

    async def test_planned_domain_needs_no_paths(self) -> None:
        """`planned` 状态允许不声明路径（尚未落地）。"""
        layout = DomainLayout(ConcurrentStableList([_entry(status="planned", paths=[])]), ConcurrentStableList())

        assert len(layout.validate(self.workdir)) == 0


class TestLoad(UnitCase):
    """载入：缺文件为空，结构非法即报错。"""

    async def test_missing_layout_is_empty(self) -> None:
        """缺文件视为空布局。"""
        layout = load_layout(self.workdir / "absent.json")

        assert len(layout.entries) == 0
        assert len(layout.shared_paths) == 0

    async def test_valid_layout(self) -> None:
        """合法声明载入条目与域外路径。"""
        path = self.workdir / "layout.json"
        path.write_text(
            json.dumps(
                {
                    "version": 1,
                    "domains": [{"domain_key": "alpha", "service_key": "platform", "paths": ["src/a.py"]}],
                    "shared_paths": ["shared/x.py"],
                }
            ),
            encoding="utf-8",
        )

        layout = load_layout(path)

        assert layout.service_of("alpha") == "platform"
        assert list(layout.shared_paths) == ["shared/x.py"]

    async def test_layout_invalid_json_and_root(self) -> None:
        """JSON 非法 / 根非对象即报错。"""
        bad = self.workdir / "bad.json"
        bad.write_text("{oops", encoding="utf-8")
        with pytest.raises(ValueError, match="JSON 非法"):
            load_layout(bad)

        root = self.workdir / "root.json"
        root.write_text("[]", encoding="utf-8")
        with pytest.raises(ValueError, match="根须为对象"):
            load_layout(root)

    async def test_layout_version_and_domains_shape(self) -> None:
        """版本不符 / `domains` 非数组即报错。"""
        wrong = self.workdir / "v2.json"
        wrong.write_text(json.dumps({"version": 2, "domains": []}), encoding="utf-8")
        with pytest.raises(ValueError, match="版本非法"):
            load_layout(wrong)

        shape = self.workdir / "shape.json"
        shape.write_text(json.dumps({"version": 1, "domains": {}}), encoding="utf-8")
        with pytest.raises(ValueError, match="domains 须为数组"):
            load_layout(shape)

    async def test_layout_entry_errors(self) -> None:
        """条目非法 / 域标识形态非法 / 域标识重复各自报错。"""
        invalid = self.workdir / "invalid.json"
        invalid.write_text(json.dumps({"version": 1, "domains": [{"domain_key": "alpha"}]}), encoding="utf-8")
        with pytest.raises(ValueError, match="第 1 条非法"):
            load_layout(invalid)

        bad_key = self.workdir / "key.json"
        bad_key.write_text(
            json.dumps(
                {
                    "version": 1,
                    "domains": [{"domain_key": "Alpha", "service_key": "platform", "paths": ["src/a.py"]}],
                }
            ),
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="domain_key 非法"):
            load_layout(bad_key)

        duplicated = self.workdir / "dup.json"
        duplicated.write_text(
            json.dumps(
                {
                    "version": 1,
                    "domains": [
                        {"domain_key": "alpha", "service_key": "platform", "paths": ["alpha/a.py"]},
                        {"domain_key": "alpha", "service_key": "txn", "paths": ["alpha/b.py"]},
                    ],
                }
            ),
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="domain_key 重复"):
            load_layout(duplicated)

    async def test_baseline_round_trip(self) -> None:
        """基线写出后可按稳定序读回。"""
        path = self.workdir / "baseline.json"
        written = dump_baseline(
            path,
            ConcurrentStableList(
                [
                    _baseline(kind="table_ref", file="b.py"),
                    _baseline(kind="import", file="a.py"),
                ]
            ),
        )

        assert written == 2
        loaded = load_baseline(path)
        assert [entry.kind for entry in loaded] == ["import", "table_ref"]
        assert path.read_text(encoding="utf-8").endswith("\n")

    async def test_baseline_missing_and_invalid(self) -> None:
        """缺文件为空；JSON / 根 / 版本 / 条目结构非法各自报错。"""
        assert len(load_baseline(self.workdir / "absent.json")) == 0

        bad = self.workdir / "bad_base.json"
        bad.write_text("{oops", encoding="utf-8")
        with pytest.raises(ValueError, match="JSON 非法"):
            load_baseline(bad)

        root = self.workdir / "root_base.json"
        root.write_text("[]", encoding="utf-8")
        with pytest.raises(ValueError, match="根须为对象"):
            load_baseline(root)

        version = self.workdir / "ver_base.json"
        version.write_text(json.dumps({"version": 2, "entries": []}), encoding="utf-8")
        with pytest.raises(ValueError, match="版本非法"):
            load_baseline(version)

        shape = self.workdir / "shape_base.json"
        shape.write_text(json.dumps({"version": 1, "entries": {}}), encoding="utf-8")
        with pytest.raises(ValueError, match="entries 须为数组"):
            load_baseline(shape)

        entry = self.workdir / "entry_base.json"
        entry.write_text(json.dumps({"version": 1, "entries": [{"kind": "ghost"}]}), encoding="utf-8")
        with pytest.raises(ValueError, match="第 1 条非法"):
            load_baseline(entry)

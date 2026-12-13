"""初始化声明扩展与数据文件解析（16-1，Kiwi 3529）。"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.exceptions import ParamError
from bms_core.registry.products import parse_seed_record
from bms_core.seed.datafile import DataFileError, DataRef, DataSecret, load_data_file
from bms_core.seed.package import build_manifest, dumps_manifest
from bms_core.services.module_registry import SeedRecord, validate_seed_record
from bms_core.tenant.seed.orchestrator import select_seeds
from bms_core.testing.case import Case

pytestmark = pytest.mark.kiwi_id(3529)

DATE_ROW = """
[[rows]]
table = "sys_config"
key = { config_key = "a" }
values = { value = 1979-05-27 }
"""

COLUMNS = {"sys_config": ("config_key", "value", "status", "o", "s"), "sys_menu": ("path", "id")}


def _write(path: Path, content: str) -> Path:
    path.write_text(content, encoding="utf-8")
    return path


class TestDataFile(Case):
    """数据文件：结构、引用、敏感值、非法输入。"""

    def test_parses_rows_ref_secret_and_preserve(self, tmp_path: Path) -> None:
        file = _write(
            tmp_path / "seed.toml",
            """
seed = "seed-config"
exclusive = true

[[rows]]
table = "sys_config"
key = { config_key = "password.min_length" }
values = { value = "8", o = { "$ref" = { table = "m", key = { k = "p" } } }, s = { "$secret" = "s" } }
preserve = ["status"]
""",
        )
        package = load_data_file(file, columns_of=COLUMNS)
        assert package.seed == "seed-config"
        assert package.exclusive is True
        assert len(package.rows) == 1
        row = package.rows[0]
        assert row.table == "sys_config"
        assert row.key["config_key"] == "password.min_length"
        ref = row.values["o"]
        assert isinstance(ref, DataRef)
        assert ref.table == "m"
        assert ref.column == "id"
        secret = row.values["s"]
        assert isinstance(secret, DataSecret)
        assert secret.reference == "s"
        assert list(row.preserve) == ["status"]

    def test_parses_array_value(self, tmp_path: Path) -> None:
        """JSON 数组值解析为冻结列表（语义值由渲染层按方言输出）。"""
        file = _write(
            tmp_path / "seed.toml",
            """
[[rows]]
table = "sys_config"
key = { config_key = "k" }
values = { tags = ["a", 1, true] }
""",
        )
        package = load_data_file(file)
        tags = package.rows[0].values["tags"]

        assert isinstance(tags, ConcurrentStableFrozenList)
        items = cast("ConcurrentStableFrozenList[object]", tags)
        assert len(items) == 3
        assert items[0] == "a"
        assert items[1] == 1
        assert items[2] is True

    def test_without_columns_whitelist_skips_column_check(self, tmp_path: Path) -> None:
        file = _write(
            tmp_path / "seed.toml",
            """
[[rows]]
table = "sys_config"
key = { config_key = "k" }
values = { unknown = 1 }
""",
        )
        assert len(load_data_file(file).rows) == 1

    def test_missing_and_invalid_toml(self, tmp_path: Path) -> None:
        with pytest.raises(DataFileError, match="不存在"):
            load_data_file(tmp_path / "missing.toml")
        bad = _write(tmp_path / "bad.toml", "[[rows]\n")
        with pytest.raises(DataFileError, match="解析失败"):
            load_data_file(bad)
        not_list = _write(tmp_path / "not_list.toml", 'rows = "x"\n')
        with pytest.raises(DataFileError, match="rows 须为数组"):
            load_data_file(not_list)

    def test_rejects_too_many_rows(self, tmp_path: Path) -> None:
        file = _write(
            tmp_path / "seed.toml",
            """
[[rows]]
table = "sys_config"
key = { config_key = "a" }

[[rows]]
table = "sys_config"
key = { config_key = "b" }
""",
        )
        with pytest.raises(DataFileError, match="行数超限"):
            load_data_file(file, max_rows=1)

    @pytest.mark.parametrize(
        ("body", "message"),
        [
            ('[[rows]]\ntable = "sys_config"\n', "缺少自然键"),
            ('[[rows]]\nkey = { config_key = "a" }\n', "缺少 table"),
            ('[[rows]]\ntable = "sys_config"\nkey = { config_key = "a" }\nvalues = "x"\n', "values 须为表"),
            ('[[rows]]\ntable = "sys_config"\nkey = { id = 1 }\n', "自然键禁用系统列"),
            ('[[rows]]\ntable = "sys_config"\nkey = { config_key = "a" }\nvalues = { id = 1 }\n', "值列禁用系统列"),
            ('[[rows]]\ntable = "sys_config"\nkey = { config_key = "a" }\nvalues = { nope = 1 }\n', "未知列"),
            (
                '[[rows]]\ntable = "sys_config"\nkey = { config_key = "a" }\nvalues = { o = { "$ref" = 1 } }\n',
                "\\$ref 须为表",
            ),
            (
                '[[rows]]\ntable = "sys_config"\nkey = { config_key = "a" }\nvalues = { s = { "$secret" = "" } }\n',
                "\\$secret 须为非空字符串",
            ),
            (
                '[[rows]]\ntable = "sys_config"\nkey = { config_key = "a" }\nvalues = { value = 1 }\npreserve = "x"\n',
                "preserve 须为数组",
            ),
            (DATE_ROW, "不支持的值类型"),
        ],
    )
    def test_rejects_invalid_rows(self, tmp_path: Path, body: str, message: str) -> None:
        file = _write(tmp_path / "seed.toml", body)
        with pytest.raises(DataFileError, match=message):
            load_data_file(file, columns_of=COLUMNS)

    def test_update_when_parsed_and_validated(self, tmp_path: Path) -> None:
        """行级条件 `update_when` 解析为字典，非法结构 / 未知列 / 系统列逐项拒。"""
        file = _write(
            tmp_path / "seed.toml",
            """
[[rows]]
table = "sys_config"
key = { config_key = "a" }
values = { value = "1" }
update_when = { o = "x" }
""",
        )
        package = load_data_file(file, columns_of=COLUMNS)
        assert package.rows[0].update_when["o"] == "x"

        not_table = _write(
            tmp_path / "not_table.toml",
            '[[rows]]\ntable = "sys_config"\nkey = { config_key = "a" }\nupdate_when = "x"\n',
        )
        with pytest.raises(DataFileError, match="update_when 须为表"):
            load_data_file(not_table, columns_of=COLUMNS)

        unknown = _write(
            tmp_path / "unknown.toml",
            '[[rows]]\ntable = "sys_config"\nkey = { config_key = "a" }\nupdate_when = { nope = 1 }\n',
        )
        with pytest.raises(DataFileError, match="未知列"):
            load_data_file(unknown, columns_of=COLUMNS)

        system = _write(
            tmp_path / "system.toml",
            '[[rows]]\ntable = "sys_config"\nkey = { config_key = "a" }\nupdate_when = { id = 1 }\n',
        )
        with pytest.raises(DataFileError, match="自然键禁用系统列"):
            load_data_file(system, columns_of=COLUMNS)

    def test_rejects_non_mapping_row_and_empty_column(self, tmp_path: Path) -> None:
        not_row = _write(tmp_path / "a.toml", "rows = [1]")
        with pytest.raises(DataFileError, match="rows 元素须为表"):
            load_data_file(not_row)
        empty_column = _write(
            tmp_path / "b.toml",
            """
[[rows]]
table = "sys_config"
key = { "" = 1 }
""",
        )
        with pytest.raises(DataFileError, match="列名须为非空字符串"):
            load_data_file(empty_column)

    def test_ref_missing_key_and_unknown_table(self, tmp_path: Path) -> None:
        missing = _write(
            tmp_path / "a.toml",
            """
[[rows]]
table = "sys_config"
key = { config_key = "a" }
values = { o = { "$ref" = { table = "m" } } }
""",
        )
        with pytest.raises(DataFileError, match=r"\$ref 须含 table 与 key"):
            load_data_file(missing)
        nested = _write(
            tmp_path / "b.toml",
            """
[[rows]]
table = "sys_config"
key = { config_key = "a" }
values = { extra = { a = 1 } }
""",
        )
        with pytest.raises(DataFileError, match="未知列"):
            load_data_file(nested, columns_of={"other": ("x",)})
        assert load_data_file(nested).rows[0].values["extra"] is not None

    def test_rejects_duplicate_key(self, tmp_path: Path) -> None:
        file = _write(
            tmp_path / "seed.toml",
            """
[[rows]]
table = "sys_config"
key = { config_key = "a" }

[[rows]]
table = "sys_config"
key = { config_key = "a" }
""",
        )
        with pytest.raises(DataFileError, match="自然键重复"):
            load_data_file(file)


def _record(
    name: str,
    *,
    kind: str = "code",
    environments: str = "",
    owner_level: str = "platform",
    db_kind: str = "platform",
    db_key: str = "platform_platform",
    data: str = "",
    policy: str = "",
    code_reason: str = "",
) -> SeedRecord:
    raw = {
        "name": name,
        "kind": kind,
        "data": data,
        "code_reason": code_reason,
        "service": "platform",
        "db_key": db_key,
        "db_kind": db_kind,
        "owner_level": owner_level,
        "declared_version": 1,
        "policy": policy,
        "environments": environments,
    }
    if kind == "code":
        raw["module"] = "ops.seed_demo"
        raw["entry"] = "seed_demo_entry"
    return parse_seed_record(raw, scope="seeds", product_key="platform")


class TestDeclaration(Case):
    """声明字段解析与校验。"""

    def test_data_kind_fields(self) -> None:
        record = _record(
            "seed-config",
            kind="data",
            data="tenant/platform/seed-config.toml",
            policy="correct",
            environments="dev, test",
            db_key="tenant_platform_{tenant}",
            db_kind="tenant",
        )
        assert record.kind == "data"
        assert record.module == "bms_core.seed.executor"
        assert record.entry == "run_data_seed"
        assert record.declared_version == 1
        assert record.policy == "correct"
        assert list(record.environments) == ["dev", "test"]

    def test_environments_array_and_validator_edge_cases(self) -> None:
        record = parse_seed_record(
            {
                "name": "seed-config",
                "kind": "code",
                "module": "m",
                "entry": "e",
                "service": "platform",
                "db_key": "platform_platform",
                "environments": ["dev", "test"],
            },
            scope="seeds",
            product_key="platform",
        )
        assert list(record.environments) == ["dev", "test"]

        invalid_kind = replace(record, kind="other")
        assert any("kind 非法" in item for item in validate_seed_record(invalid_kind, product_key="platform"))
        invalid_version = replace(record, declared_version=0)
        assert any("declared_version" in item for item in validate_seed_record(invalid_version, product_key="platform"))
        invalid_db_kind = replace(record, db_kind="other", db_key="platform_platform")
        assert any("db_kind 非法" in item for item in validate_seed_record(invalid_db_kind, product_key="platform"))
        missing_data = replace(record, kind="data", data_file="", policy="correct")
        assert any("缺少数据文件" in item for item in validate_seed_record(missing_data, product_key="platform"))
        missing_entry = replace(record, kind="data", data_file="x", policy="correct", module="", entry="")
        assert any("通用执行器入口" in item for item in validate_seed_record(missing_entry, product_key="platform"))
        missing_db_key = replace(record, db_key="")
        assert any("db_key" in item for item in validate_seed_record(missing_db_key, product_key="platform"))

    def test_code_kind_requires_entry(self) -> None:
        with pytest.raises(Exception, match="module"):
            parse_seed_record({"name": "seed-code", "kind": "code"}, scope="seeds", product_key="platform")
        with pytest.raises(Exception, match="kind 非法"):
            parse_seed_record({"name": "seed-x", "kind": "other"}, scope="seeds", product_key="platform")
        with pytest.raises(Exception, match="缺少数据文件"):
            parse_seed_record(
                {"name": "seed-d", "kind": "data", "module": "m", "entry": "e"},
                scope="seeds",
                product_key="platform",
            )
        with pytest.raises(Exception, match="declared_version"):
            parse_seed_record(
                {"name": "seed-d", "kind": "code", "module": "m", "entry": "e", "declared_version": 0},
                scope="seeds",
                product_key="platform",
            )

    def test_validate_seed_shape_rules(self) -> None:
        base = {
            "name": "seed-config",
            "kind": "data",
            "data": "x.toml",
            "service": "tenant",
            "db_key": "tenant_platform_demo",
            "policy": "correct",
            "owner_level": "platform",
            "db_kind": "tenant",
            "environments": "dev,demo",
            "declared_version": 1,
        }
        record = parse_seed_record(base, scope="seeds", product_key="platform")
        assert any("适用环境非法" in item for item in validate_seed_record(record, product_key="platform"))

        record = parse_seed_record({**base, "db_kind": "platform"}, scope="seeds", product_key="platform")
        assert any(
            "库类别与目标库键前缀不一致" in item for item in validate_seed_record(record, product_key="platform")
        )

        record = parse_seed_record({**base, "owner_level": "tenant"}, scope="seeds", product_key="platform")
        assert any("归属层级" in item for item in validate_seed_record(record, product_key="platform"))

        record = parse_seed_record({**base, "policy": ""}, scope="seeds", product_key="platform")
        assert any("幂等口径" in item for item in validate_seed_record(record, product_key="platform"))

        code = _record("seed-code")
        assert any("code_reason" in item for item in validate_seed_record(code, product_key="platform"))


class TestManifest(Case):
    """数据包清单投影与顺序。"""

    def test_projection_and_order(self) -> None:
        records = ConcurrentStableFrozenList(
            (
                _record("b-seed", owner_level="product", db_kind="tenant", db_key="tenant_platform_demo"),
                _record("a-seed"),
                _record("c-seed", kind="data", data="tenant/platform/c.toml", policy="insert_only"),
            )
        )
        manifest = build_manifest(records)
        assert [entry.name for entry in manifest] == ["a-seed", "c-seed", "b-seed"]
        assert [entry.renderable for entry in manifest] == [False, True, False]
        text = dumps_manifest(manifest)
        assert '"renderable": true' in text
        assert text.endswith("\n")


def _selection_records() -> ConcurrentStableList[SeedRecord]:
    return ConcurrentStableList(
        (
            _record("seed-dev", environments="dev"),
            _record("seed-prod", environments="prod"),
            _record("seed-any", owner_level="service"),
            _record("seed-tenant", db_kind="tenant", db_key="tenant_platform_demo", owner_level="product"),
            _record("seed-derived", db_kind="", db_key="tenant_platform_demo", owner_level="product"),
            # 16-6：演示资产按来源 `demo` 硬隔离，只有 --with-demo 才选（名称须带 product_key 前缀）
            parse_seed_record(
                {
                    "name": "demo-seed",
                    "kind": "code",
                    "module": "ops.seed_demo",
                    "entry": "seed_demo_entry",
                    "service": "platform",
                    "db_key": "platform_platform",
                    "db_kind": "platform",
                    "owner_level": "platform",
                    "declared_version": 1,
                    "environments": "dev",
                },
                scope="seeds",
                product_key="demo",
            ),
        )
    )


class TestSelection(Case):
    """选种：环境 / 库类别 / 归属 / 显式开关。"""

    def test_environment_and_demo(self) -> None:
        records = _selection_records()
        empty: ConcurrentStableList[str] = ConcurrentStableList()
        assert [
            item.name for item in select_seeds(records, only=empty, skip=empty, require=empty, environment="prod")
        ] == ["seed-prod", "seed-any", "seed-tenant", "seed-derived"]
        assert (
            len(select_seeds(records, only=empty, skip=empty, require=empty, environment="prod", with_demo=True)) == 5
        )
        assert "demo-seed" in [
            item.name
            for item in select_seeds(records, only=empty, skip=empty, require=empty, environment="prod", with_demo=True)
        ]
        assert len(select_seeds(records, only=empty, skip=empty, require=empty, environment="")) == 5

    def test_scope_filters(self) -> None:
        records = _selection_records()
        empty: ConcurrentStableList[str] = ConcurrentStableList()
        tenant = select_seeds(
            records, only=empty, skip=empty, require=empty, db_kinds=ConcurrentStableList(("tenant",))
        )
        assert [item.name for item in tenant] == ["seed-tenant", "seed-derived"]
        service = select_seeds(
            records,
            only=empty,
            skip=empty,
            require=empty,
            owner_levels=ConcurrentStableList(("service",)),
        )
        assert [item.name for item in service] == ["seed-any"]

    def test_empty_and_unknown_name(self) -> None:
        records = _selection_records()
        empty: ConcurrentStableList[str] = ConcurrentStableList()
        with pytest.raises(ParamError, match="选种结果为空"):
            select_seeds(
                records,
                only=empty,
                skip=empty,
                require=empty,
                db_kinds=ConcurrentStableList(("nope",)),
            )
        with pytest.raises(ParamError, match="不存在的种子"):
            select_seeds(records, only=ConcurrentStableList(("missing",)), skip=empty, require=empty)
        with pytest.raises(ParamError, match="--require 的目标不在执行集合内"):
            select_seeds(
                records,
                only=empty,
                skip=ConcurrentStableList(("seed-any",)),
                require=ConcurrentStableList(("seed-any",)),
            )

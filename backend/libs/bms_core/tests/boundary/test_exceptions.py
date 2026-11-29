"""读侧出口例外登记（Kiwi 2727）：载入 / 语义校验 / 命中判定。

为什么钉住：例外是「跨服务直读」唯一的合法出口，口径必须窄而硬——**只允许 `read`**（写侧硬禁无例外），
目标只能是已登记表名或已知前缀，条目必须写清替代方案与失效条件（否则例外会变成永久债务）。
载入侧宁可报错也不静默跳过：白名单写坏了却「看起来通过」，等于把越界检查关掉而无人知情。
"""
# pyright: reportArgumentType=false, reportAttributeAccessIssue=false, reportCallIssue=false, reportUnknownArgumentType=false, reportUnknownLambdaType=false, reportUnknownMemberType=false, reportUnknownVariableType=false

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bms_core.boundary.exceptions import (
    EXCEPTION_ACCESS,
    EXCEPTION_EXITS,
    OwnershipException,
    exception_allows,
    load_exceptions,
    validate_exceptions,
)
from bms_core.core.concurrent import ConcurrentStableSet
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2727)

_VALID = {
    "service": "txn",
    "target_prefix": "sys_",
    "access": "read",
    "exit": "readonly_projection",
    "consumer": "报表导出",
    "reason": "只读取数",
    "alternative": "后续改走契约 DTO",
    "expiry": "报表服务上线后移除",
    "registered_at": "2026-01-01",
}


def _write(path: Path, payload: object) -> Path:
    """写一份白名单文件。

    Args:
        path: 目标路径。
        payload: JSON 载荷。

    Returns:
        Path: 文件路径。
    """
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


def _entry(**overrides: object) -> OwnershipException:
    """构造一条例外登记。

    Args:
        **overrides: 覆盖字段。

    Returns:
        OwnershipException: 例外登记。
    """
    values = dict(_VALID)
    values.update(overrides)
    return OwnershipException(**values)  # type: ignore[arg-type]


class TestLoad(UnitCase):
    """载入：缺文件为空，结构非法即报错。"""

    async def test_missing_file_returns_empty(self) -> None:
        """缺文件视为「无例外」（未启用的仓不需造文件）。"""
        assert len(load_exceptions(self.workdir / "absent.json")) == 0

    async def test_valid_file(self) -> None:
        """合法文件按序载入，可选域字段缺省为空串。"""
        path = _write(self.workdir / "ok.json", {"version": 1, "exceptions": [dict(_VALID)]})

        loaded = load_exceptions(path)

        assert len(loaded) == 1
        assert loaded[0].service == "txn"
        assert loaded[0].domain == ""

    async def test_invalid_json(self) -> None:
        """JSON 非法即报错（不静默当空）。"""
        path = self.workdir / "bad.json"
        path.write_text("{not json", encoding="utf-8")

        with pytest.raises(ValueError, match="JSON 非法"):
            load_exceptions(path)

    async def test_root_must_be_object(self) -> None:
        """根结构必须是对象。"""
        path = _write(self.workdir / "list.json", [])

        with pytest.raises(ValueError, match="根须为对象"):
            load_exceptions(path)

    async def test_version_must_match(self) -> None:
        """版本不符即报错（格式升级要显式迁移）。"""
        path = _write(self.workdir / "v2.json", {"version": 2, "exceptions": []})

        with pytest.raises(ValueError, match="版本非法"):
            load_exceptions(path)

    async def test_exceptions_must_be_list(self) -> None:
        """`exceptions` 必须是数组。"""
        path = _write(self.workdir / "map.json", {"version": 1, "exceptions": {}})

        with pytest.raises(ValueError, match="须为数组"):
            load_exceptions(path)

    async def test_item_must_be_object(self) -> None:
        """条目必须是对象。"""
        path = _write(self.workdir / "item.json", {"version": 1, "exceptions": ["x"]})

        with pytest.raises(ValueError, match="第 1 条须为对象"):
            load_exceptions(path)

    async def test_missing_field_is_rejected(self) -> None:
        """必填字段缺失即报错。"""
        payload = dict(_VALID)
        payload.pop("reason")
        path = _write(self.workdir / "missing.json", {"version": 1, "exceptions": [payload]})

        with pytest.raises(ValueError, match="字段缺失或为空"):
            load_exceptions(path)

    async def test_write_access_is_rejected(self) -> None:
        """`access` 只允许 `read`（写侧硬禁无例外）。"""
        payload = dict(_VALID)
        payload["access"] = "write"
        path = _write(self.workdir / "write.json", {"version": 1, "exceptions": [payload]})

        with pytest.raises(ValueError, match="只允许 'read'"):
            load_exceptions(path)

    async def test_domain_is_trimmed_when_text(self) -> None:
        """可选域字段为字符串时去空白后保留（域维度例外靠它匹配）。"""
        payload = dict(_VALID)
        payload["domain"] = " user "
        path = _write(self.workdir / "domain_ok.json", {"version": 1, "exceptions": [payload]})

        assert load_exceptions(path)[0].domain == "user"

    async def test_domain_must_be_text(self) -> None:
        """可选域字段非字符串即报错（不能静默丢域维度）。"""
        payload = dict(_VALID)
        payload["domain"] = 1
        path = _write(self.workdir / "domain.json", {"version": 1, "exceptions": [payload]})

        with pytest.raises(ValueError, match="字段须为字符串"):
            load_exceptions(path)


class TestValidate(UnitCase):
    """语义校验：五类问题各自可拦。"""

    async def test_valid_entry_passes(self) -> None:
        """合法条目零问题。"""
        problems = validate_exceptions(
            [_entry()],
            known_tables=ConcurrentStableSet({"sys_user"}),
            known_prefixes=ConcurrentStableSet({"sys_"}),
            known_services=ConcurrentStableSet({"txn"}),
        )

        assert len(problems) == 0

    async def test_unknown_service(self) -> None:
        """服务不在服务目录。"""
        problems = validate_exceptions(
            [_entry(service="ghost")],
            known_tables=ConcurrentStableSet({"sys_user"}),
            known_prefixes=ConcurrentStableSet({"sys_"}),
            known_services=ConcurrentStableSet({"txn"}),
        )

        assert any("service 未在服务目录" in item for item in problems)

    async def test_unknown_domain_checked_only_when_provided(self) -> None:
        """提供域清单时校验域；未提供则跳过域校验。"""
        entry = _entry(domain="ghost_domain")
        base = {
            "known_tables": ConcurrentStableSet({"sys_user"}),
            "known_prefixes": ConcurrentStableSet({"sys_"}),
            "known_services": ConcurrentStableSet({"txn"}),
        }

        assert len(validate_exceptions([entry], **base)) == 0  # type: ignore[arg-type]
        problems = validate_exceptions([entry], known_domains=ConcurrentStableSet({"user"}), **base)  # type: ignore[arg-type]
        assert any("domain 未在业务域清单" in item for item in problems)

    async def test_unknown_target(self) -> None:
        """目标既非已登记表名也非已知前缀。"""
        problems = validate_exceptions(
            [_entry(target_prefix="ghost_")],
            known_tables=ConcurrentStableSet({"sys_user"}),
            known_prefixes=ConcurrentStableSet({"sys_"}),
            known_services=ConcurrentStableSet({"txn"}),
        )

        assert any("目标既非已登记表名也非已知前缀" in item for item in problems)

    async def test_illegal_exit_and_date(self) -> None:
        """出口枚举与登记日期形态都校验。"""
        problems = validate_exceptions(
            [_entry(exit="ghost_exit", registered_at="2026/01/01")],
            known_tables=ConcurrentStableSet({"sys_user"}),
            known_prefixes=ConcurrentStableSet({"sys_"}),
            known_services=ConcurrentStableSet({"txn"}),
        )

        assert any("exit 非法" in item for item in problems)
        assert any("YYYY-MM-DD" in item for item in problems)


class TestAllow(UnitCase):
    """命中判定：消费方（服务 / 域）× 目标（表名 / 前缀）× 只读。"""

    async def test_constants(self) -> None:
        """只读是唯一允许的访问类型；出口三种枚举。"""
        assert EXCEPTION_ACCESS == "read"
        assert list(EXCEPTION_EXITS) == ["service_dto", "readonly_projection", "direct_read"]

    async def test_service_match_by_prefix(self) -> None:
        """按服务匹配 + 前缀命中。"""
        assert exception_allows([_entry()], service="txn", table="sys_user", operation="read") is True

    async def test_domain_match(self) -> None:
        """按业务域匹配（域维度登记）。"""
        entry = _entry(service="other", domain="user")

        assert exception_allows([entry], service="txn", table="sys_user", operation="read", domain="user") is True

    async def test_table_name_target(self) -> None:
        """目标可写具体表名。"""
        entry = _entry(target_prefix="sys_user")

        assert exception_allows([entry], service="txn", table="sys_user", operation="read") is True
        assert exception_allows([entry], service="txn", table="sys_role", operation="read") is False

    async def test_write_operation_never_allowed(self) -> None:
        """非只读操作一律不命中（写侧硬禁无例外）。"""
        assert exception_allows([_entry()], service="txn", table="sys_user", operation="write") is False

    async def test_service_mismatch(self) -> None:
        """消费方不匹配即不命中。"""
        assert exception_allows([_entry()], service="platform", table="sys_user", operation="read") is False

"""系统参数 ORM 声明（Kiwi 2762）：表名、列映射、唯一约束与平台默认标记。

为什么钉住：`config_key` 的物理列名是 `code`（唯一约束与查询都按它）；改错列名会让
「按 key 查参数」在编译期就失败。唯一约束带 `deleted_at` 是「软删后可重建同名键」的唯一依据。
"""

# pyright: reportAttributeAccessIssue=false, reportUnknownMemberType=false, reportUnknownVariableType=false
from __future__ import annotations

import pytest

from bms_core.config.models import SysConfig
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2762)


class TestSysConfigModel(UnitCase):
    """表结构声明。"""

    def test_table_and_key_column(self) -> None:
        """表名 `sys_config`；`config_key` 落到物理列 `code`。"""
        table = SysConfig.__table__

        assert table.name == "sys_config"
        assert table.c["code"].name == "code"
        assert SysConfig.config_key.property.columns[0].name == "code"

    def test_unique_constraints_include_soft_delete_marker(self) -> None:
        """唯一约束是 `(code, deleted_at)` 与 `(form_key, deleted_at)`。"""
        names = {constraint.name for constraint in SysConfig.__table__.constraints}

        assert "uq_sys_config_code_deleted_at" in names
        assert "uq_sys_config_form_key_deleted_at" in names

    def test_defaults_and_nullability(self) -> None:
        """表单标识缺省 `config`、状态缺省启用；备注与上级可为空；值用文本承载。"""
        table = SysConfig.__table__

        assert table.c["form_key"].default.arg == "config"
        assert table.c["status"].default.arg == "enabled"
        assert table.c["value"].type.length is None
        assert table.c["remark"].nullable is True
        assert table.c["parent_id"].nullable is True

    def test_is_overridden_marks_tenant_override(self) -> None:
        """`is_overridden` 缺省为 False（平台默认值，可被种子刷新）。"""
        table = SysConfig.__table__

        assert table.c["is_overridden"].default.arg is False
        assert table.c["is_overridden"].type.python_type is bool

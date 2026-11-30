"""明细归属列固定 `mid` 收口（任务 02_15，Kiwi 3088）。

断言范围（结构级一致性由护栏 `scripts/tools/base_check/check_mid_columns.py` 承担）：

1. 明细模型与 `{主表}_i18n` 附表都有 `mid` 属性，且不再有随主表命名的具名归属列；
2. 多对多关联表与日志 / 流水表**不设** `mid`（保持具名列）；
3. i18n 通用层不再收列名参数（`key_column` 已删），统一按 `model.mid` 读写；
4. 附表台账不再登记 `key_column`，字典数据源 `relation_column` 缺省 `mid`。
"""

from __future__ import annotations

import inspect

import pytest
from sqlalchemy import MetaData, Table

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.dict.table import DictI18nSpec
from bms_core.i18n.attachments import I18N_ATTACHMENTS, MID_COLUMN, I18nAttachment
from bms_core.models.platform.catalog import SysModuleI18n
from bms_core.models.platform.dashboard import SysDashboardCardI18n
from bms_core.models.platform.form_design import SysFieldExtI18n
from bms_core.models.platform.help import SysHelpArticleI18n, SysHelpArticleTarget
from bms_core.models.platform.icon import SysIconI18n
from bms_core.models.platform.menu_form import SysButton, SysField, SysFieldI18n, SysMenuForm, SysMenuI18n
from bms_core.models.platform.permission_meta import SysActionI18n, SysBusinessI18n, SysPermission
from bms_core.models.platform.release_manifest import SysReleaseManifestDomain
from bms_core.models.platform.role import SysDataScope, SysRoleField, SysRolePermission, SysUserRole
from bms_core.models.platform.task import SysTaskLog
from bms_core.models.platform.tenant_topology import SysTenantTopology
from bms_core.models.platform.user import SysAccountLock, SysUserExtension, SysUserPreference
from bms_core.models.tenant.tenant_database import SysTenantDatabase
from bms_core.models.tenant.tenant_module import SysTenantModule
from bms_core.models.tenant.tenant_quota import SysTenantQuota
from bms_core.models.tenant.user_tenant import SysUserTenant
from bms_core.repositories.i18n import (
    load_i18n,
    load_i18n_all,
    load_i18n_all_texts,
    load_i18n_texts,
    replace_i18n,
    replace_i18n_texts,
    soft_delete_i18n,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3088)

_FORBIDDEN_OWNER_COLUMNS = (
    "menu_id",
    "field_id",
    "business_id",
    "action_id",
    "module_id",
    "icon_id",
    "article_id",
    "card_id",
    "notice_id",
    "template_id",
    "manifest_id",
    "tenant_id",
    "user_id",
    "role_id",
    "file_id",
)


class TestDetailColumns(UnitCase):
    """明细与附表的归属列口径（按 ORM 属性判定）。"""

    async def test_detail_models_carry_mid(self) -> None:
        """明细表有 `mid` 且不再有具名归属列。"""
        models = (
            SysField,
            SysButton,
            SysDataScope,
            SysAccountLock,
            SysUserPreference,
            SysUserExtension,
            SysTenantDatabase,
            SysTenantQuota,
            SysTenantModule,
            SysTenantTopology,
            SysReleaseManifestDomain,
            SysMenuI18n,
            SysFieldI18n,
            SysBusinessI18n,
            SysActionI18n,
            SysModuleI18n,
            SysIconI18n,
            SysHelpArticleI18n,
            SysDashboardCardI18n,
            SysFieldExtI18n,
        )
        for model in models:
            assert hasattr(model, "mid"), model.__tablename__
            for name in _FORBIDDEN_OWNER_COLUMNS:
                assert not hasattr(model, name), f"{model.__tablename__} 仍有具名归属列：{name}"

    async def test_relation_and_log_models_keep_named_columns(self) -> None:
        """多对多关联表与日志 / 流水表不设 `mid`（具名列表达指向对象）。"""
        models = (
            SysUserRole,
            SysUserTenant,
            SysRolePermission,
            SysRoleField,
            SysMenuForm,
            SysPermission,
            SysHelpArticleTarget,
            SysTaskLog,
        )
        for model in models:
            assert not hasattr(model, "mid"), model.__tablename__

    async def test_i18n_tables_carry_mid_and_locale(self) -> None:
        """i18n 附表归属列 `mid` 与语言列 `locale` 齐备。"""
        for model in (
            SysMenuI18n,
            SysFieldI18n,
            SysBusinessI18n,
            SysActionI18n,
            SysModuleI18n,
            SysIconI18n,
            SysHelpArticleI18n,
            SysDashboardCardI18n,
            SysFieldExtI18n,
        ):
            assert hasattr(model, "mid"), model.__tablename__
            assert hasattr(model, "locale"), model.__tablename__


class TestI18nHelpers(UnitCase):
    """i18n 通用层不再收列名参数。"""

    async def test_helpers_do_not_take_key_column(self) -> None:
        """七个通用函数签名均无 `key_column`。"""
        assert "key_column" not in inspect.signature(load_i18n).parameters
        assert "key_column" not in inspect.signature(load_i18n_texts).parameters
        assert "key_column" not in inspect.signature(load_i18n_all).parameters
        assert "key_column" not in inspect.signature(load_i18n_all_texts).parameters
        assert "key_column" not in inspect.signature(replace_i18n).parameters
        assert "key_column" not in inspect.signature(replace_i18n_texts).parameters
        assert "key_column" not in inspect.signature(soft_delete_i18n).parameters

    async def test_ledger_has_no_key_column(self) -> None:
        """台账项不再登记指向列；固定列名常量即 `mid`。"""
        assert MID_COLUMN == "mid"
        assert not hasattr(
            I18nAttachment(table="t", owner_table="o", text_columns=ConcurrentStableList()), "key_column"
        )
        for item in I18N_ATTACHMENTS.values():
            assert not hasattr(item, "key_column"), item.table

    async def test_dict_spec_defaults_to_mid(self) -> None:
        """字典数据源附表规格缺省按 `mid` 关联。"""
        spec = DictI18nSpec(table=Table("sys_menu_i18n_sample", MetaData()))

        assert spec.relation_column == MID_COLUMN

"""帮助域静态规则常量（Kiwi 3120）：文件形态与各项上限、值域再导出同源、导出面完整。"""

from __future__ import annotations

import pytest

from bms_core.help import values as core_values
from bms_platform.domains.help import constants
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3120)

_EXPECTED_ALL = {
    "ARTICLE_SOURCES",
    "ARTICLE_SOURCE_BUILTIN",
    "ARTICLE_SOURCE_PRODUCT",
    "ARTICLE_SOURCE_TENANT",
    "ARTICLE_STATUSES",
    "ARTICLE_STATUS_DRAFT",
    "ARTICLE_STATUS_OFFLINE",
    "ARTICLE_STATUS_PUBLISHED",
    "DEFAULT_DRY_RUN",
    "DEFAULT_PACKAGE_ROOT",
    "DEFAULT_STRICT",
    "GENERATED_BY_AI",
    "GENERATED_BY_MANUAL",
    "HELP_PACKAGE_MANIFEST",
    "MAX_ARTICLE_CONTENT_BYTES",
    "MAX_ARTICLE_COUNT",
    "MAX_CATEGORY_COUNT",
    "MAX_CATEGORY_DEPTH",
    "MAX_FEEDBACK_COMMENT_LENGTH",
    "MAX_LOCALE_COUNT",
    "MAX_PACKAGE_FILE_BYTES",
    "MAX_READER_SUMMARY_CHARS",
    "MAX_SOURCE_KEY_LENGTH",
    "MAX_STAT_PAGE_SIZE",
    "MAX_TITLE_LENGTH",
    "PACKAGE_SCHEMA_VERSION",
    "PACKAGE_STATUSES",
    "PACKAGE_STATUS_LOADED",
    "PACKAGE_STATUS_OUTDATED",
    "PACKAGE_STATUS_UNLOADED",
    "SOURCE_PRIORITY",
    "SUPPORTED_SCHEMA_VERSIONS",
    "TARGET_TYPES",
    "TARGET_TYPE_ACTION",
    "TARGET_TYPE_FIELD",
    "TARGET_TYPE_FORM",
    "TARGET_TYPE_GLOBAL",
    "TARGET_TYPE_MODULE",
    "VIEW_COUNT_DEDUP_TTL",
    "source_for_product",
}


class TestHelpConstantsDeclarations(PlatformUnitCase):
    """静态规则常量的取值与导出面。"""

    async def test_export_surface_is_complete(self) -> None:
        """`__all__` 与模块内的公开常量一一对应（不多不少，且每个都能取到值）。"""
        assert set(constants.__all__) == _EXPECTED_ALL
        for name in constants.__all__:
            assert getattr(constants, name) is not None

    async def test_manifest_file_and_roots(self) -> None:
        """包清单固定文件名与默认装载根（与 `[help_package].root` 一致）。"""
        assert constants.HELP_PACKAGE_MANIFEST == "package.yaml"
        assert constants.DEFAULT_PACKAGE_ROOT == "../deploy/help/packages"

    async def test_default_modes(self) -> None:
        """装载 / 卸载缺省预演、缺省严格（误装载代价远大于多跑一次的代价）。"""
        assert constants.DEFAULT_DRY_RUN is True
        assert constants.DEFAULT_STRICT is True

    async def test_upper_limits(self) -> None:
        """各项上限（文件 / 文章 / 分类 / 语言 / 标题 / 正文 / 来源键 / 深度 / 反馈 / 分页）。"""
        assert constants.MAX_PACKAGE_FILE_BYTES == 2 * 1024 * 1024
        assert constants.MAX_ARTICLE_COUNT == 2000
        assert constants.MAX_CATEGORY_COUNT == 500
        assert constants.MAX_LOCALE_COUNT == 50
        assert constants.MAX_TITLE_LENGTH == 256
        assert constants.MAX_ARTICLE_CONTENT_BYTES == 60000
        assert constants.MAX_SOURCE_KEY_LENGTH == 128
        assert constants.MAX_CATEGORY_DEPTH == 5
        assert constants.MAX_FEEDBACK_COMMENT_LENGTH == 500
        assert constants.MAX_READER_SUMMARY_CHARS == 120
        assert constants.MAX_STAT_PAGE_SIZE == 200
        assert constants.VIEW_COUNT_DEDUP_TTL == 60

    async def test_limits_are_self_consistent(self) -> None:
        """上限之间的关系自洽（文件上限容得下正文上限、深度至少两级、去重窗口为正）。"""
        assert constants.MAX_PACKAGE_FILE_BYTES > constants.MAX_ARTICLE_CONTENT_BYTES
        assert 1 < constants.MAX_CATEGORY_DEPTH < 10
        assert constants.VIEW_COUNT_DEDUP_TTL > 0
        assert constants.MAX_READER_SUMMARY_CHARS < constants.MAX_ARTICLE_CONTENT_BYTES

    async def test_supported_schema_versions(self) -> None:
        """可接受的包格式版本只有当前版本一条。"""
        assert list(constants.SUPPORTED_SCHEMA_VERSIONS) == [core_values.PACKAGE_SCHEMA_VERSION]


class TestHelpConstantsReExports(PlatformUnitCase):
    """值域常量是基座 `bms_core.help.values` 的再导出（同源同对象）。"""

    async def test_value_sets_are_same_objects(self) -> None:
        """四个值域集合与来源优先级再导出为同一对象（不复制，避免两处漂移）。"""
        assert constants.ARTICLE_STATUSES is core_values.ARTICLE_STATUSES
        assert constants.ARTICLE_SOURCES is core_values.ARTICLE_SOURCES
        assert constants.TARGET_TYPES is core_values.TARGET_TYPES
        assert constants.PACKAGE_STATUSES is core_values.PACKAGE_STATUSES
        assert constants.SOURCE_PRIORITY is core_values.SOURCE_PRIORITY

    async def test_scalar_values_match_core(self) -> None:
        """标量值域常量与基座同值。"""
        assert constants.ARTICLE_STATUS_DRAFT == core_values.ARTICLE_STATUS_DRAFT
        assert constants.ARTICLE_STATUS_PUBLISHED == core_values.ARTICLE_STATUS_PUBLISHED
        assert constants.ARTICLE_STATUS_OFFLINE == core_values.ARTICLE_STATUS_OFFLINE
        assert constants.ARTICLE_SOURCE_BUILTIN == core_values.ARTICLE_SOURCE_BUILTIN
        assert constants.ARTICLE_SOURCE_PRODUCT == core_values.ARTICLE_SOURCE_PRODUCT
        assert constants.ARTICLE_SOURCE_TENANT == core_values.ARTICLE_SOURCE_TENANT
        assert constants.PACKAGE_STATUS_LOADED == core_values.PACKAGE_STATUS_LOADED
        assert constants.PACKAGE_STATUS_OUTDATED == core_values.PACKAGE_STATUS_OUTDATED
        assert constants.PACKAGE_STATUS_UNLOADED == core_values.PACKAGE_STATUS_UNLOADED
        assert constants.GENERATED_BY_MANUAL == core_values.GENERATED_BY_MANUAL
        assert constants.GENERATED_BY_AI == core_values.GENERATED_BY_AI
        assert constants.PACKAGE_SCHEMA_VERSION == core_values.PACKAGE_SCHEMA_VERSION

    async def test_target_type_constants(self) -> None:
        """五个目标类型常量与再导出集合同源。"""
        assert constants.TARGET_TYPE_GLOBAL == "global"
        assert constants.TARGET_TYPE_MODULE == "module"
        assert constants.TARGET_TYPE_FORM == "form"
        assert constants.TARGET_TYPE_FIELD == "field"
        assert constants.TARGET_TYPE_ACTION == "action"
        assert list(constants.TARGET_TYPES) == [
            constants.TARGET_TYPE_GLOBAL,
            constants.TARGET_TYPE_MODULE,
            constants.TARGET_TYPE_FORM,
            constants.TARGET_TYPE_FIELD,
            constants.TARGET_TYPE_ACTION,
        ]

    async def test_source_for_product_helper(self) -> None:
        """产品键派生来源：`platform` 是内建，其余是产品包。"""
        assert constants.source_for_product("platform") == constants.ARTICLE_SOURCE_BUILTIN
        assert constants.source_for_product("biz") == constants.ARTICLE_SOURCE_PRODUCT

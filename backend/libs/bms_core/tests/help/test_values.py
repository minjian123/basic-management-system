"""帮助内容静态值域（Kiwi 2915）。

为什么钉住：这些值是**业务闭集**（运行期不可增长），模型默认值、装载器校验与解析实现三处共用
本模块的常量。若有人改成三处各写一份字符串，装载器接受的来源与解析侧认的来源就会分叉——
表现为「包装载成功但文章永远不参与解析」这种不报错的故障。
"""

from __future__ import annotations

import pytest

from bms_core.help.values import (
    ARTICLE_SOURCE_BUILTIN,
    ARTICLE_SOURCE_PRODUCT,
    ARTICLE_SOURCE_TENANT,
    ARTICLE_SOURCES,
    ARTICLE_STATUS_DRAFT,
    ARTICLE_STATUS_OFFLINE,
    ARTICLE_STATUS_PUBLISHED,
    ARTICLE_STATUSES,
    FEEDBACK_HELPFUL,
    FEEDBACK_UNHELPFUL,
    FEEDBACK_VALUES,
    GENERATED_BY_AI,
    GENERATED_BY_MANUAL,
    GENERATED_BY_VALUES,
    PACKAGE_SCHEMA_VERSION,
    PACKAGE_STATUS_LOADED,
    PACKAGE_STATUS_OUTDATED,
    PACKAGE_STATUS_UNLOADED,
    PACKAGE_STATUSES,
    SOURCE_PRIORITY,
    TARGET_TYPE_ACTION,
    TARGET_TYPE_FIELD,
    TARGET_TYPE_FORM,
    TARGET_TYPE_GLOBAL,
    TARGET_TYPE_MODULE,
    TARGET_TYPES,
    source_for_product,
)
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2915)


class TestArticleValues(UnitCase):
    """文章状态与来源闭集。"""

    def test_statuses(self) -> None:
        """三态：草稿 / 已发布 / 已下架（下架不等于物理删）。"""
        assert list(ARTICLE_STATUSES) == [ARTICLE_STATUS_DRAFT, ARTICLE_STATUS_PUBLISHED, ARTICLE_STATUS_OFFLINE]
        assert list(ARTICLE_STATUSES) == ["draft", "published", "offline"]

    def test_sources_ordered_by_priority(self) -> None:
        """来源插入序即优先级：builtin > product > tenant。"""
        assert list(ARTICLE_SOURCES) == [ARTICLE_SOURCE_BUILTIN, ARTICLE_SOURCE_PRODUCT, ARTICLE_SOURCE_TENANT]
        assert [SOURCE_PRIORITY[item] for item in ARTICLE_SOURCES] == [0, 1, 2]

    def test_generated_and_feedback_values(self) -> None:
        """生成方式与反馈类型闭集。"""
        assert list(GENERATED_BY_VALUES) == [GENERATED_BY_MANUAL, GENERATED_BY_AI]
        assert list(FEEDBACK_VALUES) == [FEEDBACK_HELPFUL, FEEDBACK_UNHELPFUL]


class TestTargetAndPackageValues(UnitCase):
    """目标类型与帮助包状态闭集。"""

    def test_target_types(self) -> None:
        """五级目标类型（全局 / 模块 / 表单 / 字段 / 动作）。"""
        assert list(TARGET_TYPES) == [
            TARGET_TYPE_GLOBAL,
            TARGET_TYPE_MODULE,
            TARGET_TYPE_FORM,
            TARGET_TYPE_FIELD,
            TARGET_TYPE_ACTION,
        ]

    def test_package_statuses(self) -> None:
        """包状态三态与当前包格式版本。"""
        assert list(PACKAGE_STATUSES) == [
            PACKAGE_STATUS_LOADED,
            PACKAGE_STATUS_OUTDATED,
            PACKAGE_STATUS_UNLOADED,
        ]
        assert PACKAGE_SCHEMA_VERSION == 1


class TestSourceForProduct(UnitCase):
    """按产品键派发文章来源。"""

    def test_platform_key_is_builtin(self) -> None:
        """平台内建包归 builtin。"""
        assert source_for_product("platform") == ARTICLE_SOURCE_BUILTIN

    def test_other_product_is_product_source(self) -> None:
        """其他产品包归 product（租户自建不由此派生）。"""
        assert source_for_product("biz") == ARTICLE_SOURCE_PRODUCT
        assert source_for_product("mdm") == ARTICLE_SOURCE_PRODUCT

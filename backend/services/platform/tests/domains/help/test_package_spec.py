"""帮助包规格解析（Kiwi 3122）：清单与 includes 结构、校验和、分类与文章校验、两类过滤。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import (
    HelpAnchorUnresolvedError,
    HelpCategoryPathUnresolvedError,
    HelpPackageChecksumMismatchError,
    HelpPackageInvalidError,
)
from bms_core.help.anchors import HelpAnchorKind
from bms_core.help.values import ARTICLE_SOURCE_BUILTIN, ARTICLE_SOURCE_PRODUCT
from bms_platform.domains.help import constants, package_spec
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3122)

_CHECKSUM_PLACEHOLDER = "sha256:" + "0" * 64
_ARTICLE_RELATIVE = "articles/a.yaml"
_CATEGORY_RELATIVE = "categories.yaml"
_ACTION_KEY = "platform::::act"
_MISSING_KEY = "platform::::absent"


def _default_manifest() -> Any:
    """最小合法清单（一篇内联目标为 global 的文章）。

    Returns:
        Any: 清单映射。
    """
    return {
        "schema_version": 1,
        "product_key": "demo",
        "package_version": "1.0.0",
        "generated_at": "2026-01-01T00:00:00Z",
        "checksum": _CHECKSUM_PLACEHOLDER,
        "includes": {"articles": [_ARTICLE_RELATIVE]},
        "categories": [{"path": "指南", "sort": 1}],
    }


def _default_article() -> Any:
    """最小合法文章。

    Returns:
        Any: 文章映射。
    """
    return {
        "source_key": "demo.getting_started",
        "title": "快速开始",
        "category_path": "指南",
        "status": "published",
        "is_top": False,
        "targets": [{"type": "global"}],
        "locales": {"zh-CN": {"title": "快速开始", "content": "<p>正文</p>"}},
        "provenance": {"author": "manual"},
    }


def _write_yaml(root: Path, relative: str, payload: object) -> Path:
    """把映射写成 YAML 文件（必要时建目录）。

    Args:
        root: 包根目录。
        relative: 相对路径。
        payload: 内容。

    Returns:
        Path: 文件路径。
    """
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(yaml.safe_dump(payload, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return target


class _PackageFixture:
    """在用例临时目录造帮助包（只造文件，不碰库）。"""

    def __init__(self, root: Path) -> None:
        """初始化。

        Args:
            root: 包目录。
        """
        self.root = root

    def build(
        self,
        *,
        manifest: object | None = None,
        article: object | None = None,
        categories: object | None = None,
        seal: bool = True,
    ) -> Path:
        """写一个包并（缺省）回写校验和。

        Args:
            manifest: 清单映射（None 取缺省）。
            article: 文章映射（None 取缺省）。
            categories: 分类文件内容（None 表示不写分类文件）。
            seal: 是否回写校验和（False 时保留清单里的占位值，供「追加文件后再封存」）。

        Returns:
            Path: 包目录。
        """
        self.root.mkdir(parents=True, exist_ok=True)
        _write_yaml(self.root, "package.yaml", _default_manifest() if manifest is None else manifest)
        _write_yaml(self.root, _ARTICLE_RELATIVE, _default_article() if article is None else article)
        if categories is not None:
            _write_yaml(self.root, _CATEGORY_RELATIVE, categories)
        if seal:
            self.seal()
        return self.root

    def seal(self) -> str:
        """按当前文件内容回写校验和。

        Returns:
            str: 写入的校验和。
        """
        return package_spec.write_checksum(self.root)

    def manifest_text(self) -> str:
        """读清单原文。

        Returns:
            str: 清单文本。
        """
        return (self.root / "package.yaml").read_text(encoding="utf-8")

    def rewrite_manifest(self, text: str) -> None:
        """覆盖清单原文。

        Args:
            text: 新文本。
        """
        (self.root / "package.yaml").write_text(text, encoding="utf-8")


class TestManifestLevel(PlatformUnitCase):
    """整包级校验：清单 / includes / 校验和。"""

    def package(self, name: str = "pkg") -> _PackageFixture:
        """取本用例的包构造器。

        Args:
            name: 子目录名。

        Returns:
            _PackageFixture: 包构造器。
        """
        return _PackageFixture(self.workdir / name)

    async def test_minimal_package_loads(self) -> None:
        """最小合法包可解析：字段齐全、计数按声明、来源按产品键派生。"""
        spec = package_spec.load_package(self.package().build())

        assert spec.schema_version == 1
        assert spec.product_key == "demo"
        assert spec.package_version == "1.0.0"
        assert spec.version_tuple == (1, 0, 0)
        assert spec.declared_article_count == 1
        assert len(spec.categories) == 1
        assert spec.categories[0].path == "指南"
        assert spec.categories[0].sort == 1
        assert len(spec.articles) == 1
        assert spec.articles[0].source_key == "demo.getting_started"
        assert list(spec.articles[0].locales) == ["zh-CN"]
        assert not spec.warnings
        assert spec.source == ARTICLE_SOURCE_PRODUCT
        assert spec.is_builtin is False
        assert spec.generated_at is not None
        assert spec.generated_at.tzinfo is None

    async def test_platform_package_is_builtin(self) -> None:
        """`product_key = platform` 的包派生为内建来源。"""
        manifest = _default_manifest()
        manifest["product_key"] = "platform"

        spec = package_spec.load_package(self.package().build(manifest=manifest))

        assert spec.source == ARTICLE_SOURCE_BUILTIN
        assert spec.is_builtin is True

    async def test_manifest_missing(self) -> None:
        """清单不存在一律拒收。"""
        empty = self.workdir / "empty"
        empty.mkdir()

        with pytest.raises(HelpPackageInvalidError, match="清单不存在"):
            package_spec.load_package(empty)

    async def test_unknown_manifest_key(self) -> None:
        """清单出现未知键即拒收（防拼写错误被静默忽略）。"""
        manifest = _default_manifest()
        manifest["unknown_field"] = 1

        with pytest.raises(HelpPackageInvalidError, match="未知字段"):
            package_spec.load_package(self.package().build(manifest=manifest))

    async def test_unsupported_schema_version(self) -> None:
        """包格式版本不受支持即拒收。"""
        manifest = _default_manifest()
        manifest["schema_version"] = 2

        with pytest.raises(HelpPackageInvalidError, match="不支持的包格式版本"):
            package_spec.load_package(self.package().build(manifest=manifest))

    async def test_schema_version_must_be_int(self) -> None:
        """格式版本为布尔即拒收（不做隐式转换）。"""
        manifest = _default_manifest()
        manifest["schema_version"] = True

        with pytest.raises(HelpPackageInvalidError, match="须为整数"):
            package_spec.load_package(self.package().build(manifest=manifest))

    async def test_product_key_shape(self) -> None:
        """产品键须小写字母开头、仅小写字母 / 数字 / 下划线。"""
        manifest = _default_manifest()
        manifest["product_key"] = "Demo-App"

        with pytest.raises(HelpPackageInvalidError, match="product_key 非法"):
            package_spec.load_package(self.package().build(manifest=manifest))

    async def test_product_key_too_long(self) -> None:
        """产品键超过 64 字符拒收。"""
        manifest = _default_manifest()
        manifest["product_key"] = "a" * 65

        with pytest.raises(HelpPackageInvalidError, match="product_key 非法"):
            package_spec.load_package(self.package().build(manifest=manifest))

    async def test_package_version_shape(self) -> None:
        """包版本须为三段数字。"""
        manifest = _default_manifest()
        manifest["package_version"] = "1.0"

        with pytest.raises(HelpPackageInvalidError, match="package_version 非法"):
            package_spec.load_package(self.package().build(manifest=manifest))

    async def test_checksum_format(self) -> None:
        """校验和形态非法（非 sha256:64 位小写十六进制）拒收。"""
        manifest = _default_manifest()
        manifest["checksum"] = "md5:abc"

        with pytest.raises(HelpPackageChecksumMismatchError, match="checksum 格式非法"):
            package_spec.load_package(self.package().build(manifest=manifest, seal=False))

    async def test_checksum_mismatch(self) -> None:
        """内容改动后校验和对不上即拒收（校验和覆盖清单与被引文件）。"""
        fixture = self.package()
        root = fixture.build()
        _write_yaml(root, _ARTICLE_RELATIVE, {**_default_article(), "title": "改过的标题"})

        with pytest.raises(HelpPackageChecksumMismatchError, match="checksum 不符"):
            package_spec.load_package(root)

    async def test_includes_must_be_mapping(self) -> None:
        """`includes` 须为映射。"""
        manifest = _default_manifest()
        manifest["includes"] = [_ARTICLE_RELATIVE]

        with pytest.raises(HelpPackageInvalidError, match="includes 须为映射"):
            package_spec.load_package(self.package().build(manifest=manifest, seal=False))

    async def test_includes_unknown_key(self) -> None:
        """`includes` 出现未知键即拒收。"""
        manifest = _default_manifest()
        manifest["includes"] = {"articles": [_ARTICLE_RELATIVE], "extra": "x"}

        with pytest.raises(HelpPackageInvalidError, match="未知字段"):
            package_spec.load_package(self.package().build(manifest=manifest, seal=False))

    async def test_articles_list_required(self) -> None:
        """`includes.articles` 须为非空数组（空数组与缺失键分别拒收）。"""
        empty = _default_manifest()
        empty["includes"] = {"articles": []}
        missing = _default_manifest()
        missing["includes"] = {}

        with pytest.raises(HelpPackageInvalidError, match=r"includes\.articles 必填"):
            package_spec.load_package(self.package("empty").build(manifest=empty, seal=False))
        with pytest.raises(HelpPackageInvalidError, match="须为数组"):
            package_spec.load_package(self.package("missing").build(manifest=missing, seal=False))

    async def test_articles_list_must_be_list(self) -> None:
        """`includes.articles` 须为数组。"""
        manifest = _default_manifest()
        manifest["includes"] = {"articles": _ARTICLE_RELATIVE}

        with pytest.raises(HelpPackageInvalidError, match="须为数组"):
            package_spec.load_package(self.package().build(manifest=manifest, seal=False))

    async def test_articles_count_limit(self) -> None:
        """文章数超出上限即拒收。"""
        manifest = _default_manifest()
        manifest["includes"] = {
            "articles": [f"articles/{index}.yaml" for index in range(constants.MAX_ARTICLE_COUNT + 1)]
        }

        with pytest.raises(HelpPackageInvalidError, match="文章数超出上限"):
            package_spec.load_package(self.package().build(manifest=manifest, seal=False))

    async def test_articles_duplicate_reference(self) -> None:
        """`includes.articles` 重复引用同一文件拒收。"""
        manifest = _default_manifest()
        manifest["includes"] = {"articles": [_ARTICLE_RELATIVE, _ARTICLE_RELATIVE]}

        with pytest.raises(HelpPackageInvalidError, match="重复引用"):
            package_spec.load_package(self.package().build(manifest=manifest, seal=False))

    async def test_include_absolute_and_parent_paths(self) -> None:
        """绝对路径 / 盘符路径 / 含 `..` 的引用一律拒收。"""
        for index, value in enumerate(("/etc/passwd", "C:/temp/a.yaml", "../a.yaml")):
            manifest = _default_manifest()
            manifest["includes"] = {"articles": [value]}

            with pytest.raises(HelpPackageInvalidError):
                package_spec.load_package(self.package(f"abs{index}").build(manifest=manifest, seal=False))

    async def test_include_entry_must_be_non_empty_text(self) -> None:
        """`includes` 项为空串即拒收（空白引用等于没写）。"""
        manifest = _default_manifest()
        manifest["includes"] = {"articles": ["  "]}

        with pytest.raises(HelpPackageInvalidError, match="必填且须为非空字符串"):
            package_spec.load_package(self.package().build(manifest=manifest, seal=False))

    async def test_include_file_missing(self) -> None:
        """被引文件不存在即拒收。"""
        manifest = _default_manifest()
        manifest["includes"] = {"articles": ["articles/missing.yaml"]}

        with pytest.raises(HelpPackageInvalidError, match="文件不存在"):
            package_spec.load_package(self.package().build(manifest=manifest, seal=False))

    async def test_manifest_file_too_large(self) -> None:
        """清单超出文件大小上限即拒收。"""
        root = self.workdir / "big"
        root.mkdir()
        (root / "package.yaml").write_text("a: " + "x" * (constants.MAX_PACKAGE_FILE_BYTES + 1), encoding="utf-8")

        with pytest.raises(HelpPackageInvalidError, match="文件超出大小上限"):
            package_spec.load_package(root)

    async def test_manifest_yaml_syntax_error(self) -> None:
        """清单 YAML 语法错误转为业务异常。"""
        root = self.workdir / "broken"
        root.mkdir()
        (root / "package.yaml").write_text("schema_version: [", encoding="utf-8")

        with pytest.raises(HelpPackageInvalidError, match="YAML 语法错误"):
            package_spec.load_package(root)

    async def test_manifest_top_level_must_be_mapping(self) -> None:
        """清单顶层须为映射。"""
        root = self.workdir / "list"
        root.mkdir()
        (root / "package.yaml").write_text("- 1\n- 2\n", encoding="utf-8")

        with pytest.raises(HelpPackageInvalidError, match="顶层须为映射"):
            package_spec.load_package(root)


class TestCategories(PlatformUnitCase):
    """分类声明：内联与文件合并、路径与父级顺序、数量上限。"""

    def package(self, name: str = "cat") -> _PackageFixture:
        """取本用例的包构造器。

        Args:
            name: 子目录名。

        Returns:
            _PackageFixture: 包构造器。
        """
        return _PackageFixture(self.workdir / name)

    async def test_inline_categories_come_first(self) -> None:
        """内联分类在前、分类文件在后（合并顺序即声明顺序）。"""
        manifest = _default_manifest()
        manifest["categories"] = [{"path": "指南"}]
        manifest["includes"] = {"articles": [_ARTICLE_RELATIVE], "categories": _CATEGORY_RELATIVE}

        spec = package_spec.load_package(
            self.package().build(manifest=manifest, categories={"categories": [{"path": "指南/进阶", "sort": 2}]})
        )

        assert [item.path for item in spec.categories] == ["指南", "指南/进阶"]
        assert spec.categories[0].sort == 1
        assert spec.categories[1].sort == 2

    async def test_package_without_categories(self) -> None:
        """完全不声明分类时规格的分类清单为空（装载期不对分类做任何假设）。"""
        manifest = _default_manifest()
        manifest.pop("categories")

        spec = package_spec.load_package(self.package().build(manifest=manifest))

        assert not spec.categories

    async def test_duplicate_category_path(self) -> None:
        """同一路径重复声明拒收。"""
        manifest = _default_manifest()
        manifest["categories"] = [{"path": "指南"}, {"path": "指南"}]

        with pytest.raises(HelpPackageInvalidError, match="分类路径重复声明"):
            package_spec.load_package(self.package().build(manifest=manifest))

    async def test_parent_must_appear_first(self) -> None:
        """父级未先出现即拒收（装载按声明顺序落库）。"""
        manifest = _default_manifest()
        manifest["categories"] = [{"path": "指南/进阶"}, {"path": "指南"}]

        with pytest.raises(HelpPackageInvalidError, match="分类父级未先出现"):
            package_spec.load_package(self.package().build(manifest=manifest))

    async def test_category_path_shape(self) -> None:
        """分类路径空段 / 单段超长 / 总长超限一律拒收。"""
        for index, value in enumerate(("指南//进阶", "a" * 65, "/".join(["段"] * 200))):
            manifest = _default_manifest()
            manifest["categories"] = [{"path": value}]

            with pytest.raises(HelpPackageInvalidError, match="path"):
                package_spec.load_package(self.package(f"shape{index}").build(manifest=manifest))

    async def test_category_sort_must_be_int(self) -> None:
        """分类排序为布尔即拒收。"""
        manifest = _default_manifest()
        manifest["categories"] = [{"path": "指南", "sort": True}]

        with pytest.raises(HelpPackageInvalidError, match="sort 须为整数"):
            package_spec.load_package(self.package().build(manifest=manifest))

    async def test_category_unknown_key(self) -> None:
        """分类出现未知键即拒收。"""
        manifest = _default_manifest()
        manifest["categories"] = [{"path": "指南", "color": "red"}]

        with pytest.raises(HelpPackageInvalidError, match="未知字段"):
            package_spec.load_package(self.package().build(manifest=manifest))

    async def test_category_count_limit(self) -> None:
        """分类数超出上限即拒收。"""
        manifest = _default_manifest()
        manifest["categories"] = [{"path": f"分类{index}"} for index in range(constants.MAX_CATEGORY_COUNT + 1)]

        with pytest.raises(HelpPackageInvalidError, match="分类数超出上限"):
            package_spec.load_package(self.package().build(manifest=manifest))

    async def test_category_file_items_must_be_list(self) -> None:
        """分类文件里的 `categories` 须为数组。"""
        manifest = _default_manifest()
        manifest["includes"] = {"articles": [_ARTICLE_RELATIVE], "categories": _CATEGORY_RELATIVE}
        fixture = self.package()
        root = fixture.build(manifest=manifest, seal=False)
        _write_yaml(root, _CATEGORY_RELATIVE, {"categories": {"path": "指南"}})
        fixture.seal()

        with pytest.raises(HelpPackageInvalidError, match="须为数组"):
            package_spec.load_package(root)


class TestArticles(PlatformUnitCase):
    """文章级校验：结构 / 目标 / 语言 / 来源留痕 / 宽松模式 / 包内冲突。"""

    def package(self, name: str = "art") -> _PackageFixture:
        """取本用例的包构造器。

        Args:
            name: 子目录名。

        Returns:
            _PackageFixture: 包构造器。
        """
        return _PackageFixture(self.workdir / name)

    async def test_article_missing_key(self) -> None:
        """文章缺必填键即拒收。"""
        article = _default_article()
        article.pop("category_path")

        with pytest.raises(HelpPackageInvalidError, match="category_path"):
            package_spec.load_package(self.package().build(article=article))

    async def test_article_unknown_key(self) -> None:
        """文章出现未知键即拒收。"""
        article = _default_article()
        article["summary"] = "x"

        with pytest.raises(HelpPackageInvalidError, match="未知字段"):
            package_spec.load_package(self.package().build(article=article))

    async def test_source_key_shape(self) -> None:
        """来源键须至少两段点分小写（无点 / 大写 / 超长均拒收）。"""
        for index, value in enumerate(("nodot", "Demo.a", "a." + "b" * 130)):
            article = _default_article()
            article["source_key"] = value

            with pytest.raises(HelpPackageInvalidError, match="source_key 非法"):
                package_spec.load_package(self.package(f"key{index}").build(article=article))

    async def test_article_status_limited_to_published_and_offline(self) -> None:
        """包内文章状态只允许 published / offline（草稿不进包）。"""
        article = _default_article()
        article["status"] = "draft"

        with pytest.raises(HelpPackageInvalidError, match="status 非法"):
            package_spec.load_package(self.package().build(article=article))

    async def test_is_top_must_be_bool(self) -> None:
        """置顶标记须为布尔。"""
        article = _default_article()
        article["is_top"] = "yes"

        with pytest.raises(HelpPackageInvalidError, match="is_top 须为布尔"):
            package_spec.load_package(self.package().build(article=article))

    async def test_targets_must_be_non_empty_list(self) -> None:
        """目标必填且非空。"""
        article = _default_article()
        article["targets"] = []

        with pytest.raises(HelpPackageInvalidError, match="targets 必填"):
            package_spec.load_package(self.package().build(article=article))

    async def test_target_unknown_type(self) -> None:
        """目标类型不在值域内即拒收。"""
        article = _default_article()
        article["targets"] = [{"type": "menu", "key": "prod:mod:::"}]

        with pytest.raises(HelpPackageInvalidError, match="type 非法"):
            package_spec.load_package(self.package().build(article=article))

    async def test_target_key_shape_mismatch(self) -> None:
        """目标键形态与类型不符即拒收。"""
        article = _default_article()
        article["targets"] = [{"type": "module", "key": "platform::::act"}]

        with pytest.raises(HelpPackageInvalidError, match="与目标类型不匹配"):
            package_spec.load_package(self.package().build(article=article))

    async def test_target_duplicate(self) -> None:
        """同一篇文章的目标重复即拒收。"""
        article = _default_article()
        article["targets"] = [{"type": "global"}, {"type": "global", "key": "ignored"}]

        with pytest.raises(HelpPackageInvalidError, match="targets 重复"):
            package_spec.load_package(self.package().build(article=article))

    async def test_global_target_ignores_key(self) -> None:
        """全局目标不引用锚点，键一律归一为空串。"""
        article = _default_article()
        article["targets"] = [{"type": "global", "key": "whatever"}]

        spec = package_spec.load_package(self.package().build(article=article))

        assert [(item.target_type, item.target_key) for item in spec.articles[0].targets] == [("global", "")]

    async def test_action_target_keeps_key(self) -> None:
        """动作目标保留锚点原值（形态校验只看形状，存在性留给过滤阶段）。"""
        article = _default_article()
        article["targets"] = [{"type": "action", "key": _ACTION_KEY}]

        spec = package_spec.load_package(self.package().build(article=article))

        assert spec.articles[0].targets[0].target_key == _ACTION_KEY

    async def test_locales_required(self) -> None:
        """语言文案必填且非空。"""
        article = _default_article()
        article["locales"] = {}

        with pytest.raises(HelpPackageInvalidError, match="locales 须为"):
            package_spec.load_package(self.package().build(article=article))

    async def test_locales_count_limit(self) -> None:
        """语言数超出上限即拒收。"""
        article = _default_article()
        article["locales"] = {
            f"l{index}": {"title": "标题", "content": "<p>正文</p>"} for index in range(constants.MAX_LOCALE_COUNT + 1)
        }

        with pytest.raises(HelpPackageInvalidError, match="locales 须为"):
            package_spec.load_package(self.package().build(article=article))

    async def test_locale_code_invalid(self) -> None:
        """语言标识非法即拒收。"""
        article = _default_article()
        article["locales"] = {"123": {"title": "标题", "content": "<p>正文</p>"}}

        with pytest.raises(HelpPackageInvalidError, match="语言非法"):
            package_spec.load_package(self.package().build(article=article))

    async def test_locale_text_unknown_key(self) -> None:
        """单语言文案出现未知键即拒收。"""
        article = _default_article()
        article["locales"] = {"zh-CN": {"title": "标题", "content": "<p>正文</p>", "summary": "x"}}

        with pytest.raises(HelpPackageInvalidError, match="未知字段"):
            package_spec.load_package(self.package().build(article=article))

    async def test_locale_title_too_long(self) -> None:
        """标题超出上限即拒收。"""
        article = _default_article()
        article["locales"] = {"zh-CN": {"title": "标" * (constants.MAX_TITLE_LENGTH + 1), "content": "<p>正文</p>"}}

        with pytest.raises(HelpPackageInvalidError, match="title 超出"):
            package_spec.load_package(self.package().build(article=article))

    async def test_locale_content_sanitized_to_empty(self) -> None:
        """正文清洗后为空即拒收（脚本标签被整段移除）。"""
        article = _default_article()
        article["locales"] = {"zh-CN": {"title": "标题", "content": "<script>alert(1)</script>"}}

        with pytest.raises(HelpPackageInvalidError, match="清洗后为空"):
            package_spec.load_package(self.package().build(article=article))

    async def test_locale_content_too_large(self) -> None:
        """清洗后正文超出字节上限即拒收。"""
        article = _default_article()
        article["locales"] = {
            "zh-CN": {"title": "标题", "content": "<p>" + "a" * (constants.MAX_ARTICLE_CONTENT_BYTES + 1) + "</p>"}
        }

        with pytest.raises(HelpPackageInvalidError, match="字节"):
            package_spec.load_package(self.package().build(article=article))

    async def test_locale_duplicate_after_normalize(self) -> None:
        """语言标识归一后重复即拒收（`zh-cn` 与 `zh-CN` 视为同一语言）。"""
        article = _default_article()
        article["locales"] = {
            "zh-cn": {"title": "标题", "content": "<p>正文</p>"},
            "zh-CN": {"title": "标题", "content": "<p>正文</p>"},
        }

        with pytest.raises(HelpPackageInvalidError, match="语言重复"):
            package_spec.load_package(self.package().build(article=article))

    async def test_provenance_required(self) -> None:
        """来源留痕必填。"""
        article = _default_article()
        article.pop("provenance")

        with pytest.raises(HelpPackageInvalidError, match="provenance"):
            package_spec.load_package(self.package().build(article=article))

    async def test_provenance_author_domain(self) -> None:
        """作者只允许 manual / ai。"""
        article = _default_article()
        article["provenance"] = {"author": "robot"}

        with pytest.raises(HelpPackageInvalidError, match="author 非法"):
            package_spec.load_package(self.package().build(article=article))

    async def test_provenance_ai_needs_model_and_reviewer(self) -> None:
        """AI 来源必须带模型与审核人。"""
        article = _default_article()
        article["provenance"] = {"author": "ai", "model": "gpt"}

        with pytest.raises(HelpPackageInvalidError, match="model 与 reviewed_by 必填"):
            package_spec.load_package(self.package().build(article=article))

    async def test_provenance_optional_text_must_be_string(self) -> None:
        """可选文本字段类型不对即拒收。"""
        article = _default_article()
        article["provenance"] = {"author": "manual", "model": 5}

        with pytest.raises(HelpPackageInvalidError, match="可选文本须为字符串"):
            package_spec.load_package(self.package().build(article=article))

    async def test_lenient_skips_invalid_article(self) -> None:
        """宽松模式跳过无效文章并记告警（严格模式拒收整包）。"""
        article = _default_article()
        article["status"] = "draft"
        root = self.package().build(article=article)

        spec = package_spec.load_package(root, lenient=True)

        assert not spec.articles
        assert spec.declared_article_count == 1
        assert len(spec.warnings) == 1
        with pytest.raises(HelpPackageInvalidError, match="帮助包文章非法"):
            package_spec.load_package(root, lenient=False)

    async def test_lenient_skips_duplicate_source_key(self) -> None:
        """宽松模式下同包内来源键重复只保留首篇并告警，严格模式拒收。"""
        manifest = _default_manifest()
        manifest["includes"] = {"articles": [_ARTICLE_RELATIVE, "articles/b.yaml"]}
        fixture = self.package()
        root = fixture.build(manifest=manifest, seal=False)
        _write_yaml(root, "articles/b.yaml", _default_article())
        fixture.seal()

        lenient = package_spec.load_package(root, lenient=True)

        assert len(lenient.articles) == 1
        assert any("source_key 重复" in item for item in lenient.warnings)
        with pytest.raises(HelpPackageInvalidError, match="source_key 重复"):
            package_spec.load_package(root, lenient=False)

    async def test_two_articles_same_target_rejected(self) -> None:
        """包内多篇文章指向同一目标即拒收（目标唯一性在包内先判一次）。"""
        manifest = _default_manifest()
        manifest["includes"] = {"articles": [_ARTICLE_RELATIVE, "articles/b.yaml"]}
        fixture = self.package("conflict")
        root = fixture.build(manifest=manifest, seal=False)
        _write_yaml(root, "articles/b.yaml", {**_default_article(), "source_key": "demo.another"})
        fixture.seal()

        with pytest.raises(HelpPackageInvalidError, match="多篇文章指向同一目标"):
            package_spec.load_package(root)


class TestChecksumAndVersion(PlatformUnitCase):
    """校验和计算 / 回写与版本解析。"""

    def package(self, name: str = "sum") -> _PackageFixture:
        """取本用例的包构造器。

        Args:
            name: 子目录名。

        Returns:
            _PackageFixture: 包构造器。
        """
        return _PackageFixture(self.workdir / name)

    async def test_compute_without_checksum_line(self) -> None:
        """清单未填校验和也能算（回写前先算）。"""
        manifest = _default_manifest()
        manifest.pop("checksum")

        checksum = package_spec.compute_checksum(self.package().build(manifest=manifest, seal=False))

        assert checksum.startswith("sha256:")
        assert len(checksum) == len("sha256:") + 64

    async def test_write_replaces_existing_line(self) -> None:
        """回写只替换 `checksum:` 行，其余内容与换行风格保留。"""
        fixture = self.package()
        root = fixture.build(seal=False)
        fixture.rewrite_manifest(fixture.manifest_text().replace("\n", "\r\n"))

        checksum = fixture.seal()
        text = (root / "package.yaml").read_bytes().decode("utf-8")

        assert f"checksum: {checksum}" in text
        assert "\r\n" in text
        assert package_spec.compute_checksum(root) == checksum

    async def test_write_appends_when_absent(self) -> None:
        """清单没有 `checksum:` 行时追加在末尾。"""
        manifest = _default_manifest()
        manifest.pop("checksum")
        fixture = self.package()
        fixture.build(manifest=manifest, seal=False)

        checksum = fixture.seal()

        assert fixture.manifest_text().rstrip().endswith(f"checksum: {checksum}")

    async def test_parse_version(self) -> None:
        """版本解析三段数字（非法形态拒收）。"""
        assert package_spec.parse_version("1.2.3") == (1, 2, 3)
        with pytest.raises(HelpPackageInvalidError, match="package_version 非法"):
            package_spec.parse_version("1.2.3.4")


class TestAnchorFilter(PlatformUnitCase):
    """按平台锚点清单过滤文章。"""

    def spec(self) -> Any:
        """造三篇文章的规格（两篇可解析、一篇锚点缺失）。

        Returns:
            Any: 包规格。
        """
        manifest = _default_manifest()
        manifest["includes"] = {"articles": [_ARTICLE_RELATIVE, "articles/b.yaml", "articles/c.yaml"]}
        fixture = _PackageFixture(self.workdir / "anchor")
        root = fixture.build(manifest=manifest, seal=False)
        _write_yaml(
            root, _ARTICLE_RELATIVE, {**_default_article(), "targets": [{"type": "action", "key": _ACTION_KEY}]}
        )
        _write_yaml(
            root,
            "articles/b.yaml",
            {**_default_article(), "source_key": "demo.second", "targets": [{"type": "global"}]},
        )
        _write_yaml(
            root,
            "articles/c.yaml",
            {**_default_article(), "source_key": "demo.third", "targets": [{"type": "action", "key": _MISSING_KEY}]},
        )
        fixture.seal()
        return package_spec.load_package(root)

    async def test_all_resolvable_returns_same_spec(self) -> None:
        """全部可解析时原样返回同一个规格对象（不做无谓复制）。"""
        manifest = _default_manifest()
        manifest["includes"] = {"articles": [_ARTICLE_RELATIVE, "articles/b.yaml"]}
        fixture = _PackageFixture(self.workdir / "anchor-ok")
        root = fixture.build(manifest=manifest, seal=False)
        _write_yaml(
            root, _ARTICLE_RELATIVE, {**_default_article(), "targets": [{"type": "action", "key": _ACTION_KEY}]}
        )
        _write_yaml(
            root,
            "articles/b.yaml",
            {**_default_article(), "source_key": "demo.second", "targets": [{"type": "global"}]},
        )
        fixture.seal()
        spec = package_spec.load_package(root)

        filtered = package_spec.filter_unknown_targets(
            spec, ConcurrentStableDict({_ACTION_KEY: HelpAnchorKind.ACTION}), lenient=False
        )

        assert filtered is spec

    async def test_lenient_filters_and_warns(self) -> None:
        """宽松模式剔除不可解析的文章并追加告警。"""
        spec = self.spec()

        filtered = package_spec.filter_unknown_targets(
            spec, ConcurrentStableDict({_ACTION_KEY: HelpAnchorKind.ACTION}), lenient=True
        )

        assert [item.source_key for item in filtered.articles] == ["demo.getting_started", "demo.second"]
        assert any("锚点不存在" in item for item in filtered.warnings)
        assert filtered.declared_article_count == spec.declared_article_count

    async def test_strict_rejects_with_details(self) -> None:
        """严格模式汇总全部不可解析项后拒收。"""
        spec = self.spec()

        with pytest.raises(HelpAnchorUnresolvedError) as caught:
            package_spec.filter_unknown_targets(
                spec, ConcurrentStableDict({_ACTION_KEY: HelpAnchorKind.ACTION}), lenient=False
            )

        assert caught.value.data
        assert "demo.third" in str(caught.value)


class TestTenantFilter(PlatformUnitCase):
    """按租户默认语言与分类路径过滤文章。"""

    def spec(self, name: str = "tenant", *, english_only: bool = True, orphan: bool = True) -> Any:
        """造三篇文章的规格：中文正常、可选的仅英文、可选的分类未声明。

        Args:
            name: 包目录名。
            english_only: 第二篇是否只带英文（缺租户默认语言）。
            orphan: 第三篇是否指向未声明分类。

        Returns:
            Any: 包规格。
        """
        manifest = _default_manifest()
        manifest["categories"] = [{"path": "指南"}]
        manifest["includes"] = {"articles": [_ARTICLE_RELATIVE, "articles/b.yaml", "articles/c.yaml"]}
        fixture = _PackageFixture(self.workdir / name)
        root = fixture.build(manifest=manifest, seal=False)
        _write_yaml(root, _ARTICLE_RELATIVE, _default_article())
        second_locales = (
            {"en-US": {"title": "Start", "content": "<p>body</p>"}}
            if english_only
            else {"zh-CN": {"title": "进阶", "content": "<p>正文</p>"}}
        )
        _write_yaml(
            root,
            "articles/b.yaml",
            {
                **_default_article(),
                "source_key": "demo.second",
                "locales": second_locales,
                "targets": [{"type": "action", "key": "platform::::second"}],
            },
        )
        _write_yaml(
            root,
            "articles/c.yaml",
            {
                **_default_article(),
                "source_key": "demo.third",
                "category_path": "未声明" if orphan else "指南",
                "targets": [{"type": "action", "key": "platform::::third"}],
                "locales": {
                    "zh-CN": {"title": "第三篇", "content": "<p>正文</p>"},
                    "en-US": {"title": "Third", "content": "<p>body</p>"},
                },
            },
        )
        fixture.seal()
        return package_spec.load_package(root)

    async def test_all_kept_returns_same_spec(self) -> None:
        """全部命中时原样返回同一规格（不做无谓复制）。"""
        spec = self.spec("all-valid", english_only=False, orphan=False)

        filtered = package_spec.filter_for_tenant(
            spec, default_locale="zh-CN", category_paths=ConcurrentStableList(("指南",)), lenient=False
        )

        assert filtered is spec

    async def test_lenient_uses_known_paths_and_warns(self) -> None:
        """宽松模式按已知路径过滤并同时记录两类告警。"""
        spec = self.spec()

        filtered = package_spec.filter_for_tenant(
            spec, default_locale="zh-CN", category_paths=ConcurrentStableList(("指南",)), lenient=True
        )

        assert [item.source_key for item in filtered.articles] == ["demo.getting_started"]
        assert any("缺少租户默认语言" in item for item in filtered.warnings)
        assert any("分类路径不可解析" in item for item in filtered.warnings)

    async def test_strict_rejects_missing_locale(self) -> None:
        """严格模式下缺默认语言即拒收（先判语言）。"""
        spec = self.spec()

        with pytest.raises(HelpPackageInvalidError, match="缺少租户默认语言"):
            package_spec.filter_for_tenant(
                spec, default_locale="zh-CN", category_paths=ConcurrentStableList(("指南", "未声明")), lenient=False
            )

    async def test_strict_rejects_unknown_category(self) -> None:
        """严格模式下分类路径不可解析即拒收（语言齐备时只剩分类问题）。"""
        spec = self.spec("orphan-only", english_only=False)

        with pytest.raises(HelpCategoryPathUnresolvedError, match="分类路径不可解析"):
            package_spec.filter_for_tenant(
                spec, default_locale="zh-CN", category_paths=ConcurrentStableList(("指南",)), lenient=False
            )


class TestGeneratedAt(PlatformUnitCase):
    """清单生成时间的三种可接受形态与非法形态。"""

    async def test_accepts_string_and_date(self) -> None:
        """ISO 字符串 / 日期都能解析为 naive UTC。"""
        for index, (value, expected) in enumerate(
            (
                ("2026-02-03T04:05:06Z", (2026, 2, 3, 4, 5, 6)),
                ("2026-02-03", (2026, 2, 3, 0, 0, 0)),
            )
        ):
            manifest = _default_manifest()
            manifest["generated_at"] = value
            root = _PackageFixture(self.workdir / f"dt{index}").build(manifest=manifest)

            spec = package_spec.load_package(root)

            assert spec.generated_at is not None
            assert spec.generated_at.tzinfo is None
            assert (
                spec.generated_at.year,
                spec.generated_at.month,
                spec.generated_at.day,
                spec.generated_at.hour,
                spec.generated_at.minute,
                spec.generated_at.second,
            ) == expected

    async def test_accepts_native_timestamp_objects(self) -> None:
        """清单里写成原生时间戳（YAML 解析为 `datetime` / `date`）时同样归一为 naive UTC。"""
        for index, (raw, expected) in enumerate(
            (
                ("2026-02-03T04:05:06Z", (2026, 2, 3, 4, 5, 6)),
                ("2026-02-03", (2026, 2, 3, 0, 0, 0)),
            )
        ):
            fixture = _PackageFixture(self.workdir / f"native{index}")
            root = fixture.build(seal=False)
            original = fixture.manifest_text()
            quoted = next(line for line in original.splitlines() if line.startswith("generated_at:"))
            fixture.rewrite_manifest(original.replace(quoted, f"generated_at: {raw}"))
            fixture.seal()

            spec = package_spec.load_package(root)

            assert spec.generated_at is not None
            assert spec.generated_at.tzinfo is None
            assert (
                spec.generated_at.year,
                spec.generated_at.month,
                spec.generated_at.day,
                spec.generated_at.hour,
                spec.generated_at.minute,
                spec.generated_at.second,
            ) == expected

    async def test_absent_generated_at(self) -> None:
        """未提供生成时间时为 None。"""
        manifest = _default_manifest()
        manifest.pop("generated_at")

        spec = package_spec.load_package(_PackageFixture(self.workdir / "no-dt").build(manifest=manifest))

        assert spec.generated_at is None

    async def test_invalid_generated_at(self) -> None:
        """非法时间形态（数字 / 非法字符串）一律拒收。"""
        for index, value in enumerate((5, "not-a-time")):
            manifest = _default_manifest()
            manifest["generated_at"] = value
            root = _PackageFixture(self.workdir / f"bad{index}").build(manifest=manifest, seal=False)

            with pytest.raises(HelpPackageInvalidError, match="generated_at 非法"):
                package_spec.load_package(root)

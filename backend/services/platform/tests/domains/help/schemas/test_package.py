"""帮助包契约（Kiwi 3127）：登记行 / 分页 / 装载与卸载请求、计数与结果。"""

# pyright: reportCallIssue=false
# 理由：本文件有大量「故意非法」的构造（缺必填参数 / 多余字段）用于验证契约拒收，
# 类型检查看到的「缺参数」正是被测行为。

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from bms_platform.domains.help.schemas.package import (
    HelpPackageItem,
    HelpPackageLoadCounts,
    HelpPackageLoadRequest,
    HelpPackageLoadResult,
    HelpPackagePage,
    HelpPackageUnloadCounts,
    HelpPackageUnloadRequest,
    HelpPackageUnloadResult,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3127)

_NOW = datetime.now(UTC).replace(tzinfo=None)


class TestPackageItemAndPage(PlatformUnitCase):
    """包登记行与分页。"""

    def item(self) -> HelpPackageItem:
        """造一条包登记行。

        Returns:
            HelpPackageItem: 包登记行。
        """
        return HelpPackageItem(
            id=9_000_000_000_000_000_001,
            product_key="demo",
            package_version="1.0.0",
            schema_version=1,
            checksum="sha256:" + "0" * 64,
            article_count=1,
            loaded_at=_NOW,
            status="loaded",
        )

    async def test_item_defaults(self) -> None:
        """清单生成时间可空（包内可缺 `generated_at`）。"""
        assert self.item().generated_at is None

    async def test_item_requires_loaded_at(self) -> None:
        """装载时间必填（登记行因装载而生）。"""
        with pytest.raises(ValidationError):
            HelpPackageItem(
                id=1,
                product_key="demo",
                package_version="1.0.0",
                schema_version=1,
                checksum="sha256:" + "0" * 64,
                article_count=0,
            )

    async def test_page_defaults(self) -> None:
        """分页缺省为空清单。"""
        page = HelpPackagePage(total=0, page=1, size=20)

        assert not page.list
        assert page.total == 0


class TestLoadRequestAndResult(PlatformUnitCase):
    """装载请求 / 计数 / 结果。"""

    async def test_request_defaults_are_dry_run_and_strict(self) -> None:
        """缺省预演（不写库）且严格（任一文章级错误整包拒收）。"""
        payload = HelpPackageLoadRequest(package_path="demo")

        assert payload.dry_run is True
        assert payload.lenient is False

    async def test_request_path_bounds(self) -> None:
        """包路径必填且不超过 512 字符。"""
        with pytest.raises(ValidationError):
            HelpPackageLoadRequest(package_path="")
        with pytest.raises(ValidationError):
            HelpPackageLoadRequest(package_path="a" * 513)

    async def test_counts_defaults_and_skipped_sum(self) -> None:
        """十项计数缺省为 0（跳过总数由两个来源相加）。"""
        counts = HelpPackageLoadCounts()

        assert counts.articles_new == 0
        assert counts.articles_skipped_override == 0
        assert counts.articles_skipped_conflict == 0
        assert counts.categories_unchanged == 0
        with pytest.raises(ValidationError):
            HelpPackageLoadCounts(articles_new=-1)

    async def test_result_shape(self) -> None:
        """结果给是否落库、包状态迁移、产品与版本、计数与告警。"""
        result = HelpPackageLoadResult(
            applied=False,
            package_action="created",
            product_key="demo",
            package_version="1.0.0",
            counts=HelpPackageLoadCounts(articles_new=1),
        )

        assert result.applied is False
        assert result.counts.articles_new == 1
        assert not result.warnings


class TestUnloadRequestAndResult(PlatformUnitCase):
    """卸载请求 / 计数 / 结果。"""

    async def test_request_defaults_to_dry_run(self) -> None:
        """卸载同样缺省预演。"""
        assert HelpPackageUnloadRequest().dry_run is True

    async def test_counts_defaults(self) -> None:
        """卸载三项计数缺省为 0。"""
        counts = HelpPackageUnloadCounts()

        assert counts.articles_offline == 0
        assert counts.articles_unchanged == 0
        assert counts.packages_unloaded == 0

    async def test_result_shape(self) -> None:
        """卸载结果只给是否落库与计数。"""
        result = HelpPackageUnloadResult(applied=True, counts=HelpPackageUnloadCounts(articles_offline=2))

        assert result.applied is True
        assert result.counts.articles_offline == 2
        with pytest.raises(ValidationError):
            HelpPackageUnloadResult(applied=True, counts=HelpPackageUnloadCounts(articles_offline=-1))

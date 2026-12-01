"""帮助包管理服务（Kiwi 3135）：装载根路径约束、计划器共用、锚点归集、缓存版本与卸载。"""

# pyright: reportPrivateUsage=false
# 理由：路径解析（`_resolve_path`）只服务本服务的入参归一，无外部出口；越界判定只能直调它验证。

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from bms_core.cache.memory import MemoryCacheRegion
from bms_core.core.exceptions import HelpPackageNotLoadedError, HelpPackagePathInvalidError, ParamError
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_core.help.cache import content_version
from bms_platform.domains.help import package_spec
from bms_platform.domains.help.services.package_admin import HelpPackageAdminService
from tests_support.cases import PlatformDualDbCase

pytestmark = pytest.mark.kiwi_id(3135)


class _AdminCase(PlatformDualDbCase):
    """包管理用例共用装配：装载根固定为本用例临时目录。"""

    def product(self) -> str:
        """本用例的产品键。

        Returns:
            str: 产品键。
        """
        return f"{self.ns.prefix}p"

    def category(self) -> str:
        """本用例的分类路径。

        Returns:
            str: 分类路径。
        """
        return self.ns.code("cat")

    async def build(self, *, name: str = "pkg", version: str = "1.0.0", target_key: str | None = None) -> Path:
        """在装载根下造一个帮助包（目标用本用例独占锚点，避免与他人的 global 目标相撞）。

        Args:
            name: 子目录名。
            version: 包版本。
            target_key: 目标锚点（None 时现造一个动作码锚点）。

        Returns:
            Path: 包目录。
        """
        package_dir = self.workdir / name
        package_dir.mkdir(parents=True, exist_ok=True)
        resolved = target_key or await self.create_action_anchor()
        target = {"type": "action", "key": resolved}
        article = {
            "source_key": f"{self.product()}.art",
            "title": "标题",
            "category_path": self.category(),
            "status": "published",
            "targets": [target],
            "locales": {"zh-CN": {"title": "标题", "content": "<p>正文</p>"}},
            "provenance": {"author": "manual"},
        }
        manifest = {
            "schema_version": 1,
            "product_key": self.product(),
            "package_version": version,
            "checksum": "sha256:" + "0" * 64,
            "includes": {"articles": ["articles/0.yaml"]},
            "categories": [{"path": self.category(), "sort": 1}],
        }
        (package_dir / "package.yaml").write_text(
            yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False), encoding="utf-8"
        )
        (package_dir / "articles").mkdir(exist_ok=True)
        (package_dir / "articles" / "0.yaml").write_text(
            yaml.safe_dump(article, allow_unicode=True, sort_keys=False), encoding="utf-8"
        )
        package_spec.write_checksum(package_dir)
        return package_dir

    def service(self, *, cache: MemoryCacheRegion | None = None) -> HelpPackageAdminService:
        """构造包管理服务。

        Args:
            cache: 缓存 Region（None 取进程内实现）。

        Returns:
            HelpPackageAdminService: 服务实例。
        """
        return HelpPackageAdminService(
            session=self.session,
            platform_session=self.platform_session,
            uow=DbUnitOfWork(self.session),
            cache=cache or MemoryCacheRegion(),
            root=str(self.workdir),
        )


class TestListing(_AdminCase):
    """包登记列表。"""

    async def test_list_filters_and_mapping(self) -> None:
        """按产品键与状态筛选，契约字段逐项映射。"""
        await self.create_help_package(suffix="pkg", version="1.0.0")
        await self.create_help_package(suffix="pkg", version="2.0.0", status="unloaded")

        page = await self.service().list_packages(product_key=self.ns.code("pkg"), status="unloaded", page=1, size=10)

        assert page.total == 1
        assert page.list[0].package_version == "2.0.0"
        assert page.list[0].status == "unloaded"
        assert page.list[0].product_key == self.ns.code("pkg")
        assert page.list[0].schema_version == 1
        assert page.page == 1

    async def test_list_without_filters(self) -> None:
        """不传筛选时返回全部产品（包含性断言，不依赖全表条数）。"""
        created = await self.create_help_package(suffix="pkg")

        page = await self.service().list_packages(product_key=None, status=None, page=1, size=200)

        assert int(created.id) in {int(item.id) for item in page.list}


class TestPathResolution(_AdminCase):
    """装载根路径约束（端点入口的唯一守门）。"""

    async def test_guards(self) -> None:
        """绝对路径 / 越界 / 根目录自身 / 不存在一律 40021。"""
        service = self.service()
        await self.build()

        for value in (str(self.workdir), "../outside", "", "absent"):
            with pytest.raises(HelpPackagePathInvalidError):
                service._resolve_path(value)

    async def test_accepts_package_directory_and_manifest(self) -> None:
        """目录与清单文件两种入参都能解析到清单。"""
        service = self.service()
        package_dir = await self.build()

        assert service._resolve_path("pkg") == package_dir.resolve()
        assert service._resolve_path("pkg/package.yaml") == (package_dir / "package.yaml").resolve()


class TestLoading(_AdminCase):
    """装载：预演 / 实跑、锚点归集与缓存版本。"""

    async def test_dry_run_then_apply_bumps_version(self) -> None:
        """预演不写库也不失效缓存；实跑落库并递增内容版本。"""
        cache = MemoryCacheRegion()
        service = self.service(cache=cache)
        await self.build()

        dry = await service.load(package_path="pkg", dry_run=True, lenient=False)
        version_after_dry = await content_version(cache, tenant=None)
        applied = await service.load(package_path="pkg", dry_run=False, lenient=False)
        version_after_apply = await content_version(cache, tenant=None)

        assert dry.applied is False
        assert dry.counts.articles_new == 1
        assert version_after_dry == 0
        assert applied.applied is True
        assert applied.package_action == "created"
        assert version_after_apply == 1

    async def test_unchanged_does_not_bump(self) -> None:
        """同版本同校验和的重复装载不递增内容版本（零变更）。"""
        cache = MemoryCacheRegion()
        service = self.service(cache=cache)
        await self.build()
        await service.load(package_path="pkg", dry_run=False, lenient=False)
        before = await content_version(cache, tenant=None)

        again = await service.load(package_path="pkg", dry_run=False, lenient=False)

        assert again.package_action == "unchanged"
        assert await content_version(cache, tenant=None) == before

    async def test_uses_platform_anchors(self) -> None:
        """装载期锚点清单取自平台库：库里登记的锚点让目标可解析。"""
        key = await self.create_action_anchor()
        service = self.service()
        await self.build(target_key=key)

        outcome = await service.load(package_path="pkg", dry_run=False, lenient=False)

        assert outcome.package_action == "created"
        assert outcome.counts.articles_new == 1
        assert outcome.product_key == self.product()
        assert list(outcome.warnings) == []

    async def test_load_result_maps_counts(self) -> None:
        """结果计数与包状态逐项透传（预演也返回完整计数）。"""
        service = self.service()
        await self.build()

        outcome = await service.load(package_path="pkg", dry_run=True, lenient=False)

        assert outcome.counts.categories_created == 1
        assert outcome.counts.categories_unchanged == 0
        assert outcome.counts.articles_skipped == 0


class TestUnloading(_AdminCase):
    """卸载：空产品键、未装载、成功与预演。"""

    async def test_guards(self) -> None:
        """空产品键即参数错误、未装载即 40012。"""
        service = self.service()

        with pytest.raises(ParamError):
            await service.unload(product_key="   ", dry_run=False)
        with pytest.raises(HelpPackageNotLoadedError):
            await service.unload(product_key=self.product(), dry_run=False)

    async def test_success_bumps_version(self) -> None:
        """卸载实跑：下线文章、置包行卸载并失效缓存。"""
        cache = MemoryCacheRegion()
        service = self.service(cache=cache)
        await self.build()
        await service.load(package_path="pkg", dry_run=False, lenient=False)
        before = await content_version(cache, tenant=None)

        outcome = await service.unload(product_key=self.product(), dry_run=False)

        assert outcome.applied is True
        assert outcome.counts.articles_offline == 1
        assert outcome.counts.packages_unloaded == 1
        assert await content_version(cache, tenant=None) > before

    async def test_dry_run_does_not_bump(self) -> None:
        """预演卸载不写库也不失效缓存。"""
        cache = MemoryCacheRegion()
        service = self.service(cache=cache)
        await self.build()
        await service.load(package_path="pkg", dry_run=False, lenient=False)
        before = await content_version(cache, tenant=None)

        dry = await service.unload(product_key=self.product(), dry_run=True)

        assert dry.applied is False
        assert dry.counts.articles_offline == 1
        assert await content_version(cache, tenant=None) == before

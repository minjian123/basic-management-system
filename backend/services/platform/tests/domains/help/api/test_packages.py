"""帮助包管理端点（Kiwi 3141）：列表 / 装载（四类动作）/ 卸载 / 路径与权限分支。"""

# pyright: reportPrivateUsage=false
# 理由：装载根的配置来自进程级 Settings（用例不得改 Settings，P5），成功分支改为直调端点函数、
# 注入「根指向本用例临时目录」的服务实例；为此需要构造该服务的内部依赖（会话 / 缓存）。

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from bms_core.cache.memory import MemoryCacheRegion
from bms_core.db.unit_of_work import DbUnitOfWork
from bms_platform.domains.help import package_spec
from bms_platform.domains.help.api.packages import load_package, unload_package
from bms_platform.domains.help.schemas.package import HelpPackageLoadRequest, HelpPackageUnloadRequest
from bms_platform.domains.help.services.package_admin import HelpPackageAdminService
from tests_support.cases import PlatformDualSessionCase

pytestmark = pytest.mark.kiwi_id(3141)

_API = "/api/v1/help/packages"


class TestPackageEndpoints(PlatformDualSessionCase):
    """包管理面三端点。"""

    def product(self) -> str:
        """本用例的产品键。

        Returns:
            str: 产品键。
        """
        return f"{self.ns.prefix}p"

    def build(self, *, target_key: str, name: str = "pkg", version: str = "1.0.0") -> Path:
        """在装载根下造一个最小合法包（目标用本用例独占锚点，避免与他人的 global 目标相撞）。

        Args:
            target_key: 目标锚点（平台库已登记）。
            name: 子目录名。
            version: 包版本。

        Returns:
            Path: 包目录。
        """
        package_dir = self.workdir / name
        package_dir.mkdir(parents=True, exist_ok=True)
        article = {
            "source_key": f"{self.product()}.art",
            "title": "标题",
            "category_path": self.ns.code("cat"),
            "status": "published",
            "targets": [{"type": "action", "key": target_key}],
            "locales": {"zh-CN": {"title": "标题", "content": "<p>正文</p>"}},
            "provenance": {"author": "manual"},
        }
        manifest = {
            "schema_version": 1,
            "product_key": self.product(),
            "package_version": version,
            "checksum": "sha256:" + "0" * 64,
            "includes": {"articles": ["articles/0.yaml"]},
            "categories": [{"path": self.ns.code("cat"), "sort": 1}],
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

    def service(self) -> HelpPackageAdminService:
        """构造根指向本用例临时目录的包管理服务。

        Returns:
            HelpPackageAdminService: 服务实例。
        """
        return HelpPackageAdminService(
            session=self.session,
            platform_session=self.platform_session,
            uow=DbUnitOfWork(self.session),
            cache=MemoryCacheRegion(),
            root=str(self.workdir),
        )

    async def test_list_packages_endpoint(self) -> None:
        """列表端点按产品键筛选并回带分页字段。"""
        await self.create_help_package(suffix="pkg")

        response = await self.http.get(_API, params={"product_key": self.ns.code("pkg"), "page": 1, "size": 10})

        data = response.json()["data"]
        assert response.json()["code"] == 0
        assert data["total"] == 1
        assert data["list"][0]["product_key"] == self.ns.code("pkg")

    async def test_load_path_guards_via_http(self) -> None:
        """经 HTTP 的路径分支：绝对路径 / 越界 / 不存在一律 40021。"""
        for value in (str(self.workdir), "../outside", "absent"):
            response = await self.http.post(_API + "/load", json={"package_path": value})

            assert response.json()["code"] == 40021

    async def test_load_success_and_dry_run(self) -> None:
        """装载端点直调：预演不写库、实跑创建包登记（四类动作之一 created）。"""
        self.build(target_key=await self.create_action_anchor())

        dry = await load_package(
            payload=HelpPackageLoadRequest(package_path="pkg"),
            service=self.service(),
        )
        applied = await load_package(
            payload=HelpPackageLoadRequest(package_path="pkg", dry_run=False),
            service=self.service(),
        )

        dry_result = dry.data
        applied_result = applied.data
        assert dry_result is not None
        assert applied_result is not None
        assert dry_result.applied is False
        assert dry_result.counts.articles_new == 1
        assert applied_result.applied is True
        assert applied_result.package_action == "created"

    async def test_load_unchanged_then_upgraded(self) -> None:
        """重复装载为 unchanged；版本升高为 upgraded。"""
        key = await self.create_action_anchor()
        self.build(target_key=key)
        service = self.service()
        await load_package(payload=HelpPackageLoadRequest(package_path="pkg", dry_run=False), service=service)

        again = await load_package(
            payload=HelpPackageLoadRequest(package_path="pkg", dry_run=False), service=self.service()
        )
        self.build(target_key=key, name="pkg2", version="2.0.0")
        upgraded = await load_package(
            payload=HelpPackageLoadRequest(package_path="pkg2", dry_run=False), service=self.service()
        )

        again_result = again.data
        upgraded_result = upgraded.data
        assert again_result is not None
        assert upgraded_result is not None
        assert again_result.package_action == "unchanged"
        assert upgraded_result.package_action == "upgraded"

    async def test_unload_guards_and_success(self) -> None:
        """未装载经 HTTP 即 40012；装载后直调卸载成功。"""
        not_loaded = await self.http.post(f"{_API}/{self.product()}/unload", json={"dry_run": True})
        self.build(target_key=await self.create_action_anchor())
        service = self.service()
        await load_package(payload=HelpPackageLoadRequest(package_path="pkg", dry_run=False), service=service)
        unloaded = await unload_package(
            product_key=self.product(), payload=HelpPackageUnloadRequest(dry_run=False), service=self.service()
        )

        unload_result = unloaded.data
        assert not_loaded.status_code == 404
        assert not_loaded.json()["code"] == 40012
        assert unload_result is not None
        assert unload_result.applied is True
        assert unload_result.counts.articles_offline == 1

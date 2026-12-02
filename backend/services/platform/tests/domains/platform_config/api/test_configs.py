"""系统参数管理端点（Kiwi 3217）：分页详情增改与重置删除恢复、乐观锁。

参数在**租户库**（`sys_config`），平台默认行由种子下发（实测 67 行 `is_overridden=false`）。故：自建参数
一律命名空间派生键；「平台默认项保护」用自造的未覆盖行验证，不改种子行（改了会污染并行 worker 的配置读取）。
"""

from __future__ import annotations

import httpx
import pytest

from tests_support.cases import PlatformTenantSessionCase

pytestmark = pytest.mark.kiwi_id(3217)

_CONFIG_API = "/api/v1/configs"
_ABSENT_KEY = "absent.key.for.test"


class TestConfigListApi(PlatformTenantSessionCase):
    """分页与详情。"""

    async def test_list_filters_by_keyword(self) -> None:
        """关键字收敛到自己那行。"""
        config = await self.create_config(suffix="api-list", value="v")

        response = await self.http.get(_CONFIG_API, params={"page": 1, "size": 10, "keyword": config.config_key})
        data = response.json()["data"]

        assert [item["config_key"] for item in data["list"]] == [config.config_key]
        assert data["total"] == 1

    async def test_list_includes_trash_rows(self) -> None:
        """回收站视图能看到软删行（普通视图看不到）。"""
        config = await self.create_config(suffix="api-trash")
        await self.http.delete(f"{_CONFIG_API}/{config.id}")
        params = {"page": 1, "size": 10, "keyword": config.config_key}

        visible = await self.http.get(_CONFIG_API, params=params)
        with_deleted = await self.http.get(_CONFIG_API, params={**params, "include_deleted": "true"})

        assert not visible.json()["data"]["list"]
        assert [item["deleted_at"] is not None for item in with_deleted.json()["data"]["list"]] == [True]

    async def test_detail_hit_and_missing(self) -> None:
        """详情命中回带派生字段；不存在 40501。"""
        config = await self.create_config(suffix="api-detail", value="v")

        found = await self.http.get(f"{_CONFIG_API}/{config.config_key}")
        missing = await self.http.get(f"{_CONFIG_API}/{_ABSENT_KEY}")

        data = found.json()["data"]
        assert data["config_key"] == config.config_key
        assert data["group"] == config.config_key.split(".")[0]
        assert data["source"] == "tenant"
        assert missing.json()["code"] == 40501

    async def test_sensitive_flag_derived_from_key_prefix(self) -> None:
        """敏感标记按参数键前缀派生：口令类为真、普通参数为假（只读种子行，不写）。"""
        sensitive = await self.http.get(f"{_CONFIG_API}/password.max_age_days")
        plain = await self.http.get(f"{_CONFIG_API}/captcha.scene.login.ttl")

        assert sensitive.json()["data"]["is_sensitive"] is True
        assert plain.json()["data"]["is_sensitive"] is False


class TestConfigWriteApi(PlatformTenantSessionCase):
    """新增 / 修改 / 重置 / 删除 / 恢复。"""

    async def test_create_and_conflict(self) -> None:
        """新增成功（覆盖态 + 名称回落键）；同键再建 40502。"""
        config_key = self.slug("api-new")
        payload = {"config_key": config_key, "value": "10"}

        created = await self.http.post(_CONFIG_API, json=payload)
        conflict = await self.http.post(_CONFIG_API, json=payload)

        data = created.json()["data"]
        assert data["config_key"] == config_key
        assert data["source"] == "tenant"
        assert data["name"] == config_key
        assert conflict.json()["code"] == 40502

    async def test_create_rejects_bad_key_and_status(self) -> None:
        """参数键形态非法 40503；状态非法 40504。"""
        bad_key = await self.http.post(_CONFIG_API, json={"config_key": "Bad-Key", "value": "v"})
        bad_status = await self.http.post(
            _CONFIG_API, json={"config_key": f"{self.slug('api-bad')}.value", "value": "v", "status": "frozen"}
        )

        assert bad_key.json()["code"] == 40503
        assert bad_status.json()["code"] == 40504

    async def test_update_value_and_conflict(self) -> None:
        """改值成功（版本 +1）；用旧版本再改 10004。"""
        config = await self.create_config(suffix="api-upd", value="old")
        detail = await self.http.get(f"{_CONFIG_API}/{config.config_key}")
        version = detail.json()["data"]["version"]

        updated = await self.http.put(f"{_CONFIG_API}/{config.id}", json={"value": "new", "version": version})
        stale = await self.http.put(f"{_CONFIG_API}/{config.id}", json={"value": "again", "version": version})

        assert updated.json()["data"]["value"] == "new"
        assert updated.json()["data"]["version"] == version + 1
        assert stale.json()["code"] == 10004

    async def test_update_rejects_bad_status(self) -> None:
        """状态非法 40504（不改值）。"""
        config = await self.create_config(suffix="api-upd-status")
        detail = await self.http.get(f"{_CONFIG_API}/{config.config_key}")

        response = await self.http.put(
            f"{_CONFIG_API}/{config.id}", json={"status": "frozen", "version": detail.json()["data"]["version"]}
        )

        assert response.json()["code"] == 40504

    async def test_reset_unoverridden_is_idempotent(self) -> None:
        """未覆盖行重置幂等返回（不报错、不改来源）。"""
        config = await self.create_config(suffix="api-reset-same", is_overridden=False)

        response = await self.http.post(f"{_CONFIG_API}/{config.id}/reset")

        assert response.json()["data"]["source"] == "platform"

    async def test_reset_without_platform_default(self) -> None:
        """租户自建键无平台默认值 40507。"""
        config = await self.create_config(suffix="api-reset-none")

        response = await self.http.post(f"{_CONFIG_API}/{config.id}/reset")

        assert response.json()["code"] == 40507

    async def test_delete_protects_platform_default(self) -> None:
        """平台默认项（未覆盖）不可删除 40506。"""
        config = await self.create_config(suffix="api-protect", is_overridden=False)

        response = await self.http.delete(f"{_CONFIG_API}/{config.id}")

        assert response.json()["code"] == 40506

    async def test_delete_and_restore(self) -> None:
        """覆盖项删除后进回收站，可按主键恢复；未删除行恢复幂等。"""
        config = await self.create_config(suffix="api-del")

        deleted = await self.http.delete(f"{_CONFIG_API}/{config.id}")
        restored = await self.http.post(f"{_CONFIG_API}/{config.id}/restore")
        again = await self.http.post(f"{_CONFIG_API}/{config.id}/restore")

        assert deleted.json()["code"] == 0
        assert restored.json()["data"]["deleted_at"] is None
        assert again.json()["data"]["config_key"] == config.config_key

    async def test_restore_conflicts_with_live_row(self) -> None:
        """软删行恢复时同键已有活行 40502。"""
        config = await self.create_config(suffix="api-restore-dup")
        await self.http.delete(f"{_CONFIG_API}/{config.id}")
        await self.create_config(suffix="api-restore-dup")

        response = await self.http.post(f"{_CONFIG_API}/{config.id}/restore")

        assert response.json()["code"] == 40502

    async def test_requires_login(self) -> None:
        """未登录访问参数清单被拒（401）。"""
        transport = httpx.ASGITransport(app=self.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            response = await client.get(_CONFIG_API)

        assert response.status_code == 401

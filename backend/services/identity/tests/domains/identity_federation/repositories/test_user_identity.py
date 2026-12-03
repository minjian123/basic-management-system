"""SSO 全局身份映射仓储（`sys_user_identity`，**平台库**）：按映射键取行 / 命中多行报冲突 / 按用户反查。

为什么独表在平台库：SSO 回调在租户定位**之前**就要按外部身份命中映射（由映射行反查租户 / 用户），
故它不随租户库分片——本文件因此继承平台库层，而不是租户库层。
"""

from __future__ import annotations

import pytest

from bms_core.core.exceptions import SsoIdentityConflictError
from bms_identity.domains.identity_federation.repositories.user_identity import UserIdentityRepository
from tests_support.service_cases import IdentityPlatformDbCase

pytestmark = pytest.mark.kiwi_id(3476)


class _Case(IdentityPlatformDbCase):
    """本文件共用：取仓储 + 映射键派生。"""

    def repo(self) -> UserIdentityRepository:
        """构造仓储（绑定本用例平台库会话）。

        Returns:
            UserIdentityRepository: 仓储实例。
        """
        return UserIdentityRepository(self.session)

    def mapping_key(self, suffix: str) -> str:
        """派生映射键（`{tenant_id}:{provider_key}`）。

        Args:
            suffix: 命名空间内的业务后缀。

        Returns:
            str: 映射键。
        """
        return f"1001:{self.key(suffix)}"


class TestGetByKeyExternal(_Case):
    """按映射键 + 外部主体取行。"""

    async def test_hit(self) -> None:
        """命中返回同一行（回调据此定位本地用户）。"""
        created = await self.create_user_identity(suffix="hit")

        row = await self.repo().get_by_key_external(self.mapping_key("hit"), created.external_id)

        assert row is not None
        assert row.id == created.id
        assert row.tenant_id == 1001

    async def test_miss(self) -> None:
        """未命中返回 None（JIT 分支据此决定是否建号）。"""
        assert await self.repo().get_by_key_external(self.mapping_key("absent"), "no-such-subject") is None

    async def test_duplicate_rows_raise_conflict(self) -> None:
        """同键多行（约束含 `deleted_at`、PostgreSQL 下 NULL 不去重）→ 20055 冲突。"""
        created = await self.create_user_identity(suffix="dup")
        await self.create_user_identity(suffix="dup", external_id=created.external_id, user_id=self.user_id() + 1)

        with pytest.raises(SsoIdentityConflictError) as exc:
            await self.repo().get_by_key_external(self.mapping_key("dup"), created.external_id)

        self.assert_error(exc.value, code=20055)

    async def test_other_subject_not_matched(self) -> None:
        """同映射键下不同外部主体互不命中。"""
        created = await self.create_user_identity(suffix="sub")

        assert await self.repo().get_by_key_external(self.mapping_key("sub"), "another-subject") is None
        assert await self.repo().get_by_key_external(self.mapping_key("sub"), created.external_id) is not None


class TestListByUser(_Case):
    """按本地用户反查绑定（`sso:bind` 只读端点）。"""

    async def test_ordered_by_primary_key(self) -> None:
        """同一用户的多个绑定按主键升序（插入序）。"""
        user_id = self.user_id()
        await self.create_user_identity(suffix="first", user_id=user_id)
        await self.create_user_identity(suffix="second", user_id=user_id)

        rows = await self.repo().list_by_user(user_id)

        assert [row.idp_key for row in rows] == [self.mapping_key("first"), self.mapping_key("second")]

    async def test_soft_deleted_excluded(self) -> None:
        """软删的绑定不出现在反查结果里。"""
        user_id = self.user_id()
        kept = await self.create_user_identity(suffix="kept", user_id=user_id)
        dropped = await self.create_user_identity(suffix="dropped", user_id=user_id)
        assert await self.repo().soft_delete(dropped.id) is True

        rows = await self.repo().list_by_user(user_id)

        assert [row.id for row in rows] == [kept.id]

    async def test_missing_user_returns_empty(self) -> None:
        """无绑定的用户返回空清单。"""
        rows = await self.repo().list_by_user(self.user_id() + 7777)

        assert rows == []  # premise: own-data 主键按命名空间派生 + 偏移，库内他人行不会落在该用户上

"""角色服务（Kiwi 3153）：角色 CRUD、内置保护与删除保护。

`services/role.py` 的角色域 5 表落租户库；本用例经 `RoleService` 真库读写真会话，覆盖格式校验、
租户内唯一、乐观锁、内置角色保护与「仍有用户分配不可删除」。
"""

from __future__ import annotations

import pytest

from bms_core.config.base import BaseConfigSource
from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.exceptions import (
    ConcurrentConflictError,
    ParamError,
    RoleAssignedError,
    RoleCodeExistsError,
    RoleNotFoundError,
    RoleProtectedError,
)
from bms_core.models.platform.role import ROLE_TYPE_CUSTOM, ROLE_TYPE_SECURITY
from bms_core.schemas.pagination import BasePageQuery
from bms_platform.domains.role.repositories.role import RoleRepository, UserRoleRepository
from bms_platform.domains.role.services.role import (
    DEFAULT_ROLE_CODE_PATTERN,
    ROLE_CODE_PATTERN_KEY,
    ROLE_STATUSES,
    RoleService,
    resolve_role_code_pattern,
)
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3153)

_ABSENT_ID = 9_000_000_000_000_000_001


class _ConfigProbe(BaseConfigSource):
    """系统参数取数替身：按需回带 `role.code_pattern`。"""

    auto_register = False

    def __init__(self, value: object | None = None) -> None:
        """初始化。

        Args:
            value: 参数值（None = 未配置）。
        """
        self._value = value

    async def get_many(self, keys: ConcurrentStableList[str]) -> ConcurrentStableDict[str, str]:
        """按请求键回带固定值。

        Args:
            keys: 参数键序列。

        Returns:
            ConcurrentStableDict[str, str]: 键值表。
        """
        del keys
        if self._value is None:
            return ConcurrentStableDict()
        return ConcurrentStableDict({ROLE_CODE_PATTERN_KEY: str(self._value)})


class TestRoleCodePattern(PlatformTenantDbCase):
    """角色码格式参数的解析与回落。"""

    async def test_default_pattern_when_absent(self) -> None:
        """参数未配置时回落代码缺省格式。"""
        assert await resolve_role_code_pattern(_ConfigProbe()) == DEFAULT_ROLE_CODE_PATTERN

    async def test_blank_or_non_string_falls_back(self) -> None:
        """空白串与非字符串一律回落缺省（不把脏值当正则用）。"""
        assert await resolve_role_code_pattern(_ConfigProbe("   ")) == DEFAULT_ROLE_CODE_PATTERN
        assert await resolve_role_code_pattern(_ConfigProbe("")) == DEFAULT_ROLE_CODE_PATTERN

    async def test_configured_pattern_wins(self) -> None:
        """配置了合法正则时按配置取值。"""
        assert await resolve_role_code_pattern(_ConfigProbe(r"^ns_[a-z]+$")) == r"^ns_[a-z]+$"

    async def test_status_values_are_two(self) -> None:
        """角色状态只有启用 / 停用两值，且启用在前（缺省取首个）。"""
        assert list(ROLE_STATUSES) == ["enabled", "disabled"]
        assert ROLE_STATUSES[0] == "enabled"


class TestRoleServiceQuery(PlatformTenantDbCase):
    """列表与详情。"""

    def _service(self, config: object | None = None) -> RoleService:
        """构造角色服务。

        Args:
            config: 参数值（None 表示未配置）。

        Returns:
            RoleService: 服务实例。
        """
        return RoleService(
            RoleRepository(self.session),
            UserRoleRepository(self.session),
            self.uow,
            _ConfigProbe(config),
        )

    async def test_list_roles_returns_page_and_total(self) -> None:
        """按关键字筛选回当前页与总数（空集合与 None 都不限定）。"""
        await self.create_role(suffix="l1")
        await self.create_role(suffix="l2", status="disabled")
        service = self._service()

        rows, total = await service.list_roles(BasePageQuery(page=1, size=10), keyword=self.ns.prefix)
        scoped_rows, scoped_total = await service.list_roles(
            BasePageQuery(page=1, size=10), keyword=self.ns.prefix, ids=ConcurrentStableList()
        )

        assert total == 2
        assert len(rows) == 2
        assert scoped_total == 2
        assert len(scoped_rows) == 2

    async def test_list_roles_by_ids(self) -> None:
        """主键集合限定只在集合内取数。"""
        keep = await self.create_role(suffix="l3")
        await self.create_role(suffix="l4")

        rows, total = await self._service().list_roles(
            BasePageQuery(page=1, size=10), ids=ConcurrentStableList((int(keep.id),))
        )

        assert [row.id for row in rows] == [int(keep.id)]
        assert total == 1

    async def test_detail_hit_and_miss(self) -> None:
        """详情命中回记录，未命中抛角色不存在（30041）。"""
        role = await self.create_role(suffix="d1")
        service = self._service()

        found = await service.detail(int(role.id))

        assert found.id == role.id
        with pytest.raises(RoleNotFoundError):
            await service.detail(_ABSENT_ID)


class TestRoleServiceCreate(PlatformTenantDbCase):
    """新建：格式、唯一与状态。"""

    def _service(self, config: object | None = None) -> RoleService:
        """构造角色服务。

        Args:
            config: 参数值。

        Returns:
            RoleService: 服务实例。
        """
        return RoleService(
            RoleRepository(self.session),
            UserRoleRepository(self.session),
            self.uow,
            _ConfigProbe(config),
        )

    async def test_create_defaults_to_enabled_and_custom(self) -> None:
        """缺省状态启用、类型恒自定义、名称去首尾空白。"""
        role = await self._service().create_role(code=self.ns.code("c1"), name="  新角色  ")

        assert role.status == "enabled"
        assert role.role_type == ROLE_TYPE_CUSTOM
        assert role.name == "新角色"

    async def test_create_rejects_bad_code(self) -> None:
        """角色码格式非法（10001）。"""
        with pytest.raises(ParamError):
            await self._service().create_role(code="Bad Code", name="非法")

    async def test_create_rejects_bad_status(self) -> None:
        """状态非法（10001）。"""
        with pytest.raises(ParamError):
            await self._service().create_role(code=self.ns.code("c2"), name="角色", status="frozen")

    async def test_create_rejects_duplicate_code(self) -> None:
        """角色码租户内唯一（30042）。"""
        await self.create_role(suffix="c3")

        with pytest.raises(RoleCodeExistsError):
            await self._service().create_role(code=self.ns.code("c3"), name="重复")

    async def test_create_honours_configured_pattern(self) -> None:
        """配置了更严格格式时按参数校验（缺省格式通过、参数格式不过）。"""
        with pytest.raises(ParamError):
            await self._service(r"^only_[a-z]+$").create_role(code=self.ns.code("c4"), name="格式")

    async def test_create_with_disabled_status(self) -> None:
        """显式停用可建（状态为合法值即放行）。"""
        role = await self._service().create_role(code=self.ns.code("c5"), name="停用", status="disabled")

        assert role.status == "disabled"


class TestRoleServiceUpdate(PlatformTenantDbCase):
    """修改：乐观锁、内置保护、改码唯一。"""

    def _service(self) -> RoleService:
        """构造角色服务。

        Returns:
            RoleService: 服务实例。
        """
        return RoleService(
            RoleRepository(self.session),
            UserRoleRepository(self.session),
            self.uow,
            _ConfigProbe(),
        )

    async def test_update_name_and_status(self) -> None:
        """改名与停用（自定义角色可停用）。"""
        role = await self.create_role(suffix="u1")

        updated = await self._service().update_role(int(role.id), name="改后", status="disabled", version=role.version)

        assert (updated.name, updated.status) == ("改后", "disabled")

    async def test_update_rejects_stale_version(self) -> None:
        """乐观锁冲突（10004）。"""
        role = await self.create_role(suffix="u2")

        with pytest.raises(ConcurrentConflictError):
            await self._service().update_role(int(role.id), name="并发", version=role.version + 1)

    async def test_update_rejects_bad_status(self) -> None:
        """状态非法（10001）。"""
        role = await self.create_role(suffix="u3")

        with pytest.raises(ParamError):
            await self._service().update_role(int(role.id), status="frozen", version=role.version)

    async def test_update_builtin_cannot_disable(self) -> None:
        """内置角色不可停用（30043）。"""
        role = await self.create_role(suffix="u4", role_type=ROLE_TYPE_SECURITY)

        with pytest.raises(RoleProtectedError):
            await self._service().update_role(int(role.id), status="disabled", version=role.version)

    async def test_update_builtin_same_status_is_noop(self) -> None:
        """内置角色同值无操作放行（不触发保护判定）。"""
        role = await self.create_role(suffix="u4b", role_type=ROLE_TYPE_SECURITY)

        unchanged = await self._service().update_role(int(role.id), status="enabled", version=role.version)

        assert unchanged.status == "enabled"

    async def test_update_code_changes_and_checks_uniqueness(self) -> None:
        """改码生效；与他角色撞码时拒（30042）；改成自身同码不查重。"""
        role = await self.create_role(suffix="u5")
        other = await self.create_role(suffix="u6")
        service = self._service()

        changed = await service.update_role(int(role.id), code=self.ns.code("u5b"), version=role.version)
        assert changed.code == self.ns.code("u5b")

        same = await service.update_role(int(role.id), code=self.ns.code("u5b"), version=changed.version)
        assert same.code == self.ns.code("u5b")

        with pytest.raises(RoleCodeExistsError):
            await service.update_role(int(role.id), code=other.code, version=same.version)

    async def test_update_missing_role(self) -> None:
        """角色不存在（30041）。"""
        with pytest.raises(RoleNotFoundError):
            await self._service().update_role(_ABSENT_ID, name="无", version=1)


class TestRoleServiceDelete(PlatformTenantDbCase):
    """删除：内置保护与分配保护。"""

    def _service(self) -> RoleService:
        """构造角色服务。

        Returns:
            RoleService: 服务实例。
        """
        return RoleService(
            RoleRepository(self.session),
            UserRoleRepository(self.session),
            self.uow,
            _ConfigProbe(),
        )

    async def test_delete_soft_deletes_role(self) -> None:
        """自定义角色删除后按码查不到。"""
        role = await self.create_role(suffix="del1")

        await self._service().delete_role(int(role.id))

        assert await RoleRepository(self.session).get_by_code(self.ns.code("del1")) is None

    async def test_delete_rejects_builtin(self) -> None:
        """内置角色不可删除（30043）。"""
        role = await self.create_role(suffix="del2", role_type=ROLE_TYPE_SECURITY)

        with pytest.raises(RoleProtectedError):
            await self._service().delete_role(int(role.id))

    async def test_delete_rejects_assigned(self) -> None:
        """仍有用户分配时禁止删除（30044）。"""
        role = await self.create_role(suffix="del3")
        user = await self.create_user(suffix="del3")
        await self.create_user_role(role_id=int(role.id), user_id=int(user.id))

        with pytest.raises(RoleAssignedError):
            await self._service().delete_role(int(role.id))

    async def test_delete_missing_role(self) -> None:
        """角色不存在（30041）。"""
        with pytest.raises(RoleNotFoundError):
            await self._service().delete_role(_ABSENT_ID)


class TestRoleServiceSubjectCounts(PlatformTenantDbCase):
    """主体数统计。"""

    async def test_counts_per_role(self) -> None:
        """逐角色统计用户分配数（无分配为 0）。"""
        assigned = await self.create_role(suffix="sc1")
        empty = await self.create_role(suffix="sc2")
        user = await self.create_user(suffix="sc1")
        await self.create_user_role(role_id=int(assigned.id), user_id=int(user.id))
        service = RoleService(
            RoleRepository(self.session),
            UserRoleRepository(self.session),
            self.uow,
            _ConfigProbe(),
        )

        counts = await service.subject_counts(ConcurrentStableList((int(assigned.id), int(empty.id))))

        assert dict(counts) == {int(assigned.id): 1, int(empty.id): 0}

    async def test_empty_input(self) -> None:
        """空清单回空映射。"""
        service = RoleService(
            RoleRepository(self.session),
            UserRoleRepository(self.session),
            self.uow,
            _ConfigProbe(),
        )

        assert not await service.subject_counts(ConcurrentStableList())

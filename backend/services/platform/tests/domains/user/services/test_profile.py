"""个人偏好服务（Kiwi 3111）：读取派生 / 部分更新 / 语言归一 / 时区校验。"""

from __future__ import annotations

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenList, ConcurrentStableList
from bms_core.core.config import I18nSettings
from bms_core.core.exceptions import ParamError, TimezoneInvalidError, UserLocaleInvalidError, UserNotFoundError
from bms_core.i18n.locale import LocaleInfo
from bms_core.i18n.registry import BaseLocaleRegistry
from bms_platform.domains.user.repositories.user import UserRepository
from bms_platform.domains.user.services.profile import ProfilePreferenceService
from tests_support.cases import PlatformTenantDbCase

pytestmark = pytest.mark.kiwi_id(3111)

_DEFAULT_LOCALE = "zh-CN"
_LOCALES: ConcurrentStableFrozenList[LocaleInfo] = ConcurrentStableFrozenList(
    (
        LocaleInfo(code="zh-CN", name="简体中文", is_default=True, sort=1),
        LocaleInfo(code="en-US", name="English", sort=2),
        LocaleInfo(code="ar-SA", name="العربية", rtl=True, status="disabled", sort=3),
    )
)
_ZONE_MAP = ConcurrentStableDict({"zh-CN": "Asia/Shanghai", "en-US": "UTC"})


class _RegistryProbe(BaseLocaleRegistry):
    """语言清单替身：固定清单与默认语言。"""

    auto_register = False

    def __init__(
        self,
        locales: ConcurrentStableFrozenList[LocaleInfo] | None = None,
        default: str = _DEFAULT_LOCALE,
    ) -> None:
        super().__init__()
        self._items = ConcurrentStableList(locales if locales is not None else _LOCALES)
        self._default_locale = default

    async def list_locales(self, *, enabled_only: bool = False) -> ConcurrentStableList[LocaleInfo]:
        """返回固定清单（可按启用过滤）。

        Args:
            enabled_only: 是否只返回启用语言。

        Returns:
            ConcurrentStableList[LocaleInfo]: 清单条目。
        """
        if enabled_only:
            return ConcurrentStableList(item for item in self._items if item.enabled)
        return ConcurrentStableList(self._items)

    async def refresh(self) -> None:
        """替身无回源动作。"""

    def default_locale(self) -> str:
        """返回固定默认语言。

        Returns:
            str: 默认语言标识。
        """
        return self._default_locale


class TestProfilePreferenceLoad(PlatformTenantDbCase):
    """读取偏好：存值 + 生效值派生。"""

    def _service(self) -> ProfilePreferenceService:
        """构造偏好服务（固定语言清单与时区映射）。

        Returns:
            ProfilePreferenceService: 服务实例。
        """
        return ProfilePreferenceService(
            UserRepository(self.session),
            self.uow,
            registry=_RegistryProbe(),
            i18n=I18nSettings(timezone_by_locale=_ZONE_MAP, default_timezone="Asia/Shanghai"),
        )

    async def test_absent_user(self) -> None:
        """用户不存在（会话与库不一致）。"""
        with pytest.raises(UserNotFoundError):
            await self._service().load(9_000_000_000_000_000_001)

    async def test_defaults_when_nothing_stored(self) -> None:
        """未设置语言时生效语言为默认语言，生效时区按默认语言映射。"""
        user = await self.create_user(suffix="pref-empty")

        preference = await self._service().load(int(user.id))

        assert preference.locale is None
        assert preference.timezone is None
        assert preference.effective_locale == _DEFAULT_LOCALE
        assert preference.effective_timezone == "Asia/Shanghai"

    async def test_stored_locale_normalized_to_catalog_form(self) -> None:
        """存值大小写不同也按清单原始形态回生效值。"""
        user = await self.create_user(suffix="pref-case", locale="zh-cn")

        preference = await self._service().load(int(user.id))

        assert preference.locale == "zh-cn"
        assert preference.effective_locale == "zh-CN"

    async def test_disabled_locale_falls_back_to_default(self) -> None:
        """存值在清单但已停用 → 生效语言回落默认。"""
        user = await self.create_user(suffix="pref-disabled", locale="ar-SA")

        preference = await self._service().load(int(user.id))

        assert preference.effective_locale == _DEFAULT_LOCALE

    async def test_stored_timezone_wins(self) -> None:
        """存了时区就原样生效（不再按语言映射）。"""
        user = await self.create_user(suffix="pref-zone", locale="en-US", timezone="America/New_York")

        preference = await self._service().load(int(user.id))

        assert preference.effective_locale == "en-US"
        assert preference.effective_timezone == "America/New_York"

    async def test_timezone_derived_from_effective_locale(self) -> None:
        """未存时区时按生效语言映射（en-US → UTC）。"""
        user = await self.create_user(suffix="pref-derived", locale="en-US")

        preference = await self._service().load(int(user.id))

        assert preference.effective_timezone == "UTC"


class TestProfilePreferenceSave(PlatformTenantDbCase):
    """保存偏好：部分更新、归一与非法值拒绝。"""

    def _service(self) -> ProfilePreferenceService:
        """构造偏好服务。

        Returns:
            ProfilePreferenceService: 服务实例。
        """
        return ProfilePreferenceService(
            UserRepository(self.session),
            self.uow,
            registry=_RegistryProbe(),
            i18n=I18nSettings(timezone_by_locale=_ZONE_MAP, default_timezone="Asia/Shanghai"),
        )

    async def test_requires_at_least_one_field(self) -> None:
        """两个字段都未提供即参数错误。"""
        user = await self.create_user(suffix="pref-none")

        with pytest.raises(ParamError):
            await self._service().save(
                int(user.id), locale=None, timezone=None, locale_provided=False, timezone_provided=False
            )

    async def test_saves_normalized_locale_only(self) -> None:
        """只给语言时：语言归一为清单形态，时区不受影响。"""
        user = await self.create_user(suffix="pref-save", timezone="UTC")

        preference = await self._service().save(
            int(user.id), locale="ZH-cn", timezone=None, locale_provided=True, timezone_provided=False
        )

        assert preference.locale == "zh-CN"
        assert preference.timezone == "UTC"
        stored = await UserRepository(self.session).get_by_id(int(user.id))
        assert stored is not None
        assert stored.locale == "zh-CN"
        assert stored.timezone == "UTC"

    async def test_saves_timezone_only(self) -> None:
        """只给时区时：语言不动。"""
        user = await self.create_user(suffix="pref-tz", locale="en-US")

        preference = await self._service().save(
            int(user.id), locale=None, timezone="Asia/Tokyo", locale_provided=False, timezone_provided=True
        )

        assert preference.locale == "en-US"
        assert preference.timezone == "Asia/Tokyo"

    async def test_clears_values_with_none(self) -> None:
        """显式 null 即清空（读取时按缺省派生）。"""
        user = await self.create_user(suffix="pref-clear", locale="en-US", timezone="UTC")

        preference = await self._service().save(
            int(user.id), locale=None, timezone=None, locale_provided=True, timezone_provided=True
        )

        assert preference.locale is None
        assert preference.timezone is None
        assert preference.effective_locale == _DEFAULT_LOCALE

    async def test_rejects_unknown_locale(self) -> None:
        """语言未登记 / 未启用（44010）。"""
        user = await self.create_user(suffix="pref-bad-locale")

        with pytest.raises(UserLocaleInvalidError):
            await self._service().save(
                int(user.id), locale="fr-FR", timezone=None, locale_provided=True, timezone_provided=False
            )

    async def test_rejects_unknown_timezone(self) -> None:
        """时区非法（44009）。"""
        user = await self.create_user(suffix="pref-bad-zone")

        with pytest.raises(TimezoneInvalidError):
            await self._service().save(
                int(user.id), locale=None, timezone="Mars/Base", locale_provided=False, timezone_provided=True
            )

    async def test_absent_user(self) -> None:
        """用户不存在（30002）。"""
        with pytest.raises(UserNotFoundError):
            await self._service().save(
                9_000_000_000_000_000_001,
                locale="zh-CN",
                timezone=None,
                locale_provided=True,
                timezone_provided=False,
            )

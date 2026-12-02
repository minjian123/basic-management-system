"""国际化契约（Kiwi 3229）：语言清单条目与请求、语言包条目与三段保存、下发载荷。

契约用例只校验模型口径（不涉库）。口径：locale 一律 IETF 标准形态（比较大小写不敏感）；语言包维护列表的
`module` 由 `msg_key` 首段**派生**（不落列）；批量保存为差异三段，`updates` 必须回传行 `version`（乐观锁）。
"""

# pyright: reportArgumentType=false
# 理由：契约用例刻意用「字面量映射 / 字符串化雪花主键 / 非法取值」构造入参——静态类型拒绝这些形态，而它们正是
# 运行期校验要拦的边界（口径同第 70 批契约用例）。

from __future__ import annotations

import pytest
from pydantic import ValidationError

from bms_core.core.concurrent import ConcurrentStableFrozenDict, ConcurrentStableList
from bms_platform.domains.i18n.schemas.i18n import (
    CacheInvalidateResult,
    EnabledLocaleItem,
    LocaleCreateRequest,
    LocaleDeleteResult,
    LocaleItem,
    LocaleListPayload,
    LocalePage,
    LocaleUpdateRequest,
    MessageAddItem,
    MessageItem,
    MessagePage,
    MessageSaveRequest,
    MessageSaveResult,
    MessagesPayload,
    MessageUpdateItem,
)
from tests_support.cases import PlatformUnitCase

pytestmark = pytest.mark.kiwi_id(3229)


_LOCALE_BASE: ConcurrentStableFrozenDict[str, object] = ConcurrentStableFrozenDict(
    {
        "id": 1,
        "code": "zh-CN",
        "name": "简体中文",
        "rtl": False,
        "status": "enabled",
        "is_default": True,
        "sort": 0,
        "is_overridden": False,
        "version": 1,
    }
)
"""语言条目必备字段（构造合法条目用）。"""


def _locale_item(**overrides: object) -> LocaleItem:
    """构造一个合法语言条目（缺省覆盖常用字段）。"""
    return LocaleItem.model_validate({**_LOCALE_BASE, **overrides})


class TestLocaleContracts(PlatformUnitCase):
    """语言清单条目与请求。"""

    async def test_item_defaults(self) -> None:
        """时间戳可缺省；默认标记与覆盖标记必填。"""
        item = _locale_item()

        assert item.updated_at is None
        assert item.deleted_at is None
        assert item.is_default is True

    async def test_item_requires_core_fields(self) -> None:
        """标识 / 名称 / 状态 / 默认标记 / 排序 / 版本必填。"""
        for missing in ("code", "name", "status", "is_default", "sort", "version"):
            payload = {key: value for key, value in _LOCALE_BASE.items() if key != missing}
            with pytest.raises(ValidationError):
                LocaleItem.model_validate(payload)

    async def test_create_bounds(self) -> None:
        """标识 2~16、名称 1~64。"""
        assert LocaleCreateRequest(code="qab-a1b2", name="测试语言").code == "qab-a1b2"
        with pytest.raises(ValidationError):
            LocaleCreateRequest(code="a", name="太短")
        with pytest.raises(ValidationError):
            LocaleCreateRequest(code="a" * 17, name="太长")
        with pytest.raises(ValidationError):
            LocaleCreateRequest(code="qab", name="")

    async def test_create_defaults(self) -> None:
        """RTL / 状态 / 排序 / 默认标记都有缺省。"""
        request = LocaleCreateRequest(code="qab", name="测试")

        assert request.rtl is False
        assert request.status == "enabled"
        assert request.sort == 0
        assert request.is_default is False

    async def test_update_requires_version(self) -> None:
        """乐观锁版本必填且 ≥1。"""
        assert LocaleUpdateRequest(version=2).name is None
        with pytest.raises(ValidationError):
            LocaleUpdateRequest.model_validate({})
        with pytest.raises(ValidationError):
            LocaleUpdateRequest(version=0)

    async def test_page_and_list_payload(self) -> None:
        """分页与启用清单载荷形态。"""
        page = LocalePage(list=[_locale_item()], total=1, page=1, size=10)
        payload = LocaleListPayload(
            items=ConcurrentStableList(
                [EnabledLocaleItem(code="zh-CN", name="简体中文", rtl=False, is_default=True, sort=0)]
            )
        )

        assert page.total == 1
        assert payload.items[0].code == "zh-CN"
        assert not LocaleListPayload().items

    async def test_delete_result(self) -> None:
        """删除结果只有「是否已删除」一位。"""
        assert LocaleDeleteResult(deleted=True).deleted is True
        with pytest.raises(ValidationError):
            LocaleDeleteResult.model_validate({})


class TestMessageContracts(PlatformUnitCase):
    """语言包条目与请求。"""

    async def test_item_requires_module(self) -> None:
        """维护列表的 `module` 由 key 首段派生，必须显式给出。"""
        item = MessageItem(
            id=1,
            msg_key="common.page.title",
            module="common",
            locale="zh-CN",
            value="标题",
            is_overridden=False,
            version=1,
        )

        assert item.module == "common"
        assert item.remark is None
        with pytest.raises(ValidationError):
            MessageItem.model_validate(
                {"id": 1, "msg_key": "a.b", "locale": "zh-CN", "value": "", "is_overridden": False, "version": 1}
            )

    async def test_add_item_defaults_and_bounds(self) -> None:
        """新增行 key 3~128、语言 2~16、文案可空但最长 4000。"""
        add = MessageAddItem(msg_key="a.bc", locale="zh-CN")

        assert add.value == ""
        assert add.remark is None
        with pytest.raises(ValidationError):
            MessageAddItem(msg_key="ab", locale="zh-CN")
        with pytest.raises(ValidationError):
            MessageAddItem(msg_key="a.bc", locale="zh-CN", value="v" * 4001)

    async def test_update_item_requires_id_and_version(self) -> None:
        """修改行必须带主键与版本。"""
        assert MessageUpdateItem(id=1, version=1).value == ""
        with pytest.raises(ValidationError):
            MessageUpdateItem.model_validate({"version": 1})
        with pytest.raises(ValidationError):
            MessageUpdateItem.model_validate({"id": 1})

    async def test_save_request_defaults_empty_three_segments(self) -> None:
        """批量保存三段缺省空集（只提交变化的部分）。"""
        request = MessageSaveRequest()

        assert not request.adds
        assert not request.updates
        assert not request.deletes
        assert isinstance(request.adds, ConcurrentStableList)

    async def test_save_result_and_payload(self) -> None:
        """保存结果四计数必填；下发载荷四个字段必填。"""
        result = MessageSaveResult(created=1, updated=2, deleted=3, version=9)
        payload = MessagesPayload(locale="zh-CN", fallback=False, version=9, messages={"a.b": "文案"})

        assert (result.created, result.updated, result.deleted, result.version) == (1, 2, 3, 9)
        assert payload.messages == {"a.b": "文案"}
        with pytest.raises(ValidationError):
            MessagesPayload.model_validate({"locale": "zh-CN", "version": 1, "messages": {}})

    async def test_invalidate_result(self) -> None:
        """失效结果带版本与降级标记（两者都必填）。"""
        assert CacheInvalidateResult(version=0, degraded=True).degraded is True
        with pytest.raises(ValidationError):
            CacheInvalidateResult.model_validate({"version": 1})

    async def test_message_page(self) -> None:
        """维护分页响应形态。"""
        item = MessageItem(id=1, msg_key="a.b", module="a", locale="zh-CN", value="v", is_overridden=True, version=1)

        assert MessagePage(list=[item], total=1, page=1, size=10).total == 1

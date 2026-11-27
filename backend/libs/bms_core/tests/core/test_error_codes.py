"""错误码登记表（Kiwi 2605）：段位归属、码值唯一、HTTP 状态投影与冻结快照。

为什么逐类钉住不变式而不是「导入即通过」：本模块是平台与产品共用的**契约数据**，改动只发生在
码值与状态表本身，类型检查与编译都管不了——重复码值会被 `IntEnum` 静默并成别名（旧码查表仍命中，
枚举成员却「消失」）、错段位会让合并视图按码首位取段时落进别的产品段、状态表漏项则把 5xx 降级成
200。用例按「段位 → 码值 → 状态投影 → 只读」四组不变式断言：新增码无需改用例，只有改语义才红。
"""

from __future__ import annotations

import json

import pytest

from bms_core.core.concurrent import ConcurrentStableFrozenDict, ConcurrentStableFrozenSet
from bms_core.core.error_codes import ERROR_CODE_HTTP_STATUS, ErrorCode, ErrorSegment
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2605)


class TestSegmentLayout(UnitCase):
    """段位：九个万位段号稳定，平台码一律落在已声明段位内。"""

    async def test_segment_values_are_stable(self) -> None:
        """段号一经发布稳定不变（错位会让存量码整体换段，客户端按码分流的规则全部失效）。"""
        assert tuple((member.name, int(member)) for member in ErrorSegment) == (
            ("GENERAL", 1),
            ("AUTH", 2),
            ("USER_DATA", 3),
            ("CONFIG", 4),
            ("FILE", 5),
            ("WORKFLOW", 6),
            ("NOTIFY_TASK", 7),
            ("OPEN_TENANT", 8),
            ("REPORT_AUDIT", 9),
        )

    async def test_every_code_is_five_digits_in_declared_segment(self) -> None:
        """平台码固定五位、万位为已声明段位：合并视图按 `str(code)[0]` 取段，越界即落错段。"""
        declared = ConcurrentStableFrozenSet[int](int(member) for member in ErrorSegment)

        assert len(declared) == 9
        for member in ErrorCode:
            assert 10_000 <= int(member) <= 99_999, member.name
            assert int(member) // 10_000 in declared, member.name

    async def test_no_code_claims_product_segment(self) -> None:
        """10xxxx 起是产品段（`sys_module.errcode_segment` 分配），平台枚举不得占用。"""
        assert all(int(member) < 100_000 for member in ErrorCode)


class TestCodeIdentity(UnitCase):
    """码值：唯一、可按传输值反查、与整数等价。"""

    async def test_no_alias_among_members(self) -> None:
        """码值不得重复：`IntEnum` 遇重复值静默生成别名，等于把一个已发布码「改派」给新名字。"""
        assert len(ErrorCode) == len(ErrorCode.__members__)
        assert len(ConcurrentStableFrozenSet[int](int(member) for member in ErrorCode)) == len(ErrorCode)

    async def test_lookup_by_wire_value(self) -> None:
        """按传输值反查命中同一成员；未登记码值 fail-closed，不静默造新码。"""
        assert ErrorCode(10002) is ErrorCode.NOT_FOUND
        assert ErrorCode(20001) is ErrorCode.AUTH
        assert ErrorCode(82013) is ErrorCode.RESOURCE_ACCESS_DENIED
        for raw in (0, 9_999, 100_000):
            with pytest.raises(ValueError):
                ErrorCode(raw)

    async def test_int_equivalence_for_wire_format(self) -> None:
        """`IntEnum` 与整数等价：JSON 序列化为数字（前端按数字判等，字符串会整片失配）。"""
        assert json.loads(json.dumps({"code": ErrorCode.NOT_FOUND})) == {"code": 10002}
        assert ErrorCode.NOT_FOUND == 10002
        assert int(ErrorCode.NOT_FOUND) == ErrorCode.NOT_FOUND.value


class TestHttpStatusProjection(UnitCase):
    """HTTP 状态投影：表只承载平台码的非 200 语义，业务失败按 200 由 code 区分。"""

    async def test_table_keys_are_declared_codes(self) -> None:
        """状态表只能登记已声明平台码：拼错或已删的码会成为永远查不到的孤儿条目。"""
        for member in ERROR_CODE_HTTP_STATUS:
            assert isinstance(member, ErrorCode), member
            assert member is ErrorCode(int(member)), member

    async def test_statuses_are_valid_http_codes(self) -> None:
        """状态值须为合法 HTTP 状态；非 200 者必为 4xx/5xx（1xx/3xx 对业务错误无意义）。"""
        for member, status in ERROR_CODE_HTTP_STATUS.items():
            assert 100 <= status <= 599, member.name
            assert status == 200 or status >= 400, member.name

    async def test_unlisted_codes_default_to_200(self) -> None:
        """未登记的码按 200：参数校验 / 搜索 / 菜单等业务失败由 code 区分，不占传输层状态。"""
        for member in (ErrorCode.PARAM, ErrorCode.SEARCH_UNAVAILABLE, ErrorCode.MENU_LINK_BROKEN):
            assert member not in ERROR_CODE_HTTP_STATUS, member.name
            assert ERROR_CODE_HTTP_STATUS.get(member, 200) == 200, member.name

    async def test_transport_anchors(self) -> None:
        """传输层锚点：客户端按状态分流（401 跳登录 / 403 提示 / 429 退避 / 503 重试）。"""
        anchors = ConcurrentStableFrozenDict[ErrorCode, int](
            {
                ErrorCode.INTERNAL: 500,
                ErrorCode.NOT_FOUND: 404,
                ErrorCode.CONCURRENT_CONFLICT: 409,
                ErrorCode.RATE_LIMIT: 429,
                ErrorCode.DATABASE_UNAVAILABLE: 503,
                ErrorCode.SERVICE_UNAVAILABLE: 503,
                ErrorCode.AUTH: 401,
                ErrorCode.SESSION_EXPIRED: 401,
                ErrorCode.PERMISSION: 403,
                ErrorCode.TENANT_SUSPENDED: 403,
                ErrorCode.FILE_SIZE_EXCEEDED: 413,
                ErrorCode.IDP_TEST_FAILED: 502,
            }
        )
        for member, status in anchors.items():
            assert ERROR_CODE_HTTP_STATUS.get(member, 200) == status, member.name

    async def test_editing_domain_failures_stay_200(self) -> None:
        """表单 / 看板校验失败按业务失败 200 返回：前端统一按 code 提示。

        这两域的错误发生在已鉴权的编辑流程里，若映射成 4xx，前端会把业务提示当传输错误
        （弹全局错误或触发重登），故钉住「非不存在即 200」。
        """
        for member in (
            ErrorCode.FORM_LAYOUT_INVALID,
            ErrorCode.FORM_FIELD_TYPE_INVALID,
            ErrorCode.FORM_COLUMN_CONFLICT,
            ErrorCode.FORM_DDL_FAILED,
            ErrorCode.DASHBOARD_LAYOUT_INVALID,
            ErrorCode.DASHBOARD_BUILTIN_CARD_LOCKED,
            ErrorCode.DASHBOARD_ROLE_TEMPLATE_EXISTS,
        ):
            assert ERROR_CODE_HTTP_STATUS.get(member, 200) == 200, member.name
        assert ERROR_CODE_HTTP_STATUS[ErrorCode.FORM_NOT_CUSTOMIZABLE] == 404
        assert ERROR_CODE_HTTP_STATUS[ErrorCode.DASHBOARD_CARD_NOT_FOUND] == 404


class TestTableIsFrozen(UnitCase):
    """状态表运行期只读：改表会绕开「异常类为准 + 双源护栏」。"""

    async def test_is_frozen_snapshot(self) -> None:
        """类型与写入行为一起钉住：普通 dict 满足查表语义，却不拦运行期改写。"""
        assert isinstance(ERROR_CODE_HTTP_STATUS, ConcurrentStableFrozenDict)

        with pytest.raises(TypeError, match="只读快照"):
            ERROR_CODE_HTTP_STATUS[ErrorCode.PARAM] = 500
        with pytest.raises(TypeError, match="只读快照"):
            ERROR_CODE_HTTP_STATUS.set(ErrorCode.PARAM, 500)

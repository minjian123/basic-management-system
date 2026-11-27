"""core 异常体系（Kiwi 2606）：段位绑定、状态双源一致、消息回退与载荷约定。

为什么用「遍历全部子类」而不是逐类抄断言：本模块 250+ 个异常类的唯一职责是
「名字 ↔ 码位 ↔ 传输状态」的绑定，逐类抄表只是把源码复述一遍，还会随新增类腐烂；
遍历能自动覆盖新类，并当场暴露三类真实缺陷——码位落错段、状态与 `ERROR_CODE_HTTP_STATUS`
脱钩、复制粘贴用错码。名字层面的语义由各类 docstring 承诺，用例只在「传输层锚点」
（客户端据此分流的那批）逐项钉住。
"""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import cast

import pytest

from bms_core.core import exceptions
from bms_core.core.concurrent import ConcurrentStableFrozenDict, ConcurrentStableFrozenSet, ConcurrentStableList
from bms_core.core.error_codes import ERROR_CODE_HTTP_STATUS, ErrorCode
from bms_core.core.roots import BaseFrameworkObject
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(2606)

_SEGMENT_BASES = ConcurrentStableFrozenDict[type[exceptions.BizError], int](
    {
        exceptions.GeneralError: 1,
        exceptions.AuthError: 2,
        exceptions.UserDataError: 3,
        exceptions.ConfigError: 4,
        exceptions.MenuError: 4,
        exceptions.ConfigParamError: 4,
        exceptions.I18nError: 4,
        exceptions.FormDesignError: 4,
        exceptions.DashboardError: 4,
        exceptions.FileError: 5,
        exceptions.ImportError: 5,
        exceptions.PrintError: 5,
        exceptions.ExportError: 5,
        exceptions.TaskError: 7,
        exceptions.JobError: 7,
        exceptions.NotificationError: 7,
        exceptions.NoticeError: 7,
        exceptions.MailError: 7,
        exceptions.OpenTenantError: 8,
        exceptions.OidcError: 8,
        exceptions.ClientError: 8,
        exceptions.RecycleError: 9,
    }
)
"""段位基 → 码值万位（叶子类沿继承链回溯到这里）。"""


def _needs_code(cls: type[exceptions.BizError]) -> bool:
    """该异常是否必须显式传码（段位 / 域基类如此，叶子类都在构造时预置）。

    Args:
        cls: 异常类。

    Returns:
        bool: 首个无默认值参数存在即为基类。
    """
    return any(parameter.default is inspect.Parameter.empty for parameter in inspect.signature(cls).parameters.values())


def _collect_concrete(
    parent: type[exceptions.BizError], found: ConcurrentStableList[type[exceptions.BizError]]
) -> None:
    """深度优先收集**本模块定义**的可无参实例化具体异常类（保持定义序）。

    其他模块的派生（如 `msgclient.errors.MsgError`）随装配被导入，但码位与状态由各自模块
    自持，不属于本模块契约；不按 `__module__` 收口会把它们卷进来。

    Args:
        parent: 当前遍历节点。
        found: 收集结果。
    """
    for child in parent.__subclasses__():
        if child.__module__ != exceptions.__name__:
            continue
        if not _needs_code(child):
            found.append(child)
        _collect_concrete(child, found)


def _concrete_classes() -> ConcurrentStableList[type[exceptions.BizError]]:
    """全部具体异常类。

    Returns:
        ConcurrentStableList[type[exceptions.BizError]]: 可无参实例化的类。
    """
    found = ConcurrentStableList[type[exceptions.BizError]]()
    _collect_concrete(exceptions.BizError, found)
    return found


def _instantiate(cls: type[exceptions.BizError]) -> exceptions.BizError:
    """按无参构造实例化具体异常类。

    类型系统只能看到基类签名（`BizError.__init__` 需要码位），而具体类都已预置码位，
    故在收口处按「无参工厂」调用，避免每处写忽略注释。

    Args:
        cls: 具体异常类。

    Returns:
        exceptions.BizError: 实例。
    """
    return cast("Callable[[], exceptions.BizError]", cls)()


def _segment_of(cls: type[exceptions.BizError]) -> int | None:
    """异常类的段位（沿 MRO 找最近的段位基）。

    Args:
        cls: 异常类。

    Returns:
        int | None: 万位段号；直接挂在 `BizError` 下的（报表 / 审计等）为 None。
    """
    for base in cls.__mro__:
        if base in _SEGMENT_BASES:
            return _SEGMENT_BASES[base]
    return None


class TestBizErrorBase(UnitCase):
    """基类：码位整数化、消息回退、异常语义。"""

    async def test_defaults_to_i18n_key(self) -> None:
        """无消息时 `args` 与 `str` 同为 `error.<code>`（前端按该键取文案，两侧必须一致）。"""
        error = exceptions.BizError(ErrorCode.PARAM)

        assert error.code == 10001
        assert error.message is None
        assert error.args == ("error.10001",)
        assert str(error) == "error.10001"
        assert (error.http_status, error.data) == (200, None)

    async def test_accepts_message_status_and_data(self) -> None:
        """自定义消息、状态与载荷原样保留；码值接受模块自定义整数（非平台码）。"""
        error = exceptions.BizError(100_001, "模块自定义码", http_status=409, data={"k": 1})

        assert (error.code, error.message, error.http_status) == (100_001, "模块自定义码", 409)
        assert error.data == {"k": 1}
        assert str(error) == "模块自定义码"
        assert error.args == ("模块自定义码",)

    async def test_is_both_framework_object_and_exception(self) -> None:
        """既是框架对象（归位体系）又是 `Exception`：可 raise / 可按类型捕获。"""
        error = exceptions.NotFoundError("用户不存在")

        assert isinstance(error, BaseFrameworkObject)
        assert isinstance(error, Exception)
        assert exceptions.NotFoundError.object_kind == "biz_error"
        with pytest.raises(exceptions.NotFoundError) as caught:
            raise error
        assert caught.value is error


class TestSegmentBinding(UnitCase):
    """段位：每个异常类的码值万位必须等于其段位基。"""

    async def test_traversal_covers_whole_family(self) -> None:
        """遍历口径自检：250+ 类的家族不得因遍历实现缺陷被「空集通过」。"""
        classes = _concrete_classes()

        assert len(classes) >= 230
        assert len(ConcurrentStableFrozenSet[type[exceptions.BizError]](classes)) == len(classes)

    async def test_code_segment_matches_base(self) -> None:
        """码值万位 = 段位基（认证 2 / 用户与数据 3 / 配置 4 / 文件 5 / 任务 7 / 开放 8 / 审计 9）。"""
        platform_codes = ConcurrentStableFrozenSet[int](int(member) for member in ErrorCode)
        checked = 0

        for cls in _concrete_classes():
            error = _instantiate(cls)
            assert error.code in platform_codes, cls.__name__
            segment = _segment_of(cls)
            if segment is None:
                continue
            assert error.code // 10_000 == segment, cls.__name__
            checked += 1
        assert checked >= 200


class TestHttpStatusContract(UnitCase):
    """传输层状态：异常类预置值与错误码状态表双源一致。"""

    async def test_status_matches_error_code_table(self) -> None:
        """逐类比对 `http_status ↔ ERROR_CODE_HTTP_STATUS`；唯一允许偏差是会话失效的双场景同码。"""
        deviations = ConcurrentStableList[type[exceptions.BizError]]()

        for cls in _concrete_classes():
            error = _instantiate(cls)
            expected = ERROR_CODE_HTTP_STATUS.get(ErrorCode(error.code), 200)
            if error.http_status != expected:
                deviations.append(cls)
        assert deviations.to_list() == [exceptions.SessionExpiredError]

    async def test_session_expired_has_two_scenarios(self) -> None:
        """同码 `20012` 两场景：业务路径 200（前端温和提示），每请求鉴权 401（促重新登录）。"""
        business = exceptions.SessionExpiredError()
        auth = exceptions.SessionAuthError()

        assert business.code == auth.code == int(ErrorCode.SESSION_EXPIRED)
        assert (business.http_status, auth.http_status) == (200, 401)
        assert ERROR_CODE_HTTP_STATUS[ErrorCode.SESSION_EXPIRED] == 401

    async def test_transport_anchors(self) -> None:
        """客户端分流依赖的锚点：401 跳登录 / 403 提示 / 404 空态 / 409 重取 / 429 退避 / 5xx 报错。"""
        anchors = ConcurrentStableFrozenDict[type[exceptions.BizError], int](
            {
                exceptions.InternalError: 500,
                exceptions.ParamError: 200,
                exceptions.NotFoundError: 404,
                exceptions.ConflictError: 200,
                exceptions.ConcurrentConflictError: 409,
                exceptions.RateLimitError: 429,
                exceptions.AuthError: 401,
                exceptions.LoginFailedError: 401,
                exceptions.PermissionError: 403,
                exceptions.UserNotFoundError: 404,
                exceptions.UsernameExistsError: 409,
                exceptions.FileSizeExceededError: 413,
                exceptions.ServiceUnavailableError: 503,
                exceptions.TenantSuspendedError: 403,
                exceptions.IdpTestFailedError: 502,
                exceptions.TaskTriggerTooFrequentError: 429,
            }
        )

        for cls, status in anchors.items():
            assert _instantiate(cls).http_status == status, cls.__name__


class TestDomainBases(UnitCase):
    """域基类：码值作为构造参数、缺省 200；叶子类「不存在」按 404。"""

    async def test_domain_bases_take_code_and_default_to_200(self) -> None:
        """菜单 / 表单 / 看板三域基类不自带码位，构造时传入，缺省业务失败 200。"""
        cases = (
            (exceptions.MenuError(ErrorCode.MENU_LINK_BROKEN), ErrorCode.MENU_LINK_BROKEN),
            (exceptions.FormDesignError(ErrorCode.FORM_LAYOUT_INVALID), ErrorCode.FORM_LAYOUT_INVALID),
            (exceptions.DashboardError(ErrorCode.DASHBOARD_LAYOUT_INVALID), ErrorCode.DASHBOARD_LAYOUT_INVALID),
        )

        for error, code in cases:
            assert error.code == int(code)
            assert error.http_status == 200
        assert exceptions.MenuError(ErrorCode.MENU_NOT_FOUND, http_status=404).http_status == 404

    async def test_leaf_entities_missing_are_404(self) -> None:
        """三域的「实体不存在」按 404，其余业务校验按 200。"""
        assert exceptions.MenuNotFoundError().http_status == 404
        assert exceptions.FormNotCustomizableError().http_status == 404
        assert exceptions.DashboardCardNotFoundError().http_status == 404
        assert exceptions.MenuLinkBrokenError().http_status == 200
        assert exceptions.FormLayoutInvalidError().http_status == 200


class TestOidcErrors(UnitCase):
    """OIDC 子段：标准 OAuth2 错误串与状态成对，端点据此转标准错误 JSON。"""

    async def test_standard_error_strings_and_statuses(self) -> None:
        """六个标准错误串逐项核对（拼错会让客户端 OAuth 库解析失败）。"""
        expected = ConcurrentStableFrozenDict[type[exceptions.OidcError], tuple[str, int]](
            {
                exceptions.OidcInvalidRequestError: ("invalid_request", 400),
                exceptions.OidcInvalidClientError: ("invalid_client", 401),
                exceptions.OidcInvalidGrantError: ("invalid_grant", 400),
                exceptions.OidcInvalidScopeError: ("invalid_scope", 400),
                exceptions.OidcUnsupportedGrantError: ("unsupported_grant_type", 400),
                exceptions.OidcAccessDeniedError: ("access_denied", 401),
            }
        )

        for cls, pair in expected.items():
            error = cast("exceptions.OidcError", _instantiate(cls))
            assert (error.error, error.http_status) == pair, cls.__name__

    async def test_base_passes_code_and_error_through(self) -> None:
        """基类直接构造：错误串透传、状态缺省 400。"""
        error = exceptions.OidcError(ErrorCode.OIDC_INVALID_REQUEST, "custom_error")

        assert (error.code, error.error, error.http_status) == (
            int(ErrorCode.OIDC_INVALID_REQUEST),
            "custom_error",
            400,
        )


class TestPasswordPolicyPayload(UnitCase):
    """密码策略异常：`data` 与 `violations` 的装配分支。"""

    async def test_builds_payload_from_violations(self) -> None:
        """缺省组装 `{"violations": [...]}`；空清单回落空数组（`or ()` 分支）。"""
        empty = exceptions.PasswordPolicyViolationError()
        filled = exceptions.PasswordPolicyViolationError(violations=ConcurrentStableList[str](["length", "digit"]))

        assert empty.code == int(ErrorCode.PASSWORD_POLICY_VIOLATION)
        assert empty.http_status == 400
        assert empty.data == {"violations": []}
        assert filled.data == {"violations": ["length", "digit"]}

    async def test_explicit_data_wins(self) -> None:
        """显式 `data` 优先：调用方自带结构时不再包一层 `violations`。"""
        payload = {"violations": ["custom"], "source": "policy"}
        error = exceptions.PasswordPolicyViolationError(data=payload, violations=ConcurrentStableList[str](["ignored"]))

        assert error.data is payload

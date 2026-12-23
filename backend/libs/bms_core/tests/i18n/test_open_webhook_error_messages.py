"""开放接口与网络回调错误码、HTTP 映射与双语文案（01_03；Kiwi 3615）。

口径：
- `81101~81112`（开放接口）与 `82101~82107`（网络回调）共 19 码进入全局 `ErrorCode`，落 8xxxx 段；
- HTTP 状态按语义写入 `ERROR_CODE_HTTP_STATUS`（非 200），与异常类 `http_status` 双源一致；
- 异常类挂 `OpenApiError` / `WebhookError` 两个子段基（均属 `OpenTenantError`），缺省消息回落 `error.{code}`；
- 中英双语文案与《详细设计》§5.1 逐字一致，并经 `MESSAGE_SEEDS` / `default_message` 可读。
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.error_codes import ERROR_CODE_HTTP_STATUS, ErrorCode
from bms_core.core.exceptions import (
    BizError,
    OpenApiError,
    OpenClientCredentialInvalidError,
    OpenClientDisabledError,
    OpenGrantTypeUnsupportedError,
    OpenIpNotAllowedError,
    OpenQuotaExceededError,
    OpenRateLimitedError,
    OpenReplayRejectedError,
    OpenScopeNotGrantedError,
    OpenTenantError,
    OpenTokenExpiredError,
    OpenTokenInvalidError,
    OpenTokenRequestInvalidError,
    OpenTokenRevokedError,
    WebhookError,
    WebhookEventNotSubscribableError,
    WebhookLogNotFoundError,
    WebhookLogNotRetryableError,
    WebhookSecretResetConflictError,
    WebhookSubscriptionDisabledError,
    WebhookSubscriptionNotFoundError,
    WebhookUrlInvalidError,
)
from bms_core.i18n.error_seed import ERROR_MESSAGES
from bms_core.i18n.seed import MESSAGE_SEEDS, default_message
from bms_core.testing.case import UnitCase

pytestmark = pytest.mark.kiwi_id(3615)

_OPEN_WEBHOOK_CODES: ConcurrentStableList[tuple[int, str, Callable[[], BizError], str, str, int]] = (
    ConcurrentStableList(
        (
            (
                81101,
                "OPEN_CLIENT_CREDENTIAL_INVALID",
                OpenClientCredentialInvalidError,
                "客户端凭证无效",
                "Invalid client credentials",
                401,
            ),
            (
                81102,
                "OPEN_CLIENT_DISABLED",
                OpenClientDisabledError,
                "应用已停用",
                "The application is disabled",
                403,
            ),
            (
                81103,
                "OPEN_TOKEN_EXPIRED",
                OpenTokenExpiredError,
                "访问令牌已过期",
                "Access token has expired",
                401,
            ),
            (
                81104,
                "OPEN_TOKEN_REVOKED",
                OpenTokenRevokedError,
                "访问令牌已被撤销",
                "Access token has been revoked",
                401,
            ),
            (
                81105,
                "OPEN_TOKEN_INVALID",
                OpenTokenInvalidError,
                "访问令牌无效",
                "Invalid access token",
                401,
            ),
            (
                81106,
                "OPEN_SCOPE_NOT_GRANTED",
                OpenScopeNotGrantedError,
                "未授予所需授权范围",
                "Required scope is not granted",
                403,
            ),
            (
                81107,
                "OPEN_IP_NOT_ALLOWED",
                OpenIpNotAllowedError,
                "来源 IP 不在允许白名单内",
                "Source IP is not allowed",
                403,
            ),
            (
                81108,
                "OPEN_REPLAY_REJECTED",
                OpenReplayRejectedError,
                "请求重放或时间戳超出有效窗口",
                "Replayed request or timestamp out of window",
                409,
            ),
            (
                81109,
                "OPEN_RATE_LIMITED",
                OpenRateLimitedError,
                "开放接口调用过于频繁",
                "Open API rate limit exceeded",
                429,
            ),
            (
                81110,
                "OPEN_QUOTA_EXCEEDED",
                OpenQuotaExceededError,
                "租户开放接口调用量配额已用尽",
                "Tenant open API quota exceeded",
                429,
            ),
            (
                81111,
                "OPEN_GRANT_TYPE_UNSUPPORTED",
                OpenGrantTypeUnsupportedError,
                "不支持的授权类型",
                "Unsupported grant type",
                400,
            ),
            (
                81112,
                "OPEN_TOKEN_REQUEST_INVALID",
                OpenTokenRequestInvalidError,
                "令牌请求参数非法",
                "Invalid token request",
                400,
            ),
            (
                82101,
                "WEBHOOK_SUBSCRIPTION_NOT_FOUND",
                WebhookSubscriptionNotFoundError,
                "网络回调订阅不存在",
                "Webhook subscription not found",
                404,
            ),
            (
                82102,
                "WEBHOOK_SUBSCRIPTION_DISABLED",
                WebhookSubscriptionDisabledError,
                "网络回调订阅已停用",
                "Webhook subscription is disabled",
                409,
            ),
            (
                82103,
                "WEBHOOK_URL_INVALID",
                WebhookUrlInvalidError,
                "回调地址非法或不允许访问",
                "Callback URL is invalid or not allowed",
                400,
            ),
            (
                82104,
                "WEBHOOK_EVENT_NOT_SUBSCRIBABLE",
                WebhookEventNotSubscribableError,
                "事件不可订阅",
                "Event is not subscribable",
                400,
            ),
            (
                82105,
                "WEBHOOK_SECRET_RESET_CONFLICT",
                WebhookSecretResetConflictError,
                "网络回调密钥重置冲突",
                "Webhook secret reset conflict",
                409,
            ),
            (
                82106,
                "WEBHOOK_LOG_NOT_FOUND",
                WebhookLogNotFoundError,
                "网络回调推送记录不存在",
                "Webhook delivery record not found",
                404,
            ),
            (
                82107,
                "WEBHOOK_LOG_NOT_RETRYABLE",
                WebhookLogNotRetryableError,
                "推送记录当前状态不允许重试",
                "Webhook delivery record is not retryable",
                409,
            ),
        )
    )
)


class TestOpenWebhookErrorEnum(UnitCase):
    """19 码枚举成员、段位与唯一性。"""

    def test_enum_members_exist_with_expected_codes(self) -> None:
        """逐码核对 `ErrorCode` 成员名称、码值与反查一致。"""
        for code, name, exc_cls, _zh, _en, _status in _OPEN_WEBHOOK_CODES:
            member = getattr(ErrorCode, name)
            assert isinstance(member, ErrorCode)
            assert member.value == code
            assert int(member) == code
            assert ErrorCode(code) is member
            exc = exc_cls()
            assert exc.code == code

    def test_segment_and_unique_values(self) -> None:
        """19 码均为 8xxxx 五位码且枚举值不重复。"""
        values = ConcurrentStableList(member.value for member in ErrorCode)
        assert len(values) == len(set(values))
        for code, _name, _exc, _zh, _en, _status in _OPEN_WEBHOOK_CODES:
            assert 80001 <= code <= 89999
            assert len(str(code)) == 5
            assert sum(1 for value in values if value == code) == 1


class TestOpenWebhookErrorClassesAndStatus(UnitCase):
    """异常类默认状态 / 继承关系与 HTTP 状态表双源一致。"""

    def test_exception_defaults_inheritance_and_http_status(self) -> None:
        """异常缺省消息 `error.{code}`、状态表与异常类默认状态一致、继承链正确。"""
        for code, _name, exc_cls, _zh, _en, status in _OPEN_WEBHOOK_CODES:
            exc = exc_cls()
            assert isinstance(exc, BizError)
            assert isinstance(exc, OpenTenantError)
            assert type(exc).__module__ == "bms_core.core.exceptions"
            if 81101 <= code <= 81112:
                assert isinstance(exc, OpenApiError)
            else:
                assert isinstance(exc, WebhookError)
            assert exc.code == code
            assert exc.message is None
            assert str(exc) == f"error.{code}"
            assert exc.http_status == status
            assert ERROR_CODE_HTTP_STATUS.get(ErrorCode(code), 200) == status
            assert ErrorCode(code) in ERROR_CODE_HTTP_STATUS
            assert status != 200

    def test_bilingual_seed_messages_exact(self) -> None:
        """`ERROR_MESSAGES` 19 条中英文逐字一致、非空且互不相同。"""
        messages = {code: (zh, en) for code, zh, en in ERROR_MESSAGES}
        for code, _name, _exc, zh, en, _status in _OPEN_WEBHOOK_CODES:
            assert messages.get(code) == (zh, en)
            assert zh.strip() and en.strip()
            assert zh != en
            assert default_message(f"error.{code}", "zh-CN") == zh
            assert default_message(f"error.{code}", "en-US") == en

    def test_message_seeds_include_all_open_webhook_codes(self) -> None:
        """`MESSAGE_SEEDS` 含全部 `error.{code}` 键且与 `ERROR_MESSAGES` 一致。"""
        seeds = ConcurrentStableDict((key, (zh, en)) for key, zh, en in MESSAGE_SEEDS)
        for code, _name, _exc, zh, en, _status in _OPEN_WEBHOOK_CODES:
            assert seeds.get(f"error.{code}") == (zh, en)

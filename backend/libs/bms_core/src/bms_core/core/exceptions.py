"""core 层异常体系：统一业务异常基类、段位基类与常用子类。

- `BizError` 继承 `BaseFrameworkObject`（框架对象体系根：非数据对象 + `object_kind` 标识），同时是 `Exception`。
- **段位基类**（按错误码段位分基）：`GeneralError`（1xxxx 通用）、`AuthError`（2xxxx 认证）、
  `UserDataError`（3xxxx 用户与数据）、`ConfigError`（4xxxx 系统配置）、`FileError`（5xxxx 文件）、
  `OpenTenantError`（8xxxx 开放 / 租户 / SSO）；新增同段位错误码继承对应段位基。
- **段内子段基类**（同段位内的能力域细分）：`CaptchaError`（认证段验证码 `201xx` 子段）、
  `PrintError`（文件段打印与导出 PDF `502xx` 子段）；新增子段错误码继承对应子段基，
  子类构造时预置码位与 HTTP 状态。
- 错误码统一登记于 `app/core/error_codes.py`（段位见《架构设计 · 接口与集成》「错误码分段」节）。
- `http_status` 承载传输层语义（404 / 401 / 403 / 409 / 500），其余业务失败统一 200。
"""

from typing import ClassVar

from bms_core.core.concurrent import ConcurrentStableList
from bms_core.core.error_codes import ErrorCode
from bms_core.core.roots import BaseFrameworkObject


class BizError(BaseFrameworkObject, Exception):
    """业务异常基类：携带业务错误码、可选消息、HTTP 状态与数据。

    归位（09_05 批次 ②b）：错误体系根由 `BaseObject` 改挂**框架对象体系根**（非数据对象）；
    错误码段位（`GeneralError` / `AuthError` / … → `BizError`）与既有捕获语义不变。
    """

    object_kind: ClassVar[str] = "biz_error"

    code: int
    message: str | None
    http_status: int
    data: object | None

    def __init__(
        self,
        code: int,
        message: str | None = None,
        *,
        http_status: int = 200,
        data: object | None = None,
    ) -> None:
        """初始化业务异常。

        Args:
            code: 业务错误码（`ErrorCode` 或模块自定义码）。
            message: 提示信息（缺省由前端按 `error.{code}` 映射）。
            http_status: HTTP 状态码（默认 200，业务失败统一）。
            data: 随附数据（可选）。
        """
        super().__init__(message or f"error.{int(code)}")
        self.code = int(code)
        self.message = message
        self.http_status = http_status
        self.data = data

    def __str__(self) -> str:
        """字符串输出：优先消息，缺省回落 i18n key。"""
        return self.message or f"error.{self.code}"


class GeneralError(BizError):
    """通用段（`1xxxx`）异常基类。"""


class InternalError(GeneralError):
    """系统内部错误（未预期）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.INTERNAL, message, http_status=500, data=data)


class ParamError(GeneralError):
    """参数 / 校验失败。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.PARAM, message, data=data)


class NotFoundError(GeneralError):
    """资源不存在。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.NOT_FOUND, message, http_status=404, data=data)


class ConflictError(GeneralError):
    """业务冲突（唯一键 / 状态）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.CONFLICT, message, data=data)


class ConcurrentConflictError(GeneralError):
    """并发冲突（乐观锁 / 重试超限）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.CONCURRENT_CONFLICT, message, http_status=409, data=data)


class AuthError(BizError):
    """认证段（`2xxxx`）异常基类；本阶段码位 `20001`（认证失效）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.AUTH, message, http_status=401, data=data)


class LoginFailedError(AuthError):
    """登录失败：账号不存在或密码错误（`20002`；同码不区分，防账号枚举）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化登录失败异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.LOGIN_FAILED, message, http_status=401, data=data)


class AccountLockedError(AuthError):
    """账号已锁定（`20003` / 401）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化账号锁定异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.ACCOUNT_LOCKED, message, http_status=401, data=data)


class AccountDisabledError(AuthError):
    """账号已停用（`20004` / 401）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化账号停用异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.ACCOUNT_DISABLED, message, http_status=401, data=data)


class NeedTenantError(AuthError):
    """需要选择租户（`20007` / HTTP 200；免登录链路无法唯一解析租户，需用户补充租户标识）。

    业务失败统一 HTTP 200（与 `20012` 同口径）——前端请求层仅在 2xx 解包业务码；响应 `data` 为
    空（不携带租户清单，避免暴露租户目录）。
    """

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化「需要选择租户」异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选；本异常不使用）。
        """
        BizError.__init__(self, ErrorCode.TENANT_REQUIRED, message, data=data)


class PasswordResetError(AuthError):
    """找回密码段（认证段内自助找回子段）异常基类；子类在构造时预置码位与 HTTP 状态。"""


class PasswordResetTokenError(PasswordResetError):
    """重置令牌无效 / 过期 / 已使用（`20005` / 400；三态合一防枚举）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化重置令牌异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.PASSWORD_RESET_TOKEN_INVALID, message, http_status=400, data=data)


class PasswordResetTooFrequentError(PasswordResetError):
    """找回密码请求过于频繁（`20006` / 429；账号 / IP / 用户维度限流命中）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化找回限流异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.PASSWORD_RESET_TOO_FREQUENT, message, http_status=429, data=data)


class SessionError(AuthError):
    """会话段（认证段内会话治理子段）异常基类；子类在构造时预置码位与 HTTP 状态。"""


class SessionNotFoundError(SessionError):
    """会话不存在（`20011` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化会话不存在异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.SESSION_NOT_FOUND, message, http_status=404, data=data)


class SessionExpiredError(SessionError):
    """会话已失效（已过期 / 已登出；`20012`，业务失败 HTTP 200）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化会话失效异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.SESSION_EXPIRED, message, data=data)


class SessionRevokedError(SessionError):
    """会话已撤销（重复踢出已撤销会话；`20013`，业务失败 HTTP 200）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化会话已撤销异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.SESSION_REVOKED, message, data=data)


class SessionAuthError(SessionError):
    """登录态会话失效（请求鉴权链；`20012` / 401）。

    与 `SessionExpiredError`（同码、业务失败 HTTP 200）分场景：本异常用于**每请求登录态校验**
    （会话标记缺失 = 已踢出 / 登出 / 超限作废，或设备 / IP 不一致），一律 401 促前端重新登录。
    """

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化登录态会话失效异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.SESSION_EXPIRED, message, http_status=401, data=data)


class SsoError(AuthError):
    """SSO 段（认证段内 `2005x` 子段）异常基类；子类在构造时预置码位与 HTTP 状态。"""


class SsoProviderNotFoundError(SsoError):
    """IdP 配置不存在或已停用（`20051` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化 IdP 配置不存在异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.SSO_PROVIDER_NOT_FOUND, message, http_status=404, data=data)


class SsoCallbackError(SsoError):
    """回调校验失败（`state` / `nonce` / PKCE / ID Token / IdP 回传错误；`20052` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化回调校验失败异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.SSO_CALLBACK_FAILED, message, http_status=400, data=data)


class SsoProviderUnavailableError(SsoError):
    """外部 IdP 不可达或超时（发现 / 换码 / 用户信息 / JWKS；`20053` / 503）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化外部 IdP 不可达异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.SSO_PROVIDER_UNAVAILABLE, message, http_status=503, data=data)


class SsoIdentityUnmatchedError(SsoError):
    """未匹配本地用户且 JIT 未启用 / 被拒（`20054` / 403）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化身份未匹配异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.SSO_IDENTITY_UNMATCHED, message, http_status=403, data=data)


class SsoIdentityConflictError(SsoError):
    """身份映射冲突（多行 / 唯一约束冲突；`20055` / 409）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化身份映射冲突异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.SSO_IDENTITY_CONFLICT, message, http_status=409, data=data)


class LocalLoginGuardError(SsoError):
    """本地登录保护（预留，本期不触发；`20056` / 429）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化本地登录保护异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.LOCAL_LOGIN_GUARD, message, http_status=429, data=data)


class EnterpriseIdpError(SsoError):
    """企微 / 钉钉免登适配错误基类（认证段内 `2005x` 子段）；子类预置码位与 HTTP 状态。

    与 `SsoProviderUnavailableError`（20053）等既有 SSO 码区分：本子段承载两平台
    「配置 / 授权 / 不可达」三类专用语义，供前端按平台给出更精确的提示；SSO 链路对其
    优先放行、不再折回 20052 / 20053。
    """


class WecomConfigError(EnterpriseIdpError):
    """企业微信配置缺失 / 非法（`20057` / 503）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化企业微信配置异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.WECOM_CONFIG, message, http_status=503, data=data)


class WecomAuthError(EnterpriseIdpError):
    """企业微信授权失败（`code` 无效 / 用户未授权 / 不在可见范围；`20058` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化企业微信授权异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.WECOM_AUTH, message, http_status=400, data=data)


class WecomUnavailableError(EnterpriseIdpError):
    """企业微信接口不可达 / 超时 / 响应非法（`20059` / 503）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化企业微信不可达异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.WECOM_UNAVAILABLE, message, http_status=503, data=data)


class DingtalkConfigError(EnterpriseIdpError):
    """钉钉配置缺失 / 非法（`20060` / 503）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化钉钉配置异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.DINGTALK_CONFIG, message, http_status=503, data=data)


class DingtalkAuthError(EnterpriseIdpError):
    """钉钉授权失败（`code` 无效 / 用户未授权；`20061` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化钉钉授权异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.DINGTALK_AUTH, message, http_status=400, data=data)


class DingtalkUnavailableError(EnterpriseIdpError):
    """钉钉接口不可达 / 超时 / 响应非法（`20062` / 503）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化钉钉不可达异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.DINGTALK_UNAVAILABLE, message, http_status=503, data=data)


class IdpManageError(SsoError):
    """外部 IdP 配置管理面错误基类（认证段内 `2006x` 子段）；子类预置码位与 HTTP 状态。

    覆盖租户级 IdP 配置 CRUD / 启停 / 连通性测试（02_06）；与登录链路 SSO 码（`20051`~`20062`）区分，
    走平台统一响应体（非 OIDC 端点标准错误 JSON）。
    """


class IdpNotFoundError(IdpManageError):
    """IdP 配置不存在（`20063` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化 IdP 配置不存在异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.IDP_NOT_FOUND, message, http_status=404, data=data)


class IdpConfigInvalidError(IdpManageError):
    """IdP 配置写入校验失败（必填 / 类型 / 枚举 / 未知键 / 密钥引用 / SSRF；`20064` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化 IdP 配置非法异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.IDP_CONFIG_INVALID, message, http_status=400, data=data)


class IdpKeyConflictError(IdpManageError):
    """IdP 标识冲突（同租户内未软删重复；`20065` / 409）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化 IdP 标识冲突异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.IDP_KEY_CONFLICT, message, http_status=409, data=data)


class IdpTestFailedError(IdpManageError):
    """IdP 连通性测试不可达 / 不可探测（`20066` / 502；`data` 携测试结果）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化连通性测试失败异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.IDP_TEST_FAILED, message, http_status=502, data=data)


class CaptchaError(AuthError):
    """验证码段（认证段内 `201xx` 子段）异常基类；子类在构造时预置码位与 HTTP 状态。"""


class CaptchaVerifyError(CaptchaError):
    """验证码校验不通过（`20101`；业务失败，HTTP 统一 200）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化验证码校验异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.CAPTCHA_VERIFY_FAILED, message, data=data)


class CaptchaExpiredError(CaptchaError):
    """验证码不存在或已过期（`20102` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化验证码失效异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.CAPTCHA_EXPIRED, message, http_status=404, data=data)


class CaptchaTooFrequentError(CaptchaError):
    """验证码发送过于频繁（`20103` / 429）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化验证码频次异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.CAPTCHA_TOO_FREQUENT, message, http_status=429, data=data)


class RateLimitError(GeneralError):
    """限流拒绝（超出配额；防重放失败归 `AuthError`）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.RATE_LIMIT, message, http_status=429, data=data)


class DatabaseUnavailableError(GeneralError):
    """数据库不可用（主库故障只读降级时写被拒 / 无可用副本；`10006` / 503）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.DATABASE_UNAVAILABLE, message, http_status=503, data=data)


class ServiceUnavailableError(GeneralError):
    """下游服务不可用（超时 / 不可达 / 重试耗尽 / 熔断断开；`10007` / 503）。

    服务间调用失败时 `data` 携降级动作与依赖名（`BaseFallbackPolicy` 产物），
    供调用方按动作实现降级路径（基座只给动作、不接管调用链）。
    """

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.SERVICE_UNAVAILABLE, message, http_status=503, data=data)


class DataOwnershipError(GeneralError):
    """数据所有权违规（`enforce` 模式下跨服务库访问被拒；`10008` / 500）。

    运行时守卫（`boundary/table.py`）命中跨服务表访问且模式为 `enforce` 时抛出，
    调用方事务回滚；`warn` 模式只记录与计数、不抛错。
    """

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.DATA_OWNERSHIP, message, http_status=500, data=data)


class OutboxDeliveryError(GeneralError):
    """发件箱投递异常（`10009` / 500）。

    投递器取待投递 / 编排发生非预期异常时抛出；**单条事件发布失败不抛错**，
    走指数退避重试 / 转死信（看板人工处理）。
    """

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.OUTBOX_DELIVERY, message, http_status=500, data=data)


class EventContractError(GeneralError):
    """事件契约违规（`10010` / 500）。

    事件名 / 版本非法、未登记契约签发（`enforce` 模式）、契约不兼容、
    消费方不支持事件主版本时抛出；调用方事务回滚，消费侧转重试 / 死信。
    """

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.EVENT_CONTRACT, message, http_status=500, data=data)


class EventConsumeError(GeneralError):
    """事件消费异常（`10014` / 500）。

    消息体解码失败（毒消息）、事件类型非法、消费方不支持该主版本时抛出；消费组据此**不重试**、
    直接转死信（重试只会阻塞同 key 队列），由死信看板人工处置。
    """

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.EVENT_CONSUME, message, http_status=500, data=data)


class TransactionUnavailableError(GeneralError):
    """跨服务事务能力不可用（`10013` / 503）。

    `[transaction_manager].provider` 为 `null`（未启用强一致）或分支执行环境不具备两阶段能力
    时抛出——参与端点**明确拒绝**，**不静默降级**为最终一致（避免回到「一侧已改、另一侧未改」）。
    """

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.TRANSACTION_UNAVAILABLE, message, http_status=503, data=data)


class ConsistencyBarrierTimeout(GeneralError):
    """一致性屏障超时（`10011` / 409）。

    执行方经一致性屏障等待「目标变更已应用」超时（变更尚未收敛）时抛出；
    调用方按可重试错误处理（提示稍后重试），**不静默放行旧值**。
    """

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.CONSISTENCY_BARRIER, message, http_status=409, data=data)


class RedisUnavailableError(GeneralError):
    """Redis 基础能力不可用（`10012` / 503）。

    Redis 为基础（必需）能力：未启用（`provider=null`）或连接 / 命令失败时抛出，
    调用方按可重试错误处理（提示稍后重试），**不静默降级**（可降级域自行兜底）。
    """

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.REDIS_UNAVAILABLE, message, http_status=503, data=data)


class UserDataError(BizError):
    """用户与数据段（`3xxxx`）异常基类。"""


class PermissionError(UserDataError):
    """权限不足。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.PERMISSION, message, http_status=403, data=data)


class PasswordPolicyViolationError(UserDataError):
    """密码不符合复杂度策略（`30005` / 400；`data.violations` 为违规原因码清单）。"""

    def __init__(
        self,
        message: str | None = None,
        *,
        data: object | None = None,
        violations: ConcurrentStableList[str] | None = None,
    ) -> None:
        """初始化密码策略违规异常。

        Args:
            message: 提示信息。
            data: 随附数据（未提供时由 `violations` 组装）。
            violations: 违规原因码清单（`PASSWORD_VIOLATIONS` 子集）。
        """
        payload = data if data is not None else {"violations": list(violations or ())}
        super().__init__(ErrorCode.PASSWORD_POLICY_VIOLATION, message, http_status=400, data=payload)


class PasswordReusedError(UserDataError):
    """新密码与近 N 次历史密码重复（`30006` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化历史密码重复异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        super().__init__(ErrorCode.PASSWORD_REUSED, message, http_status=400, data=data)


class UserNotFoundError(UserDataError):
    """用户不存在或已软删除（`30002` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化用户不存在异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        super().__init__(ErrorCode.USER_NOT_FOUND, message, http_status=404, data=data)


class UsernameExistsError(UserDataError):
    """用户名已被占用（`30003` / 409；软删除后原账号可复用）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化用户名已存在异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        super().__init__(ErrorCode.USERNAME_EXISTS, message, http_status=409, data=data)


class UserProtectedError(UserDataError):
    """内置管理员不可停用 / 删除，或操作人不得操作自身（`30009` / 403）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化用户受保护异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        super().__init__(ErrorCode.USER_PROTECTED, message, http_status=403, data=data)


class UserSeparationConflictError(UserDataError):
    """三权分立冲突：同一用户不得兼任两类内置管理员（`30010` / 403）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化用户三权冲突异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        super().__init__(ErrorCode.USER_SEPARATION_CONFLICT, message, http_status=403, data=data)


class UserReferencedError(UserDataError):
    """用户仍被角色 / 流程引用，禁止删除（`30011` / 409）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化用户仍被引用异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        super().__init__(ErrorCode.USER_REFERENCED, message, http_status=409, data=data)


class PreferenceKeyInvalidError(UserDataError):
    """偏好键不在允许范围（`30021` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化偏好键非法异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        super().__init__(ErrorCode.PREFERENCE_KEY_INVALID, message, http_status=400, data=data)


class PreferenceValueInvalidError(UserDataError):
    """偏好值 JSON 非法或超出大小上限（`30022` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化偏好值非法异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        super().__init__(ErrorCode.PREFERENCE_VALUE_INVALID, message, http_status=400, data=data)


class PreferenceKeyLimitError(UserDataError):
    """单用户偏好键数超限（`30023` / 409）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化偏好键数超限异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        super().__init__(ErrorCode.PREFERENCE_KEY_LIMIT, message, http_status=409, data=data)


class PreferenceDndInvalidError(UserDataError):
    """免打扰时段配置非法（`30024` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化免打扰配置非法异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        super().__init__(ErrorCode.PREFERENCE_DND_INVALID, message, http_status=400, data=data)


class AccountLockError(UserDataError):
    """账号锁定记录段（用户与数据段内子段）异常基类；子类在构造时预置码位与 HTTP 状态。"""


class AccountLockNotFoundError(AccountLockError):
    """锁定记录不存在或已解锁（`30007`；业务失败 HTTP 200，解锁 / 详情幂等语义）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化锁定记录不存在异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        super().__init__(ErrorCode.ACCOUNT_LOCK_NOT_FOUND, message, data=data)


class RoleError(UserDataError):
    """角色段（用户与数据段内子段）异常基类；子类在构造时预置码位与 HTTP 状态。"""


class RoleNotFoundError(RoleError):
    """角色不存在（`30041` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化角色不存在异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        super().__init__(ErrorCode.ROLE_NOT_FOUND, message, http_status=404, data=data)


class RoleCodeExistsError(RoleError):
    """角色码已存在（`30042`；租户内唯一）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化角色码重复异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        super().__init__(ErrorCode.ROLE_CODE_EXISTS, message, data=data)


class RoleProtectedError(RoleError):
    """内置角色受保护（`30043`；不可删除 / 停用 / 变更归属）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化内置角色保护异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        super().__init__(ErrorCode.ROLE_PROTECTED, message, data=data)


class RoleAssignedError(RoleError):
    """角色仍存在分配（`30044`；用户分配或经产品只读契约核验的岗位 / 部门分配），禁止删除。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化角色仍被分配异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        super().__init__(ErrorCode.ROLE_ASSIGNED, message, data=data)


class RoleSubjectInvalidError(RoleError):
    """分配主体（用户）不存在或已停用（`30045`）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化主体无效异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        super().__init__(ErrorCode.ROLE_SUBJECT_INVALID, message, data=data)


class RoleTargetInvalidError(RoleError):
    """授权目标不存在或挂接链断裂（`30046`；菜单缺表单 / 表单缺业务 / 来源不匹配）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化授权目标无效异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        super().__init__(ErrorCode.ROLE_TARGET_INVALID, message, data=data)


class RoleScopeValueInvalidError(RoleError):
    """数据匹配通配符值非法或扩展权限参数不合法（`30047` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化数据权限取值非法异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        super().__init__(ErrorCode.ROLE_SCOPE_VALUE_INVALID, message, http_status=400, data=data)


class RoleSeparationConflictError(RoleError):
    """三权分立冲突（`30048`；授予将造成管理员职责互斥或兼任）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化三权冲突异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        super().__init__(ErrorCode.ROLE_SEPARATION_CONFLICT, message, http_status=403, data=data)


class RoleFieldMismatchError(RoleError):
    """字段权限配置与表单字段实体不匹配（`30049` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化字段不匹配异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        super().__init__(ErrorCode.ROLE_FIELD_MISMATCH, message, http_status=400, data=data)


class ConfigError(BizError):
    """系统配置段（`4xxxx`）异常基类：配置加载 / 校验失败（启动期致命，走启动失败路径）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.CONFIG, message, http_status=500, data=data)


class PluginError(ConfigError):
    """插件注册 / 构建校验失败（启动期致命；错误码 `40002`）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化插件异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.PLUGIN, message, http_status=500, data=data)


class CatalogError(ConfigError):
    """服务目录与契约登记校验失败（启动期致命；错误码 `40003`）。

    用于启动接库校验与离线清单校验的冲突 / 非法拒绝（见需求 03-2）。
    """

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化服务目录异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.CATALOG, message, http_status=500, data=data)


class MenuError(BizError):
    """菜单与权限元数据子段（系统配置段内 `402xx`）异常基类：权限元数据校验失败（运行期业务错误）。

    码位与概要《菜单管理》「错误码与异常处理」节对应；实体不存在按 404，其余业务校验按 200。
    """

    def __init__(
        self,
        code: ErrorCode,
        message: str | None = None,
        *,
        http_status: int = 200,
        data: object | None = None,
    ) -> None:
        """初始化菜单域异常。

        Args:
            code: 错误码（`402xx` 段）。
            message: 提示信息。
            http_status: HTTP 状态码（缺省 200）。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, code, message, http_status=http_status, data=data)


class MenuNotFoundError(MenuError):
    """菜单 / 表单 / 按钮 / 字段实体不存在（`40201` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化实体不存在异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        MenuError.__init__(self, ErrorCode.MENU_NOT_FOUND, message, http_status=404, data=data)


class MenuLinkBrokenError(MenuError):
    """挂接链断裂：表单未挂业务 / 菜单未挂表单 / 按钮未挂动作（`40202`）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化挂接链断裂异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        MenuError.__init__(self, ErrorCode.MENU_LINK_BROKEN, message, data=data)


class MenuPathConflictError(MenuError):
    """路由路径冲突或格式非法（`40203`）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化路径冲突异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        MenuError.__init__(self, ErrorCode.MENU_PATH_CONFLICT, message, data=data)


class MenuPlatformReadonlyError(MenuError):
    """业务 / 动作码为平台维护，租户侧不可增删改（`40204` / 403）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化平台码只读异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        MenuError.__init__(self, ErrorCode.MENU_PLATFORM_READONLY, message, http_status=403, data=data)


class MenuFieldKeyConflictError(MenuError):
    """字段键在表单内重复（`40205`）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化字段键重复异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        MenuError.__init__(self, ErrorCode.MENU_FIELD_KEY_CONFLICT, message, data=data)


class MenuReferencedError(MenuError):
    """菜单 / 表单 / 按钮 / 字段 / 业务码 / 动作码被引用，禁止停用或删除（`40206`）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化被引用禁用异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        MenuError.__init__(self, ErrorCode.MENU_REFERENCED, message, data=data)


class MenuFieldPermissionMismatchError(MenuError):
    """字段权限配置与字段实体不匹配（表单变更后未同步，`40207`）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化字段权限不匹配异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        MenuError.__init__(self, ErrorCode.MENU_FIELD_PERMISSION_MISMATCH, message, data=data)


class MenuI18nRequiredError(MenuError):
    """多语言文案缺少必填语言（请求语言 / 登录用户语言）的文案，或全部语言皆空（`40208`）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化多语言必填缺失异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        MenuError.__init__(self, ErrorCode.MENU_I18N_REQUIRED, message, data=data)


class MenuCodeConflictError(MenuError):
    """业务码 / 动作码 `code` 重复（`40209`）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化码重复异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        MenuError.__init__(self, ErrorCode.MENU_CODE_CONFLICT, message, data=data)


class MenuPermissionExistsError(MenuError):
    """权限码组合已存在（活动行；`40210`）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化组合重复异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        MenuError.__init__(self, ErrorCode.MENU_PERMISSION_EXISTS, message, data=data)


class MenuHelpKeyInvalidError(MenuError):
    """帮助锚点 `help_key` 非法（`40211` / 400）：格式 / 形状 / 长度 / 产品段不符或跨表重复。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化锚点非法异常。

        Args:
            message: 提示信息（须带具体违规段与原因）。
            data: 随附数据（可选；批量校验时为违规清单）。
        """
        MenuError.__init__(self, ErrorCode.MENU_HELP_KEY_INVALID, message, http_status=400, data=data)


class HelpAnchorUnresolvedError(MenuError):
    """帮助包目标锚点不可解析（`40008` / 400）：`help_key` 不存在或类型不匹配。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化锚点不可解析异常。

        Args:
            message: 提示信息（须带目标类型与键）。
            data: 随附数据（可选；宽松模式为违规清单）。
        """
        MenuError.__init__(self, ErrorCode.HELP_ANCHOR_UNRESOLVED, message, http_status=400, data=data)


class HelpPackageInvalidError(MenuError):
    """帮助包结构 / 内容非法（`40009` / 400）：清单、文章、分类、来源留痕或默认语言不合规。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化帮助包非法异常。

        Args:
            message: 提示信息（须带文件与违规字段）。
            data: 随附数据（可选；宽松模式为跳过清单）。
        """
        MenuError.__init__(self, ErrorCode.HELP_PACKAGE_INVALID, message, http_status=400, data=data)


class HelpPackageChecksumMismatchError(MenuError):
    """帮助包校验和不符（`40010` / 400）：格式非法或与实际内容不一致。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化校验和不符异常。

        Args:
            message: 提示信息（含期望值与实际值）。
            data: 随附数据（可选）。
        """
        MenuError.__init__(self, ErrorCode.HELP_PACKAGE_CHECKSUM_MISMATCH, message, http_status=400, data=data)


class HelpPackageVersionConflictError(MenuError):
    """帮助包版本冲突（`40011` / 400）：同版本不同校验和，或低于当前最高版本。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化版本冲突异常。

        Args:
            message: 提示信息（含产品、版本与期望版本）。
            data: 随附数据（可选）。
        """
        MenuError.__init__(self, ErrorCode.HELP_PACKAGE_VERSION_CONFLICT, message, http_status=400, data=data)


class HelpPackageNotLoadedError(MenuError):
    """帮助包未装载（`40012` / 404）：卸载时该产品没有任何包登记行。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化包未装载异常。

        Args:
            message: 提示信息（含产品键）。
            data: 随附数据（可选）。
        """
        MenuError.__init__(self, ErrorCode.HELP_PACKAGE_NOT_LOADED, message, http_status=404, data=data)


class HelpCategoryPathUnresolvedError(MenuError):
    """帮助分类路径不可解析（`40013` / 400）：包内未声明且租户既有分类中不存在。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化分类路径不可解析异常。

        Args:
            message: 提示信息（含文章 `source_key` 与分类路径）。
            data: 随附数据（可选）。
        """
        MenuError.__init__(self, ErrorCode.HELP_CATEGORY_PATH_UNRESOLVED, message, http_status=400, data=data)


class HelpContentError(MenuError):
    """帮助内容维护子段（系统配置段内 `40014`+）异常基类（12_01）。

    与 08_03 的包级异常（`40008`~`40013`）同属 `MenuError`；本层只做语义归拢，不改变段位基。
    """


class HelpCategoryNotFoundError(HelpContentError):
    """帮助分类不存在或已软删（`40014` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化分类不存在异常。

        Args:
            message: 提示信息（含分类主键 / 父级）。
            data: 随附数据（可选）。
        """
        MenuError.__init__(self, ErrorCode.HELP_CATEGORY_NOT_FOUND, message, http_status=404, data=data)


class HelpCategoryNotEmptyError(HelpContentError):
    """分类下存在子分类或文章，不能直接删除（`40015` / 200）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化分类非空异常。

        Args:
            message: 提示信息。
            data: 随附数据（`child_count` / `article_count`）。
        """
        MenuError.__init__(self, ErrorCode.HELP_CATEGORY_NOT_EMPTY, message, http_status=200, data=data)


class HelpArticleNotFoundError(HelpContentError):
    """帮助文章不存在、已软删或读者面不可见（`40016` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化文章不存在异常。

        Args:
            message: 提示信息（含文章主键）。
            data: 随附数据（可选）。
        """
        MenuError.__init__(self, ErrorCode.HELP_ARTICLE_NOT_FOUND, message, http_status=404, data=data)


class HelpArticleStateInvalidError(HelpContentError):
    """文章状态迁移不允许（`40017` / 200）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化状态非法异常。

        Args:
            message: 提示信息（含当前状态与目标动作）。
            data: 随附数据（可选）。
        """
        MenuError.__init__(self, ErrorCode.HELP_ARTICLE_STATE_INVALID, message, http_status=200, data=data)


class HelpArticleContentInvalidError(HelpContentError):
    """文章内容校验失败（`40018` / 200）：标题 / 正文超限、清洗后为空、AI 未审核。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化内容非法异常。

        Args:
            message: 提示信息（含违规字段）。
            data: 随附数据（可选）。
        """
        MenuError.__init__(self, ErrorCode.HELP_ARTICLE_CONTENT_INVALID, message, http_status=200, data=data)


class HelpArticleTargetConflictError(HelpContentError):
    """文章目标冲突（`40019` / 200）：同文章重复目标，或同来源已发布文章占用同目标。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化目标冲突异常。

        Args:
            message: 提示信息（含目标类型与键）。
            data: 随附数据（可选）。
        """
        MenuError.__init__(self, ErrorCode.HELP_ARTICLE_TARGET_CONFLICT, message, http_status=200, data=data)


class HelpFeedbackInvalidError(HelpContentError):
    """反馈请求非法（`40020` / 200）：反馈类型不在值域、评论超长。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化反馈非法异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        MenuError.__init__(self, ErrorCode.HELP_FEEDBACK_INVALID, message, http_status=200, data=data)


class HelpPackagePathInvalidError(HelpContentError):
    """帮助包装载路径非法（`40021` / 200）：绝对路径、越出配置根目录、不存在。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化包路径非法异常。

        Args:
            message: 提示信息（含入参路径）。
            data: 随附数据（可选）。
        """
        MenuError.__init__(self, ErrorCode.HELP_PACKAGE_PATH_INVALID, message, http_status=200, data=data)


class HelpLocaleUnsupportedError(HelpContentError):
    """文章语言不在租户启用语言清单内（`40022` / 200）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化语言不支持异常。

        Args:
            message: 提示信息（含语言标识）。
            data: 随附数据（可选）。
        """
        MenuError.__init__(self, ErrorCode.HELP_LOCALE_UNSUPPORTED, message, http_status=200, data=data)


class HelpCategoryInvalidError(HelpContentError):
    """分类结构非法（`40023` / 200）：同级同名、成环、深度超限。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化分类结构非法异常。

        Args:
            message: 提示信息（含分类名 / 父级）。
            data: 随附数据（可选）。
        """
        MenuError.__init__(self, ErrorCode.HELP_CATEGORY_INVALID, message, http_status=200, data=data)


class ConfigParamError(BizError):
    """系统参数管理子段（系统配置段内 `405xx`）异常基类。

    与 `ConfigError`（`40001`，启动期配置加载失败）区分：本段是**运行期参数维护**的业务错误。
    """


class ConfigKeyNotFoundError(ConfigParamError):
    """系统参数不存在或已删除（`40501` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化参数不存在异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.CONFIG_KEY_NOT_FOUND, message, http_status=404, data=data)


class ConfigKeyExistsError(ConfigParamError):
    """系统参数键重复（`40502` / 409）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化参数键重复异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.CONFIG_KEY_EXISTS, message, http_status=409, data=data)


class ConfigKeyInvalidError(ConfigParamError):
    """系统参数键格式非法（`40503` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化参数键非法异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.CONFIG_KEY_INVALID, message, http_status=400, data=data)


class ConfigValueInvalidError(ConfigParamError):
    """系统参数值非法（类型 / 长度，`40504` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化参数值非法异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.CONFIG_VALUE_INVALID, message, http_status=400, data=data)


class ConfigDependencyUnsatisfiedError(ConfigParamError):
    """系统参数依赖不满足（`40505` / 409）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化依赖不满足异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.CONFIG_DEPENDENCY_UNSATISFIED, message, http_status=409, data=data)


class ConfigDefaultProtectedError(ConfigParamError):
    """平台默认参数受保护（未覆盖项不可删除，`40506` / 403）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化默认项受保护异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.CONFIG_DEFAULT_PROTECTED, message, http_status=403, data=data)


class ConfigNoPlatformDefaultError(ConfigParamError):
    """参数无平台默认值（重置无意义，`40507` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化无平台默认异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.CONFIG_NO_PLATFORM_DEFAULT, message, http_status=400, data=data)


class I18nError(ConfigError):
    """国际化段（`440xx`）异常基类：语言清单与语言包维护。"""


class LocaleCodeExistsError(I18nError):
    """语言标识已存在（`44001` / 409，大小写不敏感）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化语言标识冲突异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.LOCALE_CODE_EXISTS, message, http_status=409, data=data)


class LocaleHasMessagesError(I18nError):
    """语言仍存在语言包数据，不可删除（`44002` / 409）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化语言存在文案异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.LOCALE_HAS_MESSAGES, message, http_status=409, data=data)


class I18nMessageKeyInvalidError(I18nError):
    """文案 key / 语言标识 / 文案值格式非法（`44003` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化格式非法异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.I18N_MESSAGE_KEY_INVALID, message, http_status=400, data=data)


class LocaleLastEnabledError(I18nError):
    """至少保留一种启用的语言（`44004` / 409）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化无启用语言异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.LOCALE_LAST_ENABLED, message, http_status=409, data=data)


class LocaleDefaultProtectedError(I18nError):
    """默认语言不可停用 / 不可删除（`44005` / 403）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化默认语言受保护异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.LOCALE_DEFAULT_PROTECTED, message, http_status=403, data=data)


class LocaleDefaultConflictError(I18nError):
    """默认语言标记缺失或重复（`44006` / 409）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化默认语言标记异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.LOCALE_DEFAULT_CONFLICT, message, http_status=409, data=data)


class LocaleNotFoundError(I18nError):
    """语言不存在（`44007` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化语言不存在异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.LOCALE_NOT_FOUND, message, http_status=404, data=data)


class I18nMessageNotFoundError(I18nError):
    """语言包文案不存在 / 平台默认文案不可删除（`44008` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化文案不存在异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.I18N_MESSAGE_NOT_FOUND, message, http_status=404, data=data)


class TimezoneInvalidError(I18nError):
    """时区标识非法（不在 IANA 清单内，`44009` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化时区非法异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.TIMEZONE_INVALID, message, http_status=400, data=data)


class UserLocaleInvalidError(I18nError):
    """语言偏好未登记或未启用（`44010` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化语言偏好非法异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.USER_LOCALE_INVALID, message, http_status=400, data=data)


class FileError(BizError):
    """文件段（`5xxxx`）异常基类：上传 / 下载 / 分片 / 导入导出与打印导出。"""


class FileTypeNotAllowedError(FileError):
    """文件类型不允许（扩展名或服务端嗅探不在白名单，`50101` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化类型不允许异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.FILE_TYPE_NOT_ALLOWED, message, http_status=400, data=data)


class FileSizeExceededError(FileError):
    """文件大小超限（整包 / 单文件 / 分片尺寸，`50102` / 413）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化大小超限异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.FILE_SIZE_EXCEEDED, message, http_status=413, data=data)


class FileChecksumMismatchError(FileError):
    """校验值不符（分片 SHA256 或合并后整文件 SHA256，`50103` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化校验不符异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.FILE_CHECKSUM_MISMATCH, message, http_status=400, data=data)


class FileUploadSessionInvalidError(FileError):
    """上传会话无效（不存在 / 已合并 / 已过期 / 已取消，`50104` / 409）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化会话无效异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.FILE_UPLOAD_SESSION_INVALID, message, http_status=409, data=data)


class FileRecordNotFoundError(FileError):
    """文件元数据不存在（含跨租户 / 已软删，`50106` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化文件不存在异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.FILE_NOT_FOUND, message, http_status=404, data=data)


class FilePreviewUnsupportedError(FileError):
    """不支持在线预览（非图片 / PDF，`50108` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化预览不支持异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.FILE_PREVIEW_UNSUPPORTED, message, http_status=400, data=data)


class FileObjectMissingError(FileError):
    """元数据在而对象已丢失（取址前复核失败，`50109` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化对象丢失异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.FILE_OBJECT_MISSING, message, http_status=404, data=data)


class ImportError(FileError):
    """Excel 批量导入子段（文件段内 `503xx`）异常基类；子类在构造时预置码位与 HTTP 状态。"""


class ImportTemplateMismatchError(ImportError):
    """模板不匹配（缺 sheet / 表头列数、列序、列头文本不一致，`50301` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化模板不匹配异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.IMPORT_TEMPLATE_MISMATCH, message, http_status=400, data=data)


class ImportFileInvalidError(ImportError):
    """文件非法（非 xlsx / 容器损坏 / zip 超限 / 无数据行，`50302` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化文件非法异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.IMPORT_FILE_INVALID, message, http_status=400, data=data)


class ImportFileTooLargeError(ImportError):
    """文件超限（`50303` / 413）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化文件超限异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.IMPORT_FILE_TOO_LARGE, message, http_status=413, data=data)


class ImportRowLimitExceededError(ImportError):
    """数据行数超限（`50304` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化行数超限异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.IMPORT_ROW_LIMIT_EXCEEDED, message, http_status=400, data=data)


class ImportIdempotencyRequiredError(ImportError):
    """缺少 / 非法幂等键（`50305` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化幂等键缺失异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.IMPORT_IDEMPOTENCY_REQUIRED, message, http_status=400, data=data)


class ImportReportNotFoundError(ImportError):
    """错误明细不存在 / 过期 / 无错误（`50306` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化错误明细不存在异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.IMPORT_REPORT_NOT_FOUND, message, http_status=404, data=data)


class ImportBizNotRegisteredError(ImportError):
    """导入业务未注册 / 作业不属于该业务（`50307` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化业务未注册异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.IMPORT_BIZ_NOT_REGISTERED, message, http_status=404, data=data)


class ImportReportNotReadyError(ImportError):
    """作业未终态，错误明细尚未生成（`50308` / 409）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化错误明细未就绪异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.IMPORT_REPORT_NOT_READY, message, http_status=409, data=data)


class ImportSourceMissingError(ImportError):
    """源文件对象丢失（`50309` / 500；作业不可重试）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化源文件丢失异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.IMPORT_SOURCE_MISSING, message, http_status=500, data=data)


class ImportCommitFailedError(ImportError):
    """整批写入失败（`50310` / 500；已回滚，未落库）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化整批写入失败异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.IMPORT_COMMIT_FAILED, message, http_status=500, data=data)


class PrintError(FileError):
    """打印与导出 PDF 子段（文件段内 `502xx`）异常基类；子类在构造时预置码位与 HTTP 状态。"""


class PrintTemplateNotFoundError(PrintError):
    """打印模板不存在（`50201` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化打印模板不存在异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.PRINT_TEMPLATE_NOT_FOUND, message, http_status=404, data=data)


class PrintArtifactNotFoundError(PrintError):
    """导出产物不存在或已过期（`50202` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化导出产物不存在异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.PRINT_ARTIFACT_NOT_FOUND, message, http_status=404, data=data)


class PrintBatchLimitError(PrintError):
    """批量打印超限（`50203`；业务失败，HTTP 统一 200）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化批量打印超限异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.PRINT_BATCH_LIMIT_EXCEEDED, message, data=data)


class OpenTenantError(BizError):
    """开放 / 租户 / SSO 段（`8xxxx`）异常基类。"""


class TenantNotFoundError(OpenTenantError):
    """租户不存在（未知租户；`80001` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.TENANT_NOT_FOUND, message, http_status=404, data=data)


class TenantSuspendedError(OpenTenantError):
    """租户已停用（`80002` / 403；引擎强制回收后拒绝访问）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.TENANT_SUSPENDED, message, http_status=403, data=data)


class TenantAccessDeniedError(OpenTenantError):
    """目标租户不可访问（不在当前用户可访问集合；`80003` / 403）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.TENANT_ACCESS_DENIED, message, http_status=403, data=data)


class MultipleActiveTenantsError(OpenTenantError):
    """启用租户不唯一（免登录链路无法默认定位租户；`80004` / 409）。

    内部租户注册契约信号：远端租户源据内部端点响应映射为本异常，identity 免登录链路捕获后转
    认证段 `20007`（需要选择租户）。`data` 为空（不携带租户清单）。
    """

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化「启用租户不唯一」异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        super().__init__(ErrorCode.TENANT_SCOPE_AMBIGUOUS, message, http_status=409, data=data)


class TenantCodeExistsError(OpenTenantError):
    """租户编码已存在（管理面开通唯一性校验；`82001` / 409）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.TENANT_CODE_EXISTS, message, http_status=409, data=data)


class TenantAdminNotFoundError(OpenTenantError):
    """租户不存在或已删除（管理面 CRUD；`82002` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.TENANT_ADMIN_NOT_FOUND, message, http_status=404, data=data)


class TenantStateConflictError(OpenTenantError):
    """租户状态不允许当前操作（开通中 / 已停用 / 重复开通进行中；`82003` / 409）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.TENANT_STATE_CONFLICT, message, http_status=409, data=data)


class TenantDomainConflictError(OpenTenantError):
    """租户域名冲突（子域名已被占用；`82004` / 409）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.TENANT_DOMAIN_CONFLICT, message, http_status=409, data=data)


class TenantQuotaExceededError(OpenTenantError):
    """租户配额超限（用户数 / 存储 / 开放接口调用量；`82005` / 409）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.TENANT_QUOTA_EXCEEDED, message, http_status=409, data=data)


class TenantProvisionFailedError(OpenTenantError):
    """租户建库 / 建表 / 种子失败（已清理已建库，需人工介入；`82006` / 500）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.TENANT_PROVISION_FAILED, message, http_status=500, data=data)


class TenantModuleUnavailableError(OpenTenantError):
    """模块未注册或未启用（`sys_tenant_module` 引用校验失败；`82007` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.TENANT_MODULE_UNAVAILABLE, message, http_status=400, data=data)


class TenantModuleDisabledError(OpenTenantError):
    """租户模块已停用（停用模块的接口 / 入口被拒；`82008` / 403）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.TENANT_MODULE_DISABLED, message, http_status=403, data=data)


class TenantDeleteConfirmError(OpenTenantError):
    """注销确认码缺失或不匹配（须等于租户编码；`82014` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.TENANT_DELETE_CONFIRM_MISMATCH, message, http_status=400, data=data)


class TenantRetentionClosedError(OpenTenantError):
    """保留期已过（已到清理时点，不可恢复；`82015` / 409）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.TENANT_RETENTION_CLOSED, message, http_status=409, data=data)


class ScopeModuleNotRegisteredError(OpenTenantError):
    """作用域模块键未在模块注册中登记（`82009` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.SCOPE_MODULE_NOT_REGISTERED, message, http_status=400, data=data)


class ScopeModuleDisabledError(OpenTenantError):
    """作用域模块键已登记但未启用（`82010` / 403）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.SCOPE_MODULE_DISABLED, message, http_status=403, data=data)


class ScopeResourceTypeNotRegisteredError(OpenTenantError):
    """作用域资源类型未注册或已停用（`82011` / 400；对外不区分两者）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.SCOPE_RESOURCE_TYPE_NOT_REGISTERED, message, http_status=400, data=data)


class ScopeResourceOutOfBoundsError(OpenTenantError):
    """作用域资源取值越界或归属不符（`82012` / 403；不回显登记规则）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.SCOPE_RESOURCE_OUT_OF_BOUNDS, message, http_status=403, data=data)


class ResourceAccessDeniedError(OpenTenantError):
    """资源级授权拒绝（`82013` / 403；产品资源级 ACL 拒绝，07D `02_05`）。

    **对外不区分「资源不存在」与「无权访问」**：两条路径同码同文案，防止借拒绝差异探测资源存在性；
    内部由产品 ACL 实现记录真实原因。
    """

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.RESOURCE_ACCESS_DENIED, message, http_status=403, data=data)


class OidcError(OpenTenantError):
    """OIDC Provider 子段（开放 / 租户 / SSO 段内 `8010x`）异常基类。

    携标准 OAuth2 错误串（`error`）与描述；端点边界据此转标准错误 JSON（不进平台统一响应体）。
    """

    error: str
    """标准 OAuth2 错误串（如 `invalid_request`）。"""

    def __init__(
        self,
        code: int,
        error: str,
        message: str | None = None,
        *,
        http_status: int = 400,
        data: object | None = None,
    ) -> None:
        super().__init__(code, message, http_status=http_status, data=data)
        self.error = error


class OidcInvalidRequestError(OidcError):
    """OIDC 请求非法（缺参 / `response_type` 不支持 / 未知客户端；`80101` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.OIDC_INVALID_REQUEST, "invalid_request", message, http_status=400, data=data)


class OidcInvalidClientError(OidcError):
    """客户端认证失败（未知客户端或密钥错误；`80102` / 401）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.OIDC_INVALID_CLIENT, "invalid_client", message, http_status=401, data=data)


class OidcInvalidGrantError(OidcError):
    """授权码无效 / 已消费 / 过期 / PKCE 不符（`80103` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.OIDC_INVALID_GRANT, "invalid_grant", message, http_status=400, data=data)


class OidcInvalidScopeError(OidcError):
    """scope 未注册或缺少 `openid`（`80104` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.OIDC_INVALID_SCOPE, "invalid_scope", message, http_status=400, data=data)


class OidcUnsupportedGrantError(OidcError):
    """`grant_type` 不支持（`80105` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(
            ErrorCode.OIDC_UNSUPPORTED_GRANT, "unsupported_grant_type", message, http_status=400, data=data
        )


class OidcAccessDeniedError(OidcError):
    """未登录且未配登录页（`80106` / 401）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.OIDC_ACCESS_DENIED, "access_denied", message, http_status=401, data=data)


class ClientError(OpenTenantError):
    """客户端注册子段（开放 / 租户 / SSO 段内 `8011x`）异常基类；走平台统一响应体。"""


class ClientNotFoundError(ClientError):
    """客户端不存在（`80111` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.CLIENT_NOT_FOUND, message, http_status=404, data=data)


class ClientInvalidError(ClientError):
    """客户端字段非法（`80112` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.CLIENT_INVALID, message, http_status=400, data=data)


class ClientConflictError(ClientError):
    """客户端标识冲突（`80113` / 409）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.CLIENT_CONFLICT, message, http_status=409, data=data)


class OpenApiError(OpenTenantError):
    """开放接口子段（开放 / 租户 / SSO 段内 `811xx`）异常基类；走平台统一响应体。"""


class OpenClientCredentialInvalidError(OpenApiError):
    """客户端凭证无效（`81101` / 401）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.OPEN_CLIENT_CREDENTIAL_INVALID, message, http_status=401, data=data)


class OpenClientDisabledError(OpenApiError):
    """应用已停用（`81102` / 403）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.OPEN_CLIENT_DISABLED, message, http_status=403, data=data)


class OpenTokenExpiredError(OpenApiError):
    """访问令牌已过期（`81103` / 401）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.OPEN_TOKEN_EXPIRED, message, http_status=401, data=data)


class OpenTokenRevokedError(OpenApiError):
    """访问令牌已被撤销（`81104` / 401）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.OPEN_TOKEN_REVOKED, message, http_status=401, data=data)


class OpenTokenInvalidError(OpenApiError):
    """访问令牌无效（`81105` / 401）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.OPEN_TOKEN_INVALID, message, http_status=401, data=data)


class OpenScopeNotGrantedError(OpenApiError):
    """未授予所需授权范围（`81106` / 403）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.OPEN_SCOPE_NOT_GRANTED, message, http_status=403, data=data)


class OpenIpNotAllowedError(OpenApiError):
    """来源 IP 不在允许白名单内（`81107` / 403）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.OPEN_IP_NOT_ALLOWED, message, http_status=403, data=data)


class OpenReplayRejectedError(OpenApiError):
    """请求重放或时间戳超出有效窗口（`81108` / 409）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.OPEN_REPLAY_REJECTED, message, http_status=409, data=data)


class OpenRateLimitedError(OpenApiError):
    """开放接口调用过于频繁（`81109` / 429）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.OPEN_RATE_LIMITED, message, http_status=429, data=data)


class OpenQuotaExceededError(OpenApiError):
    """租户开放接口调用量配额已用尽（`81110` / 429）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.OPEN_QUOTA_EXCEEDED, message, http_status=429, data=data)


class OpenGrantTypeUnsupportedError(OpenApiError):
    """不支持的授权类型（`81111` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.OPEN_GRANT_TYPE_UNSUPPORTED, message, http_status=400, data=data)


class OpenTokenRequestInvalidError(OpenApiError):
    """令牌请求参数非法（`81112` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.OPEN_TOKEN_REQUEST_INVALID, message, http_status=400, data=data)


class WebhookError(OpenTenantError):
    """网络回调子段（开放 / 租户 / SSO 段内 `821xx`）异常基类；走平台统一响应体。"""


class WebhookSubscriptionNotFoundError(WebhookError):
    """网络回调订阅不存在（`82101` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.WEBHOOK_SUBSCRIPTION_NOT_FOUND, message, http_status=404, data=data)


class WebhookSubscriptionDisabledError(WebhookError):
    """网络回调订阅已停用（`82102` / 409）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.WEBHOOK_SUBSCRIPTION_DISABLED, message, http_status=409, data=data)


class WebhookUrlInvalidError(WebhookError):
    """回调地址非法或不允许访问（`82103` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.WEBHOOK_URL_INVALID, message, http_status=400, data=data)


class WebhookEventNotSubscribableError(WebhookError):
    """事件不可订阅（`82104` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.WEBHOOK_EVENT_NOT_SUBSCRIBABLE, message, http_status=400, data=data)


class WebhookSecretResetConflictError(WebhookError):
    """网络回调密钥重置冲突（`82105` / 409）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.WEBHOOK_SECRET_RESET_CONFLICT, message, http_status=409, data=data)


class WebhookLogNotFoundError(WebhookError):
    """网络回调推送记录不存在（`82106` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.WEBHOOK_LOG_NOT_FOUND, message, http_status=404, data=data)


class WebhookLogNotRetryableError(WebhookError):
    """推送记录当前状态不允许重试（`82107` / 409）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.WEBHOOK_LOG_NOT_RETRYABLE, message, http_status=409, data=data)


class TaskError(BizError):
    """任务调度段（`7xxxx`）异常基类。"""


class TaskNotFoundError(TaskError):
    """任务不存在或已删除（`70001` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.TASK_NOT_FOUND, message, http_status=404, data=data)


class TaskCronInvalidError(TaskError):
    """cron 表达式非法或永不触发（`70002` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.TASK_CRON_INVALID, message, http_status=400, data=data)


class TaskHandlerNotRegisteredError(TaskError):
    """handler 未登记（白名单外执行体路径，`70003` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.TASK_HANDLER_NOT_REGISTERED, message, http_status=400, data=data)


class TaskArgsInvalidError(TaskError):
    """任务参数不可解析（`70004` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.TASK_ARGS_INVALID, message, http_status=400, data=data)


class TaskDefinitionDuplicateError(TaskError):
    """任务定义重复（代码 / 名称唯一冲突，`70005` / 409）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.TASK_DEFINITION_DUPLICATE, message, http_status=409, data=data)


class TaskTriggerTooFrequentError(TaskError):
    """手动触发过于频繁（冷却窗口内重复触发，`70006` / 429）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.TASK_TRIGGER_TOO_FREQUENT, message, http_status=429, data=data)


class JobError(BizError):
    """异步作业段（`71xxx`）异常基类。"""


class JobNotFoundError(JobError):
    """作业不存在（含跨租户 / 已清理，`71001` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.JOB_NOT_FOUND, message, http_status=404, data=data)


class JobTypeNotRegisteredError(JobError):
    """作业类型未声明 / 不属于本服务（`71002` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.JOB_TYPE_NOT_REGISTERED, message, http_status=400, data=data)


class JobNotCancelableError(JobError):
    """终态作业不可取消（`71003` / 409）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.JOB_NOT_CANCELABLE, message, http_status=409, data=data)


class JobNotRetryableError(JobError):
    """非 dead / failed 作业不可重试（`71004` / 409）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.JOB_NOT_RETRYABLE, message, http_status=409, data=data)


class JobPayloadInvalidError(JobError):
    """负载非 JSON 对象 / 版本不匹配（`71005` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.JOB_PAYLOAD_INVALID, message, http_status=400, data=data)


class JobHandlerNotRegisteredError(JobError):
    """声明存在但代码侧 handler 缺失 / 解析失败（`71006` / 500）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.JOB_HANDLER_NOT_REGISTERED, message, http_status=500, data=data)


class NotificationError(BizError):
    """通知中心段（`70xxx`）异常基类。"""


class NotificationNotFoundError(NotificationError):
    """通知不存在或已删除（`70101` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.NOTIFICATION_NOT_FOUND, message, http_status=404, data=data)


class NotificationForbiddenError(NotificationError):
    """无权读取他人通知（`70102` / 403）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.NOTIFICATION_FORBIDDEN, message, http_status=403, data=data)


class NotificationBatchInvalidError(NotificationError):
    """批量已读参数非法（空 / 超上限，`70103` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.NOTIFICATION_BATCH_INVALID, message, http_status=400, data=data)


class NotificationGenerateError(NotificationError):
    """通知生成失败（消费落库异常，`70104` / 500）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.NOTIFICATION_GENERATE_FAILED, message, http_status=500, data=data)


class NotificationPushUnreachableError(NotificationError):
    """推送不可达（目标无活动连接，`70105` / 503；不向业务抛出）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.NOTIFICATION_PUSH_UNREACHABLE, message, http_status=503, data=data)


class NotificationDeleteForbiddenError(NotificationError):
    """无权删除他人通知（`70106` / 403）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.NOTIFICATION_DELETE_FORBIDDEN, message, http_status=403, data=data)


class NoticeError(NotificationError):
    """公告段（`702xx`）异常基类。"""


class NoticeNotFoundError(NoticeError):
    """公告不存在或已删除（`70201` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.NOTICE_NOT_FOUND, message, http_status=404, data=data)


class NoticeNotVisibleError(NoticeError):
    """公告未发布 / 未到发布时间 / 已过期下线（`70202` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.NOTICE_NOT_VISIBLE, message, http_status=404, data=data)


class NoticeTimeInvalidError(NoticeError):
    """发布时间与过期时间非法（`70203` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.NOTICE_TIME_INVALID, message, http_status=400, data=data)


class NoticeStatusConflictError(NoticeError):
    """公告状态冲突（`70204` / 409）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.NOTICE_STATUS_CONFLICT, message, http_status=409, data=data)


class NoticeContentInvalidError(NoticeError):
    """公告内容校验失败（`70205` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.NOTICE_CONTENT_INVALID, message, http_status=400, data=data)


class NoticeAudienceUnavailableError(NoticeError):
    """应读人数读取不可用（`70206` / 503）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.NOTICE_AUDIENCE_UNAVAILABLE, message, http_status=503, data=data)


class MailError(NotificationError):
    """邮件模板与发送段（`703xx`）异常基类。"""


class MailTemplateNotFoundError(MailError):
    """邮件模板不存在、已停用或无可用的内置默认（`70301` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.MAIL_TEMPLATE_NOT_FOUND, message, http_status=404, data=data)


class TemplateSyntaxInvalidError(MailError):
    """模板语法校验失败（`70302` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.TEMPLATE_SYNTAX_INVALID, message, http_status=400, data=data)


class TemplateRenderError(MailError):
    """沙箱渲染失败、缺参、超时或输出超限（`70303` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.TEMPLATE_RENDER_FAILED, message, http_status=400, data=data)


class SmsTemplateUnavailableError(MailError):
    """短信模板不存在、已停用或与当前渠道不匹配（`70304` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.SMS_TEMPLATE_UNAVAILABLE, message, http_status=404, data=data)


class ChannelConfigInvalidError(MailError):
    """SMTP / 短信渠道未配置或配置无效（`70305` / 503）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.CHANNEL_CONFIG_INVALID, message, http_status=503, data=data)


class SendRateLimitedError(MailError):
    """发送过于频繁（`70306` / 429；本任务预留，不实现限流）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        super().__init__(ErrorCode.SEND_RATE_LIMITED, message, http_status=429, data=data)


class ExportError(FileError):
    """列表导出子段（文件段内 `504xx`）异常基类；子类在构造时预置码位与 HTTP 状态。"""


class ExportBizNotRegisteredError(ExportError):
    """导出业务未注册（`50401` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化导出业务未注册异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.EXPORT_BIZ_NOT_REGISTERED, message, http_status=400, data=data)


class ExportJobNotFoundError(ExportError):
    """导出作业不存在 / 不属于当前租户（`50402` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化导出作业不存在异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.EXPORT_JOB_NOT_FOUND, message, http_status=404, data=data)


class ExportArtifactMissingError(ExportError):
    """产物对象不存在（已过期清理或写入失败，`50403` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化产物缺失异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.EXPORT_ARTIFACT_MISSING, message, http_status=404, data=data)


class ExportRowLimitExceededError(ExportError):
    """导出行数超过 `export.max_rows`（`50404` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化行数超限异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.EXPORT_ROW_LIMIT_EXCEEDED, message, http_status=400, data=data)


class ExportJobFailedError(ExportError):
    """导出执行失败（取数 / 渲染 / 落存储异常，`50405` / 409；整批未产出或产物已清）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化导出失败异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.EXPORT_JOB_FAILED, message, http_status=409, data=data)


class OperationLogNotFoundError(BizError):
    """操作日志不存在（`90201` / 404；含分片未命中）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化操作日志不存在异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.OPERATION_LOG_NOT_FOUND, message, http_status=404, data=data)


class LoginLogNotFoundError(BizError):
    """登录日志不存在（`90301` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化登录日志不存在异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.LOGIN_LOG_NOT_FOUND, message, http_status=404, data=data)


class LogTimeRangeExceededError(BizError):
    """日志查询时间跨度超限（`90203` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化时间跨度超限异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.LOG_TIME_RANGE_EXCEEDED, message, http_status=400, data=data)


class DataAuditLogNotFoundError(BizError):
    """数据变更审计记录不存在（`90401` / 404；含分片未命中）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化数据变更审计不存在异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.DATA_AUDIT_LOG_NOT_FOUND, message, http_status=404, data=data)


class ArchivePolicyDuplicateError(BizError):
    """归档策略已存在（`93001` / 409；同表重复配置）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化归档策略重复异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.ARCHIVE_POLICY_DUPLICATE, message, http_status=409, data=data)


class ArchivePolicyRunningError(BizError):
    """归档策略执行中（`93002` / 409；不可修改 / 删除 / 重复触发）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化策略执行中异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.ARCHIVE_POLICY_RUNNING, message, http_status=409, data=data)


class ArchiveChainIncompleteError(BizError):
    """审计链完整性校验不通过（`93003` / 409；归档中止）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化链校验失败异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.ARCHIVE_CHAIN_INCOMPLETE, message, http_status=409, data=data)


class ArchiveBatchFailedError(BizError):
    """归档批次失败（`93004` / 500；迁移 / 导出异常）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化批次失败异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.ARCHIVE_BATCH_FAILED, message, http_status=500, data=data)


class ArchiveDataNotFoundError(BizError):
    """归档数据不存在（`93005` / 404；含已冷化 / 已处置）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化归档数据不存在异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.ARCHIVE_DATA_NOT_FOUND, message, http_status=404, data=data)


class ArchiveDestroyConfirmRequiredError(BizError):
    """合规销毁确认缺失（`93006` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化销毁确认缺失异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.ARCHIVE_DESTROY_CONFIRM_REQUIRED, message, http_status=400, data=data)


class ArchivePolicyDisabledError(BizError):
    """归档策略已停用（`93007` / 409）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化策略停用异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.ARCHIVE_POLICY_DISABLED, message, http_status=409, data=data)


class ArchiveQueryRangeExceededError(BizError):
    """归档查询时间范围过大（`93008` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化查询范围过大异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.ARCHIVE_QUERY_RANGE_EXCEEDED, message, http_status=400, data=data)


class MonitorError(BizError):
    """系统监控 / 缓存子段（9xxxx 段内 `931xx`）异常基类（01_02）。

    只做语义归拢，不改变段位基；具体错误码由子类携带。
    """


class CachePrefixUnknownError(MonitorError):
    """缓存前缀不在允许清理的白名单内（`93101` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化缓存前缀未登记异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.CACHE_PREFIX_UNKNOWN, message, http_status=400, data=data)


class CachePrefixInvalidError(MonitorError):
    """缓存前缀非法（`93102` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化缓存前缀非法异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.CACHE_PREFIX_INVALID, message, http_status=400, data=data)


class CachePersistentKeyForbiddenError(MonitorError):
    """持久状态类缓存键禁止清理（`93103` / 403）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化持久状态键禁止清理异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.CACHE_PERSISTENT_KEY_FORBIDDEN, message, http_status=403, data=data)


class CacheDependencyUnavailableError(MonitorError):
    """缓存依赖不可用（`93104` / 503）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化缓存依赖不可用异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.CACHE_DEPENDENCY_UNAVAILABLE, message, http_status=503, data=data)


class CacheCleanFailedError(MonitorError):
    """缓存清理失败（`93105` / 500）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化缓存清理失败异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.CACHE_CLEAN_FAILED, message, http_status=500, data=data)


class CacheRefreshFailedError(MonitorError):
    """热数据刷新失败（`93106` / 500）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化热数据刷新失败异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.CACHE_REFRESH_FAILED, message, http_status=500, data=data)


class GrafanaConfigUnavailableError(MonitorError):
    """Grafana 入口配置不可用（`93107` / 503）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化 Grafana 配置不可用异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.GRAFANA_CONFIG_UNAVAILABLE, message, http_status=503, data=data)


class MonitorDependencyQueryFailedError(MonitorError):
    """依赖状态查询失败（`93108` / 503）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化依赖状态查询失败异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.MONITOR_DEPENDENCY_QUERY_FAILED, message, http_status=503, data=data)


class BackupError(BizError):
    """备份管理子段（9xxxx 段内 `94xxx`）异常基类（01_02）。

    只做语义归拢，不改变段位基；具体错误码由子类携带。
    """


class BackupTaskExistsError(BackupError):
    """备份任务已存在（同名重复，`94001` / 409）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化备份任务重复异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.BACKUP_TASK_EXISTS, message, http_status=409, data=data)


class BackupAlreadyRunningError(BackupError):
    """备份任务正在执行，暂不可重复触发（`94002` / 409）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化备份执行中冲突异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.BACKUP_ALREADY_RUNNING, message, http_status=409, data=data)


class BackupExecutionFailedError(BackupError):
    """备份执行失败（`94003` / 500）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化备份执行失败异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.BACKUP_EXECUTION_FAILED, message, http_status=500, data=data)


class BackupFileNotFoundError(BackupError):
    """备份文件不存在或已过期清理（`94004` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化备份文件不存在异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.BACKUP_FILE_NOT_FOUND, message, http_status=404, data=data)


class BackupRestoreVerifyInvalidError(BackupError):
    """恢复演练登记失败：备份记录非成功状态或不存在（`94005` / 409）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化恢复演练登记非法异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.BACKUP_RESTORE_VERIFY_INVALID, message, http_status=409, data=data)


class RecycleError(BizError):
    """回收站子段（报表 / 审计段内 `950xx`）异常基类（13_01）。

    只做语义归拢，不改变段位基；具体错误码由子类携带。
    """


class RecycleRecordNotFoundError(RecycleError):
    """回收站记录不存在 / 未删除 / 已物理清理（`95001` / 404）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化记录不存在异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.RECYCLE_RECORD_NOT_FOUND, message, http_status=404, data=data)


class RecycleRestoreConflictError(RecycleError):
    """恢复唯一冲突（`95002` / 409；唯一键被占用）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化恢复冲突异常。

        Args:
            message: 提示信息。
            data: 随附数据（冲突表 / 字段 / 冲突行主键清单）。
        """
        BizError.__init__(self, ErrorCode.RECYCLE_RESTORE_CONFLICT, message, http_status=409, data=data)


class RecycleAlreadyRestoredError(RecycleError):
    """数据已被其他操作恢复（`95003` / 409；并发保护）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化已恢复异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.RECYCLE_ALREADY_RESTORED, message, http_status=409, data=data)


class RecycleTableNotSupportedError(RecycleError):
    """表不在回收站纳管范围 / 审计类数据 / 子表不可单独恢复（`95004` / 400）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化表不支持异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, ErrorCode.RECYCLE_TABLE_NOT_SUPPORTED, message, http_status=400, data=data)


class FormDesignError(BizError):
    """表单定制子段（系统配置段内 `404xx`）异常基类：布局 / 属性 / 自建字段 / DDL / 校验（10_01）。

    码位与概要《表单定制》「错误码与异常处理」节对应；实体不存在按 404，其余业务校验按 200
    （与菜单元数据域同口径：业务失败统一 200 + 业务码）。
    """

    def __init__(
        self,
        code: ErrorCode,
        message: str | None = None,
        *,
        http_status: int = 200,
        data: object | None = None,
    ) -> None:
        """初始化表单定制域异常。

        Args:
            code: 错误码（`404xx` 段）。
            message: 提示信息。
            http_status: HTTP 状态码（缺省 200）。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, code, message, http_status=http_status, data=data)


class FormNotCustomizableError(FormDesignError):
    """表单不存在 / 不可定制（`40401` / 404）：无效业务码、平台库表、分片表或物理表不可解析。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化表单不可定制异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        FormDesignError.__init__(self, ErrorCode.FORM_NOT_CUSTOMIZABLE, message, http_status=404, data=data)


class FormFieldKeyConflictError(FormDesignError):
    """字段 key 与平台字段或既有自建字段冲突（`40402`）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化字段键冲突异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        FormDesignError.__init__(self, ErrorCode.FORM_FIELD_KEY_CONFLICT, message, data=data)


class FormLayoutInvalidError(FormDesignError):
    """布局结构非法（`40403`）：列数、分区结构或字段引用格式错误。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化布局结构非法异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选；批量时为问题清单）。
        """
        FormDesignError.__init__(self, ErrorCode.FORM_LAYOUT_INVALID, message, data=data)


class FormFieldTypeInvalidError(FormDesignError):
    """字段类型不在白名单（`40404`）：含富文本等未放开类型。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化字段类型非法异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        FormDesignError.__init__(self, ErrorCode.FORM_FIELD_TYPE_INVALID, message, data=data)


class FormDdlFailedError(FormDesignError):
    """建列失败（`40405`）：DDL 执行异常，可重试。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化建列失败异常。

        Args:
            message: 提示信息（含异常类型与目标列）。
            data: 随附数据（可选）。
        """
        FormDesignError.__init__(self, ErrorCode.FORM_DDL_FAILED, message, data=data)


class FormColumnConflictError(FormDesignError):
    """物理列已存在且元数据不一致（`40406`）：同名列冲突，复用需先恢复元数据。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化列冲突异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        FormDesignError.__init__(self, ErrorCode.FORM_COLUMN_CONFLICT, message, data=data)


class FormFieldDisabledReferencedError(FormDesignError):
    """布局引用已停用 / 建列失败的自建字段（`40407`）。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化引用停用字段异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        FormDesignError.__init__(self, ErrorCode.FORM_FIELD_DISABLED_REFERENCED, message, data=data)


class FormAttrInvalidError(FormDesignError):
    """字段属性校验规则非法（`40408`）：正则 / 长度 / 范围 / 选项集标识 / 默认值越域。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化属性非法异常。

        Args:
            message: 提示信息（须带具体违规规则与原因）。
            data: 随附数据（可选）。
        """
        FormDesignError.__init__(self, ErrorCode.FORM_ATTR_INVALID, message, data=data)


class DashboardError(BizError):
    """首页工作台子段（系统配置段内 `403xx`）异常基类：卡片注册 / 模板 / 布局解析（11_01）。

    码位与概要《首页工作台》「错误码与异常处理」节对应；实体不存在按 404，其余业务校验按 200
    （与菜单元数据 / 表单定制同口径：业务失败统一 200 + 业务码）。
    """

    def __init__(
        self,
        code: ErrorCode,
        message: str | None = None,
        *,
        http_status: int = 200,
        data: object | None = None,
    ) -> None:
        """初始化工作台域异常。

        Args:
            code: 错误码（`403xx` 段）。
            message: 提示信息。
            http_status: HTTP 状态码（缺省 200）。
            data: 随附数据（可选）。
        """
        BizError.__init__(self, code, message, http_status=http_status, data=data)


class DashboardCardNotFoundError(DashboardError):
    """卡片不存在或已停用（`40301` / 404）：布局 / 模板引用无效 `code`，或按码取卡未命中。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化卡片不存在异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        DashboardError.__init__(self, ErrorCode.DASHBOARD_CARD_NOT_FOUND, message, http_status=404, data=data)


class DashboardCardCodeConflictError(DashboardError):
    """卡片标识重复（`40302`）：新建 / 编辑数据集卡时 `code` 已被占用。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化卡片码冲突异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        DashboardError.__init__(self, ErrorCode.DASHBOARD_CARD_CODE_CONFLICT, message, data=data)


class DashboardDatasetUnavailableError(DashboardError):
    """数据集不存在或不可用（`40303`）：数据集卡引用的数据集已停用 / 删除。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化数据集不可用异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        DashboardError.__init__(self, ErrorCode.DASHBOARD_DATASET_UNAVAILABLE, message, data=data)


class DashboardLayoutInvalidError(DashboardError):
    """布局校验失败（`40304`）：尺寸越界、网格重叠、重复码、超量或结构非法。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化布局非法异常。

        Args:
            message: 提示信息（须带具体违规项）。
            data: 随附数据（可选）。
        """
        DashboardError.__init__(self, ErrorCode.DASHBOARD_LAYOUT_INVALID, message, data=data)


class DashboardRoleNotFoundError(DashboardError):
    """角色不存在或已停用（`40305`）：角色模板绑定无效角色。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化角色不存在异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        DashboardError.__init__(self, ErrorCode.DASHBOARD_ROLE_NOT_FOUND, message, data=data)


class DashboardPlatformTemplateExistsError(DashboardError):
    """平台默认模板仅允许一份（`40306`）：重复创建 `scope=platform` 模板。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化平台模板重复异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        DashboardError.__init__(self, ErrorCode.DASHBOARD_PLATFORM_TEMPLATE_EXISTS, message, data=data)


class DashboardRoleTemplateExistsError(DashboardError):
    """该角色已存在模板（`40307`）：为已有模板的角色重复创建角色模板。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化角色模板重复异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        DashboardError.__init__(self, ErrorCode.DASHBOARD_ROLE_TEMPLATE_EXISTS, message, data=data)


class DashboardBuiltinCardLockedError(DashboardError):
    """内置卡不可修改定义（`40308`）：租户对 `card_type=builtin` 执行编辑（除状态）或删除。"""

    def __init__(self, message: str | None = None, *, data: object | None = None) -> None:
        """初始化内置卡锁定异常。

        Args:
            message: 提示信息。
            data: 随附数据（可选）。
        """
        DashboardError.__init__(self, ErrorCode.DASHBOARD_BUILTIN_CARD_LOCKED, message, data=data)

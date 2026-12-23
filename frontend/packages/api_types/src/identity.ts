/**
 * 服务契约生成类型：identity
 *
 * 本文件由 `frontend/packages/api_types/scripts/generate.mjs` 生成，请勿手工修改。
 * 来源：deploy/contracts/identity.json（服务契约快照，唯一事实源）。
 * 重新生成：pnpm run api_types:gen
 */
export interface paths {
    "/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Root
         * @description 应用信息。
         *
         *     显式声明 `x-error-codes: []`：本端点不触达业务判定，没有产品码可声明
         *     （与探针同性质，区别于「漏声明」）。
         *
         *     Returns:
         *         ApiResponse: {code, message, data:{name, version}}。
         */
        get: operations["root__get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/.well-known/jwks.json": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get Jwks
         * @description 取公开 JWKS 文档（服务令牌 + 用户令牌公钥合并）。
         *
         *     Args:
         *         request: 请求对象（取应用装配的服务 / 用户令牌签发者）。
         *
         *     Returns:
         *         dict[str, object]: 标准 JWKS 文档（只含公钥）。
         *
         *     Raises:
         *         HTTPException: 两域 kid 冲突 / 文档非法（503，fail-closed）。
         */
        get: operations["get_jwks__well_known_jwks_json_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/open/token": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Issue Token
         * @description 客户端凭证换访问令牌（Client Credentials）。
         *
         *     Args:
         *         request: 请求对象（表单 / Basic 凭证 / 租户 / 来源 IP）。
         *         tenant_ctx: 全局租户中间件解析的租户上下文（`tenant` 参数缺省时回落）。
         *         tenant_source: 租户源（`tenant` 参数按租户编码解析）。
         *         hasher: 口令哈希实现（客户端密钥比对）。
         *         rate_limiter: 限流实现（按 client 维度计数）。
         *         oauth_server: 开放接口 OAuth 服务端实现（null 占位 / 真实 jwt 按配置切换）。
         *         config_source: 系统参数来源（读取 `open.*` 有效期与限流档位）。
         *         auditor: 开放调用审计记录器。
         *
         *     Returns:
         *         Response: 成功为 `200` 标准 OAuth2 顶层 JSON（`Cache-Control: no-store`）；失败由全局处理器输出
         *         平台统一错误体。
         */
        post: operations["issue_token_api_open_token_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/auth/change-password": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Change Password
         * @description 自助改密（首登强制改密 / 常规改密）：旧口令校验 → 策略校验 → 更新 → 其它会话失效。
         *
         *     Args:
         *         request: 请求对象（取引擎注册表与会话工厂）。
         *         req: 改密请求（旧口令 / 新口令）。
         *         auth: 登录态（用户主键 / 当前会话）。
         *         tenant_ctx: 请求上下文租户。
         *         client: 服务间调用客户端（platform 凭据接口）。
         *         security: 会话安全原语。
         *         store: 会话标记存储。
         *         publisher: 实时推送器。
         *
         *     Returns:
         *         ApiResponse: 统一响应（data 为改密结果）。
         *
         *     Raises:
         *         AuthError: 缺少登录态 / 租户上下文、旧口令不正确（20001 / 401）。
         *         PasswordPolicyViolationError: 新口令不符合策略（30005）。
         *         PasswordReusedError: 新口令命中历史（30006）。
         */
        post: operations["change_password_api_v1_auth_change_password_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/auth/forgot-password": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Forgot Password
         * @description 发起找回：验证码 / 限流 / 重置目标解析 → 生成令牌并占位发送（恒 `{sent: true}`）。
         *
         *     Args:
         *         request: 请求对象（取应用配置与引擎注册表）。
         *         req: 发起找回请求（标识 / 验证码 / 租户）。
         *         captcha: 验证码基座。
         *         limiter: 限流基座。
         *         client: 服务间调用客户端。
         *         state_store: 流程状态存储。
         *         notifier: 通知基座。
         *         security: 会话安全原语。
         *         store: 会话标记存储。
         *         publisher: 实时推送器。
         *         tenant_ctx: 请求上下文租户。
         *         tenant_source: 租户源。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为发起结果（`PasswordForgotResult`）。
         *
         *     Raises:
         *         NeedTenantError: 未提供租户且存在多个启用租户、无法唯一解析（20007/200；data 为空）。
         */
        post: operations["forgot_password_api_v1_auth_forgot_password_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/auth/introspect": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Introspect
         * @description 网关认证子请求：公开路径放行；受保护路径校验用户 JWT 并换发网关服务 JWT。
         *
         *     Args:
         *         request: 请求对象（取应用配置）。
         *         verifier: 统一校验器（按 `aud=api` 校验用户 JWT）。
         *         issuer: 服务 JWT 签发者（换发网关服务 JWT）。
         *         tenant_source: 租户源（由令牌租户主键解析租户编码，注入 `X-Tenant-Id` 头）。
         *         authorization: 客户端 `Authorization` 头（网关经 `request_headers` 转发）。
         *         forwarded_uri: 原始请求 URI（网关 `forward-auth` 添加的 `X-Forwarded-Uri`）。
         *
         *     Returns:
         *         Response: 200（公开路径 / 校验通过，含身份头与网关服务 JWT）或 401 / 503。
         */
        get: operations["introspect_api_v1_auth_introspect_get"];
        put?: never;
        /**
         * Introspect
         * @description 网关认证子请求：公开路径放行；受保护路径校验用户 JWT 并换发网关服务 JWT。
         *
         *     Args:
         *         request: 请求对象（取应用配置）。
         *         verifier: 统一校验器（按 `aud=api` 校验用户 JWT）。
         *         issuer: 服务 JWT 签发者（换发网关服务 JWT）。
         *         tenant_source: 租户源（由令牌租户主键解析租户编码，注入 `X-Tenant-Id` 头）。
         *         authorization: 客户端 `Authorization` 头（网关经 `request_headers` 转发）。
         *         forwarded_uri: 原始请求 URI（网关 `forward-auth` 添加的 `X-Forwarded-Uri`）。
         *
         *     Returns:
         *         Response: 200（公开路径 / 校验通过，含身份头与网关服务 JWT）或 401 / 503。
         */
        post: operations["introspect_api_v1_auth_introspect_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/auth/login": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Login
         * @description 本地账号密码登录：验证码 / 限流 / platform 凭据校验 → 签发双 token 并建会话。
         *
         *     Args:
         *         request: 请求对象。
         *         req: 登录请求。
         *         response: 响应对象（下发 refresh cookie）。
         *         issuer: 用户双 token 签发者。
         *         security: 会话安全原语。
         *         store: 会话标记存储。
         *         captcha: 验证码基座。
         *         limiter: 限流基座。
         *         client: 服务间调用客户端。
         *         tenant_ctx: 请求上下文租户。
         *         tenant_source: 租户源。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为登录结果（`LoginResult`）。
         *
         *     Raises:
         *         NeedTenantError: 未提供租户且存在多个启用租户、无法唯一解析（20007/200；data 为空）。
         */
        post: operations["login_api_v1_auth_login_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/auth/logout": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Logout
         * @description 登出（幂等）：refresh 入黑名单 + 会话撤销 + 删标记；清 cookie。
         *
         *     Args:
         *         request: 请求对象（读 refresh cookie）。
         *         response: 响应对象（清 refresh cookie）。
         *         issuer: 用户双 token 签发者。
         *         security: 会话安全原语。
         *         store: 会话标记存储。
         *         captcha: 验证码基座（未使用，保持服务构造一致）。
         *         limiter: 限流基座（未使用）。
         *         client: 服务间调用客户端（未使用）。
         *         tenant_ctx: 请求上下文租户。
         *
         *     Returns:
         *         ApiResponse: 统一响应（data 为 null）。
         */
        post: operations["logout_api_v1_auth_logout_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/auth/me": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Me
         * @description 当前用户概要（首屏静默续期恢复用户上下文）。
         *
         *     字段与登录响应**同字段、同语义**；用户不存在 / 账号停用按登录态失效（401）返回，前端据此走
         *     统一 401 路径（清会话 + 跳登录）；platform 不可达按 `10007` / 503 fail-closed。
         *
         *     Args:
         *         auth: 登录态身份契约（用户主键 / 租户主键与编码）。
         *         client: 服务间调用客户端（构造 platform 内部接口客户端）。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为用户概要（`UserSummary`）。
         */
        get: operations["me_api_v1_auth_me_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/auth/platform-tenant": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Platform Tenant
         * @description 取平台租户编码（免登录；登录页「平台超管登录」预填）。
         *
         *     Args:
         *         request: 请求对象（取配置）。
         *
         *     Returns:
         *         ApiResponse: 统一响应（data 为平台租户编码）。
         */
        get: operations["platform_tenant_api_v1_auth_platform_tenant_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/auth/refresh": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Refresh
         * @description 静默刷新：校验 refresh 并轮换签发新双 token（同会话 id）。
         *
         *     Args:
         *         request: 请求对象（读 refresh cookie）。
         *         response: 响应对象（重设 refresh cookie）。
         *         issuer: 用户双 token 签发者。
         *         security: 会话安全原语。
         *         store: 会话标记存储。
         *         captcha: 验证码基座（未使用，保持服务构造一致）。
         *         limiter: 限流基座（未使用）。
         *         client: 服务间调用客户端（未使用）。
         *         tenant_ctx: 请求上下文租户。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为刷新结果（`RefreshResult`）。
         *
         *     Raises:
         *         AuthError: 缺少 refresh cookie / 租户上下文（20001/401）。
         */
        post: operations["refresh_api_v1_auth_refresh_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/auth/reset-password": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Reset Password
         * @description 提交重置：一次性消费令牌 → 改密（强制过策略）→ 该账号全部会话失效。
         *
         *     Args:
         *         request: 请求对象（取应用配置与引擎注册表）。
         *         req: 提交重置请求（令牌 / 新口令 / 租户）。
         *         captcha: 验证码基座（未使用，保持服务构造一致）。
         *         limiter: 限流基座（未使用）。
         *         client: 服务间调用客户端。
         *         state_store: 流程状态存储（一次性消费令牌）。
         *         notifier: 通知基座（未使用）。
         *         security: 会话安全原语。
         *         store: 会话标记存储。
         *         publisher: 实时推送器。
         *         tenant_ctx: 请求上下文租户。
         *         tenant_source: 租户源。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为重置结果（`PasswordResetResult`）。
         *
         *     Raises:
         *         NeedTenantError: 未提供租户且存在多个启用租户、无法唯一解析（20007/200；data 为空）。
         */
        post: operations["reset_password_api_v1_auth_reset_password_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/auth/sso/providers": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Providers
         * @description 可用 IdP 入口清单（仅 `enabled`；无启用 IdP 返回空列表）。
         *
         *     Args:
         *         request: 请求对象。
         *         tenant_ctx: 请求上下文租户。
         *         tenant_source: 租户源。
         *         state_store: 流程状态存储（保持服务构造一致）。
         *         limiter: 限流基座（保持服务构造一致）。
         *         lock: 分布式锁（保持服务构造一致）。
         *         outbox_store: 事务性发件箱（保持服务构造一致）。
         *         client: 服务间调用客户端（保持服务构造一致）。
         *         tenant: 租户编码（可选）。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为 `SsoProviderList`（无租户可解析 / 多启用租户时为空清单）。
         */
        get: operations["providers_api_v1_auth_sso_providers_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/auth/sso/{idp_key}/authorize": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Authorize
         * @description 生成流程状态并 `302` 到外部授权端点。
         *
         *     Args:
         *         request: 请求对象。
         *         idp_key: 租户内 IdP 标识（路由参数）。
         *         tenant_ctx: 请求上下文租户。
         *         tenant_source: 租户源。
         *         state_store: 流程状态存储。
         *         limiter: 限流基座。
         *         lock: 分布式锁（保持服务构造一致）。
         *         outbox_store: 事务性发件箱（保持服务构造一致）。
         *         client: 服务间调用客户端。
         *         tenant: 租户编码（可选）。
         *
         *     Returns:
         *         Response: `302` 跳转外部授权端点。
         *
         *     Raises:
         *         SsoProviderNotFoundError: IdP 不存在或已停用（20051/404）。
         *         SsoProviderUnavailableError: IdP 配置缺失 / 发现失败（20053/503）。
         *         RateLimitError: 限流命中（10005/429）。
         */
        get: operations["authorize_api_v1_auth_sso__idp_key__authorize_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/auth/sso/{idp_key}/authorize-url": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Authorize Url
         * @description 取外部授权 URL（JSON 形态；供前端渲染二维码 / 初始化平台内嵌登录组件）。
         *
         *     Args:
         *         request: 请求对象。
         *         idp_key: 租户内 IdP 标识（路由参数）。
         *         tenant_ctx: 请求上下文租户。
         *         tenant_source: 租户源。
         *         state_store: 流程状态存储。
         *         limiter: 限流基座。
         *         lock: 分布式锁（保持服务构造一致）。
         *         outbox_store: 事务性发件箱（保持服务构造一致）。
         *         client: 服务间调用客户端。
         *         tenant: 租户编码（可选）。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为 `SsoAuthorizeInfo`（授权 URL / 流程状态 / 有效期）。
         *
         *     Raises:
         *         SsoProviderNotFoundError: IdP 不存在或已停用（20051/404）。
         *         SsoProviderUnavailableError: IdP 配置缺失 / 发现失败（20053/503）。
         *         EnterpriseIdpError: 企微 / 钉钉专用失败（20057~20062）。
         *         RateLimitError: 限流命中（10005/429）。
         */
        get: operations["authorize_url_api_v1_auth_sso__idp_key__authorize_url_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/auth/sso/{idp_key}/callback": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Callback
         * @description 回调闭环：`state` 一次性消费 → 换码 / 票据校验 → 映射（未命中 JIT 建号）→ 签发会话 → `302` 前端。
         *
         *     Args:
         *         request: 请求对象。
         *         idp_key: 回调路径中的 IdP 标识。
         *         tenant_ctx: 请求上下文租户（有则与 `state` 记录交叉校验）。
         *         tenant_source: 租户源（按 `state` 记录租户定位库键）。
         *         state_store: 流程状态存储。
         *         limiter: 限流基座。
         *         lock: 分布式锁（JIT 临界区）。
         *         outbox_store: 事务性发件箱（JIT 事件）。
         *         client: 服务间调用客户端。
         *         issuer: 用户双 token 签发者。
         *         security: 会话安全原语。
         *         store: 会话标记存储。
         *         publisher: 实时推送器。
         *         state: IdP 回传流程状态。
         *         code: IdP 回传授权码（OIDC）。
         *         ticket: IdP 回传服务票据（CAS；与 `code` 归一）。
         *         error: IdP 回传错误。
         *
         *     Returns:
         *         Response: 成功 `302 {success_redirect}?tenant=…` + refresh cookie（未配置回退 200 JSON）；
         *         失败 `302 {failure_redirect}?error=&message=`（未配置抛 `BizError`）。
         */
        get: operations["callback_api_v1_auth_sso__idp_key__callback_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/captcha/challenges": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Create Challenge
         * @description 生成验证码挑战（图形 / 滑块）。
         *
         *     Args:
         *         captcha: 验证码基座。
         *         req: 出题请求。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为挑战（`CaptchaChallengeResponse`）。
         */
        post: operations["create_challenge_api_v1_captcha_challenges_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/captcha/scenes/{scene}/policy": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get Scene Policy
         * @description 取场景策略（是否强制 / 连续失败阈值 / 有效期 / 重发冷却）。
         *
         *     Args:
         *         captcha: 验证码基座。
         *         scene: 使用场景。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为场景策略（`CaptchaPolicyResponse`）。
         */
        get: operations["get_scene_policy_api_v1_captcha_scenes__scene__policy_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/captcha/sms": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Send Sms Code
         * @description 发送短信验证码（占位不真发；目标手机号脱敏后回显）。
         *
         *     Args:
         *         captcha: 验证码基座。
         *         req: 短信发送请求。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为挑战（`CaptchaChallengeResponse`，`target` 为脱敏手机号）。
         */
        post: operations["send_sms_code_api_v1_captcha_sms_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/captcha/verify": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Verify Captcha
         * @description 校验验证码凭证（失败以业务错误码 20101 表达）。
         *
         *     Args:
         *         captcha: 验证码基座。
         *         req: 凭证校验请求。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为校验结果（`CaptchaVerifyResponse`）。
         */
        post: operations["verify_captcha_api_v1_captcha_verify_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/identity/internal/clients/config": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Read Client Config
         * @description 读取客户端当前配置（只读，不含密钥明文与哈希）。
         *
         *     Args:
         *         request: 请求对象。
         *         req: 配置读取请求（`client_id`）。
         *         tenant_ctx: 请求上下文租户。
         *         hasher: 口令哈希实现（保持服务构造一致，本路径不使用）。
         *         audit: 审计捕获器（只读路径不写业务审计，保持服务构造一致）。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为结构化配置结果（未找到 `found=False`）。
         */
        post: operations["read_client_config_api_v1_identity_internal_clients_config_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/identity/internal/clients/verify": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Verify Client
         * @description 校验客户端凭证与状态并返回配置（只读，不含密钥明文与哈希）。
         *
         *     Args:
         *         request: 请求对象。
         *         req: 校验请求（`client_id` + `client_secret`）。
         *         tenant_ctx: 请求上下文租户。
         *         hasher: 口令哈希实现（密钥校验）。
         *         audit: 审计捕获器（只读路径不写业务审计，保持服务构造一致）。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为结构化校验结果。
         */
        post: operations["verify_client_api_v1_identity_internal_clients_verify_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/identity/internal/sessions/revoke-tenant": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Revoke Tenant Sessions
         * @description 按租户撤销其全部在线会话（租户停用即时失效）。
         *
         *     目标租户由 `tenant_code` 经租户源解析（服务 JWT 租户位为调用方 = 平台租户），会话库取目标租户库。
         *
         *     Args:
         *         request: 请求对象（取引擎注册表与会话工厂）。
         *         req: 撤销请求（目标租户编码）。
         *         security: 会话安全原语。
         *         store: 会话标记存储。
         *         publisher: 实时推送器。
         *         source: 租户源（按编码解析目标租户）。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为被撤销的在线会话数。
         */
        post: operations["revoke_tenant_sessions_api_v1_identity_internal_sessions_revoke_tenant_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/identity/internal/sessions/revoke-user": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Revoke User Sessions
         * @description 按用户撤销其全部在线会话（即时失效）。
         *
         *     Args:
         *         request: 请求对象（取引擎注册表与会话工厂）。
         *         req: 撤销请求（用户 ID + 原因）。
         *         security: 会话安全原语。
         *         store: 会话标记存储。
         *         publisher: 实时推送器。
         *         tenant_ctx: 请求上下文租户。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为被撤销的在线会话数。
         */
        post: operations["revoke_user_sessions_api_v1_identity_internal_sessions_revoke_user_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/idp/providers": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Providers
         * @description IdP 配置分页列表（可筛选 status / type / name）。
         *
         *     Args:
         *         request: 请求对象。
         *         tenant_ctx: 请求上下文租户。
         *         audit: 审计捕获占位。
         *         limiter: 限流基座。
         *         query: 分页请求。
         *         status: 状态过滤（可选）。
         *         type: 协议类型过滤（可选）。
         *         name: 名称模糊过滤（可选）。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为分页 IdP 项。
         */
        get: operations["list_providers_api_v1_idp_providers_get"];
        put?: never;
        /**
         * Create Provider
         * @description 新建 IdP 配置。
         *
         *     Args:
         *         request: 请求对象。
         *         req: 新建请求。
         *         tenant_ctx: 请求上下文租户。
         *         auth: 登录态身份（操作者）。
         *         audit: 审计捕获占位。
         *         limiter: 限流基座（保持服务构造一致）。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为新建项（config 脱敏）。
         */
        post: operations["create_provider_api_v1_idp_providers_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/idp/providers/test": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Test Draft Provider
         * @description 草稿连通性测试（不落库）。
         *
         *     Args:
         *         request: 请求对象。
         *         req: 草稿测试请求。
         *         tenant_ctx: 请求上下文租户。
         *         auth: 登录态身份（操作者）。
         *         audit: 审计捕获占位（保持服务构造一致）。
         *         limiter: 限流基座。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为测试结果（可达）。
         *
         *     Raises:
         *         IdpConfigInvalidError: 配置非法（20064/400）。
         *         IdpTestFailedError: 不可达 / 不可探测（20066/502）。
         *         RateLimitError: 限流命中（10005/429）。
         */
        post: operations["test_draft_provider_api_v1_idp_providers_test_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/idp/providers/{provider_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get Provider
         * @description IdP 配置详情。
         *
         *     Args:
         *         request: 请求对象。
         *         provider_id: 主键。
         *         tenant_ctx: 请求上下文租户。
         *         audit: 审计捕获占位。
         *         limiter: 限流基座。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为详情项（config 脱敏）。
         */
        get: operations["get_provider_api_v1_idp_providers__provider_id__get"];
        /**
         * Update Provider
         * @description 修改 IdP 配置（`type` / `idp_key` 不可改）。
         *
         *     Args:
         *         request: 请求对象。
         *         req: 修改请求。
         *         provider_id: 主键。
         *         tenant_ctx: 请求上下文租户。
         *         auth: 登录态身份（操作者）。
         *         audit: 审计捕获占位。
         *         limiter: 限流基座。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为更新后项（config 脱敏）。
         */
        put: operations["update_provider_api_v1_idp_providers__provider_id__put"];
        post?: never;
        /**
         * Delete Provider
         * @description 软删除 IdP 配置。
         *
         *     Args:
         *         request: 请求对象。
         *         provider_id: 主键。
         *         tenant_ctx: 请求上下文租户。
         *         auth: 登录态身份（操作者）。
         *         audit: 审计捕获占位。
         *         limiter: 限流基座。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为空对象。
         */
        delete: operations["delete_provider_api_v1_idp_providers__provider_id__delete"];
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/idp/providers/{provider_id}/status": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Set Provider Status
         * @description 启停 IdP 配置。
         *
         *     Args:
         *         request: 请求对象。
         *         req: 启停请求。
         *         provider_id: 主键。
         *         tenant_ctx: 请求上下文租户。
         *         auth: 登录态身份（操作者）。
         *         audit: 审计捕获占位。
         *         limiter: 限流基座。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为更新后项。
         */
        post: operations["set_provider_status_api_v1_idp_providers__provider_id__status_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/idp/providers/{provider_id}/test": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Test Saved Provider
         * @description 已保存行连通性测试。
         *
         *     Args:
         *         request: 请求对象。
         *         provider_id: 主键。
         *         tenant_ctx: 请求上下文租户。
         *         auth: 登录态身份（操作者）。
         *         audit: 审计捕获占位。
         *         limiter: 限流基座。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为测试结果（可达）。
         *
         *     Raises:
         *         IdpNotFoundError: 不存在（20063/404）。
         *         IdpConfigInvalidError: 存量配置非法（20064/400）。
         *         IdpTestFailedError: 不可达 / 不可探测（20066/502）。
         *         RateLimitError: 限流命中（10005/429）。
         */
        get: operations["test_saved_provider_api_v1_idp_providers__provider_id__test_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/oidc/.well-known/openid-configuration": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Openid Configuration
         * @description OIDC Discovery 文档（标准 JSON，无统一响应包体）。
         *
         *     Args:
         *         request: 请求对象。
         *         provider: OIDC Provider。
         *         state_store: 流程状态存储（保持服务构造一致）。
         *         client: 服务间调用客户端（保持服务构造一致）。
         *         hasher: 口令哈希（保持服务构造一致）。
         *         tenant_ctx: 请求上下文租户。
         *         tenant_source: 租户源。
         *         tenant: 租户编码（可选）。
         *
         *     Returns:
         *         JSONResponse: Discovery 文档。
         */
        get: operations["openid_configuration_api_v1_oidc__well_known_openid_configuration_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/oidc/authorize": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Authorize
         * @description 授权端点：校验客户端并签发一次性授权码，`302` 回跳 `redirect_uri`。
         *
         *     Args:
         *         request: 请求对象。
         *         provider: OIDC Provider。
         *         state_store: 流程状态存储（授权码一次性）。
         *         client: 服务间调用客户端（保持服务构造一致）。
         *         hasher: 口令哈希（保持服务构造一致）。
         *         auth: 可选登录态。
         *         tenant_ctx: 请求上下文租户。
         *         tenant_source: 租户源。
         *         response_type: 响应类型（须为 `code`）。
         *         client_id: 客户端标识。
         *         redirect_uri: 回跳地址。
         *         scope: 申请 scope。
         *         state: 透传状态。
         *         nonce: 透传 nonce。
         *         code_challenge: PKCE 挑战。
         *         code_challenge_method: PKCE 方法。
         *         tenant: 租户编码（可选）。
         *
         *     Returns:
         *         Response: `302` 回跳地址。
         *
         *     Raises:
         *         OidcAccessDeniedError: 未登录且未配登录页（80106/401）。
         *         OidcInvalidRequestError: 客户端未知 / `redirect_uri` 不可信（80101/400）。
         */
        get: operations["authorize_api_v1_oidc_authorize_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/oidc/jwks": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Jwks
         * @description IdP 公开 JWKS（标准 JSON，无统一响应包体）。
         *
         *     Args:
         *         request: 请求对象。
         *         provider: OIDC Provider。
         *         state_store: 流程状态存储（保持服务构造一致）。
         *         client: 服务间调用客户端（保持服务构造一致）。
         *         hasher: 口令哈希（保持服务构造一致）。
         *         tenant_ctx: 请求上下文租户。
         *         tenant_source: 租户源。
         *         tenant: 租户编码（可选）。
         *
         *     Returns:
         *         JSONResponse: JWKS 文档。
         */
        get: operations["jwks_api_v1_oidc_jwks_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/oidc/token": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Token
         * @description 令牌端点：客户端认证 + 授权码换 ID Token / access token（标准 OAuth2 JSON）。
         *
         *     Args:
         *         request: 请求对象。
         *         provider: OIDC Provider。
         *         state_store: 流程状态存储（授权码一次性消费）。
         *         client: 服务间调用客户端（platform 用户概要）。
         *         hasher: 口令哈希（客户端密钥比对）。
         *         tenant_ctx: 请求上下文租户。
         *         tenant_source: 租户源。
         *         tenant: 租户编码（可选）。
         *
         *     Returns:
         *         Response: 标准令牌 JSON 或标准错误 JSON。
         */
        post: operations["token_api_v1_oidc_token_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/oidc/userinfo": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Userinfo
         * @description 用户信息端点：Bearer access token → 标准 userinfo JSON。
         *
         *     Args:
         *         request: 请求对象。
         *         provider: OIDC Provider。
         *         state_store: 流程状态存储（保持服务构造一致）。
         *         client: 服务间调用客户端（platform 用户概要）。
         *         hasher: 口令哈希（保持服务构造一致）。
         *         tenant_ctx: 请求上下文租户。
         *         tenant_source: 租户源。
         *         tenant: 租户编码（可选）。
         *
         *     Returns:
         *         Response: 标准 userinfo JSON 或 401。
         */
        get: operations["userinfo_api_v1_oidc_userinfo_get"];
        put?: never;
        /**
         * Userinfo
         * @description 用户信息端点：Bearer access token → 标准 userinfo JSON。
         *
         *     Args:
         *         request: 请求对象。
         *         provider: OIDC Provider。
         *         state_store: 流程状态存储（保持服务构造一致）。
         *         client: 服务间调用客户端（platform 用户概要）。
         *         hasher: 口令哈希（保持服务构造一致）。
         *         tenant_ctx: 请求上下文租户。
         *         tenant_source: 租户源。
         *         tenant: 租户编码（可选）。
         *
         *     Returns:
         *         Response: 标准 userinfo JSON 或 401。
         */
        post: operations["userinfo_api_v1_oidc_userinfo_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/open/clients": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Clients
         * @description 客户端分页列表（可选 status / name 筛选）。
         *
         *     Args:
         *         request: 请求对象。
         *         tenant_ctx: 请求上下文租户。
         *         hasher: 口令哈希实现。
         *         audit: 审计捕获占位。
         *         query: 分页请求。
         *         status: 状态过滤（可选）。
         *         name: 名称模糊过滤（可选）。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为分页客户端。
         */
        get: operations["list_clients_api_v1_open_clients_get"];
        put?: never;
        /**
         * Create Client
         * @description 注册客户端（返回 `client_id` 与明文 secret 一次）。
         *
         *     Args:
         *         request: 请求对象。
         *         req: 注册请求。
         *         tenant_ctx: 请求上下文租户。
         *         hasher: 口令哈希实现。
         *         audit: 审计捕获占位。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为凭据（`ClientCreated`）。
         */
        post: operations["create_client_api_v1_open_clients_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/open/clients/{client_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get Client
         * @description 客户端详情。
         *
         *     Args:
         *         request: 请求对象。
         *         client_id: 客户端主键。
         *         tenant_ctx: 请求上下文租户。
         *         hasher: 口令哈希实现。
         *         audit: 审计捕获占位。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为客户端项。
         */
        get: operations["get_client_api_v1_open_clients__client_id__get"];
        /**
         * Update Client
         * @description 全量更新客户端配置（不含状态 / 客户端类型 / 密钥）。
         *
         *     Args:
         *         request: 请求对象。
         *         req: 更新请求（五项必填）。
         *         client_id: 客户端主键。
         *         tenant_ctx: 请求上下文租户。
         *         hasher: 口令哈希实现。
         *         audit: 审计捕获器。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为更新后的客户端项。
         */
        put: operations["update_client_api_v1_open_clients__client_id__put"];
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/open/clients/{client_id}/reset-secret": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Reset Client Secret
         * @description 重置客户端密钥（新明文仅本次返回；旧密钥与既有令牌即时失效）。
         *
         *     Args:
         *         request: 请求对象。
         *         client_id: 客户端主键。
         *         tenant_ctx: 请求上下文租户。
         *         hasher: 口令哈希实现。
         *         audit: 审计捕获器。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为新凭据（`ClientSecretReset`）。
         */
        post: operations["reset_client_secret_api_v1_open_clients__client_id__reset_secret_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/open/clients/{client_id}/revoke-token": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Revoke Client Token
         * @description 独立撤销该客户端全部访问令牌（递增客户端令牌版本，即时失效）。
         *
         *     Args:
         *         request: 请求对象。
         *         client_id: 客户端主键。
         *         tenant_ctx: 请求上下文租户。
         *         hasher: 口令哈希实现。
         *         audit: 审计捕获器。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为撤销结果（`ClientTokenRevoked`）。
         */
        post: operations["revoke_client_token_api_v1_open_clients__client_id__revoke_token_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/open/clients/{client_id}/status": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Set Client Status
         * @description 启停客户端（停用即时失效既有访问令牌）。
         *
         *     Args:
         *         request: 请求对象。
         *         req: 启停请求。
         *         client_id: 客户端主键。
         *         tenant_ctx: 请求上下文租户。
         *         hasher: 口令哈希实现。
         *         audit: 审计捕获器。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为更新后的客户端项。
         */
        post: operations["set_client_status_api_v1_open_clients__client_id__status_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/plugins": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Plugins
         * @description 插件清单（按能力分组，只读）。
         *
         *     Args:
         *         request: 请求对象。
         *         context: 入站身份（服务身份或登录态）。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为能力分组数组（`plugin_key` 升序）。
         *
         *     Raises:
         *         PermissionError: 登录态缺少 `platform:manage`（30001 / 403）。
         */
        get: operations["list_plugins_api_v1_plugins_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/plugins/{plugin_key}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get Plugin
         * @description 单能力插件明细（只读）。
         *
         *     Args:
         *         request: 请求对象。
         *         context: 入站身份（服务身份或登录态）。
         *         plugin_key: 能力域键。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为单能力分组。
         *
         *     Raises:
         *         PermissionError: 登录态缺少 `platform:manage`（30001 / 403）。
         *         NotFoundError: 未登记能力（10002 / 404，全局处理器统一转响应）。
         */
        get: operations["get_plugin_api_v1_plugins__plugin_key__get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/sessions": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Sessions
         * @description 在线会话列表（仅未撤销未过期；筛选 + 分页）。
         *
         *     Args:
         *         request: 请求对象（取引擎注册表与会话工厂）。
         *         query: 分页与排序参数。
         *         security: 会话安全原语。
         *         store: 会话标记存储。
         *         publisher: 实时推送器。
         *         tenant_ctx: 请求上下文租户。
         *         user_id: 用户 ID（精确）。
         *         device: 设备标识（模糊）。
         *         ip: 登录 IP（模糊）。
         *         login_from: 登录时间下界（UTC）。
         *         login_to: 登录时间上界（UTC）。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为分页会话列表。
         */
        get: operations["list_sessions_api_v1_sessions_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/sessions/{session_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get Session
         * @description 会话详情（含已撤销会话，供 revoked 状态查询）。
         *
         *     Args:
         *         request: 请求对象。
         *         session_id: 会话 id。
         *         security: 会话安全原语。
         *         store: 会话标记存储。
         *         publisher: 实时推送器。
         *         tenant_ctx: 请求上下文租户。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为会话行。
         */
        get: operations["get_session_api_v1_sessions__session_id__get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/sessions/{session_id}/kick": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Kick Session
         * @description 强制踢出会话（即时生效：删标记 + 吊销 refresh + `revoked_at` 落库 + 广播占位）。
         *
         *     Args:
         *         request: 请求对象。
         *         session_id: 会话 id。
         *         security: 会话安全原语。
         *         store: 会话标记存储。
         *         publisher: 实时推送器。
         *         tenant_ctx: 请求上下文租户。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为踢出结果（会话 id / 撤销时间 / 原因）。
         */
        post: operations["kick_session_api_v1_sessions__session_id__kick_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/txn/branches": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Recover Branches
         * @description 列举悬挂分支（对账）。
         *
         *     Args:
         *         participant: 应用装配的参与方。
         *         db_key: 目标库键。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为悬挂分支清单。
         */
        get: operations["recover_branches_api_v1_txn_branches_get"];
        put?: never;
        /**
         * Execute Branch
         * @description 执行分支（单请求内 `XA_START → 业务写 → XA_END → XA_PREPARE`）。
         *
         *     Args:
         *         req: 分支执行请求。
         *         participant: 应用装配的参与方。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为分支状态。
         */
        post: operations["execute_branch_api_v1_txn_branches_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/txn/branches/{xid}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Branch State
         * @description 查询分支状态（TM 决定点前核验）。
         *
         *     Args:
         *         xid: 分支事务标识。
         *         participant: 应用装配的参与方。
         *         db_key: 目标库键。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为分支状态。
         */
        get: operations["branch_state_api_v1_txn_branches__xid__get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/txn/branches/{xid}/commit": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Commit Branch
         * @description 提交分支（TM 驱动）。
         *
         *     Args:
         *         xid: 分支事务标识。
         *         participant: 应用装配的参与方。
         *         db_key: 目标库键。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为分支状态。
         */
        post: operations["commit_branch_api_v1_txn_branches__xid__commit_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/txn/branches/{xid}/rollback": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Rollback Branch
         * @description 回滚分支（TM 驱动）。
         *
         *     Args:
         *         xid: 分支事务标识。
         *         participant: 应用装配的参与方。
         *         db_key: 目标库键。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为分支状态。
         */
        post: operations["rollback_branch_api_v1_txn_branches__xid__rollback_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/users/{user_id}/identities": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Identities
         * @description 按本地用户反查 SSO 身份绑定（平台库只读；无绑定返回空列表）。
         *
         *     Args:
         *         request: 请求对象（取引擎注册表与会话工厂）。
         *         user_id: 本地用户 ID（路由参数）。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为绑定清单（`SsoIdentityList`）。
         */
        get: operations["list_identities_api_v1_users__user_id__identities_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/healthz": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Healthz
         * @description 存活检查端点。
         *
         *     显式声明 `x-error-codes: []`：探针不触达业务判定，没有产品码可声明（区别于漏声明）。
         *
         *     Args:
         *         request: 当前请求（取服务身份）。
         *
         *     Returns:
         *         dict: 服务状态与身份，固定返回 {"status": "ok", "service": 名, "version": 版}。
         */
        get: operations["healthz_healthz_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/readyz": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Readyz
         * @description 就绪检查端点（启动完成态 + 停机摘流 + 注册表聚合）。
         *
         *     显式声明 `x-error-codes: []`：探针不触达业务判定，没有产品码可声明（区别于漏声明）。
         *
         *     Args:
         *         request: 当前请求（取应用启动完成态 / 停机摘流标记 / 服务身份）。
         *         registry: 健康检查项注册表（依赖注入）。
         *
         *     Returns:
         *         JSONResponse: 全部就绪 200；未就绪、启动未完成或停机中 503。
         */
        get: operations["readyz_readyz_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
}
export type webhooks = Record<string, never>;
export interface components {
    schemas: {
        /**
         * ApiResponse
         * @description 统一响应体：`code=0` 成功，非 0 业务错误码。
         *
         *     - `data` 为业务数据（泛型）；失败时为 `null`；分页载荷复用分页契约基类。
         *     - 雪花 ID 在 JSON 中以字符串输出（`BaseSchema` 统一序列化口径）。
         */
        ApiResponse: {
            /**
             * Code
             * @default 0
             */
            code: number;
            /** Data */
            data?: unknown | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[BasePageResponse[ClientItem]] */
        ApiResponse_BasePageResponse_ClientItem__: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["BasePageResponse_ClientItem_"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[BasePageResponse[IdpProviderItem]] */
        ApiResponse_BasePageResponse_IdpProviderItem__: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["BasePageResponse_IdpProviderItem_"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[BasePageResponse[SessionItem]] */
        ApiResponse_BasePageResponse_SessionItem__: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["BasePageResponse_SessionItem_"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[BranchRecoverView] */
        ApiResponse_BranchRecoverView_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["BranchRecoverView"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[BranchStateView] */
        ApiResponse_BranchStateView_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["BranchStateView"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[ChangePasswordResult] */
        ApiResponse_ChangePasswordResult_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["ChangePasswordResult"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[ClientConfigResult] */
        ApiResponse_ClientConfigResult_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["ClientConfigResult"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[ClientCreated] */
        ApiResponse_ClientCreated_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["ClientCreated"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[ClientItem] */
        ApiResponse_ClientItem_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["ClientItem"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[ClientSecretReset] */
        ApiResponse_ClientSecretReset_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["ClientSecretReset"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[ClientTokenRevoked] */
        ApiResponse_ClientTokenRevoked_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["ClientTokenRevoked"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[ClientVerifyResult] */
        ApiResponse_ClientVerifyResult_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["ClientVerifyResult"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[IdpProviderItem] */
        ApiResponse_IdpProviderItem_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["IdpProviderItem"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[IdpProviderTestResult] */
        ApiResponse_IdpProviderTestResult_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["IdpProviderTestResult"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[KickResult] */
        ApiResponse_KickResult_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["KickResult"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[LoginResult] */
        ApiResponse_LoginResult_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["LoginResult"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[NoneType] */
        ApiResponse_NoneType_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            /** Data */
            data?: null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[PasswordForgotResult] */
        ApiResponse_PasswordForgotResult_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["PasswordForgotResult"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[PasswordResetResult] */
        ApiResponse_PasswordResetResult_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["PasswordResetResult"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[PlatformTenantResult] */
        ApiResponse_PlatformTenantResult_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["PlatformTenantResult"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[RefreshResult] */
        ApiResponse_RefreshResult_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["RefreshResult"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[RevokeTenantSessionsResult] */
        ApiResponse_RevokeTenantSessionsResult_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["RevokeTenantSessionsResult"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[RevokeUserSessionsResult] */
        ApiResponse_RevokeUserSessionsResult_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["RevokeUserSessionsResult"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[SessionItem] */
        ApiResponse_SessionItem_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["SessionItem"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[SsoAuthorizeInfo] */
        ApiResponse_SsoAuthorizeInfo_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["SsoAuthorizeInfo"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[SsoIdentityList] */
        ApiResponse_SsoIdentityList_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["SsoIdentityList"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[SsoProviderList] */
        ApiResponse_SsoProviderList_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["SsoProviderList"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[UserSummary] */
        ApiResponse_UserSummary_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["UserSummary"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[dict[str, object]] */
        ApiResponse_dict_str__object__: {
            /**
             * Code
             * @default 0
             */
            code: number;
            /** Data */
            data?: {
                [key: string]: unknown;
            } | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** BasePageResponse[ClientItem] */
        BasePageResponse_ClientItem_: {
            /** List */
            list: components["schemas"]["ClientItem"][];
            /** Page */
            page: number;
            /** Size */
            size: number;
            /** Total */
            total: number;
        };
        /** BasePageResponse[IdpProviderItem] */
        BasePageResponse_IdpProviderItem_: {
            /** List */
            list: components["schemas"]["IdpProviderItem"][];
            /** Page */
            page: number;
            /** Size */
            size: number;
            /** Total */
            total: number;
        };
        /** BasePageResponse[SessionItem] */
        BasePageResponse_SessionItem_: {
            /** List */
            list: components["schemas"]["SessionItem"][];
            /** Page */
            page: number;
            /** Size */
            size: number;
            /** Total */
            total: number;
        };
        /**
         * BranchExecuteRequest
         * @description 分支执行请求（由发起方给出；`ops` 按序在**同一分支**内执行）。
         *
         *     一个分支＝一条 XA 事务＝一条数据库连接，故分支内的全部操作必须一次请求提交；
         *     调用方可把同库的多个写入合并进同一分支（如「用户-岗位 + 用户-部门」）。
         */
        BranchExecuteRequest: {
            /** Db Key */
            db_key: string;
            /**
             * Ops
             * @description 分支操作清单（按序执行；非空）
             */
            ops?: components["schemas"]["BranchOpRequest"][];
            /** Xid */
            xid: string;
        };
        /**
         * BranchOpRequest
         * @description 分支内的单个业务操作（`op` 映射参与方**已有服务层方法**）。
         */
        BranchOpRequest: {
            /**
             * Args
             * @description 业务载荷（交给参与方已有服务层）
             */
            args?: {
                [key: string]: unknown;
            };
            /** Op */
            op: string;
        };
        /**
         * BranchRecoverView
         * @description 悬挂分支列举视图。
         */
        BranchRecoverView: {
            /** Db Key */
            db_key: string;
            /**
             * Xids
             * @description 悬挂分支 `xid` 文本形态清单
             */
            xids?: string[];
        };
        /**
         * BranchStateView
         * @description 分支状态视图。
         */
        BranchStateView: {
            /** State */
            state: string;
            /** Xid */
            xid: string;
        };
        /**
         * CaptchaChallengeRequest
         * @description 验证码出题请求。
         */
        CaptchaChallengeRequest: {
            /**
             * @description 挑战类型（image / slider）
             * @default image
             */
            kind: components["schemas"]["CaptchaKind"];
            /**
             * Scene
             * @description 使用场景（取值见 CAPTCHA_SCENES）
             * @default login
             */
            scene: string;
        };
        /**
         * CaptchaInput
         * @description 登录验证码凭证（图形 / 滑块 / 短信；与验证码基座 `CaptchaCredential` 字段对应）。
         */
        CaptchaInput: {
            /**
             * Captcha Id
             * @description 挑战编号
             * @default
             */
            captcha_id: string;
            /**
             * Code
             * @description 校验码（图形 / 短信）
             * @default
             */
            code: string;
            /**
             * Kind
             * @description 验证码形态（image / slider / sms）
             * @default image
             */
            kind: string;
            /**
             * Trace
             * @description 滑块轨迹点（x / y / 相对起点毫秒）
             */
            trace?: [
                number,
                number,
                number
            ][];
        };
        /**
         * CaptchaKind
         * @description 挑战类型（与前端验证码字段形态取值同源）。
         * @enum {string}
         */
        CaptchaKind: "image" | "slider" | "sms";
        /**
         * CaptchaSmsRequest
         * @description 短信验证码发送请求。
         */
        CaptchaSmsRequest: {
            /**
             * Phone
             * @description 目标手机号（格式校验随真实实现）
             */
            phone: string;
            /**
             * Scene
             * @description 使用场景（取值见 CAPTCHA_SCENES）
             * @default login
             */
            scene: string;
        };
        /**
         * CaptchaVerifyRequest
         * @description 验证码凭证校验请求。
         */
        CaptchaVerifyRequest: {
            /**
             * Captcha Id
             * @description 挑战编号
             */
            captcha_id: string;
            /**
             * Code
             * @description 用户输入的校验码（图形 / 短信）
             * @default
             */
            code: string;
            /**
             * @description 挑战类型（决定取校验码还是轨迹）
             * @default image
             */
            kind: components["schemas"]["CaptchaKind"];
            /**
             * Scene
             * @description 使用场景（取值见 CAPTCHA_SCENES）
             * @default login
             */
            scene: string;
            /**
             * Trace
             * @description 滑块轨迹点序列（每点为 x / y / 相对起点毫秒）
             */
            trace?: [
                number,
                number,
                number
            ][];
        };
        /**
         * ChangePasswordRequest
         * @description 自助改密请求（首登强制改密 / 常规改密）。
         */
        ChangePasswordRequest: {
            /**
             * New Password
             * @description 新口令（按密码策略校验）
             */
            new_password: string;
            /**
             * Old Password
             * @description 旧口令
             */
            old_password: string;
        };
        /**
         * ChangePasswordResult
         * @description 自助改密结果。
         */
        ChangePasswordResult: {
            /**
             * Changed
             * @description 是否改密成功
             */
            changed: boolean;
            /**
             * Revoked Sessions
             * @description 被失效的其它会话数
             */
            revoked_sessions: number;
        };
        /**
         * ClientConfigRequest
         * @description 身份只读能力：客户端配置读取请求（按 `client_id`，不含密钥）。
         */
        ClientConfigRequest: {
            /**
             * Client Id
             * @description 客户端标识（业务标识 bms_...）
             */
            client_id: string;
        };
        /**
         * ClientConfigResult
         * @description 身份只读能力：客户端配置读取结果（不含密钥明文与哈希）。
         */
        ClientConfigResult: {
            /**
             * Client Id
             * @description 回显请求客户端标识
             */
            client_id: string;
            /**
             * Found
             * @description 租户内是否存在该客户端（软删不可见）
             */
            found: boolean;
            /**
             * Grant Types
             * @description 授权类型（未找到为空列表）
             */
            grant_types?: string[];
            /**
             * Ip Whitelist
             * @description IP / CIDR 白名单（未找到为空列表）
             */
            ip_whitelist?: string[];
            /**
             * Scopes
             * @description 已授予 scope 集合（未找到为空列表）
             */
            scopes?: string[];
            /**
             * Status
             * @description 状态（enabled / disabled；未找到为空串）
             * @default
             */
            status: string;
            /**
             * Tenant Id
             * @description 生效租户主键（雪花 id 十进制字符串）
             */
            tenant_id: string;
            /**
             * Version
             * @description 客户端配置版本（sys_client.version；未找到为 0）
             * @default 0
             */
            version: number;
        };
        /**
         * ClientCreateRequest
         * @description 客户端注册请求。
         */
        ClientCreateRequest: {
            /**
             * Grant Types
             * @description 授权类型（client_credentials/authorization_code）
             */
            grant_types?: string[];
            /**
             * Ip Whitelist
             * @description 来源 IP / CIDR 白名单（开放接口阶段十用）
             */
            ip_whitelist?: string[];
            /**
             * Name
             * @description 应用名称
             */
            name: string;
            /**
             * Public
             * @description 是否公共客户端（不生成 secret；授权码流程强制 PKCE）
             * @default false
             */
            public: boolean;
            /**
             * Redirect Uris
             * @description 回调地址白名单（精确匹配）
             */
            redirect_uris?: string[];
            /**
             * Scopes
             * @description 允许申请的 scope 集合
             */
            scopes?: string[];
        };
        /**
         * ClientCreated
         * @description 客户端创建 / 重置凭据响应（`client_secret` 仅本次明文返回）。
         */
        ClientCreated: {
            /**
             * Client Id
             * @description 客户端标识
             */
            client_id: string;
            /**
             * Client Secret
             * @description 客户端密钥明文（仅本次返回；请妥善保存）
             */
            client_secret: string;
            /**
             * Grant Types
             * @description 授权类型
             */
            grant_types?: string[];
            /**
             * Ip Whitelist
             * @description IP / CIDR 白名单
             */
            ip_whitelist?: string[];
            /**
             * Name
             * @description 应用名称
             */
            name: string;
            /**
             * Redirect Uris
             * @description 回调地址白名单
             */
            redirect_uris?: string[];
            /**
             * Scopes
             * @description scope 集合
             */
            scopes?: string[];
            /**
             * Status
             * @description 状态
             */
            status: string;
        };
        /**
         * ClientItem
         * @description 客户端列表 / 详情项（永不包含 secret 与哈希）。
         */
        ClientItem: {
            /**
             * Client Id
             * @description 客户端标识
             */
            client_id: string;
            /**
             * Grant Types
             * @description 授权类型
             */
            grant_types?: string[];
            /**
             * Id
             * @description 主键
             */
            id: string;
            /**
             * Ip Whitelist
             * @description IP / CIDR 白名单
             */
            ip_whitelist?: string[];
            /**
             * Name
             * @description 应用名称
             */
            name: string;
            /**
             * Redirect Uris
             * @description 回调地址白名单
             */
            redirect_uris?: string[];
            /**
             * Scopes
             * @description scope 集合
             */
            scopes?: string[];
            /**
             * Status
             * @description 状态（enabled/disabled）
             */
            status: string;
        };
        /**
         * ClientSecretReset
         * @description 客户端密钥重置响应（新明文仅本次返回）。
         */
        ClientSecretReset: {
            /**
             * Client Id
             * @description 客户端标识
             */
            client_id: string;
            /**
             * Client Secret
             * @description 新密钥明文（仅本次返回；旧密钥即时失效）
             */
            client_secret: string;
        };
        /**
         * ClientStatusRequest
         * @description 客户端启停请求。
         */
        ClientStatusRequest: {
            /**
             * Status
             * @description 目标状态（enabled/disabled）
             */
            status: string;
        };
        /**
         * ClientTokenRevoked
         * @description 客户端全部访问令牌撤销响应（不含密钥明文与哈希）。
         */
        ClientTokenRevoked: {
            /**
             * Client Id
             * @description 客户端标识
             */
            client_id: string;
            /**
             * Revoked At
             * Format: date-time
             * @description 撤销时间（UTC）
             */
            revoked_at: string;
            /**
             * Token Version
             * @description 递增后的客户端令牌版本（既有令牌版本小于该值即失效）
             */
            token_version: number;
        };
        /**
         * ClientUpdateRequest
         * @description 客户端全量更新请求（PUT 替换五项配置字段）。
         */
        ClientUpdateRequest: {
            /**
             * Grant Types
             * @description 授权类型（client_credentials/authorization_code）
             */
            grant_types: string[];
            /**
             * Ip Whitelist
             * @description 来源 IP / CIDR 白名单（空数组表示不限制）
             */
            ip_whitelist: string[];
            /**
             * Name
             * @description 应用名称
             */
            name: string;
            /**
             * Redirect Uris
             * @description 回调地址白名单（精确匹配）
             */
            redirect_uris: string[];
            /**
             * Scopes
             * @description 允许申请的 scope 集合
             */
            scopes: string[];
        };
        /**
         * ClientVerifyRequest
         * @description 身份只读能力：客户端凭证校验与配置读取请求。
         */
        ClientVerifyRequest: {
            /**
             * Client Id
             * @description 客户端标识（业务标识 bms_...）
             */
            client_id: string;
            /**
             * Client Secret
             * @description 客户端密钥（仅经请求体传递；公共客户端 / 无密钥时为空串）
             * @default
             */
            client_secret: string;
        };
        /**
         * ClientVerifyResult
         * @description 身份只读能力：客户端凭证校验与配置读取结果（不含密钥明文与哈希）。
         */
        ClientVerifyResult: {
            /**
             * Client Id
             * @description 回显请求客户端标识
             */
            client_id: string;
            /**
             * Found
             * @description 租户内是否存在该客户端（软删不可见）
             */
            found: boolean;
            /**
             * Grant Types
             * @description 授权类型（未找到为空列表）
             */
            grant_types?: string[];
            /**
             * Ip Whitelist
             * @description IP / CIDR 白名单（未找到为空列表）
             */
            ip_whitelist?: string[];
            /**
             * Reason
             * @description 校验结论（ok / not_found / invalid_credentials / disabled / public_client）
             */
            reason: string;
            /**
             * Scopes
             * @description 已授予 scope 集合（未找到为空列表）
             */
            scopes?: string[];
            /**
             * Status
             * @description 状态（enabled / disabled；未找到为空串）
             * @default
             */
            status: string;
            /**
             * Tenant Id
             * @description 生效租户主键（雪花 id 十进制字符串）
             */
            tenant_id: string;
            /**
             * Verified
             * @description 凭证与状态是否通过校验（仅 reason=ok 时为 true）
             */
            verified: boolean;
            /**
             * Version
             * @description 客户端配置版本（sys_client.version；未找到为 0）
             * @default 0
             */
            version: number;
        };
        /** HTTPValidationError */
        HTTPValidationError: {
            /** Detail */
            detail?: components["schemas"]["ValidationError"][];
        };
        /**
         * IdpProviderCreateRequest
         * @description 新建 IdP 配置请求。
         */
        IdpProviderCreateRequest: {
            /**
             * Config
             * @description 协议配置对象
             */
            config?: {
                [key: string]: unknown;
            };
            /**
             * Icon
             * @description 图标（可空）
             * @default
             */
            icon: string;
            /**
             * Idp Key
             * @description 租户内标识 slug
             */
            idp_key: string;
            /**
             * Name
             * @description 显示名
             */
            name: string;
            /**
             * Sort
             * @description 登录页排序
             * @default 0
             */
            sort: number;
            /**
             * Status
             * @description 状态（enabled/disabled，缺省 enabled）
             * @default enabled
             */
            status: string;
            /**
             * Type
             * @description 协议类型（oidc / cas / wecom / dingtalk）
             */
            type: string;
        };
        /**
         * IdpProviderItem
         * @description IdP 配置列表 / 详情项（`config` 已脱敏，密钥引用不返明文）。
         */
        IdpProviderItem: {
            /**
             * Config
             * @description 脱敏后的协议配置对象
             */
            config?: {
                [key: string]: unknown;
            };
            /**
             * Icon
             * @description 图标（可空）
             * @default
             */
            icon: string;
            /**
             * Id
             * @description 主键
             */
            id: string;
            /**
             * Idp Key
             * @description 租户内标识 slug
             */
            idp_key: string;
            /**
             * Name
             * @description 显示名
             */
            name: string;
            /**
             * Secret Configured
             * @description 是否已配置密钥引用
             * @default false
             */
            secret_configured: boolean;
            /**
             * Sort
             * @description 登录页排序
             * @default 0
             */
            sort: number;
            /**
             * Status
             * @description 状态（enabled/disabled）
             */
            status: string;
            /**
             * Type
             * @description 协议类型（oidc / cas / wecom / dingtalk）
             */
            type: string;
        };
        /**
         * IdpProviderStatusRequest
         * @description 启停请求。
         */
        IdpProviderStatusRequest: {
            /**
             * Status
             * @description 目标状态（enabled/disabled）
             */
            status: string;
        };
        /**
         * IdpProviderTestRequest
         * @description 草稿连通性测试请求（不落库）。
         */
        IdpProviderTestRequest: {
            /**
             * Config
             * @description 协议配置对象
             */
            config?: {
                [key: string]: unknown;
            };
            /**
             * Idp Key
             * @description 租户内标识（派生回调地址用；可占位）
             * @default draft
             */
            idp_key: string;
            /**
             * Type
             * @description 协议类型
             */
            type: string;
        };
        /**
         * IdpProviderTestResult
         * @description 连通性测试结果（摘要诊断，不含敏感信息）。
         */
        IdpProviderTestResult: {
            /**
             * Detail
             * @description 摘要诊断（不含原始报文 / 密钥）
             * @default
             */
            detail: string;
            /**
             * Protocol
             * @description 协议类型
             * @default
             */
            protocol: string;
            /**
             * Reachable
             * @description 端点是否可达 / 凭据是否有效
             */
            reachable: boolean;
            /**
             * Status
             * @description 命中的 HTTP 状态码（可选）
             */
            status?: number | null;
        };
        /**
         * IdpProviderUpdateRequest
         * @description 修改 IdP 配置请求（局部更新；`type` / `idp_key` 不可改）。
         */
        IdpProviderUpdateRequest: {
            /**
             * Config
             * @description 协议配置对象（全量替换）
             */
            config?: {
                [key: string]: unknown;
            } | null;
            /**
             * Icon
             * @description 图标
             */
            icon?: string | null;
            /**
             * Name
             * @description 显示名
             */
            name?: string | null;
            /**
             * Sort
             * @description 登录页排序
             */
            sort?: number | null;
        };
        /**
         * KickResult
         * @description 强制踢出结果。
         */
        KickResult: {
            /**
             * Reason
             * @description 撤销原因（kick / max_active / logout）
             * @default kick
             */
            reason: string;
            /**
             * Revoked At
             * Format: date-time
             * @description 撤销时间（UTC）
             */
            revoked_at: string;
            /**
             * Session Id
             * @description 被踢出的会话 id
             */
            session_id: string;
        };
        /**
         * LoginRequest
         * @description 本地登录请求。
         */
        LoginRequest: {
            /**
             * Account
             * @description 登录账号
             */
            account: string;
            /** @description 验证码凭证（策略强制或已出题时携带） */
            captcha?: components["schemas"]["CaptchaInput"] | null;
            /**
             * Password
             * @description 口令明文
             */
            password: string;
            /**
             * Remember Me
             * @description 记住我（true=14 天；false=会话级，浏览器关闭即失效）
             * @default false
             */
            remember_me: boolean;
            /**
             * Tenant
             * @description 租户编码（可选；携带则以之为准）
             */
            tenant?: string | null;
        };
        /**
         * LoginResult
         * @description 登录成功响应（access 在响应体；refresh 走 httpOnly cookie）。
         */
        LoginResult: {
            /**
             * Access Token
             * @description 访问令牌（BMS 自签 JWT）
             */
            access_token: string;
            /**
             * Expires In
             * @description access 有效期（秒）
             */
            expires_in: number;
            /**
             * Token Type
             * @description 令牌类型
             * @default Bearer
             */
            token_type: string;
            /** @description 用户概要 */
            user: components["schemas"]["UserSummary"];
        };
        /**
         * PasswordForgotRequest
         * @description 发起找回请求（账号 / 手机 / 邮箱取通道；验证码按场景策略必带）。
         */
        PasswordForgotRequest: {
            /** @description 验证码凭证（场景 reset_password；策略强制时必带） */
            captcha?: components["schemas"]["CaptchaInput"] | null;
            /**
             * Identifier
             * @description 账号 / 手机号 / 邮箱
             */
            identifier: string;
            /**
             * Tenant
             * @description 租户编码（可选；携带则以之为准）
             */
            tenant?: string | null;
        };
        /**
         * PasswordForgotResult
         * @description 发起找回响应（恒 `sent=true`：账号不存在 / 停用 / 无通道一律同响应，防枚举）。
         */
        PasswordForgotResult: {
            /**
             * Sent
             * @description 重置信息是否已受理（恒 true）
             * @default true
             */
            sent: boolean;
        };
        /**
         * PasswordResetRequest
         * @description 提交重置请求（重置令牌 + 新口令；策略判定在 platform 侧）。
         */
        PasswordResetRequest: {
            /**
             * New Password
             * @description 新口令明文
             */
            new_password: string;
            /**
             * Tenant
             * @description 租户编码（可选；携带则以之为准）
             */
            tenant?: string | null;
            /**
             * Token
             * @description 重置令牌（通知下发；单次有效）
             */
            token: string;
        };
        /**
         * PasswordResetResult
         * @description 提交重置响应。
         */
        PasswordResetResult: {
            /**
             * Reset
             * @description 密码是否已重置（成功恒 true）
             * @default true
             */
            reset: boolean;
        };
        /**
         * PlatformTenantResult
         * @description 平台租户编码（登录页「平台超管登录」预填）。
         */
        PlatformTenantResult: {
            /**
             * Code
             * @description 平台租户编码
             */
            code: string;
        };
        /**
         * RefreshResult
         * @description 刷新成功响应（新 access 在体；新 refresh 走 httpOnly cookie）。
         */
        RefreshResult: {
            /**
             * Access Token
             * @description 新访问令牌
             */
            access_token: string;
            /**
             * Expires In
             * @description access 有效期（秒）
             */
            expires_in: number;
            /**
             * Token Type
             * @description 令牌类型
             * @default Bearer
             */
            token_type: string;
        };
        /**
         * RevokeTenantSessionsRequest
         * @description 按租户撤销全部会话请求（服务间内部端点；tenant 停用调用）。
         */
        RevokeTenantSessionsRequest: {
            /**
             * Tenant Code
             * @description 目标租户编码（服务 JWT 租户位为调用方）
             */
            tenant_code: string;
        };
        /**
         * RevokeTenantSessionsResult
         * @description 按租户撤销全部会话结果。
         */
        RevokeTenantSessionsResult: {
            /**
             * Revoked
             * @description 被撤销的在线会话数（无在线会话为 0）
             */
            revoked: number;
        };
        /**
         * RevokeUserSessionsRequest
         * @description 按用户撤销全部会话请求（服务间内部端点；platform 用户管理调用）。
         */
        RevokeUserSessionsRequest: {
            /**
             * Reason
             * @description 撤销原因（user_disabled / user_deleted / password_reset）
             */
            reason: string;
            /**
             * User Id
             * @description 用户 ID
             */
            user_id: number;
        };
        /**
         * RevokeUserSessionsResult
         * @description 按用户撤销全部会话结果。
         */
        RevokeUserSessionsResult: {
            /**
             * Revoked
             * @description 被撤销的在线会话数（无在线会话为 0）
             */
            revoked: number;
        };
        /**
         * SessionItem
         * @description 会话行（用户 / 设备 / IP / 登录与过期时间 / 撤销时间）。
         */
        SessionItem: {
            /**
             * Device
             * @description 设备标识（User-Agent 摘要）
             */
            device?: string | null;
            /**
             * Expires At
             * Format: date-time
             * @description refresh 过期时间（UTC）
             */
            expires_at: string;
            /**
             * Ip
             * @description 登录 IP
             */
            ip?: string | null;
            /**
             * Login At
             * Format: date-time
             * @description 登录时间（UTC）
             */
            login_at: string;
            /**
             * Revoked At
             * @description 撤销时间（UTC；NULL=有效）
             */
            revoked_at?: string | null;
            /**
             * Session Id
             * @description 会话 id（= JWT jti）
             */
            session_id: string;
            /**
             * User Id
             * @description 用户 ID（用户名由前端经 platform 名称接口回显）
             */
            user_id: string;
        };
        /**
         * SsoAuthorizeInfo
         * @description SSO 授权 URL 响应体（前端渲染二维码 / 初始化平台内嵌登录组件用）。
         */
        SsoAuthorizeInfo: {
            /**
             * Authorize Url
             * @description 外部授权入口 URL
             */
            authorize_url: string;
            /**
             * Expires In
             * @description 流程状态有效期（秒）
             */
            expires_in: number;
            /**
             * State
             * @description 流程状态（一次性；回调校验）
             */
            state: string;
        };
        /**
         * SsoIdentityItem
         * @description SSO 身份绑定项（`sso:bind` 只读端点）。
         */
        SsoIdentityItem: {
            /**
             * External Id
             * @description 外部身份主体（OIDC 取 sub）
             */
            external_id: string;
            /**
             * Idp Key
             * @description 映射键（{tenant_id}:{provider_key}）
             */
            idp_key: string;
            /**
             * Tenant Id
             * @description 租户主键（雪花 id 字符串）
             */
            tenant_id: string;
        };
        /**
         * SsoIdentityList
         * @description SSO 身份绑定清单响应体。
         */
        SsoIdentityList: {
            /**
             * Items
             * @description 绑定清单
             */
            items?: components["schemas"]["SsoIdentityItem"][];
        };
        /**
         * SsoProviderItem
         * @description SSO 入口清单项（前端按此渲染登录方式）。
         */
        SsoProviderItem: {
            /**
             * Icon
             * @description 图标（可空）
             * @default
             */
            icon: string;
            /**
             * Idp Key
             * @description IdP 标识（租户内稳定 slug；路由参数）
             */
            idp_key: string;
            /**
             * Name
             * @description 显示名
             */
            name: string;
            /**
             * Sort
             * @description 排序值（升序）
             * @default 0
             */
            sort: number;
            /**
             * Type
             * @description 协议类型（oidc / cas / wecom / dingtalk）
             */
            type: string;
        };
        /**
         * SsoProviderList
         * @description SSO 入口清单响应体。
         */
        SsoProviderList: {
            /**
             * Items
             * @description 可用 IdP 清单
             */
            items?: components["schemas"]["SsoProviderItem"][];
        };
        /**
         * TokenGrantResponse
         * @description 开放接口令牌端点成功响应（标准 OAuth2 顶层 JSON，非统一响应壳）。
         */
        TokenGrantResponse: {
            /**
             * Access Token
             * @description 访问令牌（JWT 紧凑串）
             */
            access_token: string;
            /**
             * Expires In
             * @description 有效期（秒）
             */
            expires_in: number;
            /**
             * Scope
             * @description 生效 scope（空格分隔；空集为空串）
             * @default
             */
            scope: string;
            /**
             * Token Type
             * @description 令牌类型
             * @default Bearer
             */
            token_type: string;
        };
        /**
         * UserSummary
         * @description 登录成功返回的用户概要（权限 / 菜单概要归阶段七 RBAC）。
         */
        UserSummary: {
            /**
             * Id
             * @description 用户 ID
             */
            id: string;
            /**
             * Locale
             * @description 语言偏好
             */
            locale?: string | null;
            /**
             * Must Change Password
             * @description 是否需强制改密（密码策略归域三）
             * @default false
             */
            must_change_password: boolean;
            /**
             * Name
             * @description 昵称 / 显示名
             */
            name: string;
            /**
             * Tenant
             * @description 租户编码
             */
            tenant?: string | null;
            /**
             * Timezone
             * @description 时区偏好
             */
            timezone?: string | null;
            /**
             * Username
             * @description 登录账号
             */
            username: string;
        };
        /** ValidationError */
        ValidationError: {
            /** Context */
            ctx?: Record<string, never>;
            /** Input */
            input?: unknown;
            /** Location */
            loc: (string | number)[];
            /** Message */
            msg: string;
            /** Error Type */
            type: string;
        };
    };
    responses: never;
    parameters: never;
    requestBodies: never;
    headers: never;
    pathItems: never;
}
export type $defs = Record<string, never>;
export interface operations {
    root__get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    get_jwks__well_known_jwks_json_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    issue_token_api_open_token_post: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["TokenGrantResponse"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    change_password_api_v1_auth_change_password_post: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ChangePasswordRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_ChangePasswordResult_"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    forgot_password_api_v1_auth_forgot_password_post: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["PasswordForgotRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_PasswordForgotResult_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    introspect_api_v1_auth_introspect_get: {
        parameters: {
            query?: never;
            header?: {
                Authorization?: string | null;
                "X-Forwarded-Uri"?: string | null;
            };
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": unknown;
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    introspect_api_v1_auth_introspect_post: {
        parameters: {
            query?: never;
            header?: {
                Authorization?: string | null;
                "X-Forwarded-Uri"?: string | null;
            };
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": unknown;
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    login_api_v1_auth_login_post: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["LoginRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_LoginResult_"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    logout_api_v1_auth_logout_post: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_NoneType_"];
                };
            };
        };
    };
    me_api_v1_auth_me_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_UserSummary_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    platform_tenant_api_v1_auth_platform_tenant_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_PlatformTenantResult_"];
                };
            };
        };
    };
    refresh_api_v1_auth_refresh_post: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_RefreshResult_"];
                };
            };
        };
    };
    reset_password_api_v1_auth_reset_password_post: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["PasswordResetRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_PasswordResetResult_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    providers_api_v1_auth_sso_providers_get: {
        parameters: {
            query?: {
                /** @description 租户编码（上下文缺省时的回落） */
                tenant?: string | null;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_SsoProviderList_"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    authorize_api_v1_auth_sso__idp_key__authorize_get: {
        parameters: {
            query?: {
                /** @description 租户编码（上下文缺省时的回落） */
                tenant?: string | null;
            };
            header?: never;
            path: {
                idp_key: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": unknown;
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    authorize_url_api_v1_auth_sso__idp_key__authorize_url_get: {
        parameters: {
            query?: {
                /** @description 租户编码（上下文缺省时的回落） */
                tenant?: string | null;
            };
            header?: never;
            path: {
                idp_key: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_SsoAuthorizeInfo_"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    callback_api_v1_auth_sso__idp_key__callback_get: {
        parameters: {
            query?: {
                /** @description IdP 回传流程状态 */
                state?: string | null;
                /** @description IdP 回传授权码（OIDC） */
                code?: string | null;
                /** @description IdP 回传服务票据（CAS） */
                ticket?: string | null;
                /** @description IdP 回传错误（如 access_denied） */
                error?: string | null;
            };
            header?: never;
            path: {
                idp_key: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": unknown;
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    create_challenge_api_v1_captcha_challenges_post: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["CaptchaChallengeRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    get_scene_policy_api_v1_captcha_scenes__scene__policy_get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                /** @description 使用场景（取值见 CAPTCHA_SCENES） */
                scene: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    send_sms_code_api_v1_captcha_sms_post: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["CaptchaSmsRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    verify_captcha_api_v1_captcha_verify_post: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["CaptchaVerifyRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    read_client_config_api_v1_identity_internal_clients_config_post: {
        parameters: {
            query?: never;
            header?: {
                Authorization?: string | null;
            };
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ClientConfigRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_ClientConfigResult_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    verify_client_api_v1_identity_internal_clients_verify_post: {
        parameters: {
            query?: never;
            header?: {
                Authorization?: string | null;
            };
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ClientVerifyRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_ClientVerifyResult_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    revoke_tenant_sessions_api_v1_identity_internal_sessions_revoke_tenant_post: {
        parameters: {
            query?: never;
            header?: {
                Authorization?: string | null;
            };
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["RevokeTenantSessionsRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_RevokeTenantSessionsResult_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    revoke_user_sessions_api_v1_identity_internal_sessions_revoke_user_post: {
        parameters: {
            query?: never;
            header?: {
                Authorization?: string | null;
            };
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["RevokeUserSessionsRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_RevokeUserSessionsResult_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    list_providers_api_v1_idp_providers_get: {
        parameters: {
            query?: {
                status?: string | null;
                type?: string | null;
                name?: string | null;
                /** @description 页码（从 1 起） */
                page?: number;
                /** @description 每页条数（默认 20，上限 200） */
                size?: number;
                /** @description 排序字段，逗号分隔多值（如 status,created_at） */
                order_by?: string | null;
                /** @description 排序方向数组，与 order_by 位置一一对应 */
                order?: string[] | null;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_BasePageResponse_IdpProviderItem__"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    create_provider_api_v1_idp_providers_post: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["IdpProviderCreateRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_IdpProviderItem_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    test_draft_provider_api_v1_idp_providers_test_post: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["IdpProviderTestRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_IdpProviderTestResult_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    get_provider_api_v1_idp_providers__provider_id__get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                /** @description IdP 配置主键 */
                provider_id: number;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_IdpProviderItem_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    update_provider_api_v1_idp_providers__provider_id__put: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                /** @description IdP 配置主键 */
                provider_id: number;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["IdpProviderUpdateRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_IdpProviderItem_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    delete_provider_api_v1_idp_providers__provider_id__delete: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                /** @description IdP 配置主键 */
                provider_id: number;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_dict_str__object__"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    set_provider_status_api_v1_idp_providers__provider_id__status_post: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                /** @description IdP 配置主键 */
                provider_id: number;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["IdpProviderStatusRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_IdpProviderItem_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    test_saved_provider_api_v1_idp_providers__provider_id__test_get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                /** @description IdP 配置主键 */
                provider_id: number;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_IdpProviderTestResult_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    openid_configuration_api_v1_oidc__well_known_openid_configuration_get: {
        parameters: {
            query?: {
                /** @description 租户编码（上下文缺省时的回落） */
                tenant?: string | null;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": unknown;
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    authorize_api_v1_oidc_authorize_get: {
        parameters: {
            query?: {
                response_type?: string | null;
                client_id?: string | null;
                redirect_uri?: string | null;
                scope?: string | null;
                state?: string | null;
                nonce?: string | null;
                code_challenge?: string | null;
                code_challenge_method?: string | null;
                /** @description 租户编码（上下文缺省时的回落） */
                tenant?: string | null;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": unknown;
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    jwks_api_v1_oidc_jwks_get: {
        parameters: {
            query?: {
                /** @description 租户编码（上下文缺省时的回落） */
                tenant?: string | null;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": unknown;
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    token_api_v1_oidc_token_post: {
        parameters: {
            query?: {
                /** @description 租户编码（上下文缺省时的回落） */
                tenant?: string | null;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": unknown;
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    userinfo_api_v1_oidc_userinfo_get: {
        parameters: {
            query?: {
                /** @description 租户编码（上下文缺省时的回落） */
                tenant?: string | null;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": unknown;
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    userinfo_api_v1_oidc_userinfo_post: {
        parameters: {
            query?: {
                /** @description 租户编码（上下文缺省时的回落） */
                tenant?: string | null;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": unknown;
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
        };
    };
    list_clients_api_v1_open_clients_get: {
        parameters: {
            query?: {
                status?: string | null;
                name?: string | null;
                /** @description 页码（从 1 起） */
                page?: number;
                /** @description 每页条数（默认 20，上限 200） */
                size?: number;
                /** @description 排序字段，逗号分隔多值（如 status,created_at） */
                order_by?: string | null;
                /** @description 排序方向数组，与 order_by 位置一一对应 */
                order?: string[] | null;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_BasePageResponse_ClientItem__"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    create_client_api_v1_open_clients_post: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ClientCreateRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_ClientCreated_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    get_client_api_v1_open_clients__client_id__get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                /** @description 客户端主键 */
                client_id: number;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_ClientItem_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    update_client_api_v1_open_clients__client_id__put: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                /** @description 客户端主键 */
                client_id: number;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ClientUpdateRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_ClientItem_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    reset_client_secret_api_v1_open_clients__client_id__reset_secret_post: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                /** @description 客户端主键 */
                client_id: number;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_ClientSecretReset_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    revoke_client_token_api_v1_open_clients__client_id__revoke_token_post: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                /** @description 客户端主键 */
                client_id: number;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_ClientTokenRevoked_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    set_client_status_api_v1_open_clients__client_id__status_post: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                /** @description 客户端主键 */
                client_id: number;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ClientStatusRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_ClientItem_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    list_plugins_api_v1_plugins_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    get_plugin_api_v1_plugins__plugin_key__get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                /** @description 能力域键（如 object_storage） */
                plugin_key: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    list_sessions_api_v1_sessions_get: {
        parameters: {
            query?: {
                /** @description 用户 ID（精确） */
                user_id?: number | null;
                /** @description 设备标识（模糊） */
                device?: string | null;
                /** @description 登录 IP（模糊） */
                ip?: string | null;
                /** @description 登录时间下界（UTC，闭区间） */
                login_from?: string | null;
                /** @description 登录时间上界（UTC，闭区间） */
                login_to?: string | null;
                /** @description 页码（从 1 起） */
                page?: number;
                /** @description 每页条数（默认 20，上限 200） */
                size?: number;
                /** @description 排序字段，逗号分隔多值（如 status,created_at） */
                order_by?: string | null;
                /** @description 排序方向数组，与 order_by 位置一一对应 */
                order?: string[] | null;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_BasePageResponse_SessionItem__"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    get_session_api_v1_sessions__session_id__get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                session_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_SessionItem_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    kick_session_api_v1_sessions__session_id__kick_post: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                session_id: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_KickResult_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    recover_branches_api_v1_txn_branches_get: {
        parameters: {
            query: {
                /** @description 目标库键（不透明库键） */
                db_key: string;
            };
            header?: {
                Authorization?: string | null;
            };
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_BranchRecoverView_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    execute_branch_api_v1_txn_branches_post: {
        parameters: {
            query?: never;
            header?: {
                Authorization?: string | null;
            };
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["BranchExecuteRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_BranchStateView_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    branch_state_api_v1_txn_branches__xid__get: {
        parameters: {
            query: {
                /** @description 目标库键（不透明库键） */
                db_key: string;
            };
            header?: {
                Authorization?: string | null;
            };
            path: {
                xid: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_BranchStateView_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    commit_branch_api_v1_txn_branches__xid__commit_post: {
        parameters: {
            query: {
                /** @description 目标库键（不透明库键） */
                db_key: string;
            };
            header?: {
                Authorization?: string | null;
            };
            path: {
                xid: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_BranchStateView_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    rollback_branch_api_v1_txn_branches__xid__rollback_post: {
        parameters: {
            query: {
                /** @description 目标库键（不透明库键） */
                db_key: string;
            };
            header?: {
                Authorization?: string | null;
            };
            path: {
                xid: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_BranchStateView_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    list_identities_api_v1_users__user_id__identities_get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                /** @description 本地用户 ID */
                user_id: number;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_SsoIdentityList_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    healthz_healthz_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    readyz_readyz_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": unknown;
                };
            };
        };
    };
}

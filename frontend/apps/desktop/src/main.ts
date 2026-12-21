/**
 * PC 管理端入口：装配 Pinia / 路由 / 认证守卫 / 动态菜单路由 / 模块宿主 / 设计令牌 / 请求层会话链路。
 *
 * 请求层装配口径：刷新处理器（`/auth/refresh` → 写内存令牌）与失效处理（提示 + 清会话 + 跳登录
 * 带 `redirect`）均**经宿主入口注入**，请求层不依赖 UI 库与路由（《前端开发规范》§11）。
 *
 * 守卫装配口径（域五 `05_03`）：**默认开启**（`VITE_AUTH_GUARD=off` 关闭），在 pinia 就绪后装配，
 * 依赖（会话就绪 / 动态路由 / 权限占位 / 决策观测）经此注入；菜单动态路由随令牌变化装载 / 卸载。
 */

import { buildLoginLocation } from '@bms/core'
import { createPinia } from 'pinia'
import { createApp } from 'vue'

import App from './App.vue'
import { installAppCapabilities } from './capabilities'
import { refreshAccessToken } from './api/identity'
import { ensureProductCatalog, resetProductCatalog } from './api/catalog'
import { installHttpAdapter } from './api/http'
import { createModuleApi } from './api/module-api'
import { vPerm } from './directives/perm'
import { installObservability, installModuleRouteScope, moduleTelemetry } from './observability'
import { setModuleError } from './module/boundary'
import { installModules, installPlatformRegistrations, resolveRouteModule } from './module/host'
import { moduleI18n } from './module/i18n'
import { router } from './router'
import { ensureMenuRoutes, uninstallMenuRoutesAll } from './router/dynamic'
import { ensureFormPageRoutes, pageRoute, uninstallFormPageRoutes } from './router/page-route'
import { installAuthGuard, resolvePublicPaths } from './router/guard'
import { useMenuStore } from './stores/menu'
import { useSessionStore } from './stores/session'
import { notifySessionExpired } from './utils/feedback'
import { applyInitialTheme } from './utils/initialTheme'
import { getPermissionCodes } from './utils/perm'

// 宿主样式聚合入口：Element Plus 全局样式 + 设计令牌（顺序口径与唯一落点见 `styles/index.ts`）。
import './styles/index'

// 首屏主题预读：挂载前解析偏好并写根元素 data-theme，避免闪白 / 闪黑。
applyInitialTheme()

// 装配时序：平台自身注册（启动期）→ 观测装配（注入上报 sink）→ 模块装载（清单驱动，挂载期）
// → 模块路由作用域 → 路由安装（触发初始导航）→ 应用挂载。
installPlatformRegistrations()
installObservability()
// 宿主能力默认源（字典 / 远程字典 / 上传 / 验证码 / 通知 / 审计 / 工作流）：启动期装配一次，端点随令牌动态取值。
installAppCapabilities()

const app = createApp(App)
const pinia = createPinia()
app.use(pinia)

// 权限指令全局注册（按钮按动作权限显隐；权限码集合由动态菜单 store 回填）。
app.directive('perm', vPerm)

const session = useSessionStore(pinia)
const menu = useMenuStore(pinia)

/** 会话失效是否已处理（并发 401 只提示与跳转一次；刷新成功即复位）。 */
let sessionInvalidHandled = false

/**
 * 会话失效处理：提示 + 清会话 + 跳登录（受保护路径回带 `redirect`）。
 *
 * - 用 `clearSession()`（同步、不调服务端）而非 `signOut()`——避免与刷新链互递归；
 * - **本次失效前无会话**（冷启动静默续期失败）时不提示、不跳转：由路由守卫按「未登录」处理
 *   （跳登录带 `redirect`），避免未登录用户首次访问被误提示「会话已失效」（域五 `05_03`）。
 */
function handleSessionInvalid(): void {
  if (session.token === null || sessionInvalidHandled) {
    return
  }
  sessionInvalidHandled = true
  notifySessionExpired()
  session.clearSession()
  void router.push(buildLoginLocation(router.currentRoute.value.fullPath, { publicPaths: resolvePublicPaths() }))
}

// 请求适配器装配：401 → 单例静默刷新并重放（未注入刷新处理器时按会话失效占位）。
installHttpAdapter({
  onRefresh: async () => {
    const result = await refreshAccessToken()
    session.applyToken(result.access_token)
    sessionInvalidHandled = false
    return result.access_token
  },
  onUnauthorized: handleSessionInvalid,
})

// 认证守卫装配（默认开启；`VITE_AUTH_GUARD=off` 关闭）：会话就绪 / 动态路由 / 权限占位 / 决策观测。
installAuthGuard(router, {
  ensureSession: () => session.ensureReady(),
  ensureRoutes: async () => {
    await menu.load()
    await pageRoute.load()
    ensureFormPageRoutes(router)
    ensureMenuRoutes(router, menu.tree)
  },
  permissions: () => {
    const codes = getPermissionCodes()
    // 权限码来源为动态菜单接口（登录即可下发）；装载失败时 `loaded` 为假 → 守卫占位放行并记录原因。
    return { codes, loaded: menu.loaded }
  },
  mustChangePassword: () => session.user?.must_change_password === true,
  ensureCatalog: async () => {
    await ensureProductCatalog()
  },
  record: (record) => {
    moduleTelemetry.record({ kind: 'guard', ...record, at: new Date().toISOString() })
  },
})

// 会话联动动态路由：**令牌变化**统一在此处理（登录 / 登出 / 失效共用一条路径）。
// 仅在 token 变化时联动——菜单装载会回填 `session.codes`（`setCodes`），若随之再次触发会形成装载回环。
// 平台目录快照同理随令牌变化复位（避免跨会话陈旧目录 / 陈旧取址），下次导航由守卫钩子重新装载。
let lastToken: string | null = session.token
session.$subscribe((_mutation, state) => {
  if (state.token === lastToken) {
    return
  }
  lastToken = state.token
  resetProductCatalog()
  if (state.token === null) {
    menu.reset()
    uninstallMenuRoutesAll(router)
    uninstallFormPageRoutes(router)
    pageRoute.reset()
    return
  }
  void menu.load().then(async () => {
    await pageRoute.load()
    ensureFormPageRoutes(router)
    ensureMenuRoutes(router, menu.tree)
  })
})

/**
 * 启动：模块装载先于**路由安装**与应用挂载。
 *
 * Vue Router 在 `app.use(router)` 安装时即发起初始导航——若路由先安装，直连模块路由
 * （如 `/demo`）会在模块注册前被兜底 404 命中且不会自动重导；故此处把路由安装后移到
 * 模块装载完成之后，保证「首屏即可命中模块路由」。
 */
async function bootstrap(): Promise<void> {
  // 宿主请求能力（模块经 `api` 按服务键 + 路径访问后端；凭据与 401 由宿主请求层处理，不注入 token）。
  await installModules({
    router,
    store: pinia,
    i18n: moduleI18n,
    user: session.codes,
    tenant: undefined,
    api: createModuleApi(),
  }).catch((error: unknown) => {
    setModuleError({
      module: 'modules.json',
      version: '',
      reason: error instanceof Error ? error.message : String(error),
    })
  })
  installModuleRouteScope(router, resolveRouteModule)
  app.use(router)
  app.mount('#app')
}

void bootstrap()

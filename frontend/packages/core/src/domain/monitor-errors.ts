/**
 * 系统监控与缓存管理错误码统一映射（01_02）：`93101~93108` 共 8 码。
 *
 * 口径：与后端 `ErrorCode` / `ERROR_MESSAGES` 一一对应；逐码登记 `error.{code}` 文案键与默认分类 /
 * 提示策略（校验 / 权限 / 服务不可用），阶段十五页面按解析结果统一提示与刷新；未知码不硬编码
 * 文案键、不静默回落其它分类，返回 `undefined`。
 */

/** 系统监控与缓存管理错误分类（与 HTTP 状态语义对齐）。 */
export type MonitorErrorCategory = 'permission' | 'validation' | 'not_found' | 'conflict' | 'service'

/** 默认提示策略。 */
export type MonitorErrorStrategy = 'toast' | 'inline' | 'backoff' | 'refresh'

/** 单码默认分类 / 提示策略 / 文案键。 */
export interface MonitorErrorHandling {
  /** 错误分类。 */
  category: MonitorErrorCategory
  /** 默认提示策略。 */
  strategy: MonitorErrorStrategy
  /** i18n 文案键（`error.{code}`）。 */
  i18nKey: string
}

/** 错误码 → i18n 文案键（8 码全量）。 */
export const MONITOR_ERROR_I18N_KEYS: Readonly<Record<number, string>> = {
  93101: 'error.93101',
  93102: 'error.93102',
  93103: 'error.93103',
  93104: 'error.93104',
  93105: 'error.93105',
  93106: 'error.93106',
  93107: 'error.93107',
  93108: 'error.93108',
}

/** 错误码 → 默认分类 / 提示策略 / 文案键（8 码全量）。 */
export const MONITOR_ERROR_HANDLINGS: Readonly<Record<number, MonitorErrorHandling>> = {
  93101: { category: 'validation', strategy: 'inline', i18nKey: 'error.93101' },
  93102: { category: 'validation', strategy: 'inline', i18nKey: 'error.93102' },
  93103: { category: 'permission', strategy: 'toast', i18nKey: 'error.93103' },
  93104: { category: 'service', strategy: 'backoff', i18nKey: 'error.93104' },
  93105: { category: 'service', strategy: 'toast', i18nKey: 'error.93105' },
  93106: { category: 'service', strategy: 'toast', i18nKey: 'error.93106' },
  93107: { category: 'service', strategy: 'toast', i18nKey: 'error.93107' },
  93108: { category: 'service', strategy: 'toast', i18nKey: 'error.93108' },
}

/**
 * 解析系统监控与缓存管理错误码的 i18n 文案键。
 *
 * @param code 错误码（可为空）。
 * @returns 文案键；`code` 缺失或未登记返回 `undefined`。
 */
export function resolveMonitorErrorI18nKey(code: number | undefined): string | undefined {
  return code === undefined ? undefined : MONITOR_ERROR_I18N_KEYS[code]
}

/**
 * 解析系统监控与缓存管理错误码的默认分类 / 提示策略。
 *
 * @param code 错误码（可为空）。
 * @returns 分类 / 策略 / 文案键；`code` 缺失或未登记返回 `undefined`。
 */
export function resolveMonitorErrorHandling(code: number | undefined): MonitorErrorHandling | undefined {
  return code === undefined ? undefined : MONITOR_ERROR_HANDLINGS[code]
}

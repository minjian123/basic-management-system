/**
 * 开放接口与网络回调错误码统一映射（01_03）：`81101~81112`、`82101~82107` 共 19 码。
 *
 * 口径：与后端 `ErrorCode` / `ERROR_MESSAGES` 一一对应；逐码登记 `error.{code}` 文案键与默认分类 /
 * 提示策略（认证 / 权限 / 校验 / 限流 / 不存在 / 冲突），阶段十五页面按解析结果统一提示与刷新；
 * 未知码不硬编码文案键、不静默回落其它分类，返回 `undefined`。
 */

/** 开放接口与网络回调错误分类（与 HTTP 状态语义对齐）。 */
export type OpenErrorCategory =
  | 'auth'
  | 'permission'
  | 'validation'
  | 'rate_limit'
  | 'not_found'
  | 'conflict'

/** 默认提示策略。 */
export type OpenErrorStrategy = 'toast' | 'inline' | 'backoff' | 'refresh'

/** 单码默认分类 / 提示策略 / 文案键。 */
export interface OpenErrorHandling {
  /** 错误分类。 */
  category: OpenErrorCategory
  /** 默认提示策略。 */
  strategy: OpenErrorStrategy
  /** i18n 文案键（`error.{code}`）。 */
  i18nKey: string
}

/** 错误码 → i18n 文案键（19 码全量）。 */
export const OPEN_ERROR_I18N_KEYS: Readonly<Record<number, string>> = {
  81101: 'error.81101',
  81102: 'error.81102',
  81103: 'error.81103',
  81104: 'error.81104',
  81105: 'error.81105',
  81106: 'error.81106',
  81107: 'error.81107',
  81108: 'error.81108',
  81109: 'error.81109',
  81110: 'error.81110',
  81111: 'error.81111',
  81112: 'error.81112',
  82101: 'error.82101',
  82102: 'error.82102',
  82103: 'error.82103',
  82104: 'error.82104',
  82105: 'error.82105',
  82106: 'error.82106',
  82107: 'error.82107',
}

/** 错误码 → 默认分类 / 提示策略 / 文案键（19 码全量）。 */
export const OPEN_ERROR_HANDLINGS: Readonly<Record<number, OpenErrorHandling>> = {
  81101: { category: 'auth', strategy: 'toast', i18nKey: 'error.81101' },
  81102: { category: 'auth', strategy: 'toast', i18nKey: 'error.81102' },
  81103: { category: 'auth', strategy: 'toast', i18nKey: 'error.81103' },
  81104: { category: 'auth', strategy: 'toast', i18nKey: 'error.81104' },
  81105: { category: 'auth', strategy: 'toast', i18nKey: 'error.81105' },
  81106: { category: 'permission', strategy: 'toast', i18nKey: 'error.81106' },
  81107: { category: 'permission', strategy: 'toast', i18nKey: 'error.81107' },
  81108: { category: 'validation', strategy: 'inline', i18nKey: 'error.81108' },
  81109: { category: 'rate_limit', strategy: 'backoff', i18nKey: 'error.81109' },
  81110: { category: 'rate_limit', strategy: 'backoff', i18nKey: 'error.81110' },
  81111: { category: 'validation', strategy: 'inline', i18nKey: 'error.81111' },
  81112: { category: 'validation', strategy: 'inline', i18nKey: 'error.81112' },
  82101: { category: 'not_found', strategy: 'refresh', i18nKey: 'error.82101' },
  82102: { category: 'conflict', strategy: 'refresh', i18nKey: 'error.82102' },
  82103: { category: 'validation', strategy: 'inline', i18nKey: 'error.82103' },
  82104: { category: 'validation', strategy: 'inline', i18nKey: 'error.82104' },
  82105: { category: 'conflict', strategy: 'refresh', i18nKey: 'error.82105' },
  82106: { category: 'not_found', strategy: 'refresh', i18nKey: 'error.82106' },
  82107: { category: 'conflict', strategy: 'refresh', i18nKey: 'error.82107' },
}

/**
 * 解析开放接口与网络回调错误码的 i18n 文案键。
 *
 * @param code 错误码（可为空）。
 * @returns 文案键；`code` 缺失或未登记返回 `undefined`。
 */
export function resolveOpenErrorI18nKey(code: number | undefined): string | undefined {
  return code === undefined ? undefined : OPEN_ERROR_I18N_KEYS[code]
}

/**
 * 解析开放接口与网络回调错误码的默认分类 / 提示策略。
 *
 * @param code 错误码（可为空）。
 * @returns 分类 / 策略 / 文案键；`code` 缺失或未登记返回 `undefined`。
 */
export function resolveOpenErrorHandling(code: number | undefined): OpenErrorHandling | undefined {
  return code === undefined ? undefined : OPEN_ERROR_HANDLINGS[code]
}

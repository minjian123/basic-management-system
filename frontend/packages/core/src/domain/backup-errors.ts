/**
 * 备份管理错误码统一映射（01_02）：`94001~94005` 共 5 码。
 *
 * 口径：与后端 `ErrorCode` / `ERROR_MESSAGES` 一一对应；逐码登记 `error.{code}` 文案键与默认分类 /
 * 提示策略（校验 / 冲突 / 不存在 / 服务失败），阶段十五页面按解析结果统一提示与刷新；未知码不硬编码
 * 文案键、不静默回落其它分类，返回 `undefined`。
 */

/** 备份管理错误分类（与 HTTP 状态语义对齐）。 */
export type BackupErrorCategory = 'permission' | 'validation' | 'not_found' | 'conflict' | 'service'

/** 默认提示策略。 */
export type BackupErrorStrategy = 'toast' | 'inline' | 'backoff' | 'refresh'

/** 单码默认分类 / 提示策略 / 文案键。 */
export interface BackupErrorHandling {
  /** 错误分类。 */
  category: BackupErrorCategory
  /** 默认提示策略。 */
  strategy: BackupErrorStrategy
  /** i18n 文案键（`error.{code}`）。 */
  i18nKey: string
}

/** 错误码 → i18n 文案键（5 码全量）。 */
export const BACKUP_ERROR_I18N_KEYS: Readonly<Record<number, string>> = {
  94001: 'error.94001',
  94002: 'error.94002',
  94003: 'error.94003',
  94004: 'error.94004',
  94005: 'error.94005',
}

/** 错误码 → 默认分类 / 提示策略 / 文案键（5 码全量）。 */
export const BACKUP_ERROR_HANDLINGS: Readonly<Record<number, BackupErrorHandling>> = {
  94001: { category: 'validation', strategy: 'inline', i18nKey: 'error.94001' },
  94002: { category: 'conflict', strategy: 'refresh', i18nKey: 'error.94002' },
  94003: { category: 'service', strategy: 'toast', i18nKey: 'error.94003' },
  94004: { category: 'not_found', strategy: 'refresh', i18nKey: 'error.94004' },
  94005: { category: 'conflict', strategy: 'refresh', i18nKey: 'error.94005' },
}

/**
 * 解析备份管理错误码的 i18n 文案键。
 *
 * @param code 错误码（可为空）。
 * @returns 文案键；`code` 缺失或未登记返回 `undefined`。
 */
export function resolveBackupErrorI18nKey(code: number | undefined): string | undefined {
  return code === undefined ? undefined : BACKUP_ERROR_I18N_KEYS[code]
}

/**
 * 解析备份管理错误码的默认分类 / 提示策略。
 *
 * @param code 错误码（可为空）。
 * @returns 分类 / 策略 / 文案键；`code` 缺失或未登记返回 `undefined`。
 */
export function resolveBackupErrorHandling(code: number | undefined): BackupErrorHandling | undefined {
  return code === undefined ? undefined : BACKUP_ERROR_HANDLINGS[code]
}

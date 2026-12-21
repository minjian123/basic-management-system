/**
 * 工作流错误码与 i18n 文案键统一登记（05_02）：`60001~60010` 逐码映射 `error.{code}`。
 *
 * 口径：与后端 `ErrorCode` / 错误码文案种子一一对应（《概要设计 · 工作流管理》「错误码与异常处理」节）；
 * 审批流展示与流程建模器共用同一文案键源，避免两处映射漂移；未知码不硬编码文案键，返回 `undefined`。
 */

/** 工作流错误码 → i18n 文案键（`60001~60010` 全量）。 */
export const WORKFLOW_ERROR_I18N_KEYS: Readonly<Record<number, string>> = {
  60001: 'error.60001',
  60002: 'error.60002',
  60003: 'error.60003',
  60004: 'error.60004',
  60005: 'error.60005',
  60006: 'error.60006',
  60007: 'error.60007',
  60008: 'error.60008',
  60009: 'error.60009',
  60010: 'error.60010',
}

/**
 * 解析工作流错误码的 i18n 文案键。
 *
 * @param code 错误码（可为空）。
 * @returns 文案键；`code` 缺失或未登记返回 `undefined`。
 */
export function resolveWorkflowErrorI18nKey(code: number | undefined): string | undefined {
  return code === undefined ? undefined : WORKFLOW_ERROR_I18N_KEYS[code]
}

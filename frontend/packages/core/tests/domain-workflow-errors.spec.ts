import { describe, expect, it } from 'vitest'

import {
  APPROVAL_ERROR_HANDLERS,
  WORKFLOW_ERROR_I18N_KEYS,
  resolveErrorHandling,
  resolveModelerErrorTarget,
  resolveWorkflowErrorI18nKey,
} from '../src'

describe('工作流错误码统一映射（60001~60010）', () => {
  it('统一文案键覆盖 60001~60010 全部错误码', () => {
    expect(Object.keys(WORKFLOW_ERROR_I18N_KEYS).map(Number).sort((a, b) => a - b)).toEqual([
      60001, 60002, 60003, 60004, 60005, 60006, 60007, 60008, 60009, 60010,
    ])
    for (let code = 60001; code <= 60010; code += 1) {
      expect(resolveWorkflowErrorI18nKey(code)).toBe(`error.${code}`)
    }
  })

  it('缺失或未登记错误码返回 undefined', () => {
    expect(resolveWorkflowErrorI18nKey(undefined)).toBeUndefined()
    expect(resolveWorkflowErrorI18nKey(99999)).toBeUndefined()
  })

  it('审批与建模器映射使用同一文案键源', () => {
    for (const [code, item] of Object.entries(APPROVAL_ERROR_HANDLERS)) {
      expect(item.i18nKey).toBe(resolveWorkflowErrorI18nKey(Number(code)))
    }
    expect(resolveModelerErrorTarget(60001)?.i18nKey).toBe(resolveWorkflowErrorI18nKey(60001))
    expect(resolveModelerErrorTarget(60006)?.i18nKey).toBe(resolveWorkflowErrorI18nKey(60006))
    expect(resolveModelerErrorTarget(60007)?.i18nKey).toBe(resolveWorkflowErrorI18nKey(60007))
    expect(resolveModelerErrorTarget(60010)?.i18nKey).toBe(resolveWorkflowErrorI18nKey(60010))
  })

  it('审批新增码处置：60001 / 60002 / 60010 均按需刷新', () => {
    expect(resolveErrorHandling(60001)).toMatchObject({ handling: 'stale', refresh: true, i18nKey: 'error.60001' })
    expect(resolveErrorHandling(60002)).toMatchObject({ handling: 'stale', refresh: true, i18nKey: 'error.60002' })
    expect(resolveErrorHandling(60010)).toMatchObject({ handling: 'stale', refresh: true, i18nKey: 'error.60010' })
  })

  it('建模器新增码定位：60001 / 60010 刷新提示', () => {
    expect(resolveModelerErrorTarget(60001)).toEqual({ code: 60001, i18nKey: 'error.60001', refresh: true })
    expect(resolveModelerErrorTarget(60010)).toEqual({ code: 60010, i18nKey: 'error.60010', refresh: true })
  })
})

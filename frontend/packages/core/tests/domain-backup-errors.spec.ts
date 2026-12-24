import { describe, expect, it } from 'vitest'

import {
  BACKUP_ERROR_HANDLINGS,
  BACKUP_ERROR_I18N_KEYS,
  resolveBackupErrorHandling,
  resolveBackupErrorI18nKey,
} from '../src'

describe('备份管理错误码统一映射（94001~94005）', () => {
  const allCodes = [94001, 94002, 94003, 94004, 94005]

  it('统一文案键覆盖全部 5 个错误码', () => {
    expect(
      Object.keys(BACKUP_ERROR_I18N_KEYS)
        .map(Number)
        .sort((a, b) => a - b),
    ).toEqual(allCodes)
    for (const code of allCodes) {
      expect(resolveBackupErrorI18nKey(code)).toBe(`error.${code}`)
    }
  })

  it('缺失或未登记错误码返回 undefined', () => {
    expect(resolveBackupErrorI18nKey(undefined)).toBeUndefined()
    expect(resolveBackupErrorI18nKey(93001)).toBeUndefined()
    expect(resolveBackupErrorI18nKey(99999)).toBeUndefined()
    expect(resolveBackupErrorHandling(undefined)).toBeUndefined()
    expect(resolveBackupErrorHandling(93001)).toBeUndefined()
    expect(resolveBackupErrorHandling(99999)).toBeUndefined()
  })

  it('默认分类与提示策略逐码符合设计口径', () => {
    const expected: Readonly<Record<number, { category: string; strategy: string }>> = {
      94001: { category: 'validation', strategy: 'inline' },
      94002: { category: 'conflict', strategy: 'refresh' },
      94003: { category: 'service', strategy: 'toast' },
      94004: { category: 'not_found', strategy: 'refresh' },
      94005: { category: 'conflict', strategy: 'refresh' },
    }
    expect(
      Object.keys(BACKUP_ERROR_HANDLINGS)
        .map(Number)
        .sort((a, b) => a - b),
    ).toEqual(allCodes)
    for (const code of allCodes) {
      expect(resolveBackupErrorHandling(code)).toEqual({
        ...expected[code],
        i18nKey: `error.${code}`,
      })
    }
  })

  it('映射表与文案键单一来源一致', () => {
    for (const code of allCodes) {
      expect(BACKUP_ERROR_HANDLINGS[code]?.i18nKey).toBe(resolveBackupErrorI18nKey(code))
    }
  })
})

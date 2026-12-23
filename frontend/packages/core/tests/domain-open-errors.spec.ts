import { describe, expect, it } from 'vitest'

import {
  OPEN_ERROR_HANDLINGS,
  OPEN_ERROR_I18N_KEYS,
  resolveOpenErrorHandling,
  resolveOpenErrorI18nKey,
} from '../src'

describe('开放接口与网络回调错误码统一映射（81101~81112、82101~82107）', () => {
  const allCodes = [
    81101, 81102, 81103, 81104, 81105, 81106, 81107, 81108, 81109, 81110, 81111, 81112,
    82101, 82102, 82103, 82104, 82105, 82106, 82107,
  ]

  it('统一文案键覆盖全部 19 个错误码', () => {
    expect(
      Object.keys(OPEN_ERROR_I18N_KEYS)
        .map(Number)
        .sort((a, b) => a - b),
    ).toEqual(allCodes)
    for (const code of allCodes) {
      expect(resolveOpenErrorI18nKey(code)).toBe(`error.${code}`)
    }
  })

  it('缺失或未登记错误码返回 undefined', () => {
    expect(resolveOpenErrorI18nKey(undefined)).toBeUndefined()
    expect(resolveOpenErrorI18nKey(80001)).toBeUndefined()
    expect(resolveOpenErrorI18nKey(99999)).toBeUndefined()
    expect(resolveOpenErrorHandling(undefined)).toBeUndefined()
    expect(resolveOpenErrorHandling(80001)).toBeUndefined()
    expect(resolveOpenErrorHandling(99999)).toBeUndefined()
  })

  it('默认分类与提示策略逐码符合设计口径', () => {
    const expected: Readonly<Record<number, { category: string; strategy: string }>> = {
      81101: { category: 'auth', strategy: 'toast' },
      81102: { category: 'auth', strategy: 'toast' },
      81103: { category: 'auth', strategy: 'toast' },
      81104: { category: 'auth', strategy: 'toast' },
      81105: { category: 'auth', strategy: 'toast' },
      81106: { category: 'permission', strategy: 'toast' },
      81107: { category: 'permission', strategy: 'toast' },
      81108: { category: 'validation', strategy: 'inline' },
      81109: { category: 'rate_limit', strategy: 'backoff' },
      81110: { category: 'rate_limit', strategy: 'backoff' },
      81111: { category: 'validation', strategy: 'inline' },
      81112: { category: 'validation', strategy: 'inline' },
      82101: { category: 'not_found', strategy: 'refresh' },
      82102: { category: 'conflict', strategy: 'refresh' },
      82103: { category: 'validation', strategy: 'inline' },
      82104: { category: 'validation', strategy: 'inline' },
      82105: { category: 'conflict', strategy: 'refresh' },
      82106: { category: 'not_found', strategy: 'refresh' },
      82107: { category: 'conflict', strategy: 'refresh' },
    }
    expect(Object.keys(OPEN_ERROR_HANDLINGS).map(Number).sort((a, b) => a - b)).toEqual(allCodes)
    for (const code of allCodes) {
      expect(resolveOpenErrorHandling(code)).toEqual({
        ...expected[code],
        i18nKey: `error.${code}`,
      })
    }
  })

  it('映射表与文案键单一来源一致', () => {
    for (const code of allCodes) {
      expect(OPEN_ERROR_HANDLINGS[code]?.i18nKey).toBe(resolveOpenErrorI18nKey(code))
    }
  })
})

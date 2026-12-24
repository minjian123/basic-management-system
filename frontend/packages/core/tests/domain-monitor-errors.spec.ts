import { describe, expect, it } from 'vitest'

import {
  MONITOR_ERROR_HANDLINGS,
  MONITOR_ERROR_I18N_KEYS,
  resolveMonitorErrorHandling,
  resolveMonitorErrorI18nKey,
} from '../src'

describe('系统监控与缓存管理错误码统一映射（93101~93108）', () => {
  const allCodes = [93101, 93102, 93103, 93104, 93105, 93106, 93107, 93108]

  it('统一文案键覆盖全部 8 个错误码', () => {
    expect(
      Object.keys(MONITOR_ERROR_I18N_KEYS)
        .map(Number)
        .sort((a, b) => a - b),
    ).toEqual(allCodes)
    for (const code of allCodes) {
      expect(resolveMonitorErrorI18nKey(code)).toBe(`error.${code}`)
    }
  })

  it('缺失或未登记错误码返回 undefined', () => {
    expect(resolveMonitorErrorI18nKey(undefined)).toBeUndefined()
    expect(resolveMonitorErrorI18nKey(93001)).toBeUndefined()
    expect(resolveMonitorErrorI18nKey(99999)).toBeUndefined()
    expect(resolveMonitorErrorHandling(undefined)).toBeUndefined()
    expect(resolveMonitorErrorHandling(93001)).toBeUndefined()
    expect(resolveMonitorErrorHandling(99999)).toBeUndefined()
  })

  it('默认分类与提示策略逐码符合设计口径', () => {
    const expected: Readonly<Record<number, { category: string; strategy: string }>> = {
      93101: { category: 'validation', strategy: 'inline' },
      93102: { category: 'validation', strategy: 'inline' },
      93103: { category: 'permission', strategy: 'toast' },
      93104: { category: 'service', strategy: 'backoff' },
      93105: { category: 'service', strategy: 'toast' },
      93106: { category: 'service', strategy: 'toast' },
      93107: { category: 'service', strategy: 'toast' },
      93108: { category: 'service', strategy: 'toast' },
    }
    expect(
      Object.keys(MONITOR_ERROR_HANDLINGS)
        .map(Number)
        .sort((a, b) => a - b),
    ).toEqual(allCodes)
    for (const code of allCodes) {
      expect(resolveMonitorErrorHandling(code)).toEqual({
        ...expected[code],
        i18nKey: `error.${code}`,
      })
    }
  })

  it('映射表与文案键单一来源一致', () => {
    for (const code of allCodes) {
      expect(MONITOR_ERROR_HANDLINGS[code]?.i18nKey).toBe(resolveMonitorErrorI18nKey(code))
    }
  })
})

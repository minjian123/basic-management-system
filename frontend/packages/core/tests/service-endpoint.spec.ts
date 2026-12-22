/**
 * 服务寻址契约用例（04-1-1 / Kiwi 2191；产品命名空间寻址 05-13 / Kiwi 2259；目录运行期化 07B 03_02）：
 * 服务键与产品键 / 前缀 / URL 组装与边界，含「未加载按形态放行、加载后按目录严格判定」两段口径。
 */
// kiwi_id: 2191
// kiwi_id: 2259
// kiwi_id: 2363

import { afterEach, describe, expect, it } from 'vitest'

import {
  BaseError,
  SERVICE_KEYS,
  applyCatalogSnapshot,
  isProductKey,
  isServiceKey,
  productDomain,
  productPrefix,
  productUrl,
  resetCatalog,
  servicePrefix,
  serviceUrl,
} from '../src'

/**
 * 注入最小目录（单产品 / 单服务）。
 *
 * @param productKey 产品键（缺省 `demo`）。
 * @param serviceKey 服务键（缺省 `platform`）。
 */
function applyMinimalCatalog(productKey = 'demo', serviceKey = 'platform'): void {
  applyCatalogSnapshot({
    products: [{ productKey, status: 'enabled' }],
    services: [{ serviceKey, serviceGroup: 'foundation', status: 'enabled' }],
    collaborations: [],
    warnings: [],
  })
}

afterEach(() => {
  resetCatalog()
})

describe('服务键与「域 → 服务前缀」映射（Kiwi 2191）', () => {
  it('编译期服务键基线为 11 个已启用平台服务且顺序与目录一致', () => {
    expect(SERVICE_KEYS).toEqual([
      'platform',
      'identity',
      'tenant',
      'file',
      'notification',
      'search',
      'ai',
      'report',
      'workflow',
      'open',
      'txn',
    ])
  })

  it('未加载目录：形态合法即放行（产品侧插件与单测可在目录就绪前取址）', () => {
    expect(isServiceKey('platform')).toBe(true)
    expect(isServiceKey('workflow')).toBe(true)
    expect(isServiceKey('Platform')).toBe(false)
    expect(isServiceKey('1platform')).toBe(false)
    expect(isServiceKey(1)).toBe(false)
    expect(isServiceKey(undefined)).toBe(false)
    expect(servicePrefix('workflow')).toBe('/api/workflow/v1')
  })

  it('已加载目录：目录内为真、目录外为假', () => {
    applyMinimalCatalog('demo', 'platform')
    expect(isServiceKey('platform')).toBe(true)
    expect(isServiceKey('workflow')).toBe(false)
  })

  it('servicePrefix 逐服务给出外部前缀', () => {
    for (const service of SERVICE_KEYS) {
      expect(servicePrefix(service)).toBe(`/api/${service}/v1`)
    }
  })

  it('已加载目录且服务未登记 → 抛参数段位错误', () => {
    applyMinimalCatalog('demo', 'platform')
    try {
      servicePrefix('workflow')
      throw new Error('should throw')
    } catch (error) {
      expect(error).toBeInstanceOf(BaseError)
      expect((error as BaseError).code).toBe(10001)
    }
  })
})

describe('serviceUrl 组装与路径归一（Kiwi 2191）', () => {
  it('空路径返回前缀本身', () => {
    expect(serviceUrl('platform')).toBe('/api/platform/v1')
    expect(serviceUrl('platform', '')).toBe('/api/platform/v1')
  })

  it('带 / 与不带 / 的首部斜杠等价', () => {
    expect(serviceUrl('file', '/files')).toBe('/api/file/v1/files')
    expect(serviceUrl('file', 'files')).toBe('/api/file/v1/files')
  })

  it('折叠重复斜杠', () => {
    expect(serviceUrl('file', '//files//uploads')).toBe('/api/file/v1/files/uploads')
  })

  it('保留查询串与深层路径', () => {
    expect(serviceUrl('search', '/search/global?q=a&page=1')).toBe('/api/search/v1/search/global?q=a&page=1')
  })
})

describe('产品命名空间寻址（05-13 · Kiwi 2259）', () => {
  it('产品键判定：未加载按形态、加载后按目录（不再维护手写清单）', () => {
    expect(isProductKey('demo')).toBe(true)
    expect(isProductKey('Demo')).toBe(false)
    expect(isProductKey('demo_x')).toBe(false)
    expect(isProductKey(1)).toBe(false)
    expect(isProductKey(undefined)).toBe(false)

    applyMinimalCatalog('demo')
    expect(isProductKey('demo')).toBe(true)
    expect(isProductKey('biz')).toBe(false)
  })

  it('productPrefix / productUrl 按「产品键 + 域 + 路径」组装', () => {
    expect(productPrefix('demo', 'mdm')).toBe('/api/demo/v1/mdm')
    expect(productUrl('demo', 'mdm')).toBe('/api/demo/v1/mdm')
    expect(productUrl('demo', 'mdm', '/posts')).toBe('/api/demo/v1/mdm/posts')
    expect(productUrl('demo', 'mdm', 'posts')).toBe('/api/demo/v1/mdm/posts')
  })

  it('域段归一（首尾斜杠 / 空白）与路径归一与服务通道同口径', () => {
    expect(productDomain('/mdm/')).toBe('mdm')
    expect(productUrl('demo', ' /mdm/ ', '//data-source//dept-tree')).toBe('/api/demo/v1/mdm/data-source/dept-tree')
  })

  it('保留查询串与深层路径', () => {
    expect(productUrl('demo', 'mdm', 'posts?deptId=1&page=2')).toBe('/api/demo/v1/mdm/posts?deptId=1&page=2')
  })

  it('已加载目录且产品未登记 / 非法或缺失域段 → 抛参数段位错误', () => {
    applyMinimalCatalog('demo')
    const calls = [
      () => productPrefix('biz', 'mdm'),
      () => productPrefix('demo', ''),
      () => productPrefix('demo', 'MDM'),
      () => productPrefix('demo', '1org'),
      () => productUrl('demo', 'mdm/x'),
    ]
    for (const call of calls) {
      try {
        call()
        throw new Error('should throw')
      } catch (error) {
        expect(error).toBeInstanceOf(BaseError)
        expect((error as BaseError).code).toBe(10001)
      }
    }
  })

  it('平台服务寻址零变化（清单不含产品域，产品键不进入服务清单）', () => {
    expect((SERVICE_KEYS as readonly string[]).includes('mdm')).toBe(false)
    expect(serviceUrl('platform', '/tenants')).toBe('/api/platform/v1/tenants')
  })
})

/**
 * 共享导出探测守卫（缺陷修复 · Kiwi **3527**）。
 *
 * 覆盖 `frontend/scripts/shared-export-guard.mjs`：
 *   1. 真实共享面（`shared-dependencies.json`）逐包都能解析到 ESM 入口且含命名导出——依赖态完整时
 *      构建一定不会出现「共享代理空导出」（CI #2102 的 1717 条 `MISSING_EXPORT` 根因）；
 *   2. 夹具场景：入口缺失 / 零命名导出必须抛出**指名到包**的错误（替代静默失败）；
 *   3. `export * from` 递归展开与 `export { a as b }` 别名归一。
 */
import { mkdirSync, mkdtempSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

import { describe, expect, it } from 'vitest'

import { assertRemoteSharedExports, scanNamedExports } from '../../../scripts/shared-export-guard.mjs'
import { loadSharedDependencies } from '../../../scripts/shared-deps.mjs'

/** 宿主工程目录（依赖解析起点：`apps/desktop`；vitest 以包目录为 cwd，`import.meta.url` 在转换后非 file:）。 */
const desktopDir = process.cwd()

/**
 * 构造一个临时模块工程夹具（`node_modules/<包名>` 下放清单与源码）。
 *
 * @param packageName 夹具包名。
 * @param manifest 包清单内容（`exports` 必填）。
 * @param files 包内文件（相对包目录 → 内容）。
 * @returns 模块工程目录。
 */
function makeFixture(packageName: string, manifest: object, files: Record<string, string>): string {
  const root = mkdtempSync(join(tmpdir(), 'mf-shared-guard-'))
  writeFileSync(join(root, 'package.json'), JSON.stringify({ name: 'fixture-module', private: true }))
  const packageDir = join(root, 'node_modules', packageName)
  mkdirSync(packageDir, { recursive: true })
  writeFileSync(join(packageDir, 'package.json'), JSON.stringify({ name: packageName, version: '1.0.0', ...manifest }))
  for (const [relative, content] of Object.entries(files)) {
    const target = join(packageDir, relative)
    mkdirSync(join(target, '..'), { recursive: true })
    writeFileSync(target, content)
  }
  return root
}

describe('共享导出探测守卫', () => {
  it('真实共享面逐包解析到 ESM 入口且含命名导出', () => {
    const sharedNames = Object.keys(loadSharedDependencies({ role: 'remote' }).shared)
    expect(sharedNames.length).toBeGreaterThan(0)
    const report = assertRemoteSharedExports(desktopDir, sharedNames)
    expect(report.map((item) => item.name)).toEqual(sharedNames)
    for (const item of report) {
      expect(item.entry.length).toBeGreaterThan(0)
      expect(item.exports).toBeGreaterThan(0)
    }
  })

  it('入口缺失时抛出指名到包的错误并给处置提示', () => {
    const root = makeFixture('fixture-missing', { exports: { '.': './index.js' } }, {})
    expect(() => assertRemoteSharedExports(root, ['fixture-missing'])).toThrowError(/fixture-missing/u)
    expect(() => assertRemoteSharedExports(root, ['fixture-missing'])).toThrowError(/重装依赖/u)
  })

  it('零命名导出时抛出指名到包与入口的错误', () => {
    const root = makeFixture('fixture-zero', { exports: { '.': './index.js' } }, { 'index.js': 'export default {}' })
    expect(() => assertRemoteSharedExports(root, ['fixture-zero'])).toThrowError(/未检测到命名导出/u)
    expect(() => assertRemoteSharedExports(root, ['fixture-zero'])).toThrowError(/fixture-zero/u)
  })

  it('export * from 递归补齐命名导出（含相对入口）', () => {
    const root = makeFixture(
      'fixture-star',
      { exports: { '.': './index.js' } },
      { 'index.js': "export * from './inner.js'", 'inner.js': 'export const fromInner = 1' },
    )
    const report = assertRemoteSharedExports(root, ['fixture-star'])
    expect(report[0]).toMatchObject({ name: 'fixture-star', exports: 1 })
  })

  it('别名导出按导出名归一，重复名只记一次', () => {
    const names = scanNamedExports('export { localName as publicName, plain, plain }')
    expect(names).toEqual(['publicName', 'plain'])
  })
})

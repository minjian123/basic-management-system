/** `shared-export-guard.mjs` 的类型声明（构建配置与前端用例共用）。 */

/** 单个共享包的探测结果。 */
export interface SharedExportReport {
  /** 包名。 */
  name: string
  /** ESM 入口绝对路径。 */
  entry: string
  /** 探测到的命名导出数量。 */
  exports: number
}

/**
 * 解析包名对应的 ESM 入口绝对路径。
 *
 * @param name 包名（可含子路径）。
 * @param fromFile 解析起点文件（通常为工程 `package.json` 的绝对路径）。
 * @returns 入口绝对路径；解析不到或文件不存在返回 `undefined`。
 */
export function resolveEsmEntry(name: string, fromFile: string): string | undefined

/**
 * 扫描源码文本中的命名导出。
 *
 * @param source 源码文本。
 * @returns 导出名清单。
 */
export function scanNamedExports(source: string): string[]

/**
 * 断言模块工程的共享依赖均可解析到 ESM 入口且含命名导出。
 *
 * @param moduleDir 模块工程目录。
 * @param sharedNames 共享包名清单。
 * @returns 逐包探测结果。
 * @throws Error 任一包入口不可达或零命名导出。
 */
export function assertRemoteSharedExports(moduleDir: string, sharedNames: string[]): SharedExportReport[]

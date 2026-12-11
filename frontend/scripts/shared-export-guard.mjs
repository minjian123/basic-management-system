/**
 * 共享依赖「命名导出探测」构建期守卫（缺陷修复，Kiwi 3527）。
 *
 * 背景：模块工程以 `import: false` 消费共享依赖（02_02 口径：不打包本地回退副本），MF 插件会在
 * 构建期为这些包生成虚拟共享代理，其命名导出来自**构建期探测**。实测（CI #2102）：当依赖态不完整
 * （入口文件读不到 / 包未被解出）时，探测静默返回空导出，构建以 1717 条 `MISSING_EXPORT` 收场，
 * 日志里既没有包名也没有原因；同一提交重试即恢复（#2101 绿、#2102 红、重试绿）。
 *
 * 本守卫把「静默返回空」变成**一条指名道姓的构建期错误**：逐包解析 ESM 入口、递归展开
 * `export * from`，零命名导出或入口不可达即抛出，并给出处置提示。它**不改变共享声明语义**
 * （`import: false` + `strictVersion` + 告警抑制仍按 02_02 既定口径）。
 */
import { existsSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, isAbsolute, resolve } from "node:path";

/** 解析入口时优先匹配的导出条件（与 MF 插件缺省条件同序：浏览器构建优先 ESM）。 */
const EXPORT_CONDITIONS = ["browser", "import", "module", "default"];

/** `export * from` 递归展开的最大深度（防循环 / 深链；超出即按已收集结果返回）。 */
const MAX_STAR_DEPTH = 16;

/**
 * 从 `exports` 字段中按条件挑出入口路径。
 *
 * @param field `package.json` 的 `exports`（字符串 / 条件对象 / 子路径对象均支持）。
 * @param conditions 条件名（按优先级）。
 * @returns 入口相对路径（未命中返回 undefined）。
 */
function pickExportPath(field, conditions) {
  if (typeof field === "string") return field;
  if (!field || typeof field !== "object") return undefined;
  const root = field["."] ?? field;
  if (typeof root === "string") return root;
  if (!root || typeof root !== "object") return undefined;
  for (const condition of conditions) {
    const value = root[condition];
    if (typeof value === "string") return value;
    const nested = pickExportPath(value, conditions);
    if (nested) return nested;
  }
  return undefined;
}

/**
 * 定位包的 `package.json` 绝对路径。
 *
 * 先走 Node 解析（尊重 `exports`），失败再按 `node_modules` 逐级向上找——工作区包常只导出 `.`
 * 而不导出 `./package.json`（`@bms/core` 实测），`require.resolve('<包>/package.json')` 会直接报错。
 *
 * @param name 包名（可含子路径）。
 * @param fromFile 解析起点文件。
 * @returns 清单绝对路径（找不到返回 undefined）。
 */
function findPackageJson(name, fromFile) {
  const requireFrom = createRequire(
    isAbsolute(fromFile) ? fromFile : resolve(fromFile),
  );
  try {
    return requireFrom.resolve(`${name}/package.json`);
  } catch {
    // 回退：按 node_modules 逐级向上查找包目录
  }
  const segments = name.split("/");
  const packagePath = segments.slice(0, name.startsWith("@") ? 2 : 1).join("/");
  let dir = dirname(isAbsolute(fromFile) ? fromFile : resolve(fromFile));
  for (let depth = 0; depth < 12; depth += 1) {
    const candidate = resolve(dir, "node_modules", packagePath, "package.json");
    if (existsSync(candidate)) return candidate;
    const parent = dirname(dir);
    if (parent === dir) break;
    dir = parent;
  }
  return undefined;
}

/**
 * 解析包名对应的 ESM 入口绝对路径（按 `exports` 条件，缺省回退 `module` / `main`）。
 *
 * @param name 包名（可含子路径）。
 * @param fromFile 解析起点文件（通常是工程的 `package.json` 绝对路径）。
 * @returns 入口绝对路径（解析不到 / 文件不存在返回 undefined）。
 */
export function resolveEsmEntry(name, fromFile) {
  const packageJsonPath = findPackageJson(name, fromFile);
  if (!packageJsonPath) return undefined;
  let manifest;
  try {
    manifest = JSON.parse(readFileSync(packageJsonPath, "utf8"));
  } catch {
    return undefined;
  }
  const target =
    pickExportPath(manifest.exports, EXPORT_CONDITIONS) ??
    manifest.module ??
    manifest.main;
  if (typeof target !== "string") return undefined;
  const entry = resolve(dirname(packageJsonPath), target);
  return existsSync(entry) ? entry : undefined;
}

/**
 * 从源码文本里扫描命名的导出（正则口径，覆盖 `export {}` / `export const|let|var|function|class`）。
 *
 * @param source 源码文本。
 * @returns 导出名清单（去重保序；`export * from` 由 {@link scanEntry} 递归补齐）。
 */
export function scanNamedExports(source) {
  const names = [];
  const seen = new Set();
  const push = (name) => {
    const trimmed = String(name ?? "").trim();
    if (!trimmed || seen.has(trimmed)) return;
    seen.add(trimmed);
    names.push(trimmed);
  };
  for (const match of source.matchAll(/export\s*\{([^}]*)\}/gu)) {
    for (const raw of match[1].split(",")) {
      const specifier = raw.trim().replace(/^type\s+/u, "");
      if (!specifier) continue;
      const parts = specifier.split(/\s+as\s+/u);
      push(parts[1] ?? parts[0]);
    }
  }
  for (const match of source.matchAll(
    /export\s+(?:async\s+)?(?:const|let|var|function|class)\s+([A-Za-z_$][\w$]*)/gu,
  )) {
    push(match[1]);
  }
  return names;
}

/**
 * 递归扫描入口文件的命名导出（跟随 `export * from`，带深度与去重保护）。
 *
 * @param entry 入口绝对路径。
 * @param visited 已访问文件（防循环）。
 * @param depth 当前深度。
 * @returns 导出名清单。
 */
function scanEntry(entry, visited = new Set(), depth = 0) {
  if (!entry || visited.has(entry) || depth > MAX_STAR_DEPTH) return [];
  visited.add(entry);
  let source;
  try {
    source = readFileSync(entry, "utf8");
  } catch {
    return [];
  }
  const names = scanNamedExports(source);
  for (const match of source.matchAll(
    /export\s*\*\s*from\s*['"]([^'"]+)['"]/gu,
  )) {
    names.push(
      ...scanEntry(resolveSpecifier(match[1], entry), visited, depth + 1),
    );
  }
  visited.delete(entry);
  return names;
}

/**
 * 解析 `export * from` 的目标（相对路径按当前文件目录，裸包名按包 `exports` 条件）。
 *
 * @param specifier 模块说明符。
 * @param fromFile 当前文件绝对路径。
 * @returns 目标文件绝对路径（解析不到返回 undefined）。
 */
function resolveSpecifier(specifier, fromFile) {
  if (specifier.startsWith(".") || specifier.startsWith("/")) {
    const target = resolve(dirname(fromFile), specifier);
    return existsSync(target) ? target : undefined;
  }
  return resolveEsmEntry(specifier, fromFile);
}

/**
 * 断言模块工程的全部共享依赖都能解析到 ESM 入口且含命名导出（构建期守卫）。
 *
 * @param moduleDir 模块工程目录（其 `package.json` 作为解析起点）。
 * @param sharedNames 共享包名清单（`shared-dependencies.json` 的 `shared` 键）。
 * @returns 逐包探测结果（`{ name, entry, exports }`），供用例断言。
 * @throws Error 任一包入口不可达或零命名导出（错误文案含包名、入口与处置提示）。
 */
export function assertRemoteSharedExports(moduleDir, sharedNames) {
  const fromFile = resolve(moduleDir, "package.json");
  const report = [];
  const problems = [];
  for (const name of sharedNames) {
    const entry = resolveEsmEntry(name, fromFile);
    if (!entry) {
      problems.push(
        `${name}：解析不到 ESM 入口——依赖态不完整；先重装依赖（pnpm install --frozen-lockfile）再构建，禁止手工改共享声明绕开`,
      );
      continue;
    }
    const names = scanEntry(entry);
    if (names.length === 0) {
      problems.push(
        `${name}：入口 ${entry} 未检测到命名导出——疑包体不完整或非 ESM 形态；重装依赖后复跑，仍失败则升级共享声明评审`,
      );
      continue;
    }
    report.push({ name, entry, exports: names.length });
  }
  if (problems.length > 0) {
    throw new Error(
      `共享导出探测守卫未通过（import:false 共享代理会产出空导出）：\n- ${problems.join("\n- ")}`,
    );
  }
  return report;
}

/**
 * 工作流 HTTP 适配器共享基础设施：端点 / 请求头选项、统一响应信封解包与工作流错误对象。
 *
 * - 沿用 09_01 能力源适配器范式（原生 `fetch` + `endpoint` / `headers` 选项，可注入 fetch 测试）；
 * - 保留业务码与 `data` 明细，抛出 `WorkflowHttpError` 供核心按错误码处置与元素定位；
 * - 不依赖宿主请求层（Axios）与 `@/` 别名，核心与组件包不感知 HTTP。
 */

import { BaseError } from '@bms/core'

/** 工作流适配器选项。 */
export interface WorkflowHttpOptions {
  /** 端点前缀（缺省 `/api/v1`）。 */
  endpoint?: string
  /** 请求头（含鉴权，由宿主注入；函数形式动态取值）。 */
  headers?: Record<string, string> | (() => Record<string, string>)
  /** fetch 实现（缺省 `globalThis.fetch`，测试可注入桩）。 */
  fetch?: typeof fetch
}

/** 工作流错误明细（后端 `60006` 的 `errors` 项）。 */
export interface WorkflowErrorDetail {
  /** 稳定错误码（大写蛇形机器码，可选）。 */
  code?: string
  /** 中文可读文案。 */
  message: string
  /** 元素标识（可定位时给出）。 */
  elementId?: string
  /** 元素类型（可选）。 */
  elementType?: string
  /** 出错属性名（可选）。 */
  property?: string
}

/** 工作流 HTTP 错误附加选项。 */
export interface WorkflowHttpErrorOptions {
  /** 原始业务数据体。 */
  data?: unknown
  /** 业务原因细分（如 `validation_failed`）。 */
  reason?: string
  /** 首个可定位元素标识。 */
  elementId?: string
  /** 全部错误明细。 */
  errors?: WorkflowErrorDetail[]
}

/** 工作流 HTTP 错误（携带业务码、原始数据与元素级明细）。 */
export class WorkflowHttpError extends BaseError {
  /** 原始业务数据体。 */
  readonly data: unknown
  /** 业务原因细分。 */
  readonly reason: string | undefined
  /** 首个可定位元素标识。 */
  readonly elementId: string | undefined
  /** 全部错误明细。 */
  readonly errors: WorkflowErrorDetail[]

  constructor(code: number, message: string, options: WorkflowHttpErrorOptions = {}) {
    super(code, message, { userMessage: message })
    this.name = 'WorkflowHttpError'
    this.data = options.data
    this.reason = options.reason
    this.elementId = options.elementId
    this.errors = options.errors ?? []
  }
}

/** 工作流请求入参。 */
export interface WorkflowHttpRequestOptions {
  /** 查询参数（GET 用；空串 / `null` / `undefined` 跳过）。 */
  query?: Record<string, unknown>
  /** 请求体（POST 用；`undefined` 不发请求体）。 */
  body?: unknown
  /** 幂等键（写入 `Idempotency-Key` 请求头）。 */
  idempotencyKey?: string
}

/** 工作流 HTTP 客户端。 */
export interface WorkflowHttpClient {
  /**
   * 发起请求并解包统一响应。
   *
   * @param method 方法（GET / POST）。
   * @param path 子路径（相对端点前缀）。
   * @param options 请求选项。
   * @returns 业务数据体。
   */
  request<T>(method: 'GET' | 'POST', path: string, options?: WorkflowHttpRequestOptions): Promise<T>
}

/**
 * 读取对象形态（非对象 / 数组 / `null` 返回 `undefined`）。
 *
 * @param value 原始值。
 * @returns 普通对象或 `undefined`。
 */
export function asWorkflowRecord(value: unknown): Record<string, unknown> | undefined {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    return undefined
  }
  return value as Record<string, unknown>
}

/**
 * 读取字符串（非字符串回落缺省值）。
 *
 * @param value 原始值。
 * @param fallback 缺省值（缺省空串）。
 * @returns 字符串。
 */
export function asText(value: unknown, fallback = ''): string {
  return typeof value === 'string' ? value : fallback
}

/**
 * 读取非空字符串（空串 / 非字符串返回 `undefined`）。
 *
 * @param value 原始值。
 * @returns 非空字符串或 `undefined`。
 */
export function asOptionalText(value: unknown): string | undefined {
  return typeof value === 'string' && value !== '' ? value : undefined
}

/**
 * 读取有限数值（非法回落缺省值）。
 *
 * @param value 原始值。
 * @param fallback 缺省值（缺省 0）。
 * @returns 数值。
 */
export function asNumber(value: unknown, fallback = 0): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : fallback
}

/**
 * 读取请求头（函数形式动态取，对象形式直接展开）。
 *
 * @param headers 请求头选项。
 * @returns 请求头对象。
 */
function resolveHeaders(headers: WorkflowHttpOptions['headers']): Record<string, string> {
  if (typeof headers === 'function') {
    return headers()
  }
  return headers ?? {}
}

/**
 * 规整后端错误明细数组（过滤非法项）。
 *
 * @param raw 原始数组。
 * @returns 错误明细列表。
 */
function readErrorDetails(raw: unknown): WorkflowErrorDetail[] {
  if (!Array.isArray(raw)) {
    return []
  }
  const details: WorkflowErrorDetail[] = []
  for (const item of raw) {
    const record = asWorkflowRecord(item)
    if (record === undefined) {
      continue
    }
    const message = asText(record.message)
    if (message === '') {
      continue
    }
    const detail: WorkflowErrorDetail = { message }
    const code = asOptionalText(record.code)
    if (code !== undefined) {
      detail.code = code
    }
    const elementId = asOptionalText(record.elementId)
    if (elementId !== undefined) {
      detail.elementId = elementId
    }
    const elementType = asOptionalText(record.elementType)
    if (elementType !== undefined) {
      detail.elementType = elementType
    }
    const property = asOptionalText(record.property)
    if (property !== undefined) {
      detail.property = property
    }
    details.push(detail)
  }
  return details
}

/**
 * 规整端点前缀（去尾部斜杠）。
 *
 * @param endpoint 端点前缀。
 * @returns 归一后的端点前缀。
 */
function normalizeEndpoint(endpoint: string | undefined): string {
  return (endpoint ?? '/api/v1').replace(/\/+$/, '')
}

/**
 * 解包统一响应信封（业务码非 0 抛 `WorkflowHttpError`，HTTP 失败抛传输错误）。
 *
 * @param payload 原始响应体。
 * @param statusOk HTTP 是否成功。
 * @returns 业务数据。
 */
function unwrapEnvelope(payload: unknown, statusOk: boolean): unknown {
  const envelope = asWorkflowRecord(payload)
  const code = typeof envelope?.code === 'number' ? envelope.code : undefined
  const message = asText(envelope?.message)
  if (code !== undefined && code !== 0 && code !== 200) {
    const data = envelope?.data
    const dataRecord = asWorkflowRecord(data)
    const errors = readErrorDetails(dataRecord?.errors)
    const topElementId =
      asOptionalText(dataRecord?.elementId) ?? errors.find((item) => item.elementId !== undefined)?.elementId
    throw new WorkflowHttpError(code, message !== '' ? message : `工作流操作失败（${code}）`, {
      data,
      elementId: topElementId,
      errors,
      reason: asOptionalText(dataRecord?.reason),
    })
  }
  if (!statusOk) {
    throw new WorkflowHttpError(10001, message !== '' ? message : '工作流服务不可用', { data: envelope?.data })
  }
  return envelope !== undefined && code !== undefined ? envelope.data : payload
}

/**
 * 创建工作流 HTTP 客户端。
 *
 * @param options 适配器选项。
 * @returns 客户端实例。
 */
export function createWorkflowHttpClient(options: WorkflowHttpOptions = {}): WorkflowHttpClient {
  const endpoint = normalizeEndpoint(options.endpoint)

  return {
    async request<T>(
      method: 'GET' | 'POST',
      path: string,
      requestOptions: WorkflowHttpRequestOptions = {},
    ): Promise<T> {
      const fetchFn = options.fetch ?? globalThis.fetch
      if (typeof fetchFn !== 'function') {
        throw new WorkflowHttpError(10001, '工作流服务不可用')
      }
      const headers: Record<string, string> = { ...resolveHeaders(options.headers) }
      let url = `${endpoint}${path}`
      const init: RequestInit = { method, headers }
      if (method === 'GET') {
        const search = new URLSearchParams()
        for (const [key, value] of Object.entries(requestOptions.query ?? {})) {
          if (value === undefined || value === null || value === '') {
            continue
          }
          search.set(key, String(value))
        }
        if (search.size > 0) {
          url = `${url}?${search.toString()}`
        }
      } else {
        if (requestOptions.idempotencyKey !== undefined && requestOptions.idempotencyKey !== '') {
          headers['Idempotency-Key'] = requestOptions.idempotencyKey
        }
        if (requestOptions.body !== undefined) {
          headers['Content-Type'] = 'application/json'
          init.body = JSON.stringify(requestOptions.body)
        }
      }
      let response: Response
      try {
        response = await fetchFn(url, init)
      } catch {
        throw new WorkflowHttpError(10001, '工作流服务不可用')
      }
      let payload: unknown
      try {
        payload = await response.json()
      } catch {
        payload = undefined
      }
      return unwrapEnvelope(payload, response.ok) as T
    },
  }
}

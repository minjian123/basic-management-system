/**
 * 流程建模器 HTTP 适配器：把后端 `/api/v1/wf/processes*` 接到 `ModelerJobs` 注入面。
 *
 * - 取定义（含 `definition_version` 历史只读）、版本历史清单、保存草稿、发布版本；
 * - 保存 / 发布统一携带 `Idempotency-Key`；`60006` 错误保留 `elementId` 与完整 `errors` 明细；
 * - `validate` 不注入（公开契约无只读 BPMN 校验端点，校验按钮仅前端结构校验，保存 / 发布由后端权威校验）；
 * - 处理器清单 / 变量提示数据通路随 06_02 接入，本适配器仅预留共享 HTTP 基础设施。
 */

import type {
  ModelerDefinitionInput,
  ModelerDeployHandler,
  ModelerJobs,
  ModelerLoadHandler,
  ModelerSaveHandler,
  ModelerSubmitResult,
} from '@bms/core'

import {
  asNumber,
  asOptionalText,
  asText,
  asWorkflowRecord,
  createWorkflowHttpClient,
  type WorkflowHttpOptions,
} from './workflowHttp'

/** 版本历史项（供组件 `historyVersions` Prop 使用）。 */
export interface ModelerHistoryVersion {
  /** 版本号。 */
  version: number
  /** 状态（后端 `offline` 归为已发布 / 只读展示）。 */
  status: 'draft' | 'published'
  /** 创建时间。 */
  createdAt?: string
  /** 发布时间。 */
  publishedAt?: string
}

/** 建模器 HTTP 处理函数集（在 `ModelerJobs` 基础上增加版本历史清单取数）。 */
export interface HttpProcessModelerJobs extends ModelerJobs {
  /** 取定义（含版本与 XML）。 */
  loadDefinition: ModelerLoadHandler
  /** 保存草稿。 */
  saveDraft: ModelerSaveHandler
  /** 发布版本。 */
  deploy: ModelerDeployHandler
  /** 取流程全部版本摘要（只读，按后端倒序）。 */
  loadVersions(definitionKey: string): Promise<ModelerHistoryVersion[]>
}

/**
 * 映射定义状态（`draft` 原样，其余归 `published`）。
 *
 * @param value 原始状态。
 * @returns 归一状态。
 */
function mapDefinitionStatus(value: unknown): 'draft' | 'published' {
  return value === 'draft' ? 'draft' : 'published'
}

/**
 * 映射流程定义详情到装载输入。
 *
 * @param raw 响应数据体。
 * @returns 定义装载输入。
 */
export function mapDefinitionDetail(raw: unknown): ModelerDefinitionInput {
  const data = asWorkflowRecord(raw) ?? {}
  return {
    definitionKey: asText(data.definition_key),
    name: asText(data.name),
    version: asNumber(data.definition_version),
    xml: asText(data.bpmn_xml),
    status: mapDefinitionStatus(data.status),
  }
}

/**
 * 映射版本摘要项。
 *
 * @param raw 原始项。
 * @returns 版本历史项。
 */
export function mapDefinitionVersionItem(raw: unknown): ModelerHistoryVersion {
  const data = asWorkflowRecord(raw) ?? {}
  const item: ModelerHistoryVersion = {
    version: asNumber(data.definition_version),
    status: mapDefinitionStatus(data.status),
  }
  const createdAt = asOptionalText(data.created_at)
  if (createdAt !== undefined) {
    item.createdAt = createdAt
  }
  const publishedAt = asOptionalText(data.published_at)
  if (publishedAt !== undefined) {
    item.publishedAt = publishedAt
  }
  return item
}

/**
 * 映射保存 / 发布响应到提交结果。
 *
 * @param raw 响应数据体。
 * @returns 提交结果。
 */
function mapSubmitResult(raw: unknown): ModelerSubmitResult {
  const detail = asWorkflowRecord(raw) ?? {}
  return {
    version: asNumber(detail.definition_version),
    definitionKey: asOptionalText(detail.definition_key),
  }
}

/**
 * 创建流程建模器 HTTP 处理函数集。
 *
 * @param options 适配器选项。
 * @returns 处理函数集（含 `loadVersions`）。
 */
export function createHttpProcessModelerJobs(options: WorkflowHttpOptions = {}): HttpProcessModelerJobs {
  const http = createWorkflowHttpClient(options)
  return {
    loadDefinition: async ({ definitionKey, version }): Promise<ModelerDefinitionInput> => {
      const query: Record<string, unknown> = version === undefined ? {} : { definition_version: version }
      const raw = await http.request<unknown>('GET', `/wf/processes/${encodeURIComponent(definitionKey)}`, { query })
      return mapDefinitionDetail(raw)
    },
    saveDraft: async ({ definitionKey, name, xml, idempotencyKey }): Promise<ModelerSubmitResult> => {
      const body: Record<string, unknown> = { definition_key: definitionKey, bpmn_xml: xml }
      if (name !== '') {
        body.name = name
      }
      const raw = await http.request<unknown>('POST', '/wf/processes', { body, idempotencyKey })
      return mapSubmitResult(raw)
    },
    deploy: async ({ definitionKey, idempotencyKey }): Promise<ModelerSubmitResult> => {
      const raw = await http.request<unknown>('POST', `/wf/processes/${encodeURIComponent(definitionKey)}/deploy`, {
        idempotencyKey,
      })
      return mapSubmitResult(raw)
    },
    loadVersions: async (definitionKey): Promise<ModelerHistoryVersion[]> => {
      const raw = await http.request<unknown>('GET', `/wf/processes/${encodeURIComponent(definitionKey)}/versions`)
      const list = Array.isArray(raw) ? raw : []
      return list.map((item) => mapDefinitionVersionItem(item))
    },
  }
}

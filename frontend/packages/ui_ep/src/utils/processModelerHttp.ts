/**
 * 流程建模器 HTTP 适配器：把后端 `/api/v1/wf/processes*`、服务任务处理器清单与表达式校验 / 上下文接口
 * 接到 `ModelerJobs` 注入面。
 *
 * - 取定义（含 `definition_version` 历史只读）、版本历史清单、保存草稿、发布版本；
 * - 保存 / 发布统一携带 `Idempotency-Key`；`60006` 错误保留 `elementId` 与完整 `errors` 明细；
 * - 服务任务处理器清单（`GET /wf/service-task-handlers`）、表达式上下文（`POST /wf/expressions/context`）、
 *   表达式校验（`POST /wf/expressions/validate`）三只只读数据通路复用共享 `workflowHttp` 基础设施；
 * - `validate`（引擎预解析）仍不注入（公开契约无只读 BPMN 校验端点，校验按钮跑前端全量结构校验，
 *   保存 / 发布由后端权威校验）。
 */

import type {
  ModelerDefinitionInput,
  ModelerDeployHandler,
  ModelerExpressionContext,
  ModelerExpressionContextHandler,
  ModelerExpressionFunction,
  ModelerExpressionIssue,
  ModelerExpressionKind,
  ModelerExpressionLimits,
  ModelerExpressionValidation,
  ModelerExpressionVariable,
  ModelerJobs,
  ModelerLoadHandler,
  ModelerSaveHandler,
  ModelerServiceTaskField,
  ModelerServiceTaskHandler,
  ModelerServiceTaskHandlersHandler,
  ModelerSubmitResult,
  ModelerValidateExpressionHandler,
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

/** 建模器 HTTP 处理函数集（在 `ModelerJobs` 基础上增加版本历史清单与三只只读扩展数据通路）。 */
export interface HttpProcessModelerJobs extends ModelerJobs {
  /** 取定义（含版本与 XML）。 */
  loadDefinition: ModelerLoadHandler
  /** 保存草稿。 */
  saveDraft: ModelerSaveHandler
  /** 发布版本。 */
  deploy: ModelerDeployHandler
  /** 取流程全部版本摘要（只读，按后端倒序）。 */
  loadVersions(definitionKey: string): Promise<ModelerHistoryVersion[]>
  /** 取服务任务处理器清单（只读）。 */
  loadServiceTaskHandlers: ModelerServiceTaskHandlersHandler
  /** 取表达式上下文目录（只读）。 */
  loadExpressionContext: ModelerExpressionContextHandler
  /** 校验表达式（只读）。 */
  validateExpression: ModelerValidateExpressionHandler
}

/** 表达式上下文请求输入。 */
export interface ExpressionContextRequestInput {
  /** 当前草稿 XML。 */
  xml?: string
  /** 定义标识。 */
  definitionKey?: string
  /** 版本号。 */
  version?: number
}

/** 表达式校验请求输入。 */
export interface ExpressionValidateRequestInput extends ExpressionContextRequestInput {
  /** 表达式 / 脚本正文。 */
  expression: string
  /** 表达式类型。 */
  kind: ModelerExpressionKind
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
 * 映射服务任务处理器字段契约项。
 *
 * @param raw 原始字段项。
 * @returns 字段契约项。
 */
export function mapServiceTaskField(raw: unknown): ModelerServiceTaskField {
  const data = asWorkflowRecord(raw) ?? {}
  return {
    name: asText(data.name),
    type: asText(data.type, 'any'),
    required: data.required === true,
    description: asText(data.description),
  }
}

/**
 * 映射服务任务处理器描述符项。
 *
 * @param raw 原始处理器项。
 * @returns 处理器描述符。
 */
export function mapServiceTaskHandlerItem(raw: unknown): ModelerServiceTaskHandler {
  const data = asWorkflowRecord(raw) ?? {}
  const implementation = data.implementation === 'capability' ? 'capability' : 'in_process'
  const inputFields = Array.isArray(data.input_fields) ? data.input_fields.map((item) => mapServiceTaskField(item)) : []
  const outputFields = Array.isArray(data.output_fields) ? data.output_fields.map((item) => mapServiceTaskField(item)) : []
  const sensitiveInputFields = Array.isArray(data.sensitive_input_fields)
    ? data.sensitive_input_fields.filter((item): item is string => typeof item === 'string')
    : []
  const handler: ModelerServiceTaskHandler = {
    handlerKey: asText(data.handler_key),
    name: asText(data.name),
    description: asText(data.description),
    implementation,
    inputFields,
    outputFields,
    timeoutSeconds: asNumber(data.timeout_seconds, 5),
    errorPolicy: asText(data.error_policy, 'fail'),
    maxRetries: asNumber(data.max_retries, 0),
    retryBackoffSeconds: asNumber(data.retry_backoff_seconds, 0),
    rateLimitPerMinute: asNumber(data.rate_limit_per_minute, 0),
    sensitiveInputFields,
  }
  const capabilityName = asOptionalText(data.capability_name)
  if (capabilityName !== undefined) {
    handler.capabilityName = capabilityName
  }
  const requiredPermission = asOptionalText(data.required_permission)
  if (requiredPermission !== undefined) {
    handler.requiredPermission = requiredPermission
  }
  return handler
}

/**
 * 映射处理器清单响应到处理器描述符数组。
 *
 * @param raw 响应数据体（`{ handlers, total }`）。
 * @returns 处理器清单。
 */
export function mapServiceTaskHandlerList(raw: unknown): ModelerServiceTaskHandler[] {
  const data = asWorkflowRecord(raw)
  const list = Array.isArray(data?.handlers) ? data.handlers : []
  return list.map((item) => mapServiceTaskHandlerItem(item))
}

/**
 * 映射表达式变量提示项。
 *
 * @param raw 原始项。
 * @returns 变量提示项。
 */
export function mapExpressionVariable(raw: unknown): ModelerExpressionVariable {
  const data = asWorkflowRecord(raw) ?? {}
  const source = data.source === 'context' || data.source === 'form' ? data.source : 'declared'
  return {
    name: asText(data.name),
    type: asText(data.type, 'any'),
    source,
    readonly: data.readonly === true,
  }
}

/**
 * 映射表达式白名单函数项。
 *
 * @param raw 原始项。
 * @returns 函数项。
 */
export function mapExpressionFunction(raw: unknown): ModelerExpressionFunction {
  const data = asWorkflowRecord(raw) ?? {}
  return {
    name: asText(data.name),
    signature: asText(data.signature),
    returnType: asText(data.return_type, 'any'),
    description: asText(data.description),
  }
}

/**
 * 映射表达式上限摘要。
 *
 * @param raw 原始上限。
 * @returns 上限摘要（驼峰）。
 */
export function mapExpressionLimits(raw: unknown): ModelerExpressionLimits {
  const data = asWorkflowRecord(raw) ?? {}
  return {
    maxExpressionLength: asNumber(data.max_expression_length, 2000),
    maxScriptLength: asNumber(data.max_script_length, 8000),
    maxScriptStatements: asNumber(data.max_script_statements, 50),
    maxAstNodes: asNumber(data.max_ast_nodes, 200),
    maxNestingDepth: asNumber(data.max_nesting_depth, 16),
    maxEvaluationSteps: asNumber(data.max_evaluation_steps, 1000),
    maxEvaluationTimeoutSeconds: asNumber(data.max_evaluation_timeout_seconds, 0.5),
    maxVariablesJsonLength: asNumber(data.max_variables_json_length, 4000),
  }
}

/**
 * 映射表达式上下文目录响应。
 *
 * @param raw 响应数据体。
 * @returns 表达式上下文目录。
 */
export function mapExpressionContext(raw: unknown): ModelerExpressionContext {
  const data = asWorkflowRecord(raw) ?? {}
  const variables = Array.isArray(data.variables) ? data.variables.map((item) => mapExpressionVariable(item)) : []
  const functions = Array.isArray(data.functions) ? data.functions.map((item) => mapExpressionFunction(item)) : []
  return {
    variables,
    functions,
    limits: mapExpressionLimits(data.limits),
  }
}

/**
 * 映射表达式问题项。
 *
 * @param raw 原始问题项。
 * @returns 问题项。
 */
export function mapExpressionIssue(raw: unknown): ModelerExpressionIssue | undefined {
  const data = asWorkflowRecord(raw)
  if (data === undefined) {
    return undefined
  }
  const message = asText(data.message)
  const code = asText(data.code)
  if (message === '' && code === '') {
    return undefined
  }
  const issue: ModelerExpressionIssue = { code, message }
  if (typeof data.line === 'number' && Number.isFinite(data.line)) issue.line = data.line
  if (typeof data.column === 'number' && Number.isFinite(data.column)) issue.column = data.column
  if (typeof data.offset === 'number' && Number.isFinite(data.offset)) issue.offset = data.offset
  if (typeof data.length === 'number' && Number.isFinite(data.length)) issue.length = data.length
  const variable = asOptionalText(data.variable)
  if (variable !== undefined) issue.variable = variable
  return issue
}

/**
 * 映射表达式校验响应。
 *
 * @param raw 响应数据体。
 * @param kind 请求表达式类型（响应缺省回落）。
 * @returns 校验结果。
 */
export function mapExpressionValidation(raw: unknown, kind: ModelerExpressionKind): ModelerExpressionValidation {
  const data = asWorkflowRecord(raw) ?? {}
  const rawErrors = Array.isArray(data.errors) ? data.errors : []
  const errors: ModelerExpressionIssue[] = []
  for (const item of rawErrors) {
    const issue = mapExpressionIssue(item)
    if (issue !== undefined) {
      errors.push(issue)
    }
  }
  return {
    valid: data.valid === true,
    kind: asText(data.kind, kind),
    errors,
  }
}

/**
 * 构造表达式上下文请求体（仅带非空字段）。
 *
 * @param input 请求输入。
 * @returns 请求体。
 */
export function buildExpressionContextRequestBody(input: ExpressionContextRequestInput): Record<string, unknown> {
  const body: Record<string, unknown> = {}
  const xml = String(input.xml ?? '')
  if (xml !== '') {
    body.bpmn_xml = xml
  }
  if (input.definitionKey !== undefined && input.definitionKey !== '') {
    body.definition_key = input.definitionKey
  }
  if (input.version !== undefined && Number.isFinite(input.version) && input.version > 0) {
    body.definition_version = input.version
  }
  return body
}

/**
 * 构造表达式校验请求体（仅带非空字段）。
 *
 * @param input 请求输入。
 * @returns 请求体。
 */
export function buildExpressionValidateRequestBody(input: ExpressionValidateRequestInput): Record<string, unknown> {
  return {
    expression: input.expression,
    kind: input.kind,
    ...buildExpressionContextRequestBody(input),
  }
}

/**
 * 创建流程建模器 HTTP 处理函数集。
 *
 * @param options 适配器选项。
 * @returns 处理函数集（含 `loadVersions` 与三只只读扩展数据通路）。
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
    loadServiceTaskHandlers: async (): Promise<ModelerServiceTaskHandler[]> => {
      const raw = await http.request<unknown>('GET', '/wf/service-task-handlers')
      return mapServiceTaskHandlerList(raw)
    },
    loadExpressionContext: async ({ xml, definitionKey, version }): Promise<ModelerExpressionContext> => {
      const raw = await http.request<unknown>('POST', '/wf/expressions/context', {
        body: buildExpressionContextRequestBody({ xml, definitionKey, version }),
      })
      return mapExpressionContext(raw)
    },
    validateExpression: async ({ expression, kind, xml, definitionKey, version }): Promise<ModelerExpressionValidation> => {
      const raw = await http.request<unknown>('POST', '/wf/expressions/validate', {
        body: buildExpressionValidateRequestBody({ expression, kind, xml, definitionKey, version }),
      })
      return mapExpressionValidation(raw, kind)
    },
  }
}

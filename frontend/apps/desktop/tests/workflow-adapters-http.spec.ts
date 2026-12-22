// kiwi_id: 3609
/** 06_01 宿主工作流适配器联调用例：默认能力装配、端点与请求头、审批 / 建模器调用链路（fetch 契约桩）。 */

import { afterEach, describe, expect, it, vi } from 'vitest'

import { getAppCapabilities, installAppCapabilities, resetAppCapabilities } from '@/capabilities'
import { setAccessToken } from '@/api/token'

/** 统一响应信封。 */
function envelope(data: unknown, code = 0, message = ''): unknown {
  return { code, message, data }
}

/** 业务响应（HTTP 200）。 */
function okResponse(body: unknown): Response {
  return { ok: true, status: 200, json: async () => body } as unknown as Response
}

/** 实例详情 DTO。 */
function instanceDetail(): Record<string, unknown> {
  return {
    id: 'i-1',
    definition_key: 'leave',
    definition_version: 2,
    business_type: 'generic_doc',
    business_id: 'doc-1',
    initiator_id: 'u1',
    initiator_name: '张三',
    status: 'running',
    current_node_id: 'n2',
    current_node_name: '主管审批',
    started_at: '2026-12-22T09:00:00Z',
    ended_at: null,
    bpmn_xml: '<bpmn:definitions />',
    abnormal_reason: null,
    nodes: [
      {
        node_id: 'n2',
        name: '主管审批',
        node_type: 'userTask',
        status: 'active',
        assignees: [{ user_id: 'u1', name: '张三' }],
        signed: true,
        signed_done: 1,
        signed_total: 2,
        time: null,
        deadline: null,
        rejected_target: null,
      },
    ],
    withdrawable: true,
    approvable: true,
  }
}

/** 记录 DTO。 */
function recordItem(): Record<string, unknown> {
  return {
    id: 'r1',
    node_id: 'n2',
    node_name: '主管审批',
    assignee_id: 'u1',
    assignee_name: '张三',
    action: 'approve',
    comment: '同意',
    attachments: [],
    target_node_id: null,
    transfer_to_id: null,
    transfer_to_name: null,
    created_at: '2026-12-22T09:00:00Z',
  }
}

/** 待办 DTO。 */
function todoItem(): Record<string, unknown> {
  return {
    id: 't-1',
    instance_id: 'i-1',
    node_instance_id: 'ni-1',
    node_id: 'n2',
    node_name: '主管审批',
    assignee_id: 'u1',
    assignee_name: '张三',
    status: 'pending',
    deadline: null,
    completed_at: null,
    created_at: '2026-12-22T09:00:00Z',
    instance: instanceDetail(),
  }
}

/** 定义详情 DTO。 */
function definitionDetail(): Record<string, unknown> {
  return {
    id: 'p2',
    definition_key: 'leave',
    name: '请假流程',
    definition_version: 2,
    status: 'draft',
    remark: null,
    published_at: null,
    offline_at: null,
    created_at: '2026-12-22T08:00:00Z',
    updated_at: '2026-12-22T09:00:00Z',
    bpmn_xml: '<bpmn:definitions />',
  }
}

afterEach(() => {
  vi.unstubAllGlobals()
  resetAppCapabilities()
  setAccessToken(null)
})

describe('宿主工作流默认适配器（06_01）', () => {
  it('装配工作流两类默认源并走 /api/workflow/v1 与动态令牌头', async () => {
    const calls: { url: string; method: string; headers: Record<string, string>; body: unknown }[] = []
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      const headers = (init?.headers ?? {}) as Record<string, string>
      const body = typeof init?.body === 'string' && init.body !== '' ? JSON.parse(init.body) : undefined
      calls.push({ url, method, headers, body })
      if (url.includes('/wf/instances/i-1/records')) {
        return okResponse(envelope({ list: [recordItem()], total: 1, page: 1, size: 200 }))
      }
      if (url.includes('/wf/instances/i-1')) {
        return okResponse(envelope(instanceDetail()))
      }
      if (url.includes('/wf/tasks/todo')) {
        return okResponse(envelope({ list: [todoItem()], total: 1, page: 1, size: 200 }))
      }
      if (url.endsWith('/wf/tasks/t-1/approve')) {
        return okResponse(envelope({ ...instanceDetail(), status: 'running' }))
      }
      if (url.endsWith('/wf/service-task-handlers')) {
        return okResponse(
          envelope({
            handlers: [
              {
                handler_key: 'platform.echo',
                name: '回显处理器',
                description: '回显',
                implementation: 'in_process',
                capability_name: null,
                input_fields: [{ name: 'value', type: 'any', required: false, description: '值' }],
                output_fields: [{ name: 'echo', type: 'any', required: true, description: '回显' }],
                timeout_seconds: 5,
                error_policy: 'fail',
                max_retries: 0,
                retry_backoff_seconds: 0,
                rate_limit_per_minute: 0,
                required_permission: null,
                sensitive_input_fields: [],
              },
            ],
            total: 1,
          }),
        )
      }
      if (url.endsWith('/wf/expressions/context')) {
        return okResponse(
          envelope({
            variables: [{ name: 'amount', type: 'number', source: 'declared', readonly: false }],
            functions: [{ name: 'str', signature: 'str(x) -> string', return_type: 'string', description: '文本' }],
            limits: {
              max_expression_length: 2000,
              max_script_length: 8000,
              max_script_statements: 50,
              max_ast_nodes: 200,
              max_nesting_depth: 16,
              max_evaluation_steps: 1000,
              max_evaluation_timeout_seconds: 0.5,
              max_variables_json_length: 4000,
            },
          }),
        )
      }
      if (url.endsWith('/wf/expressions/validate')) {
        return okResponse(
          envelope({
            valid: true,
            kind: 'condition',
            errors: [],
          }),
        )
      }
      if (url.endsWith('/wf/processes/leave/versions')) {
        return okResponse(
          envelope([
            {
              id: 'p2',
              definition_key: 'leave',
              name: '请假流程',
              definition_version: 2,
              status: 'published',
              created_at: '2026-12-22T08:00:00Z',
              published_at: '2026-12-22T09:00:00Z',
            },
          ]),
        )
      }
      if (url.includes('/wf/processes/leave/deploy')) {
        return okResponse(envelope({ ...definitionDetail(), definition_version: 3, status: 'published' }))
      }
      if (url.includes('/wf/processes/leave')) {
        return okResponse(envelope(definitionDetail()))
      }
      if (url.endsWith('/wf/processes')) {
        return okResponse(envelope(definitionDetail()))
      }
      return okResponse(envelope(null))
    })
    vi.stubGlobal('fetch', fetchMock)
    setAccessToken('token-w')

    const capabilities = installAppCapabilities()
    expect(capabilities.workflowApprovalJobs).toBeDefined()
    expect(capabilities.workflowModelerJobs).toBeDefined()
    expect(getAppCapabilities().workflowApprovalJobs).toBe(capabilities.workflowApprovalJobs)
    expect(installAppCapabilities()).toBe(capabilities)

    const instance = await capabilities.workflowApprovalJobs.loadInstance?.({ instanceId: 'i-1' })
    expect(instance).toMatchObject({
      id: 'i-1',
      status: 'running',
      currentNodeId: 'n2',
      withdrawable: true,
      approvable: true,
    })
    expect(instance?.nodes[0]).toMatchObject({ nodeId: 'n2', signed: true, signedDone: 1, signedTotal: 2 })

    const records = await capabilities.workflowApprovalJobs.loadRecords?.({ instanceId: 'i-1' })
    expect(records).toHaveLength(1)
    expect(records?.[0]).toMatchObject({ id: 'r1', action: 'approve', comment: '同意' })

    const task = await capabilities.workflowApprovalJobs.loadTask?.({
      instanceId: 'i-1',
      instance: {
        id: 'i-1',
        status: 'running',
        currentNodeId: 'n2',
        nodes: [{ nodeId: 'n2', name: '主管审批', status: 'active', assignees: [], signed: true }],
        bpmnXml: '',
        businessType: 'generic_doc',
        businessId: 'doc-1',
      },
    })
    expect(task).toMatchObject({ taskId: 't-1', nodeId: 'n2', signed: true })

    const submitted = await capabilities.workflowApprovalJobs.submit?.({
      action: 'approve',
      taskId: 't-1',
      instanceId: 'i-1',
      comment: '同意',
      idempotencyKey: 'wf:12345678',
    })
    expect(submitted).toMatchObject({ instanceId: 'i-1', status: 'running', currentNodeId: 'n2' })

    const definition = await capabilities.workflowModelerJobs.loadDefinition({ definitionKey: 'leave' })
    expect(definition).toMatchObject({ definitionKey: 'leave', version: 2, status: 'draft' })
    const versions = await capabilities.workflowModelerJobs.loadVersions('leave')
    expect(versions).toEqual([
      { version: 2, status: 'published', createdAt: '2026-12-22T08:00:00Z', publishedAt: '2026-12-22T09:00:00Z' },
    ])
    const saved = await capabilities.workflowModelerJobs.saveDraft({
      definitionKey: 'leave',
      name: '请假流程',
      xml: '<bpmn:definitions />',
      version: 2,
      idempotencyKey: 'wfd:12345678',
    })
    expect(saved).toEqual({ version: 2, definitionKey: 'leave' })
    const deployed = await capabilities.workflowModelerJobs.deploy({
      definitionKey: 'leave',
      xml: '<bpmn:definitions />',
      version: 3,
      idempotencyKey: 'wfd:87654321',
    })
    expect(deployed).toEqual({ version: 3, definitionKey: 'leave' })

    const handlers = await capabilities.workflowModelerJobs.loadServiceTaskHandlers()
    expect(handlers).toEqual([expect.objectContaining({ handlerKey: 'platform.echo', timeoutSeconds: 5 })])
    const context = await capabilities.workflowModelerJobs.loadExpressionContext({
      xml: '<bpmn:definitions />',
      definitionKey: 'leave',
      version: 2,
    })
    expect(context.variables).toEqual([{ name: 'amount', type: 'number', source: 'declared', readonly: false }])
    expect(context.limits.maxExpressionLength).toBe(2000)
    const validation = await capabilities.workflowModelerJobs.validateExpression({
      expression: 'amount > 0',
      kind: 'condition',
      xml: '<bpmn:definitions />',
      definitionKey: 'leave',
      version: 2,
    })
    expect(validation).toMatchObject({ valid: true, kind: 'condition', errors: [] })

    expect(calls.every((call) => call.url.startsWith('/api/workflow/v1/wf/'))).toBe(true)
    expect(calls.every((call) => call.headers.Authorization === 'Bearer token-w')).toBe(true)
    const approveCall = calls.find((call) => call.url.endsWith('/wf/tasks/t-1/approve'))
    expect(approveCall?.headers['Idempotency-Key']).toBe('wf:12345678')
    expect(approveCall?.body).toEqual({ action: 'approve', comment: '同意' })
    const saveCall = calls.find((call) => call.method === 'POST' && call.url.endsWith('/wf/processes'))
    expect(saveCall?.headers['Idempotency-Key']).toBe('wfd:12345678')
    const deployCall = calls.find((call) => call.url.endsWith('/wf/processes/leave/deploy'))
    expect(deployCall?.headers['Idempotency-Key']).toBe('wfd:87654321')
  })
})

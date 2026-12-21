// kiwi_id: 3609
/** 审批流 HTTP 适配器用例（06_01）：取数映射 / 记录翻页 / 待办匹配 / 五类提交 / 错误码与幂等头。 */

import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  APPROVAL_REJECT_TERMINATE_TARGET,
  BaseApprovalFlow,
  type ApprovalInstanceInput,
} from '@bms/core'

import {
  buildApprovalRequest,
  createHttpApprovalJobs,
  mapInstanceDetail,
  mapRecordItem,
  mapTaskItem,
} from '../src/utils/approvalFlowHttp'
import {
  asNumber,
  asOptionalText,
  asText,
  asWorkflowRecord,
  createWorkflowHttpClient,
  WorkflowHttpError,
} from '../src/utils/workflowHttp'

/** 具体审批流编排件（可实例化）。 */
class ApprovalFlowState extends BaseApprovalFlow {}

/** 统一响应信封。 */
function envelope(data: unknown, code = 0, message = ''): unknown {
  return { code, message, data }
}

/** 业务成功响应。 */
function okResponse(body: unknown): Response {
  return { ok: true, status: 200, json: async () => body } as unknown as Response
}

/** 构造可断言调用的 fetch 桩。 */
function makeFetch(handler: (url: string, init: RequestInit) => Promise<Response> | Response) {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => handler(String(input), init ?? {})) as unknown as typeof fetch
}

/** 读取 fetch 桩的调用参数。 */
function callAt(fetchMock: ReturnType<typeof makeFetch>, index: number): { url: string; init: RequestInit } {
  const call = (fetchMock as unknown as { mock: { calls: [RequestInfo | URL, RequestInit?][] } }).mock.calls[index]
  return { url: String(call[0]), init: call[1] ?? {} }
}

/** 实例详情 DTO 夹具。 */
function instanceDto(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id: 'i-1',
    status: 'running',
    current_node_id: 'n2',
    bpmn_xml: '<bpmn:definitions />',
    initiator_id: 'u1',
    initiator_name: '张三',
    business_type: 'generic_doc',
    business_id: 'doc-1',
    started_at: '2026-12-22T09:00:00Z',
    ended_at: null,
    withdrawable: true,
    approvable: true,
    nodes: [
      {
        node_id: 'n1',
        name: '发起',
        status: 'done',
        assignees: [{ user_id: 'u1', name: '张三' }],
        signed: false,
        signed_done: 0,
        signed_total: 0,
        time: '2026-12-22T09:00:00Z',
        rejected_target: null,
      },
      {
        node_id: 'n2',
        name: '主管审批',
        status: 'active',
        assignees: [{ user_id: 'u2', name: '李四' }],
        signed: true,
        signed_done: 1,
        signed_total: 2,
        time: null,
        rejected_target: 'n1',
      },
    ],
    ...overrides,
  }
}

/** 记录 DTO 夹具。 */
function recordDto(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id: 'r1',
    node_id: 'n1',
    node_name: '发起',
    assignee_id: 'u1',
    assignee_name: '张三',
    action: 'transfer',
    comment: '转办意见',
    attachments: [
      { file_id: 'f1', name: '附件.pdf', url: 'https://example.test/f1', size: 12 },
      { file_id: '', name: '空标识' },
    ],
    target_node_id: null,
    transfer_to_id: 'u2',
    transfer_to_name: '李四',
    created_at: '2026-12-22T09:00:00Z',
    ...overrides,
  }
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('共享 HTTP 基础设施', () => {
  it('对象 / 文本 / 数值工具覆盖缺省与非法分支', () => {
    expect(asWorkflowRecord({ a: 1 })).toEqual({ a: 1 })
    expect(asWorkflowRecord(null)).toBeUndefined()
    expect(asWorkflowRecord([])).toBeUndefined()
    expect(asWorkflowRecord('x')).toBeUndefined()
    expect(asText('ok')).toBe('ok')
    expect(asText(1, 'fb')).toBe('fb')
    expect(asOptionalText('x')).toBe('x')
    expect(asOptionalText('')).toBeUndefined()
    expect(asOptionalText(2)).toBeUndefined()
    expect(asNumber(3)).toBe(3)
    expect(asNumber(Number.NaN, 9)).toBe(9)
    expect(asNumber('3', 9)).toBe(9)
  })

  it('请求组装：GET 查询过滤 / POST 请求体与幂等头 / 头对象与函数 / 端点归一', async () => {
    const fetchMock = makeFetch(() => okResponse(envelope({ ok: true }, 200)))
    const client = createWorkflowHttpClient({
      endpoint: '/api/workflow/v1///',
      headers: () => ({ Authorization: 'Bearer t' }),
      fetch: fetchMock,
    })
    await client.request('GET', '/wf/x', { query: { a: 1, b: undefined, c: null, d: '', e: false } })
    const first = callAt(fetchMock, 0)
    expect(first.url).toBe('/api/workflow/v1/wf/x?a=1&e=false')
    expect((first.init.headers as Record<string, string>).Authorization).toBe('Bearer t')

    await client.request('POST', '/wf/x', { body: { a: 1 }, idempotencyKey: 'wf:12345678' })
    const second = callAt(fetchMock, 1)
    expect(second.init.method).toBe('POST')
    expect(second.init.body).toBe(JSON.stringify({ a: 1 }))
    const secondHeaders = second.init.headers as Record<string, string>
    expect(secondHeaders['Content-Type']).toBe('application/json')
    expect(secondHeaders['Idempotency-Key']).toBe('wf:12345678')

    const objectClient = createWorkflowHttpClient({
      endpoint: '/api/v1',
      headers: { 'X-Test': '1' },
      fetch: fetchMock,
    })
    await objectClient.request('POST', '/wf/y', { idempotencyKey: '' })
    const third = callAt(fetchMock, 2)
    const thirdHeaders = third.init.headers as Record<string, string>
    expect(third.init.body).toBeUndefined()
    expect(thirdHeaders['Idempotency-Key']).toBeUndefined()
    expect(thirdHeaders['Content-Type']).toBeUndefined()
    expect(thirdHeaders['X-Test']).toBe('1')
  })

  it('响应信封：业务码保留 data / elementId / errors / reason，非法明细被过滤', async () => {
    const payload = envelope(
      {
        reason: 'validation_failed',
        elementId: 'n2',
        errors: [
          null,
          { message: '' },
          {
            code: 'MISSING_REQUIRED_ATTRIBUTE',
            message: '缺少审批人',
            elementId: 'n2',
            elementType: 'userTask',
            property: 'bms:assigneeValue',
          },
          { message: '仅文案' },
        ],
      },
      60006,
      'BPMN 校验未通过',
    )
    const fetchMock = makeFetch(() => okResponse(payload))
    const client = createWorkflowHttpClient({ fetch: fetchMock })
    let caught: unknown
    try {
      await client.request('POST', '/wf/processes')
    } catch (error) {
      caught = error
    }
    expect(caught).toBeInstanceOf(WorkflowHttpError)
    const workflowError = caught as WorkflowHttpError
    expect(workflowError.code).toBe(60006)
    expect(workflowError.message).toBe('BPMN 校验未通过')
    expect(workflowError.reason).toBe('validation_failed')
    expect(workflowError.elementId).toBe('n2')
    expect(workflowError.errors).toHaveLength(2)
    expect(workflowError.errors[0]).toMatchObject({
      code: 'MISSING_REQUIRED_ATTRIBUTE',
      elementId: 'n2',
      elementType: 'userTask',
      property: 'bms:assigneeValue',
    })
    expect(workflowError.errors[1]).toEqual({ message: '仅文案' })
    expect(workflowError.data).toBeDefined()
  })

  it('响应信封：无顶层 elementId 取首条带定位明细；缺 message / data 非对象回落缺省', async () => {
    const fetchMock = makeFetch(() =>
      okResponse(envelope({ errors: [{ message: '定位错误', elementId: 'n3' }] }, 60006, '')),
    )
    const client = createWorkflowHttpClient({ fetch: fetchMock })
    await expect(client.request('POST', '/wf/x')).rejects.toMatchObject({
      code: 60006,
      message: '工作流操作失败（60006）',
      elementId: 'n3',
      reason: undefined,
    })

    const noDataFetch = makeFetch(() => okResponse(envelope(null, 60010)))
    const noDataClient = createWorkflowHttpClient({ fetch: noDataFetch })
    await expect(noDataClient.request('POST', '/wf/x')).rejects.toMatchObject({
      code: 60010,
      errors: [],
      elementId: undefined,
    })
  })

  it('传输失败：HTTP 非 2xx / 非 JSON / fetch 异常 / fetch 缺失', async () => {
    const nonOk = createWorkflowHttpClient({
      fetch: makeFetch(() => ({
        ok: false,
        status: 500,
        json: async () => envelope(null, 0, ''),
      }) as unknown as Response),
    })
    await expect(nonOk.request('GET', '/wf/x')).rejects.toMatchObject({ code: 10001, message: '工作流服务不可用' })

    const nonOkMsg = createWorkflowHttpClient({
      fetch: makeFetch(() => ({
        ok: false,
        status: 503,
        json: async () => envelope(null, 0, '后端维护中'),
      }) as unknown as Response),
    })
    await expect(nonOkMsg.request('GET', '/wf/x')).rejects.toMatchObject({ code: 10001, message: '后端维护中' })

    const brokenJson = createWorkflowHttpClient({
      fetch: makeFetch(() => ({
        ok: false,
        status: 502,
        json: async () => {
          throw new Error('not json')
        },
      }) as unknown as Response),
    })
    await expect(brokenJson.request('GET', '/wf/x')).rejects.toMatchObject({ code: 10001 })

    const rawPayload = createWorkflowHttpClient({
      fetch: makeFetch(() => okResponse('raw')),
    })
    await expect(rawPayload.request<string>('GET', '/wf/x')).resolves.toBe('raw')

    const networkFail = createWorkflowHttpClient({
      fetch: makeFetch(() => {
        throw new Error('network down')
      }),
    })
    await expect(networkFail.request('GET', '/wf/x')).rejects.toMatchObject({ code: 10001 })

    vi.stubGlobal('fetch', undefined)
    const noFetch = createWorkflowHttpClient()
    await expect(noFetch.request('GET', '/wf/x')).rejects.toMatchObject({ code: 10001 })
  })

  it('WorkflowHttpError 缺省选项', () => {
    const error = new WorkflowHttpError(10001, '失败')
    expect(error.errors).toEqual([])
    expect(error.data).toBeUndefined()
    expect(error.reason).toBeUndefined()
    expect(error.elementId).toBeUndefined()
    expect(error.name).toBe('WorkflowHttpError')
  })
})

describe('审批流映射纯函数', () => {
  it('实例详情映射：完整 DTO / 异常缺省 / 状态与动作兜底', () => {
    const mapped = mapInstanceDetail(instanceDto())
    expect(mapped).toMatchObject({
      id: 'i-1',
      status: 'running',
      currentNodeId: 'n2',
      bpmnXml: '<bpmn:definitions />',
      businessType: 'generic_doc',
      businessId: 'doc-1',
      withdrawable: true,
      approvable: true,
    })
    expect(mapped.nodes?.[1]).toMatchObject({
      nodeId: 'n2',
      status: 'active',
      signed: true,
      signedDone: 1,
      signedTotal: 2,
      rejectedTarget: 'n1',
    })

    const fallback = mapInstanceDetail({
      id: '',
      status: 'unknown',
      nodes: [
        null,
        { node_id: 'n9', status: 'bad-status', assignees: 'bad', signed_done: 'x', signed_total: Number.NaN },
        { node_id: 'n10', assignees: [null] },
      ],
    })
    expect(fallback.status).toBe('running')
    expect(fallback.nodes?.map((node) => node.nodeId)).toEqual(['', 'n9', 'n10'])
    expect(fallback.nodes?.[1].status).toBe('pending')
    expect(fallback.nodes?.[1].assignees).toEqual([])
    expect(fallback.nodes?.[2].assignees).toEqual([{ id: '', name: '' }])
    expect(fallback.withdrawable).toBe(false)
    expect(fallback.approvable).toBe(false)

    expect(mapInstanceDetail(null).id).toBe('')
    expect(mapInstanceDetail([]).nodes).toEqual([])
  })

  it('记录映射：附件 / 转办目标 / 驳回目标 / 动作兜底', () => {
    const transfer = mapRecordItem(recordDto())
    expect(transfer.action).toBe('transfer')
    expect(transfer.target).toBe('李四')
    expect(transfer.attachments).toHaveLength(2)
    expect(transfer.attachments?.[0]).toMatchObject({ id: 'f1', fileId: 'f1', name: '附件.pdf', size: 12 })
    expect(transfer.attachments?.[1]?.fileId).toBeUndefined()

    const reject = mapRecordItem(
      recordDto({ action: 'reject', transfer_to_name: null, transfer_to_id: null, target_node_id: 'n1', attachments: 'bad' }),
    )
    expect(reject.action).toBe('reject')
    expect(reject.target).toBe('n1')
    expect(reject.attachments).toEqual([])

    const transferById = mapRecordItem(recordDto({ transfer_to_name: '', transfer_to_id: 'u2' }))
    expect(transferById.target).toBe('u2')

    const unknown = mapRecordItem({ action: 'unknown', id: 'r9' })
    expect(unknown.action).toBe('comment')
    expect(unknown.target).toBeUndefined()
    expect(mapRecordItem(null).id).toBe('')
    expect(mapRecordItem({ attachments: [null] }).attachments?.[0]?.id).toBe('')
  })

  it('待办映射：实例节点回填 signed / 空任务标识返回 undefined', () => {
    const instance: ApprovalInstanceInput = {
      id: 'i-1',
      nodes: [{ nodeId: 'n2', name: '主管审批', signed: true }],
    }
    const mapped = mapTaskItem(
      {
        id: 't1',
        node_id: 'n2',
        node_name: '主管审批',
        assignee_id: 'u1',
        assignee_name: '张三',
        deadline: '2026-12-23T09:00:00Z',
      },
      {
        id: 'i-1',
        status: 'running',
        nodes: [{ nodeId: 'n2', name: '主管审批', status: 'active', assignees: [], signed: true }],
        bpmnXml: '',
      },
    )
    expect(mapped).toMatchObject({
      taskId: 't1',
      nodeId: 'n2',
      signed: true,
      deadline: '2026-12-23T09:00:00Z',
      assignees: [{ id: 'u1', name: '张三' }],
    })
    expect(instance.id).toBe('i-1')
    expect(mapTaskItem({ id: '' })).toBeUndefined()
    expect(mapTaskItem(null)).toBeUndefined()
  })
})

describe('审批动作请求组装', () => {
  it('驳回三去向 / 评论 / 同意 / 意见可选分支', () => {
    const base = { taskId: 't1', idempotencyKey: 'wf:00000001' }
    expect(buildApprovalRequest({ ...base, action: 'approve' })).toEqual({
      path: '/wf/tasks/t1/approve',
      body: { action: 'approve' },
      idempotencyKey: 'wf:00000001',
    })
    expect(buildApprovalRequest({ ...base, action: 'approve', comment: '同意' }).body).toEqual({
      action: 'approve',
      comment: '同意',
    })
    expect(buildApprovalRequest({ ...base, action: 'comment', comment: '备注' }).body).toEqual({
      action: 'comment',
      comment: '备注',
    })
    expect(buildApprovalRequest({ ...base, action: 'reject', comment: '退回' }).body).toEqual({
      action: 'reject',
      comment: '退回',
      reject_mode: 'previous',
    })
    expect(buildApprovalRequest({ ...base, action: 'reject', comment: '退回', target: 'n1' }).body).toEqual({
      action: 'reject',
      comment: '退回',
      reject_mode: 'node',
      target_node_id: 'n1',
    })
    expect(
      buildApprovalRequest({
        ...base,
        action: 'reject',
        comment: '终止',
        target: APPROVAL_REJECT_TERMINATE_TARGET,
      }).body,
    ).toEqual({
      action: 'reject',
      comment: '终止',
      reject_mode: 'terminate',
    })
  })

  it('转办 / 撤回 / 缺少标识防御', () => {
    const base = { taskId: 't1', idempotencyKey: 'wf:00000002' }
    expect(buildApprovalRequest({ ...base, action: 'transfer', target: 'u2' })).toEqual({
      path: '/wf/tasks/t1/transfer',
      body: { target_user_id: 'u2' },
      idempotencyKey: 'wf:00000002',
    })
    expect(buildApprovalRequest({ ...base, action: 'transfer', target: 'u2', comment: '请复核' }).body).toEqual({
      target_user_id: 'u2',
      comment: '请复核',
    })
    expect(
      buildApprovalRequest({ ...base, action: 'withdraw', comment: '撤回' }, 'i-9'),
    ).toEqual({
      path: '/wf/instances/i-9/withdraw',
      body: { comment: '撤回' },
      idempotencyKey: 'wf:00000002',
    })
    expect(buildApprovalRequest({ ...base, action: 'withdraw', instanceId: 'i-8' }, 'i-9').body).toEqual({})
    expect(() => buildApprovalRequest({ ...base, action: 'withdraw' })).toThrow(WorkflowHttpError)
    expect(() => buildApprovalRequest({ idempotencyKey: 'k', action: 'approve' })).toThrow(WorkflowHttpError)
    expect(() => buildApprovalRequest({ ...base, action: 'transfer' })).toThrow(WorkflowHttpError)
  })
})

describe('createHttpApprovalJobs', () => {
  it('取数：详情 / 记录自动翻页 / 待办业务键匹配', async () => {
    const fetchMock = makeFetch((url) => {
      if (url.includes('/wf/instances/i-1') && !url.includes('/records')) {
        return okResponse(envelope(instanceDto()))
      }
      if (url.includes('/wf/instances/i-1/records')) {
        const page = new URL(url, 'http://localhost').searchParams.get('page')
        return okResponse(
          envelope(
            page === '1'
              ? { list: [recordDto(), recordDto({ id: 'r2', action: 'approve', comment: '' })], total: 3, page: 1, size: 2 }
              : { list: [recordDto({ id: 'r3' })], total: 3, page: 2, size: 2 },
          ),
        )
      }
      if (url.includes('/wf/tasks/todo')) {
        return okResponse(
          envelope({
            list: [
              null,
              { id: 't-other', instance_id: 'i-other', node_id: 'n2', status: 'pending' },
              { id: 't-done', instance_id: 'i-1', node_id: 'n2', status: 'done' },
              { id: 't-fallback', instance_id: 'i-1', node_id: 'n1', status: 'pending', assignee_id: 'u1' },
              {
                id: 't-target',
                instance_id: 'i-1',
                node_id: 'n2',
                status: 'pending',
                assignee_id: 'u2',
                assignee_name: '李四',
                node_name: '主管审批',
              },
            ],
            total: 5,
            page: 1,
            size: 200,
          }),
        )
      }
      return okResponse(envelope(null))
    })
    const jobs = createHttpApprovalJobs({
      headers: { Authorization: 'Bearer t' },
      fetch: fetchMock,
      recordPageSize: 2,
      maxRecords: 10,
    })
    const detail = await jobs.loadInstance?.({ instanceId: 'i-1' })
    expect(detail?.id).toBe('i-1')
    expect(detail?.nodes).toHaveLength(2)

    const records = await jobs.loadRecords?.({ instanceId: 'i-1' })
    expect(records?.map((item) => item.id)).toEqual(['r1', 'r2', 'r3'])
    const recordUrls = (fetchMock as unknown as { mock: { calls: [string][] } }).mock.calls
      .map((call) => String(call[0]))
      .filter((url) => url.includes('/records'))
    expect(recordUrls).toHaveLength(2)
    expect(recordUrls[0]).toContain('page=1&size=2')

    const task = await jobs.loadTask?.({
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
    expect(task).toMatchObject({ taskId: 't-target', signed: true, assignees: [{ id: 'u2', name: '李四' }] })
    const todoUrl = (fetchMock as unknown as { mock: { calls: [string][] } }).mock.calls
      .map((call) => String(call[0]))
      .find((url) => url.includes('/tasks/todo'))
    expect(todoUrl).toContain('business_type=generic_doc')
    expect(todoUrl).toContain('business_id=doc-1')
  })

  it('记录：空页 / 上限截断 / 异常响应', async () => {
    const fetchMock = makeFetch((url) => {
      if (url.includes('empty')) {
        return okResponse(envelope({ list: [], total: 0 }))
      }
      if (url.includes('malformed')) {
        return okResponse(envelope(null))
      }
      return okResponse(envelope({ list: [recordDto(), recordDto({ id: 'r2' }), recordDto({ id: 'r3' })], total: 5 }))
    })
    const jobs = createHttpApprovalJobs({ fetch: fetchMock, recordPageSize: 2, maxRecords: 2 })
    await expect(jobs.loadRecords?.({ instanceId: 'empty' })).resolves.toEqual([])
    await expect(jobs.loadRecords?.({ instanceId: 'malformed' })).resolves.toEqual([])
    const capped = await jobs.loadRecords?.({ instanceId: 'full' })
    expect(capped).toHaveLength(2)
    const urls = (fetchMock as unknown as { mock: { calls: [string][] } }).mock.calls.map((call) => String(call[0]))
    expect(urls.filter((url) => url.includes('/instances/full/records'))).toHaveLength(1)
  })

  it('待办：回退匹配 / 翻页 / 空列表 / 无业务键 / 返回 undefined', async () => {
    const fetchMock = makeFetch((url) => {
      if (url.includes('/wf/tasks/todo')) {
        const query = new URL(url, 'http://localhost').searchParams
        const page = Number(query.get('page') ?? '1')
        if (query.get('business_type') === 'empty') {
          return okResponse(envelope({ list: [], total: 0 }))
        }
        if (query.get('business_type') === 'legacy') {
          return okResponse(
            envelope({
              list: [{ id: '', instance_id: 'i-fallback', node_id: 'n1', status: 'pending' }],
              total: 1,
            }),
          )
        }
        if (query.get('business_type') === 'malformed') {
          return okResponse(envelope(null))
        }
        if (query.get('business_type') === 'bad-list') {
          return okResponse(envelope({ list: 'bad', total: 0 }))
        }
        if (page === 1) {
          return okResponse(
            envelope({
              list: [{ id: 't1', instance_id: 'i-other', node_id: 'n1', status: 'pending' }],
              total: 2,
            }),
          )
        }
        return okResponse(
          envelope({
            list: [{ id: '', instance_id: 'i-1', node_id: 'n2', status: 'pending' }],
            total: 2,
          }),
        )
      }
      return okResponse(envelope(null))
    })
    const jobs = createHttpApprovalJobs({ fetch: fetchMock, todoPageSize: 1, todoMaxPages: 2 })
    const fallback = await jobs.loadTask?.({
      instanceId: 'i-1',
      instance: {
        id: 'i-1',
        status: 'running',
        currentNodeId: 'missing',
        nodes: [],
        bpmnXml: '',
        businessType: 'generic_doc',
      },
    })
    expect(fallback).toBeUndefined()

    const paged = await jobs.loadTask?.({ instanceId: 'i-1' })
    expect(paged).toBeUndefined()
    const urls = (fetchMock as unknown as { mock: { calls: [string][] } }).mock.calls.map((call) => String(call[0]))
    expect(urls.some((url) => url.includes('/tasks/todo') && url.includes('page=2'))).toBe(true)

    const empty = await jobs.loadTask?.({
      instanceId: 'i-1',
      instance: { id: 'i-1', status: 'running', nodes: [], bpmnXml: '', businessType: 'empty', businessId: '' },
    })
    expect(empty).toBeUndefined()

    const legacy = await jobs.loadTask?.({
      instanceId: 'i-fallback',
      instance: { id: 'i-fallback', status: 'running', nodes: [], bpmnXml: '', businessType: 'legacy' },
    })
    expect(legacy).toBeUndefined()

    const malformed = await jobs.loadTask?.({
      instanceId: 'i-1',
      instance: { id: 'i-1', status: 'running', nodes: [], bpmnXml: '', businessType: 'malformed' },
    })
    expect(malformed).toBeUndefined()
    const badList = await jobs.loadTask?.({
      instanceId: 'i-1',
      instance: { id: 'i-1', status: 'running', nodes: [], bpmnXml: '', businessType: 'bad-list' },
    })
    expect(badList).toBeUndefined()
  })

  it('提交：五类动作调用端点 / 摘要映射 / 撤回实例兜底', async () => {
    const fetchMock = makeFetch((url) => {
      if (url.includes('/wf/instances/i-fallback') && !url.includes('/records') && !url.includes('/withdraw')) {
        return okResponse(envelope(instanceDto({ id: '' })))
      }
      if (url.includes('/withdraw')) {
        return okResponse(envelope({ id: 'i-1', status: 'rejected', current_node_id: '' }))
      }
      return okResponse(envelope({ id: 'i-1', status: 'running', current_node_id: 'n2' }))
    })
    const jobs = createHttpApprovalJobs({ fetch: fetchMock })
    await jobs.loadInstance?.({ instanceId: 'i-fallback' })
    const approve = await jobs.submit?.({
      action: 'approve',
      taskId: 't1',
      instanceId: 'i-1',
      comment: '同意',
      idempotencyKey: 'wf:00000003',
    })
    expect(approve).toEqual({ instanceId: 'i-1', status: 'running', currentNodeId: 'n2' })
    const approveCall = callAt(fetchMock, 1)
    expect(approveCall.url).toBe('/api/v1/wf/tasks/t1/approve')
    expect((approveCall.init.headers as Record<string, string>)['Idempotency-Key']).toBe('wf:00000003')

    const withdraw = await jobs.submit?.({
      action: 'withdraw',
      comment: '撤回',
      idempotencyKey: 'wf:00000004',
    })
    expect(withdraw).toMatchObject({ instanceId: 'i-1', status: 'rejected', currentNodeId: undefined })
    const withdrawCall = callAt(fetchMock, 2)
    expect(withdrawCall.url).toBe('/api/v1/wf/instances/i-fallback/withdraw')

    const transfer = await jobs.submit?.({
      action: 'transfer',
      taskId: 't1',
      target: 'u2',
      idempotencyKey: 'wf:00000005',
    })
    expect(transfer?.status).toBe('running')
  })

  it('submit 响应缺失字段回落缺省', async () => {
    const jobs = createHttpApprovalJobs({ fetch: makeFetch(() => okResponse(envelope(null))) })
    const result = await jobs.submit?.({
      action: 'approve',
      taskId: 't1',
      idempotencyKey: 'wf:00000006',
    })
    expect(result).toEqual({ instanceId: undefined, status: 'running', currentNodeId: undefined })
  })

  it('与核心编排联动：待办单失败降级、操作标记回填与提交载荷实例标识', async () => {
    const fetchMock = makeFetch((url) => {
      if (url.includes('/wf/instances/i-1/records')) {
        return okResponse(envelope({ list: [recordDto()], total: 1 }))
      }
      if (url.includes('/wf/instances/i-1') && !url.includes('/withdraw')) {
        return okResponse(envelope(instanceDto({ approvable: false, withdrawable: true })))
      }
      if (url.includes('/wf/tasks/todo')) {
        return okResponse(envelope(null, 10001, '待办不可用'))
      }
      return okResponse(envelope({ id: 'i-1', status: 'rejected' }))
    })
    const flow = new ApprovalFlowState()
    flow.setJobs(createHttpApprovalJobs({ fetch: fetchMock }))
    flow.setReady(true)
    flow.setInstanceId('i-1')
    await expect(flow.load()).resolves.toBe(true)
    expect(flow.instanceState).toBe('ready')
    expect(flow.recordsState).toBe('ready')
    expect(flow.taskState).toBe('error')
    expect(flow.approvable).toBe(false)
    expect(flow.withdrawable).toBe(true)
    expect(flow.canWithdraw).toBe(true)
    expect(flow.canApprove).toBe(false)

    const result = await flow.submit('withdraw', { comment: '撤回' })
    expect(result?.status).toBe('rejected')
  })
})

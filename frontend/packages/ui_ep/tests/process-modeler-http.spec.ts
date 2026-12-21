// kiwi_id: 3609
/** 流程建模器 HTTP 适配器用例（06_01）：取定义 / 版本历史 / 保存 / 发布 / 幂等头 / 60006 错误明细透传。 */

import { describe, expect, it, vi } from 'vitest'

import {
  createHttpProcessModelerJobs,
  mapDefinitionDetail,
  mapDefinitionVersionItem,
} from '../src/utils/processModelerHttp'
import { WorkflowHttpError } from '../src/utils/workflowHttp'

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

/** 读取 fetch 桩调用参数。 */
function callAt(fetchMock: ReturnType<typeof makeFetch>, index: number): { url: string; init: RequestInit } {
  const call = (fetchMock as unknown as { mock: { calls: [RequestInfo | URL, RequestInit?][] } }).mock.calls[index]
  return { url: String(call[0]), init: call[1] ?? {} }
}

/** 定义详情 DTO 夹具。 */
function definitionDto(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id: 'p1',
    definition_key: 'leave',
    name: '请假流程',
    definition_version: 2,
    status: 'published',
    remark: null,
    published_at: '2026-12-21T09:00:00Z',
    offline_at: null,
    created_at: '2026-12-21T08:00:00Z',
    updated_at: '2026-12-21T09:00:00Z',
    bpmn_xml: '<bpmn:definitions />',
    ...overrides,
  }
}

describe('流程建模器映射纯函数', () => {
  it('定义详情映射：草稿 / 发布 / offline 归已发布 / 缺省回落', () => {
    expect(mapDefinitionDetail(definitionDto())).toEqual({
      definitionKey: 'leave',
      name: '请假流程',
      version: 2,
      xml: '<bpmn:definitions />',
      status: 'published',
    })
    expect(mapDefinitionDetail(definitionDto({ status: 'draft' })).status).toBe('draft')
    expect(mapDefinitionDetail(definitionDto({ status: 'offline' })).status).toBe('published')
    expect(mapDefinitionDetail(null)).toEqual({
      definitionKey: '',
      name: '',
      version: 0,
      xml: '',
      status: 'published',
    })
    expect(mapDefinitionDetail([]).definitionKey).toBe('')
  })

  it('版本历史映射：可选时间缺省与 offline 归一', () => {
    expect(
      mapDefinitionVersionItem({
        definition_version: 2,
        status: 'published',
        created_at: '2026-12-21T08:00:00Z',
        published_at: '2026-12-21T09:00:00Z',
      }),
    ).toEqual({
      version: 2,
      status: 'published',
      createdAt: '2026-12-21T08:00:00Z',
      publishedAt: '2026-12-21T09:00:00Z',
    })
    expect(mapDefinitionVersionItem({ definition_version: 1, status: 'draft' })).toEqual({
      version: 1,
      status: 'draft',
    })
    expect(mapDefinitionVersionItem({ definition_version: 3, status: 'offline', created_at: '' }).status).toBe('published')
    expect(mapDefinitionVersionItem(null)).toEqual({ version: 0, status: 'published' })
  })
})

describe('createHttpProcessModelerJobs', () => {
  it('取定义（缺省版本 / 指定历史版本）与版本历史清单', async () => {
    const fetchMock = makeFetch((url) => {
      if (url.endsWith('/versions')) {
        return okResponse(
          envelope([
            { definition_version: 2, status: 'published', created_at: '2026-12-21T08:00:00Z' },
            { definition_version: 1, status: 'offline', created_at: '2026-12-20T08:00:00Z', published_at: '' },
          ]),
        )
      }
      if (url.includes('definition_version=1')) {
        return okResponse(envelope(definitionDto({ definition_version: 1, status: 'offline', name: '旧版' })))
      }
      return okResponse(envelope(definitionDto()))
    })
    const jobs = createHttpProcessModelerJobs({
      endpoint: '/api/workflow/v1',
      headers: () => ({ Authorization: 'Bearer t' }),
      fetch: fetchMock,
    })
    const latest = await jobs.loadDefinition({ definitionKey: 'leave' })
    expect(latest).toMatchObject({ definitionKey: 'leave', version: 2, status: 'published' })
    expect(callAt(fetchMock, 0).url).toBe('/api/workflow/v1/wf/processes/leave')
    expect((callAt(fetchMock, 0).init.headers as Record<string, string>).Authorization).toBe('Bearer t')

    const history = await jobs.loadDefinition({ definitionKey: 'leave', version: 1 })
    expect(history).toMatchObject({ version: 1, status: 'published', name: '旧版' })
    expect(callAt(fetchMock, 1).url).toBe('/api/workflow/v1/wf/processes/leave?definition_version=1')

    const versions = await jobs.loadVersions('leave')
    expect(versions).toEqual([
      { version: 2, status: 'published', createdAt: '2026-12-21T08:00:00Z' },
      { version: 1, status: 'published', createdAt: '2026-12-20T08:00:00Z' },
    ])
    expect(callAt(fetchMock, 2).url).toBe('/api/workflow/v1/wf/processes/leave/versions')
  })

  it('版本清单非数组回落空数组', async () => {
    const jobs = createHttpProcessModelerJobs({
      fetch: makeFetch(() => ({
        ok: true,
        status: 200,
        json: async () => ({ code: 0, message: '', data: null }),
      }) as unknown as Response),
    })
    await expect(jobs.loadVersions('leave')).resolves.toEqual([])
  })

  it('保存草稿：体映射（空名称省略 / 有名称携带）与幂等头', async () => {
    const fetchMock = makeFetch(() => okResponse(envelope(definitionDto({ status: 'draft' }))))
    const jobs = createHttpProcessModelerJobs({ fetch: fetchMock })
    const result = await jobs.saveDraft({
      definitionKey: 'leave',
      name: '请假流程',
      xml: '<xml />',
      version: 2,
      idempotencyKey: 'wfd:00000001',
    })
    expect(result).toEqual({ version: 2, definitionKey: 'leave' })
    const first = callAt(fetchMock, 0)
    expect(first.url).toBe('/api/v1/wf/processes')
    expect((first.init.headers as Record<string, string>)['Idempotency-Key']).toBe('wfd:00000001')
    expect(JSON.parse(String(first.init.body))).toEqual({
      definition_key: 'leave',
      bpmn_xml: '<xml />',
      name: '请假流程',
    })

    await jobs.saveDraft({
      definitionKey: 'leave',
      name: '',
      xml: '<xml />',
      version: 2,
      idempotencyKey: 'wfd:00000002',
    })
    expect(JSON.parse(String(callAt(fetchMock, 1).init.body))).toEqual({
      definition_key: 'leave',
      bpmn_xml: '<xml />',
    })
  })

  it('发布：路径编码 / 无体 / 幂等头 / 结果缺省字段', async () => {
    const fetchMock = makeFetch(() => okResponse(envelope({ definition_version: 3 })))
    const jobs = createHttpProcessModelerJobs({ fetch: fetchMock })
    const result = await jobs.deploy({
      definitionKey: 'leave key',
      xml: '<xml />',
      version: 3,
      idempotencyKey: 'wfd:00000003',
    })
    expect(result).toEqual({ version: 3, definitionKey: undefined })
    const call = callAt(fetchMock, 0)
    expect(call.url).toBe('/api/v1/wf/processes/leave%20key/deploy')
    expect(call.init.body).toBeUndefined()
    expect((call.init.headers as Record<string, string>)['Idempotency-Key']).toBe('wfd:00000003')
  })

  it('保存 / 发布响应缺省数据时结果回落默认值', async () => {
    const jobs = createHttpProcessModelerJobs({
      fetch: makeFetch(() => okResponse(envelope(null))),
    })
    await expect(
      jobs.saveDraft({ definitionKey: 'leave', name: '', xml: '<xml />', version: 1, idempotencyKey: 'wfd:00000005' }),
    ).resolves.toEqual({ version: 0, definitionKey: undefined })
    await expect(
      jobs.deploy({ definitionKey: 'leave', xml: '<xml />', version: 2, idempotencyKey: 'wfd:00000006' }),
    ).resolves.toEqual({ version: 0, definitionKey: undefined })
  })

  it('60006 错误经适配器抛出并保留 elementId / errors / reason', async () => {
    const jobs = createHttpProcessModelerJobs({
      fetch: makeFetch(() =>
        okResponse(
          envelope(
            {
              reason: 'validation_failed',
              elementId: 't1',
              errors: [
                {
                  code: 'MISSING_REQUIRED_ATTRIBUTE',
                  message: '缺少属性',
                  elementId: 't1',
                  elementType: 'userTask',
                  property: 'bms:name',
                },
              ],
            },
            60006,
            'BPMN 校验未通过',
          ),
        ),
      ),
    })
    let caught: unknown
    try {
      await jobs.deploy({ definitionKey: 'leave', xml: '<xml />', version: 3, idempotencyKey: 'wfd:00000004' })
    } catch (error) {
      caught = error
    }
    expect(caught).toBeInstanceOf(WorkflowHttpError)
    expect(caught).toMatchObject({
      code: 60006,
      message: 'BPMN 校验未通过',
      reason: 'validation_failed',
      elementId: 't1',
    })
    expect((caught as WorkflowHttpError).errors).toEqual([
      {
        code: 'MISSING_REQUIRED_ATTRIBUTE',
        message: '缺少属性',
        elementId: 't1',
        elementType: 'userTask',
        property: 'bms:name',
      },
    ])
  })
})

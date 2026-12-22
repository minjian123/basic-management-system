/**
 * 工作流核对页本地 fetch 契约桩（开发态，不进构建产物）：
 *
 * - 按后端公开契约 DTO 的响应信封 `{ code, message, data }` 模拟审批流与流程建模器端点；
 * - 驱动宿主默认 HTTP 适配器走真实代码路径（非页面演示 jobs），并记录请求 URL / 方法 / 请求头 / 请求体；
 * - 支持审批 60003 / 60005 错误切换与建模器发布首次 60006（元素级明细）后重试成功。
 */

/** 核对页桩记录的一次请求。 */
export interface WorkflowCheckCall {
  /** HTTP 方法。 */
  method: string
  /** 完整地址。 */
  url: string
  /** 从 `/wf/` 起的子路径（不含查询串）。 */
  path: string
  /** 查询参数。 */
  query: Record<string, string>
  /** 请求头。 */
  headers: Record<string, string>
  /** 请求体（已解析；无体为 `undefined`）。 */
  body: unknown
}

/** 核对页桩状态（可在自检中切换错误场景）。 */
export interface WorkflowCheckStubState {
  /** 审批成功提交次数（用于刷新后追加记录）。 */
  approveCount: number
  /** 发布请求次数（首次 60006，第二次成功）。 */
  deployCount: number
  /** 下一次审批提交返回的业务错误。 */
  nextApprovalError: { code: number; message: string } | undefined
  /** 审批实例状态（撤回后为 `rejected`）。 */
  approvalStatus: 'running' | 'rejected'
}

/** 核对页 fetch 契约桩。 */
export interface WorkflowCheckStub {
  /** 可直接赋给 `globalThis.fetch` 的桩函数。 */
  fetch: typeof fetch
  /** 已记录请求（按时间顺序）。 */
  calls: WorkflowCheckCall[]
  /** 可调状态。 */
  state: WorkflowCheckStubState
  /** 重置记录与状态。 */
  reset(): void
}

/** 核对页合法 BPMN 快照（含 DI，供只读图与建模器加载）。 */
export const WORKFLOW_CHECK_BPMN_XML = [
  '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"',
  '  xmlns:bms="http://bms.local/schema/bpmn"',
  '  xmlns:bpmndi="http://www.omg.org/spec/BPMN/20100524/DI"',
  '  xmlns:dc="http://www.omg.org/spec/DD/20100524/DC"',
  '  xmlns:di="http://www.omg.org/spec/DD/20100524/DI" id="Definitions_Check" targetNamespace="http://bms.local/bpmn">',
  '  <bpmn:process id="Process_Check" isExecutable="true">',
  '    <bpmn:startEvent id="n1" name="发起" />',
  '    <bpmn:userTask id="n2" name="主管审批" bms:assigneeSource="subject-chain" bms:assigneeValue="dept-manager" bms:multiRule="all" />',
  '    <bpmn:userTask id="n3" name="财务审批" bms:assigneeSource="subject-chain" bms:assigneeValue="role:finance" bms:multiRule="any" />',
  '    <bpmn:endEvent id="n4" name="结束" />',
  '    <bpmn:sequenceFlow id="f1" sourceRef="n1" targetRef="n2" />',
  '    <bpmn:sequenceFlow id="f2" sourceRef="n2" targetRef="n3" />',
  '    <bpmn:sequenceFlow id="f3" sourceRef="n3" targetRef="n4" />',
  '  </bpmn:process>',
  '  <bpmndi:BPMNDiagram id="Diagram_Check">',
  '    <bpmndi:BPMNPlane id="Plane_Check" bpmnElement="Process_Check">',
  '      <bpmndi:BPMNShape id="n1_di" bpmnElement="n1"><dc:Bounds x="160" y="80" width="36" height="36" /></bpmndi:BPMNShape>',
  '      <bpmndi:BPMNShape id="n2_di" bpmnElement="n2"><dc:Bounds x="250" y="58" width="100" height="80" /></bpmndi:BPMNShape>',
  '      <bpmndi:BPMNShape id="n3_di" bpmnElement="n3"><dc:Bounds x="410" y="58" width="100" height="80" /></bpmndi:BPMNShape>',
  '      <bpmndi:BPMNShape id="n4_di" bpmnElement="n4"><dc:Bounds x="570" y="80" width="36" height="36" /></bpmndi:BPMNShape>',
  '      <bpmndi:BPMNEdge id="f1_di" bpmnElement="f1"><di:waypoint x="196" y="98" /><di:waypoint x="250" y="98" /></bpmndi:BPMNEdge>',
  '      <bpmndi:BPMNEdge id="f2_di" bpmnElement="f2"><di:waypoint x="350" y="98" /><di:waypoint x="410" y="98" /></bpmndi:BPMNEdge>',
  '      <bpmndi:BPMNEdge id="f3_di" bpmnElement="f3"><di:waypoint x="510" y="98" /><di:waypoint x="570" y="98" /></bpmndi:BPMNEdge>',
  '    </bpmndi:BPMNPlane>',
  '  </bpmndi:BPMNDiagram>',
  '</bpmn:definitions>',
].join('\n')

/** 核对页审批实例标识。 */
export const WORKFLOW_CHECK_INSTANCE_ID = 'wf-check-1'

/** 核对页流程定义标识。 */
export const WORKFLOW_CHECK_DEFINITION_KEY = 'leave_check'

/**
 * 构造业务响应（统一信封；业务失败亦 HTTP 200）。
 *
 * @param data 数据体。
 * @param code 业务码（缺省 0）。
 * @param message 消息。
 * @returns Response 兼容对象。
 */
function businessResponse(data: unknown, code = 0, message = ''): Response {
  return {
    ok: true,
    status: 200,
    json: async () => ({ code, message, data }),
  } as unknown as Response
}

/**
 * 构造 HTTP 失败响应（非 2xx 且无业务信封）。
 *
 * @param status HTTP 状态码。
 * @returns Response 兼容对象。
 */
function transportFailure(status: number): Response {
  return {
    ok: false,
    status,
    json: async () => {
      throw new Error('non-json')
    },
  } as unknown as Response
}

/**
 * 读取请求体（JSON 字符串解析；非字符串原样返回）。
 *
 * @param body 原始请求体。
 * @returns 解析后的请求体。
 */
function parseRequestBody(body: BodyInit | null | undefined): unknown {
  if (typeof body !== 'string' || body === '') {
    return undefined
  }
  try {
    return JSON.parse(body) as unknown
  } catch {
    return body
  }
}

/**
 * 创建工作流核对页 fetch 契约桩。
 *
 * @returns 状态化 fetch 桩。
 */
export function createWorkflowCheckStub(): WorkflowCheckStub {
  const calls: WorkflowCheckCall[] = []
  const state: WorkflowCheckStubState = {
    approveCount: 0,
    deployCount: 0,
    nextApprovalError: undefined,
    approvalStatus: 'running',
  }

  const stubFetch = (async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const url = String(input)
    const parsed = new URL(url, 'http://localhost')
    const wfIndex = parsed.pathname.indexOf('/wf/')
    const path = wfIndex >= 0 ? parsed.pathname.slice(wfIndex) : parsed.pathname
    const method = (init?.method ?? 'GET').toUpperCase()
    const headers: Record<string, string> = {}
    for (const [key, value] of Object.entries((init?.headers ?? {}) as Record<string, string>)) {
      headers[key] = value
    }
    const query: Record<string, string> = {}
    parsed.searchParams.forEach((value, key) => {
      query[key] = value
    })
    const body = parseRequestBody(init?.body)
    calls.push({ method, url, path, query, headers, body })

    if (method === 'GET' && path === `/wf/instances/${WORKFLOW_CHECK_INSTANCE_ID}`) {
      return businessResponse(buildInstanceDetail(state))
    }
    if (method === 'GET' && path === `/wf/instances/${WORKFLOW_CHECK_INSTANCE_ID}/records`) {
      return businessResponse(buildRecordsPage(query, state))
    }
    if (method === 'GET' && path === '/wf/tasks/todo') {
      return businessResponse(buildTodoPage(query, state))
    }
    if (method === 'POST' && path === '/wf/tasks/t-check-1/approve') {
      if (state.nextApprovalError !== undefined) {
        const failure = state.nextApprovalError
        state.nextApprovalError = undefined
        return businessResponse({ reason: 'check_stub' }, failure.code, failure.message)
      }
      const record = body !== null && typeof body === 'object' ? (body as Record<string, unknown>) : {}
      if (record.action === 'approve') {
        state.approveCount += 1
      }
      return businessResponse(buildSummary(state))
    }
    if (method === 'POST' && path === '/wf/tasks/t-check-1/transfer') {
      return businessResponse(buildSummary(state))
    }
    if (method === 'POST' && path === `/wf/instances/${WORKFLOW_CHECK_INSTANCE_ID}/withdraw`) {
      state.approvalStatus = 'rejected'
      return businessResponse(buildSummary(state))
    }
    if (method === 'GET' && path === `/wf/processes/${WORKFLOW_CHECK_DEFINITION_KEY}/versions`) {
      return businessResponse(buildVersions())
    }
    if (method === 'GET' && path === '/wf/service-task-handlers') {
      return businessResponse(buildServiceTaskHandlers())
    }
    if (method === 'POST' && path === '/wf/expressions/context') {
      return businessResponse(buildExpressionContext())
    }
    if (method === 'POST' && path === '/wf/expressions/validate') {
      return businessResponse(buildExpressionValidate(body))
    }
    if (method === 'GET' && path === `/wf/processes/${WORKFLOW_CHECK_DEFINITION_KEY}`) {
      return businessResponse(buildDefinition(query.definition_version, state))
    }
    if (method === 'POST' && path === '/wf/processes') {
      return businessResponse(buildDefinitionSave())
    }
    if (method === 'POST' && path === `/wf/processes/${WORKFLOW_CHECK_DEFINITION_KEY}/deploy`) {
      state.deployCount += 1
      if (state.deployCount === 1) {
        return businessResponse(
          {
            reason: 'validation_failed',
            elementId: 'n2',
            errors: [
              {
                code: 'MISSING_REQUIRED_ATTRIBUTE',
                message: '用户任务缺少审批人取值',
                elementId: 'n2',
                elementType: 'userTask',
                property: 'bms:assigneeValue',
              },
              {
                code: 'DUPLICATE_ID',
                message: '元素标识重复',
                elementId: 'n3',
                elementType: 'userTask',
              },
            ],
            errors_truncated: false,
          },
          60006,
          'BPMN 校验未通过',
        )
      }
      return businessResponse(buildDeployedDefinition())
    }
    return transportFailure(404)
  }) as typeof fetch

  return {
    fetch: stubFetch,
    calls,
    state,
    reset(): void {
      calls.length = 0
      state.approveCount = 0
      state.deployCount = 0
      state.nextApprovalError = undefined
      state.approvalStatus = 'running'
    },
  }
}

/** 服务任务处理器清单响应（契约桩）。 */
function buildServiceTaskHandlers(): Record<string, unknown> {
  return {
    handlers: [
      {
        handler_key: 'platform.echo',
        name: '回显处理器',
        description: '将入参 value 原样回显到出参 echo',
        implementation: 'in_process',
        capability_name: null,
        input_fields: [{ name: 'value', type: 'any', required: false, description: '任意 JSON 值' }],
        output_fields: [{ name: 'echo', type: 'any', required: true, description: '回显值' }],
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
  }
}

/** 表达式上下文目录响应（契约桩）。 */
function buildExpressionContext(): Record<string, unknown> {
  return {
    variables: [
      { name: 'business_type', type: 'string', source: 'context', readonly: true },
      { name: 'amount', type: 'number', source: 'declared', readonly: false },
      { name: 'form.amount', type: 'any', source: 'form', readonly: true },
    ],
    functions: [
      { name: 'str', signature: 'str(x: any) -> string', return_type: 'string', description: '转为文本' },
      { name: 'len', signature: 'len(x: string|list|object) -> number', return_type: 'number', description: '返回长度' },
    ],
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
  }
}

/** 表达式校验响应（契约桩：含 bad / import 返回问题）。 */
function buildExpressionValidate(body: unknown): Record<string, unknown> {
  const record = body !== null && typeof body === 'object' ? (body as Record<string, unknown>) : {}
  const expression = typeof record.expression === 'string' ? record.expression : ''
  const kind = typeof record.kind === 'string' ? record.kind : 'condition'
  if (expression.includes('bad') || expression.includes('import')) {
    return {
      valid: false,
      kind,
      errors: [
        {
          code: 'EXPRESSION_UNKNOWN_VARIABLE',
          message: '表达式引用了未声明的变量：bad',
          line: 1,
          column: 1,
          offset: 0,
          length: 3,
          variable: 'bad',
        },
      ],
    }
  }
  return { valid: true, kind, errors: [] }
}

/**
 * 构造实例详情响应。
 *
 * @param state 桩状态。
 * @returns 实例详情 DTO。
 */
function buildInstanceDetail(state: WorkflowCheckStubState): Record<string, unknown> {
  const status = state.approvalStatus
  return {
    id: WORKFLOW_CHECK_INSTANCE_ID,
    definition_key: WORKFLOW_CHECK_DEFINITION_KEY,
    definition_version: 2,
    business_type: 'generic_doc',
    business_id: 'doc-1',
    initiator_id: 'u1',
    initiator_name: '张三',
    status,
    current_node_id: status === 'running' ? 'n2' : '',
    current_node_name: status === 'running' ? '主管审批' : '',
    started_at: '2026-12-22T09:00:00Z',
    ended_at: status === 'rejected' ? '2026-12-22T10:00:00Z' : null,
    bpmn_xml: WORKFLOW_CHECK_BPMN_XML,
    abnormal_reason: null,
    nodes: [
      {
        node_id: 'n1',
        name: '发起',
        node_type: 'userTask',
        status: 'done',
        assignees: [{ user_id: 'u1', name: '张三' }],
        signed: false,
        signed_done: 0,
        signed_total: 0,
        time: '2026-12-22T09:00:00Z',
        deadline: null,
        rejected_target: null,
      },
      {
        node_id: 'n2',
        name: '主管审批',
        node_type: 'userTask',
        status: status === 'running' ? 'active' : 'skipped',
        assignees: [
          { user_id: 'u1', name: '张三' },
          { user_id: 'u2', name: '李四' },
        ],
        signed: true,
        signed_done: 1,
        signed_total: 2,
        time: '2026-12-22T09:30:00Z',
        deadline: '2026-12-23T09:00:00Z',
        rejected_target: null,
      },
      {
        node_id: 'n3',
        name: '财务审批',
        node_type: 'userTask',
        status: 'pending',
        assignees: [],
        signed: false,
        signed_done: 0,
        signed_total: 0,
        time: null,
        deadline: null,
        rejected_target: null,
      },
    ],
    withdrawable: status === 'running',
    approvable: status === 'running',
  }
}

/**
 * 构造审批记录分页响应。
 *
 * @param query 查询参数。
 * @param state 桩状态。
 * @returns 分页 DTO。
 */
function buildRecordsPage(query: Record<string, string>, state: WorkflowCheckStubState): Record<string, unknown> {
  const page = Number(query.page ?? '1')
  if (page > 1) {
    return { list: [], total: baseRecords().length, page, size: Number(query.size ?? '200') }
  }
  const records = baseRecords()
  if (state.approveCount > 0) {
    records.push({
      id: 'r3',
      instance_id: WORKFLOW_CHECK_INSTANCE_ID,
      task_id: 't-check-1',
      node_instance_id: 'ni-2',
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
      target_task_id: null,
      created_at: '2026-12-22T09:40:00Z',
    })
  }
  return {
    list: records,
    total: records.length,
    page,
    size: Number(query.size ?? '200'),
  }
}

/**
 * 基础记录集合（按调用返回新数组，防修改共享夹具）。
 *
 * @returns 记录 DTO 列表。
 */
function baseRecords(): Record<string, unknown>[] {
  return [
    {
      id: 'r1',
      instance_id: WORKFLOW_CHECK_INSTANCE_ID,
      task_id: null,
      node_instance_id: null,
      node_id: 'n1',
      node_name: '发起',
      assignee_id: 'u1',
      assignee_name: '张三',
      action: 'comment',
      comment: '提交申请',
      attachments: [],
      target_node_id: null,
      transfer_to_id: null,
      transfer_to_name: null,
      target_task_id: null,
      created_at: '2026-12-22T09:00:00Z',
    },
    {
      id: 'r2',
      instance_id: WORKFLOW_CHECK_INSTANCE_ID,
      task_id: 't-check-1',
      node_instance_id: 'ni-2',
      node_id: 'n2',
      node_name: '主管审批',
      assignee_id: 'u2',
      assignee_name: '李四',
      action: 'transfer',
      comment: '转办说明',
      attachments: [],
      target_node_id: null,
      transfer_to_id: 'u1',
      transfer_to_name: '张三',
      target_task_id: 't-check-1',
      created_at: '2026-12-22T09:10:00Z',
    },
  ]
}

/**
 * 构造待办分页响应。
 *
 * @param query 查询参数。
 * @param state 桩状态。
 * @returns 分页 DTO。
 */
function buildTodoPage(query: Record<string, string>, state: WorkflowCheckStubState): Record<string, unknown> {
  const page = Number(query.page ?? '1')
  if (page > 1 || state.approvalStatus !== 'running') {
    return { list: [], total: 0, page, size: Number(query.size ?? '200') }
  }
  return {
    list: [
      {
        id: 't-check-1',
        instance_id: WORKFLOW_CHECK_INSTANCE_ID,
        node_instance_id: 'ni-2',
        node_id: 'n2',
        node_name: '主管审批',
        assignee_id: 'u1',
        assignee_name: '张三',
        status: 'pending',
        deadline: '2026-12-23T09:00:00Z',
        completed_at: null,
        created_at: '2026-12-22T09:30:00Z',
        instance: buildSummary(state),
      },
    ],
    total: 1,
    page,
    size: Number(query.size ?? '200'),
  }
}

/**
 * 构造实例摘要响应。
 *
 * @param state 桩状态。
 * @returns 实例摘要 DTO。
 */
function buildSummary(state: WorkflowCheckStubState): Record<string, unknown> {
  const status = state.approvalStatus
  return {
    id: WORKFLOW_CHECK_INSTANCE_ID,
    definition_key: WORKFLOW_CHECK_DEFINITION_KEY,
    definition_version: 2,
    business_type: 'generic_doc',
    business_id: 'doc-1',
    initiator_id: 'u1',
    initiator_name: '张三',
    status,
    current_node_id: status === 'running' ? 'n2' : '',
    current_node_name: status === 'running' ? '主管审批' : '',
    started_at: '2026-12-22T09:00:00Z',
    ended_at: status === 'rejected' ? '2026-12-22T10:00:00Z' : null,
  }
}

/**
 * 构造版本历史响应。
 *
 * @returns 版本摘要列表。
 */
function buildVersions(): Record<string, unknown>[] {
  return [
    {
      id: 'pv2',
      definition_key: WORKFLOW_CHECK_DEFINITION_KEY,
      name: '请假流程',
      definition_version: 2,
      status: 'published',
      remark: null,
      published_at: '2026-12-21T09:00:00Z',
      offline_at: null,
      created_at: '2026-12-21T08:00:00Z',
      updated_at: '2026-12-21T09:00:00Z',
    },
    {
      id: 'pv1',
      definition_key: WORKFLOW_CHECK_DEFINITION_KEY,
      name: '请假流程（旧版）',
      definition_version: 1,
      status: 'offline',
      remark: null,
      published_at: '2026-12-20T09:00:00Z',
      offline_at: '2026-12-21T09:00:00Z',
      created_at: '2026-12-20T08:00:00Z',
      updated_at: '2026-12-21T09:00:00Z',
    },
  ]
}

/**
 * 构造定义详情响应。
 *
 * @param version 版本查询值。
 * @param state 桩状态。
 * @returns 定义详情 DTO。
 */
function buildDefinition(version: string | undefined, state: WorkflowCheckStubState): Record<string, unknown> {
  const isHistory = version === '1'
  const currentVersion = state.deployCount > 0 ? 3 : 2
  const actualVersion = isHistory ? 1 : currentVersion
  const name = isHistory ? '请假流程（历史）' : '请假流程'
  const xml = isHistory ? WORKFLOW_CHECK_BPMN_XML.replace('主管审批', '初审') : WORKFLOW_CHECK_BPMN_XML
  return {
    id: `pv${actualVersion}`,
    definition_key: WORKFLOW_CHECK_DEFINITION_KEY,
    name,
    definition_version: actualVersion,
    status: 'published',
    remark: null,
    published_at: '2026-12-21T09:00:00Z',
    offline_at: null,
    created_at: '2026-12-21T08:00:00Z',
    updated_at: '2026-12-21T09:00:00Z',
    bpmn_xml: xml,
  }
}

/**
 * 构造保存草稿响应。
 *
 * @returns 草稿详情 DTO。
 */
function buildDefinitionSave(): Record<string, unknown> {
  return {
    id: 'pv2',
    definition_key: WORKFLOW_CHECK_DEFINITION_KEY,
    name: '请假流程',
    definition_version: 2,
    status: 'draft',
    remark: null,
    published_at: null,
    offline_at: null,
    created_at: '2026-12-21T08:00:00Z',
    updated_at: '2026-12-22T09:00:00Z',
    bpmn_xml: WORKFLOW_CHECK_BPMN_XML,
  }
}

/**
 * 构造发布成功响应。
 *
 * @returns 已发布详情 DTO。
 */
function buildDeployedDefinition(): Record<string, unknown> {
  return {
    id: 'pv3',
    definition_key: WORKFLOW_CHECK_DEFINITION_KEY,
    name: '请假流程',
    definition_version: 3,
    status: 'published',
    remark: null,
    published_at: '2026-12-22T09:00:00Z',
    offline_at: null,
    created_at: '2026-12-22T08:00:00Z',
    updated_at: '2026-12-22T09:00:00Z',
    bpmn_xml: WORKFLOW_CHECK_BPMN_XML,
  }
}

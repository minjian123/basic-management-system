/**
 * 审批流展示 HTTP 适配器：把后端 `/api/v1/wf/*` 接到 `ApprovalJobs` 注入面。
 *
 * - 取数：实例详情（含节点序列 / 当前节点 / 固定版本 XML / 可操作标记）、审批记录（自动翻页）、当前待办（业务键筛选匹配）；
 * - 提交：同意 / 驳回（三去向，含保留终止哨兵 `__terminate__`）/ 评论 / 转办 / 撤回，统一携带 `Idempotency-Key`；
 * - 响应字段映射到 `ApprovalInstanceInput` / `ApprovalRecordInput` / `ApprovalTaskInput` 运行态口径；
 * - 只读图消费详情下发的带 DI `bpmn_xml`；图片通路不注入（后端无图片端点）。
 */

import {
  APPROVAL_REJECT_TERMINATE_TARGET,
  type ApprovalAction,
  type ApprovalAttachment,
  type ApprovalInstance,
  type ApprovalInstanceInput,
  type ApprovalInstanceStatus,
  type ApprovalJobs,
  type ApprovalNodeInput,
  type ApprovalNodeStatus,
  type ApprovalRecordInput,
  type ApprovalSubmitPayload,
  type ApprovalSubmitResult,
  type ApprovalTaskInput,
} from '@bms/core'

import {
  asNumber,
  asOptionalText,
  asText,
  asWorkflowRecord,
  createWorkflowHttpClient,
  WorkflowHttpError,
  type WorkflowHttpOptions,
} from './workflowHttp'

/** 审批流适配器选项。 */
export interface ApprovalHttpOptions extends WorkflowHttpOptions {
  /** 审批记录每页条数（缺省 200，匹配后端分页上限）。 */
  recordPageSize?: number
  /** 审批记录最多拉取条数（缺省 2000）。 */
  maxRecords?: number
  /** 待办列表每页条数（缺省 200）。 */
  todoPageSize?: number
  /** 待办列表最多翻页数（缺省 5）。 */
  todoMaxPages?: number
}

/** 审批动作闭集（用于映射防御）。 */
const APPROVAL_ACTIONS: readonly ApprovalAction[] = ['approve', 'reject', 'withdraw', 'transfer', 'comment']

/** 实例状态闭集。 */
const INSTANCE_STATUSES: readonly ApprovalInstanceStatus[] = ['running', 'finished', 'rejected', 'abnormal']

/** 节点状态闭集。 */
const NODE_STATUSES: readonly ApprovalNodeStatus[] = ['done', 'active', 'pending', 'rejected', 'skipped']

/**
 * 映射实例状态（缺省 / 非法回落 `running`）。
 *
 * @param value 原始值。
 * @returns 实例状态。
 */
function mapInstanceStatus(value: unknown): ApprovalInstanceStatus {
  return typeof value === 'string' && INSTANCE_STATUSES.includes(value as ApprovalInstanceStatus)
    ? (value as ApprovalInstanceStatus)
    : 'running'
}

/**
 * 映射节点状态（缺省 / 非法回落 `pending`）。
 *
 * @param value 原始值。
 * @returns 节点状态。
 */
function mapNodeStatus(value: unknown): ApprovalNodeStatus {
  return typeof value === 'string' && NODE_STATUSES.includes(value as ApprovalNodeStatus)
    ? (value as ApprovalNodeStatus)
    : 'pending'
}

/**
 * 映射审批动作（缺省 / 非法回落 `comment`）。
 *
 * @param value 原始值。
 * @returns 审批动作。
 */
function mapAction(value: unknown): ApprovalAction {
  return typeof value === 'string' && APPROVAL_ACTIONS.includes(value as ApprovalAction)
    ? (value as ApprovalAction)
    : 'comment'
}

/**
 * 映射审批人项。
 *
 * @param raw 原始项。
 * @returns 审批人。
 */
function mapAssignee(raw: unknown): { id: string; name: string } {
  const item = asWorkflowRecord(raw) ?? {}
  return { id: asText(item.user_id), name: asText(item.name) }
}

/**
 * 映射节点序列项。
 *
 * @param raw 原始项。
 * @returns 节点装载输入。
 */
function mapNode(raw: unknown): ApprovalNodeInput {
  const node = asWorkflowRecord(raw) ?? {}
  const assignees = Array.isArray(node.assignees) ? node.assignees.map((item) => mapAssignee(item)) : []
  return {
    nodeId: asText(node.node_id),
    name: asText(node.name),
    status: mapNodeStatus(node.status),
    assignees,
    signed: node.signed === true,
    signedDone: asNumber(node.signed_done),
    signedTotal: asNumber(node.signed_total),
    time: asOptionalText(node.time),
    rejectedTarget: asOptionalText(node.rejected_target),
  }
}

/**
 * 映射实例详情响应到装载输入。
 *
 * @param raw 响应数据体。
 * @returns 实例装载输入。
 */
export function mapInstanceDetail(raw: unknown): ApprovalInstanceInput {
  const data = asWorkflowRecord(raw) ?? {}
  const nodes = Array.isArray(data.nodes) ? data.nodes.map((item) => mapNode(item)) : []
  return {
    id: asText(data.id),
    status: mapInstanceStatus(data.status),
    currentNodeId: asOptionalText(data.current_node_id),
    nodes,
    bpmnXml: asText(data.bpmn_xml),
    initiatorId: asOptionalText(data.initiator_id),
    initiatorName: asOptionalText(data.initiator_name),
    businessType: asOptionalText(data.business_type),
    businessId: asOptionalText(data.business_id),
    startedAt: asOptionalText(data.started_at),
    finishedAt: asOptionalText(data.ended_at),
    withdrawable: data.withdrawable === true,
    approvable: data.approvable === true,
  }
}

/**
 * 映射审批附件项。
 *
 * @param raw 原始项。
 * @returns 附件。
 */
function mapAttachment(raw: unknown): ApprovalAttachment {
  const item = asWorkflowRecord(raw) ?? {}
  const fileId = asText(item.file_id)
  return {
    id: fileId,
    fileId: asOptionalText(fileId),
    name: asText(item.name),
    url: asOptionalText(item.url),
    size: typeof item.size === 'number' ? item.size : undefined,
  }
}

/**
 * 映射审批记录项。
 *
 * @param raw 原始项。
 * @returns 记录装载输入。
 */
export function mapRecordItem(raw: unknown): ApprovalRecordInput {
  const item = asWorkflowRecord(raw) ?? {}
  const action = mapAction(item.action)
  const attachments = Array.isArray(item.attachments) ? item.attachments.map((entry) => mapAttachment(entry)) : []
  const target =
    action === 'transfer'
      ? (asOptionalText(item.transfer_to_name) ?? asOptionalText(item.transfer_to_id))
      : asOptionalText(item.target_node_id)
  return {
    id: asText(item.id),
    nodeId: asText(item.node_id),
    nodeName: asText(item.node_name),
    assigneeId: asText(item.assignee_id),
    assigneeName: asText(item.assignee_name),
    action,
    comment: asText(item.comment),
    attachments,
    createdAt: asText(item.created_at),
    target,
  }
}

/**
 * 映射待办条目。
 *
 * @param raw 原始项。
 * @param instance 已装载实例（用于会签标记回填）。
 * @returns 待办装载输入；任务标识缺失时返回 `undefined`。
 */
export function mapTaskItem(raw: unknown, instance?: ApprovalInstance): ApprovalTaskInput | undefined {
  const item = asWorkflowRecord(raw) ?? {}
  const taskId = asText(item.id)
  if (taskId === '') {
    return undefined
  }
  const nodeId = asText(item.node_id)
  const node = instance?.nodes.find((candidate) => candidate.nodeId === nodeId)
  return {
    taskId,
    nodeId,
    nodeName: asText(item.node_name),
    signed: node?.signed === true,
    deadline: asOptionalText(item.deadline),
    assignees: [{ id: asText(item.assignee_id), name: asText(item.assignee_name) }],
  }
}

/**
 * 映射提交响应摘要。
 *
 * @param raw 响应数据体。
 * @returns 提交结果。
 */
function mapSummaryResult(raw: unknown): ApprovalSubmitResult {
  const data = asWorkflowRecord(raw) ?? {}
  return {
    instanceId: asOptionalText(data.id),
    status: mapInstanceStatus(data.status),
    currentNodeId: asOptionalText(data.current_node_id),
  }
}

/** 单次提交的请求描述。 */
export interface ApprovalHttpRequest {
  /** 子路径。 */
  path: string
  /** 请求体。 */
  body: Record<string, unknown>
  /** 幂等键。 */
  idempotencyKey: string
}

/**
 * 组装审批动作请求（路径 / 请求体 / 幂等键）。
 *
 * @param payload 提交载荷（含动作、任务 / 实例、意见、目标、幂等键）。
 * @param lastInstanceId 最近一次装载实例标识（撤回缺省兜底）。
 * @returns 请求描述。
 */
export function buildApprovalRequest(payload: ApprovalSubmitPayload, lastInstanceId = ''): ApprovalHttpRequest {
  const taskId = payload.taskId ?? ''
  if (payload.action === 'withdraw') {
    const instanceId = asOptionalText(payload.instanceId) ?? asOptionalText(lastInstanceId)
    if (instanceId === undefined) {
      throw new WorkflowHttpError(10001, '缺少实例标识')
    }
    const body: Record<string, unknown> = {}
    if (asOptionalText(payload.comment) !== undefined) {
      body.comment = payload.comment
    }
    return {
      path: `/wf/instances/${encodeURIComponent(instanceId)}/withdraw`,
      body,
      idempotencyKey: payload.idempotencyKey,
    }
  }
  if (taskId === '') {
    throw new WorkflowHttpError(10001, '缺少任务标识')
  }
  if (payload.action === 'transfer') {
    const target = asOptionalText(payload.target)
    if (target === undefined) {
      throw new WorkflowHttpError(10001, '缺少转办对象')
    }
    const body: Record<string, unknown> = { target_user_id: target }
    if (asOptionalText(payload.comment) !== undefined) {
      body.comment = payload.comment
    }
    return {
      path: `/wf/tasks/${encodeURIComponent(taskId)}/transfer`,
      body,
      idempotencyKey: payload.idempotencyKey,
    }
  }
  const body: Record<string, unknown> = { action: payload.action }
  if (asOptionalText(payload.comment) !== undefined) {
    body.comment = payload.comment
  }
  if (payload.action === 'reject') {
    const target = payload.target ?? ''
    if (target === APPROVAL_REJECT_TERMINATE_TARGET) {
      body.reject_mode = 'terminate'
    } else if (target !== '') {
      body.reject_mode = 'node'
      body.target_node_id = target
    } else {
      body.reject_mode = 'previous'
    }
  }
  return {
    path: `/wf/tasks/${encodeURIComponent(taskId)}/approve`,
    body,
    idempotencyKey: payload.idempotencyKey,
  }
}

/**
 * 规范化正整数配置（非法回落缺省值）。
 *
 * @param value 原始值。
 * @param fallback 缺省值。
 * @returns 正整数。
 */
function positiveInt(value: number | undefined, fallback: number): number {
  return typeof value === 'number' && Number.isFinite(value) && value >= 1 ? Math.trunc(value) : fallback
}

/**
 * 创建审批流 HTTP 处理函数集。
 *
 * @param options 适配器选项。
 * @returns `ApprovalJobs` 处理函数集。
 */
export function createHttpApprovalJobs(options: ApprovalHttpOptions = {}): ApprovalJobs {
  const http = createWorkflowHttpClient(options)
  const recordPageSize = positiveInt(options.recordPageSize, 200)
  const maxRecords = positiveInt(options.maxRecords, 2000)
  const todoPageSize = positiveInt(options.todoPageSize, 200)
  const todoMaxPages = positiveInt(options.todoMaxPages, 5)
  let lastInstanceId = ''

  return {
    loadInstance: async ({ instanceId }): Promise<ApprovalInstanceInput> => {
      const raw = await http.request<unknown>('GET', `/wf/instances/${encodeURIComponent(instanceId)}`)
      const mapped = mapInstanceDetail(raw)
      lastInstanceId = mapped.id !== '' ? mapped.id : instanceId
      return mapped
    },
    loadRecords: async ({ instanceId }): Promise<ApprovalRecordInput[]> => {
      const records: ApprovalRecordInput[] = []
      const maxPages = Math.max(1, Math.ceil(maxRecords / recordPageSize))
      for (let page = 1; page <= maxPages; page += 1) {
        const raw = await http.request<unknown>('GET', `/wf/instances/${encodeURIComponent(instanceId)}/records`, {
          query: { page, size: recordPageSize },
        })
        const data = asWorkflowRecord(raw) ?? {}
        const list = Array.isArray(data.list) ? data.list : []
        for (const item of list) {
          if (records.length >= maxRecords) {
            break
          }
          records.push(mapRecordItem(item))
        }
        if (list.length === 0 || records.length >= asNumber(data.total) || records.length >= maxRecords) {
          break
        }
      }
      return records
    },
    loadTask: async ({ instanceId, instance }): Promise<ApprovalTaskInput | undefined> => {
      const baseQuery: Record<string, unknown> = { size: todoPageSize }
      if (instance?.businessType !== undefined && instance.businessType !== '') {
        baseQuery.business_type = instance.businessType
      }
      if (instance?.businessId !== undefined && instance.businessId !== '') {
        baseQuery.business_id = instance.businessId
      }
      for (let page = 1; page <= todoMaxPages; page += 1) {
        const raw = await http.request<unknown>('GET', '/wf/tasks/todo', {
          query: { ...baseQuery, page },
        })
        const data = asWorkflowRecord(raw) ?? {}
        const list = Array.isArray(data.list) ? data.list : []
        let fallback: Record<string, unknown> | undefined
        for (const entry of list) {
          const item = asWorkflowRecord(entry)
          if (item === undefined || asText(item.instance_id) !== instanceId || asText(item.status) !== 'pending') {
            continue
          }
          if (instance?.currentNodeId !== undefined && asText(item.node_id) === instance.currentNodeId) {
            return mapTaskItem(item, instance)
          }
          fallback ??= item
        }
        if (fallback !== undefined) {
          return mapTaskItem(fallback, instance)
        }
        if (list.length === 0 || page * todoPageSize >= asNumber(data.total)) {
          break
        }
      }
      return undefined
    },
    submit: async (payload): Promise<ApprovalSubmitResult> => {
      const request = buildApprovalRequest(payload, lastInstanceId)
      const raw = await http.request<unknown>('POST', request.path, {
        body: request.body,
        idempotencyKey: request.idempotencyKey,
      })
      return mapSummaryResult(raw)
    },
  }
}

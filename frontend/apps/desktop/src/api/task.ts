/**
 * 任务调度端点封装：`/api/v1/tasks`（任务定义 / 启停 / 手动触发 / 执行记录）。
 *
 * 服务段寻址与统一解包由宿主请求层承担（不自拼服务前缀）；请求 / 响应类型取 `@bms/api_types`
 * 的 `platform` 命名空间（契约生成类型，禁止手写漂移）。
 */

import type { platform } from '@bms/api_types'

import { del, get, post, put } from './request'

import type { SnowflakeId } from './user'

type Schemas = platform.components['schemas']

/** 任务定义。 */
export type TaskItem = Schemas['TaskItem']
/** 任务列表分页。 */
export type TaskPage = Schemas['TaskPage']
/** 执行记录。 */
export type TaskLogItem = Schemas['TaskLogItem']
/** 执行记录分页。 */
export type TaskLogPage = Schemas['TaskLogPage']
/** 新建任务请求。 */
export type TaskCreateRequest = Schemas['TaskCreateRequest']
/** 修改任务请求（乐观锁版本必填）。 */
export type TaskUpdateRequest = Schemas['TaskUpdateRequest']
/** 手动触发结果。 */
export type TaskTriggerResult = Schemas['TaskTriggerResult']

/** 任务列表查询参数（名称 / 状态筛选 + 分页）。 */
export interface TaskListParams {
  /** 任务名关键字（模糊匹配）。 */
  name?: string
  /** 状态（enabled / disabled）。 */
  status?: string
  /** 页码（从 1 起）。 */
  page?: number
  /** 每页条数。 */
  size?: number
}

/** 执行记录查询参数（状态筛选 + 分页）。 */
export interface TaskLogParams {
  /** 执行状态（running / success / failed / skipped）。 */
  status?: string
  /** 页码（从 1 起）。 */
  page?: number
  /** 每页条数。 */
  size?: number
}

/**
 * 任务列表（分页 + 名称 / 状态筛选）。
 *
 * @param params 查询参数。
 */
export function listTasks(params: TaskListParams = {}): Promise<TaskPage> {
  return get<TaskPage>('platform', '/tasks', { ...params })
}

/**
 * 新建任务（cron / 参数 / 执行体白名单由后端强制校验）。
 *
 * @param body 新建请求。
 */
export function createTask(body: TaskCreateRequest): Promise<TaskItem> {
  return post<TaskItem>('platform', '/tasks', body)
}

/**
 * 修改任务（乐观锁：版本不匹配即并发冲突）。
 *
 * @param taskId 任务主键。
 * @param body 修改请求。
 */
export function updateTask(taskId: SnowflakeId, body: TaskUpdateRequest): Promise<TaskItem> {
  return put<TaskItem>('platform', `/tasks/${taskId}`, body)
}

/**
 * 删除任务（软删除；执行记录保留）。
 *
 * @param taskId 任务主键。
 */
export function deleteTask(taskId: SnowflakeId): Promise<null> {
  return del<null>('platform', `/tasks/${taskId}`)
}

/**
 * 启用定时调度。
 *
 * @param taskId 任务主键。
 */
export function enableTask(taskId: SnowflakeId): Promise<TaskItem> {
  return post<TaskItem>('platform', `/tasks/${taskId}/enable`)
}

/**
 * 停用定时调度。
 *
 * @param taskId 任务主键。
 */
export function disableTask(taskId: SnowflakeId): Promise<TaskItem> {
  return post<TaskItem>('platform', `/tasks/${taskId}/disable`)
}

/**
 * 手动触发一次（不受启停状态限制；冷却窗口内由后端拒绝）。
 *
 * @param taskId 任务主键。
 */
export function triggerTask(taskId: SnowflakeId): Promise<TaskTriggerResult> {
  return post<TaskTriggerResult>('platform', `/tasks/${taskId}/trigger`)
}

/**
 * 执行记录（分页，按开始时间倒序；可按执行状态筛选）。
 *
 * @param taskId 任务主键。
 * @param params 查询参数。
 */
export function listTaskLogs(taskId: SnowflakeId, params: TaskLogParams = {}): Promise<TaskLogPage> {
  return get<TaskLogPage>('platform', `/tasks/${taskId}/logs`, { ...params })
}

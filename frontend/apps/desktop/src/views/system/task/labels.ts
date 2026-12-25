/** 任务调度页文案与格式化映射（状态、执行记录、触发来源、时间、耗时、摘要与场景化错误提示）。 */

import type { TaskLogItem } from '@/api/task'

/** 任务状态选项。 */
export const TASK_STATUS_OPTIONS: ReadonlyArray<{ label: string; value: 'enabled' | 'disabled' }> = [
  { label: '启用', value: 'enabled' },
  { label: '停用', value: 'disabled' },
]

/** 执行记录状态筛选项（空串 = 全部）。 */
export const TASK_LOG_STATUS_OPTIONS: ReadonlyArray<{ label: string; value: '' | 'running' | 'success' | 'failed' | 'skipped' }> = [
  { label: '全部', value: '' },
  { label: '运行中', value: 'running' },
  { label: '成功', value: 'success' },
  { label: '失败', value: 'failed' },
  { label: '跳过', value: 'skipped' },
]

/**
 * 任务状态文案。
 *
 * @param status 状态取值。
 */
export function taskStatusLabel(status: string | null | undefined): string {
  return status === 'disabled' ? '停用' : '启用'
}

/**
 * 执行记录状态文案。
 *
 * @param status 执行状态取值。
 */
export function taskLogStatusLabel(status: string | null | undefined): string {
  if (status === 'running') {
    return '运行中'
  }
  if (status === 'success') {
    return '成功'
  }
  if (status === 'failed') {
    return '失败'
  }
  if (status === 'skipped') {
    return '跳过'
  }
  return status ?? '—'
}

/**
 * 执行记录状态标签语义色。
 *
 * @param status 执行状态取值。
 */
export function taskLogStatusTag(status: string | null | undefined): 'warning' | 'success' | 'danger' | 'info' {
  if (status === 'running') {
    return 'warning'
  }
  if (status === 'success') {
    return 'success'
  }
  if (status === 'failed') {
    return 'danger'
  }
  return 'info'
}

/**
 * 触发来源文案。
 *
 * @param source 触发来源（schedule / manual）。
 */
export function triggerSourceLabel(source: string | null | undefined): string {
  if (source === 'schedule') {
    return '定时'
  }
  if (source === 'manual') {
    return '手动'
  }
  return source ?? '—'
}

/**
 * 时间展示（UTC 原文 → `YYYY-MM-DD HH:mm:ss`；空值显示 `—`）。
 *
 * @param value UTC 时间字符串或空值。
 */
export function formatUtcDateTime(value: string | null | undefined): string {
  if (value === null || value === undefined || value === '') {
    return '—'
  }
  return value.replace('T', ' ').slice(0, 19)
}

/**
 * 耗时展示（毫秒）；空值显示 `—`。
 *
 * @param value 耗时（毫秒）。
 */
export function formatCostTime(value: number | null | undefined): string {
  if (value === null || value === undefined) {
    return '—'
  }
  return `${value} ms`
}

/**
 * 执行记录摘要：失败取错误信息，成功 / 跳过取结果摘要，其余为空。
 *
 * @param log 执行记录（取状态、错误信息与结果摘要）。
 */
export function logSummary(
  log: Pick<TaskLogItem, 'status' | 'error_msg' | 'result'>,
): string {
  if (log.status === 'failed') {
    return log.error_msg ?? '—'
  }
  if (log.status === 'success' || log.status === 'skipped') {
    return log.result ?? '—'
  }
  return '—'
}

/**
 * 任务参数即时校验（空串合法；非空须解析为 JSON 对象或数组）。
 *
 * @param raw 参数原文。
 * @returns 错误文案；合法返回空串。
 */
export function validateTaskArgs(raw: string): string {
  const text = raw.trim()
  if (text === '') {
    return ''
  }
  try {
    const parsed: unknown = JSON.parse(text)
    if (parsed !== null && typeof parsed === 'object') {
      return ''
    }
  } catch {
    return '任务参数不是合法 JSON'
  }
  return '任务参数顶层须为 JSON 对象或数组'
}

/**
 * 手动触发场景化错误文案（冷却 70006；其余回落后端文案）。
 *
 * @param code 错误码（可为空）。
 * @param fallback 后端文案 / 兜底文案。
 */
export function triggerErrorMessage(code: number | undefined, fallback: string): string {
  if (code === 70006) {
    return '手动触发过于频繁，请稍后再试（70006）'
  }
  return fallback
}

/**
 * 保存 / 启停场景化错误文案（乐观锁冲突 10004；其余回落后端文案）。
 *
 * @param code 错误码（可为空）。
 * @param fallback 后端文案 / 兜底文案。
 */
export function saveErrorMessage(code: number | undefined, fallback: string): string {
  if (code === 10004) {
    return '任务定义已被他人修改，请刷新后重试（10004）'
  }
  return fallback
}

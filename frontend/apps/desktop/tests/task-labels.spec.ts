// kiwi_id: 3653
/**
 * 任务调度文案 / 校验 / 内置执行体目录用例（阶段十三 06_01 · Kiwi 3653）。
 */

import { describe, expect, it } from 'vitest'

import {
  TASK_HANDLERS,
  taskHandlerLabel,
} from '@/views/system/task/handlers'
import {
  TASK_LOG_STATUS_OPTIONS,
  TASK_STATUS_OPTIONS,
  formatCostTime,
  formatUtcDateTime,
  logSummary,
  saveErrorMessage,
  taskLogStatusLabel,
  taskLogStatusTag,
  taskStatusLabel,
  triggerErrorMessage,
  triggerSourceLabel,
  validateTaskArgs,
} from '@/views/system/task/labels'

describe('任务调度文案与格式化（06_01）', () => {
  it('状态 / 来源 / 筛选项映射齐备', () => {
    expect(TASK_STATUS_OPTIONS).toEqual([
      { label: '启用', value: 'enabled' },
      { label: '停用', value: 'disabled' },
    ])
    expect(TASK_LOG_STATUS_OPTIONS.map((item) => item.value)).toEqual(['', 'running', 'success', 'failed', 'skipped'])
    expect(taskStatusLabel('enabled')).toBe('启用')
    expect(taskStatusLabel('disabled')).toBe('停用')
    expect(taskStatusLabel(null)).toBe('启用')

    expect(taskLogStatusLabel('running')).toBe('运行中')
    expect(taskLogStatusLabel('success')).toBe('成功')
    expect(taskLogStatusLabel('failed')).toBe('失败')
    expect(taskLogStatusLabel('skipped')).toBe('跳过')
    expect(taskLogStatusLabel('custom')).toBe('custom')
    expect(taskLogStatusLabel(null)).toBe('—')

    expect(taskLogStatusTag('running')).toBe('warning')
    expect(taskLogStatusTag('success')).toBe('success')
    expect(taskLogStatusTag('failed')).toBe('danger')
    expect(taskLogStatusTag('skipped')).toBe('info')
    expect(taskLogStatusTag('custom')).toBe('info')
    expect(taskLogStatusTag(null)).toBe('info')

    expect(triggerSourceLabel('schedule')).toBe('定时')
    expect(triggerSourceLabel('manual')).toBe('手动')
    expect(triggerSourceLabel('other')).toBe('other')
    expect(triggerSourceLabel(null)).toBe('—')
  })

  it('时间 / 耗时 / 摘要格式化', () => {
    expect(formatUtcDateTime('2026-12-25T03:00:02')).toBe('2026-12-25 03:00:02')
    expect(formatUtcDateTime('2026-12-25T03:00:02.123Z')).toBe('2026-12-25 03:00:02')
    expect(formatUtcDateTime(null)).toBe('—')
    expect(formatUtcDateTime(undefined)).toBe('—')
    expect(formatUtcDateTime('')).toBe('—')

    expect(formatCostTime(0)).toBe('0 ms')
    expect(formatCostTime(2080)).toBe('2080 ms')
    expect(formatCostTime(null)).toBe('—')
    expect(formatCostTime(undefined)).toBe('—')

    const base = { status: '', error_msg: null, result: null }
    expect(logSummary({ ...base, status: 'failed', error_msg: '执行失败' })).toBe('执行失败')
    expect(logSummary({ ...base, status: 'failed' })).toBe('—')
    expect(logSummary({ ...base, status: 'success', result: '已清理' })).toBe('已清理')
    expect(logSummary({ ...base, status: 'success' })).toBe('—')
    expect(logSummary({ ...base, status: 'skipped', result: '归口说明' })).toBe('归口说明')
    expect(logSummary({ ...base, status: 'skipped' })).toBe('—')
    expect(logSummary({ ...base, status: 'running' })).toBe('—')
  })

  it('参数 JSON 校验：空串合法 / 对象与数组合法 / 非法 JSON / 顶层非对象数组', () => {
    expect(validateTaskArgs('')).toBe('')
    expect(validateTaskArgs('   ')).toBe('')
    expect(validateTaskArgs('{"limit": 100}')).toBe('')
    expect(validateTaskArgs('[1, 2, 3]')).toBe('')
    expect(validateTaskArgs('{bad json')).toBe('任务参数不是合法 JSON')
    expect(validateTaskArgs('123')).toBe('任务参数顶层须为 JSON 对象或数组')
    expect(validateTaskArgs('null')).toBe('任务参数顶层须为 JSON 对象或数组')
    expect(validateTaskArgs('"text"')).toBe('任务参数顶层须为 JSON 对象或数组')
  })

  it('场景化错误提示：70006 / 10004 专用文案，其余回落后端', () => {
    expect(triggerErrorMessage(70006, '后端文案')).toBe('手动触发过于频繁，请稍后再试（70006）')
    expect(triggerErrorMessage(undefined, '后端文案')).toBe('后端文案')
    expect(triggerErrorMessage(500, '后端文案')).toBe('后端文案')
    expect(saveErrorMessage(10004, '后端文案')).toBe('任务定义已被他人修改，请刷新后重试（10004）')
    expect(saveErrorMessage(undefined, '后端文案')).toBe('后端文案')
    expect(saveErrorMessage(70003, '后端文案')).toBe('后端文案')
  })

  it('内置执行体目录：14 条且编码 / 路径唯一，标签与未知回退正确', () => {
    expect(TASK_HANDLERS).toHaveLength(14)
    expect(new Set(TASK_HANDLERS.map((item) => item.code)).size).toBe(14)
    expect(new Set(TASK_HANDLERS.map((item) => item.path)).size).toBe(14)
    expect(TASK_HANDLERS.every((item) => item.path.startsWith('bms_core.tasks.builtin:run_'))).toBe(true)
    expect(TASK_HANDLERS.some((item) => item.code === 'daily_full_backup' && item.name === '每日全量备份')).toBe(true)

    expect(taskHandlerLabel('bms_core.tasks.builtin:run_cleanup_orphan_parts')).toBe('孤儿分片清理（cleanup_orphan_parts）')
    expect(taskHandlerLabel('custom.module:run_custom')).toBe('custom.module:run_custom')
    expect(taskHandlerLabel(null)).toBe('—')
    expect(taskHandlerLabel(undefined)).toBe('—')
    expect(taskHandlerLabel('')).toBe('—')
  })
})

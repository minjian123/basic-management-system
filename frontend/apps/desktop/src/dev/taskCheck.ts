/**
 * 开发态核对页入口（阶段十三 06_01 任务调度页）：真实 `TaskView` + 假请求适配器。
 *
 * 仅用于「实现 ↔ 原型」对照截图（`vite dev` 下访问 `/task-check.html`），不进构建产物
 * （`vite build` 只构建 `index.html`）。支持 `?open=form|edit|logs|trigger|empty|error|help`。
 */

import { configureRequestAdapter, type RequestConfig } from '@bms/core'
import { createPinia, setActivePinia } from 'pinia'
import { createApp } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'

import { ApiError } from '@/api/error'
import type { TaskItem, TaskLogItem } from '@/api/task'
import { useMenuStore } from '@/stores/menu'
import { useSessionStore } from '@/stores/session'
import TaskView from '@/views/system/task/TaskView.vue'
import '../styles/index'

/** 核对用任务行（以内置任务为主，覆盖启用 / 停用、有 / 无 cron）。 */
const INITIAL_TASKS: TaskItem[] = [
  {
    id: '1',
    code: 'cleanup_orphan_parts',
    name: '孤儿分片清理',
    handler: 'bms_core.tasks.builtin:run_cleanup_orphan_parts',
    cron: '0 3 * * *',
    args: null,
    status: 'enabled',
    last_run_at: '2026-12-25T03:00:02',
    next_run_at: '2026-12-26T03:00:00',
    remark: '回收上传中断遗留的分片对象与超期上传中记录',
    version: 1,
  },
  {
    id: '2',
    code: 'archive_audit_logs',
    name: '审计日志归档',
    handler: 'bms_core.tasks.builtin:run_archive_audit_logs',
    cron: '0 4 * * *',
    args: null,
    status: 'enabled',
    last_run_at: '2026-12-25T04:00:01',
    next_run_at: '2026-12-26T04:00:00',
    remark: '按归档策略迁移四类审计日志（热表 → 归档库 → 对象存储）',
    version: 1,
  },
  {
    id: '3',
    code: 'precreate_shard_tables',
    name: '分片表预创建',
    handler: 'bms_core.tasks.builtin:run_precreate_shard_tables',
    cron: '0 5 25 * *',
    args: null,
    status: 'enabled',
    last_run_at: '2026-12-25T05:00:00',
    next_run_at: '2026-12-25T05:00:00',
    remark: '按分片注册表已启用项提前创建分片表（如 sys_operation_log_yyyyMM）',
    version: 1,
  },
  {
    id: '4',
    code: 'daily_full_backup',
    name: '每日全量备份',
    handler: 'bms_core.tasks.builtin:run_daily_full_backup',
    cron: '* * * * *',
    args: null,
    status: 'enabled',
    last_run_at: '2026-12-25T10:14:00',
    next_run_at: '2026-12-25T10:15:00',
    remark: '按 sys_backup_task 到期派发备份作业（无启用任务时兜底每日全量备份）并提交清理作业',
    version: 1,
  },
  {
    id: '5',
    code: 'expire_notices',
    name: '公告过期下线',
    handler: 'bms_core.tasks.builtin:run_expire_notices',
    cron: '0 * * * *',
    args: null,
    status: 'disabled',
    last_run_at: '2026-12-24T22:00:00',
    next_run_at: null,
    remark: '扫描到期公告并置为下线',
    version: 1,
  },
  {
    id: '6',
    code: 'manual_export_cleanup',
    name: '导出产物清理（手工）',
    handler: 'bms_core.tasks.builtin:run_cleanup_export_artifacts',
    cron: null,
    args: '{"limit": 100}',
    status: 'enabled',
    last_run_at: '2026-12-24T10:20:00',
    next_run_at: null,
    remark: '仅手动触发的运营清理任务',
    version: 1,
  },
]

/** 核对用执行记录（覆盖四态与定时 / 手动来源）。 */
const LOGS: Record<string, TaskLogItem[]> = {
  '1': [
    {
      id: '1-1',
      task_id: '1',
      run_id: 'run-a1b2c3d4e5f6',
      trigger_source: 'manual',
      status: 'running',
      retry_count: 0,
      started_at: '2026-12-25T10:15:00',
      finished_at: null,
      cost_time: null,
      result: null,
      error_msg: null,
    },
    {
      id: '1-2',
      task_id: '1',
      run_id: 'run-b2c3d4e5f6a7',
      trigger_source: 'schedule',
      status: 'success',
      retry_count: 0,
      started_at: '2026-12-25T03:00:00',
      finished_at: '2026-12-25T03:00:02',
      cost_time: 2080,
      result: '已清理 3 个孤儿分片',
      error_msg: null,
    },
    {
      id: '1-3',
      task_id: '1',
      run_id: 'run-c3d4e5f6a7b8',
      trigger_source: 'schedule',
      status: 'failed',
      retry_count: 3,
      started_at: '2026-12-24T03:00:00',
      finished_at: '2026-12-24T03:00:05',
      cost_time: 5020,
      result: null,
      error_msg: '对象存储超时：重试 3 次后仍失败（Object storage timeout）',
    },
    {
      id: '1-4',
      task_id: '1',
      run_id: 'run-d4e5f6a7b8c9',
      trigger_source: 'schedule',
      status: 'skipped',
      retry_count: 0,
      started_at: '2026-12-23T03:00:00',
      finished_at: '2026-12-23T03:00:00',
      cost_time: 12,
      result: '归口 03_01（文件管理）；清理策略定稿后在此实现',
      error_msg: null,
    },
    {
      id: '1-5',
      task_id: '1',
      run_id: 'run-e5f6a7b8c9d0',
      trigger_source: 'manual',
      status: 'success',
      retry_count: 1,
      started_at: '2026-12-22T10:30:00',
      finished_at: '2026-12-22T10:30:01',
      cost_time: 860,
      result: '手动触发完成',
      error_msg: null,
    },
  ],
}

/** 假数据状态。 */
const tasks: TaskItem[] = INITIAL_TASKS.map((item) => ({ ...item }))
const logsByTask: Record<string, TaskLogItem[]> = { ...LOGS }
let nextId = 7
let nextLogId = 100

/** 核对页场景（决定初始请求行为）。 */
const params = new URLSearchParams(location.search)
const openMode = params.get('open') ?? ''
const rejectMode = params.get('reject') ?? ''

/**
 * 取查询参数（适配器入参形态可能为对象）。
 *
 * @param config 请求配置。
 */
function queryOf(config: RequestConfig): Record<string, string> {
  const raw = config.params
  if (raw === undefined || raw === null || typeof raw !== 'object') {
    return {}
  }
  const result: Record<string, string> = {}
  for (const [key, value] of Object.entries(raw as Record<string, unknown>)) {
    if (value !== undefined && value !== null) {
      result[key] = String(value)
    }
  }
  return result
}

/**
 * 取 URL 中的任务主键（`/tasks/{id}/...`）。
 *
 * @param url 请求地址。
 */
function taskIdOf(url: string): string {
  const match = /\/tasks\/(\d+)/.exec(url)
  return match?.[1] ?? ''
}

/** 假请求适配器（覆盖本页会发起的八个端点）。 */
configureRequestAdapter({
  request<T>(config: RequestConfig): Promise<T> {
    const url = String(config.url)
    const method = String(config.method ?? 'GET').toUpperCase()
    const query = queryOf(config)
    if (method === 'GET' && url.endsWith('/tasks')) {
      if (openMode === 'error') {
        return Promise.reject(new Error('网络异常，请稍后重试'))
      }
      if (openMode === 'empty') {
        return Promise.resolve({ list: [], total: 0, page: 1, size: 20 } as T)
      }
      const name = query.name ?? ''
      const status = query.status ?? ''
      const page = Number(query.page ?? 1)
      const size = Number(query.size ?? 20)
      const filtered = tasks.filter(
        (item) =>
          (name === '' || item.name.includes(name)) && (status === '' || item.status === status),
      )
      const start = (page - 1) * size
      return Promise.resolve({
        list: filtered.slice(start, start + size),
        total: filtered.length,
        page,
        size,
      } as T)
    }
    if (method === 'GET' && url.endsWith('/logs')) {
      const taskId = taskIdOf(url)
      const status = query.status ?? ''
      const page = Number(query.page ?? 1)
      const size = Number(query.size ?? 20)
      const source = logsByTask[taskId] ?? logsByTask['1'] ?? []
      const filtered = status === '' ? source : source.filter((item) => item.status === status)
      const start = (page - 1) * size
      return Promise.resolve({
        list: filtered.slice(start, start + size),
        total: filtered.length,
        page,
        size,
      } as T)
    }
    if (method === 'POST' && url.endsWith('/enable')) {
      const row = tasks.find((item) => item.id === taskIdOf(url))
      if (row === undefined) {
        return Promise.reject(new ApiError(70001, '任务不存在'))
      }
      row.status = 'enabled'
      row.next_run_at = row.cron === null ? null : '2026-12-26T03:00:00'
      return Promise.resolve({ ...row } as T)
    }
    if (method === 'POST' && url.endsWith('/disable')) {
      const row = tasks.find((item) => item.id === taskIdOf(url))
      if (row === undefined) {
        return Promise.reject(new ApiError(70001, '任务不存在'))
      }
      row.status = 'disabled'
      row.next_run_at = null
      return Promise.resolve({ ...row } as T)
    }
    if (method === 'POST' && url.endsWith('/trigger')) {
      if (rejectMode === 'cooldown') {
        return Promise.reject(new ApiError(70006, '任务触发过于频繁'))
      }
      const taskId = taskIdOf(url)
      nextLogId += 1
      const record: TaskLogItem = {
        id: `log-${nextLogId}`,
        task_id: taskId,
        run_id: `run-${nextLogId}`,
        trigger_source: 'manual',
        status: 'running',
        retry_count: 0,
        started_at: '2026-12-25T10:20:00',
        finished_at: null,
        cost_time: null,
        result: null,
        error_msg: null,
      }
      logsByTask[taskId] = [record, ...(logsByTask[taskId] ?? [])]
      return Promise.resolve({ log_id: record.id, run_id: record.run_id } as T)
    }
    if (method === 'PUT') {
      const row = tasks.find((item) => item.id === taskIdOf(url))
      if (row === undefined) {
        return Promise.reject(new ApiError(70001, '任务不存在'))
      }
      const body = (config.data ?? {}) as Record<string, unknown>
      if (typeof body.name === 'string') row.name = body.name
      if (typeof body.handler === 'string') row.handler = body.handler
      if (typeof body.cron === 'string') row.cron = body.cron
      if (typeof body.args === 'string') row.args = body.args
      if (typeof body.remark === 'string') row.remark = body.remark
      row.version += 1
      return Promise.resolve({ ...row } as T)
    }
    if (method === 'POST' && url.endsWith('/tasks')) {
      const body = (config.data ?? {}) as Record<string, unknown>
      nextId += 1
      const row: TaskItem = {
        id: String(nextId),
        code: String(body.code ?? ''),
        name: String(body.name ?? ''),
        handler: String(body.handler ?? ''),
        cron: typeof body.cron === 'string' ? body.cron : null,
        args: typeof body.args === 'string' ? body.args : null,
        status: typeof body.status === 'string' ? body.status : 'enabled',
        last_run_at: null,
        next_run_at: null,
        remark: typeof body.remark === 'string' ? body.remark : null,
        version: 1,
      }
      tasks.unshift(row)
      return Promise.resolve({ ...row } as T)
    }
    if (method === 'DELETE') {
      const taskId = taskIdOf(url)
      const index = tasks.findIndex((item) => item.id === taskId)
      if (index >= 0) {
        tasks.splice(index, 1)
      }
      return Promise.resolve(null as T)
    }
    return Promise.reject(new Error(`核对页未覆盖的请求：${method} ${url}`))
  },
})

const pinia = createPinia()
setActivePinia(pinia)
const session = useSessionStore()
session.setCodes(['task:query', 'task:manage', 'task:trigger'])
const menu = useMenuStore()
menu.helpKeyByPath = { '/platform/tasks': 'platform:tasks:::' }

const router = createRouter({
  history: createMemoryHistory(),
  routes: [{ path: '/platform/tasks', component: TaskView }],
})

const app = createApp(TaskView)
app.use(pinia)
app.use(router)

/**
 * 延时工具。
 *
 * @param ms 毫秒。
 */
function wait(ms: number): Promise<void> {
  return new Promise((resolve) => {
    window.setTimeout(resolve, ms)
  })
}

/** 选中第一行（勾选复选框）。 */
async function selectFirstRow(): Promise<void> {
  const checkbox = document.querySelector<HTMLElement>(
    '[data-test="task-table"] tbody tr .el-checkbox__inner',
  )
  checkbox?.click()
  await wait(250)
}

void router.push('/platform/tasks').then(() => {
  app.mount('#app')
  void (async () => {
    if (openMode === 'form') {
      await wait(300)
      document.querySelector<HTMLElement>('[data-test="task-create"]')?.click()
    } else if (openMode === 'edit') {
      await wait(300)
      const row = document.querySelector<HTMLElement>('[data-test="task-table"] tbody tr')
      row?.dispatchEvent(new MouseEvent('dblclick', { bubbles: true }))
    } else if (openMode === 'logs') {
      await wait(300)
      await selectFirstRow()
      document.querySelector<HTMLElement>('[data-test="task-logs"]')?.click()
    } else if (openMode === 'trigger') {
      await wait(300)
      await selectFirstRow()
      document.querySelector<HTMLElement>('[data-test="task-trigger"]')?.click()
    } else if (openMode === 'help') {
      await wait(300)
      const buttons = Array.from(document.querySelectorAll<HTMLButtonElement>('button'))
      buttons.find((button) => button.textContent?.trim() === '帮助')?.click()
    }
  })()
})

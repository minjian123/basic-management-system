// kiwi_id: 3653
/**
 * 任务调度端点封装用例（阶段十三 06_01 · Kiwi 3653）：
 * 八个端点的方法 / 路径 / 查询参数 / 请求体透传与缺省空参。
 */

import { beforeEach, describe, expect, it, vi } from 'vitest'

import {
  createTask,
  deleteTask,
  disableTask,
  enableTask,
  listTasks,
  listTaskLogs,
  triggerTask,
  updateTask,
} from '@/api/task'

const getMock = vi.fn()
const postMock = vi.fn()
const putMock = vi.fn()
const delMock = vi.fn()

vi.mock('@/api/request', () => ({
  get: (...args: unknown[]) => getMock(...args),
  post: (...args: unknown[]) => postMock(...args),
  put: (...args: unknown[]) => putMock(...args),
  del: (...args: unknown[]) => delMock(...args),
}))

beforeEach(() => {
  getMock.mockReset()
  postMock.mockReset()
  putMock.mockReset()
  delMock.mockReset()
})

describe('任务调度端点封装（06_01）', () => {
  it('列表：缺省空参展开为空对象；筛选与分页原样透传', async () => {
    await listTasks()
    expect(getMock).toHaveBeenCalledWith('platform', '/tasks', {})

    const params = { name: '清理', status: 'enabled', page: 2, size: 50 }
    await listTasks(params)
    expect(getMock).toHaveBeenCalledWith('platform', '/tasks', params)
  })

  it('新建 / 修改 / 删除：方法与载荷', async () => {
    const createBody = {
      code: 'manual_cleanup',
      name: '手工清理',
      handler: 'bms_core.tasks.builtin:run_cleanup_export_artifacts',
      cron: null,
      args: '{"limit": 10}',
      remark: '备注',
      status: 'enabled',
    }
    await createTask(createBody)
    expect(postMock).toHaveBeenCalledWith('platform', '/tasks', createBody)

    await updateTask('1001', { version: 2, name: '改名', remark: '备注更新' })
    expect(putMock).toHaveBeenCalledWith('platform', '/tasks/1001', {
      version: 2,
      name: '改名',
      remark: '备注更新',
    })

    await deleteTask('1001')
    expect(delMock).toHaveBeenCalledWith('platform', '/tasks/1001')
  })

  it('启停 / 触发：POST 路径', async () => {
    await enableTask('1001')
    expect(postMock).toHaveBeenCalledWith('platform', '/tasks/1001/enable')

    await disableTask('1001')
    expect(postMock).toHaveBeenCalledWith('platform', '/tasks/1001/disable')

    await triggerTask('1001')
    expect(postMock).toHaveBeenCalledWith('platform', '/tasks/1001/trigger')
  })

  it('执行记录：缺省空参展开为空对象；status / 分页透传', async () => {
    await listTaskLogs('1001')
    expect(getMock).toHaveBeenCalledWith('platform', '/tasks/1001/logs', {})

    const params = { status: 'failed', page: 3, size: 10 }
    await listTaskLogs('1001', params)
    expect(getMock).toHaveBeenCalledWith('platform', '/tasks/1001/logs', params)
  })
})

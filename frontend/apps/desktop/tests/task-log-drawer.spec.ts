// kiwi_id: 3653
/**
 * 任务执行记录抽屉用例（阶段十三 06_01 · Kiwi 3653）：
 * 打开装载 / 四态与摘要展示 / 状态筛选与重置 / 刷新 / 分页与每页条数 / 空态区分 / 错误与重试 /
 * 加载态 / 任务切换重置 / 空任务分支 / 抽屉关闭回传。
 */

import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { ElMessage } from 'element-plus'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent } from 'vue'

import { listTaskLogs, type TaskItem, type TaskLogItem } from '@/api/task'
import TaskLogDrawer from '@/views/system/task/TaskLogDrawer.vue'

vi.mock('@/api/task', () => ({
  listTaskLogs: vi.fn(),
}))

const listMock = vi.mocked(listTaskLogs)

/** 任务行桩。 */
const TASK: TaskItem = {
  id: '1',
  code: 'cleanup_orphan_parts',
  name: '孤儿分片清理',
  handler: 'bms_core.tasks.builtin:run_cleanup_orphan_parts',
  cron: '0 3 * * *',
  args: null,
  status: 'enabled',
  last_run_at: null,
  next_run_at: null,
  remark: null,
  version: 1,
}

/** 执行记录行工厂。 */
function log(overrides: Partial<TaskLogItem> = {}): TaskLogItem {
  return {
    id: 'l1',
    task_id: '1',
    run_id: 'run-1',
    trigger_source: 'schedule',
    status: 'success',
    retry_count: 0,
    started_at: '2026-12-25T03:00:00',
    finished_at: '2026-12-25T03:00:02',
    cost_time: 2080,
    result: '已清理 3 个孤儿分片',
    error_msg: null,
    ...overrides,
  }
}

const LOGS: TaskLogItem[] = [
  log({
    id: 'l1',
    trigger_source: 'manual',
    status: 'running',
    started_at: '2026-12-25T10:15:00',
    finished_at: null,
    cost_time: null,
    result: null,
    retry_count: 0,
  }),
  log({ id: 'l2', status: 'success' }),
  log({
    id: 'l3',
    status: 'failed',
    trigger_source: 'schedule',
    retry_count: 3,
    result: null,
    error_msg: '对象存储超时',
  }),
  log({ id: 'l4', status: 'skipped', result: '归口 03_01', error_msg: null }),
]

const PAGE = { list: LOGS, total: LOGS.length, page: 1, size: 20 }
const EMPTY = { list: [], total: 0, page: 1, size: 20 }

/** 抽屉桩：渲染标题与默认 / footer 插槽，支持关闭回传。 */
const DrawerStub = defineComponent({
  name: 'ElDrawer',
  props: { modelValue: { type: Boolean, default: false }, title: { type: String, default: '' } },
  emits: ['update:modelValue'],
  template:
    '<div><h3 data-test="drawer-title">{{ title }}</h3><button data-test="drawer-close" @click="$emit(\'update:modelValue\', false)">x</button><slot /><slot name="footer" /></div>',
})

/** 分页桩。 */
const PaginationStub = defineComponent({
  name: 'ElPagination',
  props: { currentPage: { type: Number, default: 1 }, pageSize: { type: Number, default: 20 } },
  emits: ['current-change', 'size-change'],
  template: '<div />',
})

/** 错误提示桩（透传插槽）。 */
const AlertStub = defineComponent({
  name: 'ElAlert',
  props: { title: { type: String, default: '' }, description: { type: String, default: '' } },
  template: '<div><span data-test="alert-title">{{ title }}</span><span>{{ description }}</span></div>',
})

const stubs = { ElDrawer: DrawerStub, ElPagination: PaginationStub, ElAlert: AlertStub }

/** jsdom 垫片：真实 `el-table` 依赖 ResizeObserver。 */
class ResizeObserverStub {
  observe(): void {}
  unobserve(): void {}
  disconnect(): void {}
}
globalThis.ResizeObserver = ResizeObserverStub as unknown as typeof ResizeObserver

/** 挂载执行记录抽屉。 */
function mountDrawer(props: { modelValue?: boolean; task?: TaskItem | null } = {}): VueWrapper {
  return mount(TaskLogDrawer, {
    props: { modelValue: true, task: TASK, ...props },
    global: { stubs },
  })
}

/** 组件 setup 暴露面（测试内读取的状态与动作）。 */
interface LogDrawerSetup {
  statusInput: string
  page: number
  load: () => Promise<void>
}

/** 取组件 setup 暴露面。 */
function setup(wrapper: VueWrapper): LogDrawerSetup {
  return (wrapper.vm as unknown as { $: { setupState: LogDrawerSetup } }).$.setupState
}

beforeEach(() => {
  listMock.mockReset()
  listMock.mockResolvedValue(PAGE)
  vi.spyOn(ElMessage, 'error').mockImplementation(() => undefined as never)
})

describe('TaskLogDrawer（06_01）', () => {
  it('打开装载：标题 / 四态与摘要 / 时间耗时重试 / 加载态', async () => {
    let resolveLogs: (value: typeof PAGE) => void = () => undefined
    listMock.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveLogs = resolve
        }),
    )
    const wrapper = mountDrawer()
    expect(wrapper.find('[data-test="drawer-title"]').text()).toBe('执行记录 · 孤儿分片清理')
    expect(listMock).toHaveBeenCalledWith('1', { status: undefined, page: 1, size: 20 })
    expect(wrapper.find('[data-test="task-log-loading"]').exists()).toBe(true)

    resolveLogs(PAGE)
    await flushPromises()
    expect(wrapper.find('[data-test="task-log-loading"]').exists()).toBe(false)

    const rows = wrapper.findAll('.el-table__row')
    expect(rows).toHaveLength(4)
    expect(rows[0]!.text()).toContain('运行中')
    expect(rows[0]!.text()).toContain('手动')
    expect(rows[0]!.text()).toContain('2026-12-25 10:15:00')
    expect(rows[0]!.text()).toContain('—')
    expect(rows[1]!.text()).toContain('成功')
    expect(rows[1]!.text()).toContain('定时')
    expect(rows[1]!.text()).toContain('2080 ms')
    expect(rows[1]!.text()).toContain('已清理 3 个孤儿分片')
    expect(rows[2]!.text()).toContain('失败')
    expect(rows[2]!.text()).toContain('对象存储超时')
    expect(rows[2]!.find('[data-test="task-log-error-summary"]').exists()).toBe(true)
    expect(rows[3]!.text()).toContain('跳过')
    expect(rows[3]!.text()).toContain('归口 03_01')
  })

  it('状态筛选 / 重置 / 刷新 / 筛选空态', async () => {
    const wrapper = mountDrawer()
    await flushPromises()

    wrapper.findComponent({ name: 'ElSelect' }).vm.$emit('update:modelValue', 'failed')
    await flushPromises()
    listMock.mockResolvedValueOnce(EMPTY)
    await wrapper.find('[data-test="task-log-search"]').trigger('click')
    await flushPromises()
    expect(listMock).toHaveBeenLastCalledWith('1', { status: 'failed', page: 1, size: 20 })
    expect(wrapper.find('[data-test="task-log-empty"]').text()).toBe('该状态下暂无执行记录')

    listMock.mockResolvedValueOnce(PAGE)
    await wrapper.find('[data-test="task-log-reset"]').trigger('click')
    await flushPromises()
    expect(listMock).toHaveBeenLastCalledWith('1', { status: undefined, page: 1, size: 20 })
    expect(wrapper.findAll('.el-table__row')).toHaveLength(4)

    await wrapper.find('[data-test="task-log-reload"]').trigger('click')
    await flushPromises()
    expect(listMock).toHaveBeenCalledTimes(4)
  })

  it('分页：页码与每页条数切换', async () => {
    const wrapper = mountDrawer()
    await flushPromises()
    const pagination = wrapper.findComponent(PaginationStub)

    pagination.vm.$emit('current-change', 2)
    await flushPromises()
    expect(listMock).toHaveBeenLastCalledWith('1', { status: undefined, page: 2, size: 20 })

    pagination.vm.$emit('size-change', 10)
    await flushPromises()
    expect(listMock).toHaveBeenLastCalledWith('1', { status: undefined, page: 1, size: 10 })
  })

  it('空态（全部无记录）与加载失败重试（Error / 非 Error 兜底）', async () => {
    listMock.mockResolvedValueOnce(EMPTY)
    const wrapper = mountDrawer()
    await flushPromises()
    expect(wrapper.find('[data-test="task-log-empty"]').text()).toBe('暂无执行记录')

    listMock.mockRejectedValueOnce(new Error('网络异常'))
    await wrapper.find('[data-test="task-log-reload"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="task-log-error"]').text()).toContain('网络异常')
    expect(wrapper.find('[data-test="task-log-error"]').text()).toContain('执行记录加载失败')
    expect(ElMessage.error).toHaveBeenCalledWith('网络异常')

    listMock.mockRejectedValueOnce('非错误对象')
    await wrapper.find('[data-test="task-log-retry"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="task-log-error"]').text()).toContain('执行记录加载失败')

    listMock.mockResolvedValueOnce(PAGE)
    await wrapper.find('[data-test="task-log-retry"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="task-log-error"]').exists()).toBe(false)
    expect(wrapper.findAll('.el-table__row')).toHaveLength(4)
  })

  it('任务切换重置筛选与分页；未打开不请求；空任务不请求 / 空值缺省', async () => {
    const wrapper = mountDrawer({ modelValue: false })
    expect(listMock).not.toHaveBeenCalled()

    await wrapper.setProps({ modelValue: true, task: TASK })
    await flushPromises()
    expect(listMock).toHaveBeenCalledTimes(1)

    wrapper.findComponent({ name: 'ElSelect' }).vm.$emit('update:modelValue', 'success')
    await wrapper.find('[data-test="task-log-search"]').trigger('click')
    await flushPromises()
    wrapper.findComponent(PaginationStub).vm.$emit('current-change', 2)
    await flushPromises()

    const secondTask = { ...TASK, id: '2', name: '第二个任务' }
    await wrapper.setProps({ task: secondTask })
    await flushPromises()
    expect(wrapper.find('[data-test="drawer-title"]').text()).toBe('执行记录 · 第二个任务')
    expect(setup(wrapper).statusInput).toBe('')
    expect(setup(wrapper).page).toBe(1)
    expect(listMock).toHaveBeenLastCalledWith('2', { status: undefined, page: 1, size: 20 })

    const nullTask = mountDrawer({ task: null })
    await flushPromises()
    expect(nullTask.find('[data-test="drawer-title"]').text()).toBe('执行记录')
    // 空任务初始化不发起请求；显式 load 返回空态。
    const before = listMock.mock.calls.length
    await setup(nullTask).load()
    expect(listMock.mock.calls.length).toBe(before)
  })

  it('列表记录缺省字段回退为空数组 / 0，抽屉关闭回传', async () => {
    listMock.mockResolvedValueOnce({ list: undefined, total: undefined, page: 1, size: 20 } as never)
    const wrapper = mountDrawer()
    await flushPromises()
    expect(wrapper.findAll('.el-table__row')).toHaveLength(0)
    expect(wrapper.find('[data-test="task-log-empty"]').text()).toBe('暂无执行记录')

    await wrapper.find('[data-test="drawer-close"]').trigger('click')
    expect(wrapper.emitted('update:modelValue')?.at(-1)).toEqual([false])
  })
})

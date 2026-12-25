// kiwi_id: 3653
/**
 * 任务调度页用例（阶段十三 06_01 · Kiwi 3653）：
 * 列表装载（三段式 / 列渲染 / 空态 / 加载态 / 错误态与重试）/ 权限显隐 / 筛选与分页 /
 * 状态内联启停（停用确认、失败回滚、乐观锁冲突刷新）/ 手动触发（单选约束、取消、成功刷新、70006 与通用错误）/
 * 执行记录入口 / 删除（多选、取消、部分失败、全部失败）/ 双击编辑 / 保存回调 / 工具栏分发与关闭。
 */

import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { ElMessage, ElMessageBox } from 'element-plus'
import { createPinia, setActivePinia, type Pinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, nextTick } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'

import { ApiError } from '@/api/error'
import {
  deleteTask,
  disableTask,
  enableTask,
  listTasks,
  triggerTask,
  type TaskItem,
} from '@/api/task'
import { useMenuStore } from '@/stores/menu'
import { useSessionStore } from '@/stores/session'
import TaskView from '@/views/system/task/TaskView.vue'

vi.mock('@/api/task', () => ({
  listTasks: vi.fn(),
  createTask: vi.fn(),
  updateTask: vi.fn(),
  deleteTask: vi.fn(),
  enableTask: vi.fn(),
  disableTask: vi.fn(),
  triggerTask: vi.fn(),
  listTaskLogs: vi.fn(),
}))

const listMock = vi.mocked(listTasks)
const deleteMock = vi.mocked(deleteTask)
const enableMock = vi.mocked(enableTask)
const disableMock = vi.mocked(disableTask)
const triggerMock = vi.mocked(triggerTask)

/** 任务行工厂。 */
function task(overrides: Partial<TaskItem> = {}): TaskItem {
  return {
    id: '1',
    code: 'cleanup_orphan_parts',
    name: '孤儿分片清理',
    handler: 'bms_core.tasks.builtin:run_cleanup_orphan_parts',
    cron: '0 3 * * *',
    args: null,
    status: 'enabled',
    last_run_at: '2026-12-25T03:00:02',
    next_run_at: '2026-12-26T03:00:00',
    remark: '回收孤儿分片',
    version: 1,
    ...overrides,
  }
}

/** 列表桩数据（启用有 cron / 停用有 cron / 启用仅手动）。 */
const ROW_ENABLED = task()
const ROW_DISABLED = task({
  id: '2',
  code: 'expire_notices',
  name: '公告过期下线',
  cron: '0 * * * *',
  status: 'disabled',
  last_run_at: '2026-12-24T22:00:00',
  next_run_at: null,
})
const ROW_MANUAL = task({
  id: '3',
  code: 'manual_export_cleanup',
  name: '导出产物清理（手工）',
  cron: null,
  next_run_at: null,
})

const PAGE = { list: [ROW_ENABLED, ROW_DISABLED, ROW_MANUAL], total: 3, page: 1, size: 20 }
const EMPTY_PAGE = { list: [], total: 0, page: 1, size: 20 }

/** 新建 / 编辑抽屉桩。 */
const FormDrawerStub = defineComponent({
  name: 'TaskFormDrawer',
  props: { modelValue: { type: Boolean, default: false }, task: { type: Object, default: null } },
  emits: ['update:modelValue', 'saved', 'refresh'],
  template: '<div data-test="task-form-drawer-stub" :data-open="String(modelValue)" />',
})

/** 执行记录抽屉桩。 */
const LogDrawerStub = defineComponent({
  name: 'TaskLogDrawer',
  props: { modelValue: { type: Boolean, default: false }, task: { type: Object, default: null } },
  emits: ['update:modelValue'],
  template: '<div data-test="task-log-drawer-stub" :data-open="String(modelValue)" />',
})

/** 装饰性 EP 件桩（分页事件、骨架、错误提示、按钮；表格用真实件）。 */
const stubs = {
  ElButton: defineComponent({
    name: 'ElButton',
    props: { disabled: { type: Boolean, default: false }, loading: { type: Boolean, default: false } },
    emits: ['click'],
    template: '<button :disabled="disabled" @click="$emit(\'click\')"><slot /></button>',
  }),
  ElPagination: defineComponent({
    name: 'ElPagination',
    props: { currentPage: { type: Number, default: 1 }, pageSize: { type: Number, default: 20 } },
    emits: ['current-change', 'size-change'],
    template: '<div />',
  }),
  ElSkeleton: defineComponent({ name: 'ElSkeleton', template: '<div><slot /></div>' }),
  ElAlert: defineComponent({
    name: 'ElAlert',
    props: { title: { type: String, default: '' }, description: { type: String, default: '' } },
    template: '<div><span>{{ title }}</span><span>{{ description }}</span></div>',
  }),
  TaskFormDrawer: FormDrawerStub,
  TaskLogDrawer: LogDrawerStub,
}

/** jsdom 垫片：真实 `el-table` 依赖 ResizeObserver（仅需存在，行为不参与断言）。 */
class ResizeObserverStub {
  observe(): void {}
  unobserve(): void {}
  disconnect(): void {}
}
globalThis.ResizeObserver = ResizeObserverStub as unknown as typeof ResizeObserver

/** 组件 setup 暴露面（测试内调用的动作）。 */
interface TaskViewSetup {
  onToolbarAction: (key: string) => void
  deleteSelected: () => Promise<void>
}

/** 取组件 setup 暴露面。 */
function setup(wrapper: VueWrapper): TaskViewSetup {
  return (wrapper.vm as unknown as { $: { setupState: TaskViewSetup } }).$.setupState
}

/** 挂载任务调度页。 */
async function mountView(codes: string[] = ['task:query', 'task:manage', 'task:trigger']): Promise<{
  wrapper: VueWrapper
  pinia: Pinia
}> {
  const pinia = createPinia()
  setActivePinia(pinia)
  useSessionStore(pinia).setCodes(codes)
  const wrapper = mount(TaskView, { global: { plugins: [pinia], stubs } })
  await flushPromises()
  return { wrapper, pinia }
}

/** 取分页桩。 */
function paginationOf(wrapper: VueWrapper) {
  return wrapper.findComponent({ name: 'ElPagination' })
}

/** 取行内开关（`InlineSwitchCell` 内 `TriStateSwitch`）。 */
function switchOf(wrapper: VueWrapper, index = 0) {
  return wrapper.findAllComponents({ name: 'InlineSwitchCell' })[index]!.findComponent({ name: 'TriStateSwitch' })
}

/** 选择行（触发真实表格选择事件）。 */
async function selectRows(wrapper: VueWrapper, rows: TaskItem[]): Promise<void> {
  wrapper.findComponent({ name: 'ElTable' }).vm.$emit('selection-change', rows)
  await nextTick()
}

beforeEach(() => {
  listMock.mockReset()
  deleteMock.mockReset()
  enableMock.mockReset()
  disableMock.mockReset()
  triggerMock.mockReset()
  listMock.mockResolvedValue(PAGE)
  vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
  vi.spyOn(ElMessage, 'success').mockImplementation(() => undefined as never)
  vi.spyOn(ElMessage, 'error').mockImplementation(() => undefined as never)
})

describe('TaskView（06_01）', () => {
  it('列表装载与列渲染：三段式、状态开关、调度周期（含仅手动）、时间展示', async () => {
    const { wrapper } = await mountView()

    expect(listMock).toHaveBeenCalledWith({ name: undefined, status: undefined, page: 1, size: 20 })
    expect(wrapper.find('[data-test="task-view"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="task-toolbar"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="task-name-filter"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="task-status-filter"]').exists()).toBe(true)

    const rows = wrapper.findAll('.el-table__row')
    expect(rows).toHaveLength(3)
    expect(rows[0]!.text()).toContain('孤儿分片清理')
    expect(rows[0]!.text()).toContain('cleanup_orphan_parts')
    expect(rows[0]!.text()).toContain('0 3 * * *')
    expect(rows[0]!.text()).toContain('每天 03:00')
    expect(rows[0]!.text()).toContain('2026-12-25 03:00:02')
    expect(rows[0]!.text()).toContain('2026-12-26 03:00:00')
    expect(rows[0]!.text()).toContain('启用')
    expect(rows[1]!.text()).toContain('停用')
    expect(rows[1]!.text()).toContain('—')
    expect(rows[2]!.text()).toContain('仅手动触发')
    expect(rows[2]!.text()).toContain('—')
    expect(wrapper.findAllComponents({ name: 'InlineSwitchCell' })).toHaveLength(3)
  })

  it('权限显隐：无权限隐藏维护 / 触发动作且双击行提示无权限', async () => {
    const { wrapper } = await mountView([])
    expect(wrapper.find('[data-test="task-create"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="task-trigger"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="task-logs"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="task-batch-delete"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="task-refresh"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="task-close"]').exists()).toBe(true)

    await wrapper.findAll('.el-table__row')[0]!.trigger('dblclick')
    await flushPromises()

    expect(ElMessage.error).toHaveBeenCalledWith('无任务维护权限')
    expect(wrapper.findComponent(FormDrawerStub).props('modelValue')).toBe(false)
  })

  it('检索：关键字 / 状态 / 回车 / 重置均回第 1 页并带入查询', async () => {
    const { wrapper } = await mountView()

    await wrapper.find('[data-test="task-name-filter"]').setValue('清理')
    wrapper.findComponent({ name: 'ElSelect' }).vm.$emit('update:modelValue', 'enabled')
    await nextTick()
    await wrapper.find('[data-test="task-search"]').trigger('click')
    await flushPromises()
    expect(listMock).toHaveBeenLastCalledWith({ name: '清理', status: 'enabled', page: 1, size: 20 })

    await wrapper.find('[data-test="task-name-filter"]').setValue('')
    wrapper.findComponent({ name: 'ElSelect' }).vm.$emit('update:modelValue', '')
    await nextTick()
    await wrapper.find('[data-test="task-reset"]').trigger('click')
    await flushPromises()
    expect(listMock).toHaveBeenLastCalledWith({ name: undefined, status: undefined, page: 1, size: 20 })

    await wrapper.find('[data-test="task-name-filter"]').setValue('归档')
    await wrapper.find('[data-test="task-name-filter"]').trigger('keyup.enter')
    await flushPromises()
    expect(listMock).toHaveBeenLastCalledWith({ name: '归档', status: undefined, page: 1, size: 20 })
  })

  it('分页：页码与每页条数切换触发重新载入', async () => {
    const { wrapper } = await mountView()

    paginationOf(wrapper).vm.$emit('current-change', 3)
    await flushPromises()
    expect(listMock).toHaveBeenLastCalledWith({ name: undefined, status: undefined, page: 3, size: 20 })

    paginationOf(wrapper).vm.$emit('size-change', 10)
    await flushPromises()
    expect(listMock).toHaveBeenLastCalledWith({ name: undefined, status: undefined, page: 1, size: 10 })
  })

  it('加载态 / 错误态（Error 与非 Error 兜底）与重试', async () => {
    let resolveList: (value: typeof PAGE) => void = () => undefined
    listMock.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveList = resolve
        }),
    )
    const { wrapper } = await mountView([])
    expect(wrapper.find('[data-test="task-loading"]').exists()).toBe(true)

    resolveList(PAGE)
    await flushPromises()
    expect(wrapper.find('[data-test="task-loading"]').exists()).toBe(false)
    expect(wrapper.findAll('.el-table__row')).toHaveLength(3)

    listMock.mockRejectedValueOnce(new Error('网络异常，请稍后重试'))
    await wrapper.find('[data-test="task-refresh"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="task-error"]').text()).toContain('网络异常，请稍后重试')
    expect(ElMessage.error).toHaveBeenCalledWith('网络异常，请稍后重试')

    listMock.mockRejectedValueOnce('非错误对象')
    await wrapper.find('[data-test="task-retry"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="task-error"]').text()).toContain('任务列表加载失败')
    expect(ElMessage.error).toHaveBeenCalledWith('任务列表加载失败')

    listMock.mockResolvedValueOnce(PAGE)
    await wrapper.find('[data-test="task-retry"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="task-error"]').exists()).toBe(false)
    expect(wrapper.findAll('.el-table__row')).toHaveLength(3)

    listMock.mockResolvedValueOnce({ list: undefined, total: undefined, page: 1, size: 20 } as never)
    await wrapper.find('[data-test="task-refresh"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="task-empty"]').exists()).toBe(true)
  })

  it('空态：无数据展示空态与新增引导（按维护权限显隐）', async () => {
    listMock.mockResolvedValueOnce(EMPTY_PAGE)
    const { wrapper } = await mountView()
    expect(wrapper.find('[data-test="task-empty"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="task-empty"]').text()).toContain('暂无任务')

    const action = wrapper.find('[data-test="empty-action"]')
    expect(action.exists()).toBe(true)
    await action.trigger('click')
    await flushPromises()
    expect(wrapper.findComponent(FormDrawerStub).props('modelValue')).toBe(true)
    expect(wrapper.findComponent(FormDrawerStub).props('task')).toBeNull()

    listMock.mockResolvedValueOnce(EMPTY_PAGE)
    const readonly = await mountView([])
    expect(readonly.wrapper.find('[data-test="task-empty"]').exists()).toBe(true)
    expect(readonly.wrapper.find('[data-test="empty-action"]').exists()).toBe(false)
  })

  it('工具栏新增 / 刷新 / 关闭 / 未识别动作', async () => {
    const { wrapper } = await mountView()
    await wrapper.find('[data-test="task-create"]').trigger('click')
    await flushPromises()
    expect(wrapper.findComponent(FormDrawerStub).props('modelValue')).toBe(true)

    await wrapper.find('[data-test="task-refresh"]').trigger('click')
    await flushPromises()
    expect(listMock).toHaveBeenCalledTimes(2)

    await wrapper.find('[data-test="task-close"]').trigger('click')
    expect(() => setup(wrapper).onToolbarAction('unknown')).not.toThrow()
  })

  it('状态内联启停：停用二次确认、取消不请求、成功更新、启用直接提交', async () => {
    const { wrapper } = await mountView()
    disableMock.mockResolvedValueOnce({ ...ROW_ENABLED, status: 'disabled', next_run_at: null })

    vi.mocked(ElMessageBox.confirm).mockRejectedValueOnce('cancel')
    await switchOf(wrapper, 0).vm.$emit('update:modelValue', false)
    await flushPromises()
    expect(disableMock).not.toHaveBeenCalled()

    await switchOf(wrapper, 0).vm.$emit('update:modelValue', false)
    await flushPromises()
    expect(disableMock).toHaveBeenCalledWith('1')
    expect(ElMessage.success).toHaveBeenCalledWith('已停用调度')

    enableMock.mockResolvedValueOnce({ ...ROW_DISABLED, status: 'enabled', next_run_at: '2026-12-26T04:00:00' })
    await switchOf(wrapper, 1).vm.$emit('update:modelValue', true)
    await flushPromises()
    expect(enableMock).toHaveBeenCalledWith('2')
    expect(ElMessage.success).toHaveBeenCalledWith('已启用调度')
  })

  it('状态内联启停失败：乐观锁冲突提示并刷新、通用错误回滚、非 Error 兜底', async () => {
    const { wrapper } = await mountView()
    disableMock.mockRejectedValueOnce(new ApiError(10004, '任务已被他人修改'))
    await switchOf(wrapper, 0).vm.$emit('update:modelValue', false)
    await flushPromises()
    expect(ElMessage.error).toHaveBeenCalledWith('任务定义已被他人修改，请刷新后重试（10004）')
    expect(listMock.mock.calls.length).toBeGreaterThan(1)

    disableMock.mockRejectedValueOnce(new Error('停用失败'))
    await switchOf(wrapper, 0).vm.$emit('update:modelValue', false)
    await flushPromises()
    expect(ElMessage.error).toHaveBeenCalledWith('停用失败')

    disableMock.mockRejectedValueOnce('非错误对象')
    await switchOf(wrapper, 0).vm.$emit('update:modelValue', false)
    await flushPromises()
    expect(ElMessage.error).toHaveBeenCalledWith('状态切换失败')
  })

  it('手动触发：单选约束、取消、成功刷新、冷却 70006、通用错误与非 Error 兜底', async () => {
    const { wrapper } = await mountView()

    await selectRows(wrapper, [ROW_ENABLED, ROW_DISABLED])
    await wrapper.find('[data-test="task-trigger"]').trigger('click')
    await flushPromises()
    expect(ElMessage.error).toHaveBeenCalledWith('请选择一行（手动触发不支持批量）')
    expect(triggerMock).not.toHaveBeenCalled()

    await selectRows(wrapper, [undefined as unknown as TaskItem])
    await wrapper.find('[data-test="task-trigger"]').trigger('click')
    await flushPromises()
    expect(triggerMock).not.toHaveBeenCalled()

    await selectRows(wrapper, [ROW_ENABLED])
    vi.mocked(ElMessageBox.confirm).mockRejectedValueOnce('cancel')
    await wrapper.find('[data-test="task-trigger"]').trigger('click')
    await flushPromises()
    expect(triggerMock).not.toHaveBeenCalled()

    triggerMock.mockResolvedValueOnce({ log_id: '99', run_id: 'run-99' })
    await wrapper.find('[data-test="task-trigger"]').trigger('click')
    await flushPromises()
    expect(triggerMock).toHaveBeenCalledWith('1')
    expect(ElMessage.success).toHaveBeenCalledWith('已提交执行（记录编号：99），执行结果请在执行记录中查看')
    expect(listMock.mock.calls.length).toBeGreaterThan(1)

    triggerMock.mockRejectedValueOnce(new ApiError(70006, '频繁'))
    await wrapper.find('[data-test="task-trigger"]').trigger('click')
    await flushPromises()
    expect(ElMessage.error).toHaveBeenCalledWith('手动触发过于频繁，请稍后再试（70006）')

    triggerMock.mockRejectedValueOnce(new Error('触发失败'))
    await wrapper.find('[data-test="task-trigger"]').trigger('click')
    await flushPromises()
    expect(ElMessage.error).toHaveBeenCalledWith('触发失败')

    triggerMock.mockRejectedValueOnce('非错误')
    await wrapper.find('[data-test="task-trigger"]').trigger('click')
    await flushPromises()
    expect(ElMessage.error).toHaveBeenCalledWith('手动触发失败')
  })

  it('执行记录入口：单选约束与打开抽屉', async () => {
    const { wrapper } = await mountView()

    await selectRows(wrapper, [ROW_ENABLED, ROW_DISABLED])
    await wrapper.find('[data-test="task-logs"]').trigger('click')
    await flushPromises()
    expect(ElMessage.error).toHaveBeenCalledWith('请选择一行（执行记录不支持批量）')

    await selectRows(wrapper, [ROW_ENABLED])
    await wrapper.find('[data-test="task-logs"]').trigger('click')
    await flushPromises()
    const logDrawer = wrapper.findComponent(LogDrawerStub)
    expect(logDrawer.props('modelValue')).toBe(true)
    expect((logDrawer.props('task') as TaskItem).id).toBe('1')
  })

  it('删除：空选守卫、取消、部分失败与全部失败', async () => {
    const { wrapper } = await mountView()
    const state = setup(wrapper)

    await state.deleteSelected()
    expect(ElMessage.error).toHaveBeenCalledWith('请选择至少一个任务')
    expect(deleteMock).not.toHaveBeenCalled()

    await selectRows(wrapper, [ROW_ENABLED])
    vi.mocked(ElMessageBox.confirm).mockRejectedValueOnce('cancel')
    await wrapper.find('[data-test="task-batch-delete"]').trigger('click')
    await flushPromises()
    expect(deleteMock).not.toHaveBeenCalled()

    deleteMock.mockResolvedValueOnce(null)
    deleteMock.mockRejectedValueOnce(new Error('删除失败：2'))
    deleteMock.mockRejectedValueOnce('字符串错误')
    await selectRows(wrapper, [ROW_ENABLED, ROW_DISABLED, ROW_MANUAL])
    await wrapper.find('[data-test="task-batch-delete"]').trigger('click')
    await flushPromises()
    expect(deleteMock).toHaveBeenCalledTimes(3)
    expect(ElMessage.error).toHaveBeenCalledWith('删除失败：2')
    expect(ElMessage.error).toHaveBeenCalledWith('删除失败：导出产物清理（手工）')
    expect(ElMessage.success).toHaveBeenCalledWith('已删除 1 个任务定义')

    deleteMock.mockReset()
    deleteMock.mockRejectedValueOnce(new Error('全部失败'))
    await selectRows(wrapper, [ROW_ENABLED])
    await wrapper.find('[data-test="task-batch-delete"]').trigger('click')
    await flushPromises()
    expect(ElMessage.error).toHaveBeenCalledWith('全部失败')
  })

  it('双击行打开编辑抽屉并回填任务；保存回调与冲突刷新触发重新载入', async () => {
    const { wrapper } = await mountView()

    await wrapper.findAll('.el-table__row')[0]!.trigger('dblclick')
    await flushPromises()
    const formDrawer = wrapper.findComponent(FormDrawerStub)
    expect(formDrawer.props('modelValue')).toBe(true)
    expect((formDrawer.props('task') as TaskItem).id).toBe('1')

    formDrawer.vm.$emit('saved')
    await flushPromises()
    expect(ElMessage.success).toHaveBeenCalledWith('任务已保存')
    expect(listMock).toHaveBeenCalledTimes(2)

    formDrawer.vm.$emit('refresh')
    await flushPromises()
    expect(listMock).toHaveBeenCalledTimes(3)

    formDrawer.vm.$emit('update:modelValue', false)
    await flushPromises()
    expect(wrapper.findComponent(FormDrawerStub).props('modelValue')).toBe(false)

    const logDrawer = wrapper.findComponent(LogDrawerStub)
    logDrawer.vm.$emit('update:modelValue', true)
    await flushPromises()
    expect(wrapper.findComponent(LogDrawerStub).props('modelValue')).toBe(true)
  })

  it('帮助入口按菜单锚点显隐', async () => {
    const pinia = createPinia()
    setActivePinia(pinia)
    useSessionStore(pinia).setCodes(['task:query', 'task:manage', 'task:trigger'])
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [{ path: '/platform/tasks', component: { template: '<div />' } }],
    })
    await router.push('/platform/tasks')
    await router.isReady()
    const wrapper = mount(TaskView, { global: { plugins: [pinia, router], stubs } })
    await flushPromises()
    expect(wrapper.find('[data-test="help-entry"]').exists()).toBe(false)

    useMenuStore(pinia).$patch({ helpKeyByPath: { '/platform/tasks': 'platform:tasks:::' } })
    await flushPromises()
    expect(wrapper.find('[data-test="help-entry"]').exists()).toBe(true)
  })
})

// kiwi_id: 3653
/**
 * 新建 / 编辑任务抽屉用例（阶段十三 06_01 · Kiwi 3653）：
 * 新建默认值与载荷 / 必填与格式校验 / 仅手动触发 / 编辑回填与未知执行体保留 / 已有 cron 不可清空 /
 * 仅手动任务按需开启定时 / 取消与关闭脏数据确认 / 保存成功与 10004 / 70002 / 通用错误 / 非 Error 兜底 / 保存中防重。
 */

import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { ElMessage, ElMessageBox } from 'element-plus'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent } from 'vue'

import { ApiError } from '@/api/error'
import {
  createTask,
  updateTask,
  type TaskItem,
} from '@/api/task'
import TaskFormDrawer from '@/views/system/task/TaskFormDrawer.vue'

vi.mock('@/api/task', () => ({
  createTask: vi.fn(),
  updateTask: vi.fn(),
}))

const createMock = vi.mocked(createTask)
const updateMock = vi.mocked(updateTask)

/** 抽屉桩：渲染标题 / 关闭按钮 / 默认与 footer 插槽，关闭时执行 `before-close`。 */
const DrawerStub = defineComponent({
  name: 'ElDrawer',
  props: {
    modelValue: { type: Boolean, default: false },
    title: { type: String, default: '' },
    beforeClose: { type: Function, default: undefined },
  },
  emits: ['update:modelValue'],
  setup(props, { emit }) {
    function close(): void {
      const done = (): void => emit('update:modelValue', false)
      if (props.beforeClose !== undefined) {
        props.beforeClose(done)
      } else {
        done()
      }
    }
    return { close }
  },
  template:
    '<div><h3 data-test="drawer-title">{{ title }}</h3><button data-test="drawer-x" @click="close">x</button><slot /><slot name="footer" /></div>',
})

/** 全局桩件。 */
const stubs = { ElDrawer: DrawerStub }

/** 任务行工厂。 */
function task(overrides: Partial<TaskItem> = {}): TaskItem {
  return {
    id: '1001',
    code: 'cleanup_orphan_parts',
    name: '孤儿分片清理',
    handler: 'bms_core.tasks.builtin:run_cleanup_orphan_parts',
    cron: '0 3 * * *',
    args: '{"limit": 10}',
    status: 'enabled',
    last_run_at: null,
    next_run_at: null,
    remark: '原备注',
    version: 4,
    ...overrides,
  }
}

/** 挂载抽屉。 */
function mountDrawer(props: { modelValue?: boolean; task?: TaskItem | null } = {}): VueWrapper {
  return mount(TaskFormDrawer, {
    props: { modelValue: true, task: null, ...props },
    global: { stubs },
  })
}

/** 组件 setup 暴露面（测试内读取的表单 / 校验状态）。 */
interface DrawerSetup {
  form: {
    code: string
    name: string
    handler: string
    scheduleMode: string
    cronEnabled: boolean
    argsText: string
    remark: string
    status: string
  }
  handlerOptions: Array<{ value: string; label: string }>
  cronError: string
  save: () => Promise<void>
}

/** 取组件 setup 暴露面。 */
function setup(wrapper: VueWrapper): DrawerSetup {
  return (wrapper.vm as unknown as { $: { setupState: DrawerSetup } }).$.setupState
}

/** 填充新建必填字段（代码 / 名称 / 执行体）。 */
async function fillRequired(wrapper: VueWrapper): Promise<void> {
  await wrapper.find('[data-test="task-form-code"]').setValue('manual_cleanup')
  await wrapper.find('[data-test="task-form-name"]').setValue('手工清理')
  wrapper
    .findAllComponents({ name: 'ElSelect' })[0]!
    .vm.$emit('update:modelValue', 'bms_core.tasks.builtin:run_cleanup_export_artifacts')
  await flushPromises()
}

beforeEach(() => {
  createMock.mockReset()
  updateMock.mockReset()
  vi.spyOn(ElMessageBox, 'confirm').mockResolvedValue('confirm')
  vi.spyOn(ElMessage, 'success').mockImplementation(() => undefined as never)
  vi.spyOn(ElMessage, 'error').mockImplementation(() => undefined as never)
})

describe('TaskFormDrawer（06_01）', () => {
  it('新建：默认值 / 执行体目录与路径提示 / 成功提交载荷与事件', async () => {
    createMock.mockResolvedValueOnce(task({ id: '2001' }))
    const wrapper = mountDrawer()
    expect(wrapper.find('[data-test="drawer-title"]').text()).toBe('新建任务')
    expect(setup(wrapper).form.scheduleMode).toBe('cron')
    expect(wrapper.find('[data-test="task-form-cron-wrap"]').exists()).toBe(true)
    expect(setup(wrapper).handlerOptions).toHaveLength(14)
    expect(wrapper.find('[data-test="task-form-handler-path"]').exists()).toBe(false)

    await fillRequired(wrapper)
    expect(wrapper.find('[data-test="task-form-handler-path"]').text()).toContain(
      'bms_core.tasks.builtin:run_cleanup_export_artifacts',
    )
    await wrapper.find('[data-test="task-form-args"]').setValue(' {"limit": 100} ')
    await wrapper.find('[data-test="task-form-remark"]').setValue(' 说明 ')
    wrapper
      .findAllComponents({ name: 'ElSelect' })[1]!
      .vm.$emit('update:modelValue', 'disabled')
    await flushPromises()

    await wrapper.find('[data-test="task-form-save"]').trigger('click')
    await flushPromises()

    expect(createMock).toHaveBeenCalledWith({
      code: 'manual_cleanup',
      name: '手工清理',
      handler: 'bms_core.tasks.builtin:run_cleanup_export_artifacts',
      cron: '0 0 * * *',
      args: '{"limit": 100}',
      remark: '说明',
      status: 'disabled',
    })
    expect(updateMock).not.toHaveBeenCalled()
    expect(wrapper.emitted('saved')).toHaveLength(1)
    expect(wrapper.emitted('update:modelValue')?.at(-1)).toEqual([false])

    // 表单 submit 事件被阻止（不触发原生提交）。
    await wrapper.find('form').trigger('submit')
  })

  it('新建：必填校验 / 参数 JSON 校验 / Cron 非法阻止保存', async () => {
    const wrapper = mountDrawer()

    await wrapper.find('[data-test="task-form-save"]').trigger('click')
    await flushPromises()
    expect(createMock).not.toHaveBeenCalled()
    expect(wrapper.find('[data-test="task-form-code-error"]').text()).toBe('请输入任务代码')
    expect(wrapper.find('[data-test="task-form-name-error"]').text()).toBe('请输入任务名称')
    expect(wrapper.find('[data-test="task-form-handler-error"]').text()).toBe('请选择执行体')

    await fillRequired(wrapper)
    await wrapper.find('[data-test="task-form-args"]').setValue('{bad')
    expect(wrapper.find('[data-test="task-form-args-error"]').text()).toBe('任务参数不是合法 JSON')
    await wrapper.find('[data-test="task-form-save"]').trigger('click')
    expect(createMock).not.toHaveBeenCalled()

    await wrapper.find('[data-test="task-form-args"]').setValue('123')
    expect(wrapper.find('[data-test="task-form-args-error"]').text()).toBe('任务参数顶层须为 JSON 对象或数组')
    await wrapper.find('[data-test="task-form-args"]').setValue('')
    expect(wrapper.find('[data-test="task-form-args-error"]').exists()).toBe(false)

    await wrapper.find('[data-test="cron-minute"]').setValue('bad')
    await flushPromises()
    expect(setup(wrapper).cronError).not.toBe('')
    await wrapper.find('[data-test="task-form-save"]').trigger('click')
    await flushPromises()
    expect(createMock).not.toHaveBeenCalled()

    await wrapper.find('[data-test="cron-minute"]').setValue('0')
    await wrapper.find('[data-test="cron-hour"]').setValue('4')
    await flushPromises()
    expect(setup(wrapper).cronError).toBe('')
    createMock.mockResolvedValueOnce(task({ id: '2002' }))
    await wrapper.find('[data-test="task-form-save"]').trigger('click')
    await flushPromises()
    expect(createMock).toHaveBeenCalledWith({
      code: 'manual_cleanup',
      name: '手工清理',
      handler: 'bms_core.tasks.builtin:run_cleanup_export_artifacts',
      cron: '0 4 * * *',
      args: null,
      remark: null,
      status: 'enabled',
    })
  })

  it('新建：仅手动触发（不展示 Cron 编辑器，提交 cron 为 null）', async () => {
    createMock.mockResolvedValueOnce(task({ id: '2003' }))
    const wrapper = mountDrawer()
    wrapper.findComponent({ name: 'ElRadioGroup' }).vm.$emit('update:modelValue', 'manual')
    await flushPromises()
    expect(wrapper.find('[data-test="task-form-manual-hint"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="task-form-cron-wrap"]').exists()).toBe(false)

    await fillRequired(wrapper)
    await wrapper.find('[data-test="task-form-save"]').trigger('click')
    await flushPromises()
    expect(createMock).toHaveBeenCalledWith({
      code: 'manual_cleanup',
      name: '手工清理',
      handler: 'bms_core.tasks.builtin:run_cleanup_export_artifacts',
      cron: null,
      args: null,
      remark: null,
      status: 'enabled',
    })
  })

  it('编辑（已有 cron）：代码只读 / 不可清空提示 / 未知执行体保留 / 载荷含版本与 cron / 空串清空参数备注', async () => {
    updateMock.mockResolvedValueOnce(task({ version: 5 }))
    const editTask = task({ handler: 'custom.module:run_custom' })
    const wrapper = mountDrawer({ task: editTask })

    expect(wrapper.find('[data-test="drawer-title"]').text()).toBe('编辑任务')
    expect(setup(wrapper).handlerOptions[0]).toEqual({
      value: 'custom.module:run_custom',
      label: '当前执行体（未在内置目录中）',
    })
    expect(wrapper.find('[data-test="task-form-code"]').attributes('disabled')).toBeDefined()
    expect(wrapper.find('[data-test="task-form-schedule-locked"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="task-form-cron-wrap"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="task-form-cron-enabled"]').exists()).toBe(false)

    await wrapper.find('[data-test="task-form-args"]').setValue('')
    await wrapper.find('[data-test="task-form-remark"]').setValue('')
    await wrapper.find('[data-test="task-form-save"]').trigger('click')
    await flushPromises()

    expect(updateMock).toHaveBeenCalledWith('1001', {
      version: 4,
      name: '孤儿分片清理',
      handler: 'custom.module:run_custom',
      cron: '0 3 * * *',
      args: '',
      remark: '',
    })
    expect(wrapper.emitted('saved')).toHaveLength(1)
  })

  it('编辑（仅手动）：默认不展示 Cron，可勾选开启并提交 cron；再次取消勾选回到仅手动', async () => {
    updateMock.mockResolvedValueOnce(task({ version: 5 }))
    updateMock.mockResolvedValueOnce(task({ version: 6 }))
    const wrapper = mountDrawer({ task: task({ cron: null, args: null, remark: null }) })

    expect(wrapper.find('[data-test="task-form-cron-wrap"]').exists()).toBe(false)
    expect(wrapper.find('[data-test="task-form-cron-enabled-hint"]').text()).toContain('当前为仅手动触发')

    // 未开启定时：编辑提交不带 cron 字段（保留后端原值）。
    await wrapper.find('[data-test="task-form-save"]').trigger('click')
    await flushPromises()
    expect(updateMock).toHaveBeenLastCalledWith('1001', {
      version: 4,
      name: '孤儿分片清理',
      handler: 'bms_core.tasks.builtin:run_cleanup_orphan_parts',
      args: '',
      remark: '',
    })

    wrapper.findComponent({ name: 'ElCheckbox' }).vm.$emit('update:modelValue', true)
    await flushPromises()
    expect(wrapper.find('[data-test="task-form-cron-wrap"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="task-form-cron-enabled-hint"]').text()).toContain('开启后按下方 Cron 表达式定时调度')

    wrapper.findComponent({ name: 'ElCheckbox' }).vm.$emit('update:modelValue', false)
    await flushPromises()
    expect(wrapper.find('[data-test="task-form-cron-wrap"]').exists()).toBe(false)

    wrapper.findComponent({ name: 'ElCheckbox' }).vm.$emit('update:modelValue', true)
    await flushPromises()
    await wrapper.find('[data-test="cron-hour"]').setValue('5')
    await wrapper.find('[data-test="task-form-save"]').trigger('click')
    await flushPromises()

    expect(updateMock).toHaveBeenLastCalledWith('1001', {
      version: 4,
      name: '孤儿分片清理',
      handler: 'bms_core.tasks.builtin:run_cleanup_orphan_parts',
      cron: '0 5 * * *',
      args: '',
      remark: '',
    })
  })

  it('关闭：取消按钮与抽屉关闭均做脏数据确认', async () => {
    const wrapper = mountDrawer()

    await wrapper.find('[data-test="task-form-cancel"]').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('update:modelValue')?.at(-1)).toEqual([false])

    await wrapper.find('[data-test="task-form-name"]').setValue('已修改')
    vi.mocked(ElMessageBox.confirm).mockRejectedValueOnce('cancel')
    await wrapper.find('[data-test="task-form-cancel"]').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('update:modelValue')).toHaveLength(1)

    vi.mocked(ElMessageBox.confirm).mockResolvedValueOnce('confirm')
    await wrapper.find('[data-test="task-form-cancel"]').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('update:modelValue')).toHaveLength(2)

    // 抽屉关闭拦截：脏数据确认取消时保持打开。
    vi.mocked(ElMessageBox.confirm).mockRejectedValueOnce('cancel')
    await wrapper.find('[data-test="drawer-x"]').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('update:modelValue')).toHaveLength(2)

    vi.mocked(ElMessageBox.confirm).mockResolvedValueOnce('confirm')
    await wrapper.find('[data-test="drawer-x"]').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('update:modelValue')).toHaveLength(3)

    // 未变更时直接关闭（不再确认）。
    const fresh = mountDrawer()
    await fresh.find('[data-test="drawer-x"]').trigger('click')
    await flushPromises()
    expect(fresh.emitted('update:modelValue')?.at(-1)).toEqual([false])
  })

  it('保存失败：10004 冲突关闭并刷新 / 70002 内联展示且随 Cron 变更清除 / 通用错误 / 非 Error 兜底', async () => {
    const wrapper = mountDrawer()
    await fillRequired(wrapper)

    createMock.mockRejectedValueOnce(new ApiError(10004, '版本冲突'))
    await wrapper.find('[data-test="task-form-save"]').trigger('click')
    await flushPromises()
    expect(ElMessage.error).toHaveBeenCalledWith('任务定义已被他人修改，请刷新后重试（10004）')
    expect(wrapper.emitted('refresh')).toHaveLength(1)
    expect(wrapper.emitted('update:modelValue')?.at(-1)).toEqual([false])

    createMock.mockRejectedValueOnce(new ApiError(70002, '任务 Cron 表达式非法'))
    await wrapper.find('[data-test="task-form-save"]').trigger('click')
    await flushPromises()
    expect(wrapper.find('[data-test="task-form-server-cron-error"]').text()).toBe('任务 Cron 表达式非法')
    expect(ElMessage.error).toHaveBeenCalledWith('任务 Cron 表达式非法')

    await wrapper.find('[data-test="cron-hour"]').setValue('6')
    await flushPromises()
    expect(wrapper.find('[data-test="task-form-server-cron-error"]').exists()).toBe(false)

    createMock.mockRejectedValueOnce(new ApiError(70005, '任务定义重复'))
    await wrapper.find('[data-test="task-form-save"]').trigger('click')
    await flushPromises()
    expect(ElMessage.error).toHaveBeenCalledWith('任务定义重复')

    createMock.mockRejectedValueOnce(new Error('网络错误'))
    await wrapper.find('[data-test="task-form-save"]').trigger('click')
    await flushPromises()
    expect(ElMessage.error).toHaveBeenCalledWith('网络错误')

    createMock.mockRejectedValueOnce('非错误对象')
    await wrapper.find('[data-test="task-form-save"]').trigger('click')
    await flushPromises()
    expect(ElMessage.error).toHaveBeenCalledWith('任务保存失败')
  })

  it('保存中防重复提交：按钮 loading 期间二次点击不再请求', async () => {
    let resolveSave: (value: TaskItem) => void = () => undefined
    createMock.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          resolveSave = resolve
        }),
    )
    const wrapper = mountDrawer()
    await fillRequired(wrapper)

    await wrapper.find('[data-test="task-form-save"]').trigger('click')
    expect(createMock).toHaveBeenCalledTimes(1)
    await setup(wrapper).save()
    expect(createMock).toHaveBeenCalledTimes(1)

    resolveSave(task({ id: '3001' }))
    await flushPromises()
    expect(wrapper.emitted('saved')).toHaveLength(1)
  })

  it('打开时按目标初始化；未打开时不初始化', async () => {
    const closed = mountDrawer({ modelValue: false, task: task() })
    expect(setup(closed).form.code).toBe('')

    await closed.setProps({ modelValue: true, task: task({ name: '打开后' }) })
    await flushPromises()
    expect(setup(closed).form.name).toBe('打开后')
    expect(setup(closed).form.handler).toBe('bms_core.tasks.builtin:run_cleanup_orphan_parts')
  })
})

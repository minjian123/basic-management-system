/* eslint-disable @typescript-eslint/no-explicit-any -- 测试暴露方法动态访问 */
/** 建模画布件单测（06_02）：生命周期 / 事件订阅 / 命令栈 / 元素创建 / 属性写回 / XML 双向回写 / 拖拽与只读。 */

import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'

const canvasState = vi.hoisted(() => {
  const createBpmnCanvas = vi.fn()
  const buildHandle = (overrides: Record<string, unknown> = {}) => {
    const handlers = new Map<string, (payload?: never) => void>()
    const offs: ReturnType<typeof vi.fn>[] = []
    const handle = {
      mode: 'modeler',
      instance: {},
      importXml: vi.fn(async () => undefined),
      saveXml: vi.fn(
        async () =>
          '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"><bpmn:process id="P" isExecutable="true"><bpmn:startEvent id="s" /><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f" sourceRef="s" targetRef="e" /></bpmn:process></bpmn:definitions>',
      ),
      on: vi.fn((event: string, handler: (payload?: never) => void) => {
        handlers.set(event, handler)
        const off = vi.fn()
        offs.push(off)
        return off
      }),
      select: vi.fn(),
      highlight: vi.fn(),
      highlightMany: vi.fn(),
      scrollTo: vi.fn(),
      zoomBy: vi.fn(),
      zoomTo: vi.fn(),
      fitViewport: vi.fn(),
      undo: vi.fn(),
      redo: vi.fn(),
      canUndo: vi.fn(() => true),
      canRedo: vi.fn(() => false),
      createElement: vi.fn((type: string, options?: Record<string, unknown>) => ({ id: 'created', type, options })),
      updateProperties: vi.fn(),
      setEventDefinition: vi.fn(),
      setLoopCharacteristics: vi.fn(),
      setDefaultFlow: vi.fn(),
      updateProcessProperties: vi.fn(),
      syncDeclarations: vi.fn(),
      screenToDiagramPoint: vi.fn(() => ({ x: 10, y: 20 })),
      destroy: vi.fn(),
      ...overrides,
    }
    return { handle, handlers, offs }
  }
  return { createBpmnCanvas, buildHandle }
})

vi.mock('../src/utils/bpmnCanvas', () => ({
  bpmnElementType: (type: string) => String(type).split(':').pop()?.replace(/^[A-Z]/, (c) => c.toLowerCase()),
  createBpmnCanvas: (...args: unknown[]) => canvasState.createBpmnCanvas(...args),
}))

import ProcessCanvas from '../src/components/approval/ProcessCanvas.vue'

const XML = '<bpmn:definitions />'

/** 挂载并等待画布就绪。 */
async function mountReady(props: Record<string, unknown> = {}) {
  const built = canvasState.buildHandle()
  canvasState.createBpmnCanvas.mockResolvedValue(built.handle)
  const wrapper = mount(ProcessCanvas, { props: { xml: XML, ...props } })
  await flushPromises()
  return { wrapper, ...built }
}

describe('ProcessCanvas 画布件', () => {
  it('空 XML 直接进入 empty，未就绪时各方法安全返回', async () => {
    canvasState.createBpmnCanvas.mockClear()
    const wrapper = mount(ProcessCanvas, { props: { xml: '' } })
    await flushPromises()
    expect(canvasState.createBpmnCanvas).not.toHaveBeenCalled()
    expect(wrapper.attributes('data-state')).toBe('empty')
    const vm = wrapper.vm as any
    await expect(vm.flushXml()).resolves.toBeUndefined()
    expect(vm.createElement('userTask')).toBeUndefined()
    expect(vm.createElementAtClientPoint('userTask', 1, 2)).toBeUndefined()
    vm.updateProperties('u1', { name: 'x' })
    vm.setEventDefinition('u1', { eventDefinition: 'none' })
    vm.setLoopCharacteristics('u1', { loopType: 'none' })
    vm.setDefaultFlow('f1', true)
    vm.updateProcessProperties({ name: 'x' })
    vm.syncDeclarations([])
    vm.highlightMany(['u1'])
    vm.highlight('u1')
    vm.undo()
    vm.redo()
    vm.zoomBy(0.1)
    vm.fitViewport()
    await wrapper.setProps({ xml: '<bpmn:definitions />', selectedId: 'u1', readOnly: true })
    await flushPromises()
    wrapper.unmount()
  })

  it('初始化成功：事件订阅 / 选中 / 命令栈 / 加载态', async () => {
    let resolveImport: () => void = () => undefined
    const importGate = new Promise<void>((resolve) => {
      resolveImport = resolve
    })
    const built = canvasState.buildHandle({
      importXml: vi.fn(() => importGate),
    })
    canvasState.createBpmnCanvas.mockClear()
    canvasState.createBpmnCanvas.mockResolvedValue(built.handle)
    const wrapper = mount(ProcessCanvas, { props: { xml: XML } })
    await flushPromises()
    expect(wrapper.find('[data-test="canvas-note"]').exists()).toBe(true)
    resolveImport()
    await flushPromises()
    expect(wrapper.attributes('data-state')).toBe('ready')
    expect(built.handle.importXml).toHaveBeenCalledWith(XML)
    expect(wrapper.emitted('ready')).toBeTruthy()
    expect(wrapper.emitted('command-state')?.[0]?.[0]).toEqual({ canUndo: true, canRedo: false })

    const selectionHandler = built.handlers.get('selection.changed')!
    selectionHandler({} as never)
    expect(wrapper.emitted('select')?.at(-1)).toEqual([null])
    selectionHandler({
      newSelection: [{ id: 'u1', type: 'bpmn:UserTask', businessObject: { name: '任务' } }],
    } as never)
    expect(wrapper.emitted('select')?.at(-1)).toEqual([{ id: 'u1', type: 'userTask', name: '任务' }])
    selectionHandler({ newSelection: [{ id: 't1', type: 'bpmn:Task' }] } as never)
    expect(wrapper.emitted('select')?.at(-1)).toEqual([{ id: 't1', type: 'task', name: undefined }])
    selectionHandler({ newSelection: [] } as never)
    expect(wrapper.emitted('select')?.at(-1)).toEqual([null])

    const commandHandler = built.handlers.get('commandStack.changed')!
    commandHandler()
    await flushPromises()
    expect(wrapper.emitted('update:xml')).toBeTruthy()
    expect(wrapper.emitted('change')).toBeTruthy()
    wrapper.unmount()
  })

  it('初始化失败：异常对象与字符串拒绝均降级', async () => {
    canvasState.createBpmnCanvas.mockRejectedValue(new Error('加载失败'))
    const errorWrapper = mount(ProcessCanvas, { props: { xml: XML } })
    await flushPromises()
    expect(errorWrapper.attributes('data-state')).toBe('error')
    expect(errorWrapper.find('[data-test="canvas-error"]').exists()).toBe(true)
    expect(errorWrapper.emitted('error')?.[0]).toEqual([{ reason: '加载失败' }])
    errorWrapper.unmount()

    canvasState.createBpmnCanvas.mockRejectedValue('boom')
    const fallbackWrapper = mount(ProcessCanvas, { props: { xml: XML } })
    await flushPromises()
    expect(fallbackWrapper.emitted('error')?.[0]).toEqual([{ reason: 'BPMN 加载失败' }])
    fallbackWrapper.unmount()
  })

  it('建模方法：创建 / 写回 / 高亮 / 命令栈 / 只读拦截', async () => {
    const { wrapper, handle } = await mountReady({ selectedId: 'u1' })
    const vm = wrapper.vm as any
    expect(vm.createElement('userTask')).toEqual({ id: 'created', type: 'userTask', options: { hostId: 'u1' } })
    expect(handle.createElement).toHaveBeenLastCalledWith('userTask', { hostId: 'u1' })
    await wrapper.setProps({ selectedId: '' })
    vm.createElement('userTask', { x: 1, y: 2 })
    expect(handle.createElement).toHaveBeenLastCalledWith('userTask', { position: { x: 1, y: 2 } })
    expect(vm.createElementAtClientPoint('userTask', 20, 30)).toEqual({
      id: 'created',
      type: 'userTask',
      options: { position: { x: 10, y: 20 } },
    })
    expect(handle.screenToDiagramPoint).toHaveBeenCalledWith(20, 30, expect.any(HTMLElement))

    vm.updateProperties('u1', { name: 'x' })
    vm.setEventDefinition('u1', { eventDefinition: 'none' })
    vm.setLoopCharacteristics('u1', { loopType: 'none' })
    vm.setDefaultFlow('f1', true)
    vm.updateProcessProperties({ name: '流程' })
    vm.syncDeclarations([{ kind: 'message', id: 'm1', name: '消息' }])
    vm.highlightMany(['u1'])
    vm.highlight('u1')
    vm.highlight()
    vm.undo()
    vm.redo()
    vm.zoomBy(0.2)
    vm.fitViewport()
    await vm.flushXml()
    expect(handle.updateProperties).toHaveBeenCalledWith('u1', { name: 'x' })
    expect(handle.setEventDefinition).toHaveBeenCalledWith('u1', { eventDefinition: 'none' })
    expect(handle.setLoopCharacteristics).toHaveBeenCalledWith('u1', { loopType: 'none' })
    expect(handle.setDefaultFlow).toHaveBeenCalledWith('f1', true)
    expect(handle.updateProcessProperties).toHaveBeenCalledWith({ name: '流程' })
    expect(handle.syncDeclarations).toHaveBeenCalledWith([{ kind: 'message', id: 'm1', name: '消息' }])
    expect(handle.highlightMany).toHaveBeenCalledWith(['u1'])
    expect(handle.highlight).toHaveBeenCalledWith('u1')
    expect(handle.undo).toHaveBeenCalled()
    expect(handle.redo).toHaveBeenCalled()
    expect(handle.zoomBy).toHaveBeenCalledWith(0.2)
    expect(handle.fitViewport).toHaveBeenCalled()

    await wrapper.setProps({ readOnly: true })
    await wrapper.setProps({ selectedId: 'u1' })
    handle.createElement.mockClear()
    expect(vm.createElement('userTask')).toBeUndefined()
    expect(vm.createElementAtClientPoint('userTask', 1, 2)).toBeUndefined()
    vm.updateProperties('u1', { name: 'y' })
    vm.setEventDefinition('u1', { eventDefinition: 'none' })
    vm.setLoopCharacteristics('u1', { loopType: 'none' })
    vm.setDefaultFlow('f1', false)
    vm.updateProcessProperties({ name: '只读' })
    vm.syncDeclarations([])
    expect(handle.createElement).not.toHaveBeenCalled()
    expect(handle.updateProperties).toHaveBeenCalledTimes(1)
    expect(handle.setDefaultFlow).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('XML / 选中 / 只读 watcher 与卸载清理', async () => {
    const { wrapper, handle, offs } = await mountReady()
    const xml = wrapper.props('xml')
    expect(xml).toBe(XML)
    // 等价结构不重导
    handle.saveXml.mockResolvedValueOnce(
      '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"><bpmn:process id="P" isExecutable="true"><bpmn:startEvent id="s" /><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f" sourceRef="s" targetRef="e" /></bpmn:process></bpmn:definitions>',
    )
    await wrapper.setProps({ xml: '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"><bpmn:process id="P" isExecutable="true"><bpmn:startEvent id="s" /><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f" sourceRef="s" targetRef="e" /></bpmn:process></bpmn:definitions>' })
    await flushPromises()
    expect(handle.importXml).toHaveBeenCalledTimes(1)
    // 语义变化重导
    handle.saveXml.mockResolvedValueOnce('<bpmn:definitions><bpmn:process id="R" isExecutable="true" /></bpmn:definitions>')
    await wrapper.setProps({ xml: '<bpmn:definitions><bpmn:process id="Q" isExecutable="true" /></bpmn:definitions>' })
    await flushPromises()
    expect(handle.importXml).toHaveBeenCalledTimes(2)
    // 空 XML 不重导
    await wrapper.setProps({ xml: '' })
    await flushPromises()
    expect(handle.importXml).toHaveBeenCalledTimes(2)

    await wrapper.setProps({ selectedId: 'u1' })
    expect(handle.select).toHaveBeenLastCalledWith('u1')
    await wrapper.setProps({ selectedId: '' })
    expect(handle.select).toHaveBeenLastCalledWith(undefined)
    await wrapper.setProps({ readOnly: true })
    expect(wrapper.attributes('data-readonly')).toBe('true')

    wrapper.unmount()
    for (const off of offs) {
      expect(off).toHaveBeenCalled()
    }
    expect(handle.destroy).toHaveBeenCalled()
  })
})

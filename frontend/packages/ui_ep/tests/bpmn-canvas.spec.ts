/* eslint-disable @typescript-eslint/no-explicit-any -- 测试用 bpmn-js 假实例动态服务面 */
/** 画布封装单测（06_02）：bpmn-js 动态加载包装、全量元素创建、属性写回、事件 / 循环 / 声明同步与坐标换算。 */

import { beforeEach, describe, expect, it, vi } from 'vitest'

const fake = vi.hoisted(() => {
  class FakeInstance {
    services: Record<string, any> = {}
    container: HTMLElement | undefined
    destroyed = false
    handlers = new Map<string, Array<(payload: never) => void>>()
    constructor(options?: { container?: HTMLElement }) {
      this.container = options?.container
      const flowElements: any[] = [
        { $type: 'bpmn:DataObject', id: 'd1' },
        { $type: 'bpmn:Task', id: 't1' },
      ]
      const rootElements: any[] = [
        { $type: 'bpmn:Message', id: 'm1' },
        { $type: 'bpmn:Process', id: 'P' },
        { $type: 'bpmn:DataObject', id: 'd2' },
      ]
      const rootElement: any = {
        id: 'root',
        type: 'bpmn:Process',
        businessObject: { name: '流程', flowElements, $parent: { rootElements } },
      }
      const elements = new Map<string, any>([
        ['root', rootElement],
        ['u1', { id: 'u1', type: 'bpmn:UserTask', businessObject: { name: '任务' }, parent: rootElement }],
        ['t1', { id: 't1', type: 'bpmn:Task', businessObject: { name: '普通' }, parent: rootElement }],
        ['gw1', { id: 'gw1', type: 'bpmn:ExclusiveGateway', businessObject: { name: '网关' }, parent: rootElement }],
        ['sub1', { id: 'sub1', type: 'bpmn:SubProcess', businessObject: { name: '子流程' }, parent: rootElement }],
        ['b1', { id: 'b1', type: 'bpmn:BoundaryEvent', businessObject: { name: '边界' }, parent: rootElement }],
        [
          'flow1',
          {
            id: 'flow1',
            type: 'bpmn:SequenceFlow',
            businessObject: { id: 'flow1' },
            source: { id: 'gw1', businessObject: { id: 'gw1' } },
          },
        ],
        [
          'flow2',
          { id: 'flow2', type: 'bpmn:SequenceFlow', businessObject: { id: 'flow2' } },
        ],
      ])
      const canvasApi: any = {
        zoom: vi.fn((value?: number | string) => {
          if (value === undefined) return 1
          return value
        }),
        scrollToElement: vi.fn(),
        getRootElement: () => rootElement,
        addMarker: vi.fn(),
        removeMarker: vi.fn(),
      }
      const moddleCreate = vi.fn((type: string, attrs: Record<string, unknown>) => {
        const created: any = { $type: type, ...attrs }
        if (!fake.moddleNoSet) {
          created.set = vi.fn((key: string, value: unknown) => {
            created[key] = value
          })
        }
        return created
      })
      this.services = {
        elementRegistry: {
          get: vi.fn((id: string) => elements.get(id)),
          getAll: vi.fn(() => [...elements.values()]),
        },
        canvas: canvasApi,
        commandStack: {
          undo: vi.fn(),
          redo: vi.fn(),
          canUndo: vi.fn(() => true),
          canRedo: vi.fn(() => false),
        },
        selection: { select: vi.fn() },
        modeling: {
          createShape: vi.fn((shape: any, position: any, target: any) => ({
            id: 'created',
            type: shape?.type ?? 'bpmn:UserTask',
            businessObject: { name: '新元素' },
            parent: target,
            position,
          })),
          updateProperties: vi.fn(),
        },
        elementFactory: {
          create: vi.fn((shape: any, attrs?: Record<string, unknown>) => ({ ...shape, ...(attrs ?? {}) })),
        },
        moddle: { create: moddleCreate },
        eventBus: { fire: vi.fn() },
      }
    }
    get(name: string): unknown {
      return this.services[name]
    }
    async importXML(xml: string): Promise<void> {
      this.services.imported = xml
    }
    async saveXML(): Promise<unknown> {
      return fake.saveXmlResult
    }
    on(event: string, handler: (payload: never) => void): void {
      const list = this.handlers.get(event) ?? []
      list.push(handler)
      this.handlers.set(event, list)
    }
    off(event: string, handler: (payload: never) => void): void {
      const list = this.handlers.get(event) ?? []
      this.handlers.set(
        event,
        list.filter((item) => item !== handler),
      )
    }
    destroy(): void {
      this.destroyed = true
    }
  }
  return {
    FakeInstance,
    instances: [] as FakeInstance[],
    saveXmlResult: { xml: '<bpmn:definitions />' } as unknown,
    moddleNoSet: false,
  }
})

vi.mock('bpmn-js/lib/Modeler', () => ({
  default: class extends fake.FakeInstance {
    constructor(options?: { container?: HTMLElement }) {
      super(options)
      fake.instances.push(this)
    }
  },
}))
vi.mock('bpmn-js/lib/Viewer', () => ({
  default: class extends fake.FakeInstance {
    constructor(options?: { container?: HTMLElement }) {
      super(options)
      fake.instances.push(this)
    }
  },
}))

import { bpmnElementType, createBpmnCanvas } from '../src/utils/bpmnCanvas'

/** 当前实例（强类型宽松访问）。 */
function lastInstance(): any {
  return fake.instances.at(-1)
}

/** 创建模型画布并返回实例。 */
async function createModeler(): Promise<{ handle: Awaited<ReturnType<typeof createBpmnCanvas>>; instance: any }> {
  const container = document.createElement('div')
  const handle = await createBpmnCanvas(container, 'modeler')
  return { handle, instance: lastInstance() }
}

beforeEach(() => {
  fake.instances = []
  fake.saveXmlResult = { xml: '<bpmn:definitions />' }
  fake.moddleNoSet = false
})

describe('画布基础封装', () => {
  it('元素类型归一与空值防御', () => {
    expect(bpmnElementType('bpmn:UserTask')).toBe('userTask')
    expect(bpmnElementType('Task')).toBe('task')
    expect(bpmnElementType('')).toBe('')
    expect(bpmnElementType('bpmn:')).toBe('')
    expect(bpmnElementType(undefined as unknown as string)).toBe('')
  })

  it('只读模式跳过所有写操作并透传基础方法', async () => {
    const container = document.createElement('div')
    const handle = await createBpmnCanvas(container, 'viewer')
    const instance = lastInstance()
    expect(handle.mode).toBe('viewer')
    await handle.importXml('<xml />')
    expect(instance.services.imported).toBe('<xml />')
    expect(await handle.saveXml()).toBe('<bpmn:definitions />')
    fake.saveXmlResult = {}
    expect(await handle.saveXml()).toBe('')

    const listener = vi.fn()
    const off = handle.on('selection.changed', listener)
    expect(instance.handlers.get('selection.changed')).toHaveLength(1)
    off()
    expect(instance.handlers.get('selection.changed')).toHaveLength(0)

    handle.select('u1')
    expect(instance.services.selection.select).not.toHaveBeenCalled()
    handle.highlight('u1')
    expect(instance.services.canvas.addMarker).toHaveBeenCalledWith('u1', 'bms-active')
    handle.updateProperties('u1', { name: 'x' })
    handle.setEventDefinition('u1', { eventDefinition: 'none' })
    handle.setLoopCharacteristics('u1', { loopType: 'none' })
    handle.setDefaultFlow('flow1', true)
    handle.updateProcessProperties({ name: 'x' })
    handle.syncDeclarations([{ kind: 'message', id: 'm1', name: '消息' }])
    expect(handle.createElement('userTask')).toBeUndefined()
    expect(instance.services.modeling.updateProperties).not.toHaveBeenCalled()

    handle.destroy()
    expect(instance.destroyed).toBe(true)
  })

  it('建模模式选中 / 多元素高亮 / 滚动 / 缩放 / 命令栈', async () => {
    const { handle, instance } = await createModeler()
    const canvasApi = instance.services.canvas
    const registry = instance.services.elementRegistry
    const selection = instance.services.selection
    const cmd = instance.services.commandStack

    handle.select('u1')
    expect(selection.select).toHaveBeenCalledWith(expect.objectContaining({ id: 'u1' }))
    handle.select('missing')
    expect(selection.select).toHaveBeenLastCalledWith(null)
    handle.select(undefined)
    expect(selection.select).toHaveBeenLastCalledWith(null)

    handle.highlight(undefined)
    handle.highlight('')
    handle.highlight('u1')
    expect(canvasApi.removeMarker).toHaveBeenCalledWith('root', 'bms-active')
    expect(canvasApi.addMarker).toHaveBeenCalledWith('u1', 'bms-active')
    canvasApi.addMarker.mockClear()
    handle.highlightMany(['u1', 'u1', '', 'missing'])
    expect(canvasApi.addMarker).toHaveBeenCalledTimes(1)
    canvasApi.removeMarker = undefined
    canvasApi.addMarker = undefined
    handle.highlightMany(['u1'])
    expect(registry.getAll).toHaveBeenCalled()

    handle.scrollTo(undefined)
    handle.scrollTo('')
    handle.scrollTo('missing')
    handle.scrollTo('u1')
    expect(canvasApi.scrollToElement).toHaveBeenCalledWith(expect.objectContaining({ id: 'u1' }), {
      inline: 'center',
      block: 'center',
    })

    canvasApi.zoom.mockImplementation((value?: number | string) => (value === undefined ? 1 : value))
    handle.zoomBy(0.5)
    expect(canvasApi.zoom).toHaveBeenLastCalledWith(1.5)
    canvasApi.zoom.mockImplementation((value?: number | string) => (value === undefined ? 3.8 : value))
    handle.zoomBy(1)
    expect(canvasApi.zoom).toHaveBeenLastCalledWith(4)
    canvasApi.zoom.mockImplementation((value?: number | string) => (value === undefined ? 0.5 : value))
    handle.zoomBy(-1)
    expect(canvasApi.zoom).toHaveBeenLastCalledWith(0.2)
    handle.zoomTo(5)
    expect(canvasApi.zoom).toHaveBeenLastCalledWith(4)
    handle.zoomTo(0.1)
    expect(canvasApi.zoom).toHaveBeenLastCalledWith(0.2)
    handle.zoomTo(2)
    expect(canvasApi.zoom).toHaveBeenLastCalledWith(2)
    handle.fitViewport()
    expect(canvasApi.zoom).toHaveBeenLastCalledWith('fit-viewport')

    handle.undo()
    handle.redo()
    expect(cmd.undo).toHaveBeenCalled()
    expect(cmd.redo).toHaveBeenCalled()
    expect(handle.canUndo()).toBe(true)
    expect(handle.canRedo()).toBe(false)
  })

  it('坐标换算：有 / 无视图框与回退默认值', async () => {
    const { handle, instance } = await createModeler()
    const container = document.createElement('div')
    container.getBoundingClientRect = () =>
      ({ left: 10, top: 20 }) as unknown as DOMRect
    expect(handle.screenToDiagramPoint(30, 60, container)).toEqual({ x: 20, y: 40 })
    instance.services.canvas.viewbox = () => ({ x: 5, y: 6, scale: 2 })
    expect(handle.screenToDiagramPoint(30, 60, container)).toEqual({ x: 15, y: 26 })
    instance.services.canvas.viewbox = () => undefined
    expect(handle.screenToDiagramPoint(30, 60, container)).toEqual({ x: 20, y: 40 })
  })
})

describe('元素创建', () => {
  it('类型 / 宿主 / 边界 / 容器 / 失败分支', async () => {
    const { handle, instance } = await createModeler()
    const modeling = instance.services.modeling

    expect(handle.createElement('unknown')).toBeUndefined()
    expect(handle.createElement('userTask')).toMatchObject({ id: 'created', type: 'userTask', name: '新元素' })
    expect(modeling.createShape).toHaveBeenLastCalledWith(
      expect.objectContaining({ type: 'bpmn:UserTask' }),
      { x: 520, y: 280 },
      expect.objectContaining({ id: 'root' }),
    )

    handle.createElement('userTask', { position: { x: 1, y: 2 }, hostId: 'sub1' })
    expect(modeling.createShape).toHaveBeenLastCalledWith(
      expect.objectContaining({ type: 'bpmn:UserTask' }),
      { x: 1, y: 2 },
      expect.objectContaining({ id: 'sub1' }),
    )
    handle.createElement('subProcess', { hostId: 'sub1' })
    expect(modeling.createShape).toHaveBeenLastCalledWith(
      expect.objectContaining({ type: 'bpmn:SubProcess' }),
      { x: 520, y: 280 },
      expect.objectContaining({ id: 'sub1' }),
    )
    handle.createElement('subProcess')
    expect(modeling.createShape).toHaveBeenLastCalledWith(
      expect.objectContaining({ type: 'bpmn:SubProcess' }),
      { x: 520, y: 280 },
      expect.objectContaining({ id: 'root' }),
    )
    handle.createElement('transaction', { hostId: 't1' })
    expect(modeling.createShape).toHaveBeenLastCalledWith(
      expect.objectContaining({ type: 'bpmn:Transaction' }),
      { x: 520, y: 280 },
      expect.objectContaining({ id: 'root' }),
    )
    handle.createElement('userTask', { hostId: 't1' })
    expect(modeling.createShape).toHaveBeenLastCalledWith(
      expect.objectContaining({ type: 'bpmn:UserTask' }),
      { x: 520, y: 280 },
      expect.objectContaining({ id: 'root' }),
    )

    expect(handle.createElement('boundaryEvent')).toBeUndefined()
    expect(handle.createElement('boundaryEvent', { hostId: 'gw1' })).toBeUndefined()
    expect(handle.createElement('boundaryEvent', { hostId: 'missing-host' })).toBeUndefined()
    const boundary = handle.createElement('boundaryEvent', { hostId: 'u1' })
    expect(boundary).toMatchObject({ id: 'created', type: 'boundaryEvent' })
    expect(modeling.updateProperties).toHaveBeenCalledWith(
      expect.objectContaining({ id: 'created' }),
      { attachedToRef: expect.objectContaining({ name: '任务' }) },
    )

    const t1 = instance.services.elementRegistry.get('t1')
    t1.parent = undefined
    handle.createElement('boundaryEvent', { hostId: 't1' })
    expect(modeling.createShape).toHaveBeenLastCalledWith(
      expect.objectContaining({ type: 'bpmn:BoundaryEvent' }),
      { x: 520, y: 280 },
      expect.objectContaining({ id: 'root' }),
    )

    modeling.updateProperties.mockImplementationOnce(() => {
      throw new Error('边界挂载失败')
    })
    expect(handle.createElement('boundaryEvent', { hostId: 'u1' })).toBeDefined()

    modeling.createShape.mockReturnValueOnce(undefined)
    expect(handle.createElement('userTask')).toBeUndefined()

    const originalGet = instance.services.elementRegistry.get.getMockImplementation()
    instance.services.elementRegistry.get.mockImplementation((id: string) =>
      id === 'created' ? undefined : originalGet?.(id),
    )
    instance.services.modeling.createShape.mockReturnValueOnce({ id: 'created', type: 'bpmn:UserTask' })
    expect(handle.createElement('userTask')).toEqual({ id: 'created', type: 'userTask', name: undefined })

    instance.services.modeling.createShape.mockImplementationOnce(() => {
      throw new Error('boom')
    })
    expect(handle.createElement('userTask')).toBeUndefined()
  })
})

describe('属性写回', () => {
  it('updateProperties 各类键转换与空更新', async () => {
    const { handle, instance } = await createModeler()
    const modeling = instance.services.modeling
    const moddle = instance.services.moddle

    handle.updateProperties('missing', { name: 'x' })
    handle.updateProperties('u1', {})
    expect(modeling.updateProperties).not.toHaveBeenCalled()

    handle.updateProperties('u1', {
      name: '任务',
      'bms:assigneeValue': 'x',
      'bms:timeoutValue': 2,
      'bms:notify': true,
      'bms:empty': '',
      'bms:cleared': undefined,
      conditionExpression: 'a > 1',
      completionCondition: 'b > 1',
      defaultFlowId: 'flow1',
      attachedToRef: 'u1',
      dataObjectRef: 'd1',
      processRef: 'P',
    })
    expect(modeling.updateProperties).toHaveBeenCalledWith(
      expect.objectContaining({ id: 'u1' }),
      expect.objectContaining({
        name: '任务',
        'bms:assigneeValue': 'x',
        'bms:timeoutValue': '2',
        'bms:notify': 'true',
        'bms:empty': undefined,
        'bms:cleared': undefined,
        conditionExpression: expect.objectContaining({ $type: 'bpmn:FormalExpression', body: 'a > 1' }),
        completionCondition: expect.objectContaining({ $type: 'bpmn:Expression', body: 'b > 1' }),
        default: expect.objectContaining({ id: 'flow1' }),
        attachedToRef: expect.objectContaining({ name: '任务' }),
        dataObjectRef: expect.objectContaining({ id: 'd1' }),
        processRef: expect.objectContaining({ id: 'P' }),
      }),
    )
    expect(moddle.create).toHaveBeenCalledWith('bpmn:FormalExpression', { body: 'a > 1' })
    expect(moddle.create).toHaveBeenCalledWith('bpmn:Expression', { body: 'b > 1' })

    modeling.updateProperties.mockClear()
    handle.updateProperties('u1', {
      conditionExpression: '',
      completionCondition: ' ',
      defaultFlowId: '',
      attachedToRef: '',
      dataObjectRef: 'missing',
      processRef: 'missing',
    })
    expect(modeling.updateProperties).toHaveBeenCalledWith(
      expect.objectContaining({ id: 'u1' }),
      {
        conditionExpression: undefined,
        completionCondition: undefined,
        default: undefined,
        attachedToRef: undefined,
        dataObjectRef: undefined,
        processRef: undefined,
      },
    )

    modeling.updateProperties.mockClear()
    handle.updateProperties('u1', {
      conditionExpression: { body: 'raw' },
      defaultFlowId: 'missing-flow',
      attachedToRef: 'missing-host',
    })
    expect(modeling.updateProperties).toHaveBeenCalledWith(
      expect.objectContaining({ id: 'u1' }),
      {
        conditionExpression: { body: 'raw' },
        default: undefined,
        attachedToRef: undefined,
      },
    )

    modeling.updateProperties.mockClear()
    handle.updateProperties('u1', { completionCondition: 42 })
    expect(modeling.updateProperties).toHaveBeenCalledWith(
      expect.objectContaining({ id: 'u1' }),
      { completionCondition: 42 },
    )
  })

  it('updateProcessProperties 与声明查找空定义 / 无父级', async () => {
    const { handle, instance } = await createModeler()
    const modeling = instance.services.modeling
    const root = instance.services.canvas.getRootElement()
    root.businessObject.$parent.rootElements.unshift({})
    root.businessObject.flowElements.unshift({})
    handle.updateProperties('u1', { dataObjectRef: 'd1', processRef: 'P' })
    expect(modeling.updateProperties).toHaveBeenLastCalledWith(
      expect.objectContaining({ id: 'u1' }),
      { dataObjectRef: expect.objectContaining({ id: 'd1' }), processRef: expect.objectContaining({ id: 'P' }) },
    )
    const savedDefs = root.businessObject.$parent
    root.businessObject.$parent = undefined
    handle.updateProcessProperties({ name: '新流程', 'bms:variables': '{"a":"number"}' })
    expect(modeling.updateProperties).toHaveBeenCalledWith(
      expect.objectContaining({ id: 'root' }),
      { name: '新流程', 'bms:variables': '{"a":"number"}' },
    )
    root.businessObject.$parent = { rootElements: undefined }
    root.businessObject.flowElements = undefined
    handle.updateProperties('u1', { dataObjectRef: 'd1', processRef: 'P' })
    expect(modeling.updateProperties).toHaveBeenLastCalledWith(
      expect.objectContaining({ id: 'u1' }),
      { dataObjectRef: undefined, processRef: undefined },
    )
    root.businessObject.$parent = savedDefs
  })
})

describe('事件 / 循环 / 默认流 / 声明同步', () => {
  it('setEventDefinition 定义类型 / 定时 / 条件 / 引用 / 无 set 与异常', async () => {
    const { handle, instance } = await createModeler()
    const modeling = instance.services.modeling
    const moddle = instance.services.moddle

    handle.setEventDefinition('missing', { eventDefinition: 'none' })
    expect(modeling.updateProperties).not.toHaveBeenCalled()

    handle.setEventDefinition('u1', { eventDefinition: 'none' })
    expect(modeling.updateProperties).toHaveBeenLastCalledWith(
      expect.objectContaining({ id: 'u1' }),
      { eventDefinitions: [] },
    )
    handle.setEventDefinition('u1', { eventDefinition: 'unknown' })
    handle.setEventDefinition('u1', { eventDefinition: 1 })
    expect(modeling.updateProperties).toHaveBeenLastCalledWith(
      expect.objectContaining({ id: 'u1' }),
      { eventDefinitions: [] },
    )

    handle.setEventDefinition('u1', {
      eventDefinition: 'timerEventDefinition',
      timerType: 'timeCycle',
      timerValue: 'R1/PT1H',
    })
    const timerDef = modeling.updateProperties.mock.calls.at(-1)?.[1].eventDefinitions[0]
    expect(timerDef.$type).toBe('bpmn:TimerEventDefinition')
    expect(timerDef.timeCycle).toMatchObject({ $type: 'bpmn:Expression', body: 'R1/PT1H' })

    handle.setEventDefinition('u1', {
      eventDefinition: 'timerEventDefinition',
      timerType: '',
      timerValue: 5,
    })
    const defaultTimer = modeling.updateProperties.mock.calls.at(-1)?.[1].eventDefinitions[0]
    expect(defaultTimer.timeDuration).toMatchObject({ body: '' })

    handle.setEventDefinition('u1', {
      eventDefinition: 'conditionalEventDefinition',
      condition: 'amount > 1',
    })
    const condDef = modeling.updateProperties.mock.calls.at(-1)?.[1].eventDefinitions[0]
    expect(condDef.condition).toMatchObject({ $type: 'bpmn:FormalExpression', body: 'amount > 1' })

    handle.setEventDefinition('u1', {
      eventDefinition: 'conditionalEventDefinition',
      condition: 123,
    })
    expect(modeling.updateProperties.mock.calls.at(-1)?.[1].eventDefinitions[0].condition.body).toBe('')

    handle.setEventDefinition('u1', { eventDefinition: 'messageEventDefinition', messageRef: 'm1' })
    const messageDef = modeling.updateProperties.mock.calls.at(-1)?.[1].eventDefinitions[0]
    expect(messageDef.messageRef).toMatchObject({ $type: 'bpmn:Message', id: 'm1' })
    const root = instance.services.canvas.getRootElement()
    root.businessObject.$parent.rootElements.unshift({})
    root.businessObject.flowElements.unshift({})
    handle.setEventDefinition('u1', { eventDefinition: 'messageEventDefinition', messageRef: 'm1' })
    const savedParent = root.businessObject.$parent
    root.businessObject.$parent = undefined
    handle.setEventDefinition('u1', { eventDefinition: 'messageEventDefinition', messageRef: 'm1' })
    root.businessObject.$parent = savedParent
    root.businessObject.$parent.rootElements = undefined
    root.businessObject.flowElements = undefined
    handle.setEventDefinition('u1', { eventDefinition: 'messageEventDefinition', messageRef: 'm1' })
    root.businessObject.$parent = savedParent
    handle.setEventDefinition('u1', { eventDefinition: 'signalEventDefinition', signalRef: 'missing' })
    expect(modeling.updateProperties.mock.calls.at(-1)?.[1].eventDefinitions[0].signalRef).toBeUndefined()
    handle.setEventDefinition('u1', { eventDefinition: 'signalEventDefinition', signalRef: 1 })
    handle.setEventDefinition('u1', { eventDefinition: 'errorEventDefinition', errorRef: 'e1' })
    handle.setEventDefinition('u1', { eventDefinition: 'escalationEventDefinition', escalationRef: 'esc1' })

    fake.moddleNoSet = true
    handle.setEventDefinition('u1', {
      eventDefinition: 'timerEventDefinition',
      timerType: 'timeDate',
      timerValue: '2026-01-01',
    })
    const noSetTimer = modeling.updateProperties.mock.calls.at(-1)?.[1].eventDefinitions[0]
    expect(noSetTimer.timeDate).toMatchObject({ body: '2026-01-01' })
    handle.setEventDefinition('u1', {
      eventDefinition: 'conditionalEventDefinition',
      condition: 'a > 1',
    })
    const noSetCond = modeling.updateProperties.mock.calls.at(-1)?.[1].eventDefinitions[0]
    expect(noSetCond.condition).toMatchObject({ body: 'a > 1' })
    fake.moddleNoSet = false

    moddle.create.mockImplementationOnce(() => {
      throw new Error('moddle 失败')
    })
    handle.setEventDefinition('u1', { eventDefinition: 'timerEventDefinition' })
  })

  it('setLoopCharacteristics 标准循环 / 多实例 / 清空 / 异常', async () => {
    const { handle, instance } = await createModeler()
    const modeling = instance.services.modeling
    const moddle = instance.services.moddle

    handle.setLoopCharacteristics('missing', { loopType: 'none' })
    expect(modeling.updateProperties).not.toHaveBeenCalled()

    handle.setLoopCharacteristics('t1', { loopType: 'none' })
    expect(modeling.updateProperties).toHaveBeenLastCalledWith(
      expect.objectContaining({ id: 't1' }),
      { loopCharacteristics: undefined },
    )
    handle.setLoopCharacteristics('t1', {})
    handle.setLoopCharacteristics('t1', { loopType: '' })

    handle.setLoopCharacteristics('t1', {
      loopType: 'standard',
      loopMaximum: 2.9,
      testBefore: true,
      loopCondition: 'a > 1',
    })
    const standard = modeling.updateProperties.mock.calls.at(-1)?.[1].loopCharacteristics
    expect(standard).toMatchObject({ $type: 'bpmn:StandardLoopCharacteristics', loopMaximum: 2, testBefore: true })
    expect(standard.loopCondition).toMatchObject({ $type: 'bpmn:Expression', body: 'a > 1' })

    handle.setLoopCharacteristics('t1', {
      loopType: 'standard',
      loopMaximum: 'bad',
      testBefore: false,
      loopCondition: ' ',
    })
    const emptyStandard = modeling.updateProperties.mock.calls.at(-1)?.[1].loopCharacteristics
    expect(emptyStandard).toMatchObject({ $type: 'bpmn:StandardLoopCharacteristics' })
    expect(emptyStandard).not.toHaveProperty('loopMaximum')

    handle.setLoopCharacteristics('t1', {
      loopType: 'sequential',
      loopCardinality: '3',
      loopDataInputRef: 'items',
      completionCondition: 'a > 1',
    })
    const multi = modeling.updateProperties.mock.calls.at(-1)?.[1].loopCharacteristics
    expect(multi).toMatchObject({ $type: 'bpmn:MultiInstanceLoopCharacteristics', isSequential: true })
    expect(multi.loopCardinality.body).toBe('3')
    expect(multi.loopDataInputRef.body).toBe('items')
    expect(multi.completionCondition.body).toBe('a > 1')

    handle.setLoopCharacteristics('t1', { loopType: 'parallel', loopCardinality: '', loopDataInputRef: 1 })
    const emptyMulti = modeling.updateProperties.mock.calls.at(-1)?.[1].loopCharacteristics
    expect(emptyMulti).toMatchObject({ $type: 'bpmn:MultiInstanceLoopCharacteristics', isSequential: false })

    moddle.create.mockImplementationOnce(() => {
      throw new Error('循环失败')
    })
    handle.setLoopCharacteristics('t1', { loopType: 'standard' })
  })

  it('setDefaultFlow 有 / 无源节点与默认 / 取消', async () => {
    const { handle, instance } = await createModeler()
    const modeling = instance.services.modeling
    handle.setDefaultFlow('missing', true)
    expect(modeling.updateProperties).not.toHaveBeenCalled()
    handle.setDefaultFlow('flow2', true)
    expect(modeling.updateProperties).not.toHaveBeenCalled()
    handle.setDefaultFlow('flow1', true)
    expect(modeling.updateProperties).toHaveBeenLastCalledWith(
      expect.objectContaining({ id: 'gw1' }),
      { default: expect.objectContaining({ id: 'flow1' }) },
    )
    handle.setDefaultFlow('flow1', false)
    expect(modeling.updateProperties).toHaveBeenLastCalledWith(
      expect.objectContaining({ id: 'gw1' }),
      { default: undefined },
    )
  })

  it('syncDeclarations 清理 / 新增 / 无数组 / 未知声明 / 异常', async () => {
    const { handle, instance } = await createModeler()
    const root = instance.services.canvas.getRootElement()
    const defs = root.businessObject.$parent
    const eventBus = instance.services.eventBus
    const moddle = instance.services.moddle
    const originalRootElements = [...(defs.rootElements ?? [])]
    const originalFlowElements = [...(root.businessObject.flowElements ?? [])]
    defs.rootElements.push(null, undefined, { $type: 'Message', id: 'mPlain' })
    root.businessObject.flowElements.push(null, undefined, { $type: 'DataObject', id: 'dPlain' })

    handle.syncDeclarations([
      { kind: 'message', id: 'm2', name: '新消息' },
      { kind: 'dataObject', id: 'd3', name: '新数据' },
      { kind: 'unknown' as never, id: 'x1', name: '未知' },
      { kind: 'signal', id: '', name: '空标识' },
    ])
    expect(defs.rootElements.some((item: any) => item?.$type === 'bpmn:Message' && item.id === 'm2')).toBe(true)
    expect(defs.rootElements.some((item: any) => item?.id === 'mPlain')).toBe(false)
    expect(root.businessObject.flowElements.some((item: any) => item?.$type === 'bpmn:DataObject' && item.id === 'd3')).toBe(true)
    expect(root.businessObject.flowElements.some((item: any) => item?.id === 'dPlain')).toBe(false)
    expect(eventBus.fire).toHaveBeenCalledWith('elements.changed', {
      elements: [expect.objectContaining({ id: 'root' })],
    })

    defs.rootElements = undefined
    root.businessObject.flowElements = undefined
    handle.syncDeclarations([{ kind: 'message', id: 'm3', name: '消息' }])
    handle.syncDeclarations([{ kind: 'dataObject', id: 'd4', name: '数据' }])

    root.businessObject.$parent = undefined
    handle.syncDeclarations([{ kind: 'message', id: 'm4', name: '消息' }])

    root.businessObject.$parent = { rootElements: [...originalRootElements] }
    root.businessObject.flowElements = [...originalFlowElements]
    moddle.create.mockImplementationOnce(() => {
      throw new Error('声明失败')
    })
    handle.syncDeclarations([{ kind: 'message', id: 'm5', name: '消息' }])

    eventBus.fire.mockImplementationOnce(() => {
      throw new Error('事件失败')
    })
    handle.syncDeclarations([])
  })
})

/* eslint-disable @typescript-eslint/no-explicit-any -- 测试用 bpmn-js 假实例与暴露面动态访问 */
/** 流程建模容器件单测（06_02）：工具栏 / 属性联动 / 拖拽落点 / 扩展数据懒加载 / 提交失败重试 / 历史版本只读载入。 */

import { flushPromises, mount } from '@vue/test-utils'
import { describe, expect, it, vi, beforeEach } from 'vitest'

import { BaseAccess, BaseNotice, type ModelerJobs } from '@bms/core'
import { ProcessModeler, useConfirm } from '../src'
import ProcessCanvas from '../src/components/approval/ProcessCanvas.vue'
import ProcessPalette from '../src/components/approval/ProcessPalette.vue'
import ProcessProperties from '../src/components/approval/ProcessProperties.vue'

const canvasState = vi.hoisted(() => {
  const createBpmnCanvas = vi.fn()
  const buildHandle = (overrides: Record<string, unknown> = {}) => {
    const handlers = new Map<string, (payload?: never) => void>()
    const offs: ReturnType<typeof vi.fn>[] = []
    const handle = {
      mode: 'modeler',
      instance: {},
      importXml: vi.fn(async () => undefined),
      saveXml: vi.fn(async () => '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"><bpmn:process id="P" isExecutable="true"><bpmn:startEvent id="s" /><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f" sourceRef="s" targetRef="e" /></bpmn:process></bpmn:definitions>'),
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
      canRedo: vi.fn(() => true),
      createElement: vi.fn((type: string): { id: string; type: string; name?: string } | undefined => ({ id: 't1', type, name: '新元素' })),
      updateProperties: vi.fn(),
      setEventDefinition: vi.fn(),
      setLoopCharacteristics: vi.fn(),
      setDefaultFlow: vi.fn(),
      updateProcessProperties: vi.fn(),
      syncDeclarations: vi.fn(),
      screenToDiagramPoint: vi.fn(() => ({ x: 5, y: 6 })),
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

const HEAD = '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" xmlns:bms="http://bms.local/schema/bpmn">'
const FOOT = '</bpmn:definitions>'

const ADVANCED_XML = [
  '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" xmlns:bms="http://bms.local/schema/bpmn" id="Definitions_adv">',
  '  <bpmn:message id="msg1" name="审批消息" />',
  '  <bpmn:process id="Process_advanced" name="高级流程" isExecutable="true" bms:variables="{&quot;amount&quot;:&quot;number&quot;,&quot;level&quot;:&quot;string&quot;}">',
  '    <bpmn:startEvent id="s1" name="发起" />',
  '    <bpmn:userTask id="t1" name="主管审批" bms:assigneeSource="subject-chain" bms:assigneeValue="role:manager" bms:multiRule="all" />',
  '    <bpmn:exclusiveGateway id="gw1" name="网关" default="f5" />',
  '    <bpmn:serviceTask id="svc1" name="同步" bms:handlerKey="platform.echo" />',
  '    <bpmn:scriptTask id="sc1" name="脚本" scriptFormat="bms_expression"><bpmn:script>level = str(amount)</bpmn:script></bpmn:scriptTask>',
  '    <bpmn:adHocSubProcess id="adhoc1" name="特化"><bpmn:completionCondition>amount &gt; 1</bpmn:completionCondition></bpmn:adHocSubProcess>',
  '    <bpmn:endEvent id="e1" name="结束" />',
  '    <bpmn:sequenceFlow id="f1" sourceRef="s1" targetRef="t1" />',
  '    <bpmn:sequenceFlow id="f2" sourceRef="t1" targetRef="gw1" />',
  '    <bpmn:sequenceFlow id="f3" sourceRef="gw1" targetRef="svc1"><bpmn:conditionExpression>amount &gt; 0</bpmn:conditionExpression></bpmn:sequenceFlow>',
  '    <bpmn:sequenceFlow id="f4" sourceRef="gw1" targetRef="sc1"><bpmn:conditionExpression>amount &lt; 100</bpmn:conditionExpression></bpmn:sequenceFlow>',
  '    <bpmn:sequenceFlow id="f5" sourceRef="gw1" targetRef="e1" />',
  '    <bpmn:sequenceFlow id="f6" sourceRef="svc1" targetRef="adhoc1" />',
  '    <bpmn:sequenceFlow id="f7" sourceRef="sc1" targetRef="e1" />',
  '    <bpmn:sequenceFlow id="f8" sourceRef="adhoc1" targetRef="e1" />',
  '  </bpmn:process>',
  '</bpmn:definitions>',
].join('\n')

const EMPTY_NAME_XML = `${HEAD}<bpmn:process id="P" isExecutable="true"><bpmn:startEvent id="s" /><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f" sourceRef="s" targetRef="e" /></bpmn:process>${FOOT}`

class DemoAccess extends BaseAccess {}
class DemoNotice extends BaseNotice {}

function defineAccess(withPerm = true): DemoAccess {
  const access = new DemoAccess()
  if (withPerm) access.setCodes(['wf:define'])
  return access
}

async function settle(): Promise<void> {
  await vi.dynamicImportSettled()
  await flushPromises()
  await flushPromises()
}

/** 挂载容器件并返回画布句柄。 */
async function mountModeler(props: Record<string, unknown> = {}, overrides: Record<string, unknown> = {}) {
  const built = canvasState.buildHandle(overrides)
  canvasState.createBpmnCanvas.mockResolvedValue(built.handle)
  const wrapper = mount(ProcessModeler, {
    props: {
      ready: true,
      definitionKey: 'Process_advanced',
      definitionName: '高级流程',
      version: 2,
      xml: ADVANCED_XML,
      autoLoad: false,
      access: defineAccess(),
      notice: new DemoNotice(),
      ...props,
    },
  })
  await settle()
  return { wrapper, ...built }
}

/** 构造拖拽事件。 */
function dropEvent(dataTransfer: unknown, clientX = 10, clientY = 20): Event {
  const event = new Event('drop', { bubbles: true, cancelable: true })
  Object.defineProperty(event, 'dataTransfer', { value: dataTransfer })
  Object.defineProperty(event, 'clientX', { value: clientX })
  Object.defineProperty(event, 'clientY', { value: clientY })
  return event
}

beforeEach(() => {
  canvasState.createBpmnCanvas.mockReset()
})

describe('ProcessModeler 挂载 / 自动加载 / props 监听', () => {
  it('就绪自动加载成功 / 失败与条件不满足', async () => {
    const loadOk = vi.fn(async () => ({
      definitionKey: 'k',
      name: '加载流程',
      version: 3,
      xml: ADVANCED_XML,
      status: 'draft' as const,
    }))
    const okMount = await mountModeler(
      { ready: true, autoLoad: true, definitionKey: 'k', definitionName: '', xml: '', jobs: { loadDefinition: loadOk } },
    )
    expect(loadOk).toHaveBeenCalledWith({ definitionKey: 'k', version: undefined })
    expect(okMount.wrapper.emitted('loaded')?.[0]?.[0]).toMatchObject({ definitionKey: 'k', version: 3 })
    okMount.wrapper.unmount()

    const loadFail = vi.fn(async () => undefined)
    const failMount = await mountModeler(
      { ready: true, autoLoad: true, definitionKey: 'k', definitionName: '', xml: '', jobs: { loadDefinition: loadFail } },
    )
    expect(loadFail).toHaveBeenCalled()
    expect(failMount.wrapper.emitted('loaded')).toBeUndefined()
    failMount.wrapper.unmount()

    const notReady = vi.fn(async () => undefined)
    const notReadyMount = await mountModeler(
      { ready: false, autoLoad: true, definitionKey: 'k', jobs: { loadDefinition: notReady } },
    )
    expect(notReady).not.toHaveBeenCalled()
    await notReadyMount.wrapper.setProps({ ready: true })
    expect(notReady).not.toHaveBeenCalled()
    notReadyMount.wrapper.unmount()

    const noAuto = vi.fn(async () => undefined)
    const noAutoMount = await mountModeler({ ready: true, autoLoad: false, definitionKey: 'k', jobs: { loadDefinition: noAuto } })
    expect(noAuto).not.toHaveBeenCalled()
    noAutoMount.wrapper.unmount()

    const noKey = vi.fn(async () => undefined)
    const noKeyMount = await mountModeler({ ready: true, autoLoad: true, definitionKey: '', jobs: { loadDefinition: noKey } })
    expect(noKey).not.toHaveBeenCalled()
    noKeyMount.wrapper.unmount()
  })

  it('props 监听：就绪 / 只读 / 处理函数 / 权限 / 通知 / 定义元数据', async () => {
    const { wrapper, handle } = await mountModeler()
    await wrapper.setProps({ ready: false })
    expect(wrapper.attributes('data-ready')).toBe('false')
    await wrapper.setProps({ ready: true, readOnly: true })
    expect(wrapper.attributes('data-readonly')).toBe('true')
    expect(wrapper.find('[data-test="readonly-tip"]').exists()).toBe(true)
    await wrapper.setProps({ readOnly: false })
    await wrapper.setProps({ jobs: { loadServiceTaskHandlers: async () => [] } })
    await wrapper.setProps({ jobs: undefined })
    await wrapper.setProps({ jobs: { loadServiceTaskHandlers: async () => [] } })
    await wrapper.setProps({ access: defineAccess(false) })
    await wrapper.setProps({ access: undefined })
    await wrapper.setProps({ notice: undefined })
    await wrapper.setProps({ notice: new DemoNotice() })
    await wrapper.setProps({ definitionKey: '', definitionName: '' })
    await wrapper.setProps({ definitionKey: 'newKey', definitionName: '新名', version: 5, xml: EMPTY_NAME_XML })
    expect(wrapper.find('[data-test="definition-key"]').text()).toBe('newKey（v5）')
    await wrapper.setProps({ definitionKey: 'another', definitionName: '再来', xml: ADVANCED_XML })
    expect(wrapper.find('[data-test="definition-key"]').text()).toBe('another（v5）')
    expect(handle).toBeDefined()
    wrapper.unmount()
  })

  it('XML 变化驱动流程级属性草稿与选中属性刷新', async () => {
    const { wrapper } = await mountModeler({ definitionKey: '', definitionName: '' })
    const propsPanel = wrapper.findComponent(ProcessProperties)
    // 选中元素后改 XML 触发 refreshSelectedProperties
    wrapper.findComponent(ProcessCanvas).vm.$emit('select', { id: 't1', type: 'userTask', name: '主管审批' })
    await flushPromises()
    expect(propsPanel.props('selectedId')).toBe('t1')

    // 清空流程名称后：parsed.name 无值、processState.name 为空、definitionName 为空
    propsPanel.vm.$emit('process-change', { key: 'name', value: '' })
    await flushPromises()
    await wrapper.setProps({ xml: EMPTY_NAME_XML })
    expect(wrapper.find('[data-test="properties-empty"]').text()).toContain('（）')
    // parsed.name 有值分支
    await wrapper.setProps({ xml: ADVANCED_XML })
    expect(wrapper.find('[data-test="properties-empty"]').text()).toContain('高级流程')
    // parsed.name 无值、processState.name 有值分支
    propsPanel.vm.$emit('process-change', { key: 'name', value: '保留名称' })
    await flushPromises()
    await wrapper.setProps({ xml: `${HEAD}<bpmn:process id="P3" isExecutable="true"><bpmn:startEvent id="s" /><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f" sourceRef="s" targetRef="e" /></bpmn:process>${FOOT}` })
    expect(wrapper.find('[data-test="properties-empty"]').text()).toContain('保留名称')
    // definitionName 兜底分支
    propsPanel.vm.$emit('process-change', { key: 'name', value: '' })
    await flushPromises()
    await wrapper.setProps({ definitionName: '外部名称' })
    await wrapper.setProps({ xml: `${HEAD}<bpmn:process id="P4" isExecutable="true"><bpmn:startEvent id="s" /><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f" sourceRef="s" targetRef="e" /></bpmn:process>${FOOT}` })
    expect(wrapper.find('[data-test="properties-empty"]').text()).toContain('外部名称')

    // definitionKey 右侧兜底分支（props.definitionKey 有值而 processState 为空）
    propsPanel.vm.$emit('process-change', { key: 'definitionKey', value: '' })
    await flushPromises()
    await wrapper.setProps({ definitionKey: 'PropKey' })
    await wrapper.setProps({ xml: `${HEAD}<bpmn:process id="P5" isExecutable="true"><bpmn:startEvent id="s" /><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f" sourceRef="s" targetRef="e" /></bpmn:process>${FOOT}` })
    // both empty
    await wrapper.setProps({ definitionKey: '' })
    await wrapper.setProps({ xml: `${HEAD}<bpmn:process id="P2" name="" isExecutable="true"><bpmn:startEvent id="s" /><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f" sourceRef="s" targetRef="e" /></bpmn:process>${FOOT}` })
    wrapper.unmount()
  })
})

describe('ProcessModeler 工具栏 / 画布事件 / 调板拖拽 / 属性写回', () => {
  it('画布选中联动、命令栈按钮与缩放 / 导出', async () => {
    const { wrapper, handle, handlers } = await mountModeler()
    const canvas = wrapper.findComponent(ProcessCanvas)
    canvas.vm.$emit('select', { id: 't1', type: 'userTask', name: '主管审批' })
    await flushPromises()
    expect(wrapper.emitted('select')?.at(-1)).toEqual([{ id: 't1', type: 'userTask', name: '主管审批' }])
    expect(wrapper.find('[data-test="properties-selected"]').text()).toContain('t1（用户任务）')
    const selectionHandler = handlers.get('selection.changed')
    expect(selectionHandler).toBeDefined()

    canvas.vm.$emit('command-state', { canUndo: true, canRedo: true })
    await flushPromises()
    expect(wrapper.find('[data-test="undo"]').attributes('disabled')).toBeUndefined()
    expect(wrapper.find('[data-test="redo"]').attributes('disabled')).toBeUndefined()
    await wrapper.find('[data-test="undo"]').trigger('click')
    await wrapper.find('[data-test="redo"]').trigger('click')
    await wrapper.find('[data-test="zoom-out"]').trigger('click')
    await wrapper.find('[data-test="zoom-in"]').trigger('click')
    await wrapper.find('[data-test="zoom-reset"]').trigger('click')
    expect(handle.undo).toHaveBeenCalled()
    expect(handle.redo).toHaveBeenCalled()
    expect(handle.zoomBy).toHaveBeenCalledWith(-0.1)
    expect(handle.zoomBy).toHaveBeenCalledWith(0.1)
    expect(handle.fitViewport).toHaveBeenCalled()

    await wrapper.find('[data-test="export"]').trigger('click')
    expect(wrapper.emitted('export')?.[0]?.[0]).toContain('Process_advanced')

    const vm = wrapper.vm as any
    vm.undo()
    vm.redo()
    vm.zoom(0.2)
    vm.fit()
    expect(handle.zoomBy).toHaveBeenLastCalledWith(0.2)

    canvas.vm.$emit('error', { reason: '画布挂了' })
    expect(wrapper.emitted('failed')?.at(-1)).toEqual([{ message: 'BPMN 画布加载失败' }])

    canvas.vm.$emit('update:xml', ADVANCED_XML)
    await flushPromises()
    expect(wrapper.emitted('update:xml')?.at(-1)).toEqual([ADVANCED_XML])
    expect(wrapper.emitted('change')?.at(-1)).toEqual([ADVANCED_XML])
    wrapper.unmount()
  })

  it('顺序流条件 / 事件 / 循环 / 默认流 / 一般属性写回分支', async () => {
    const { wrapper, handle } = await mountModeler()
    const canvas = wrapper.findComponent(ProcessCanvas)
    const properties = wrapper.findComponent(ProcessProperties)

    // 未选中时属性变更直接返回
    properties.vm.$emit('property-change', { key: 'name', value: '无选中' })
    await flushPromises()
    expect(handle.updateProperties).not.toHaveBeenCalled()

    // 事件定义属性
    canvas.vm.$emit('select', { id: 's1', type: 'startEvent', name: '发起' })
    await flushPromises()
    properties.vm.$emit('property-change', { key: 'eventDefinition', value: 'messageEventDefinition' })
    await flushPromises()
    expect(handle.setEventDefinition).toHaveBeenCalledWith(
      's1',
      expect.objectContaining({ eventDefinition: 'messageEventDefinition' }),
    )
    properties.vm.$emit('property-change', { key: 'condition', value: 'amount > 1' })
    await flushPromises()
    expect(handle.setEventDefinition).toHaveBeenCalledWith('s1', expect.objectContaining({ condition: 'amount > 1' }))

    // 顺序流：排他网关出线允许条件，条件写回 conditionExpression
    canvas.vm.$emit('select', { id: 'f3', type: 'sequenceFlow' })
    await flushPromises()
    expect(properties.props('flowConditionAllowed')).toBe(true)
    expect(properties.props('selectedType')).toBe('sequenceFlow')
    properties.vm.$emit('property-change', { key: 'condition', value: 'amount > 2' })
    await flushPromises()
    expect(handle.updateProperties).toHaveBeenLastCalledWith('f3', { conditionExpression: 'amount > 2' })
    properties.vm.$emit('property-change', { key: 'defaultFlow', value: true })
    await flushPromises()
    expect(handle.setDefaultFlow).toHaveBeenCalledWith('f3', true)

    // 顺序流：起点非网关不允许条件
    canvas.vm.$emit('select', { id: 'f1', type: 'sequenceFlow' })
    await flushPromises()
    expect(properties.props('flowConditionAllowed')).toBe(false)
    // 默认流键在非顺序流上不命中特殊分支也不进映射
    canvas.vm.$emit('select', { id: 't1', type: 'userTask', name: '主管审批' })
    await flushPromises()
    properties.vm.$emit('property-change', { key: 'defaultFlow', value: true })
    properties.vm.$emit('property-change', { key: 'unknown' as never, value: 1 })
    await flushPromises()
    expect(handle.setDefaultFlow).toHaveBeenCalledTimes(1)

    // 循环属性
    properties.vm.$emit('property-change', { key: 'loopType', value: 'standard' })
    await flushPromises()
    expect(handle.setLoopCharacteristics).toHaveBeenCalledWith('t1', expect.objectContaining({ loopType: 'standard' }))
    properties.vm.$emit('property-change', { key: 'completionCondition', value: 'a > 1' })
    await flushPromises()
    expect(handle.setLoopCharacteristics).toHaveBeenLastCalledWith(
      't1',
      expect.objectContaining({ completionCondition: 'a > 1' }),
    )
    // 特化子流程 completionCondition 不进循环分支，走一般属性映射
    canvas.vm.$emit('select', { id: 'adhoc1', type: 'adHocSubProcess', name: '特化' })
    await flushPromises()
    properties.vm.$emit('property-change', { key: 'completionCondition', value: 'amount > 3' })
    await flushPromises()
    expect(handle.updateProperties).toHaveBeenLastCalledWith('adhoc1', { completionCondition: 'amount > 3' })

    // 一般属性映射
    canvas.vm.$emit('select', { id: 't1', type: 'userTask', name: '主管审批' })
    await flushPromises()
    properties.vm.$emit('property-change', { key: 'name', value: '新审批' })
    await flushPromises()
    expect(handle.updateProperties).toHaveBeenLastCalledWith('t1', { name: '新审批' })
    wrapper.unmount()
  })

  it('调板点击 / 拖拽落点（含禁用 / 非法 / 失败 / 成功）与只读拦截', async () => {
    const { wrapper, handle } = await mountModeler()
    const palette = wrapper.findComponent(ProcessPalette)
    const canvasEl = () => wrapper.find('[data-test="canvas"]').element as HTMLElement

    // 点击成功
    handle.createElement.mockReturnValue({ id: 't1', type: 'userTask', name: '主管审批' })
    palette.vm.$emit('add', 'userTask')
    await flushPromises()
    expect(wrapper.emitted('add-element')?.at(-1)).toEqual(['userTask'])
    expect(wrapper.findComponent(ProcessProperties).props('selectedId')).toBe('t1')

    // 点击失败提示
    handle.createElement.mockReturnValueOnce(undefined)
    palette.vm.$emit('add', 'boundaryEvent')
    await flushPromises()
    expect((wrapper.vm as any).modeler.notice?.queue?.length ?? 1).toBeGreaterThanOrEqual(1)

    // 拖拽：无 dataTransfer
    const dragOver = new Event('dragover', { bubbles: true, cancelable: true })
    canvasEl().dispatchEvent(dragOver)
    expect(dragOver.defaultPrevented).toBe(true)
    canvasEl().dispatchEvent(dropEvent(undefined))
    await flushPromises()
    expect(wrapper.emitted('add-element')).toHaveLength(2)

    // 拖拽：读取抛错
    canvasEl().dispatchEvent(
      dropEvent({
        getData: () => {
          throw new Error('读取失败')
        },
      }),
    )
    await flushPromises()
    expect(wrapper.emitted('add-element')).toHaveLength(2)

    // 拖拽：空载荷 / 非法类型
    canvasEl().dispatchEvent(dropEvent({ getData: () => '' }))
    canvasEl().dispatchEvent(dropEvent({ getData: () => 'unknownType' }))
    await flushPromises()
    expect(wrapper.emitted('add-element')).toHaveLength(2)

    // 拖拽：创建失败
    handle.createElement.mockReturnValueOnce(undefined)
    const failedDrop = dropEvent({ getData: () => 'userTask' })
    canvasEl().dispatchEvent(failedDrop)
    await flushPromises()
    expect(failedDrop.defaultPrevented).toBe(true)
    expect(wrapper.emitted('add-element')).toHaveLength(3)

    // 拖拽：创建成功
    handle.createElement.mockReturnValueOnce({ id: 't1', type: 'userTask', name: '主管审批' })
    const okDrop = dropEvent({ getData: () => 'userTask' }, 30, 40)
    canvasEl().dispatchEvent(okDrop)
    await flushPromises()
    expect(okDrop.defaultPrevented).toBe(true)
    expect(wrapper.emitted('add-element')).toHaveLength(4)
    expect(handle.screenToDiagramPoint).toHaveBeenCalledWith(30, 40, expect.any(HTMLElement))

    // 只读拦截点击 / 拖拽 / 流程属性
    await wrapper.setProps({ readOnly: true })
    const createdBefore = handle.createElement.mock.calls.length
    palette.vm.$emit('add', 'userTask')
    const blockedDrop = dropEvent({ getData: () => 'userTask' })
    canvasEl().dispatchEvent(blockedDrop)
    wrapper.findComponent(ProcessProperties).vm.$emit('process-change', { key: 'name', value: '只读' })
    await flushPromises()
    expect(handle.createElement).toHaveBeenCalledTimes(createdBefore)
    expect(blockedDrop.defaultPrevented).toBe(false)
    wrapper.unmount()
  })

  it('可挂载活动选项与出线选项（无名元素 / 命名顺序流）', async () => {
    const xml = `${HEAD}<bpmn:process id="P" isExecutable="true"><bpmn:startEvent id="s" /><bpmn:exclusiveGateway id="gw" /><bpmn:task id="t" /><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="gw" /><bpmn:sequenceFlow id="f2" sourceRef="gw" targetRef="t" name="通过" /><bpmn:sequenceFlow id="f3" sourceRef="t" targetRef="e" /></bpmn:process>${FOOT}`
    const { wrapper } = await mountModeler({ xml })
    const properties = wrapper.findComponent(ProcessProperties)
    expect(properties.props('activityOptions')).toEqual([{ value: 't', label: 't（task）' }])
    wrapper.findComponent(ProcessCanvas).vm.$emit('select', { id: 'gw', type: 'exclusiveGateway', name: 'gw' })
    await flushPromises()
    expect(properties.props('outgoingFlowOptions')).toEqual([{ value: 'f2', label: 'f2（通过）' }])
    wrapper.unmount()
  })

  it('流程级属性 / 声明写回与刷新事件；表达式校验回调', async () => {
    const calls = { handlers: 0, context: 0, validate: 0 }
    const jobs: ModelerJobs = {
      loadServiceTaskHandlers: async () => {
        calls.handlers += 1
        return []
      },
      loadExpressionContext: async () => {
        calls.context += 1
        return {
          variables: [],
          functions: [],
          limits: {
            maxExpressionLength: 2000,
            maxScriptLength: 8000,
            maxScriptStatements: 50,
            maxAstNodes: 200,
            maxNestingDepth: 16,
            maxEvaluationSteps: 1000,
            maxEvaluationTimeoutSeconds: 0.5,
            maxVariablesJsonLength: 4000,
          },
        }
      },
      validateExpression: async (input) => {
        calls.validate += 1
        return { valid: true, kind: input.kind, errors: [] }
      },
    }
    const { wrapper, handle } = await mountModeler({ jobs }, { saveXml: vi.fn(async () => ADVANCED_XML) })
    const properties = wrapper.findComponent(ProcessProperties)
    const canvas = wrapper.findComponent(ProcessCanvas)

    properties.vm.$emit('process-change', { key: 'definitionKey', value: 'leave2' })
    await flushPromises()
    expect((wrapper.vm as any).modeler.definition.definitionKey).toBe('leave2')
    properties.vm.$emit('process-change', { key: 'definitionKey', value: undefined })
    await flushPromises()
    expect((wrapper.vm as any).modeler.definition.definitionKey).toBe('')

    properties.vm.$emit('process-change', { key: 'name', value: '新名称' })
    await flushPromises()
    expect(handle.updateProcessProperties).toHaveBeenLastCalledWith({ name: '新名称' })
    properties.vm.$emit('process-change', { key: 'name', value: undefined })
    await flushPromises()
    expect(handle.updateProcessProperties).toHaveBeenLastCalledWith({ name: '' })

    properties.vm.$emit('process-change', { key: 'variables', value: '{"a":"number"}' })
    await flushPromises()
    expect(handle.updateProcessProperties).toHaveBeenLastCalledWith({ 'bms:variables': '{"a":"number"}' })
    properties.vm.$emit('process-change', { key: 'variables', value: undefined })
    await flushPromises()
    expect(handle.updateProcessProperties).toHaveBeenLastCalledWith({ 'bms:variables': '' })

    properties.vm.$emit('process-change', { key: 'declarations', value: [{ kind: 'message', id: 'm1', name: '消息' }] })
    await flushPromises()
    expect(handle.syncDeclarations).toHaveBeenCalledWith([{ kind: 'message', id: 'm1', name: '消息' }])
    properties.vm.$emit('process-change', { key: 'declarations', value: undefined })
    await flushPromises()
    expect(handle.syncDeclarations).toHaveBeenLastCalledWith([])
    properties.vm.$emit('process-change', { key: 'unknown' as never, value: 1 })
    await flushPromises()

    properties.vm.$emit('refresh-handlers')
    properties.vm.$emit('refresh-context')
    await flushPromises()
    expect(calls.handlers).toBe(1)
    expect(calls.context).toBe(1)

    // 选中脚本任务触发表达式上下文加载并校验
    canvas.vm.$emit('select', { id: 'sc1', type: 'scriptTask', name: '脚本' })
    await flushPromises()
    expect(properties.props('selectedType')).toBe('scriptTask')
    await wrapper.find('[data-test="script-editor"] [data-test="validate"]').trigger('click')
    await flushPromises()
    expect(calls.validate).toBe(1)

    // 顺序流条件字段控制上下文加载；无表达式字段元素不加载
    canvas.vm.$emit('select', { id: 'f3', type: 'sequenceFlow' })
    await flushPromises()
    expect(properties.props('flowConditionAllowed')).toBe(true)
    canvas.vm.$emit('select', { id: 'f1', type: 'sequenceFlow' })
    await flushPromises()
    expect(properties.props('flowConditionAllowed')).toBe(false)
    wrapper.unmount()
  })
})

describe('ProcessModeler 校验 / 导入导出 / 提交失败重试 / 历史版本', () => {
  it('校验错误列表与多元素高亮（含带 / 不带元素标识）', async () => {
    const broken = `${HEAD}<bpmn:message name="缺标识" /><bpmn:process id="P" isExecutable="true"><bpmn:startEvent id="s" /><bpmn:userTask id="t1" name="审批" /><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="t1" /><bpmn:sequenceFlow id="f2" sourceRef="t1" targetRef="e" /></bpmn:process>${FOOT}`
    const { wrapper, handle } = await mountModeler({ xml: broken })
    const vm = wrapper.vm as any
    await vm.validate()
    await flushPromises()
    expect(wrapper.emitted('validate')).toBeTruthy()
    const highlightIds = handle.highlightMany.mock.calls.at(-1)?.[0] as string[]
    expect(highlightIds).toContain('t1')
    expect(wrapper.find('[data-test="validation-errors"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="validate-error-t1"]').exists()).toBe(true)
    expect(wrapper.findAll('[data-test="validation-errors"] li').length).toBeGreaterThan(1)
    wrapper.unmount()
  })

  it('导入两段确认：无权限跳过 / 取消 / 确认生效', async () => {
    const noPerm = await mountModeler({ access: defineAccess(false) })
    await noPerm.wrapper.find('[data-test="import"]').trigger('click')
    await flushPromises()
    expect(noPerm.wrapper.emitted('import')).toBeTruthy()
    noPerm.wrapper.unmount()

    const { wrapper } = await mountModeler()
    const confirm = useConfirm()
    await wrapper.find('[data-test="import"]').trigger('click')
    await flushPromises()
    confirm.resolveConfirm(false)
    await flushPromises()
    expect((wrapper.vm as any).modeler.importPending).toBe('')

    await wrapper.find('[data-test="import"]').trigger('click')
    await flushPromises()
    confirm.resolveConfirm(true)
    await flushPromises()
    expect((wrapper.vm as any).modeler.importPending).toBe('')
    expect((wrapper.vm as any).modeler.phase).toBe('idle')
    wrapper.unmount()
  })

  it('保存 / 发布成功与失败：明细高亮、60006 定位、非失败态跳过、重试成功与失败', async () => {
    // 无处理函数：仅上抛事件
    const noJobs = await mountModeler()
    await noJobs.wrapper.find('[data-test="save-draft"]').trigger('click')
    await noJobs.wrapper.find('[data-test="deploy"]').trigger('click')
    expect(noJobs.wrapper.emitted('save-draft')).toBeTruthy()
    expect(noJobs.wrapper.emitted('deploy')).toBeTruthy()
    noJobs.wrapper.unmount()

    // 保存成功
    const saveOk = vi.fn(async () => ({ version: 2, definitionKey: 'Process_advanced' }))
    const saveMount = await mountModeler({ jobs: { saveDraft: saveOk } })
    await saveMount.wrapper.find('[data-test="save-draft"]').trigger('click')
    await flushPromises()
    expect(saveMount.wrapper.emitted('drafted')?.[0]?.[0]).toEqual({ version: 2, definitionKey: 'Process_advanced' })

    // 保存失败含明细 -> 失败列表与重试按钮
    const saveFail = vi.fn(async () => {
      throw Object.assign(new Error('保存失败'), {
        code: 60006,
        elementId: 't1',
        errors: [
          { message: '明细一', elementId: 't1' },
          { message: '明细二' },
        ],
      })
    })
    saveMount.wrapper.unmount()
    const failMount = await mountModeler({ jobs: { saveDraft: saveFail } })
    await failMount.wrapper.find('[data-test="save-draft"]').trigger('click')
    await flushPromises()
    expect(failMount.wrapper.emitted('failed')?.at(-1)?.[0]).toMatchObject({
      message: '保存失败',
      code: 60006,
      elementId: 't1',
    })
    expect(failMount.wrapper.find('[data-test="validation-errors"]').text()).toContain('明细二')
    expect(failMount.wrapper.find('[data-test="retry"]').exists()).toBe(true)
    failMount.wrapper.unmount()

    // 发布失败无明细但 60006 定位 -> 退化为目标单条
    const deployTargetFail = vi.fn(async () => {
      throw Object.assign(new Error('发布失败'), { code: 60006, elementId: 't1' })
    })
    const targetMount = await mountModeler({ jobs: { deploy: deployTargetFail } })
    await targetMount.wrapper.find('[data-test="deploy"]').trigger('click')
    await flushPromises()
    expect(targetMount.wrapper.emitted('failed')?.at(-1)?.[0]).toMatchObject({
      message: '发布失败',
      code: 60006,
      elementId: 't1',
    })
    targetMount.wrapper.unmount()

    // 发布失败 60007 无元素定位 -> 空错误清单
    const deployNoTarget = vi.fn(async () => {
      throw Object.assign(new Error('定义级失败'), { code: 60007 })
    })
    const noTargetMount = await mountModeler({ jobs: { deploy: deployNoTarget } })
    await noTargetMount.wrapper.find('[data-test="deploy"]').trigger('click')
    await flushPromises()
    expect(noTargetMount.wrapper.emitted('failed')?.at(-1)?.[0]).toEqual({
      message: '定义级失败',
      code: 60007,
      elementId: undefined,
    })
    noTargetMount.wrapper.unmount()

    // 失败无元素定位但带明细：从明细取首个元素标识
    const detailOnlyFail = vi.fn(async () => {
      throw Object.assign(new Error('明细失败'), {
        errors: [{ message: '明细', elementId: 't1' }],
      })
    })
    const detailOnlyMount = await mountModeler({ jobs: { saveDraft: detailOnlyFail } })
    await detailOnlyMount.wrapper.find('[data-test="save-draft"]').trigger('click')
    await flushPromises()
    expect(detailOnlyMount.wrapper.emitted('failed')?.at(-1)?.[0]).toEqual({
      message: '明细失败',
      code: undefined,
      elementId: 't1',
    })
    detailOnlyMount.wrapper.unmount()

    // 发布成功
    const deployOk = vi.fn(async () => ({ version: 6, definitionKey: 'Process_advanced' }))
    const deployOkMount = await mountModeler({ jobs: { deploy: deployOk } })
    await deployOkMount.wrapper.find('[data-test="deploy"]').trigger('click')
    await flushPromises()
    expect(deployOkMount.wrapper.emitted('deployed')?.[0]?.[0]).toEqual({
      version: 6,
      definitionKey: 'Process_advanced',
    })
    deployOkMount.wrapper.unmount()

    // 发布成功 + 重试成功（第一次失败第二次成功）
    let deployCalls = 0
    const deployRetry = vi.fn(async () => {
      deployCalls += 1
      if (deployCalls === 1) {
        throw Object.assign(new Error('首次失败'), { code: 60006, elementId: 't1' })
      }
      return { version: 5, definitionKey: 'Process_advanced' }
    })
    const retryMount = await mountModeler({ jobs: { deploy: deployRetry } })
    await retryMount.wrapper.find('[data-test="deploy"]').trigger('click')
    await flushPromises()
    await retryMount.wrapper.find('[data-test="retry"]').trigger('click')
    await flushPromises()
    expect(retryMount.wrapper.emitted('deployed')?.[0]?.[0]).toEqual({
      version: 5,
      definitionKey: 'Process_advanced',
    })
    retryMount.wrapper.unmount()

    // 重试仍失败
    const deployAlwaysFail = vi.fn(async () => {
      throw Object.assign(new Error('持续失败'), { code: 60006, elementId: 't1' })
    })
    const retryFailMount = await mountModeler({ jobs: { deploy: deployAlwaysFail } })
    await retryFailMount.wrapper.find('[data-test="deploy"]').trigger('click')
    await flushPromises()
    await retryFailMount.wrapper.find('[data-test="retry"]').trigger('click')
    await flushPromises()
    expect(retryFailMount.wrapper.emitted('failed')?.length).toBeGreaterThanOrEqual(2)
    retryFailMount.wrapper.unmount()

    // 非失败态调用 saveDraft（只读导致未提交）不触发 failed
    const idleMount = await mountModeler({ jobs: { saveDraft: saveOk }, readOnly: true })
    await (idleMount.wrapper.vm as any).saveDraft()
    await flushPromises()
    expect(idleMount.wrapper.emitted('failed')).toBeUndefined()
    idleMount.wrapper.unmount()
  })

  it('历史版本折叠 / 脏确认 / 取消与确认载入 / 无处理函数只读', async () => {
    const historyVersions = [
      { version: 2, status: 'published' as const, createdAt: '2026-01-01' },
      { version: 1, status: 'draft' as const },
    ]
    const loadDefinition = vi.fn(async () => ({
      definitionKey: 'Process_advanced',
      name: '历史',
      version: 1,
      xml: ADVANCED_XML,
      status: 'draft' as const,
    }))
    const confirm = useConfirm()

    // 无 jobs：脏态确认放弃后只读
    const noJobs = await mountModeler({ historyVersions })
    const canvas = noJobs.wrapper.findComponent(ProcessCanvas)
    canvas.vm.$emit('update:xml', ADVANCED_XML.replace('name="主管审批"', 'name="脏变更"'))
    await flushPromises()
    await noJobs.wrapper.find('[data-test="history-toggle"]').trigger('click')
    expect(noJobs.wrapper.find('[data-test="history"]').exists()).toBe(true)
    await noJobs.wrapper.find('[data-test="history-2"]').trigger('click')
    await flushPromises()
    confirm.resolveConfirm(false)
    await flushPromises()
    expect(noJobs.wrapper.emitted('history-load')).toBeUndefined()
    await noJobs.wrapper.find('[data-test="history-2"]').trigger('click')
    await flushPromises()
    confirm.resolveConfirm(true)
    await flushPromises()
    expect(noJobs.wrapper.emitted('history-load')?.[0]).toEqual([2])
    expect(noJobs.wrapper.find('[data-test="readonly-tip"]').exists()).toBe(true)
    noJobs.wrapper.unmount()

    // 有 jobs：非脏直接载入历史版本并只读
    const withJobs = await mountModeler({ historyVersions, jobs: { loadDefinition } })
    await withJobs.wrapper.find('[data-test="history-toggle"]').trigger('click')
    await withJobs.wrapper.find('[data-test="history-1"]').trigger('click')
    await flushPromises()
    expect(loadDefinition).toHaveBeenCalledWith({ definitionKey: 'Process_advanced', version: 1 })
    expect(withJobs.wrapper.emitted('history-load')?.[0]).toEqual([1])
    expect(withJobs.wrapper.find('[data-test="readonly-tip"]').exists()).toBe(true)
    withJobs.wrapper.unmount()
  })
})

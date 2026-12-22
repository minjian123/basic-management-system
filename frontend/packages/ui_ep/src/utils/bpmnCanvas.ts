/**
 * bpmn-js 单一落点（第三方库封装）：动态加载 `Modeler` / `Viewer`、创建与销毁、
 * 事件订阅与解绑、命令栈包装、缩放与节点定位、全量元素创建 / 边界挂载 / 容器作用域 /
 * 多元素高亮 / 属性写回辅助。
 *
 * 只引 `bpmn-js/lib/Viewer` 与 `bpmn-js/lib/Modeler`（**不引** properties-panel）；
 * 样式与 BPMN 字体资源随包（`bpmn-js/dist/assets/*`），由件层在独立容器内引入以防全局污染。
 */

import type { ModelerDeclaration } from '@bms/core'
import type BpmnModeler from 'bpmn-js/lib/Modeler'
import type BpmnViewer from 'bpmn-js/lib/Viewer'

/** 画布模式。 */
export type BpmnCanvasMode = 'viewer' | 'modeler'

/** 画布选中元素。 */
export interface BpmnCanvasSelection {
  /** 元素标识。 */
  id: string
  /** 元素类型。 */
  type: string
  /** 元素名称。 */
  name?: string
}

/** 元素创建选项。 */
export interface BpmnCanvasCreateOptions {
  /** 落点坐标（diagram 坐标系）；缺省放当前根容器默认位置。 */
  position?: { x: number; y: number }
  /** 宿主元素标识（边界事件挂载活动 / 容器内创建父容器）。 */
  hostId?: string
}

/** 画布实例包装。 */
export interface BpmnCanvasHandle {
  /** 模式。 */
  mode: BpmnCanvasMode
  /** 底层实例。 */
  instance: BpmnModeler | BpmnViewer
  /** 导入 XML。 */
  importXml: (xml: string) => Promise<void>
  /** 导出 XML（只读态抛错，件层不会调用）。 */
  saveXml: () => Promise<string>
  /** 设置事件监听（返回解绑函数）。 */
  on: (event: string, handler: (payload: never) => void) => () => void
  /** 选中元素（`null` 表示取消选中）。 */
  select: (elementId?: string) => void
  /** 高亮元素（空则清除全部高亮）。 */
  highlight: (elementId?: string) => void
  /** 批量高亮元素（错误定位；空数组清除全部高亮）。 */
  highlightMany: (elementIds: readonly string[]) => void
  /** 滚动定位元素。 */
  scrollTo: (elementId?: string) => void
  /** 缩放（步进）。 */
  zoomBy: (step: number) => void
  /** 缩放到绝对值。 */
  zoomTo: (value: number) => void
  /** 适配视口。 */
  fitViewport: () => void
  /** 撤销 / 重做。 */
  undo: () => void
  redo: () => void
  /** 命令栈可撤销 / 可重做状态。 */
  canUndo: () => boolean
  canRedo: () => boolean
  /** 创建元素（建模模式；全量支持类型）。 */
  createElement: (type: string, options?: BpmnCanvasCreateOptions) => BpmnCanvasSelection | undefined
  /** 更新元素属性（建模模式；含 `bms:*` 扩展属性）。 */
  updateProperties: (elementId: string, properties: Record<string, unknown>) => void
  /** 设置事件定义配置（建模模式；按选型创建 / 清空事件定义子元素）。 */
  setEventDefinition: (elementId: string, config: Record<string, unknown>) => void
  /** 设置循环 / 多实例配置（建模模式；创建 / 清空 loopCharacteristics）。 */
  setLoopCharacteristics: (elementId: string, properties: Record<string, unknown>) => void
  /** 设置顺序流是否为网关默认流（建模模式）。 */
  setDefaultFlow: (flowId: string, isDefault: boolean) => void
  /** 更新流程级属性（建模模式；如 `bms:variables`）。 */
  updateProcessProperties: (properties: Record<string, unknown>) => void
  /** 同步顶层声明（建模模式；创建 / 删除 moddle 声明元素）。 */
  syncDeclarations: (declarations: readonly ModelerDeclaration[]) => void
  /** 客户端坐标换算为 diagram 坐标（拖拽落点用）。 */
  screenToDiagramPoint: (clientX: number, clientY: number, container: HTMLElement) => { x: number; y: number }
  /** 销毁（释放实例与资源）。 */
  destroy: () => void
}

/** BPMN 元素标签映射（全量支持清单）。 */
const ELEMENT_TAGS: Readonly<Record<string, string>> = {
  startEvent: 'bpmn:StartEvent',
  endEvent: 'bpmn:EndEvent',
  intermediateCatchEvent: 'bpmn:IntermediateCatchEvent',
  intermediateThrowEvent: 'bpmn:IntermediateThrowEvent',
  boundaryEvent: 'bpmn:BoundaryEvent',
  eventBasedGateway: 'bpmn:EventBasedGateway',
  exclusiveGateway: 'bpmn:ExclusiveGateway',
  parallelGateway: 'bpmn:ParallelGateway',
  inclusiveGateway: 'bpmn:InclusiveGateway',
  userTask: 'bpmn:UserTask',
  task: 'bpmn:Task',
  manualTask: 'bpmn:ManualTask',
  sendTask: 'bpmn:SendTask',
  receiveTask: 'bpmn:ReceiveTask',
  scriptTask: 'bpmn:ScriptTask',
  serviceTask: 'bpmn:ServiceTask',
  subProcess: 'bpmn:SubProcess',
  transaction: 'bpmn:Transaction',
  adHocSubProcess: 'bpmn:AdHocSubProcess',
  callActivity: 'bpmn:CallActivity',
  dataObjectReference: 'bpmn:DataObjectReference',
  participant: 'bpmn:Participant',
  lane: 'bpmn:Lane',
}

/** 容器类元素类型。 */
const CONTAINER_TYPES: readonly string[] = ['subProcess', 'transaction', 'adHocSubProcess']

/** 活动节点类型。 */
const ACTIVITY_TYPES: readonly string[] = [
  'userTask',
  'task',
  'manualTask',
  'sendTask',
  'receiveTask',
  'scriptTask',
  'serviceTask',
  'subProcess',
  'transaction',
  'adHocSubProcess',
  'callActivity',
]

/** 声明类型 → bpmn-moddle 类型名。 */
const DECLARATION_MODDLE_TYPES: Readonly<Record<string, string>> = {
  message: 'bpmn:Message',
  signal: 'bpmn:Signal',
  error: 'bpmn:Error',
  escalation: 'bpmn:Escalation',
  correlationProperty: 'bpmn:CorrelationProperty',
  dataObject: 'bpmn:DataObject',
}

/** 取类型本地名（去掉命名空间前缀）。 */
function localName(value: unknown): string {
  const text = String(value ?? '')
  const index = text.indexOf(':')
  return index >= 0 ? text.slice(index + 1) : text
}

/**
 * 将 bpmn-js 元素类型（如 `bpmn:UserTask`）归一为小驼峰元素类型（如 `userTask`）。
 *
 * @param type 原始类型。
 * @returns 归一类型。
 */
export function bpmnElementType(type: string): string {
  const local = localName(type ?? '')
  return local === '' ? '' : local.charAt(0).toLowerCase() + local.slice(1)
}

/** 读取元素注册表的最小面。 */
interface RegistryElement {
  id: string
  type: string
  parent?: unknown
  source?: RegistryElement
  businessObject?: {
    name?: string
    $type?: string
    $parent?: {
      rootElements?: unknown[]
      flowElements?: unknown[]
    }
    flowElements?: unknown[]
    set?: (key: string, value: unknown) => void
  }
}

/**
 * 创建 BPMN 画布（动态加载 bpmn-js 对应模式）。
 *
 * @param container 容器元素。
 * @param mode 模式（只读 / 可编辑）。
 * @returns 画布包装句柄。
 */
export async function createBpmnCanvas(container: HTMLElement, mode: BpmnCanvasMode): Promise<BpmnCanvasHandle> {
  const instance =
    mode === 'viewer'
      ? new (await import('bpmn-js/lib/Viewer')).default({ container })
      : new (await import('bpmn-js/lib/Modeler')).default({ container })

  /** 元素注册表读取。 */
  const registry = (): {
    get: (id: string) => RegistryElement | undefined
    getAll: () => RegistryElement[]
  } => instance.get('elementRegistry') as never

  /** 画布读取。 */
  const canvas = (): {
    zoom: (value?: number | string, center?: unknown) => number
    scrollToElement: (element: unknown, options?: Record<string, unknown>) => void
    getRootElement: () => RegistryElement
    addMarker: (id: string, marker: string) => void
    removeMarker: (id: string, marker: string) => void
  } => instance.get('canvas') as never

  /** 命令栈读取。 */
  const commandStack = (): { undo: () => void; redo: () => void; canUndo: () => boolean; canRedo: () => boolean } =>
    instance.get('commandStack') as never

  /** 选中服务读取（建模模式）。 */
  const selection = (): { select: (element: unknown) => void } => instance.get('selection') as never

  /** 建模服务读取（建模模式）。 */
  const modeling = (): {
    createShape: (shape: unknown, position: unknown, target: unknown, parent?: unknown) => unknown
    updateProperties: (element: unknown, properties: Record<string, unknown>) => void
  } => instance.get('modeling') as never

  /** 元素工厂读取（建模模式）。 */
  const elementFactory = (): { create: (shape: unknown, attrs?: Record<string, unknown>) => unknown } =>
    instance.get('elementFactory') as never

  /** 画布根元素。 */
  const root = (): RegistryElement => canvas().getRootElement()

  /** 命名空间声明移除 / 新增辅助。 */
  const definitionsParent = (): {
    rootElements?: unknown[]
  } | undefined => root().businessObject?.$parent

  /** 读取 moddle 与事件总线（动态面）。 */
  const moddleApi = (): {
    create: (type: string, attrs: Record<string, unknown>) => unknown
  } => instance.get('moddle') as never

  /** 事件总线。 */
  const eventBus = (): { fire: (event: string, payload?: unknown) => void } => instance.get('eventBus') as never

  /** 应用属性（`bms:*` 与标准属性统一经 updateProperties，bpmn-moddle `set` 支持扩展命名空间）。 */
  const applyProperties = (element: RegistryElement, properties: Record<string, unknown>): void => {
    const clean: Record<string, unknown> = {}
    const moddle = moddleApi()
    for (const [key, value] of Object.entries(properties)) {
      if (key === 'conditionExpression') {
        if (typeof value === 'string') {
          clean.conditionExpression = value.trim() === '' ? undefined : moddle.create('bpmn:FormalExpression', { body: value })
        } else {
          clean.conditionExpression = value
        }
        continue
      }
      if (key === 'completionCondition' && typeof value === 'string') {
        clean.completionCondition = value.trim() === '' ? undefined : moddle.create('bpmn:Expression', { body: value })
        continue
      }
      if (key === 'defaultFlowId' && typeof value === 'string') {
        const flow = value === '' ? undefined : registry().get(value)
        clean.default = flow?.businessObject
        continue
      }
      if (key === 'attachedToRef' && typeof value === 'string') {
        const host = value === '' ? undefined : registry().get(value)
        clean.attachedToRef = host?.businessObject
        continue
      }
      if (key === 'dataObjectRef' && typeof value === 'string') {
        const defs = definitionsParent()
        const candidates = [...(defs?.rootElements ?? []), ...(root().businessObject?.flowElements ?? [])]
        const target = candidates.find((item) => {
          const record = item as { $type?: string; id?: string }
          return localName(record.$type) === 'DataObject' && record.id === value
        })
        clean.dataObjectRef = target
        continue
      }
      if (key === 'processRef' && typeof value === 'string') {
        const defs = definitionsParent()
        const processes = (defs?.rootElements ?? []).filter((item) => {
          const record = item as { $type?: string; id?: string }
          return localName(record.$type) === 'Process' && record.id === value
        })
        clean.processRef = processes[0]
        continue
      }
      if (value === undefined || (key.includes(':') && value === '')) {
        clean[key] = undefined
      } else if (key.includes(':') && (typeof value === 'number' || typeof value === 'boolean')) {
        clean[key] = String(value)
      } else {
        clean[key] = value
      }
    }
    if (Object.keys(clean).length > 0) {
      modeling().updateProperties(element, clean)
    }
  }

  /** 查找顶层声明 moddle 元素。 */
  const findDeclarationElement = (kind: string, id: string): unknown => {
    if (id === '') return undefined
    const typeName: Record<string, string> = {
      message: 'Message',
      signal: 'Signal',
      error: 'Error',
      escalation: 'Escalation',
      correlationProperty: 'CorrelationProperty',
      dataObject: 'DataObject',
    }
    const defs = definitionsParent()
    const candidates = [...(defs?.rootElements ?? []), ...(root().businessObject?.flowElements ?? [])]
    return candidates.find((item) => {
      const record = item as { $type?: string; id?: string }
      return localName(record.$type) === typeName[kind] && record.id === id
    })
  }

  const handle: BpmnCanvasHandle = {
    mode,
    instance,
    importXml: async (xml: string) => {
      await instance.importXML(xml)
    },
    saveXml: async () => {
      const result = (await instance.saveXML({ format: true })) as { xml?: string }
      return result.xml ?? ''
    },
    on: (event: string, handler: (payload: never) => void) => {
      instance.on(event, handler as never)
      return () => instance.off(event, handler as never)
    },
    select: (elementId?: string) => {
      if (mode !== 'modeler') {
        return
      }
      const element = elementId === undefined ? undefined : registry().get(elementId)
      if (element === undefined) {
        selection().select(null)
        return
      }
      selection().select(element)
    },
    highlight: (elementId?: string) => {
      handle.highlightMany(elementId === undefined || elementId === '' ? [] : [elementId])
    },
    highlightMany: (elementIds: readonly string[]) => {
      const canvasApi = instance.get('canvas') as {
        addMarker?: (id: string, marker: string) => void
        removeMarker?: (id: string, marker: string) => void
      }
      for (const element of registry().getAll()) {
        canvasApi.removeMarker?.(element.id, 'bms-active')
      }
      const unique = new Set(elementIds.filter((id) => id !== ''))
      for (const id of unique) {
        if (registry().get(id) !== undefined) {
          canvasApi.addMarker?.(id, 'bms-active')
        }
      }
    },
    scrollTo: (elementId?: string) => {
      if (elementId === undefined || elementId === '') {
        return
      }
      const element = registry().get(elementId)
      if (element !== undefined) {
        canvas().scrollToElement(element, { inline: 'center', block: 'center' })
      }
    },
    zoomBy: (step: number) => {
      canvas().zoom(Math.max(0.2, Math.min(4, canvas().zoom() + step)))
    },
    zoomTo: (value: number) => {
      canvas().zoom(Math.max(0.2, Math.min(4, value)))
    },
    fitViewport: () => {
      canvas().zoom('fit-viewport')
    },
    undo: () => commandStack().undo(),
    redo: () => commandStack().redo(),
    canUndo: () => commandStack().canUndo(),
    canRedo: () => commandStack().canRedo(),
    createElement: (type: string, options: BpmnCanvasCreateOptions = {}) => {
      if (mode !== 'modeler') {
        return undefined
      }
      const tag = ELEMENT_TAGS[type]
      if (tag === undefined) {
        return undefined
      }
      try {
        const host = options.hostId === undefined ? undefined : registry().get(options.hostId)
        const hostType = host === undefined ? '' : bpmnElementType(host.type)
        const position = options.position ?? { x: 520, y: 280 }
        let shape: unknown
        let target: unknown = root()
        if (type === 'boundaryEvent') {
          if (host === undefined || !ACTIVITY_TYPES.includes(hostType)) {
            return undefined
          }
          shape = elementFactory().create({ type: tag, attachedToRef: host })
          target = host.parent ?? root()
        } else if (CONTAINER_TYPES.includes(type)) {
          shape = elementFactory().create({ type: tag })
          if (host !== undefined && CONTAINER_TYPES.includes(hostType)) {
            target = host
          }
        } else {
          shape = elementFactory().create({ type: tag })
          if (host !== undefined && CONTAINER_TYPES.includes(hostType)) {
            target = host
          }
        }
        const created = modeling().createShape(shape, position, target) as RegistryElement | undefined
        if (created === undefined) {
          return undefined
        }
        if (type === 'boundaryEvent' && host !== undefined) {
          try {
            modeling().updateProperties(created, { attachedToRef: host.businessObject })
          } catch {
            // 边界挂载失败由后续选择 / 校验暴露
          }
        }
        handle.select(created.id)
        const element = registry().get(created.id) ?? created
        return {
          id: element.id,
          type: bpmnElementType(element.type),
          name: element.businessObject?.name,
        }
      } catch {
        return undefined
      }
    },
    updateProperties: (elementId: string, properties: Record<string, unknown>) => {
      if (mode !== 'modeler') {
        return
      }
      const element = registry().get(elementId)
      if (element !== undefined) {
        applyProperties(element, properties)
      }
    },
    setEventDefinition: (elementId: string, config: Record<string, unknown>) => {
      if (mode !== 'modeler') {
        return
      }
      const element = registry().get(elementId)
      if (element === undefined) {
        return
      }
      try {
        const moddle = moddleApi()
        const defName = typeof config.eventDefinition === 'string' ? config.eventDefinition : 'none'
        const kindByDef: Record<string, string> = {
          messageEventDefinition: 'bpmn:MessageEventDefinition',
          signalEventDefinition: 'bpmn:SignalEventDefinition',
          timerEventDefinition: 'bpmn:TimerEventDefinition',
          conditionalEventDefinition: 'bpmn:ConditionalEventDefinition',
          errorEventDefinition: 'bpmn:ErrorEventDefinition',
          escalationEventDefinition: 'bpmn:EscalationEventDefinition',
          cancelEventDefinition: 'bpmn:CancelEventDefinition',
          terminateEventDefinition: 'bpmn:TerminateEventDefinition',
        }
        if (defName === 'none' || kindByDef[defName] === undefined) {
          modeling().updateProperties(element, { eventDefinitions: [] })
          return
        }
        const definition = moddle.create(kindByDef[defName] as string, {}) as Record<string, unknown> & {
          set?: (key: string, value: unknown) => void
        }
        if (defName === 'timerEventDefinition') {
          const timerType = typeof config.timerType === 'string' && config.timerType !== '' ? config.timerType : 'timeDuration'
          const timerValue = typeof config.timerValue === 'string' ? config.timerValue : ''
          const timerExpression = moddle.create('bpmn:Expression', { body: timerValue })
          if (typeof definition.set === 'function') {
            definition.set(timerType, timerExpression)
          } else {
            definition[timerType] = timerExpression
          }
        }
        if (defName === 'conditionalEventDefinition') {
          const condition = typeof config.condition === 'string' ? config.condition : ''
          const expression = moddle.create('bpmn:FormalExpression', { body: condition })
          if (typeof definition.set === 'function') definition.set('condition', expression)
          else definition.condition = expression
        }
        const refByDef: Record<string, { attr: string; kind: string }> = {
          messageEventDefinition: { attr: 'messageRef', kind: 'message' },
          signalEventDefinition: { attr: 'signalRef', kind: 'signal' },
          errorEventDefinition: { attr: 'errorRef', kind: 'error' },
          escalationEventDefinition: { attr: 'escalationRef', kind: 'escalation' },
        }
        const refConfig = refByDef[defName]
        if (refConfig !== undefined) {
          const rawRef = typeof config[refConfig.attr] === 'string' ? String(config[refConfig.attr]) : ''
          const ref = findDeclarationElement(refConfig.kind, rawRef)
          if (ref !== undefined && typeof definition.set === 'function') {
            definition.set(refConfig.attr, ref)
          }
        }
        modeling().updateProperties(element, { eventDefinitions: [definition] })
      } catch {
        // 事件定义写入失败保留旧模型，校验会暴露差异
      }
    },
    setLoopCharacteristics: (elementId: string, properties: Record<string, unknown>) => {
      if (mode !== 'modeler') {
        return
      }
      const element = registry().get(elementId)
      if (element === undefined) {
        return
      }
      try {
        const moddle = moddleApi()
        const loopType = typeof properties.loopType === 'string' ? properties.loopType : 'none'
        if (loopType === 'none' || loopType === '') {
          modeling().updateProperties(element, { loopCharacteristics: undefined })
          return
        }
        if (loopType === 'standard') {
          const attrs: Record<string, unknown> = {}
          const max = Number(properties.loopMaximum)
          if (Number.isFinite(max) && max > 0) {
            attrs.loopMaximum = Math.trunc(max)
          }
          if (properties.testBefore === true) {
            attrs.testBefore = true
          }
          if (typeof properties.loopCondition === 'string' && properties.loopCondition.trim() !== '') {
            attrs.loopCondition = moddle.create('bpmn:Expression', { body: properties.loopCondition })
          }
          const loop = moddle.create('bpmn:StandardLoopCharacteristics', attrs)
          modeling().updateProperties(element, { loopCharacteristics: loop })
          return
        }
        const attrs: Record<string, unknown> = {
          isSequential: loopType === 'sequential',
        }
        if (typeof properties.loopCardinality === 'string' && properties.loopCardinality.trim() !== '') {
          attrs.loopCardinality = moddle.create('bpmn:Expression', { body: properties.loopCardinality })
        }
        if (typeof properties.loopDataInputRef === 'string' && properties.loopDataInputRef.trim() !== '') {
          attrs.loopDataInputRef = moddle.create('bpmn:Expression', { body: properties.loopDataInputRef })
        }
        if (typeof properties.completionCondition === 'string' && properties.completionCondition.trim() !== '') {
          attrs.completionCondition = moddle.create('bpmn:Expression', { body: properties.completionCondition })
        }
        const loop = moddle.create('bpmn:MultiInstanceLoopCharacteristics', attrs)
        modeling().updateProperties(element, { loopCharacteristics: loop })
      } catch {
        // 循环配置写入失败保留旧模型
      }
    },
    setDefaultFlow: (flowId: string, isDefault: boolean) => {
      if (mode !== 'modeler') {
        return
      }
      const flow = registry().get(flowId)
      const source = flow?.source
      if (source !== undefined) {
        modeling().updateProperties(source, { default: isDefault ? flow?.businessObject : undefined })
      }
    },
    updateProcessProperties: (properties: Record<string, unknown>) => {
      if (mode !== 'modeler') {
        return
      }
      applyProperties(root(), properties)
    },
    syncDeclarations: (declarations: readonly ModelerDeclaration[]) => {
      if (mode !== 'modeler') {
        return
      }
      try {
        const defs = definitionsParent()
        const processBo = root().businessObject
        const rootElements = defs?.rootElements
        const flowElements = processBo?.flowElements
        if (Array.isArray(rootElements)) {
          for (let index = rootElements.length - 1; index >= 0; index -= 1) {
            const item = rootElements[index] as { $type?: string } | undefined
            const local = localName(item?.$type)
            if (['Message', 'Signal', 'Error', 'Escalation', 'CorrelationProperty'].includes(local)) {
              rootElements.splice(index, 1)
            }
          }
        }
        if (Array.isArray(flowElements)) {
          for (let index = flowElements.length - 1; index >= 0; index -= 1) {
            const item = flowElements[index] as { $type?: string } | undefined
            const local = localName(item?.$type)
            if (local === 'DataObject') {
              flowElements.splice(index, 1)
            }
          }
        }
        for (const declaration of declarations) {
          const moddleType = DECLARATION_MODDLE_TYPES[declaration.kind]
          if (moddleType === undefined || declaration.id === '') {
            continue
          }
          const created = moddleApi().create(moddleType, { id: declaration.id, name: declaration.name })
          if (declaration.kind === 'dataObject') {
            if (Array.isArray(flowElements)) {
              flowElements.push(created)
            }
          } else if (Array.isArray(rootElements)) {
            rootElements.push(created)
          }
        }
        eventBus().fire('elements.changed', { elements: [root()] })
      } catch {
        // 声明同步失败由件层捕获 / 校验提示
      }
    },
    screenToDiagramPoint: (clientX: number, clientY: number, targetContainer: HTMLElement) => {
      const rect = targetContainer.getBoundingClientRect()
      const viewbox = (instance.get('canvas') as { viewbox?: () => { x: number; y: number; scale: number } }).viewbox?.()
      const x = viewbox?.x ?? 0
      const y = viewbox?.y ?? 0
      const scale = viewbox?.scale ?? 1
      return {
        x: x + (clientX - rect.left) / scale,
        y: y + (clientY - rect.top) / scale,
      }
    },
    destroy: () => {
      instance.destroy()
    },
  }
  return handle
}

<script setup lang="ts">
// 建模画布件（08_8_2 / 06_02）：bpmn-js Modeler 可编辑画布 + 事件订阅（选中 / 变更）+ 命令栈（撤销重做）
// + 缩放平移 + 导入导出 + 全量元素创建（点击 / 拖拽落点 / 边界挂载 / 容器作用域）+ 多元素错误高亮。
// 由 ProcessModeler 异步懒加载；与审批只读图共用同一 bpmn-js 依赖与 bpmn 分包。
import {
  equivalentBpmnStructure,
  type ModelerDeclaration,
  type ModelerElementType,
} from '@bms/core'
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'

import { useBaseDataState } from '../../composables/useBaseDataState'
import { bpmnElementType, createBpmnCanvas, type BpmnCanvasHandle } from '../../utils/bpmnCanvas'

interface Props {
  /** BPMN XML（受控）。 */
  xml?: string
  /** 只读（历史版本 / 无 `wf:define`）。 */
  readOnly?: boolean
  /** 选中元素标识。 */
  selectedId?: string
}

const props = withDefaults(defineProps<Props>(), {
  xml: '',
  readOnly: false,
  selectedId: '',
})

const emit = defineEmits<{
  'update:xml': [xml: string]
  change: [xml: string]
  select: [element: { id: string; type: string; name?: string } | null]
  ready: []
  error: [payload: { reason: string }]
  'command-state': [payload: { canUndo: boolean; canRedo: boolean }]
}>()

// 挂链：件经基类投影组合式接入挂继承链（值引入投影）。
const { state, setState } = useBaseDataState()

/** 容器引用。 */
const container = ref<HTMLElement | undefined>()
/** 画布句柄。 */
const canvas = ref<BpmnCanvasHandle | undefined>()
/** 事件解绑函数。 */
const unsubscribers = ref<(() => void)[]>([])

/** 通知命令栈状态。 */
function notifyCommandState(handle: BpmnCanvasHandle): void {
  emit('command-state', {
    canUndo: handle.canUndo(),
    canRedo: handle.canRedo(),
  })
}

/** 初始化画布。 */
async function setup(): Promise<void> {
  if (props.xml === '') {
    setState('empty')
    return
  }
  setState('loading')
  try {
    const handle = await createBpmnCanvas(container.value as HTMLElement, 'modeler')
    await handle.importXml(props.xml)
    canvas.value = handle
    unsubscribers.value.push(
      handle.on('selection.changed', (payload: never) => {
        const event = payload as unknown as {
          newSelection?: { id: string; type: string; businessObject?: { name?: string } }[]
        }
        const first = event.newSelection?.[0]
        emit(
          'select',
          first === undefined
            ? null
            : { id: first.id, type: bpmnElementType(first.type), name: first.businessObject?.name },
        )
      }),
    )
    unsubscribers.value.push(
      handle.on('commandStack.changed', () => {
        void syncXml()
        notifyCommandState(handle)
      }),
    )
    setState('ready')
    notifyCommandState(handle)
    emit('ready')
  } catch (error) {
    setState('error')
    emit('error', { reason: error instanceof Error ? error.message : 'BPMN 加载失败' })
  }
}

/** 从画布取 XML 并上抛（双向回写）。 */
async function syncXml(): Promise<void> {
  if (canvas.value === undefined) {
    return
  }
  const xml = await canvas.value.saveXml()
  emit('update:xml', xml)
  emit('change', xml)
}

/**
 * 创建元素（建模态）。
 *
 * @param type 元素类型。
 * @param position 落点坐标（diagram 坐标系，可选）。
 * @returns 新元素；只读 / 未就绪 / 创建失败返回 `undefined`。
 */
function createElement(
  type: ModelerElementType,
  position?: { x: number; y: number },
): { id: string; type: string; name?: string } | undefined {
  if (props.readOnly || canvas.value === undefined) {
    return undefined
  }
  const options: { position?: { x: number; y: number }; hostId?: string } = {}
  if (position !== undefined) {
    options.position = position
  }
  if (props.selectedId !== '') {
    options.hostId = props.selectedId
  }
  return canvas.value.createElement(type, options)
}

/**
 * 在客户端坐标处创建元素（调板拖拽落点）。
 *
 * @param type 元素类型。
 * @param clientX 视口 X 坐标。
 * @param clientY 视口 Y 坐标。
 * @returns 新元素；失败返回 `undefined`。
 */
function createElementAtClientPoint(
  type: ModelerElementType,
  clientX: number,
  clientY: number,
): { id: string; type: string; name?: string } | undefined {
  if (props.readOnly || canvas.value === undefined) {
    return undefined
  }
  const position = canvas.value.screenToDiagramPoint(clientX, clientY, container.value as HTMLElement)
  return createElement(type, position)
}

/**
 * 应用属性写回（建模态）。
 *
 * @param elementId 元素标识。
 * @param properties 属性集合。
 */
function updateProperties(elementId: string, properties: Record<string, unknown>): void {
  if (props.readOnly) {
    return
  }
  canvas.value?.updateProperties(elementId, properties)
}

/**
 * 设置事件定义配置（建模态）。
 *
 * @param elementId 元素标识。
 * @param config 事件配置。
 */
function setEventDefinition(elementId: string, config: Record<string, unknown>): void {
  if (props.readOnly) {
    return
  }
  canvas.value?.setEventDefinition(elementId, config)
}

/**
 * 设置循环 / 多实例配置（建模态）。
 *
 * @param elementId 元素标识。
 * @param properties 属性集合。
 */
function setLoopCharacteristics(elementId: string, properties: Record<string, unknown>): void {
  if (props.readOnly) {
    return
  }
  canvas.value?.setLoopCharacteristics(elementId, properties)
}

/**
 * 设置顺序流是否为网关默认流（建模态）。
 *
 * @param flowId 顺序流标识。
 * @param isDefault 是否默认流。
 */
function setDefaultFlow(flowId: string, isDefault: boolean): void {
  if (props.readOnly) {
    return
  }
  canvas.value?.setDefaultFlow(flowId, isDefault)
}

/**
 * 写回流程级属性（建模态）。
 *
 * @param properties 属性集合。
 */
function updateProcessProperties(properties: Record<string, unknown>): void {
  if (props.readOnly) {
    return
  }
  canvas.value?.updateProcessProperties(properties)
}

/**
 * 同步顶层声明（建模态）。
 *
 * @param declarations 声明清单。
 */
function syncDeclarations(declarations: readonly ModelerDeclaration[]): void {
  if (props.readOnly) {
    return
  }
  canvas.value?.syncDeclarations(declarations)
}

/**
 * 批量高亮元素（错误定位）。
 *
 * @param elementIds 元素标识清单。
 */
function highlightMany(elementIds: readonly string[]): void {
  canvas.value?.highlightMany(elementIds)
}

/** 撤销。 */
function undo(): void {
  canvas.value?.undo()
}

/** 重做。 */
function redo(): void {
  canvas.value?.redo()
}

/**
 * 缩放（步进）。
 *
 * @param step 步进值。
 */
function zoomBy(step: number): void {
  canvas.value?.zoomBy(step)
}

/** 适配视口。 */
function fitViewport(): void {
  canvas.value?.fitViewport()
}

/**
 * 高亮元素。
 *
 * @param elementId 元素标识。
 */
function highlight(elementId?: string): void {
  canvas.value?.highlight(elementId)
}

/** 从画布刷新 XML 并上抛（流程级声明变更后调用）。 */
async function flushXml(): Promise<void> {
  await syncXml()
}

onMounted(() => {
  void setup()
})

watch(
  () => props.xml,
  (xml) => {
    if (canvas.value === undefined || xml === '') {
      return
    }
    // 与画布当前内容语义等价时不重导（避免自触发循环）。
    void canvas.value.saveXml().then((value) => {
      if (!equivalentBpmnStructure(value, xml)) {
        void canvas.value?.importXml(xml)
      }
    })
  },
)

watch(
  () => props.selectedId,
  (elementId) => {
    canvas.value?.select(elementId === '' ? undefined : elementId)
  },
)

watch(
  () => props.readOnly,
  () => {
    // 只读态由件层禁用到调板与属性面板；画布保留缩放平移。
  },
)

onBeforeUnmount(() => {
  for (const off of unsubscribers.value) {
    off()
  }
  unsubscribers.value = []
  canvas.value?.destroy()
  canvas.value = undefined
})

defineExpose({
  createElement,
  createElementAtClientPoint,
  updateProperties,
  setEventDefinition,
  setLoopCharacteristics,
  setDefaultFlow,
  updateProcessProperties,
  syncDeclarations,
  highlight,
  highlightMany,
  undo,
  redo,
  zoomBy,
  fitViewport,
  flushXml,
})
</script>

<template>
  <div
    class="bms-process-canvas"
    data-test="process-canvas"
    data-subpackage="bpmn"
    :data-readonly="readOnly"
    :data-state="state"
  >
    <div ref="container" class="bms-process-canvas__stage" />
    <div v-if="state === 'loading'" class="bms-process-canvas__note" data-test="canvas-note">BPMN 画布加载中…</div>
    <div v-if="state === 'error'" class="bms-process-canvas__error" data-test="canvas-error">BPMN 画布加载失败</div>
  </div>
</template>

<style scoped>
.bms-process-canvas__stage {
  width: 100%;
  height: 420px;
}

.bms-process-canvas__note,
.bms-process-canvas__error {
  color: var(--bms-color-text-secondary);
  font-size: 0.85em;
}
</style>

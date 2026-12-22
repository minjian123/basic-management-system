<script setup lang="ts">
// 元素调板件（08_8_2 / 06_02）：按 02_02 支持清单分组列出全量可图形化元素；点击或拖出即创建元素。
// DMN 不提供编辑入口并显式提示不支持。
import {
  MODELER_ELEMENTS,
  MODELER_ELEMENT_LABELS,
  MODELER_PALETTE_GROUPS,
  type ModelerElementType,
} from '@bms/core'
import { computed } from 'vue'

import { useBaseProcessModeler } from '../../composables/useBaseProcessModeler'

interface Props {
  /** 元素清单（缺省全量支持清单）。 */
  elements?: readonly ModelerElementType[]
  /** 禁用（占位 / 只读）。 */
  disabled?: boolean
  /** 是否可拖拽。 */
  draggable?: boolean
}

const props = withDefaults(defineProps<Props>(), {
  elements: () => [...MODELER_ELEMENTS],
  disabled: false,
  draggable: true,
})

const emit = defineEmits<{
  add: [type: ModelerElementType]
  'drag-start': [type: ModelerElementType]
}>()

// 挂链：件经基类投影组合式接入继承链（值引入投影）。
const { modeler } = useBaseProcessModeler()

/** 展示分组（按传入元素过滤，保持元数据分组顺序）。 */
const groups = computed(() => {
  const allowed = new Set(props.elements)
  return MODELER_PALETTE_GROUPS.map((group) => ({
    key: group.key,
    label: group.label,
    items: group.items.filter((item) => allowed.has(item.type)),
  })).filter((group) => group.items.length > 0)
})

/**
 * 拖出（数据载荷供画布落点使用）。
 *
 * @param event 拖拽事件。
 * @param type 元素类型。
 */
function onDragStart(event: DragEvent, type: ModelerElementType): void {
  if (props.disabled || !props.draggable) {
    event.preventDefault()
    return
  }
  event.dataTransfer?.setData('text/plain', type)
  emit('drag-start', type)
}

/**
 * 元素中文标签。
 *
 * @param type 元素类型。
 * @returns 标签。
 */
function labelOf(type: ModelerElementType): string {
  return MODELER_ELEMENT_LABELS[type]
}

// 说明：`modeler` 仅为挂链（件层以投影组合式接入继承链）。
void modeler
</script>

<template>
  <div class="bms-process-palette" data-test="process-palette">
    <div v-for="group in groups" :key="group.key" class="bms-process-palette__group" :data-test="`palette-group-${group.key}`">
      <div class="bms-process-palette__title">{{ group.label }}</div>
      <div class="bms-process-palette__items">
        <button
          v-for="item in group.items"
          :key="item.type"
          type="button"
          class="bms-process-palette__item"
          :data-test="`palette-${item.type}`"
          :draggable="draggable && !disabled"
          :disabled="disabled"
          @click="emit('add', item.type)"
          @dragstart="onDragStart($event, item.type)"
        >
          {{ labelOf(item.type) }}
        </button>
      </div>
    </div>
    <p class="bms-process-palette__dmn" data-test="palette-dmn-hint">
      阶段九不支持 DMN 决策模型，不提供编辑入口；导入含决策任务或 DMN 命名空间的 XML 将被拒绝。
    </p>
  </div>
</template>

<style scoped>
.bms-process-palette {
  display: flex;
  flex-direction: column;
  gap: var(--bms-spacing-sm, 4px);
}

.bms-process-palette__group + .bms-process-palette__group {
  border-top: 1px dashed var(--bms-color-border);
  padding-top: var(--bms-spacing-sm, 4px);
}

.bms-process-palette__title {
  color: var(--bms-color-text-secondary);
  font-size: 0.85em;
  font-weight: 600;
  margin-bottom: 2px;
}

.bms-process-palette__items {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.bms-process-palette__item {
  padding: 4px 8px;
  border: 1px solid var(--bms-color-border);
  border-radius: var(--bms-radius-sm, 2px);
  background: var(--bms-color-bg);
  color: inherit;
  font: inherit;
  text-align: left;
  cursor: pointer;
}

.bms-process-palette__item[draggable='true'] {
  cursor: grab;
}

.bms-process-palette__item:disabled {
  cursor: not-allowed;
  opacity: 0.6;
}

.bms-process-palette__dmn {
  margin: var(--bms-spacing-sm, 4px) 0 0;
  padding: var(--bms-spacing-sm, 4px);
  border: 1px solid var(--bms-color-border);
  border-radius: var(--bms-radius-sm, 2px);
  color: var(--bms-color-text-secondary);
  font-size: 0.8em;
  line-height: 1.4;
}
</style>

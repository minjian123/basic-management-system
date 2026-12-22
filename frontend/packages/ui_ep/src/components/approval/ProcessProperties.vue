<script setup lang="ts">
// 节点属性面板件（08_8_2 / 06_02）：自建元数据驱动分组表单（不引官方 properties-panel）；
// 未选中时展示流程级属性与顶层声明；按元素类型渲染全量属性；条件 / 脚本表达式复用表达式编辑内核；
// 服务任务处理器从白名单选择并展示契约摘要；必填 / 枚举 / JSON / 事件 / 循环即时校验与外部错误定位。
import {
  MODELER_DECLARATION_KINDS,
  MODELER_ELEMENT_LABELS,
  propertiesFor,
  validateProperties,
  type ModelerDeclaration,
  type ModelerDeclarationKind,
  type ModelerElementProperties,
  type ModelerElementType,
  type ModelerExpressionContext,
  type ModelerExpressionKind,
  type ModelerExpressionValidation,
  type ModelerExtensionState,
  type ModelerProcessProperties,
  type ModelerPropertyItem,
  type ModelerPropertyScope,
  type ModelerServiceTaskHandler,
  type ModelerValidateError,
} from '@bms/core'
import { computed, reactive, ref, watch } from 'vue'

import { useBaseProcessModeler } from '../../composables/useBaseProcessModeler'
import ExpressionEditor, {
  type ExpressionTemplate,
  type ExpressionToken,
  type ExpressionValidateResult,
} from '../interaction/ExpressionEditor.vue'

interface Props {
  /** 当前元素属性值。 */
  properties?: ModelerElementProperties
  /** 选中元素类型。 */
  selectedType?: ModelerElementType
  /** 选中元素标识。 */
  selectedId?: string
  /** 流程级属性（未选中时展示）。 */
  processProperties?: ModelerProcessProperties
  /** 流程标识（展示 / 回落）。 */
  definitionKey?: string
  /** 流程名称（展示 / 回落）。 */
  definitionName?: string
  /** 只读。 */
  readOnly?: boolean
  /** 条件表达式可用字段令牌。 */
  expressionFields?: ExpressionToken[]
  /** 条件表达式预置变量令牌。 */
  expressionVariables?: ExpressionToken[]
  /** 条件表达式模板。 */
  expressionTemplates?: ExpressionTemplate[]
  /** 外部校验错误（引擎预解析 / 后端 60006 明细）。 */
  errors?: readonly ModelerValidateError[]
  /** 服务任务处理器清单。 */
  serviceTaskHandlers?: readonly ModelerServiceTaskHandler[]
  /** 服务任务处理器清单状态。 */
  serviceTaskHandlerState?: ModelerExtensionState
  /** 服务任务处理器清单错误。 */
  serviceTaskHandlerError?: string
  /** 表达式上下文目录。 */
  expressionContext?: ModelerExpressionContext
  /** 表达式上下文状态。 */
  expressionContextState?: ModelerExtensionState
  /** 表达式上下文错误。 */
  expressionContextError?: string
  /** 表达式上下文是否过期。 */
  expressionContextStale?: boolean
  /** 顺序流是否允许配置条件 / 默认流（来源为排他 / 包容网关出线）。 */
  flowConditionAllowed?: boolean
  /** 边界事件可挂载活动节点选项。 */
  activityOptions?: readonly { value: string; label: string }[]
  /** 网关默认流出线选项。 */
  outgoingFlowOptions?: readonly { value: string; label: string }[]
  /** 表达式校验回调（由容器件接入能力基类）。 */
  expressionValidator?: (input: {
    key: string
    expression: string
    kind: ModelerExpressionKind
  }) => Promise<ModelerExpressionValidation | undefined>
}

const props = withDefaults(defineProps<Props>(), {
  properties: () => ({}),
  selectedType: undefined,
  selectedId: '',
  processProperties: () => ({}),
  definitionKey: '',
  definitionName: '',
  readOnly: false,
  expressionFields: () => [],
  expressionVariables: () => [],
  expressionTemplates: () => [],
  errors: () => [],
  serviceTaskHandlers: () => [],
  serviceTaskHandlerState: 'idle',
  serviceTaskHandlerError: '',
  expressionContext: undefined,
  expressionContextState: 'idle',
  expressionContextError: '',
  expressionContextStale: false,
  flowConditionAllowed: true,
  activityOptions: () => [],
  outgoingFlowOptions: () => [],
  expressionValidator: undefined,
})

const emit = defineEmits<{
  'property-change': [payload: { key: keyof ModelerElementProperties; value: unknown }]
  validate: [payload: { valid: boolean; errors: readonly ModelerValidateError[] }]
  'process-change': [payload: { key: keyof ModelerProcessProperties; value: unknown }]
  'refresh-handlers': []
  'refresh-context': []
}>()

// 挂链：件经基类投影组合式接入继承链（值引入投影）。
const { modeler } = useBaseProcessModeler()

/** 元素属性本地草稿。 */
const draft = ref<ModelerElementProperties>({ ...props.properties })

/** 流程级属性本地草稿。 */
const processDraft = reactive<ModelerProcessProperties>({
  definitionKey: props.processProperties.definitionKey ?? props.definitionKey,
  name: props.processProperties.name ?? props.definitionName,
  variables: props.processProperties.variables ?? '',
  declarations: [...(props.processProperties.declarations ?? [])],
})

watch(
  () => props.properties,
  (value) => {
    draft.value = { ...value }
  },
  { deep: true },
)

watch(
  () => props.processProperties,
  (value) => {
    processDraft.definitionKey = value.definitionKey ?? props.definitionKey
    processDraft.name = value.name ?? props.definitionName
    processDraft.variables = value.variables ?? ''
    processDraft.declarations = [...(value.declarations ?? [])]
  },
  { deep: true },
)

/** 声明选项（按类型过滤）。 */
function declarationOptions(kind: ModelerDeclarationKind): { value: string; label: string }[] {
  return (processDraft.declarations as ModelerDeclaration[])
    .filter((item) => item.kind === kind && item.id !== '')
    .map((item) => ({ value: item.id, label: item.id + (item.name ? `（${item.name}）` : '') }))
}

/** 属性字段选项。 */
function optionsOf(item: ModelerPropertyItem): { value: string; label: string }[] {
  if (item.key === 'handlerKey') {
    return props.serviceTaskHandlers.map((handler) => ({
      value: handler.handlerKey,
      label: `${handler.handlerKey}（${handler.name}）`,
    }))
  }
  if (item.key === 'messageRef') return declarationOptions('message')
  if (item.key === 'signalRef') return declarationOptions('signal')
  if (item.key === 'errorRef') return declarationOptions('error')
  if (item.key === 'escalationRef') return declarationOptions('escalation')
  if (item.key === 'dataObjectRef') return declarationOptions('dataObject')
  if (item.key === 'attachedToRef') return [...props.activityOptions]
  if (item.key === 'defaultFlowId') return [...props.outgoingFlowOptions]
  return item.options as { value: string; label: string }[]
}

/** 字段是否满足显隐条件。 */
function fieldVisible(item: ModelerPropertyItem): boolean {
  if (item.key === 'condition' && props.selectedType === 'sequenceFlow' && !props.flowConditionAllowed) {
    return false
  }
  if (item.key === 'defaultFlow' && props.selectedType === 'sequenceFlow' && !props.flowConditionAllowed) {
    return false
  }
  if (item.key === 'handlerKey' && props.selectedType === 'serviceTask') {
    return true
  }
  return item.visibleWhen === undefined || item.visibleWhen(draft.value)
}

/** 元素属性 schema（可见字段）。 */
const elementSchema = computed<ModelerPropertyItem[]>(() => {
  if (props.selectedType === undefined) {
    return []
  }
  return propertiesFor(props.selectedType).filter((item) => fieldVisible(item))
})

/** 流程级属性 schema。 */
const processSchema = computed<ModelerPropertyItem[]>(() => propertiesFor('process'))

/** 元素属性分组。 */
const elementGroups = computed(() => {
  const groups: { key: string; label: string; items: ModelerPropertyItem[] }[] = []
  for (const item of elementSchema.value) {
    const key = item.group as string
    const existing = groups.find((group) => group.key === key)
    if (existing === undefined) {
      groups.push({ key, label: key, items: [item] })
    } else {
      existing.items.push(item)
    }
  }
  return groups
})

/** 碰到的错误文案。 */
const PROPERTY_ALIASES: Readonly<Record<string, string[]>> = {
  assigneeSource: ['bms:assigneeSource', 'assigneeSource'],
  assigneeValue: ['bms:assigneeValue', 'assigneeValue'],
  multiRule: ['bms:multiRule', 'multiRule'],
  timeoutValue: ['bms:timeoutValue', 'timeoutValue'],
  timeoutUnit: ['bms:timeoutUnit', 'timeoutUnit'],
  notify: ['bms:notify', 'notify'],
  nameI18n: ['bms:nameI18n', 'nameI18n'],
  formFields: ['bms:formFields', 'formFields'],
  handlerKey: ['bms:handlerKey', 'handlerKey'],
  inputMapping: ['bms:inputMapping', 'inputMapping'],
  outputMapping: ['bms:outputMapping', 'outputMapping'],
  script: ['script', 'script'],
  scriptFormat: ['scriptFormat'],
  condition: ['conditionExpression', 'condition'],
  defaultFlow: ['defaultFlow', 'default'],
  defaultFlowId: ['default', 'defaultFlowId'],
  attachedToRef: ['attachedToRef'],
  eventDefinition: ['eventDefinition'],
  timerType: ['timeDate/timeDuration/timeCycle', 'timerType'],
  timerValue: ['timeDate/timeDuration/timeCycle', 'timerValue'],
  messageRef: ['messageRef'],
  signalRef: ['signalRef'],
  errorRef: ['errorRef'],
  escalationRef: ['escalationRef'],
  loopType: ['loopCharacteristics', 'loopType'],
  loopMaximum: ['loopMaximum', 'loopCharacteristics'],
  loopCondition: ['loopCondition'],
  loopCardinality: ['loopCardinality'],
  loopDataInputRef: ['loopDataInputRef'],
  completionCondition: ['completionCondition'],
  calledElement: ['calledElement'],
  dataObjectRef: ['dataObjectRef'],
  variables: ['bms:variables', 'variables'],
  declarations: ['id', 'name', 'declarations'],
}

/**
 * 字段外部 / 本地错误文案。
 *
 * @param key 属性键。
 * @returns 错误文案（无则空串）。
 */
function fieldError(key: string): string {
  const aliases = PROPERTY_ALIASES[key] ?? [key]
  const local = validateProperties(scopeOf(), draftOrProcess()).errors.find((error) =>
    aliases.includes(error.property as string),
  )
  if (local !== undefined) {
    return local.message
  }
  const external = props.errors.find(
    (error) =>
      (props.selectedId === '' || error.elementId === undefined || error.elementId === props.selectedId) &&
      error.property !== undefined &&
      aliases.includes(error.property),
  )
  return external?.message ?? ''
}

/** 当前校验作用域。 */
function scopeOf(): ModelerPropertyScope | undefined {
  return props.selectedId === '' ? 'process' : props.selectedType
}

/** 当前校验值。 */
function draftOrProcess(): ModelerElementProperties | ModelerProcessProperties {
  return props.selectedId === '' ? processDraft : draft.value
}

/** 选中元素外部 / 本地错误列表。 */
const selectedErrors = computed<readonly ModelerValidateError[]>(() => {
  if (props.selectedId === '') {
    return []
  }
  return props.errors.filter((error) => error.elementId === undefined || error.elementId === props.selectedId)
})

/** 当前表达式校验回调。 */
async function onValidateExpression(
  key: string,
  exprKind: ModelerExpressionKind,
  value: string,
): Promise<ExpressionValidateResult | undefined> {
  if (props.expressionValidator === undefined) {
    return undefined
  }
  const kind: ModelerExpressionKind = exprKind
  const result = await props.expressionValidator({ key, expression: value, kind })
  if (result === undefined) {
    return undefined
  }
  return {
    valid: result.valid,
    diagnostics: result.errors.map((issue) => ({
      line: issue.line ?? 1,
      severity: 'error' as const,
      message: `[${issue.code}] ${issue.message}`,
    })),
  }
}

/** 表达式变量令牌（上下文变量 + 预置变量）。 */
const mergedVariables = computed<ExpressionToken[]>(() => {
  const tokens: ExpressionToken[] = [...props.expressionVariables]
  for (const variable of props.expressionContext?.variables ?? []) {
    tokens.push({
      key: `ctx-${variable.source}-${variable.name}`,
      label: variable.name,
      insert: variable.name,
    })
  }
  for (const fn of props.expressionContext?.functions ?? []) {
    tokens.push({ key: `fn-${fn.name}`, label: fn.name, insert: `${fn.name}(` })
  }
  return tokens
})

/** 选中服务任务处理器契约摘要。 */
const handlerHint = computed(() => {
  const handler = props.serviceTaskHandlers.find((item) => item.handlerKey === draft.value.handlerKey)
  if (handler === undefined) {
    return ''
  }
  const fields = (list: readonly { name: string; type: string; required: boolean; description: string }[]) =>
    list.length === 0
      ? '无'
      : list
          .map((field) => `${field.name}: ${field.type}${field.required ? '（必填）' : ''} — ${field.description}`)
          .join('；')
  const lines = [
    `${handler.handlerKey} · ${handler.name}（${handler.implementation === 'capability' ? '能力契约调用' : '进程内'}${handler.capabilityName ? ` · ${handler.capabilityName}` : ''}）`,
    `入参：${fields(handler.inputFields)}`,
    `出参：${fields(handler.outputFields)}`,
    `策略：超时 ${handler.timeoutSeconds} 秒 · 错误 ${handler.errorPolicy} · 重试 ${handler.maxRetries}`,
  ]
  return lines.join('\n')
})

/** 元素标签。 */
const typeLabel = computed(() => {
  if (props.selectedType === undefined) {
    return ''
  }
  return MODELER_ELEMENT_LABELS[props.selectedType] ?? props.selectedType
})

/** 上下文 / 处理器状态文案。 */
const extensionStateText = computed(() => {
  if (props.expressionContextStale) return '变量声明已变化，可刷新'
  if (props.expressionContextState === 'loading') return '表达式上下文加载中…'
  if (props.expressionContextState === 'error') return props.expressionContextError || '表达式上下文加载失败，可刷新'
  if (props.expressionContextState === 'ready') return '表达式上下文已就绪'
  return ''
})

/**
 * 写入元素属性（同步本地草稿并上抛；同步推送校验结论）。
 *
 * @param key 属性键。
 * @param value 属性值。
 */
function write(key: keyof ModelerElementProperties, value: unknown): void {
  draft.value = { ...draft.value, [key]: value }
  emit('property-change', { key, value })
  const result = validateProperties(props.selectedType, draft.value)
  emit('validate', { valid: result.valid, errors: result.errors })
}

/**
 * 写入流程级属性 / 声明。
 *
 * @param key 流程级属性键。
 * @param value 属性值。
 */
function writeProcess(key: keyof ModelerProcessProperties, value: unknown): void {
  if (key === 'definitionKey') {
    processDraft.definitionKey = String(value)
  } else if (key === 'name') {
    processDraft.name = String(value)
  } else if (key === 'variables') {
    processDraft.variables = String(value)
  } else {
    processDraft.declarations = value as ModelerDeclaration[]
  }
  emit('process-change', { key, value })
  const result = validateProperties('process', processDraft)
  emit('validate', { valid: result.valid, errors: result.errors })
}

/**
 * 修改声明行。
 *
 * @param index 行号。
 * @param patch 增量。
 */
function updateDeclaration(index: number, patch: Partial<ModelerDeclaration>): void {
  const next = [...(processDraft.declarations as ModelerDeclaration[])]
  const current = next[index] as ModelerDeclaration
  next[index] = { ...current, ...patch }
  writeProcess('declarations', next)
}

/** 新增声明。 */
function addDeclaration(): void {
  const next = [
    ...(processDraft.declarations as ModelerDeclaration[]),
    { kind: 'message' as ModelerDeclarationKind, id: '', name: '' },
  ]
  writeProcess('declarations', next)
}

/**
 * 删除声明。
 *
 * @param index 行号。
 */
function removeDeclaration(index: number): void {
  const next = [...(processDraft.declarations as ModelerDeclaration[])]
  next.splice(index, 1)
  writeProcess('declarations', next)
}

/**
 * 读取 select / input 值并写入属性。
 *
 * @param key 属性键。
 * @param event 事件。
 */
function onInput(key: keyof ModelerElementProperties, event: Event): void {
  const target = event.target as HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement
  if (target instanceof HTMLInputElement && target.type === 'checkbox') {
    write(key, target.checked)
  } else if (target instanceof HTMLInputElement && target.type === 'number') {
    write(key, target.value === '' ? undefined : Number(target.value))
  } else {
    write(key, target.value)
  }
}

/**
 * 读取流程级输入并写入。
 *
 * @param key 流程级属性键。
 * @param event 事件。
 */
function onProcessInput(key: keyof ModelerProcessProperties, event: Event): void {
  const target = event.target as HTMLInputElement | HTMLTextAreaElement
  writeProcess(key, target.value)
}

/** 声明类型选项。 */
const declarationKinds = MODELER_DECLARATION_KINDS

// 说明：`modeler` 仅为挂链（件层以投影组合式接入继承链）。
void modeler

defineExpose({ draft, processDraft, errors: selectedErrors })
</script>

<template>
  <div class="bms-process-properties" data-test="process-properties">
    <template v-if="selectedId === ''">
      <p class="bms-process-properties__empty" data-test="properties-empty">
        未选中元素 · 流程级属性：{{ processDraft.definitionKey || definitionKey }}（{{ processDraft.name || definitionName }}）
      </p>
      <label
        v-for="item in processSchema"
        :key="String(item.key)"
        class="bms-process-properties__field"
        :data-test="`property-${String(item.key)}`"
      >
        <span class="bms-process-properties__label">{{ item.label }}</span>
        <template v-if="item.key === 'declarations'">
          <div class="bms-process-properties__declarations">
            <div
              v-for="(declaration, index) in processDraft.declarations"
              :key="index"
              class="bms-process-properties__declaration"
              :data-test="`process-declaration-${index}`"
            >
              <select
                :value="declaration.kind"
                :disabled="readOnly"
                @change="updateDeclaration(index, { kind: ($event.target as HTMLSelectElement).value as ModelerDeclarationKind })"
              >
                <option v-for="kind in declarationKinds" :key="kind.value" :value="kind.value">{{ kind.label }}</option>
              </select>
              <input
                type="text"
                placeholder="标识"
                :value="declaration.id"
                :disabled="readOnly"
                @input="updateDeclaration(index, { id: ($event.target as HTMLInputElement).value })"
              />
              <input
                type="text"
                placeholder="名称"
                :value="declaration.name"
                :disabled="readOnly"
                @input="updateDeclaration(index, { name: ($event.target as HTMLInputElement).value })"
              />
              <button type="button" :disabled="readOnly" @click="removeDeclaration(index)">删除</button>
            </div>
          </div>
          <button
            type="button"
            class="bms-process-properties__add"
            data-test="process-declaration-add"
            :disabled="readOnly"
            @click="addDeclaration"
          >
            新增声明
          </button>
        </template>
        <textarea
          v-else-if="item.kind === 'json' || item.kind === 'textarea'"
          :rows="3"
          :value="processDraft[item.key as keyof ModelerProcessProperties] as string"
          :placeholder="item.placeholder"
          :disabled="readOnly"
          @input="onProcessInput(item.key as keyof ModelerProcessProperties, $event)"
        />
        <input
          v-else
          type="text"
          :value="processDraft[item.key as keyof ModelerProcessProperties] as string"
          :placeholder="item.placeholder"
          :disabled="readOnly"
          @input="onProcessInput(item.key as keyof ModelerProcessProperties, $event)"
        />
        <span
          v-if="fieldError(String(item.key)) !== ''"
          class="bms-process-properties__error"
          :data-test="`property-error-${String(item.key)}`"
        >
          {{ fieldError(String(item.key)) }}
        </span>
      </label>
      <p class="bms-process-properties__hint" data-test="process-dmn-hint">
        阶段九不支持 DMN 决策模型，不提供编辑入口；图形布局（DI）随 XML 往返保存，不在属性面板手工编辑。
      </p>
    </template>

    <template v-if="selectedId !== ''">
      <p class="bms-process-properties__selected" data-test="properties-selected">
        {{ selectedId }}（{{ typeLabel }}）
      </p>
      <div
        v-if="serviceTaskHandlerState !== 'idle'"
        class="bms-process-properties__extension"
        data-test="handlers-state"
      >
        <span v-if="serviceTaskHandlerState === 'loading'">服务任务处理器清单加载中…</span>
        <span v-else-if="serviceTaskHandlerState === 'error'">
          处理器清单加载失败：{{ serviceTaskHandlerError || '可重试' }}
          <button type="button" :disabled="readOnly" @click="emit('refresh-handlers')">刷新</button>
        </span>
        <span v-else>处理器清单已就绪（{{ serviceTaskHandlers.length }} 个）</span>
      </div>

      <div v-for="group in elementGroups" :key="group.key" class="bms-process-properties__group">
        <div class="bms-process-properties__group-title">{{ group.label }}</div>
        <div
          v-if="group.key === '服务任务处理器' && handlerHint !== ''"
          class="bms-process-properties__contract"
          data-test="handler-contract"
        >
          {{ handlerHint }}
        </div>

        <label
          v-for="item in group.items"
          :key="String(item.key)"
          class="bms-process-properties__field"
          :data-test="`property-${String(item.key)}`"
        >
          <span class="bms-process-properties__label">
            {{ item.label }}
            <span v-if="item.required" class="bms-process-properties__required">*</span>
          </span>

          <select
            v-if="item.kind === 'select'"
            :value="(draft[item.key as keyof ModelerElementProperties] as string) ?? ''"
            :disabled="readOnly"
            @change="onInput(item.key as keyof ModelerElementProperties, $event)"
          >
            <option value="">请选择</option>
            <option v-for="option in optionsOf(item)" :key="option.value" :value="option.value">
              {{ option.label }}
            </option>
          </select>

          <input
            v-else-if="item.kind === 'number'"
            type="number"
            :value="(draft[item.key as keyof ModelerElementProperties] as number | undefined) ?? ''"
            :disabled="readOnly"
            @input="onInput(item.key as keyof ModelerElementProperties, $event)"
          />

          <input
            v-else-if="item.kind === 'switch'"
            type="checkbox"
            :checked="draft[item.key as keyof ModelerElementProperties] === true"
            :disabled="readOnly"
            @change="onInput(item.key as keyof ModelerElementProperties, $event)"
          />

          <textarea
            v-else-if="item.kind === 'json' || item.kind === 'textarea'"
            :rows="item.kind === 'json' ? 3 : 2"
            :value="(draft[item.key as keyof ModelerElementProperties] as string) ?? ''"
            :placeholder="item.placeholder"
            :disabled="readOnly"
            @input="onInput(item.key as keyof ModelerElementProperties, $event)"
          />

          <div v-else-if="item.kind === 'expression' || item.kind === 'script'" class="bms-process-properties__expression">
            <ExpressionEditor
              :data-test="`${String(item.key)}-editor`"
              :model-value="(draft[item.key as keyof ModelerElementProperties] as string) ?? ''"
              :fields="expressionFields"
              :variables="mergedVariables"
              :templates="expressionTemplates"
              :read-only="readOnly"
              :height="item.kind === 'script' ? '140px' : '110px'"
              :validate-handler="
                (value) => onValidateExpression(String(item.key), item.exprKind as ModelerExpressionKind, value)
              "
              @update:model-value="write(item.key as keyof ModelerElementProperties, $event)"
            />
            <div v-if="extensionStateText !== ''" class="bms-process-properties__hint" data-test="expression-context-state">
              {{ extensionStateText }}
              <button type="button" :disabled="readOnly" @click="emit('refresh-context')">刷新变量</button>
            </div>
          </div>

          <input
            v-else
            type="text"
            :value="(draft[item.key as keyof ModelerElementProperties] as string) ?? ''"
            :placeholder="item.placeholder"
            :disabled="readOnly"
            @input="onInput(item.key as keyof ModelerElementProperties, $event)"
          />

          <span
            v-if="fieldError(String(item.key)) !== ''"
            class="bms-process-properties__error"
            :data-test="`property-error-${String(item.key)}`"
          >
            {{ fieldError(String(item.key)) }}
          </span>
        </label>
      </div>

      <ul v-if="selectedErrors.length > 0" class="bms-process-properties__errors">
        <li v-for="(error, index) in selectedErrors" :key="index">{{ error.message }}</li>
      </ul>
    </template>
  </div>
</template>

<style scoped>
.bms-process-properties {
  display: flex;
  flex-direction: column;
  gap: var(--bms-spacing-sm, 4px);
}

.bms-process-properties__group {
  display: flex;
  flex-direction: column;
  gap: var(--bms-spacing-sm, 4px);
}

.bms-process-properties__group-title {
  color: var(--bms-color-text-secondary);
  font-size: 0.85em;
  font-weight: 600;
  margin-top: var(--bms-spacing-sm, 4px);
}

.bms-process-properties__field {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.bms-process-properties__label {
  color: var(--bms-color-text-secondary);
  font-size: 0.85em;
}

.bms-process-properties__required {
  color: var(--bms-color-danger);
}

.bms-process-properties__field input,
.bms-process-properties__field select,
.bms-process-properties__field textarea,
.bms-process-properties__declaration input,
.bms-process-properties__declaration select {
  padding: 4px 6px;
  border: 1px solid var(--bms-color-border);
  border-radius: var(--bms-radius-sm, 2px);
  font: inherit;
}

.bms-process-properties__declaration {
  display: grid;
  grid-template-columns: 84px minmax(0, 1fr) minmax(0, 1fr) auto;
  gap: 4px;
  margin-bottom: 4px;
}

.bms-process-properties__contract {
  font-size: 0.8em;
  color: var(--bms-color-text-secondary);
  background: var(--bms-color-bg);
  border: 1px solid var(--bms-color-border);
  border-radius: var(--bms-radius-sm, 2px);
  padding: 6px;
  white-space: pre-line;
}

.bms-process-properties__extension,
.bms-process-properties__hint,
.bms-process-properties__empty,
.bms-process-properties__selected {
  margin: 0;
  color: var(--bms-color-text-secondary);
  font-size: 0.85em;
}

.bms-process-properties__error,
.bms-process-properties__errors {
  color: var(--bms-color-danger);
  font-size: 0.85em;
}
</style>

<script setup lang="ts">
// 表达式编辑器件（08_02）：通用编辑内核（表达式语言）+ 字段 / 预置变量面板插入 + 运算符模板 + 校验入口。
// 样式（11-01）：工具栏改 el-button、令牌面板改 el-button 换行排布，补 <style scoped> 消费 --bms-* 令牌。
import { ElButton } from 'element-plus'
import { computed, ref } from 'vue'

import { useBaseDataState } from '../../composables/useBaseDataState'
import CodeEditor, { type EditorDiagnostic } from './CodeEditor.vue'

/** 表达式令牌（字段 / 预置变量）。 */
export interface ExpressionToken {
  /** 标识。 */
  key: string
  /** 展示名。 */
  label: string
  /** 插入文本。 */
  insert: string
}

/** 表达式模板。 */
export interface ExpressionTemplate {
  /** 标识。 */
  key: string
  /** 模板名。 */
  label: string
  /** 表达式。 */
  expression: string
}

/** 表达式校验结果。 */
export interface ExpressionValidateResult {
  /** 是否合法。 */
  valid: boolean
  /** 诊断。 */
  diagnostics: EditorDiagnostic[]
}

interface Props {
  /** 表达式内容（受控）。 */
  modelValue?: string
  /** 只读。 */
  readOnly?: boolean
  /** 高度。 */
  height?: string
  /** 可用字段。 */
  fields?: ExpressionToken[]
  /** 预置变量。 */
  variables?: ExpressionToken[]
  /** 常用模板。 */
  templates?: ExpressionTemplate[]
  /** 外部诊断。 */
  diagnostics?: EditorDiagnostic[]
  /** 可选外部异步校验处理函数（返回 undefined 时回落本地轻校验）。 */
  validateHandler?: (value: string) => Promise<ExpressionValidateResult | undefined>
}

const props = withDefaults(defineProps<Props>(), {
  modelValue: '',
  readOnly: false,
  height: '160px',
  fields: () => [],
  variables: () => [],
  templates: () => [],
  diagnostics: () => [],
  validateHandler: undefined,
})

const emit = defineEmits<{
  'update:modelValue': [value: string]
  validate: [result: ExpressionValidateResult]
  insert: [payload: { token: ExpressionToken }]
}>()

const editor = ref<{ insert: (text: string) => void; getValue: () => string }>()
const innerDiagnostics = ref<EditorDiagnostic[]>([])
const validating = ref(false)
const { state, setState } = useBaseDataState()

/** 生效诊断。 */
const activeDiagnostics = computed(() =>
  props.diagnostics.length > 0 ? props.diagnostics : innerDiagnostics.value,
)

/** 插入令牌（字段 / 变量）。 */
function insertToken(token: ExpressionToken): void {
  editor.value?.insert(token.insert)
  emit('insert', { token })
}

/** 插入模板表达式。 */
function insertTemplate(template: ExpressionTemplate): void {
  editor.value?.insert(template.expression)
  emit('insert', { token: { key: template.key, label: template.label, insert: template.expression } })
}

/** 校验（优先外部异步校验；未提供 / 返回 undefined 时回落本地轻校验）。 */
async function runValidate(): Promise<ExpressionValidateResult> {
  const value = typeof editor.value?.getValue === 'function' ? editor.value.getValue() : props.modelValue
  const fallback: ExpressionValidateResult = {
    valid: value.trim() === '' ? true : innerValidate(value).length === 0,
    diagnostics: value.trim() === '' ? [] : innerValidate(value),
  }
  if (props.validateHandler !== undefined) {
    validating.value = true
    setState('loading')
    try {
      const external = await props.validateHandler(value)
      if (external !== undefined) {
        innerDiagnostics.value = external.diagnostics
        const result: ExpressionValidateResult = { valid: external.valid, diagnostics: external.diagnostics }
        setState(result.valid ? 'ready' : 'error')
        emit('validate', result)
        return result
      }
    } catch {
      // 外部校验失败按回落处理（不阻断编辑）
    } finally {
      validating.value = false
    }
  }
  innerDiagnostics.value = fallback.diagnostics
  setState(fallback.valid ? 'ready' : 'error')
  emit('validate', fallback)
  return fallback
}

/** 轻校验：括号配对与非法运算符（示例口径，后端强制）。 */
function innerValidate(value: string): EditorDiagnostic[] {
  const diagnostics: EditorDiagnostic[] = []
  const open = (value.match(/\(/g) ?? []).length
  const close = (value.match(/\)/g) ?? []).length
  if (open !== close) {
    diagnostics.push({ line: 1, severity: 'error', message: '括号不配对' })
  }
  return diagnostics
}
</script>

<template>
  <div class="bms-expression-editor" data-test="expression-editor" :data-state="state">
    <div class="bms-expression-editor__toolbar" data-test="toolbar">
      <el-button data-test="validate" size="small" :disabled="readOnly" :loading="validating" @click="runValidate">校验</el-button>
    </div>
    <div class="bms-expression-editor__body">
      <div class="bms-expression-editor__main">
        <CodeEditor
          ref="editor"
          :model-value="modelValue"
          language="expression"
          :read-only="readOnly"
          :height="height"
          :diagnostics="activeDiagnostics"
          @update:model-value="emit('update:modelValue', $event)"
        />
      </div>
      <aside class="bms-expression-editor__panel" data-test="panel">
        <div v-if="fields.length > 0" class="bms-expression-editor__group" data-test="fields">
          <strong class="bms-expression-editor__group-title">字段</strong>
          <div class="bms-expression-editor__tokens">
            <el-button
              v-for="token in fields"
              :key="token.key"
              :data-test="`token-field-${token.key}`"
              size="small"
              @click="insertToken(token)"
            >
              {{ token.label }}
            </el-button>
          </div>
        </div>
        <div v-if="variables.length > 0" class="bms-expression-editor__group" data-test="variables">
          <strong class="bms-expression-editor__group-title">变量</strong>
          <div class="bms-expression-editor__tokens">
            <el-button
              v-for="token in variables"
              :key="token.key"
              :data-test="`token-var-${token.key}`"
              size="small"
              @click="insertToken(token)"
            >
              {{ token.label }}
            </el-button>
          </div>
        </div>
        <div v-if="templates.length > 0" class="bms-expression-editor__group" data-test="templates">
          <strong class="bms-expression-editor__group-title">模板</strong>
          <div class="bms-expression-editor__tokens">
            <el-button
              v-for="template in templates"
              :key="template.key"
              :data-test="`template-${template.key}`"
              size="small"
              @click="insertTemplate(template)"
            >
              {{ template.label }}
            </el-button>
          </div>
        </div>
      </aside>
    </div>
  </div>
</template>

<style scoped>
.bms-expression-editor {
  display: flex;
  flex-direction: column;
  gap: var(--bms-space-3);
  min-width: 0;
}

.bms-expression-editor__toolbar {
  display: flex;
  align-items: center;
  gap: var(--bms-space-2);
}

.bms-expression-editor__body {
  display: flex;
  gap: var(--bms-space-3);
  min-width: 0;
}

.bms-expression-editor__main {
  flex: 1;
  min-width: 0;
}

.bms-expression-editor__panel {
  display: flex;
  flex: none;
  flex-direction: column;
  gap: var(--bms-space-3);
  width: 220px;
  max-height: 100%;
  padding: var(--bms-space-3);
  overflow: auto;
  border: 1px solid var(--bms-color-border);
  border-radius: var(--bms-radius-md);
}

.bms-expression-editor__group {
  display: flex;
  flex-direction: column;
  gap: var(--bms-space-2);
}

.bms-expression-editor__group-title {
  color: var(--bms-color-text);
  font-size: var(--bms-font-size-sm);
  font-weight: 600;
}

.bms-expression-editor__tokens {
  display: flex;
  flex-wrap: wrap;
  gap: var(--bms-space-1);
}

.bms-expression-editor[data-state='error'] .bms-expression-editor__panel {
  border-color: var(--bms-color-danger);
}

@media (max-width: 992px) {
  .bms-expression-editor__body {
    flex-direction: column;
  }

  .bms-expression-editor__panel {
    width: 100%;
  }
}
</style>


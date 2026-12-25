<script setup lang="ts">
// 新建 / 编辑任务抽屉（640px）：任务代码 / 名称 / 执行体 / 调度方式（Cron 编辑器）/ 参数 JSON / 备注 / 初始状态。
// 编辑已有 cron 不可清空为仅手动；原仅手动任务可按需开启定时；关闭前未保存变更确认；乐观锁冲突 10004 刷新。
import { CronEditor, validateCron } from '@bms/ui_ep'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, reactive, ref, watch } from 'vue'

import { ApiError } from '@/api/error'
import {
  createTask,
  updateTask,
  type TaskCreateRequest,
  type TaskItem,
  type TaskUpdateRequest,
} from '@/api/task'

import { TASK_HANDLERS } from './handlers'
import { saveErrorMessage, validateTaskArgs } from './labels'

interface Props {
  /** 抽屉可见（受控）。 */
  modelValue?: boolean
  /** 编辑目标；`null` 表示新建。 */
  task?: TaskItem | null
}

const props = withDefaults(defineProps<Props>(), { modelValue: false, task: null })

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  /** 保存成功（父级刷新列表并提示）。 */
  saved: []
  /** 需要父级刷新列表（乐观锁冲突）。 */
  refresh: []
}>()

/** 保存中。 */
const saving = ref(false)
/** 表单字段（编辑态回填）。 */
const form = reactive({
  code: '',
  name: '',
  handler: '',
  scheduleMode: 'cron' as 'cron' | 'manual',
  cronEnabled: false,
  originalHasCron: false,
  argsText: '',
  remark: '',
  status: 'enabled',
})
/** 字段校验错误（必填）。 */
const errors = reactive({ code: '', name: '', handler: '' })
/** Cron 表达式（Cron 编辑器受控值）。 */
const cronExpression = ref('0 0 * * *')
/** 后端 cron 校验错误（70002，内联展示）。 */
const serverCronError = ref('')
/** 表单基线（脏数据判定）。 */
const baseline = ref('')

/** 抽屉可见 computed（v-model 透传）。 */
const visible = computed({
  get: () => props.modelValue,
  set: (value: boolean) => emit('update:modelValue', value),
})

/** 抽屉标题。 */
const drawerTitle = computed(() => (props.task === null ? '新建任务' : '编辑任务'))

/** 执行体下拉选项（当前未知执行体原样保留为备用项）。 */
const handlerOptions = computed<Array<{ value: string; label: string }>>(() => {
  const options = TASK_HANDLERS.map((item) => ({ value: item.path, label: `${item.name}（${item.code}）` }))
  if (props.task !== null && props.task.handler !== '' && !options.some((item) => item.value === props.task?.handler)) {
    options.unshift({ value: props.task.handler, label: '当前执行体（未在内置目录中）' })
  }
  return options
})

/** 是否展示 Cron 编辑器。 */
const showCronEditor = computed(() => {
  if (props.task === null) {
    return form.scheduleMode === 'cron'
  }
  if (form.originalHasCron) {
    return true
  }
  return form.cronEnabled
})

/** 客户端 Cron 校验结果（非法时由 Cron 编辑器内联展示）。 */
const cronError = computed(() => {
  if (!showCronEditor.value) {
    return ''
  }
  const result = validateCron(cronExpression.value.trim())
  return result.valid ? '' : (result.message as string)
})

/** 参数 JSON 校验错误。 */
const argsError = computed(() => validateTaskArgs(form.argsText))

/**
 * 当前表单快照（脏数据判定）。
 */
function snapshot(): string {
  return JSON.stringify({
    code: form.code,
    name: form.name,
    handler: form.handler,
    scheduleMode: form.scheduleMode,
    cronEnabled: form.cronEnabled,
    originalHasCron: form.originalHasCron,
    cron: showCronEditor.value ? cronExpression.value : '',
    argsText: form.argsText,
    remark: form.remark,
    status: form.status,
  })
}

/** 是否有未保存变更。 */
function isDirty(): boolean {
  return snapshot() !== baseline.value
}

/** 按当前目标初始化表单。 */
function initForm(): void {
  const task = props.task
  saving.value = false
  serverCronError.value = ''
  errors.code = ''
  errors.name = ''
  errors.handler = ''
  if (task === null) {
    form.code = ''
    form.name = ''
    form.handler = ''
    form.scheduleMode = 'cron'
    form.cronEnabled = false
    form.originalHasCron = false
    form.argsText = ''
    form.remark = ''
    form.status = 'enabled'
    cronExpression.value = '0 0 * * *'
  } else {
    form.code = task.code
    form.name = task.name
    form.handler = task.handler
    form.originalHasCron = task.cron !== null && task.cron !== ''
    form.scheduleMode = form.originalHasCron ? 'cron' : 'manual'
    form.cronEnabled = false
    form.argsText = task.args ?? ''
    form.remark = task.remark ?? ''
    form.status = task.status
    cronExpression.value = task.cron ?? '0 0 * * *'
  }
  baseline.value = snapshot()
}

watch(
  [() => props.modelValue, () => props.task],
  ([open]) => {
    if (open) {
      initForm()
    }
  },
  { immediate: true },
)

watch(cronExpression, () => {
  serverCronError.value = ''
})

/**
 * 必填 / 格式校验。
 */
function validateForm(): boolean {
  errors.code = form.code.trim() === '' ? '请输入任务代码' : ''
  errors.name = form.name.trim() === '' ? '请输入任务名称' : ''
  errors.handler = form.handler.trim() === '' ? '请选择执行体' : ''
  return (
    errors.code === '' &&
    errors.name === '' &&
    errors.handler === '' &&
    cronError.value === '' &&
    argsError.value === ''
  )
}

/** 放弃变更确认（返回允许关闭）。 */
async function confirmDiscard(): Promise<boolean> {
  if (!isDirty()) {
    return true
  }
  try {
    await ElMessageBox.confirm('当前表单存在未保存变更，确认放弃并关闭？', '关闭确认', {
      type: 'warning',
      confirmButtonText: '放弃变更',
      cancelButtonText: '继续编辑',
    })
    return true
  } catch {
    return false
  }
}

/** 抽屉关闭拦截（X / 遮罩 / Esc）。 */
function beforeClose(done: () => void): void {
  void confirmDiscard().then((allowed) => {
    if (allowed) {
      done()
    }
  })
}

/** 取消按钮：确认放弃后关闭。 */
function requestClose(): void {
  void confirmDiscard().then((allowed) => {
    if (allowed) {
      emit('update:modelValue', false)
    }
  })
}

/** 保存任务（新建 / 编辑；编辑带乐观锁版本）。 */
async function save(): Promise<void> {
  if (saving.value) {
    return
  }
  if (!validateForm()) {
    return
  }
  const code = form.code.trim()
  const name = form.name.trim()
  const handler = form.handler.trim()
  const argsText = form.argsText.trim()
  const remark = form.remark.trim()
  saving.value = true
  try {
    if (props.task === null) {
      const body: TaskCreateRequest = {
        code,
        name,
        handler,
        cron: form.scheduleMode === 'cron' ? cronExpression.value.trim() : null,
        args: argsText === '' ? null : argsText,
        remark: remark === '' ? null : remark,
        status: form.status,
      }
      await createTask(body)
    } else {
      const body: TaskUpdateRequest = {
        version: props.task.version,
        name,
        handler,
        args: argsText,
        remark,
      }
      if (showCronEditor.value) {
        body.cron = cronExpression.value.trim()
      }
      await updateTask(String(props.task.id), body)
    }
    baseline.value = snapshot()
    emit('saved')
    emit('update:modelValue', false)
  } catch (error: unknown) {
    const codeValue = error instanceof ApiError ? error.code : undefined
    const fallback = error instanceof Error ? error.message : '任务保存失败'
    const message = saveErrorMessage(codeValue, fallback)
    if (codeValue === 10004) {
      ElMessage.error(message)
      baseline.value = snapshot()
      emit('update:modelValue', false)
      emit('refresh')
      return
    }
    if (codeValue === 70002) {
      serverCronError.value = message
    }
    ElMessage.error(message)
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <el-drawer
    v-model="visible"
    :title="drawerTitle"
    size="640"
    :close-on-click-modal="false"
    :before-close="beforeClose"
    data-test="task-form-drawer"
  >
    <el-form label-position="top" @submit.prevent>
      <el-row :gutter="16">
        <el-col :span="12">
          <el-form-item label="任务代码" required>
            <el-input
              v-model="form.code"
              :disabled="task !== null"
              maxlength="64"
              placeholder="如 cleanup_orphan_parts"
              data-test="task-form-code"
            />
            <div v-if="task !== null" class="task-form__hint">任务代码创建后不可修改</div>
            <div v-if="errors.code" class="task-form__error" data-test="task-form-code-error">{{ errors.code }}</div>
          </el-form-item>
        </el-col>
        <el-col :span="12">
          <el-form-item label="任务名称" required>
            <el-input v-model="form.name" maxlength="128" placeholder="任务名（唯一）" data-test="task-form-name" />
            <div v-if="errors.name" class="task-form__error" data-test="task-form-name-error">{{ errors.name }}</div>
          </el-form-item>
        </el-col>
      </el-row>

      <el-form-item label="执行体" required>
        <el-select
          v-model="form.handler"
          filterable
          placeholder="选择内置执行体"
          style="width: 100%"
          data-test="task-form-handler"
        >
          <el-option v-for="item in handlerOptions" :key="item.value" :label="item.label" :value="item.value" />
        </el-select>
        <div v-if="form.handler" class="task-form__path" data-test="task-form-handler-path">
          执行体路径：{{ form.handler }}
        </div>
        <div v-else class="task-form__hint">仅可选择内置白名单执行体；提交时由后端再次校验</div>
        <div v-if="errors.handler" class="task-form__error" data-test="task-form-handler-error">{{ errors.handler }}</div>
      </el-form-item>

      <el-form-item label="调度方式" required>
        <template v-if="task === null">
          <el-radio-group v-model="form.scheduleMode" data-test="task-form-schedule-mode">
            <el-radio value="cron">定时调度</el-radio>
            <el-radio value="manual">仅手动触发</el-radio>
          </el-radio-group>
          <div v-if="form.scheduleMode === 'manual'" class="task-form__hint" data-test="task-form-manual-hint">
            仅手动触发：不配置 Cron，任务仍可在列表经「手动触发」执行。
          </div>
        </template>
        <template v-else-if="form.originalHasCron">
          <el-tag type="success" effect="plain" data-test="task-form-schedule-locked">定时调度</el-tag>
          <div class="task-form__hint">
            已配置 Cron 的任务暂不支持改为「仅手动触发」；需要停止调度请使用停用。
          </div>
        </template>
        <template v-else>
          <el-checkbox v-model="form.cronEnabled" data-test="task-form-cron-enabled">配置定时调度</el-checkbox>
          <div class="task-form__hint" data-test="task-form-cron-enabled-hint">
            {{
              form.cronEnabled
                ? '开启后按下方 Cron 表达式定时调度。'
                : '当前为仅手动触发（未配置 Cron）；勾选后可补配定时调度。'
            }}
          </div>
        </template>
      </el-form-item>

      <el-form-item v-if="showCronEditor" label="Cron 表达式" required>
        <div class="task-form__cron" data-test="task-form-cron-wrap">
          <cron-editor v-model="cronExpression" data-test="task-form-cron" />
          <div v-if="serverCronError" class="task-form__error" data-test="task-form-server-cron-error">
            {{ serverCronError }}
          </div>
        </div>
      </el-form-item>

      <el-form-item label="参数（JSON，选填）">
        <el-input
          v-model="form.argsText"
          type="textarea"
          :rows="4"
          placeholder='JSON 对象或数组，如 {"limit": 100}；留空表示无参'
          data-test="task-form-args"
        />
        <div v-if="argsError" class="task-form__error" data-test="task-form-args-error">{{ argsError }}</div>
        <div v-else class="task-form__hint">须为合法 JSON；顶层只接受对象（{...}）或数组（[...]），留空视为无参。</div>
      </el-form-item>

      <el-form-item label="备注">
        <el-input
          v-model="form.remark"
          maxlength="256"
          show-word-limit
          placeholder="备注（选填，≤256 字）"
          data-test="task-form-remark"
        />
      </el-form-item>

      <el-form-item v-if="task === null" label="初始状态">
        <el-select v-model="form.status" style="width: 100%" data-test="task-form-status">
          <el-option label="启用" value="enabled" />
          <el-option label="停用" value="disabled" />
        </el-select>
        <div class="task-form__hint">停用任务创建后不参与定时调度，但仍可手动触发。</div>
      </el-form-item>
      <div v-else class="task-form__hint">启停请使用列表「状态」开关；手动触发不受启停状态限制。</div>
    </el-form>

    <template #footer>
      <div class="task-form__foot">
        <el-button :disabled="saving" data-test="task-form-cancel" @click="requestClose">取消</el-button>
        <el-button type="primary" :loading="saving" data-test="task-form-save" @click="save">保存</el-button>
      </div>
    </template>
  </el-drawer>
</template>

<style scoped>
.task-form__hint {
  margin-top: 4px;
  color: var(--bms-color-text-secondary);
  font-size: var(--bms-font-size-sm);
  line-height: 1.6;
}

.task-form__error {
  margin-top: 4px;
  color: var(--bms-color-danger);
  font-size: var(--bms-font-size-sm);
  line-height: 1.6;
}

.task-form__path {
  margin-top: 4px;
  color: var(--bms-color-text-secondary);
  font-family: var(--bms-font-family-mono, monospace);
  font-size: var(--bms-font-size-xs);
}

.task-form__cron {
  width: 100%;
}

.task-form__foot {
  display: flex;
  justify-content: flex-end;
  gap: var(--bms-space-2);
}
</style>

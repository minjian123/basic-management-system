<script setup lang="ts">
// 执行记录抽屉（720px）：状态筛选 + 分页；列＝状态 / 触发来源 / 起止时间 / 耗时 / 重试 / 错误信息或结果摘要。
// 打开或切换任务重置筛选与页码；筛选回第一页；失败可重试；空态区分「全部」与「该状态」。
import { ElMessage } from 'element-plus'
import { computed, ref, watch } from 'vue'

import { listTaskLogs, type TaskItem, type TaskLogItem } from '@/api/task'

import {
  TASK_LOG_STATUS_OPTIONS,
  formatCostTime,
  formatUtcDateTime,
  logSummary,
  taskLogStatusLabel,
  taskLogStatusTag,
  triggerSourceLabel,
} from './labels'

interface Props {
  /** 抽屉可见（受控）。 */
  modelValue?: boolean
  /** 目标任务。 */
  task?: TaskItem | null
}

const props = withDefaults(defineProps<Props>(), { modelValue: false, task: null })

const emit = defineEmits<{ 'update:modelValue': [value: boolean] }>()

/** 抽屉可见 computed（v-model 透传）。 */
const visible = computed({
  get: () => props.modelValue,
  set: (value: boolean) => emit('update:modelValue', value),
})

/** 抽屉标题。 */
const drawerTitle = computed(() => (props.task === null ? '执行记录' : `执行记录 · ${props.task.name}`))

/** 状态筛选输入。 */
const statusInput = ref('')
/** 已应用的状态筛选。 */
const appliedStatus = ref('')
/** 当前页。 */
const page = ref(1)
/** 每页条数。 */
const pageSize = ref(20)
/** 当页执行记录。 */
const rows = ref<TaskLogItem[]>([])
/** 总数。 */
const total = ref(0)
/** 载入中。 */
const loading = ref(false)
/** 载入失败信息。 */
const loadError = ref('')

/** 按已应用筛选与分页载入执行记录。 */
async function load(): Promise<void> {
  const task = props.task
  if (task === null) {
    rows.value = []
    total.value = 0
    return
  }
  loading.value = true
  loadError.value = ''
  try {
    const data = await listTaskLogs(String(task.id), {
      status: appliedStatus.value === '' ? undefined : appliedStatus.value,
      page: page.value,
      size: pageSize.value,
    })
    rows.value = data.list ?? []
    total.value = data.total ?? 0
  } catch (error: unknown) {
    loadError.value = error instanceof Error ? error.message : '执行记录加载失败'
    rows.value = []
    total.value = 0
    ElMessage.error(loadError.value)
  } finally {
    loading.value = false
  }
}

/** 应用状态筛选（回第 1 页）。 */
function search(): void {
  appliedStatus.value = statusInput.value
  page.value = 1
  void load()
}

/** 重置筛选（回第 1 页）。 */
function reset(): void {
  statusInput.value = ''
  appliedStatus.value = ''
  page.value = 1
  void load()
}

/** 刷新当前筛选结果。 */
function reload(): void {
  void load()
}

/**
 * 页码切换。
 *
 * @param next 目标页。
 */
function onPageChange(next: number): void {
  page.value = next
  void load()
}

/**
 * 每页条数切换（回第 1 页）。
 *
 * @param size 每页条数。
 */
function onSizeChange(size: number): void {
  pageSize.value = size
  page.value = 1
  void load()
}

watch(
  [() => props.modelValue, () => props.task],
  ([open, task]) => {
    if (!open) {
      return
    }
    statusInput.value = ''
    appliedStatus.value = ''
    page.value = 1
    pageSize.value = 20
    rows.value = []
    total.value = 0
    loadError.value = ''
    if (task !== null) {
      void load()
    }
  },
  { immediate: true },
)
</script>

<template>
  <el-drawer v-model="visible" :title="drawerTitle" size="720" data-test="task-log-drawer">
    <div class="task-log__filter">
      <el-select
        v-model="statusInput"
        placeholder="全部状态"
        clearable
        class="task-log__status"
        data-test="task-log-status"
      >
        <el-option v-for="item in TASK_LOG_STATUS_OPTIONS" :key="item.value" :label="item.label" :value="item.value" />
      </el-select>
      <el-button type="primary" data-test="task-log-search" @click="search">查询</el-button>
      <el-button data-test="task-log-reset" @click="reset">重置</el-button>
      <el-button data-test="task-log-reload" @click="reload">刷新</el-button>
      <span class="task-log__hint">按开始时间倒序；默认 20 条/页</span>
    </div>

    <template v-if="loadError">
      <el-alert
        type="error"
        title="执行记录加载失败"
        :description="loadError"
        :closable="false"
        show-icon
        data-test="task-log-error"
      />
      <div class="task-log__retry">
        <el-button type="primary" data-test="task-log-retry" @click="reload">重试</el-button>
      </div>
    </template>

    <template v-else>
      <el-table :data="rows" border row-key="id" class="task-log__table" data-test="task-log-table">
        <el-table-column label="状态" width="74">
          <template #default="{ row }">
            <el-tag size="small" :type="taskLogStatusTag(row.status)">{{ taskLogStatusLabel(row.status) }}</el-tag>
          </template>
        </el-table-column>
        <el-table-column label="触发来源" width="72">
          <template #default="{ row }">{{ triggerSourceLabel(row.trigger_source) }}</template>
        </el-table-column>
        <el-table-column label="开始时间（UTC）" width="130">
          <template #default="{ row }">{{ formatUtcDateTime(row.started_at) }}</template>
        </el-table-column>
        <el-table-column label="结束时间（UTC）" width="130">
          <template #default="{ row }">{{ formatUtcDateTime(row.finished_at) }}</template>
        </el-table-column>
        <el-table-column label="耗时" width="70">
          <template #default="{ row }">{{ formatCostTime(row.cost_time) }}</template>
        </el-table-column>
        <el-table-column label="重试" width="56" align="center">
          <template #default="{ row }">{{ row.retry_count }}</template>
        </el-table-column>
        <el-table-column label="错误信息 / 结果摘要" min-width="146">
          <template #default="{ row }">
            <span v-if="row.status === 'failed'" class="task-log__error" data-test="task-log-error-summary">
              {{ logSummary(row) }}
            </span>
            <span v-else class="task-log__summary" data-test="task-log-summary">{{ logSummary(row) }}</span>
          </template>
        </el-table-column>
        <template #empty>
          <span class="task-log__empty" data-test="task-log-empty">
            {{ appliedStatus === '' ? '暂无执行记录' : '该状态下暂无执行记录' }}
          </span>
        </template>
      </el-table>

      <div v-if="loading" class="task-log__loading" data-test="task-log-loading">载入中…</div>
      <div class="task-log__foot">
        <el-pagination
          :current-page="page"
          :page-size="pageSize"
          :page-sizes="[10, 20, 50]"
          :total="total"
          layout="total, sizes, prev, pager, next, jumper"
          data-test="task-log-pagination"
          @current-change="onPageChange"
          @size-change="onSizeChange"
        />
      </div>
    </template>
  </el-drawer>
</template>

<style scoped>
.task-log__filter {
  display: flex;
  align-items: center;
  gap: var(--bms-space-2);
  flex-wrap: wrap;
  margin-bottom: var(--bms-space-3);
}

.task-log__status {
  width: 160px;
}

.task-log__hint {
  margin-left: auto;
  color: var(--bms-color-text-secondary);
  font-size: var(--bms-font-size-sm);
}

.task-log__retry,
.task-log__foot {
  display: flex;
  justify-content: flex-end;
  margin-top: var(--bms-space-3);
}

.task-log__loading,
.task-log__empty {
  color: var(--bms-color-text-secondary);
  font-size: var(--bms-font-size-sm);
}

.task-log__table :deep(.cell) {
  font-size: var(--bms-font-size-xs);
}

.task-log__error {
  color: var(--bms-color-danger);
}

.task-log__summary {
  color: var(--bms-color-text-secondary);
}

.task-log__foot {
  display: flex;
  justify-content: flex-end;
  margin-top: var(--bms-space-3);
}
</style>

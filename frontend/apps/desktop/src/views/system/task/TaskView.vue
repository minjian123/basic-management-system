<script setup lang="ts">
// 任务调度页（平台内建页）：列表三段式（工具栏 / 筛选区 / 表格）+ 状态列内联开关 + 无操作列；
// 双击行打开编辑抽屉；手动触发 / 执行记录 / 删除走工具栏选中态动作；帮助入口按模块锚点显隐。
import { EmptyState, FormFrame, InlineSwitchCell, ListToolbar, PageContainer, describeCron, type FormFrameTab } from '@bms/ui_ep'
import type { ToolbarAction, ToolbarActionOverride } from '@bms/core'
import { ElMessage, ElMessageBox } from 'element-plus'
import { computed, onMounted, ref } from 'vue'

import { ApiError } from '@/api/error'
import {
  deleteTask,
  disableTask,
  enableTask,
  listTasks,
  triggerTask,
  type TaskItem,
} from '@/api/task'
import { usePageHelpContext } from '@/composables/usePageHelpContext'
import { useSessionStore } from '@/stores/session'
import { useTabsStore } from '@/stores/tabs'

import TaskFormDrawer from './TaskFormDrawer.vue'
import TaskLogDrawer from './TaskLogDrawer.vue'
import {
  TASK_STATUS_OPTIONS,
  formatUtcDateTime,
  saveErrorMessage,
  taskStatusLabel,
  triggerErrorMessage,
} from './labels'

defineOptions({ name: 'PlatformTask' })

/** 列表页签键（固定不可关）。 */
const LIST_KEY = 'list'
/** 缺省每页条数。 */
const PAGE_SIZE = 20

/** 空态引导动作（无维护权限不渲染）。 */
const EMPTY_ACTION = { text: '新增任务', perm: 'task:manage', type: 'primary' as const }

const tabs = useTabsStore()
const session = useSessionStore()
const { help: pageHelp, fetcher: helpFetcher } = usePageHelpContext()

/** 列表数据。 */
const rows = ref<TaskItem[]>([])
/** 总数。 */
const total = ref(0)
/** 当前页。 */
const page = ref(1)
/** 每页条数。 */
const pageSize = ref(PAGE_SIZE)
/** 名称关键字输入。 */
const nameInput = ref('')
/** 状态筛选输入。 */
const statusInput = ref('')
/** 已应用名称关键字。 */
const appliedName = ref('')
/** 已应用状态筛选。 */
const appliedStatus = ref('')
/** 载入中。 */
const loading = ref(false)
/** 载入失败信息。 */
const loadError = ref('')
/** 列表多选。 */
const selection = ref<TaskItem[]>([])
/** 新建 / 编辑抽屉可见。 */
const formVisible = ref(false)
/** 编辑目标（null = 新建）。 */
const editingTask = ref<TaskItem | null>(null)
/** 执行记录抽屉可见。 */
const logVisible = ref(false)
/** 执行记录目标任务。 */
const logTask = ref<TaskItem | null>(null)

/** 权限判定。 */
const can = (code: string): boolean => session.codes.includes(code)

/** 列表工具栏页面覆盖（隐藏默认启停批量；权限 / 顺序与原型一致）。 */
const toolbarOverrides: ToolbarActionOverride[] = [
  { key: 'create', label: '新增', type: 'primary', permission: 'task:manage', order: 10, testId: 'task-create' },
  {
    key: 'batch-delete',
    label: '删除',
    danger: true,
    permission: 'task:manage',
    order: 40,
    batch: true,
    testId: 'task-batch-delete',
  },
  { key: 'batch-toggle', hidden: true },
  { key: 'refresh', label: '刷新', order: 50, testId: 'task-refresh' },
  { key: 'close', label: '关闭', order: 60, testId: 'task-close' },
]

/** 列表工具栏页面新增动作（默认集之外）。 */
const toolbarActions: ToolbarAction[] = [
  { key: 'trigger', label: '手动触发', permission: 'task:trigger', order: 20, batch: true, testId: 'task-trigger' },
  { key: 'logs', label: '执行记录', permission: 'task:query', order: 30, batch: true, testId: 'task-logs' },
]

/** 表单框架页签。 */
const frameTabs = computed<FormFrameTab[]>(() =>
  tabs.tabs.map((tab) => ({
    key: tab.key,
    title: tab.title,
    type: tab.type,
    closable: tab.closable,
    dirty: tab.dirty,
  })),
)

/** 当前激活页签键。 */
const activeKey = computed(() => tabs.active)

/** 载入任务列表（按已应用筛选与分页）。 */
async function load(): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    const data = await listTasks({
      name: appliedName.value === '' ? undefined : appliedName.value,
      status: appliedStatus.value === '' ? undefined : appliedStatus.value,
      page: page.value,
      size: pageSize.value,
    })
    rows.value = data.list ?? []
    total.value = data.total ?? 0
  } catch (error: unknown) {
    loadError.value = error instanceof Error ? error.message : '任务列表加载失败'
    rows.value = []
    total.value = 0
    ElMessage.error(loadError.value)
  } finally {
    loading.value = false
  }
}

/** 查询（应用筛选并回第 1 页）。 */
function search(): void {
  appliedName.value = nameInput.value
  appliedStatus.value = statusInput.value
  page.value = 1
  selection.value = []
  void load()
}

/** 重置筛选（清空并回第 1 页）。 */
function resetFilter(): void {
  nameInput.value = ''
  statusInput.value = ''
  appliedName.value = ''
  appliedStatus.value = ''
  page.value = 1
  selection.value = []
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
 * @param next 每页条数。
 */
function onSizeChange(next: number): void {
  pageSize.value = next
  page.value = 1
  void load()
}

/**
 * 列表多选变化。
 *
 * @param value 当前选中行。
 */
function onSelectionChange(value: TaskItem[]): void {
  selection.value = value
}

/**
 * 取恰好一行选中；不满足时提示。
 *
 * @param label 动作名（提示用）。
 */
function requireSingle(label: string): TaskItem | null {
  if (selection.value.length !== 1) {
    ElMessage.error(`请选择一行（${label}不支持批量）`)
    return null
  }
  return selection.value[0] ?? null
}

/** 打开新建抽屉。 */
function openCreate(): void {
  editingTask.value = null
  formVisible.value = true
}

/**
 * 打开编辑抽屉（双击行）。
 *
 * @param row 任务行。
 */
function openEdit(row: TaskItem): void {
  if (!can('task:manage')) {
    ElMessage.error('无任务维护权限')
    return
  }
  editingTask.value = row
  formVisible.value = true
}

/**
 * 状态内联启停（停用由内联件二次确认；失败回滚；10004 触发 refresh）。
 *
 * @param row 任务行。
 * @param next 目标状态（真 = 启用）。
 */
async function toggleStatus(row: TaskItem, next: boolean): Promise<void> {
  if (!next) {
    try {
      await ElMessageBox.confirm(
        '停用后将不再产生新的调度执行（已入队执行不受影响），确认停用？',
        '停用确认',
        { type: 'warning' },
      )
    } catch (error: unknown) {
      throw new Error('已取消', { cause: error })
    }
  }
  try {
    const updated = next ? await enableTask(String(row.id)) : await disableTask(String(row.id))
    Object.assign(row, updated)
    ElMessage.success(next ? '已启用调度' : '已停用调度')
  } catch (error: unknown) {
    if (error instanceof ApiError && error.code === 10004) {
      ElMessage.error(saveErrorMessage(error.code, '任务定义已被他人修改，请刷新后重试'))
      throw new Error('version conflict', { cause: error })
    }
    ElMessage.error(error instanceof Error ? error.message : '状态切换失败')
    throw error
  }
}

/** 手动触发选中任务（二次确认；成功提示并刷新；70006 冷却提示）。 */
async function triggerSelected(): Promise<void> {
  const row = requireSingle('手动触发')
  if (row === null) {
    return
  }
  try {
    await ElMessageBox.confirm(
      `确认手动触发任务「${row.name}」？将立即提交执行一次，不受启停状态限制。`,
      '手动触发',
      { type: 'warning', confirmButtonText: '触发', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    const result = await triggerTask(String(row.id))
    ElMessage.success(`已提交执行（记录编号：${String(result.log_id)}），执行结果请在执行记录中查看`)
    await load()
  } catch (error: unknown) {
    const code = error instanceof ApiError ? error.code : undefined
    const fallback = error instanceof Error ? error.message : '手动触发失败'
    ElMessage.error(triggerErrorMessage(code, fallback))
  }
}

/** 打开选中任务的执行记录抽屉。 */
function logsSelected(): void {
  const row = requireSingle('执行记录')
  if (row === null) {
    return
  }
  logTask.value = row
  logVisible.value = true
}

/** 删除选中任务（可多选；二次确认 danger；记录保留）。 */
async function deleteSelected(): Promise<void> {
  if (selection.value.length === 0) {
    ElMessage.error('请选择至少一个任务')
    return
  }
  try {
    await ElMessageBox.confirm(
      `确认删除选中的 ${selection.value.length} 个任务定义？删除后任务不再参与调度，执行记录保留可查。`,
      '删除任务',
      {
        type: 'warning',
        confirmButtonText: '删除',
        cancelButtonText: '取消',
        confirmButtonClass: 'el-button--danger',
      },
    )
  } catch {
    return
  }
  const targets = selection.value.slice()
  let removed = 0
  for (const row of targets) {
    try {
      await deleteTask(String(row.id))
      removed += 1
    } catch (error: unknown) {
      ElMessage.error(error instanceof Error ? error.message : `删除失败：${row.name}`)
    }
  }
  if (removed > 0) {
    ElMessage.success(`已删除 ${removed} 个任务定义`)
  }
  selection.value = []
  await load()
}

/** 关闭当前页面（复位列表页签）。 */
function closePage(): void {
  tabs.reset(LIST_KEY, '任务调度')
}

/**
 * 工具栏动作分发。
 *
 * @param key 动作键。
 */
function onToolbarAction(key: string): void {
  switch (key) {
    case 'create':
      openCreate()
      return
    case 'trigger':
      void triggerSelected()
      return
    case 'logs':
      logsSelected()
      return
    case 'batch-delete':
      void deleteSelected()
      return
    case 'refresh':
      void load()
      return
    case 'close':
      closePage()
      return
    default:
      return
  }
}

/** 保存成功回调（提示并刷新列表）。 */
function onSaved(): void {
  ElMessage.success('任务已保存')
  selection.value = []
  void load()
}

/** 乐观锁冲突后刷新列表。 */
function onFormRefresh(): void {
  void load()
}

onMounted(() => {
  tabs.reset(LIST_KEY, '任务调度')
  void load()
})
</script>

<template>
  <page-container
    title="任务调度"
    description="定时任务定义与调度控制：新建 / 编辑 / 启停 / 手动触发与执行记录"
  >
    <form-frame
      :model-value="activeKey"
      :tabs="frameTabs"
      open-text=""
      :before-close="tabs.close"
      data-test="task-view"
      @update:model-value="tabs.activate"
      @close="tabs.close"
    >
      <template #list>
        <list-toolbar
          :overrides="toolbarOverrides"
          :actions="toolbarActions"
          :perm-checker="can"
          :loading="loading"
          :selected-count="selection.length"
          :help="pageHelp"
          :help-fetcher="helpFetcher"
          data-test="task-toolbar"
          @action="onToolbarAction"
        />

        <div class="task-view__filter">
          <el-input
            v-model="nameInput"
            class="task-view__kw"
            placeholder="任务名称关键字"
            clearable
            data-test="task-name-filter"
            @keyup.enter="search"
          />
          <el-select
            v-model="statusInput"
            class="task-view__status"
            placeholder="全部"
            clearable
            data-test="task-status-filter"
          >
            <el-option
              v-for="item in TASK_STATUS_OPTIONS"
              :key="item.value"
              :label="item.label"
              :value="item.value"
            />
          </el-select>
          <el-button data-test="task-search" @click="search">查询</el-button>
          <el-button data-test="task-reset" @click="resetFilter">重置</el-button>
        </div>

        <el-skeleton v-if="loading" :rows="5" animated data-test="task-loading" />

        <template v-else-if="loadError">
          <el-alert
            type="error"
            title="任务列表加载失败"
            :description="loadError"
            :closable="false"
            show-icon
            data-test="task-error"
          />
          <div class="task-view__retry">
            <el-button type="primary" data-test="task-retry" @click="load">重试</el-button>
          </div>
        </template>

        <template v-else>
          <el-table
            :data="rows"
            border
            row-key="id"
            data-test="task-table"
            @selection-change="onSelectionChange"
            @row-dblclick="openEdit"
          >
            <el-table-column type="selection" width="48" />
            <el-table-column label="任务名称" min-width="220">
              <template #default="{ row }">
                <div class="task-view__name">
                  <span class="task-view__name-main">{{ row.name }}</span>
                  <span class="task-view__name-sub">{{ row.code }}</span>
                </div>
              </template>
            </el-table-column>
            <el-table-column label="状态" width="130">
              <template #default="{ row }">
                <div class="task-view__status-cell">
                  <inline-switch-cell
                    :model-value="row.status === 'enabled'"
                    :save="(next: boolean) => toggleStatus(row as TaskItem, next)"
                    :data-test="`task-status-switch-${row.id}`"
                    @refresh="load"
                  />
                  <span class="task-view__status-text" :class="{ 'is-on': row.status === 'enabled' }">
                    {{ taskStatusLabel(row.status) }}
                  </span>
                </div>
              </template>
            </el-table-column>
            <el-table-column label="调度周期" min-width="210">
              <template #default="{ row }">
                <div v-if="row.cron" class="task-view__cron">
                  <span class="task-view__cron-expr">{{ row.cron }}</span>
                  <span class="task-view__cron-desc">{{ describeCron(row.cron) }}</span>
                </div>
                <span v-else class="task-view__hint">仅手动触发</span>
              </template>
            </el-table-column>
            <el-table-column label="最近执行" width="175">
              <template #default="{ row }">{{ formatUtcDateTime(row.last_run_at) }}</template>
            </el-table-column>
            <el-table-column label="下次执行" width="175">
              <template #default="{ row }">{{ formatUtcDateTime(row.next_run_at) }}</template>
            </el-table-column>
            <template #empty>
              <empty-state
                type="data"
                title="暂无任务"
                description="点击「新增」创建任务，或「重置」筛选条件。"
                :action="EMPTY_ACTION"
                :permissions="session.codes"
                data-test="task-empty"
                @action="openCreate"
              />
            </template>
          </el-table>

          <div class="task-view__foot">
            <el-pagination
              :current-page="page"
              :page-size="pageSize"
              :page-sizes="[10, 20, 50]"
              :total="total"
              layout="total, sizes, prev, pager, next, jumper"
              data-test="task-pagination"
              @current-change="onPageChange"
              @size-change="onSizeChange"
            />
          </div>
        </template>
      </template>
    </form-frame>

    <task-form-drawer v-model="formVisible" :task="editingTask" @saved="onSaved" @refresh="onFormRefresh" />
    <task-log-drawer v-model="logVisible" :task="logTask" />
  </page-container>
</template>

<style scoped>
.task-view__filter {
  display: flex;
  align-items: center;
  gap: var(--bms-space-2);
  margin-bottom: var(--bms-space-3);
  flex-wrap: wrap;
}

.task-view__kw {
  width: 240px;
}

.task-view__status {
  width: 140px;
}

.task-view__retry {
  display: flex;
  justify-content: center;
  margin-top: var(--bms-space-3);
}

.task-view__name {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.task-view__name-main {
  font-weight: 600;
  color: var(--bms-color-text);
}

.task-view__name-sub {
  color: var(--bms-color-text-secondary);
  font-family: var(--bms-font-family-mono, monospace);
  font-size: var(--bms-font-size-xs);
}

.task-view__status-cell {
  display: inline-flex;
  align-items: center;
  gap: var(--bms-space-2);
}

.task-view__status-text {
  color: var(--bms-color-text-secondary);
  font-size: var(--bms-font-size-xs);
}

.task-view__status-text.is-on {
  color: var(--bms-color-success);
}

.task-view__cron {
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.task-view__cron-expr {
  font-family: var(--bms-font-family-mono, monospace);
  font-size: var(--bms-font-size-xs);
}

.task-view__cron-desc {
  color: var(--bms-color-text-secondary);
  font-size: var(--bms-font-size-xs);
}

.task-view__hint {
  color: var(--bms-color-text-secondary);
  font-size: var(--bms-font-size-xs);
}

.task-view__foot {
  display: flex;
  justify-content: flex-end;
  margin-top: var(--bms-space-3);
}
</style>

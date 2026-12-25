/** 任务调度页内置执行体目录（与内置任务种子数据文件逐条对齐；提交仍由后端白名单强制校验）。 */

/** 内置执行体选项。 */
export interface TaskHandlerOption {
  /** 任务代码（内置任务注册键）。 */
  code: string
  /** 中文名。 */
  name: string
  /** 执行体点分路径（`module:attr`）。 */
  path: string
}

/** 内置执行体目录（14 条）。 */
export const TASK_HANDLERS: ReadonlyArray<TaskHandlerOption> = [
  { code: 'cleanup_orphan_parts', name: '孤儿分片清理', path: 'bms_core.tasks.builtin:run_cleanup_orphan_parts' },
  { code: 'cleanup_export_artifacts', name: '导出产物清理', path: 'bms_core.tasks.builtin:run_cleanup_export_artifacts' },
  { code: 'cleanup_print_artifacts', name: '打印产物清理', path: 'bms_core.tasks.builtin:run_cleanup_print_artifacts' },
  { code: 'archive_audit_logs', name: '审计日志归档', path: 'bms_core.tasks.builtin:run_archive_audit_logs' },
  { code: 'cleanup_archive_files', name: '归档文件清理', path: 'bms_core.tasks.builtin:run_cleanup_archive_files' },
  { code: 'precreate_shard_tables', name: '分片表预创建', path: 'bms_core.tasks.builtin:run_precreate_shard_tables' },
  { code: 'verify_audit_chain', name: '审计链校验', path: 'bms_core.tasks.builtin:run_verify_audit_chain' },
  { code: 'purge_soft_deleted', name: '软删除残留物理清理', path: 'bms_core.tasks.builtin:run_purge_soft_deleted' },
  { code: 'purge_deleted_tenants', name: '注销租户清理', path: 'bms_core.tasks.builtin:run_purge_deleted_tenants' },
  { code: 'expire_notices', name: '公告过期下线', path: 'bms_core.tasks.builtin:run_expire_notices' },
  { code: 'scan_workflow_events', name: '流程定时事件扫描', path: 'bms_core.tasks.builtin:run_scan_workflow_events' },
  {
    code: 'scan_workflow_task_timeouts',
    name: '待办超时提醒扫描',
    path: 'bms_core.tasks.builtin:run_scan_workflow_task_timeouts',
  },
  { code: 'scan_webhook_retries', name: '网络回调推送重试扫描', path: 'bms_core.tasks.builtin:run_scan_webhook_retries' },
  { code: 'daily_full_backup', name: '每日全量备份', path: 'bms_core.tasks.builtin:run_daily_full_backup' },
]

/**
 * 内置执行体选项文案（中文名 + 任务代码）；未命中返回原路径。
 *
 * @param path 执行体路径。
 */
export function taskHandlerLabel(path: string | null | undefined): string {
  if (path === null || path === undefined || path === '') {
    return '—'
  }
  const found = TASK_HANDLERS.find((item) => item.path === path)
  return found === undefined ? path : `${found.name}（${found.code}）`
}

-- 种子：seed-tasks
-- 方言：postgres
-- 版本：1
-- 指纹：8dc1e57483b6a2ad06950705b64af7b43174019655c7e37e6e02743fd767f0ec
-- 库类别 / 归属：tenant / platform
-- 生成：python -m ops.render_seed_sql（渲染产物，勿手工编辑）
-- 执行：须在单库事务内运行，事务边界由调用方决定（脚本不写 BEGIN / COMMIT）
-- 台账：本脚本写 sys_seed_ledger（source=script，四类计数记 0）；首条为冲突守卫，冲突即中止

UPDATE "sys_seed_ledger"
SET "content_hash" = NULL
WHERE "name" = 'seed-tasks'
  AND "deleted_at" IS NULL
  AND ("declared_version" < 1 OR ("content_hash" <> '8dc1e57483b6a2ad06950705b64af7b43174019655c7e37e6e02743fd767f0ec' AND "declared_version" <= 1));

UPDATE "sys_task"
SET "name" = '孤儿分片清理',
    "handler" = 'bms_core.tasks.builtin:run_cleanup_orphan_parts',
    "cron" = '0 3 * * *',
    "remark" = '回收上传中断遗留的分片对象与超期上传中记录',
    "updated_at" = (now() AT TIME ZONE 'utc')
WHERE "code" IS NOT DISTINCT FROM 'cleanup_orphan_parts'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-tasks' AND "deleted_at" IS NULL AND "content_hash" = '8dc1e57483b6a2ad06950705b64af7b43174019655c7e37e6e02743fd767f0ec')
  AND ("name" IS DISTINCT FROM '孤儿分片清理' OR "handler" IS DISTINCT FROM 'bms_core.tasks.builtin:run_cleanup_orphan_parts' OR "cron" IS DISTINCT FROM '0 3 * * *' OR "remark" IS DISTINCT FROM '回收上传中断遗留的分片对象与超期上传中记录');

INSERT INTO "sys_task" ("id", "code", "form_key", "name", "handler", "cron", "status", "enabled", "remark", "created_at", "updated_at", "version")
SELECT 83144499399067971891727084766044817447, 'cleanup_orphan_parts', 'task', '孤儿分片清理', 'bms_core.tasks.builtin:run_cleanup_orphan_parts', '0 3 * * *', 'enabled', TRUE, '回收上传中断遗留的分片对象与超期上传中记录', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_task" WHERE "code" IS NOT DISTINCT FROM 'cleanup_orphan_parts'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-tasks' AND "deleted_at" IS NULL AND "content_hash" = '8dc1e57483b6a2ad06950705b64af7b43174019655c7e37e6e02743fd767f0ec');

UPDATE "sys_task"
SET "name" = '导出产物清理',
    "handler" = 'bms_core.tasks.builtin:run_cleanup_export_artifacts',
    "cron" = '30 3 * * *',
    "remark" = '回收过期导出产物（列表导出 Excel / 列表 PDF）',
    "updated_at" = (now() AT TIME ZONE 'utc')
WHERE "code" IS NOT DISTINCT FROM 'cleanup_export_artifacts'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-tasks' AND "deleted_at" IS NULL AND "content_hash" = '8dc1e57483b6a2ad06950705b64af7b43174019655c7e37e6e02743fd767f0ec')
  AND ("name" IS DISTINCT FROM '导出产物清理' OR "handler" IS DISTINCT FROM 'bms_core.tasks.builtin:run_cleanup_export_artifacts' OR "cron" IS DISTINCT FROM '30 3 * * *' OR "remark" IS DISTINCT FROM '回收过期导出产物（列表导出 Excel / 列表 PDF）');

INSERT INTO "sys_task" ("id", "code", "form_key", "name", "handler", "cron", "status", "enabled", "remark", "created_at", "updated_at", "version")
SELECT 56890070898382368124570958467782616664, 'cleanup_export_artifacts', 'task', '导出产物清理', 'bms_core.tasks.builtin:run_cleanup_export_artifacts', '30 3 * * *', 'enabled', TRUE, '回收过期导出产物（列表导出 Excel / 列表 PDF）', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_task" WHERE "code" IS NOT DISTINCT FROM 'cleanup_export_artifacts'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-tasks' AND "deleted_at" IS NULL AND "content_hash" = '8dc1e57483b6a2ad06950705b64af7b43174019655c7e37e6e02743fd767f0ec');

UPDATE "sys_task"
SET "name" = '打印产物清理',
    "handler" = 'bms_core.tasks.builtin:run_cleanup_print_artifacts',
    "cron" = '45 3 * * *',
    "remark" = '回收过期单据打印产物（批量打印 PDF）',
    "updated_at" = (now() AT TIME ZONE 'utc')
WHERE "code" IS NOT DISTINCT FROM 'cleanup_print_artifacts'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-tasks' AND "deleted_at" IS NULL AND "content_hash" = '8dc1e57483b6a2ad06950705b64af7b43174019655c7e37e6e02743fd767f0ec')
  AND ("name" IS DISTINCT FROM '打印产物清理' OR "handler" IS DISTINCT FROM 'bms_core.tasks.builtin:run_cleanup_print_artifacts' OR "cron" IS DISTINCT FROM '45 3 * * *' OR "remark" IS DISTINCT FROM '回收过期单据打印产物（批量打印 PDF）');

INSERT INTO "sys_task" ("id", "code", "form_key", "name", "handler", "cron", "status", "enabled", "remark", "created_at", "updated_at", "version")
SELECT 61793398889041775812762891971529388374, 'cleanup_print_artifacts', 'task', '打印产物清理', 'bms_core.tasks.builtin:run_cleanup_print_artifacts', '45 3 * * *', 'enabled', TRUE, '回收过期单据打印产物（批量打印 PDF）', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_task" WHERE "code" IS NOT DISTINCT FROM 'cleanup_print_artifacts'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-tasks' AND "deleted_at" IS NULL AND "content_hash" = '8dc1e57483b6a2ad06950705b64af7b43174019655c7e37e6e02743fd767f0ec');

UPDATE "sys_task"
SET "name" = '审计日志归档',
    "handler" = 'bms_core.tasks.builtin:run_archive_audit_logs',
    "cron" = '0 4 * * *',
    "remark" = '按归档策略迁移四类审计日志（热表 → 归档库 → 对象存储）',
    "updated_at" = (now() AT TIME ZONE 'utc')
WHERE "code" IS NOT DISTINCT FROM 'archive_audit_logs'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-tasks' AND "deleted_at" IS NULL AND "content_hash" = '8dc1e57483b6a2ad06950705b64af7b43174019655c7e37e6e02743fd767f0ec')
  AND ("name" IS DISTINCT FROM '审计日志归档' OR "handler" IS DISTINCT FROM 'bms_core.tasks.builtin:run_archive_audit_logs' OR "cron" IS DISTINCT FROM '0 4 * * *' OR "remark" IS DISTINCT FROM '按归档策略迁移四类审计日志（热表 → 归档库 → 对象存储）');

INSERT INTO "sys_task" ("id", "code", "form_key", "name", "handler", "cron", "status", "enabled", "remark", "created_at", "updated_at", "version")
SELECT 51592417305562965884829534593871754103, 'archive_audit_logs', 'task', '审计日志归档', 'bms_core.tasks.builtin:run_archive_audit_logs', '0 4 * * *', 'enabled', TRUE, '按归档策略迁移四类审计日志（热表 → 归档库 → 对象存储）', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_task" WHERE "code" IS NOT DISTINCT FROM 'archive_audit_logs'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-tasks' AND "deleted_at" IS NULL AND "content_hash" = '8dc1e57483b6a2ad06950705b64af7b43174019655c7e37e6e02743fd767f0ec');

UPDATE "sys_task"
SET "name" = '归档文件清理',
    "handler" = 'bms_core.tasks.builtin:run_cleanup_archive_files',
    "cron" = '0 5 * * *',
    "remark" = '清理过期归档冷化文件（数据 + 清单）并留痕',
    "updated_at" = (now() AT TIME ZONE 'utc')
WHERE "code" IS NOT DISTINCT FROM 'cleanup_archive_files'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-tasks' AND "deleted_at" IS NULL AND "content_hash" = '8dc1e57483b6a2ad06950705b64af7b43174019655c7e37e6e02743fd767f0ec')
  AND ("name" IS DISTINCT FROM '归档文件清理' OR "handler" IS DISTINCT FROM 'bms_core.tasks.builtin:run_cleanup_archive_files' OR "cron" IS DISTINCT FROM '0 5 * * *' OR "remark" IS DISTINCT FROM '清理过期归档冷化文件（数据 + 清单）并留痕');

INSERT INTO "sys_task" ("id", "code", "form_key", "name", "handler", "cron", "status", "enabled", "remark", "created_at", "updated_at", "version")
SELECT 63572460499733362365263449245317228484, 'cleanup_archive_files', 'task', '归档文件清理', 'bms_core.tasks.builtin:run_cleanup_archive_files', '0 5 * * *', 'enabled', TRUE, '清理过期归档冷化文件（数据 + 清单）并留痕', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_task" WHERE "code" IS NOT DISTINCT FROM 'cleanup_archive_files'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-tasks' AND "deleted_at" IS NULL AND "content_hash" = '8dc1e57483b6a2ad06950705b64af7b43174019655c7e37e6e02743fd767f0ec');

UPDATE "sys_task"
SET "name" = '分片表预创建',
    "handler" = 'bms_core.tasks.builtin:run_precreate_shard_tables',
    "cron" = '0 5 25 * *',
    "remark" = '按分片注册表已启用项提前创建分片表（如 sys_operation_log_yyyyMM）',
    "updated_at" = (now() AT TIME ZONE 'utc')
WHERE "code" IS NOT DISTINCT FROM 'precreate_shard_tables'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-tasks' AND "deleted_at" IS NULL AND "content_hash" = '8dc1e57483b6a2ad06950705b64af7b43174019655c7e37e6e02743fd767f0ec')
  AND ("name" IS DISTINCT FROM '分片表预创建' OR "handler" IS DISTINCT FROM 'bms_core.tasks.builtin:run_precreate_shard_tables' OR "cron" IS DISTINCT FROM '0 5 25 * *' OR "remark" IS DISTINCT FROM '按分片注册表已启用项提前创建分片表（如 sys_operation_log_yyyyMM）');

INSERT INTO "sys_task" ("id", "code", "form_key", "name", "handler", "cron", "status", "enabled", "remark", "created_at", "updated_at", "version")
SELECT 47977264872910860984505654967169009453, 'precreate_shard_tables', 'task', '分片表预创建', 'bms_core.tasks.builtin:run_precreate_shard_tables', '0 5 25 * *', 'enabled', TRUE, '按分片注册表已启用项提前创建分片表（如 sys_operation_log_yyyyMM）', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_task" WHERE "code" IS NOT DISTINCT FROM 'precreate_shard_tables'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-tasks' AND "deleted_at" IS NULL AND "content_hash" = '8dc1e57483b6a2ad06950705b64af7b43174019655c7e37e6e02743fd767f0ec');

UPDATE "sys_task"
SET "name" = '审计链校验',
    "handler" = 'bms_core.tasks.builtin:run_verify_audit_chain',
    "cron" = '30 5 * * *',
    "remark" = '逐类校验审计日志哈希链（操作 / 登录 / 字段级变更），断裂即告警',
    "updated_at" = (now() AT TIME ZONE 'utc')
WHERE "code" IS NOT DISTINCT FROM 'verify_audit_chain'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-tasks' AND "deleted_at" IS NULL AND "content_hash" = '8dc1e57483b6a2ad06950705b64af7b43174019655c7e37e6e02743fd767f0ec')
  AND ("name" IS DISTINCT FROM '审计链校验' OR "handler" IS DISTINCT FROM 'bms_core.tasks.builtin:run_verify_audit_chain' OR "cron" IS DISTINCT FROM '30 5 * * *' OR "remark" IS DISTINCT FROM '逐类校验审计日志哈希链（操作 / 登录 / 字段级变更），断裂即告警');

INSERT INTO "sys_task" ("id", "code", "form_key", "name", "handler", "cron", "status", "enabled", "remark", "created_at", "updated_at", "version")
SELECT 61849500737191360667835088275754446611, 'verify_audit_chain', 'task', '审计链校验', 'bms_core.tasks.builtin:run_verify_audit_chain', '30 5 * * *', 'enabled', TRUE, '逐类校验审计日志哈希链（操作 / 登录 / 字段级变更），断裂即告警', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_task" WHERE "code" IS NOT DISTINCT FROM 'verify_audit_chain'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-tasks' AND "deleted_at" IS NULL AND "content_hash" = '8dc1e57483b6a2ad06950705b64af7b43174019655c7e37e6e02743fd767f0ec');

UPDATE "sys_task"
SET "name" = '软删除残留物理清理',
    "handler" = 'bms_core.tasks.builtin:run_purge_soft_deleted',
    "cron" = '30 4 * * *',
    "remark" = '过期回收站数据物理清理',
    "updated_at" = (now() AT TIME ZONE 'utc')
WHERE "code" IS NOT DISTINCT FROM 'purge_soft_deleted'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-tasks' AND "deleted_at" IS NULL AND "content_hash" = '8dc1e57483b6a2ad06950705b64af7b43174019655c7e37e6e02743fd767f0ec')
  AND ("name" IS DISTINCT FROM '软删除残留物理清理' OR "handler" IS DISTINCT FROM 'bms_core.tasks.builtin:run_purge_soft_deleted' OR "cron" IS DISTINCT FROM '30 4 * * *' OR "remark" IS DISTINCT FROM '过期回收站数据物理清理');

INSERT INTO "sys_task" ("id", "code", "form_key", "name", "handler", "cron", "status", "enabled", "remark", "created_at", "updated_at", "version")
SELECT 84069207765342918951523781848735909625, 'purge_soft_deleted', 'task', '软删除残留物理清理', 'bms_core.tasks.builtin:run_purge_soft_deleted', '30 4 * * *', 'enabled', TRUE, '过期回收站数据物理清理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_task" WHERE "code" IS NOT DISTINCT FROM 'purge_soft_deleted'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-tasks' AND "deleted_at" IS NULL AND "content_hash" = '8dc1e57483b6a2ad06950705b64af7b43174019655c7e37e6e02743fd767f0ec');

UPDATE "sys_task"
SET "name" = '注销租户清理',
    "handler" = 'bms_core.tasks.builtin:run_purge_deleted_tenants',
    "cron" = '0 2 * * *',
    "remark" = '回填保留期并清理到期注销租户（逐库删库、落 tenant.purged）',
    "updated_at" = (now() AT TIME ZONE 'utc')
WHERE "code" IS NOT DISTINCT FROM 'purge_deleted_tenants'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-tasks' AND "deleted_at" IS NULL AND "content_hash" = '8dc1e57483b6a2ad06950705b64af7b43174019655c7e37e6e02743fd767f0ec')
  AND ("name" IS DISTINCT FROM '注销租户清理' OR "handler" IS DISTINCT FROM 'bms_core.tasks.builtin:run_purge_deleted_tenants' OR "cron" IS DISTINCT FROM '0 2 * * *' OR "remark" IS DISTINCT FROM '回填保留期并清理到期注销租户（逐库删库、落 tenant.purged）');

INSERT INTO "sys_task" ("id", "code", "form_key", "name", "handler", "cron", "status", "enabled", "remark", "created_at", "updated_at", "version")
SELECT 72173106199876056928640832932695633733, 'purge_deleted_tenants', 'task', '注销租户清理', 'bms_core.tasks.builtin:run_purge_deleted_tenants', '0 2 * * *', 'enabled', TRUE, '回填保留期并清理到期注销租户（逐库删库、落 tenant.purged）', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_task" WHERE "code" IS NOT DISTINCT FROM 'purge_deleted_tenants'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-tasks' AND "deleted_at" IS NULL AND "content_hash" = '8dc1e57483b6a2ad06950705b64af7b43174019655c7e37e6e02743fd767f0ec');

UPDATE "sys_task"
SET "name" = '公告过期下线',
    "handler" = 'bms_core.tasks.builtin:run_expire_notices',
    "cron" = '0 * * * *',
    "remark" = '扫描到期公告并置为下线，发布 sys.notice.published（action=offline）',
    "updated_at" = (now() AT TIME ZONE 'utc')
WHERE "code" IS NOT DISTINCT FROM 'expire_notices'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-tasks' AND "deleted_at" IS NULL AND "content_hash" = '8dc1e57483b6a2ad06950705b64af7b43174019655c7e37e6e02743fd767f0ec')
  AND ("name" IS DISTINCT FROM '公告过期下线' OR "handler" IS DISTINCT FROM 'bms_core.tasks.builtin:run_expire_notices' OR "cron" IS DISTINCT FROM '0 * * * *' OR "remark" IS DISTINCT FROM '扫描到期公告并置为下线，发布 sys.notice.published（action=offline）');

INSERT INTO "sys_task" ("id", "code", "form_key", "name", "handler", "cron", "status", "enabled", "remark", "created_at", "updated_at", "version")
SELECT 67932726533467330124260413373913592310, 'expire_notices', 'task', '公告过期下线', 'bms_core.tasks.builtin:run_expire_notices', '0 * * * *', 'enabled', TRUE, '扫描到期公告并置为下线，发布 sys.notice.published（action=offline）', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_task" WHERE "code" IS NOT DISTINCT FROM 'expire_notices'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-tasks' AND "deleted_at" IS NULL AND "content_hash" = '8dc1e57483b6a2ad06950705b64af7b43174019655c7e37e6e02743fd767f0ec');

UPDATE "sys_task"
SET "name" = '流程定时事件扫描',
    "handler" = 'bms_core.tasks.builtin:run_scan_workflow_events',
    "cron" = '* * * * *',
    "remark" = '扫描到期流程定时事件并推进等待中的流程实例（经 workflow.event.scan 作业执行）',
    "updated_at" = (now() AT TIME ZONE 'utc')
WHERE "code" IS NOT DISTINCT FROM 'scan_workflow_events'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-tasks' AND "deleted_at" IS NULL AND "content_hash" = '8dc1e57483b6a2ad06950705b64af7b43174019655c7e37e6e02743fd767f0ec')
  AND ("name" IS DISTINCT FROM '流程定时事件扫描' OR "handler" IS DISTINCT FROM 'bms_core.tasks.builtin:run_scan_workflow_events' OR "cron" IS DISTINCT FROM '* * * * *' OR "remark" IS DISTINCT FROM '扫描到期流程定时事件并推进等待中的流程实例（经 workflow.event.scan 作业执行）');

INSERT INTO "sys_task" ("id", "code", "form_key", "name", "handler", "cron", "status", "enabled", "remark", "created_at", "updated_at", "version")
SELECT 46418456705265769686943143567755440512, 'scan_workflow_events', 'task', '流程定时事件扫描', 'bms_core.tasks.builtin:run_scan_workflow_events', '* * * * *', 'enabled', TRUE, '扫描到期流程定时事件并推进等待中的流程实例（经 workflow.event.scan 作业执行）', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_task" WHERE "code" IS NOT DISTINCT FROM 'scan_workflow_events'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-tasks' AND "deleted_at" IS NULL AND "content_hash" = '8dc1e57483b6a2ad06950705b64af7b43174019655c7e37e6e02743fd767f0ec');

UPDATE "sys_task"
SET "name" = '待办超时提醒扫描',
    "handler" = 'bms_core.tasks.builtin:run_scan_workflow_task_timeouts',
    "cron" = '* * * * *',
    "remark" = '扫描到期未处理待办并发送超时提醒（经 workflow.task.scan 作业执行）',
    "updated_at" = (now() AT TIME ZONE 'utc')
WHERE "code" IS NOT DISTINCT FROM 'scan_workflow_task_timeouts'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-tasks' AND "deleted_at" IS NULL AND "content_hash" = '8dc1e57483b6a2ad06950705b64af7b43174019655c7e37e6e02743fd767f0ec')
  AND ("name" IS DISTINCT FROM '待办超时提醒扫描' OR "handler" IS DISTINCT FROM 'bms_core.tasks.builtin:run_scan_workflow_task_timeouts' OR "cron" IS DISTINCT FROM '* * * * *' OR "remark" IS DISTINCT FROM '扫描到期未处理待办并发送超时提醒（经 workflow.task.scan 作业执行）');

INSERT INTO "sys_task" ("id", "code", "form_key", "name", "handler", "cron", "status", "enabled", "remark", "created_at", "updated_at", "version")
SELECT 43118175075101893479105953342586233265, 'scan_workflow_task_timeouts', 'task', '待办超时提醒扫描', 'bms_core.tasks.builtin:run_scan_workflow_task_timeouts', '* * * * *', 'enabled', TRUE, '扫描到期未处理待办并发送超时提醒（经 workflow.task.scan 作业执行）', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_task" WHERE "code" IS NOT DISTINCT FROM 'scan_workflow_task_timeouts'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-tasks' AND "deleted_at" IS NULL AND "content_hash" = '8dc1e57483b6a2ad06950705b64af7b43174019655c7e37e6e02743fd767f0ec');

UPDATE "sys_task"
SET "name" = '网络回调推送重试扫描',
    "handler" = 'bms_core.tasks.builtin:run_scan_webhook_retries',
    "cron" = '* * * * *',
    "remark" = '扫描到期网络回调推送记录并重试投递（经 open.webhook.retry 作业执行）',
    "updated_at" = (now() AT TIME ZONE 'utc')
WHERE "code" IS NOT DISTINCT FROM 'scan_webhook_retries'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-tasks' AND "deleted_at" IS NULL AND "content_hash" = '8dc1e57483b6a2ad06950705b64af7b43174019655c7e37e6e02743fd767f0ec')
  AND ("name" IS DISTINCT FROM '网络回调推送重试扫描' OR "handler" IS DISTINCT FROM 'bms_core.tasks.builtin:run_scan_webhook_retries' OR "cron" IS DISTINCT FROM '* * * * *' OR "remark" IS DISTINCT FROM '扫描到期网络回调推送记录并重试投递（经 open.webhook.retry 作业执行）');

INSERT INTO "sys_task" ("id", "code", "form_key", "name", "handler", "cron", "status", "enabled", "remark", "created_at", "updated_at", "version")
SELECT 54318240608237190919847200001510733576, 'scan_webhook_retries', 'task', '网络回调推送重试扫描', 'bms_core.tasks.builtin:run_scan_webhook_retries', '* * * * *', 'enabled', TRUE, '扫描到期网络回调推送记录并重试投递（经 open.webhook.retry 作业执行）', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_task" WHERE "code" IS NOT DISTINCT FROM 'scan_webhook_retries'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-tasks' AND "deleted_at" IS NULL AND "content_hash" = '8dc1e57483b6a2ad06950705b64af7b43174019655c7e37e6e02743fd767f0ec');

UPDATE "sys_task"
SET "name" = '每日全量备份',
    "handler" = 'bms_core.tasks.builtin:run_daily_full_backup',
    "cron" = '* * * * *',
    "remark" = '按 sys_backup_task 到期派发备份作业（无启用任务时兜底每日全量备份）并提交清理作业',
    "updated_at" = (now() AT TIME ZONE 'utc')
WHERE "code" IS NOT DISTINCT FROM 'daily_full_backup'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-tasks' AND "deleted_at" IS NULL AND "content_hash" = '8dc1e57483b6a2ad06950705b64af7b43174019655c7e37e6e02743fd767f0ec')
  AND ("name" IS DISTINCT FROM '每日全量备份' OR "handler" IS DISTINCT FROM 'bms_core.tasks.builtin:run_daily_full_backup' OR "cron" IS DISTINCT FROM '* * * * *' OR "remark" IS DISTINCT FROM '按 sys_backup_task 到期派发备份作业（无启用任务时兜底每日全量备份）并提交清理作业');

INSERT INTO "sys_task" ("id", "code", "form_key", "name", "handler", "cron", "status", "enabled", "remark", "created_at", "updated_at", "version")
SELECT 77604284811193527464766995202173719472, 'daily_full_backup', 'task', '每日全量备份', 'bms_core.tasks.builtin:run_daily_full_backup', '* * * * *', 'enabled', TRUE, '按 sys_backup_task 到期派发备份作业（无启用任务时兜底每日全量备份）并提交清理作业', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_task" WHERE "code" IS NOT DISTINCT FROM 'daily_full_backup'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-tasks' AND "deleted_at" IS NULL AND "content_hash" = '8dc1e57483b6a2ad06950705b64af7b43174019655c7e37e6e02743fd767f0ec');

UPDATE "sys_seed_ledger"
SET "db_key" = 'tenant_platform_{tenant}',
    "declared_version" = 1,
    "content_hash" = '8dc1e57483b6a2ad06950705b64af7b43174019655c7e37e6e02743fd767f0ec',
    "applied_at" = (now() AT TIME ZONE 'utc'),
    "source" = 'script',
    "inserted_count" = 0,
    "updated_count" = 0,
    "skipped_count" = 0,
    "retired_count" = 0,
    "updated_at" = (now() AT TIME ZONE 'utc'),
    "version" = "version" + 1
WHERE "name" = 'seed-tasks'
  AND "deleted_at" IS NULL
  AND ("declared_version" <> 1 OR "content_hash" <> '8dc1e57483b6a2ad06950705b64af7b43174019655c7e37e6e02743fd767f0ec');

INSERT INTO "sys_seed_ledger" ("id", "name", "db_key", "declared_version", "content_hash", "applied_at", "source", "inserted_count", "updated_count", "skipped_count", "retired_count", "version", "created_at", "updated_at")
SELECT 80386958810673958170628281328907005654, 'seed-tasks', 'tenant_platform_{tenant}', 1, '8dc1e57483b6a2ad06950705b64af7b43174019655c7e37e6e02743fd767f0ec', (now() AT TIME ZONE 'utc'), 'script', 0, 0, 0, 0, 1, (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc')
WHERE NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-tasks' AND "deleted_at" IS NULL);

-- 种子：seed-archive-policies
-- 方言：postgres
-- 版本：1
-- 指纹：01781d02f5b5acadd0d8a974987af4229b93ee0ce57dd33733d96e2cd53c4bc1
-- 库类别 / 归属：platform / platform
-- 生成：python -m ops.render_seed_sql（渲染产物，勿手工编辑）
-- 执行：须在单库事务内运行，事务边界由调用方决定（脚本不写 BEGIN / COMMIT）
-- 台账：本脚本写 sys_seed_ledger（source=script，四类计数记 0）；首条为冲突守卫，冲突即中止

UPDATE "sys_seed_ledger"
SET "content_hash" = NULL
WHERE "name" = 'seed-archive-policies'
  AND "deleted_at" IS NULL
  AND ("declared_version" < 1 OR ("content_hash" <> '01781d02f5b5acadd0d8a974987af4229b93ee0ce57dd33733d96e2cd53c4bc1' AND "declared_version" <= 1));

UPDATE "sys_archive_policy"
SET "time_field" = 'occurred_at',
    "threshold_days" = 90,
    "retention_days" = 180,
    "target" = 'archive_db',
    "batch_size" = 1000,
    "require_chain" = TRUE,
    "remark" = '操作日志 90 天归档（链校验后整月迁出）',
    "updated_at" = (now() AT TIME ZONE 'utc')
WHERE "table_name" IS NOT DISTINCT FROM 'sys_operation_log'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-archive-policies' AND "deleted_at" IS NULL AND "content_hash" = '01781d02f5b5acadd0d8a974987af4229b93ee0ce57dd33733d96e2cd53c4bc1')
  AND ("time_field" IS DISTINCT FROM 'occurred_at' OR "threshold_days" IS DISTINCT FROM 90 OR "retention_days" IS DISTINCT FROM 180 OR "target" IS DISTINCT FROM 'archive_db' OR "batch_size" IS DISTINCT FROM 1000 OR "require_chain" IS DISTINCT FROM TRUE OR "remark" IS DISTINCT FROM '操作日志 90 天归档（链校验后整月迁出）');

INSERT INTO "sys_archive_policy" ("id", "table_name", "time_field", "threshold_days", "retention_days", "target", "batch_size", "require_chain", "remark", "status", "created_at", "updated_at", "version")
SELECT 81607751947576833710808581068918292831, 'sys_operation_log', 'occurred_at', 90, 180, 'archive_db', 1000, TRUE, '操作日志 90 天归档（链校验后整月迁出）', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_archive_policy" WHERE "table_name" IS NOT DISTINCT FROM 'sys_operation_log'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-archive-policies' AND "deleted_at" IS NULL AND "content_hash" = '01781d02f5b5acadd0d8a974987af4229b93ee0ce57dd33733d96e2cd53c4bc1');

UPDATE "sys_archive_policy"
SET "time_field" = 'occurred_at',
    "threshold_days" = 90,
    "retention_days" = 180,
    "target" = 'archive_db',
    "batch_size" = 1000,
    "require_chain" = TRUE,
    "remark" = '登录日志 90 天归档（链校验后整月迁出）',
    "updated_at" = (now() AT TIME ZONE 'utc')
WHERE "table_name" IS NOT DISTINCT FROM 'sys_login_log'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-archive-policies' AND "deleted_at" IS NULL AND "content_hash" = '01781d02f5b5acadd0d8a974987af4229b93ee0ce57dd33733d96e2cd53c4bc1')
  AND ("time_field" IS DISTINCT FROM 'occurred_at' OR "threshold_days" IS DISTINCT FROM 90 OR "retention_days" IS DISTINCT FROM 180 OR "target" IS DISTINCT FROM 'archive_db' OR "batch_size" IS DISTINCT FROM 1000 OR "require_chain" IS DISTINCT FROM TRUE OR "remark" IS DISTINCT FROM '登录日志 90 天归档（链校验后整月迁出）');

INSERT INTO "sys_archive_policy" ("id", "table_name", "time_field", "threshold_days", "retention_days", "target", "batch_size", "require_chain", "remark", "status", "created_at", "updated_at", "version")
SELECT 61443552710055208494275679708195277334, 'sys_login_log', 'occurred_at', 90, 180, 'archive_db', 1000, TRUE, '登录日志 90 天归档（链校验后整月迁出）', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_archive_policy" WHERE "table_name" IS NOT DISTINCT FROM 'sys_login_log'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-archive-policies' AND "deleted_at" IS NULL AND "content_hash" = '01781d02f5b5acadd0d8a974987af4229b93ee0ce57dd33733d96e2cd53c4bc1');

UPDATE "sys_archive_policy"
SET "time_field" = 'occurred_at',
    "threshold_days" = 90,
    "retention_days" = 180,
    "target" = 'archive_db',
    "batch_size" = 1000,
    "require_chain" = TRUE,
    "remark" = '字段级变更审计 90 天归档（链校验后整月迁出）',
    "updated_at" = (now() AT TIME ZONE 'utc')
WHERE "table_name" IS NOT DISTINCT FROM 'sys_data_audit_log'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-archive-policies' AND "deleted_at" IS NULL AND "content_hash" = '01781d02f5b5acadd0d8a974987af4229b93ee0ce57dd33733d96e2cd53c4bc1')
  AND ("time_field" IS DISTINCT FROM 'occurred_at' OR "threshold_days" IS DISTINCT FROM 90 OR "retention_days" IS DISTINCT FROM 180 OR "target" IS DISTINCT FROM 'archive_db' OR "batch_size" IS DISTINCT FROM 1000 OR "require_chain" IS DISTINCT FROM TRUE OR "remark" IS DISTINCT FROM '字段级变更审计 90 天归档（链校验后整月迁出）');

INSERT INTO "sys_archive_policy" ("id", "table_name", "time_field", "threshold_days", "retention_days", "target", "batch_size", "require_chain", "remark", "status", "created_at", "updated_at", "version")
SELECT 54953930562452835297024106768574621716, 'sys_data_audit_log', 'occurred_at', 90, 180, 'archive_db', 1000, TRUE, '字段级变更审计 90 天归档（链校验后整月迁出）', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_archive_policy" WHERE "table_name" IS NOT DISTINCT FROM 'sys_data_audit_log'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-archive-policies' AND "deleted_at" IS NULL AND "content_hash" = '01781d02f5b5acadd0d8a974987af4229b93ee0ce57dd33733d96e2cd53c4bc1');

UPDATE "sys_archive_policy"
SET "time_field" = 'occurred_at',
    "threshold_days" = 90,
    "retention_days" = 180,
    "target" = 'archive_db',
    "batch_size" = 1000,
    "require_chain" = TRUE,
    "remark" = '开放接口调用审计 90 天归档（链校验后整月迁出）',
    "updated_at" = (now() AT TIME ZONE 'utc')
WHERE "table_name" IS NOT DISTINCT FROM 'sys_open_log'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-archive-policies' AND "deleted_at" IS NULL AND "content_hash" = '01781d02f5b5acadd0d8a974987af4229b93ee0ce57dd33733d96e2cd53c4bc1')
  AND ("time_field" IS DISTINCT FROM 'occurred_at' OR "threshold_days" IS DISTINCT FROM 90 OR "retention_days" IS DISTINCT FROM 180 OR "target" IS DISTINCT FROM 'archive_db' OR "batch_size" IS DISTINCT FROM 1000 OR "require_chain" IS DISTINCT FROM TRUE OR "remark" IS DISTINCT FROM '开放接口调用审计 90 天归档（链校验后整月迁出）');

INSERT INTO "sys_archive_policy" ("id", "table_name", "time_field", "threshold_days", "retention_days", "target", "batch_size", "require_chain", "remark", "status", "created_at", "updated_at", "version")
SELECT 76291819515892735840286689372723238486, 'sys_open_log', 'occurred_at', 90, 180, 'archive_db', 1000, TRUE, '开放接口调用审计 90 天归档（链校验后整月迁出）', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_archive_policy" WHERE "table_name" IS NOT DISTINCT FROM 'sys_open_log'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-archive-policies' AND "deleted_at" IS NULL AND "content_hash" = '01781d02f5b5acadd0d8a974987af4229b93ee0ce57dd33733d96e2cd53c4bc1');

UPDATE "sys_seed_ledger"
SET "db_key" = 'platform_platform',
    "declared_version" = 1,
    "content_hash" = '01781d02f5b5acadd0d8a974987af4229b93ee0ce57dd33733d96e2cd53c4bc1',
    "applied_at" = (now() AT TIME ZONE 'utc'),
    "source" = 'script',
    "inserted_count" = 0,
    "updated_count" = 0,
    "skipped_count" = 0,
    "retired_count" = 0,
    "updated_at" = (now() AT TIME ZONE 'utc'),
    "version" = "version" + 1
WHERE "name" = 'seed-archive-policies'
  AND "deleted_at" IS NULL
  AND ("declared_version" <> 1 OR "content_hash" <> '01781d02f5b5acadd0d8a974987af4229b93ee0ce57dd33733d96e2cd53c4bc1');

INSERT INTO "sys_seed_ledger" ("id", "name", "db_key", "declared_version", "content_hash", "applied_at", "source", "inserted_count", "updated_count", "skipped_count", "retired_count", "version", "created_at", "updated_at")
SELECT 66543043918714791217721115866256121782, 'seed-archive-policies', 'platform_platform', 1, '01781d02f5b5acadd0d8a974987af4229b93ee0ce57dd33733d96e2cd53c4bc1', (now() AT TIME ZONE 'utc'), 'script', 0, 0, 0, 0, 1, (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc')
WHERE NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-archive-policies' AND "deleted_at" IS NULL);

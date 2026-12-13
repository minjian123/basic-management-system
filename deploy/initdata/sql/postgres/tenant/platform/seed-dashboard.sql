-- 种子：seed-dashboard
-- 方言：postgres
-- 版本：1
-- 指纹：ea6af504295f7ff7f15729287a742d88ff06ec6c503b80c5d65f8d48b5408953
-- 库类别 / 归属：tenant / platform
-- 生成：python -m ops.render_seed_sql（渲染产物，勿手工编辑）
-- 执行：须在单库事务内运行，事务边界由调用方决定（脚本不写 BEGIN / COMMIT）
-- 台账：本脚本写 sys_seed_ledger（source=script，四类计数记 0）；首条为冲突守卫，冲突即中止

UPDATE "sys_seed_ledger"
SET "content_hash" = NULL
WHERE "name" = 'seed-dashboard'
  AND "deleted_at" IS NULL
  AND ("declared_version" < 1 OR ("content_hash" <> 'ea6af504295f7ff7f15729287a742d88ff06ec6c503b80c5d65f8d48b5408953' AND "declared_version" <= 1));

INSERT INTO "sys_dashboard_card" ("id", "code", "name", "card_type", "render_key", "data_endpoint", "default_width", "default_height", "mobile_supported", "sort", "status", "created_at", "updated_at", "version")
SELECT 43587851716125350666494596246432558949, 'todo', '待办 / 已办', 'builtin', 'todo', '', 4, 2, TRUE, 10, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_dashboard_card" WHERE "code" IS NOT DISTINCT FROM 'todo'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-dashboard' AND "deleted_at" IS NULL AND "content_hash" = 'ea6af504295f7ff7f15729287a742d88ff06ec6c503b80c5d65f8d48b5408953');

INSERT INTO "sys_dashboard_card" ("id", "code", "name", "card_type", "render_key", "data_endpoint", "default_width", "default_height", "mobile_supported", "sort", "status", "created_at", "updated_at", "version")
SELECT 71033154399528469494463821032622547558, 'notification', '通知', 'builtin', 'notification', '/api/v1/notifications', 4, 2, TRUE, 20, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_dashboard_card" WHERE "code" IS NOT DISTINCT FROM 'notification'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-dashboard' AND "deleted_at" IS NULL AND "content_hash" = 'ea6af504295f7ff7f15729287a742d88ff06ec6c503b80c5d65f8d48b5408953');

INSERT INTO "sys_dashboard_card" ("id", "code", "name", "card_type", "render_key", "data_endpoint", "default_width", "default_height", "mobile_supported", "sort", "status", "created_at", "updated_at", "version")
SELECT 72452192878346347143928279110395206383, 'notice', '公告', 'builtin', 'notice', '/api/v1/notices/published', 4, 2, TRUE, 30, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_dashboard_card" WHERE "code" IS NOT DISTINCT FROM 'notice'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-dashboard' AND "deleted_at" IS NULL AND "content_hash" = 'ea6af504295f7ff7f15729287a742d88ff06ec6c503b80c5d65f8d48b5408953');

INSERT INTO "sys_dashboard_card" ("id", "code", "name", "card_type", "render_key", "data_endpoint", "default_width", "default_height", "mobile_supported", "sort", "status", "created_at", "updated_at", "version")
SELECT 68427826020717758247139410377911483686, 'quick_links', '快捷入口', 'builtin', 'quick_links', '/api/v1/menus/my', 2, 2, TRUE, 40, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_dashboard_card" WHERE "code" IS NOT DISTINCT FROM 'quick_links'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-dashboard' AND "deleted_at" IS NULL AND "content_hash" = 'ea6af504295f7ff7f15729287a742d88ff06ec6c503b80c5d65f8d48b5408953');

INSERT INTO "sys_dashboard_card" ("id", "code", "name", "card_type", "render_key", "data_endpoint", "default_width", "default_height", "mobile_supported", "sort", "status", "created_at", "updated_at", "version")
SELECT 69921395494346592419243585426376133538, 'help', '帮助入口', 'builtin', 'help', '/api/v1/help/context', 2, 2, FALSE, 50, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_dashboard_card" WHERE "code" IS NOT DISTINCT FROM 'help'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-dashboard' AND "deleted_at" IS NULL AND "content_hash" = 'ea6af504295f7ff7f15729287a742d88ff06ec6c503b80c5d65f8d48b5408953');

INSERT INTO "sys_dashboard_card" ("id", "code", "name", "card_type", "render_key", "data_endpoint", "default_width", "default_height", "mobile_supported", "sort", "status", "created_at", "updated_at", "version")
SELECT 43005467452743710563304393922431411726, 'stats', '数据统计', 'builtin', 'stats', '', 6, 2, FALSE, 60, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_dashboard_card" WHERE "code" IS NOT DISTINCT FROM 'stats'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-dashboard' AND "deleted_at" IS NULL AND "content_hash" = 'ea6af504295f7ff7f15729287a742d88ff06ec6c503b80c5d65f8d48b5408953');

INSERT INTO "sys_dashboard_card_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 70099955086825295523751853833803488113, (SELECT "id" FROM "sys_dashboard_card"
 WHERE "code" IS NOT DISTINCT FROM 'todo'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'To-do / Done', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_dashboard_card_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_dashboard_card"
 WHERE "code" IS NOT DISTINCT FROM 'todo'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-dashboard' AND "deleted_at" IS NULL AND "content_hash" = 'ea6af504295f7ff7f15729287a742d88ff06ec6c503b80c5d65f8d48b5408953');

INSERT INTO "sys_dashboard_card_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 67065687417337341384441672852466127134, (SELECT "id" FROM "sys_dashboard_card"
 WHERE "code" IS NOT DISTINCT FROM 'notification'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Notifications', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_dashboard_card_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_dashboard_card"
 WHERE "code" IS NOT DISTINCT FROM 'notification'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-dashboard' AND "deleted_at" IS NULL AND "content_hash" = 'ea6af504295f7ff7f15729287a742d88ff06ec6c503b80c5d65f8d48b5408953');

INSERT INTO "sys_dashboard_card_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 79837243819887081259571745149758589509, (SELECT "id" FROM "sys_dashboard_card"
 WHERE "code" IS NOT DISTINCT FROM 'notice'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Announcements', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_dashboard_card_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_dashboard_card"
 WHERE "code" IS NOT DISTINCT FROM 'notice'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-dashboard' AND "deleted_at" IS NULL AND "content_hash" = 'ea6af504295f7ff7f15729287a742d88ff06ec6c503b80c5d65f8d48b5408953');

INSERT INTO "sys_dashboard_card_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 64705936094231282447444567546074356822, (SELECT "id" FROM "sys_dashboard_card"
 WHERE "code" IS NOT DISTINCT FROM 'quick_links'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Quick links', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_dashboard_card_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_dashboard_card"
 WHERE "code" IS NOT DISTINCT FROM 'quick_links'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-dashboard' AND "deleted_at" IS NULL AND "content_hash" = 'ea6af504295f7ff7f15729287a742d88ff06ec6c503b80c5d65f8d48b5408953');

INSERT INTO "sys_dashboard_card_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 65401460013661757642653035554942555742, (SELECT "id" FROM "sys_dashboard_card"
 WHERE "code" IS NOT DISTINCT FROM 'help'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Help', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_dashboard_card_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_dashboard_card"
 WHERE "code" IS NOT DISTINCT FROM 'help'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-dashboard' AND "deleted_at" IS NULL AND "content_hash" = 'ea6af504295f7ff7f15729287a742d88ff06ec6c503b80c5d65f8d48b5408953');

INSERT INTO "sys_dashboard_card_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 83619659028189297797392115884060470042, (SELECT "id" FROM "sys_dashboard_card"
 WHERE "code" IS NOT DISTINCT FROM 'stats'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Statistics', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_dashboard_card_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_dashboard_card"
 WHERE "code" IS NOT DISTINCT FROM 'stats'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-dashboard' AND "deleted_at" IS NULL AND "content_hash" = 'ea6af504295f7ff7f15729287a742d88ff06ec6c503b80c5d65f8d48b5408953');

UPDATE "sys_seed_ledger"
SET "db_key" = 'tenant_platform_{tenant}',
    "declared_version" = 1,
    "content_hash" = 'ea6af504295f7ff7f15729287a742d88ff06ec6c503b80c5d65f8d48b5408953',
    "applied_at" = (now() AT TIME ZONE 'utc'),
    "source" = 'script',
    "inserted_count" = 0,
    "updated_count" = 0,
    "skipped_count" = 0,
    "retired_count" = 0,
    "updated_at" = (now() AT TIME ZONE 'utc'),
    "version" = "version" + 1
WHERE "name" = 'seed-dashboard'
  AND "deleted_at" IS NULL
  AND ("declared_version" <> 1 OR "content_hash" <> 'ea6af504295f7ff7f15729287a742d88ff06ec6c503b80c5d65f8d48b5408953');

INSERT INTO "sys_seed_ledger" ("id", "name", "db_key", "declared_version", "content_hash", "applied_at", "source", "inserted_count", "updated_count", "skipped_count", "retired_count", "version", "created_at", "updated_at")
SELECT 73134269434248153423156784267304116932, 'seed-dashboard', 'tenant_platform_{tenant}', 1, 'ea6af504295f7ff7f15729287a742d88ff06ec6c503b80c5d65f8d48b5408953', (now() AT TIME ZONE 'utc'), 'script', 0, 0, 0, 0, 1, (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc')
WHERE NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-dashboard' AND "deleted_at" IS NULL);

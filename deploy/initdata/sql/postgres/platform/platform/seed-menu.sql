-- 种子：seed-menu
-- 方言：postgres
-- 版本：1
-- 指纹：79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f
-- 库类别 / 归属：platform / platform
-- 生成：python -m ops.render_seed_sql（渲染产物，勿手工编辑）
-- 执行：须在单库事务内运行，事务边界由调用方决定（脚本不写 BEGIN / COMMIT）
-- 台账：本脚本写 sys_seed_ledger（source=script，四类计数记 0）；首条为冲突守卫，冲突即中止

UPDATE "sys_seed_ledger"
SET "content_hash" = NULL
WHERE "name" = 'seed-menu'
  AND "deleted_at" IS NULL
  AND ("declared_version" < 1 OR ("content_hash" <> '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f' AND "declared_version" <= 1));

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 56194118901637042301104572374851487377, 'sys', 'business', '平台运维总控', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'sys'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 49152021427675247769598662021737953217, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'sys'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '平台运维总控', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'sys'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 77042278739194613436974244207659512223, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'sys'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Platform operations', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'sys'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 68908535904049171248085186507527776845, 'tenant', 'business', '租户管理', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'tenant'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 79945968421275084122503747281139082600, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '租户管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 81920450817052280884912310455105994377, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Tenant management', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 45587323912766286778225126469169335952, 'menu', 'business', '菜单/表单/按钮/字段维护', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'menu'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 82387907706342534515059360396824377704, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '菜单/表单/按钮/字段维护', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 43048074495458139468464819314119283797, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Menu metadata', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 80222184751560035289859022622000706615, 'business', 'business', '业务码维护', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'business'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 74722773158237260402565982418433335003, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '业务码维护', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 79980358705283647283103140485348938395, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Business codes', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 53461907513022935998954145210334830734, 'action', 'business', '动作码维护', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'action'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 57595692255303780931146843340085925161, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '动作码维护', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 46838387425784924322735350161922460774, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Action codes', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 79448386452792510923030543765854827923, 'form', 'business', '表单管理', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'form'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 69162066319466307178040976868521787656, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '表单管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 84354932052128291979366028168782764772, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Form metadata', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 79291654457420368867046469125428914669, 'icon', 'business', '自定义图标', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'icon'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 78769634156204846297807714176650119796, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '自定义图标', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 74110284558690950209547550734539061220, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Custom icons', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 69360344699850395688505364062569229772, 'permission', 'business', '权限码维护', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'permission'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 55704797100203705645532625996865992100, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '权限码维护', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 71852286700488762411589289850349217049, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Permission codes', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 77289888868641520364286533369702009788, 'user-extension', 'business', '用户扩展', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'user-extension'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 60269995480637466435962464092530366183, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user-extension'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '用户扩展', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user-extension'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 60753923017714714791819051791844459635, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user-extension'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'User extension', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user-extension'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 50192531773909095627215426579102776425, 'user', 'business', '用户管理', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'user'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 67637838941666238268284358128862911620, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '用户管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 62448982734926661670234158514947705286, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'User management', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 44316242448469964130440339425836803235, 'post', 'business', '岗位管理', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'post'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 68278478678776947326201162759738892137, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'post'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '岗位管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'post'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 79183940669441536461919878156064531439, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'post'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Position management', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'post'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 53236437106235400629958408839081204627, 'dept', 'business', '部门管理', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'dept'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 74547394825873790363441458693196135971, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'dept'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '部门管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'dept'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 49181948584656330494233974349723882872, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'dept'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Department management', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'dept'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 52086064361736376321748891364921827413, 'role', 'business', '角色管理', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'role'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 84244137938378842129916724241046534416, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '角色管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 62713344888206655775283794289242582059, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Role management', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 61103111769792773354855772116886589646, 'dict', 'business', '字典管理', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'dict'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 69717465590424131464624028188710162498, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'dict'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '字典管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'dict'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 43929531474712430316102818837012635829, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'dict'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Dictionary management', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'dict'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 58173507477158134183630515259110241266, 'config', 'business', '系统参数', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'config'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 64329716686623907963018788269906821729, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'config'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '系统参数', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'config'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 49835720892781777309301016419572421792, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'config'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'System configuration', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'config'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 42703714343376096822193040090371477332, 'dashboard', 'business', '首页工作台', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'dashboard'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 50773379168359413352756734704791927759, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'dashboard'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '首页工作台', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'dashboard'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 84872747181705733130359619804853993308, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'dashboard'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Dashboard', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'dashboard'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 81972740229938702409794470078186670277, 'formdesign', 'business', '表单定制', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'formdesign'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 52230267756891094134042401899728668897, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'formdesign'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '表单定制', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'formdesign'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 46558401313856913206774150977957785864, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'formdesign'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Form designer', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'formdesign'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 79568970399805240987856360697773183158, 'file', 'business', '文件管理', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'file'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 59869759623387440587801456609701385946, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'file'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '文件管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'file'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 75518097292098121351978478784185688538, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'file'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'File management', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'file'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 48189154513939266266109329435910621458, 'session', 'business', '会话管理', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'session'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 73499238212804515853901714578325041940, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'session'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '会话管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'session'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 50975104955137570179714647217000575286, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'session'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Session management', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'session'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 55072126171261924160315831852605300523, 'mail', 'business', '邮件与短信通知', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'mail'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 57149186082860898720415952369797015572, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'mail'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '邮件与短信通知', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'mail'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 59569327637309579813163802310166928242, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'mail'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Mail and SMS', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'mail'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 65913268250281419053375340489476389390, 'task', 'business', '任务调度', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'task'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 60733748385014573966062556050810374849, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'task'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '任务调度', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'task'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 77845527263561845832648219428409291661, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'task'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Task scheduling', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'task'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 61303529503591754161750776125012682221, 'job', 'business', '异步作业中心', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'job'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 49608040272167689331155623302272195597, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'job'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '异步作业中心', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'job'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 54616883677598273744903241347361835859, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'job'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Async job center', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'job'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 45977233708607188609926137032482823310, 'archive', 'business', '归档管理', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'archive'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 74724169661370339084672052698866198317, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '归档管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 49584526793671958738800929271065563257, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Archive management', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 62773123315871635721959776099516610792, 'i18n', 'business', '国际化管理', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'i18n'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 64114860844023356138390914253752262695, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'i18n'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '国际化管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'i18n'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 66984261225052989532426169098301430186, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'i18n'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Internationalization', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'i18n'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 61082842270864107110289542252597225063, 'sso', 'business', 'SSO 身份绑定', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'sso'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 50024166137929594586651612769892026303, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'sso'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', 'SSO 身份绑定', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'sso'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 63203469899928865256494665167814476844, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'sso'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'SSO binding', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'sso'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 69946580221117530379321896073263142516, 'recycle', 'business', '回收站', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'recycle'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 80934860251570525265991369101187479702, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'recycle'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '回收站', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'recycle'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 64634196257548536642597559808721523506, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'recycle'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Recycle bin', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'recycle'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 45477670391722499303965222788726092905, 'backup', 'business', '备份管理', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'backup'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 82400211525829892255184932431913065727, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'backup'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '备份管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'backup'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 84032379282199199973797450557943796975, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'backup'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Backup management', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'backup'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 42970063457354423763712076720690481039, 'ai', 'business', 'AI 助手与模型配置', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'ai'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 73181284090898932531715084224183809435, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'ai'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', 'AI 助手与模型配置', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'ai'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 69863783161504081769414912153037007105, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'ai'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'AI assistant', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'ai'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 68129518706980549222421988836495588557, 'open', 'business', '开放接口与网络回调', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'open'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 55116483347108391670474053615616524803, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '开放接口与网络回调', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 65350813602578723074214730417112786762, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Open API and webhooks', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 78659616205118407946136461081644835250, 'idp', 'business', '外部 IdP 配置', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'idp'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 55829709762097642256537968831187784235, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'idp'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '外部 IdP 配置', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'idp'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 70838714423684940331632580708893767967, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'idp'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Identity provider', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'idp'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 58166582299419715189737014883222667276, 'data', 'business', '敏感数据脱敏', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'data'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 83371835004528850596409929851716128143, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'data'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '敏感数据脱敏', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'data'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 56435280103604878631975332924859170290, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'data'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Data masking', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'data'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 81784048124384227124175053522571545950, 'wf', 'business', '工作流', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'wf'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 75206542357888061424157175164662571451, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '工作流', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 57425870196002785954610567660887854882, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Workflow', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 47681672959764871731232284449918950445, 'notice', 'business', '公告管理', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'notice'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 47218575797960760320895012578742668557, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'notice'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '公告管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'notice'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 77986894209246606640658843502775662978, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'notice'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Notice management', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'notice'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 46844520855473146880516364339200962444, 'help', 'business', '帮助中心', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'help'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 69953810466346137033235329075239918732, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'help'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '帮助中心', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'help'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 78530247665807422668169789991494490281, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'help'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Help center', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'help'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 77234078483241321882015590902685642160, 'pur', 'business', '采购管理', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'pur'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 47950905013103411468244578687697787754, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'pur'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '采购管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'pur'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 70154476369107822528083928366236387794, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'pur'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Purchasing', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'pur'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 79337022782468575850880053863040543776, 'pay', 'business', '收付款管理', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'pay'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 70046778056764030857850886530535551418, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'pay'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '收付款管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'pay'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 75061698932198309627348841510797537626, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'pay'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Payment', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'pay'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 82767699945449818990040960271509591103, 'notification', 'business', '通知中心', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'notification'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 65540573743231845617478724607754734362, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'notification'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '通知中心', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'notification'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 74762802952966696448486249447058780977, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'notification'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Notification center', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'notification'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 46064222116668080534907329020233696198, 'rpt', 'business', '报表与大屏', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'rpt'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 55951838073671987443093949213406220586, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'rpt'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '报表与大屏', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'rpt'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 50373504918489303704326599533414890029, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'rpt'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Reports', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'rpt'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 61743282242011062040509154678920622524, 'monitor', 'business', '系统监控', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'monitor'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 65482599145548723523517566538313018959, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'monitor'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '系统监控', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'monitor'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 44307311251441485151023531783145802224, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'monitor'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'System monitoring', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'monitor'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 66394711226271925651322697409534672549, 'log', 'business', '审计日志', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'log'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 73413541120891995712864047385011590613, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'log'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '审计日志', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'log'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 56028603983125345854176261730055587998, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'log'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Audit log', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'log'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 50085534523400435120197549903912992374, 'import', 'business', 'Excel 批量导入', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'import'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 81966490174742998357204886986880915534, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'import'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', 'Excel 批量导入', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'import'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 80746988043601635622683812570083589611, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'import'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Bulk import', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'import'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 63257194248007762429167134807989615784, 'export', 'business', '列表导出', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'export'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 83277322230010615786821563252769003001, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'export'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '列表导出', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'export'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 58989629190337850173717628273659418361, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'export'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Export', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'export'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 59256670665892327412057381944410269896, 'query', 'business', '列表查询方案管理', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'query'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 65631828629465726789226787482993330522, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '列表查询方案管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 79591069828492095838880561634606801548, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Query scheme', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 79012928943245745519288890624912308000, 'capability-grant', 'business', '能力分配授权', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business" WHERE "code" IS NOT DISTINCT FROM 'capability-grant'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 66346556561923933673644265734293592399, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'capability-grant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '能力分配授权', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'capability-grant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_business_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 57070348015163935718052760582947861039, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'capability-grant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Capability grant', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_business_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'capability-grant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 61717171734210109952810759283474868772, 'query', 'action', '查询', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'query'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 63193487912962334185775587282001634711, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '查询', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 79536322334717601128812398166423802057, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Query', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 49891533042641798825941404036195877160, 'manage', 'action', '管理（含查询与维护）', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'manage'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 74022165237076214984003611898746699973, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '管理（含查询与维护）', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 44346681829410220664426739118702816067, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Manage', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 83165337207847325063484305561364669050, 'create', 'action', '新建', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'create'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 54652037278256954279060639370564136311, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '新建', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 75290645398074333295641813688300267701, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Create', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 49003645420820517261815561878951945719, 'update', 'action', '修改', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'update'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 64054225394118483178208731916703990235, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '修改', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 61346833929064965138242427643551741489, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Update', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 55809695209973493445973187452945511630, 'delete', 'action', '删除', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'delete'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 71423187421756771894650150390017623085, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '删除', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 62922808666359285468446104810395889633, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Delete', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 47629002149298733546874503438156998069, 'generate', 'action', '批量生成', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'generate'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 76191597008425682202412542201647347137, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'generate'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '批量生成', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'generate'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 83336321683783544066822465746215645667, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'generate'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Generate', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'generate'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 77269704352540088293197836533228774433, 'lock', 'action', '账号锁定', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'lock'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 61508490079704323292393486015812850597, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'lock'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '账号锁定', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'lock'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 50168334279864586820544837795391019578, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'lock'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Lock account', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'lock'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 45883858775580230385874317599641665049, 'unlock', 'action', '账号解锁', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'unlock'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 75461668641990873845517440895336667154, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'unlock'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '账号解锁', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'unlock'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 50576417217314404477920475144540803802, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'unlock'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Unlock account', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'unlock'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 67613184195075669899734399793642876382, 'reset_pwd', 'action', '重置密码', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'reset_pwd'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 57599890792974480128269056070814983549, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'reset_pwd'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '重置密码', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'reset_pwd'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 46029425955393523531788233624939579523, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'reset_pwd'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Reset password', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'reset_pwd'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 50477945736702230273580000302374927045, 'assign_role', 'action', '分配角色', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'assign_role'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 55574678539237543431302039808078920970, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'assign_role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '分配角色', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'assign_role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 55941042681759764084459504109062846978, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'assign_role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Assign role', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'assign_role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 50597261077027851897423697002722665003, 'grant', 'action', '授权/分配', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'grant'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 55396843989345997572510836379191599131, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'grant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '授权/分配', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'grant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 77179591721479003993388676881849426491, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'grant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Grant', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'grant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 54798883798687301901036719379895656033, 'quota', 'action', '租户配额配置', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'quota'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 83547087595826768274708982305775991240, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'quota'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '租户配额配置', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'quota'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 84267197442054465730224088020792345603, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'quota'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Quota', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'quota'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 59967309182481372654797359867286914917, 'kick', 'action', '强制踢出', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'kick'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 47233220361211482520117773057281962921, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'kick'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '强制踢出', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'kick'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 45967460769397926855727110363034937745, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'kick'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Kick', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'kick'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 72749567620639628513403525315999004990, 'query-scheme', 'action', '高级查询方案管理', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'query-scheme'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 73836689447791612904459185794505188459, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query-scheme'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '高级查询方案管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query-scheme'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 64740264970881829971821002406282946420, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query-scheme'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Query scheme', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query-scheme'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 81764668606901751044425111483768600943, 'trigger', 'action', '手动触发', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'trigger'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 75728153197901812168690298172933113908, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'trigger'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '手动触发', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'trigger'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 81384291665465739091346546875553265275, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'trigger'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Trigger', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'trigger'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 57537787833869366322538250610449376658, 'upload', 'action', '上传', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'upload'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 56700381209884138308838641752582913804, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'upload'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '上传', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'upload'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 68900862178826372976555123529955533069, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'upload'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Upload', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'upload'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 70803426616666200775443867886864498698, 'download', 'action', '下载', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'download'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 76364968993179607626575671140980748671, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'download'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '下载', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'download'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 66880406691399268601746458107315981486, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'download'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Download', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'download'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 68488535820078665527272602982576273701, 'view', 'action', '查看', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'view'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 81852768321068456355566819794956110737, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'view'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '查看', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'view'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 59221118533593773375556321023713311993, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'view'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'View', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'view'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 70413477099886048314026443983247343649, 'cache', 'action', '缓存清理与热数据刷新', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'cache'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 83034867529790264560846820585069802925, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'cache'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '缓存清理与热数据刷新', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'cache'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 65267093447073930985800137490819105170, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'cache'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Cache', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'cache'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 80749172495781317128339217686349896240, 'design', 'action', '设计', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'design'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 52421942386513081918862700949030277871, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'design'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '设计', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'design'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 58415450698530679462476163509757308943, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'design'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Design', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'design'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 47187515563127754643172684502176419111, 'approve', 'action', '审批（同意/驳回/撤回）', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'approve'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 42719345438638463395633136334459537978, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'approve'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '审批（同意/驳回/撤回）', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'approve'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 48913411180738654468736594253538523897, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'approve'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Approve', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'approve'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 65508865797479735820690624232687222000, 'define', 'action', '流程定义与版本管理', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'define'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 76158946705559694698726899416943210075, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'define'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '流程定义与版本管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'define'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 60025821581635594036354961051674298649, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'define'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Define', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'define'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 65840007326149993242593447623426857651, 'send', 'action', '发送', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'send'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 81266938618066217230684559548753762799, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'send'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '发送', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'send'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 72079193474631179905350428416425638783, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'send'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Send', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'send'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 58544171607605786164847333179637226484, 'bind', 'action', 'SSO 身份绑定查看/管理', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'bind'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 84473104933462610767015811980326799172, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'bind'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', 'SSO 身份绑定查看/管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'bind'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 62990559666012256031468999009329199091, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'bind'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Bind', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'bind'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 62647434983603167222493116735602831830, 'restore', 'action', '回收站恢复', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'restore'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 46803645839855163438611467642771459536, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'restore'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '回收站恢复', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'restore'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 73583168598974497157662798385816395761, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'restore'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Restore', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'restore'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 74980402146962723332303921640830319604, 'chat', 'action', 'AI 对话', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'chat'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 81476452094622622369448262317465892143, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'chat'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', 'AI 对话', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'chat'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 68643535815875430867719017730380945901, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'chat'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Chat', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'chat'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 50900081621781843896078553914079266781, 'plain', 'action', '敏感字段明文查看', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'plain'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 82651471227899775090295032433716778931, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'plain'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '敏感字段明文查看', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'plain'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 79106433502743077692452089405268796531, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'plain'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Plain text', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'plain'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 59976702344531741368711177359139528550, 'scheme', 'action', '列表查询方案管理', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'scheme'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 70057785290587206513467569789886308537, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'scheme'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '列表查询方案管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'scheme'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 71536156017512799549719123216621345975, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'scheme'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Scheme', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'scheme'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 78065122027216576127152820074301612850, 'call', 'action', '以第三方身份调用', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'call'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 71242701953953087851222946471608808423, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'call'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '以第三方身份调用', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'call'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 82144245786673106568389314384275353144, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'call'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Call', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'call'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 54934755587652273706942955642059187619, 'execute', 'action', '执行导入', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'execute'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 73305548968379803149929894045385185249, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'execute'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '执行导入', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'execute'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 64527789121450765354378921229329380989, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'execute'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Execute', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'execute'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 55642266763629098588188632739724181718, 'refund', 'action', '退款', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'refund'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 43719579967788221355243929128193489348, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'refund'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '退款', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'refund'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 64858593537193067779672874358603354867, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'refund'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Refund', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'refund'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 45157331334867407665887257212279830652, 'package', 'action', '产品帮助包装载与卸载', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'package'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 56404994443758085781139964442337950965, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'package'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '产品帮助包装载与卸载', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'package'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 57578075271632574681685075508585902361, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'package'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Package', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'package'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 80590663193181625997595429969850916709, 'destroy', 'action', '合规销毁', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'destroy'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 77233175866017808914623915358919424801, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'destroy'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '合规销毁', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'destroy'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 47102607768765004776176778493018617167, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'destroy'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Destroy', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'destroy'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 69297796910141923290294700248101197443, 'publish', 'action', '发布', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'publish'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 84680605373917354672764759906473897662, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'publish'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '发布', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'publish'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 70456952021362760743031060483621490155, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'publish'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Publish', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'publish'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 74549448198041124073622136229380000999, 'consume', 'action', '消费', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'consume'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 43809048057823790434003945208354404942, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'consume'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '消费', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'consume'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 73681854174606947048315252086227582453, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'consume'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Consume', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'consume'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action" ("id", "code", "form_key", "name", "status", "created_at", "updated_at", "version")
SELECT 44149943504852336980423407964490454677, 'rpc', 'action', '远程调用', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action" WHERE "code" IS NOT DISTINCT FROM 'rpc'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 72272568513678522419572914599770539239, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'rpc'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '远程调用', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'rpc'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_action_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 84958997831649615966454947629243283404, (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'rpc'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'RPC', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_action_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'rpc'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 73287909903882160172890100498768391848, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'sys'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'sys'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 44784257901651453910752233911169146472, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'sys'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'sys'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 49352938899464353114866529029280451122, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 47551723511321572470363825210167091062, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 62877470777483047373915691332724795544, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 49665649199520180484946732007431005241, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 68847035861315179095908372442649047529, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 72035651411389448006244784729302764592, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 43861130499427915272892840939464000494, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 83638666043822122605244491597267402678, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 43835173814767260216477053240086751893, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 61316128077614141938892396228095350704, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 59327829152415685984324658560748698098, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 78977923937166311268047625558871379910, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 57368091204810858134401198408514355624, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 44003529213219330336324500964588970383, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 42651464173880708468176562945160565309, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 57529521637384335914894934079592710113, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 84676604124017669016348632274771683613, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 47700098059999578361253253924935666916, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 73449366784121120086365487970513955151, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 64474061902777998632688669657994674979, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 72017217016311229740778556390924549269, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 83737682652134264129715083036864075200, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 73196208473096854324872971640103766695, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 61413436206185042693032831048146887978, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 74062236036462151933882877170815612385, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 61486865918370406485719606949050729469, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 51823741169147631319252307752033751731, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 46589813562190115043053766756172885514, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 44946163349744229141209918827576058399, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'generate'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'generate'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 61055916966368127485482336848094968314, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 52068379084541760583589703053131367026, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 53281958022524588795493079685631555503, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 43584102940588533880959837418765015909, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 47897690726763748022142093550100210056, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'lock'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'lock'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 61418887934432461963804314265986964276, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'unlock'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'unlock'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 72606519697708404197190474745730226908, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'reset_pwd'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'reset_pwd'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 43534493387018256447649096682280576215, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'assign_role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'assign_role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 74444705406200757210907431131771904197, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user-extension'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user-extension'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 60009033119157348653008896211395669308, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user-extension'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user-extension'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 77167320084585988259911301116830396198, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 67111811799931346436718133020527806349, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 67675885025501723877137428644034849752, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 77894843863104828415320299507594484002, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 59921032112177844795447308091314159601, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'grant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'grant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 64130531468224930289874289488619861412, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 60069692244378286885690972256082893919, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 52939099888301516240224945153273758831, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 72103009198766596355237928598715670415, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 81435743036076465374097530681395826460, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'quota'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'quota'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 44077175885613302312576465503352505948, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'session'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'session'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 74453535407332256386617556284822340821, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'session'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'kick'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'session'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'kick'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 66959067721023295076013729205286568246, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'dict'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'dict'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 66615925752657771178589708915520710576, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'dict'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'dict'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 56099295710376667531644257935356160723, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'dict'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query-scheme'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'dict'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query-scheme'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 72023498142592423778133752270363917799, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'task'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'task'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 79976272157291316764720098816228862146, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'task'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'task'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 69516742734371113815883547465036061849, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'task'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'trigger'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'task'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'trigger'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 68370253075826836102014087921425751758, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'job'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'job'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 62501365244560968194014828310140758482, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'job'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'job'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 81698493808341136276944464906797292215, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'file'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'file'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 63785900613981623590793424982669684200, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'file'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'file'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 71881985672570787539032772585569357414, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'file'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'upload'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'file'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'upload'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 46695070292035716763165251964855209451, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'file'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'download'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'file'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'download'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 58643950770113013469714551478908091679, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'file'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'file'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 75434481419882834090949209563826342097, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'monitor'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'view'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'monitor'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'view'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 63051804213662758197608275795252208373, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'monitor'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'cache'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'monitor'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'cache'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 77212713310973515778018328423672992971, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'rpt'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'rpt'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 58262892405398279934953821717833611286, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'rpt'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'view'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'rpt'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'view'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 76999230423827626930240133168578087727, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'rpt'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'design'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'rpt'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'design'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 62533728464938294729784369205680895940, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 71278014169574316658530308089781629397, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'approve'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'approve'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 64143532200886073128225841053296119393, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'define'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'define'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 50511688776339317337627768387766257375, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 81941988959718768180357342375177769234, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'mail'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'mail'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 67885336884400663822754235945442421020, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'mail'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'send'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'mail'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'send'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 50082207163072760066956393302840800796, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'sso'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'sso'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 55341250191277590265615148054120983417, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'sso'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'bind'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'sso'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'bind'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 58714376326289968788428844480347979118, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'recycle'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'recycle'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 64796993813825578070532130612083520178, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'recycle'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'restore'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'recycle'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'restore'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 71664848052047365435312088355009755387, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'ai'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'ai'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 53155588860604995742990429311338434457, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'ai'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'chat'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'ai'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'chat'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 81942926342079747878407522974762637239, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'ai'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'ai'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 64138083954416515059343964772952801965, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'data'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'plain'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'data'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'plain'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 45851973284091184856085257905525936405, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 75146638212383606815575723574185221042, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'scheme'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'scheme'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 76770972513971023673584303057203917599, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 56517514659308331165637409197034680893, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'view'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'view'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 62297177868039803874701892434598601318, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'call'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'call'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 46169745368045250879621264137082043592, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 79374758166885694551127308273384713592, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'import'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'import'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 79828613888005449303886943232632702345, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'import'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'execute'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'import'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'execute'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 55178607186242006354736408062761055371, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'export'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'export'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 54520486281276618671218000645194826884, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'pay'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'refund'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'pay'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'refund'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 56238348142462878927913810596056109191, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'log'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'log'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 43102633274477082715071099600091665671, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'notice'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'notice'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 84294491943334314543308829911748898252, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'notice'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'notice'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 69856162863311329094959640742202201331, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'notice'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'notice'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 49716332506900568787697985663177506732, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'notice'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'notice'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 43780548875335197727605140485438134997, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'help'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'help'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 44827093974132415150627335893524947853, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'help'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'help'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 46482379977177265189892047569028010610, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'help'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'package'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'help'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'package'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 72470952869007283410305825336059758330, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'notification'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'notification'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 73455660626749934540184550131027719118, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'notification'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'notification'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 73915382877705008899864827604825937675, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'notification'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'notification'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 49223288143225613952642854375413746282, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'config'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'config'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 51391321270117908619685949019709392400, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'config'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'config'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 55608179666240199820787758452789560603, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'dashboard'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'dashboard'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 81433108232343956942102135561740037185, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'dashboard'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'dashboard'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 46077791939303211958939414461273140973, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'formdesign'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'formdesign'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 57372930963777196350020340679061144681, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'formdesign'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'formdesign'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 64108390994505085595236663674854890016, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'i18n'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'i18n'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 79979598418173309524249477239510543389, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'i18n'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'i18n'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 56597943226411850287132090333781132822, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 76407900710795174554727927545932427928, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 71248683406327124327802822968534688157, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'trigger'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'trigger'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 84437237623988185752591712365944767116, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'destroy'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'destroy'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 75488398241513834245143512434524102709, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'backup'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'backup'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 43564253650716018281732512774498463073, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'backup'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'backup'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 68484132980553631910343222370361281145, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'backup'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'trigger'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'backup'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'trigger'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 57364134505824500631898194186031256342, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'post'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'post'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 65584060761293306396586511563984817012, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'dept'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'dept'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 62153445307089697745308488095752026721, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'idp'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'idp'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 60137296908473230179706936905528288579, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'pur'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'pur'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 51511430662971344962146860974506385312, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'capability-grant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'capability-grant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_permission" ("id", "business_id", "action_id", "status", "created_at", "updated_at", "version")
SELECT 61062787630010784628936588582548791288, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'capability-grant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_permission" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'capability-grant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu" ("id", "path", "parent_id", "name", "icon", "sort", "hidden", "status", "created_at", "updated_at", "version")
SELECT 57531984943226554042124622590335109327, '/sys', 0, '系统管理', 'el:setting', 10, FALSE, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu" WHERE "path" IS NOT DISTINCT FROM '/sys'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 70771401521709384205064333952930706160, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '系统管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 73108992966805714707876897295245430626, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'System', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu" ("id", "path", "parent_id", "name", "component", "icon", "sort", "hidden", "status", "help_key", "created_at", "updated_at", "version")
SELECT 71818293909358884958121790852848790557, '/sys/users', (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '用户管理', 'sys/users', 'el:user', 1, FALSE, 'enabled', 'platform:users:::', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu" WHERE "path" IS NOT DISTINCT FROM '/sys/users'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 51589741496280242464698734499836202092, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/users'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '用户管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/users'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 53722898402406120572102412536155681083, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/users'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Users', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/users'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu" ("id", "path", "parent_id", "name", "component", "icon", "sort", "hidden", "status", "help_key", "created_at", "updated_at", "version")
SELECT 45654941592829249097632827800658882455, '/sys/roles', (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '角色管理', 'sys/roles', 'el:key', 2, FALSE, 'enabled', 'platform:roles:::', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu" WHERE "path" IS NOT DISTINCT FROM '/sys/roles'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 77636989161342941657358911425853044660, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/roles'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '角色管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/roles'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 79710781238129778061941585205711366546, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/roles'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Roles', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/roles'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu" ("id", "path", "parent_id", "name", "component", "icon", "sort", "hidden", "status", "help_key", "created_at", "updated_at", "version")
SELECT 67931693888566105456446532995980515445, '/sys/account-locks', (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '账号锁定', 'sys/account-locks', 'el:lock', 3, FALSE, 'enabled', 'platform:account_locks:::', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu" WHERE "path" IS NOT DISTINCT FROM '/sys/account-locks'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 80355463290600439418794483107555104948, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/account-locks'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '账号锁定', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/account-locks'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 82724054613169618490868810559073521667, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/account-locks'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Account locks', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/account-locks'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu" ("id", "path", "parent_id", "name", "component", "icon", "sort", "hidden", "status", "help_key", "created_at", "updated_at", "version")
SELECT 78485922966512952238190696835522625616, '/sys/menus', (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '菜单管理', 'sys/menus', 'el:menu', 4, FALSE, 'enabled', 'platform:menus:::', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu" WHERE "path" IS NOT DISTINCT FROM '/sys/menus'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 57937615343861526624777895703081271022, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/menus'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '菜单管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/menus'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 68069021420538115737796617969674609960, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/menus'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Menus', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/menus'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu" ("id", "path", "parent_id", "name", "component", "icon", "sort", "hidden", "status", "help_key", "created_at", "updated_at", "version")
SELECT 78992858864996446298385146340450560651, '/sys/forms', (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '表单管理', 'sys/forms', 'el:document', 5, FALSE, 'enabled', 'platform:forms:::', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu" WHERE "path" IS NOT DISTINCT FROM '/sys/forms'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 46068774398183955229467723526647692447, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/forms'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '表单管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/forms'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 67047041176456104182549232607594717444, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/forms'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Forms', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/forms'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu" ("id", "path", "parent_id", "name", "component", "icon", "sort", "hidden", "status", "help_key", "created_at", "updated_at", "version")
SELECT 59063376775135752841035099966443971560, '/sys/businesses', (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '业务权限管理', 'sys/businesses', 'el:list', 6, FALSE, 'enabled', 'platform:businesses:::', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu" WHERE "path" IS NOT DISTINCT FROM '/sys/businesses'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 61867842375587820966102656077434067286, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/businesses'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '业务权限管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/businesses'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 63414811753021989618723894756246682690, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/businesses'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Business permissions', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/businesses'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu" ("id", "path", "parent_id", "name", "component", "icon", "sort", "hidden", "status", "help_key", "created_at", "updated_at", "version")
SELECT 43997563953751032072964788667714754066, '/sys/actions', (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '动作权限管理', 'sys/actions', 'el:operation', 7, FALSE, 'enabled', 'platform:actions:::', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu" WHERE "path" IS NOT DISTINCT FROM '/sys/actions'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 46711280973698354468741787206208111483, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/actions'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '动作权限管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/actions'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 49052897320217224352576915214952838504, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/actions'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Action permissions', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/actions'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu" ("id", "path", "parent_id", "name", "component", "icon", "sort", "hidden", "status", "help_key", "created_at", "updated_at", "version")
SELECT 82016823737573124790075438060718421680, '/sys/permissions', (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '权限码管理', 'sys/permissions', 'el:key', 8, FALSE, 'enabled', 'platform:permissions:::', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu" WHERE "path" IS NOT DISTINCT FROM '/sys/permissions'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 68167469530889349147990991272314590677, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/permissions'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '权限码管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/permissions'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 80779430425544650013633600946655175462, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/permissions'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Permission codes', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/permissions'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu" ("id", "path", "parent_id", "name", "component", "icon", "sort", "hidden", "status", "help_key", "created_at", "updated_at", "version")
SELECT 47029959424569684867232592368689603696, '/sys/icons', (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '自定义图标', 'sys/icons', 'el:picture', 9, FALSE, 'enabled', 'platform:icons:::', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu" WHERE "path" IS NOT DISTINCT FROM '/sys/icons'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 56196782850561352457446169507212951075, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/icons'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '自定义图标', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/icons'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 73234570681237483195558465933226320099, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/icons'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Custom icons', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/icons'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu" ("id", "path", "parent_id", "name", "icon", "sort", "hidden", "status", "created_at", "updated_at", "version")
SELECT 84026921479171184027295958386333389467, '/platform', 0, '平台管理', 'el:platform', 20, FALSE, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu" WHERE "path" IS NOT DISTINCT FROM '/platform'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 49258248544819884548154768556148092910, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '平台管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 63672664839515004931929927405356121570, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Platform', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu" ("id", "path", "parent_id", "name", "component", "icon", "sort", "hidden", "status", "help_key", "created_at", "updated_at", "version")
SELECT 60146818005902142640331269867017740099, '/platform/tenants', (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '租户管理', 'platform/tenants', 'el:office-building', 1, FALSE, 'enabled', 'platform:tenants:::', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu" WHERE "path" IS NOT DISTINCT FROM '/platform/tenants'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 52977431447785573946603831678312374353, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/tenants'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '租户管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/tenants'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 73580180955670455028447265768953474654, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/tenants'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Tenants', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/tenants'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu" ("id", "path", "parent_id", "name", "icon", "sort", "hidden", "status", "created_at", "updated_at", "version")
SELECT 76590833364723782272444557701102482873, '/monitor', 0, '系统监控', 'el:monitor', 30, FALSE, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu" WHERE "path" IS NOT DISTINCT FROM '/monitor'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 78049672652427786152708099066081626982, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '系统监控', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 71963698480405314640300205899783860426, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Monitoring', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu" ("id", "path", "parent_id", "name", "component", "icon", "sort", "hidden", "status", "help_key", "created_at", "updated_at", "version")
SELECT 49418579277309234284839228241292033438, '/monitor/sessions', (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '会话管理', 'monitor/sessions', 'el:connection', 1, FALSE, 'enabled', 'platform:sessions:::', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu" WHERE "path" IS NOT DISTINCT FROM '/monitor/sessions'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 68055354464938970559741654938065510754, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/sessions'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '会话管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/sessions'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 78642979622204342614334864405880753086, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/sessions'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Sessions', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/sessions'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu" ("id", "path", "parent_id", "name", "component", "icon", "sort", "hidden", "status", "help_key", "created_at", "updated_at", "version")
SELECT 79488923593114455645785575892082587540, '/monitor/operation-logs', (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '操作日志', 'monitor/operation-logs', 'el:document', 2, FALSE, 'enabled', 'platform:operation_logs:::', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu" WHERE "path" IS NOT DISTINCT FROM '/monitor/operation-logs'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 78755030381583248431543063986452101704, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/operation-logs'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '操作日志', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/operation-logs'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 63371751049532793553376120240177714984, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/operation-logs'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Operation logs', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/operation-logs'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu" ("id", "path", "parent_id", "name", "component", "icon", "sort", "hidden", "status", "help_key", "created_at", "updated_at", "version")
SELECT 65301407389072103007355141004534830745, '/monitor/login-logs', (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '登录日志', 'monitor/login-logs', 'el:key', 3, FALSE, 'enabled', 'platform:login_logs:::', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu" WHERE "path" IS NOT DISTINCT FROM '/monitor/login-logs'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 44386516546519149307405625683731711943, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/login-logs'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '登录日志', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/login-logs'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 67664300476039767052293071074518735970, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/login-logs'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Login logs', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/login-logs'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu" ("id", "path", "parent_id", "name", "component", "icon", "sort", "hidden", "status", "help_key", "created_at", "updated_at", "version")
SELECT 69817306682975535486000344136949211033, '/monitor/data-changes', (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '数据变更审计', 'monitor/data-changes', 'el:histogram', 4, FALSE, 'enabled', 'platform:data_changes:::', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu" WHERE "path" IS NOT DISTINCT FROM '/monitor/data-changes'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 46123210932781692697203533396286189620, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/data-changes'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '数据变更审计', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/data-changes'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 70815326299879338795761840199468505172, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/data-changes'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Data change audit', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/data-changes'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu" ("id", "path", "parent_id", "name", "component", "icon", "sort", "hidden", "status", "help_key", "created_at", "updated_at", "version")
SELECT 64841797016328527578271548157217061401, '/platform/archive-policies', (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '归档策略', 'platform/archive-policies', 'el:box', 2, FALSE, 'enabled', 'platform:archive_policies:::', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu" WHERE "path" IS NOT DISTINCT FROM '/platform/archive-policies'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 64880957649562738739442267502145163280, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/archive-policies'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '归档策略', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/archive-policies'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 59123764171249911074668468947905991109, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/archive-policies'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Archive policies', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/archive-policies'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu" ("id", "path", "parent_id", "name", "component", "icon", "sort", "hidden", "status", "help_key", "created_at", "updated_at", "version")
SELECT 46687468527107519810199963015933824757, '/platform/archive-logs', (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '归档执行记录', 'platform/archive-logs', 'el:document', 3, FALSE, 'enabled', 'platform:archive_logs:::', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu" WHERE "path" IS NOT DISTINCT FROM '/platform/archive-logs'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 65591294502474119312228300296067737726, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/archive-logs'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '归档执行记录', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/archive-logs'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 55249212139483684248021736134928398949, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/archive-logs'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Archive logs', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/archive-logs'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu" ("id", "path", "parent_id", "name", "component", "icon", "sort", "hidden", "status", "help_key", "created_at", "updated_at", "version")
SELECT 53197498511960338353077321016272002275, '/platform/archive-data', (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '归档数据查询', 'platform/archive-data', 'el:search', 4, FALSE, 'enabled', 'platform:archive_data:::', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu" WHERE "path" IS NOT DISTINCT FROM '/platform/archive-data'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 73365175822475669899835114318897681629, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/archive-data'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '归档数据查询', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/archive-data'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 45266838405460837809884312210328875337, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/archive-data'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Archive data', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/archive-data'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu" ("id", "path", "parent_id", "name", "component", "icon", "sort", "hidden", "status", "help_key", "created_at", "updated_at", "version")
SELECT 48788647989269922336811154068987971441, '/platform/recycle', (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '回收站', 'platform/recycle', 'el:delete', 5, FALSE, 'enabled', 'platform:recycle:::', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu" WHERE "path" IS NOT DISTINCT FROM '/platform/recycle'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 62781345317740280974930459555966047803, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/recycle'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '回收站', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/recycle'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 77017799733664103501140853963643246016, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/recycle'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Recycle bin', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/recycle'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu" ("id", "path", "parent_id", "name", "icon", "sort", "hidden", "status", "created_at", "updated_at", "version")
SELECT 62883788719085559206609043238526570653, '/wf', 0, '工作流', 'el:connection', 15, FALSE, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu" WHERE "path" IS NOT DISTINCT FROM '/wf'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 80394383236745432387744484495256205317, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '工作流', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 67215604262321143008175629964999774203, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Workflow', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu" ("id", "path", "parent_id", "name", "component", "icon", "sort", "hidden", "status", "help_key", "created_at", "updated_at", "version")
SELECT 46252164152599836513887544610954759174, '/wf/processes', (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '流程建模', 'wf/processes', 'el:edit', 1, FALSE, 'enabled', 'platform:wf_processes:::', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu" WHERE "path" IS NOT DISTINCT FROM '/wf/processes'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 78553815396973345827286564598444411429, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/wf/processes'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '流程建模', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/wf/processes'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 67364096308343848976487266529576009633, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/wf/processes'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Process modeling', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/wf/processes'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu" ("id", "path", "parent_id", "name", "component", "icon", "sort", "hidden", "status", "help_key", "created_at", "updated_at", "version")
SELECT 62932253447028108990236551171571771206, '/wf/instances', (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '流程实例', 'wf/instances', 'el:list', 2, FALSE, 'enabled', 'platform:wf_instances:::', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu" WHERE "path" IS NOT DISTINCT FROM '/wf/instances'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 43636543346273419703062508788488129828, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/wf/instances'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '流程实例', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/wf/instances'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 60520468341841710159729594337151550232, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/wf/instances'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Process instances', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/wf/instances'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu" ("id", "path", "parent_id", "name", "component", "icon", "sort", "hidden", "status", "help_key", "created_at", "updated_at", "version")
SELECT 68528379549480233218919727596961749804, '/wf/tasks', (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '我的待办/已办', 'wf/tasks', 'el:check', 3, FALSE, 'enabled', 'platform:wf_tasks:::', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu" WHERE "path" IS NOT DISTINCT FROM '/wf/tasks'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 61324177012293026451574414538223360196, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/wf/tasks'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '我的待办/已办', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/wf/tasks'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 80924619118307932734648576076308535334, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/wf/tasks'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'My tasks', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/wf/tasks'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu" ("id", "path", "parent_id", "name", "component", "icon", "sort", "hidden", "status", "help_key", "created_at", "updated_at", "version")
SELECT 76196032823479870266550400918573116778, '/wf/records', (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '审批记录', 'wf/records', 'el:document', 4, FALSE, 'enabled', 'platform:wf_records:::', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu" WHERE "path" IS NOT DISTINCT FROM '/wf/records'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 45652660993285823717769207845628441484, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/wf/records'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '审批记录', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/wf/records'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 79961167697005319654011162200238995679, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/wf/records'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Approval records', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/wf/records'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu" ("id", "path", "parent_id", "name", "icon", "sort", "hidden", "status", "created_at", "updated_at", "version")
SELECT 82699545511440710873597986503382504487, '/open', 0, '开放接口', 'el:connection', 16, FALSE, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu" WHERE "path" IS NOT DISTINCT FROM '/open'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 72610000210977555029236514658994318294, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '开放接口', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 76174518032685538718561890187255980287, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Open API', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu" ("id", "path", "parent_id", "name", "component", "icon", "sort", "hidden", "status", "help_key", "created_at", "updated_at", "version")
SELECT 47873408059355010249106591534244830095, '/open/clients', (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '开放接口管理', 'open/clients', 'el:key', 1, FALSE, 'enabled', 'platform:open_clients:::', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu" WHERE "path" IS NOT DISTINCT FROM '/open/clients'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 53292746015737815105654520720058704694, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/open/clients'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '开放接口管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/open/clients'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 54974781679301517352756705589178973831, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/open/clients'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Open API management', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/open/clients'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu" ("id", "path", "parent_id", "name", "component", "icon", "sort", "hidden", "status", "help_key", "created_at", "updated_at", "version")
SELECT 50459902488857611608277045134600118558, '/open/logs', (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '调用日志', 'open/logs', 'el:document', 2, FALSE, 'enabled', 'platform:open_logs:::', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu" WHERE "path" IS NOT DISTINCT FROM '/open/logs'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 74370671787284516666359947157130359428, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/open/logs'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '调用日志', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/open/logs'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 43955887491124878204089313478545673898, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/open/logs'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Call logs', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/open/logs'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu" ("id", "path", "parent_id", "name", "component", "icon", "sort", "hidden", "status", "help_key", "created_at", "updated_at", "version")
SELECT 48129712701266985730105216509724243871, '/open/webhooks', (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '网络回调管理', 'open/webhooks', 'el:bell', 3, FALSE, 'enabled', 'platform:open_webhooks:::', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu" WHERE "path" IS NOT DISTINCT FROM '/open/webhooks'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 76383722844154661617272527722887299244, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/open/webhooks'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '网络回调管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/open/webhooks'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 77388438288426063979679697682228375664, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/open/webhooks'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Webhook management', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/open/webhooks'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu" ("id", "path", "parent_id", "name", "component", "icon", "sort", "hidden", "status", "help_key", "created_at", "updated_at", "version")
SELECT 48385226371820405986325614898059874009, '/monitor/overview', (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '系统监控', 'monitor/overview', 'el:monitor', 5, FALSE, 'enabled', 'platform:monitor_overview:::', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu" WHERE "path" IS NOT DISTINCT FROM '/monitor/overview'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 74339717448118976916267386076932946939, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/overview'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '系统监控', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/overview'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 60838782650483386516115339643760340896, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/overview'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'System monitoring', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/overview'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu" ("id", "path", "parent_id", "name", "component", "icon", "sort", "hidden", "status", "help_key", "created_at", "updated_at", "version")
SELECT 68269771450195933024043852126003682132, '/monitor/cache', (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '缓存管理', 'monitor/cache', 'el:refresh', 6, FALSE, 'enabled', 'platform:monitor_cache:::', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu" WHERE "path" IS NOT DISTINCT FROM '/monitor/cache'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 56348325202519555425941298479654953790, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/cache'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '缓存管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/cache'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 53753674254869397039330570876118653148, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/cache'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Cache management', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/cache'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu" ("id", "path", "parent_id", "name", "component", "icon", "sort", "hidden", "status", "help_key", "created_at", "updated_at", "version")
SELECT 55381718736317161404838770090782516853, '/platform/backup', (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '备份管理', 'platform/backup', 'el:folder-opened', 6, FALSE, 'enabled', 'platform:backup:::', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu" WHERE "path" IS NOT DISTINCT FROM '/platform/backup'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 70458230545927582222616274480386749753, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/backup'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '备份管理', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/backup'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 42718861170712388924877728384548155353, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/backup'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Backup management', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/backup'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu" ("id", "path", "parent_id", "name", "component", "icon", "sort", "hidden", "status", "help_key", "created_at", "updated_at", "version")
SELECT 45439072404383635086406448966254339348, '/platform/tasks', (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '任务调度', 'platform/tasks', 'el:clock', 7, FALSE, 'enabled', 'platform:tasks:::', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu" WHERE "path" IS NOT DISTINCT FROM '/platform/tasks'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 63491828755230388096442375582014673572, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/tasks'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '任务调度', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/tasks'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 76658152022319910570222718558140048633, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/tasks'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Task scheduling', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/tasks'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_form" ("id", "business_id", "component", "status", "created_at", "updated_at", "version")
SELECT 57100836551603315964568083956827520412, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'sys/users', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_form" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_form" ("id", "menu_id", "form_id", "created_at", "updated_at", "version")
SELECT 49055240064902872503553013654148082539, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/users'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_form" WHERE "menu_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/users'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "form_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_form" ("id", "business_id", "component", "status", "created_at", "updated_at", "version")
SELECT 46795845002112118922876971650459011745, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'sys/roles', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_form" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_form" ("id", "menu_id", "form_id", "created_at", "updated_at", "version")
SELECT 82267226955077720944774938293693106323, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/roles'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_form" WHERE "menu_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/roles'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "form_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_form" ("id", "menu_id", "form_id", "created_at", "updated_at", "version")
SELECT 55708515160076166655922727550034374336, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/account-locks'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_form" WHERE "menu_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/account-locks'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "form_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_form" ("id", "business_id", "component", "status", "created_at", "updated_at", "version")
SELECT 44307144833514458129775314789179391873, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'sys/menus', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_form" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_form" ("id", "menu_id", "form_id", "created_at", "updated_at", "version")
SELECT 47401291834354830905731413802497433271, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/menus'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_form" WHERE "menu_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/menus'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "form_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_form" ("id", "business_id", "component", "status", "created_at", "updated_at", "version")
SELECT 71741990607826244669085874327378723955, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'sys/forms', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_form" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_form" ("id", "menu_id", "form_id", "created_at", "updated_at", "version")
SELECT 52425894803844544842624294428311007818, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/forms'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_form" WHERE "menu_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/forms'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "form_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_form" ("id", "business_id", "component", "status", "created_at", "updated_at", "version")
SELECT 68861361466697524774085438553808979571, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'sys/businesses', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_form" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_form" ("id", "menu_id", "form_id", "created_at", "updated_at", "version")
SELECT 67857433936010859726991213972877699351, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/businesses'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_form" WHERE "menu_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/businesses'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "form_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_form" ("id", "business_id", "component", "status", "created_at", "updated_at", "version")
SELECT 83485455615971145921774149122670215740, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'sys/actions', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_form" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_form" ("id", "menu_id", "form_id", "created_at", "updated_at", "version")
SELECT 60078716523107884121975046999504234563, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/actions'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_form" WHERE "menu_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/actions'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "form_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_form" ("id", "business_id", "component", "status", "created_at", "updated_at", "version")
SELECT 77622549963098602091276881037048789120, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'sys/permissions', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_form" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_form" ("id", "menu_id", "form_id", "created_at", "updated_at", "version")
SELECT 53680876962892659255654637133873460626, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/permissions'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_form" WHERE "menu_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/permissions'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "form_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_form" ("id", "business_id", "component", "status", "created_at", "updated_at", "version")
SELECT 83746495334478172745381883693484188107, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'sys/icons', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_form" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_form" ("id", "menu_id", "form_id", "created_at", "updated_at", "version")
SELECT 85052571398437316528571362724651254310, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/icons'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_form" WHERE "menu_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/sys/icons'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "form_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_form" ("id", "business_id", "component", "status", "created_at", "updated_at", "version")
SELECT 47698939952343321954609081278091698496, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'platform/tenants', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_form" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_form" ("id", "menu_id", "form_id", "created_at", "updated_at", "version")
SELECT 64082327766878423383890536330234707641, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/tenants'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_form" WHERE "menu_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/tenants'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "form_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_form" ("id", "business_id", "component", "status", "created_at", "updated_at", "version")
SELECT 67460599982790439665194353447710625747, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'session'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'monitor/sessions', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_form" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'session'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_form" ("id", "menu_id", "form_id", "created_at", "updated_at", "version")
SELECT 80729840809475306860571638115538853147, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/sessions'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'session'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_form" WHERE "menu_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/sessions'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "form_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'session'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_form" ("id", "business_id", "component", "status", "created_at", "updated_at", "version")
SELECT 44182060732375305431857767926398346311, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'log'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'monitor/operation-logs', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_form" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'log'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_form" ("id", "menu_id", "form_id", "created_at", "updated_at", "version")
SELECT 64932656087452688362692037208806259249, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/operation-logs'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'log'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_form" WHERE "menu_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/operation-logs'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "form_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'log'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_form" ("id", "menu_id", "form_id", "created_at", "updated_at", "version")
SELECT 54582134938949539452309267576626218221, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/login-logs'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'log'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_form" WHERE "menu_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/login-logs'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "form_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'log'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_form" ("id", "menu_id", "form_id", "created_at", "updated_at", "version")
SELECT 62393250214093148637153100782855459777, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/data-changes'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'log'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_form" WHERE "menu_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/data-changes'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "form_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'log'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_form" ("id", "business_id", "component", "status", "created_at", "updated_at", "version")
SELECT 52868190753058045655470176772140533545, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'platform/archive-policies', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_form" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_form" ("id", "menu_id", "form_id", "created_at", "updated_at", "version")
SELECT 63270698324200733593496993103787030523, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/archive-policies'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_form" WHERE "menu_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/archive-policies'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "form_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_form" ("id", "menu_id", "form_id", "created_at", "updated_at", "version")
SELECT 55035676858334510234138749194526068177, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/archive-logs'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_form" WHERE "menu_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/archive-logs'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "form_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_form" ("id", "menu_id", "form_id", "created_at", "updated_at", "version")
SELECT 64878305227037131219521135302119382219, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/archive-data'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_form" WHERE "menu_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/archive-data'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "form_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_form" ("id", "business_id", "component", "status", "created_at", "updated_at", "version")
SELECT 59420344418528725641520099868692277716, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'recycle'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'platform/recycle', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_form" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'recycle'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_form" ("id", "menu_id", "form_id", "created_at", "updated_at", "version")
SELECT 45098525890745490869936143600885917227, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/recycle'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'recycle'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_form" WHERE "menu_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/recycle'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "form_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'recycle'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_form" ("id", "business_id", "component", "status", "created_at", "updated_at", "version")
SELECT 62773682656566538045080634587155776306, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'wf/processes', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_form" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_form" ("id", "menu_id", "form_id", "created_at", "updated_at", "version")
SELECT 68952051444996191928523370776074735663, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/wf/processes'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_form" WHERE "menu_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/wf/processes'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "form_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_form" ("id", "menu_id", "form_id", "created_at", "updated_at", "version")
SELECT 59011759139664396881094044491774834822, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/wf/instances'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_form" WHERE "menu_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/wf/instances'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "form_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_form" ("id", "menu_id", "form_id", "created_at", "updated_at", "version")
SELECT 63411900762407665018589635011355328856, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/wf/tasks'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_form" WHERE "menu_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/wf/tasks'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "form_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_form" ("id", "menu_id", "form_id", "created_at", "updated_at", "version")
SELECT 79684214431213379736146806324552621490, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/wf/records'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_form" WHERE "menu_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/wf/records'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "form_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_form" ("id", "business_id", "component", "status", "created_at", "updated_at", "version")
SELECT 54608270805606835395303238302333324850, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'open/clients', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_form" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_form" ("id", "menu_id", "form_id", "created_at", "updated_at", "version")
SELECT 46033485830333280507994488160966626575, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/open/clients'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_form" WHERE "menu_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/open/clients'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "form_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_form" ("id", "menu_id", "form_id", "created_at", "updated_at", "version")
SELECT 62076289416676025831414924990764111664, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/open/logs'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_form" WHERE "menu_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/open/logs'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "form_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_form" ("id", "menu_id", "form_id", "created_at", "updated_at", "version")
SELECT 58290389020707687743981014668509779774, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/open/webhooks'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_form" WHERE "menu_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/open/webhooks'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "form_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_form" ("id", "business_id", "component", "status", "created_at", "updated_at", "version")
SELECT 52668357472080798785530766713141566225, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'monitor'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'monitor/overview', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_form" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'monitor'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_form" ("id", "business_id", "component", "status", "created_at", "updated_at", "version")
SELECT 50865213384449049256408889369153776269, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'backup'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'platform/backup', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_form" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'backup'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_form" ("id", "menu_id", "form_id", "created_at", "updated_at", "version")
SELECT 71181557292131938540383914661027944445, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/overview'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'monitor'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_form" WHERE "menu_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/overview'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "form_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'monitor'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_form" ("id", "menu_id", "form_id", "created_at", "updated_at", "version")
SELECT 84341867076626248146936243618482450904, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/cache'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'monitor'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_form" WHERE "menu_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/monitor/cache'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "form_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'monitor'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_form" ("id", "menu_id", "form_id", "created_at", "updated_at", "version")
SELECT 78916889115060146314878846130047686597, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/backup'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'backup'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_form" WHERE "menu_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/backup'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "form_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'backup'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_form" ("id", "business_id", "component", "status", "created_at", "updated_at", "version")
SELECT 66584355269060617147323716559786529539, (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'task'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'platform/tasks', 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_form" WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'task'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_menu_form" ("id", "menu_id", "form_id", "created_at", "updated_at", "version")
SELECT 50441382631744140590627188080962175341, (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/tasks'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'task'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_menu_form" WHERE "menu_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_menu"
 WHERE "path" IS NOT DISTINCT FROM '/platform/tasks'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "form_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'task'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 77545734292903385731633808938547256563, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '新增', 'toolbar', 1, 'enabled', 'platform:user:user::create', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 72541237420765662457088163228279840753, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '编辑', 'toolbar', 2, 'enabled', 'platform:user:user::update', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 81260779567917003556745035925075225581, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '删除', 'toolbar', 3, 'enabled', 'platform:user:user::delete', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 54524562108571799892148995264396965377, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'lock'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '锁定', 'interface', 4, 'enabled', 'platform:user:user::lock', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'lock'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 67053665359735357721473135026932909347, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'unlock'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '解锁', 'interface', 5, 'enabled', 'platform:user:user::unlock', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'unlock'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 65042897080490596720621586680240785059, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'reset_pwd'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '重置密码', 'interface', 6, 'enabled', 'platform:user:user::reset_pwd', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'reset_pwd'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 49454020123930889988007480347605572484, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'assign_role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '分配角色', 'interface', 7, 'enabled', 'platform:user:user::assign_role', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'assign_role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 70777339264434704133533322344745478078, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '新增', 'toolbar', 1, 'enabled', 'platform:role:role::create', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 64212983221290432563534929363583455919, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '编辑', 'toolbar', 2, 'enabled', 'platform:role:role::update', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 56927191072840773371901693671491323001, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '删除', 'toolbar', 3, 'enabled', 'platform:role:role::delete', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 57843182464961750747442930041648067844, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'grant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '授权', 'interface', 4, 'enabled', 'platform:role:role::grant', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'grant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 80021489030128316328278577699469685982, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '新增', 'toolbar', 1, 'enabled', 'platform:menu:menu::create', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 78962409971192572853190035928104265405, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '编辑', 'toolbar', 2, 'enabled', 'platform:menu:menu::update', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 65273715956310130133799743390769530159, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '删除', 'toolbar', 3, 'enabled', 'platform:menu:menu::delete', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 60516194328080897786945890216849568263, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '新增', 'toolbar', 1, 'enabled', 'platform:form:form::create', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 73812422721700738718842502369346170391, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '编辑', 'toolbar', 2, 'enabled', 'platform:form:form::update', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 45272937290896771473188564798131336318, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '删除', 'toolbar', 3, 'enabled', 'platform:form:form::delete', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 60594443860030440630796309533227118220, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '新增', 'toolbar', 1, 'enabled', 'platform:business:business::create', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 58032174739067541809224300494442523286, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '编辑', 'toolbar', 2, 'enabled', 'platform:business:business::update', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 53954510564739944145936727485483196256, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '删除', 'toolbar', 3, 'enabled', 'platform:business:business::delete', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 59626018713898885776526262772147989776, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '新增', 'toolbar', 1, 'enabled', 'platform:action:action::create', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 82830433134139072045887523271039394564, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '编辑', 'toolbar', 2, 'enabled', 'platform:action:action::update', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 66858641096760747868798178141970169673, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '删除', 'toolbar', 3, 'enabled', 'platform:action:action::delete', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 65169299760828689418914311042753396100, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '新增', 'toolbar', 1, 'enabled', 'platform:permission:permission::create', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 73805875947522378205552269471147048677, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '编辑', 'toolbar', 2, 'enabled', 'platform:permission:permission::update', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 59008789204267310847375053385229265513, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '删除', 'toolbar', 3, 'enabled', 'platform:permission:permission::delete', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 77570249936950226968415479752168269432, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'generate'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '补生成', 'toolbar', 4, 'enabled', 'platform:permission:permission::generate', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'generate'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 52092829572972708353492041167787689168, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '新增', 'toolbar', 1, 'enabled', 'platform:icon:icon::create', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 51800209779836488903102583548287197814, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '编辑', 'toolbar', 2, 'enabled', 'platform:icon:icon::update', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 78511694325019878847444844030293150754, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '删除', 'toolbar', 3, 'enabled', 'platform:icon:icon::delete', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'delete'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 53506373302705962336980697036307115649, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '开通', 'toolbar', 1, 'enabled', 'platform:tenant:tenant::create', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'create'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 48788142196122263421584595196807622325, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '编辑', 'toolbar', 2, 'enabled', 'platform:tenant:tenant::update', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'update'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 57941406037425692187431373651708389640, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '模块开关', 'toolbar', 3, 'enabled', 'platform:tenant:tenant::manage', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 55384502566196285635772696006736305035, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'quota'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '配额', 'interface', 4, 'enabled', 'platform:tenant:tenant::quota', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'quota'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 51709485992814435145546812992856161214, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'session'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'session'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'kick'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '强制踢出', 'toolbar', 1, 'enabled', 'platform:session:session::kick', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'session'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'session'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'kick'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 70882133588205570599741544964347620307, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'log'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'log'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '查询', 'toolbar', 1, 'enabled', 'platform:log:log::query', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'log'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'log'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "created_at", "updated_at", "version")
SELECT 49521160924239897120858968668745573223, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'log'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 0, '链校验', 'toolbar', 2, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'log'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM 0
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 70990124955988640308478100892405260305, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '查询', 'toolbar', 1, 'enabled', 'platform:archive:archive::query', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 44201049396430574340453529605271851896, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '新增', 'toolbar', 2, 'enabled', 'platform:archive:archive::manage', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 59894743129137708276387496547353162932, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'trigger'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '手动触发', 'interface', 5, 'enabled', 'platform:archive:archive::trigger', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'trigger'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 80086413597058024405047180906449061143, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'destroy'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '销毁', 'interface', 3, 'enabled', 'platform:archive:archive::destroy', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'archive'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'destroy'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 72928613265744764309235497215307809454, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'recycle'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'recycle'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '查询', 'toolbar', 1, 'enabled', 'platform:recycle:recycle::query', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'recycle'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'recycle'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 45543085329588736677742740721225932562, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'recycle'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'recycle'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'restore'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '恢复', 'toolbar', 2, 'enabled', 'platform:recycle:recycle::restore', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'recycle'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'recycle'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'restore'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 47014688026675351566516605956813188727, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'define'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '流程建模与发布', 'toolbar', 1, 'enabled', 'platform:wf:wf::define', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'define'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 47197225910885456053320888921002464633, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'approve'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '审批办理', 'interface', 2, 'enabled', 'platform:wf:wf::approve', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'approve'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 63150337841464653610271080480528600649, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '查询', 'toolbar', 3, 'enabled', 'platform:wf:wf::query', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 77074062269507729353267237436332536356, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '异常实例处置', 'interface', 4, 'enabled', 'platform:wf:wf::manage', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'wf'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 57608152375954513831695455213599323401, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'view'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '查询', 'toolbar', 1, 'enabled', 'platform:open:open::query', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'view'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 54764936918069380550820896313292199812, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '管理', 'toolbar', 2, 'enabled', 'platform:open:open::manage', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 63849154776563876407102088852227590337, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'call'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '调用', 'interface', 3, 'enabled', 'platform:open:open::call', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'open'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'call'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 63321729390356126845198644301314601020, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'monitor'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'monitor'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'view'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '查询', 'toolbar', 1, 'enabled', 'platform:monitor:monitor::view', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'monitor'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'monitor'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'view'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 55138250790422143566772295415676869497, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'monitor'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'monitor'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'cache'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '缓存管理', 'interface', 2, 'enabled', 'platform:monitor:monitor::cache', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'monitor'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'monitor'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'cache'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 71191971492868998465780287914546086867, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'backup'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'backup'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '查询', 'toolbar', 1, 'enabled', 'platform:backup:backup::query', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'backup'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'backup'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 75509119841058866498646648031216177012, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'backup'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'backup'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '配置', 'toolbar', 2, 'enabled', 'platform:backup:backup::manage', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'backup'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'backup'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 72820253041704563369534817369425987471, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'backup'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'backup'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'trigger'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '手动备份', 'interface', 3, 'enabled', 'platform:backup:backup::trigger', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'backup'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'backup'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'trigger'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 44805064759213712241974942923112487258, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'task'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'task'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '查询', 'toolbar', 1, 'enabled', 'platform:task:task::query', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'task'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'task'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'query'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 61049875505947321605476381739398846870, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'task'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'task'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '维护', 'toolbar', 2, 'enabled', 'platform:task:task::manage', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'task'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'task'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'manage'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_button" ("id", "mid", "permission_id", "name", "type", "sort", "status", "help_key", "created_at", "updated_at", "version")
SELECT 63889285938395422594051517432794636371, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'task'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'task'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'trigger'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), '手动触发', 'toolbar', 3, 'enabled', 'platform:task:task::trigger', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_button" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'task'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "permission_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_permission"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'task'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "action_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_action"
 WHERE "code" IS NOT DISTINCT FROM 'trigger'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field" ("id", "mid", "field_key", "name", "type", "sort", "status", "created_at", "updated_at", "version")
SELECT 43915688117896138227315085103579921582, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'username', '用户名', 'input', 1, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "field_key" IS NOT DISTINCT FROM 'username'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 57365532040801152552856777757794919081, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'username'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '用户名', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'username'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 50985368763271392037256172792512699456, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'username'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Username', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'username'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field" ("id", "mid", "field_key", "name", "type", "sort", "status", "created_at", "updated_at", "version")
SELECT 50203546260997104894815807481395273212, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'display_name', '姓名', 'input', 2, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "field_key" IS NOT DISTINCT FROM 'display_name'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 48028144970318253676955871198335362775, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'display_name'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '姓名', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'display_name'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 81016395725221194903884731263073529058, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'display_name'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Display name', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'display_name'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field" ("id", "mid", "field_key", "name", "type", "sort", "status", "created_at", "updated_at", "version")
SELECT 64628641799399855744881584876032115511, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'status', '状态', 'option', 3, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "field_key" IS NOT DISTINCT FROM 'status'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 77289412000733908267720937342708399787, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '状态', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 49958839832030975066800860777559967060, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Status', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field" ("id", "mid", "field_key", "name", "type", "sort", "status", "created_at", "updated_at", "version")
SELECT 83261635795722614017084757317791274100, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'code', '角色标识', 'input', 1, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "field_key" IS NOT DISTINCT FROM 'code'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 50762478306704750952426299636611562937, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'code'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '角色标识', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'code'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 70424797585269001327636803517086976925, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'code'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Role code', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'code'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field" ("id", "mid", "field_key", "name", "type", "sort", "status", "created_at", "updated_at", "version")
SELECT 59980604153831625099987580693910794423, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'name', '角色名', 'input', 2, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "field_key" IS NOT DISTINCT FROM 'name'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 76967658397361776378806148537394132721, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'name'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '角色名', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'name'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 69360376898431751817861995300735175049, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'name'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Role name', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'name'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field" ("id", "mid", "field_key", "name", "type", "sort", "status", "created_at", "updated_at", "version")
SELECT 64369532098138919565623321278203417434, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'status', '状态', 'option', 3, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "field_key" IS NOT DISTINCT FROM 'status'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 78990186379151922670909841926244498480, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '状态', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 43430606321493144509028130391441620089, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Status', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'role'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field" ("id", "mid", "field_key", "name", "type", "sort", "status", "created_at", "updated_at", "version")
SELECT 69880806151718865502579414181598956389, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'lock_type', '锁定类型', 'option', 2, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "field_key" IS NOT DISTINCT FROM 'lock_type'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 49722543607757320628209216406600019838, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'lock_type'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '锁定类型', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'lock_type'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 49230683842515163602312883585633876540, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'lock_type'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Lock type', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'user'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'lock_type'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field" ("id", "mid", "field_key", "name", "type", "sort", "status", "created_at", "updated_at", "version")
SELECT 55167089392983413936950945074475724892, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'name', '菜单名', 'input', 1, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "field_key" IS NOT DISTINCT FROM 'name'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 76607770679268254423776041137986512225, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'name'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '菜单名', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'name'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 43127532653698079911574559499552216973, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'name'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Menu name', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'name'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field" ("id", "mid", "field_key", "name", "type", "sort", "status", "created_at", "updated_at", "version")
SELECT 78489856705753282788216197957836657030, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'path', '路由路径', 'input', 2, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "field_key" IS NOT DISTINCT FROM 'path'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 65207971108930026868032820794457534621, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'path'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '路由路径', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'path'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 81883508617180754543200719440902406496, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'path'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Path', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'path'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field" ("id", "mid", "field_key", "name", "type", "sort", "status", "created_at", "updated_at", "version")
SELECT 84412212215808642547671486592429444166, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'icon', '图标', 'icon', 3, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "field_key" IS NOT DISTINCT FROM 'icon'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 67902958515223347946408109088917743291, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '图标', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 59479674768457252795980144350946478039, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Icon', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field" ("id", "mid", "field_key", "name", "type", "sort", "status", "created_at", "updated_at", "version")
SELECT 53190669619454338680229630534211070207, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'status', '状态', 'option', 4, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "field_key" IS NOT DISTINCT FROM 'status'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 57226460274252922694214458960227134014, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '状态', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 83057628701803168669969651862671278728, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Status', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'menu'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field" ("id", "mid", "field_key", "name", "type", "sort", "status", "created_at", "updated_at", "version")
SELECT 78438499954509322181285117833780773454, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'business_id', '所属业务', 'select', 1, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "field_key" IS NOT DISTINCT FROM 'business_id'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 45709577072565861660192485947299379591, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'business_id'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '所属业务', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'business_id'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 54681021658393874146752482986093988366, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'business_id'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Business', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'business_id'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field" ("id", "mid", "field_key", "name", "type", "sort", "status", "created_at", "updated_at", "version")
SELECT 52524614975612916249560844207912309158, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'component', '视图组件', 'input', 2, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "field_key" IS NOT DISTINCT FROM 'component'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 82536300459296203070979128666664889227, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'component'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '视图组件', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'component'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 54427035366020600792969714493708300502, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'component'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Component', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'component'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field" ("id", "mid", "field_key", "name", "type", "sort", "status", "created_at", "updated_at", "version")
SELECT 57809279011766684585654490507801296117, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'status', '状态', 'option', 3, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "field_key" IS NOT DISTINCT FROM 'status'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 75380414935598992243989027409373204414, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '状态', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 48514075975869202083077699579996360546, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Status', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'form'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field" ("id", "mid", "field_key", "name", "type", "sort", "status", "created_at", "updated_at", "version")
SELECT 47414957812245329031976522451118928524, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'code', '业务码', 'input', 1, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "field_key" IS NOT DISTINCT FROM 'code'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 71865171420207434944774534011469674523, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'code'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '业务码', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'code'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 61913367888782523601487262223444853973, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'code'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Business code', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'code'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field" ("id", "mid", "field_key", "name", "type", "sort", "status", "created_at", "updated_at", "version")
SELECT 70171266263439433763092392488007545573, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'name', '名称', 'input', 2, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "field_key" IS NOT DISTINCT FROM 'name'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 81345585169422345885686722624125201617, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'name'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '名称', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'name'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 54046013321796490420717612247188125054, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'name'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Name', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'name'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field" ("id", "mid", "field_key", "name", "type", "sort", "status", "created_at", "updated_at", "version")
SELECT 54099869481584359712045093522946606458, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'status', '状态', 'option', 3, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "field_key" IS NOT DISTINCT FROM 'status'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 54518505003824522300562992163345339531, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '状态', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 61816156124422883343877258377708229596, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Status', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'business'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field" ("id", "mid", "field_key", "name", "type", "sort", "status", "created_at", "updated_at", "version")
SELECT 68537910737979793096978560446149757705, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'code', '动作码', 'input', 1, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "field_key" IS NOT DISTINCT FROM 'code'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 52011583780300675022049905247573105289, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'code'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '动作码', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'code'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 80374947834780896031159188579019136426, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'code'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Action code', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'code'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field" ("id", "mid", "field_key", "name", "type", "sort", "status", "created_at", "updated_at", "version")
SELECT 44296327530091130961020403756086991953, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'name', '名称', 'input', 2, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "field_key" IS NOT DISTINCT FROM 'name'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 55767117477727848197368706982477874698, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'name'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '名称', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'name'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 72757352333384524933195472025157074191, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'name'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Name', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'name'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field" ("id", "mid", "field_key", "name", "type", "sort", "status", "created_at", "updated_at", "version")
SELECT 82153386480794797478608443933704275994, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'status', '状态', 'option', 3, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "field_key" IS NOT DISTINCT FROM 'status'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 54346125070416899483626503378040545331, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '状态', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 74671299407897965425057442287128462098, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Status', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'action'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field" ("id", "mid", "field_key", "name", "type", "sort", "status", "created_at", "updated_at", "version")
SELECT 82338203288911074651960193185444587010, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'code', '权限码', 'input', 1, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "field_key" IS NOT DISTINCT FROM 'code'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 65591014212358701633282767056879556004, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'code'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '权限码', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'code'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 66900141022925371415638320212949762718, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'code'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Permission code', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'code'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field" ("id", "mid", "field_key", "name", "type", "sort", "status", "created_at", "updated_at", "version")
SELECT 63063413791951130336902754494717682295, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'business_id', '业务码', 'select', 2, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "field_key" IS NOT DISTINCT FROM 'business_id'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 64988450791064851944740861932513335592, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'business_id'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '业务码', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'business_id'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 66635192598541754210246527564522816028, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'business_id'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Business', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'business_id'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field" ("id", "mid", "field_key", "name", "type", "sort", "status", "created_at", "updated_at", "version")
SELECT 46585719925895525056787820356872438734, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'action_id', '动作码', 'select', 3, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "field_key" IS NOT DISTINCT FROM 'action_id'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 79105307101598958839731306999564811440, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'action_id'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '动作码', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'action_id'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 51690627926139875995654172906093086271, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'action_id'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Action', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'action_id'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field" ("id", "mid", "field_key", "name", "type", "sort", "status", "created_at", "updated_at", "version")
SELECT 66256031941797901543035755774791308508, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'status', '状态', 'option', 4, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "field_key" IS NOT DISTINCT FROM 'status'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 67656736760136958694056730437036768803, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '状态', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 83925780096661085695967095291500294544, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Status', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'permission'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field" ("id", "mid", "field_key", "name", "type", "sort", "status", "created_at", "updated_at", "version")
SELECT 62455652114963527261160532487532328282, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'code', '图标键', 'input', 1, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "field_key" IS NOT DISTINCT FROM 'code'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 60821785858909786115624033496414679015, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'code'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '图标键', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'code'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 51866910755611126025092966545572864234, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'code'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Icon key', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'code'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field" ("id", "mid", "field_key", "name", "type", "sort", "status", "created_at", "updated_at", "version")
SELECT 71098913511983742621870586319212699323, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'name', '名称', 'input', 2, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "field_key" IS NOT DISTINCT FROM 'name'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 49211359053479229012092658719859376737, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'name'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '名称', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'name'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 58953633403601179860411611130161320026, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'name'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Name', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'name'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field" ("id", "mid", "field_key", "name", "type", "sort", "status", "created_at", "updated_at", "version")
SELECT 72863019967145809289613433418826917650, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'category', '分组', 'input', 3, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "field_key" IS NOT DISTINCT FROM 'category'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 79933640739770238310871388174047844569, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'category'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '分组', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'category'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 78341733083650743538521849413793407766, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'category'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Category', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'category'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field" ("id", "mid", "field_key", "name", "type", "sort", "status", "created_at", "updated_at", "version")
SELECT 58172325364788836751010839296077842740, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'status', '状态', 'option', 4, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "field_key" IS NOT DISTINCT FROM 'status'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 81036633108664789718805410826773483286, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '状态', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 51092068204565765781384662158273204753, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Status', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'icon'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field" ("id", "mid", "field_key", "name", "type", "sort", "status", "created_at", "updated_at", "version")
SELECT 67655134361135123691420383280940030117, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'code', '租户编码', 'input', 1, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "field_key" IS NOT DISTINCT FROM 'code'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 62578977857805525176618968441894591098, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'code'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '租户编码', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'code'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 62762341549378008161764105358887002564, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'code'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Tenant code', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'code'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field" ("id", "mid", "field_key", "name", "type", "sort", "status", "created_at", "updated_at", "version")
SELECT 77620715801533151041730301826379807158, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'name', '租户名称', 'input', 2, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "field_key" IS NOT DISTINCT FROM 'name'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 56889068349355596363313341625566989210, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'name'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '租户名称', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'name'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 43452850201169582635057174677400645846, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'name'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Tenant name', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'name'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field" ("id", "mid", "field_key", "name", "type", "sort", "status", "created_at", "updated_at", "version")
SELECT 84700538867331374122290103807849669666, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'domain', '域名', 'input', 3, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "field_key" IS NOT DISTINCT FROM 'domain'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 73308529596589191726349804248969571202, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'domain'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '域名', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'domain'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 49857544161019751148473486721073683149, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'domain'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Domain', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'domain'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field" ("id", "mid", "field_key", "name", "type", "sort", "status", "created_at", "updated_at", "version")
SELECT 58695674737968575206516113722324497199, (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'status', '状态', 'option', 4, 'enabled', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "field_key" IS NOT DISTINCT FROM 'status'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 72373232026580833461388158875218298218, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'zh-CN', '状态', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'zh-CN'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_field_i18n" ("id", "mid", "locale", "name", "created_at", "updated_at", "version")
SELECT 78046740576427929451419377839108830935, (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1), 'en-US', 'Status', (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_field_i18n" WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_field"
 WHERE "mid" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_form"
 WHERE "business_id" IS NOT DISTINCT FROM (SELECT "id" FROM "sys_business"
 WHERE "code" IS NOT DISTINCT FROM 'tenant'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
   AND "field_key" IS NOT DISTINCT FROM 'status'
   AND "deleted_at" IS NULL ORDER BY "id" LIMIT 1)
  AND "locale" IS NOT DISTINCT FROM 'en-US'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL AND "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

UPDATE "sys_seed_ledger"
SET "db_key" = 'platform_platform',
    "declared_version" = 1,
    "content_hash" = '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f',
    "applied_at" = (now() AT TIME ZONE 'utc'),
    "source" = 'script',
    "inserted_count" = 0,
    "updated_count" = 0,
    "skipped_count" = 0,
    "retired_count" = 0,
    "updated_at" = (now() AT TIME ZONE 'utc'),
    "version" = "version" + 1
WHERE "name" = 'seed-menu'
  AND "deleted_at" IS NULL
  AND ("declared_version" <> 1 OR "content_hash" <> '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f');

INSERT INTO "sys_seed_ledger" ("id", "name", "db_key", "declared_version", "content_hash", "applied_at", "source", "inserted_count", "updated_count", "skipped_count", "retired_count", "version", "created_at", "updated_at")
SELECT 78198265242361751834467557518315666406, 'seed-menu', 'platform_platform', 1, '79db8c1075b12dac3141584b026ce2d9bf81955594007f8372299c647ff8167f', (now() AT TIME ZONE 'utc'), 'script', 0, 0, 0, 0, 1, (now() AT TIME ZONE 'utc'), (now() AT TIME ZONE 'utc')
WHERE NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-menu' AND "deleted_at" IS NULL);

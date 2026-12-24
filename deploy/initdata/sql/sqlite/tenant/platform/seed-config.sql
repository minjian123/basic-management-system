-- 种子：seed-config
-- 方言：sqlite
-- 版本：1
-- 指纹：496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba
-- 库类别 / 归属：tenant / platform
-- 生成：python -m ops.render_seed_sql（渲染产物，勿手工编辑）
-- 执行：须在单库事务内运行，事务边界由调用方决定（脚本不写 BEGIN / COMMIT）
-- 台账：本脚本写 sys_seed_ledger（source=script，四类计数记 0）；首条为冲突守卫，冲突即中止

UPDATE "sys_seed_ledger"
SET "content_hash" = NULL
WHERE "name" = 'seed-config'
  AND "deleted_at" IS NULL
  AND ("declared_version" < 1 OR ("content_hash" <> '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba' AND "declared_version" <= 1));

UPDATE "sys_config"
SET "value" = 'false',
    "remark" = '登录场景是否强制验证码',
    "updated_at" = datetime('now')
WHERE "code" IS 'captcha.scene.login.required'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT 'false' OR "remark" IS NOT '登录场景是否强制验证码')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '79606304890302753120738128925888548228', 'captcha.scene.login.required', 'config', '', 'enabled', 'false', 0, '登录场景是否强制验证码', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'captcha.scene.login.required'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '3',
    "remark" = '登录场景连续失败强制验证码阈值',
    "updated_at" = datetime('now')
WHERE "code" IS 'captcha.scene.login.fail_threshold'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '3' OR "remark" IS NOT '登录场景连续失败强制验证码阈值')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '64738964602398697931648228471178821734', 'captcha.scene.login.fail_threshold', 'config', '', 'enabled', '3', 0, '登录场景连续失败强制验证码阈值', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'captcha.scene.login.fail_threshold'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '300',
    "remark" = '登录场景挑战有效期（秒）',
    "updated_at" = datetime('now')
WHERE "code" IS 'captcha.scene.login.ttl'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '300' OR "remark" IS NOT '登录场景挑战有效期（秒）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '70125206208344119959938258613347505086', 'captcha.scene.login.ttl', 'config', '', 'enabled', '300', 0, '登录场景挑战有效期（秒）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'captcha.scene.login.ttl'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '60',
    "remark" = '登录场景重发冷却（秒）',
    "updated_at" = datetime('now')
WHERE "code" IS 'captcha.scene.login.cooldown'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '60' OR "remark" IS NOT '登录场景重发冷却（秒）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '69394788934618875334932970199342711403', 'captcha.scene.login.cooldown', 'config', '', 'enabled', '60', 0, '登录场景重发冷却（秒）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'captcha.scene.login.cooldown'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = 'true',
    "remark" = '找回密码场景是否强制验证码',
    "updated_at" = datetime('now')
WHERE "code" IS 'captcha.scene.reset_password.required'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT 'true' OR "remark" IS NOT '找回密码场景是否强制验证码')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '70012810876530965170055395138211368461', 'captcha.scene.reset_password.required', 'config', '', 'enabled', 'true', 0, '找回密码场景是否强制验证码', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'captcha.scene.reset_password.required'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '3',
    "remark" = '找回密码场景连续失败强制验证码阈值',
    "updated_at" = datetime('now')
WHERE "code" IS 'captcha.scene.reset_password.fail_threshold'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '3' OR "remark" IS NOT '找回密码场景连续失败强制验证码阈值')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '65384292870257041122238896378284956869', 'captcha.scene.reset_password.fail_threshold', 'config', '', 'enabled', '3', 0, '找回密码场景连续失败强制验证码阈值', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'captcha.scene.reset_password.fail_threshold'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '300',
    "remark" = '找回密码场景挑战有效期（秒）',
    "updated_at" = datetime('now')
WHERE "code" IS 'captcha.scene.reset_password.ttl'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '300' OR "remark" IS NOT '找回密码场景挑战有效期（秒）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '61052886150002058475590360457181112493', 'captcha.scene.reset_password.ttl', 'config', '', 'enabled', '300', 0, '找回密码场景挑战有效期（秒）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'captcha.scene.reset_password.ttl'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '60',
    "remark" = '找回密码场景重发冷却（秒）',
    "updated_at" = datetime('now')
WHERE "code" IS 'captcha.scene.reset_password.cooldown'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '60' OR "remark" IS NOT '找回密码场景重发冷却（秒）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '43186354940788808713357651423741297646', 'captcha.scene.reset_password.cooldown', 'config', '', 'enabled', '60', 0, '找回密码场景重发冷却（秒）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'captcha.scene.reset_password.cooldown'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = 'true',
    "remark" = '绑定手机场景是否强制验证码',
    "updated_at" = datetime('now')
WHERE "code" IS 'captcha.scene.bind.required'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT 'true' OR "remark" IS NOT '绑定手机场景是否强制验证码')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '48208963894713909597449645300680592263', 'captcha.scene.bind.required', 'config', '', 'enabled', 'true', 0, '绑定手机场景是否强制验证码', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'captcha.scene.bind.required'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '3',
    "remark" = '绑定手机场景连续失败强制验证码阈值',
    "updated_at" = datetime('now')
WHERE "code" IS 'captcha.scene.bind.fail_threshold'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '3' OR "remark" IS NOT '绑定手机场景连续失败强制验证码阈值')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '63755733856227541185735121181697100849', 'captcha.scene.bind.fail_threshold', 'config', '', 'enabled', '3', 0, '绑定手机场景连续失败强制验证码阈值', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'captcha.scene.bind.fail_threshold'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '300',
    "remark" = '绑定手机场景挑战有效期（秒）',
    "updated_at" = datetime('now')
WHERE "code" IS 'captcha.scene.bind.ttl'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '300' OR "remark" IS NOT '绑定手机场景挑战有效期（秒）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '49134836361831094727564757563008281153', 'captcha.scene.bind.ttl', 'config', '', 'enabled', '300', 0, '绑定手机场景挑战有效期（秒）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'captcha.scene.bind.ttl'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '60',
    "remark" = '绑定手机场景重发冷却（秒）',
    "updated_at" = datetime('now')
WHERE "code" IS 'captcha.scene.bind.cooldown'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '60' OR "remark" IS NOT '绑定手机场景重发冷却（秒）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '57440044934106037439683760370273854669', 'captcha.scene.bind.cooldown', 'config', '', 'enabled', '60', 0, '绑定手机场景重发冷却（秒）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'captcha.scene.bind.cooldown'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = 'true',
    "remark" = '解绑手机场景是否强制验证码',
    "updated_at" = datetime('now')
WHERE "code" IS 'captcha.scene.unbind.required'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT 'true' OR "remark" IS NOT '解绑手机场景是否强制验证码')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '75423204922030161120334748494400871843', 'captcha.scene.unbind.required', 'config', '', 'enabled', 'true', 0, '解绑手机场景是否强制验证码', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'captcha.scene.unbind.required'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '3',
    "remark" = '解绑手机场景连续失败强制验证码阈值',
    "updated_at" = datetime('now')
WHERE "code" IS 'captcha.scene.unbind.fail_threshold'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '3' OR "remark" IS NOT '解绑手机场景连续失败强制验证码阈值')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '56201894085274796775638201600124496555', 'captcha.scene.unbind.fail_threshold', 'config', '', 'enabled', '3', 0, '解绑手机场景连续失败强制验证码阈值', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'captcha.scene.unbind.fail_threshold'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '300',
    "remark" = '解绑手机场景挑战有效期（秒）',
    "updated_at" = datetime('now')
WHERE "code" IS 'captcha.scene.unbind.ttl'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '300' OR "remark" IS NOT '解绑手机场景挑战有效期（秒）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '60951010696121816805484449920818228470', 'captcha.scene.unbind.ttl', 'config', '', 'enabled', '300', 0, '解绑手机场景挑战有效期（秒）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'captcha.scene.unbind.ttl'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '60',
    "remark" = '解绑手机场景重发冷却（秒）',
    "updated_at" = datetime('now')
WHERE "code" IS 'captcha.scene.unbind.cooldown'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '60' OR "remark" IS NOT '解绑手机场景重发冷却（秒）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '46546646558541354667820577628537553407', 'captcha.scene.unbind.cooldown', 'config', '', 'enabled', '60', 0, '解绑手机场景重发冷却（秒）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'captcha.scene.unbind.cooldown'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = 'true',
    "remark" = '注册场景是否强制验证码',
    "updated_at" = datetime('now')
WHERE "code" IS 'captcha.scene.register.required'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT 'true' OR "remark" IS NOT '注册场景是否强制验证码')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '60630854200302367129878454879026381952', 'captcha.scene.register.required', 'config', '', 'enabled', 'true', 0, '注册场景是否强制验证码', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'captcha.scene.register.required'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '3',
    "remark" = '注册场景连续失败强制验证码阈值',
    "updated_at" = datetime('now')
WHERE "code" IS 'captcha.scene.register.fail_threshold'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '3' OR "remark" IS NOT '注册场景连续失败强制验证码阈值')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '81501451325061153729385782141134054163', 'captcha.scene.register.fail_threshold', 'config', '', 'enabled', '3', 0, '注册场景连续失败强制验证码阈值', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'captcha.scene.register.fail_threshold'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '300',
    "remark" = '注册场景挑战有效期（秒）',
    "updated_at" = datetime('now')
WHERE "code" IS 'captcha.scene.register.ttl'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '300' OR "remark" IS NOT '注册场景挑战有效期（秒）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '45974960531868941970626585650884598085', 'captcha.scene.register.ttl', 'config', '', 'enabled', '300', 0, '注册场景挑战有效期（秒）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'captcha.scene.register.ttl'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '60',
    "remark" = '注册场景重发冷却（秒）',
    "updated_at" = datetime('now')
WHERE "code" IS 'captcha.scene.register.cooldown'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '60' OR "remark" IS NOT '注册场景重发冷却（秒）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '44857704444930067360397504850958871496', 'captcha.scene.register.cooldown', 'config', '', 'enabled', '60', 0, '注册场景重发冷却（秒）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'captcha.scene.register.cooldown'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = 'true',
    "remark" = '图形验证码渠道可用（兜底渠道，恒可用）',
    "updated_at" = datetime('now')
WHERE "code" IS 'captcha.channel.image'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT 'true' OR "remark" IS NOT '图形验证码渠道可用（兜底渠道，恒可用）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '68669436200595552112469233372782954271', 'captcha.channel.image', 'config', '', 'enabled', 'true', 0, '图形验证码渠道可用（兜底渠道，恒可用）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'captcha.channel.image'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = 'true',
    "remark" = '滑块验证码渠道可用',
    "updated_at" = datetime('now')
WHERE "code" IS 'captcha.channel.slider'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT 'true' OR "remark" IS NOT '滑块验证码渠道可用')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '46153823312580265626391624025703065789', 'captcha.channel.slider', 'config', '', 'enabled', 'true', 0, '滑块验证码渠道可用', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'captcha.channel.slider'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = 'false',
    "remark" = '短信验证码渠道可用（未配通道默认关闭）',
    "updated_at" = datetime('now')
WHERE "code" IS 'captcha.channel.sms'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT 'false' OR "remark" IS NOT '短信验证码渠道可用（未配通道默认关闭）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '61932289641325161104428049018590996082', 'captcha.channel.sms', 'config', '', 'enabled', 'false', 0, '短信验证码渠道可用（未配通道默认关闭）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'captcha.channel.sms'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '8',
    "remark" = '密码最小长度',
    "updated_at" = datetime('now')
WHERE "code" IS 'password.min_length'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '8' OR "remark" IS NOT '密码最小长度')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '49242463096449490728153094662300635204', 'password.min_length', 'config', '', 'enabled', '8', 0, '密码最小长度', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'password.min_length'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '128',
    "remark" = '密码最大长度',
    "updated_at" = datetime('now')
WHERE "code" IS 'password.max_length'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '128' OR "remark" IS NOT '密码最大长度')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '77054171526267485611155346852872764157', 'password.max_length', 'config', '', 'enabled', '128', 0, '密码最大长度', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'password.max_length'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = 'true',
    "remark" = '密码须含大写字母',
    "updated_at" = datetime('now')
WHERE "code" IS 'password.require_upper'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT 'true' OR "remark" IS NOT '密码须含大写字母')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '71154993133675740124845728225049993358', 'password.require_upper', 'config', '', 'enabled', 'true', 0, '密码须含大写字母', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'password.require_upper'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = 'true',
    "remark" = '密码须含小写字母',
    "updated_at" = datetime('now')
WHERE "code" IS 'password.require_lower'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT 'true' OR "remark" IS NOT '密码须含小写字母')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '51536369472873961561269743814526686226', 'password.require_lower', 'config', '', 'enabled', 'true', 0, '密码须含小写字母', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'password.require_lower'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = 'true',
    "remark" = '密码须含数字',
    "updated_at" = datetime('now')
WHERE "code" IS 'password.require_digit'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT 'true' OR "remark" IS NOT '密码须含数字')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '43908896022422509927750644647452362445', 'password.require_digit', 'config', '', 'enabled', 'true', 0, '密码须含数字', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'password.require_digit'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = 'true',
    "remark" = '密码须含符号',
    "updated_at" = datetime('now')
WHERE "code" IS 'password.require_symbol'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT 'true' OR "remark" IS NOT '密码须含符号')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '43655271011457282836821282982425139645', 'password.require_symbol', 'config', '', 'enabled', 'true', 0, '密码须含符号', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'password.require_symbol'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = 'true',
    "remark" = '密码不得包含用户名',
    "updated_at" = datetime('now')
WHERE "code" IS 'password.forbid_username'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT 'true' OR "remark" IS NOT '密码不得包含用户名')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '57852790065828482400807749753072129219', 'password.forbid_username', 'config', '', 'enabled', 'true', 0, '密码不得包含用户名', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'password.forbid_username'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '90',
    "remark" = '密码有效期（天），pwd_changed_at 驱动强制改密',
    "updated_at" = datetime('now')
WHERE "code" IS 'password.max_age_days'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '90' OR "remark" IS NOT '密码有效期（天），pwd_changed_at 驱动强制改密')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '82295918832663085856738087914945198091', 'password.max_age_days', 'config', '', 'enabled', '90', 0, '密码有效期（天），pwd_changed_at 驱动强制改密', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'password.max_age_days'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '5',
    "remark" = '历史密码不可重复比对条数',
    "updated_at" = datetime('now')
WHERE "code" IS 'password.history_count'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '5' OR "remark" IS NOT '历史密码不可重复比对条数')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '48259691019306651614013281947505741366', 'password.history_count', 'config', '', 'enabled', '5', 0, '历史密码不可重复比对条数', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'password.history_count'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '180',
    "remark" = '未登录自动锁定阈值（天）',
    "updated_at" = datetime('now')
WHERE "code" IS 'account.inactive_lock_days'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '180' OR "remark" IS NOT '未登录自动锁定阈值（天）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '73383744875040410850837580500959063087', 'account.inactive_lock_days', 'config', '', 'enabled', '180', 0, '未登录自动锁定阈值（天）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'account.inactive_lock_days'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '5',
    "remark" = '单账号活跃会话数上限（超出后最旧会话失效）',
    "updated_at" = datetime('now')
WHERE "code" IS 'session.max_active'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '5' OR "remark" IS NOT '单账号活跃会话数上限（超出后最旧会话失效）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '78711024270201236525728203772786648073', 'session.max_active', 'config', '', 'enabled', '5', 0, '单账号活跃会话数上限（超出后最旧会话失效）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'session.max_active'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '20971520',
    "remark" = '整包上传大小上限（字节，超限走分片上传）',
    "updated_at" = datetime('now')
WHERE "code" IS 'file.upload.max_size'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '20971520' OR "remark" IS NOT '整包上传大小上限（字节，超限走分片上传）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '57555112325200392454391460879626602888', 'file.upload.max_size', 'config', '', 'enabled', '20971520', 0, '整包上传大小上限（字节，超限走分片上传）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'file.upload.max_size'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '2147483648',
    "remark" = '单文件上传上限（字节，分片上传）',
    "updated_at" = datetime('now')
WHERE "code" IS 'file.upload.max_file_size'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '2147483648' OR "remark" IS NOT '单文件上传上限（字节，分片上传）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '63469361074942850744745765817646184175', 'file.upload.max_file_size', 'config', '', 'enabled', '2147483648', 0, '单文件上传上限（字节，分片上传）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'file.upload.max_file_size'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = 'image/png:png,image/jpeg:jpg|jpeg,image/gif:gif,image/webp:webp,application/pdf:pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document:docx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet:xlsx,application/vnd.openxmlformats-officedocument.presentationml.presentation:pptx,text/plain:txt,text/csv:csv',
    "remark" = '上传类型白名单（MIME:扩展名 逗号分隔；扩展名多个用 | 连接）',
    "updated_at" = datetime('now')
WHERE "code" IS 'file.upload.whitelist'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT 'image/png:png,image/jpeg:jpg|jpeg,image/gif:gif,image/webp:webp,application/pdf:pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document:docx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet:xlsx,application/vnd.openxmlformats-officedocument.presentationml.presentation:pptx,text/plain:txt,text/csv:csv' OR "remark" IS NOT '上传类型白名单（MIME:扩展名 逗号分隔；扩展名多个用 | 连接）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '77733848954089088732517795250846773815', 'file.upload.whitelist', 'config', '', 'enabled', 'image/png:png,image/jpeg:jpg|jpeg,image/gif:gif,image/webp:webp,application/pdf:pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document:docx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet:xlsx,application/vnd.openxmlformats-officedocument.presentationml.presentation:pptx,text/plain:txt,text/csv:csv', 0, '上传类型白名单（MIME:扩展名 逗号分隔；扩展名多个用 | 连接）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'file.upload.whitelist'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '3600',
    "remark" = '预签名下载 / 预览地址有效期上限（秒）',
    "updated_at" = datetime('now')
WHERE "code" IS 'file.download.presign_ttl'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '3600' OR "remark" IS NOT '预签名下载 / 预览地址有效期上限（秒）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '55168145858659819680750248448867903388', 'file.download.presign_ttl', 'config', '', 'enabled', '3600', 0, '预签名下载 / 预览地址有效期上限（秒）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'file.download.presign_ttl'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '20971520',
    "remark" = 'Excel 导入单文件大小上限（字节）',
    "updated_at" = datetime('now')
WHERE "code" IS 'import.upload.max_size'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '20971520' OR "remark" IS NOT 'Excel 导入单文件大小上限（字节）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '51634979206970035624227096852106216642', 'import.upload.max_size', 'config', '', 'enabled', '20971520', 0, 'Excel 导入单文件大小上限（字节）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'import.upload.max_size'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '50000',
    "remark" = 'Excel 导入单次数据行上限（全量原子长事务上界）',
    "updated_at" = datetime('now')
WHERE "code" IS 'import.upload.max_rows'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '50000' OR "remark" IS NOT 'Excel 导入单次数据行上限（全量原子长事务上界）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '55742316042852958260119761502004425420', 'import.upload.max_rows', 'config', '', 'enabled', '50000', 0, 'Excel 导入单次数据行上限（全量原子长事务上界）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'import.upload.max_rows'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '200',
    "remark" = 'Excel 导入同步内联阈值（超过走异步作业）',
    "updated_at" = datetime('now')
WHERE "code" IS 'import.sync_max_rows'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '200' OR "remark" IS NOT 'Excel 导入同步内联阈值（超过走异步作业）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '80495287906414916748925578438934620875', 'import.sync_max_rows', 'config', '', 'enabled', '200', 0, 'Excel 导入同步内联阈值（超过走异步作业）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'import.sync_max_rows'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '200',
    "remark" = 'Excel 导入进度上报 / 取消检查粒度',
    "updated_at" = datetime('now')
WHERE "code" IS 'import.batch_size'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '200' OR "remark" IS NOT 'Excel 导入进度上报 / 取消检查粒度')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '51547246870380587648639264629356191598', 'import.batch_size', 'config', '', 'enabled', '200', 0, 'Excel 导入进度上报 / 取消检查粒度', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'import.batch_size'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '86400',
    "remark" = 'Excel 导入错误明细 token 有效期（秒）',
    "updated_at" = datetime('now')
WHERE "code" IS 'import.error_report_ttl'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '86400' OR "remark" IS NOT 'Excel 导入错误明细 token 有效期（秒）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '54819216905748445275890017727871096953', 'import.error_report_ttl', 'config', '', 'enabled', '86400', 0, 'Excel 导入错误明细 token 有效期（秒）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'import.error_report_ttl'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '104857600',
    "remark" = 'Excel 导入 zip 解压后总大小上限（字节）',
    "updated_at" = datetime('now')
WHERE "code" IS 'import.file.max_uncompressed_bytes'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '104857600' OR "remark" IS NOT 'Excel 导入 zip 解压后总大小上限（字节）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '73914122473284310248167165593117797680', 'import.file.max_uncompressed_bytes', 'config', '', 'enabled', '104857600', 0, 'Excel 导入 zip 解压后总大小上限（字节）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'import.file.max_uncompressed_bytes'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '2000',
    "remark" = 'Excel 导入 zip 条目数上限',
    "updated_at" = datetime('now')
WHERE "code" IS 'import.file.max_zip_entries'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '2000' OR "remark" IS NOT 'Excel 导入 zip 条目数上限')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '73364335932406983373052287518991229725', 'import.file.max_zip_entries', 'config', '', 'enabled', '2000', 0, 'Excel 导入 zip 条目数上限', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'import.file.max_zip_entries'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '10',
    "remark" = 'Excel 导入用户维度窗口内次数上限',
    "updated_at" = datetime('now')
WHERE "code" IS 'import.rate_limit.limit'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '10' OR "remark" IS NOT 'Excel 导入用户维度窗口内次数上限')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '53294906271411162947079073420361286142', 'import.rate_limit.limit', 'config', '', 'enabled', '10', 0, 'Excel 导入用户维度窗口内次数上限', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'import.rate_limit.limit'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '60',
    "remark" = 'Excel 导入用户维度限流窗口（秒）',
    "updated_at" = datetime('now')
WHERE "code" IS 'import.rate_limit.window'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '60' OR "remark" IS NOT 'Excel 导入用户维度限流窗口（秒）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '82943120036229694282148784583813135756', 'import.rate_limit.window', 'config', '', 'enabled', '60', 0, 'Excel 导入用户维度限流窗口（秒）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'import.rate_limit.window'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '100',
    "remark" = '导入预检返回错误条数上限',
    "updated_at" = datetime('now')
WHERE "code" IS 'import.precheck.error_limit'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '100' OR "remark" IS NOT '导入预检返回错误条数上限')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '71081005956260770546232758009596313537', 'import.precheck.error_limit', 'config', '', 'enabled', '100', 0, '导入预检返回错误条数上限', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'import.precheck.error_limit'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '5000',
    "remark" = '列表导出 Excel 同步阈值（超过走异步作业）',
    "updated_at" = datetime('now')
WHERE "code" IS 'export.sync_max_rows'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '5000' OR "remark" IS NOT '列表导出 Excel 同步阈值（超过走异步作业）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '77841297821022180602947681621810622499', 'export.sync_max_rows', 'config', '', 'enabled', '5000', 0, '列表导出 Excel 同步阈值（超过走异步作业）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'export.sync_max_rows'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '50000',
    "remark" = '列表导出单次数据行上限',
    "updated_at" = datetime('now')
WHERE "code" IS 'export.max_rows'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '50000' OR "remark" IS NOT '列表导出单次数据行上限')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '78431020652722573116147459641470833083', 'export.max_rows', 'config', '', 'enabled', '50000', 0, '列表导出单次数据行上限', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'export.max_rows'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '500',
    "remark" = '列表导出取数分批大小（同时是进度上报粒度）',
    "updated_at" = datetime('now')
WHERE "code" IS 'export.fetch_batch_size'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '500' OR "remark" IS NOT '列表导出取数分批大小（同时是进度上报粒度）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '44461687348274675845061884859671393853', 'export.fetch_batch_size', 'config', '', 'enabled', '500', 0, '列表导出取数分批大小（同时是进度上报粒度）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'export.fetch_batch_size'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '20',
    "remark" = '列表导出用户维度窗口内次数上限',
    "updated_at" = datetime('now')
WHERE "code" IS 'export.rate_limit.limit'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '20' OR "remark" IS NOT '列表导出用户维度窗口内次数上限')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '48902731050876112139092284571062199330', 'export.rate_limit.limit', 'config', '', 'enabled', '20', 0, '列表导出用户维度窗口内次数上限', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'export.rate_limit.limit'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '60',
    "remark" = '列表导出用户维度限流窗口（秒）',
    "updated_at" = datetime('now')
WHERE "code" IS 'export.rate_limit.window'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '60' OR "remark" IS NOT '列表导出用户维度限流窗口（秒）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '57704358714481336518938146165831880890', 'export.rate_limit.window', 'config', '', 'enabled', '60', 0, '列表导出用户维度限流窗口（秒）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'export.rate_limit.window'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '604800',
    "remark" = '异步导出产物保留期（秒）',
    "updated_at" = datetime('now')
WHERE "code" IS 'export.artifact_ttl'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '604800' OR "remark" IS NOT '异步导出产物保留期（秒）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '57114867024974000267064267492154048997', 'export.artifact_ttl', 'config', '', 'enabled', '604800', 0, '异步导出产物保留期（秒）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'export.artifact_ttl'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '3600',
    "remark" = '导出产物取址有效期（秒）',
    "updated_at" = datetime('now')
WHERE "code" IS 'export.presign_ttl'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '3600' OR "remark" IS NOT '导出产物取址有效期（秒）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '82259617218350335311977101321399353802', 'export.presign_ttl', 'config', '', 'enabled', '3600', 0, '导出产物取址有效期（秒）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'export.presign_ttl'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '50',
    "remark" = '列表 PDF 同步份数上限（超过走异步作业）',
    "updated_at" = datetime('now')
WHERE "code" IS 'export.pdf.sync_max_docs'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '50' OR "remark" IS NOT '列表 PDF 同步份数上限（超过走异步作业）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '59183751545440307577953246061322066112', 'export.pdf.sync_max_docs', 'config', '', 'enabled', '50', 0, '列表 PDF 同步份数上限（超过走异步作业）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'export.pdf.sync_max_docs'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '604800',
    "remark" = '单据打印产物保留期（秒）',
    "updated_at" = datetime('now')
WHERE "code" IS 'print.artifact_ttl'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '604800' OR "remark" IS NOT '单据打印产物保留期（秒）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '76467690638404199838603663659638265366', 'print.artifact_ttl', 'config', '', 'enabled', '604800', 0, '单据打印产物保留期（秒）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'print.artifact_ttl'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '50',
    "remark" = '单据批量打印同步份数上限（超过走异步作业）',
    "updated_at" = datetime('now')
WHERE "code" IS 'print.pdf.sync_max_docs'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '50' OR "remark" IS NOT '单据批量打印同步份数上限（超过走异步作业）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '68854426430676736421385223243203126071', 'print.pdf.sync_max_docs', 'config', '', 'enabled', '50', 0, '单据批量打印同步份数上限（超过走异步作业）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'print.pdf.sync_max_docs'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '100',
    "remark" = '打印产物清理单批作业数',
    "updated_at" = datetime('now')
WHERE "code" IS 'print.cleanup_batch_size'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '100' OR "remark" IS NOT '打印产物清理单批作业数')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '67899240316151939978881977645415235505', 'print.cleanup_batch_size', 'config', '', 'enabled', '100', 0, '打印产物清理单批作业数', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'print.cleanup_batch_size'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '300',
    "remark" = '菜单树缓存 TTL（秒，含随机偏移）',
    "updated_at" = datetime('now')
WHERE "code" IS 'menu.tree_cache_ttl'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '300' OR "remark" IS NOT '菜单树缓存 TTL（秒，含随机偏移）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '52167712846741726351683091279028338438', 'menu.tree_cache_ttl', 'config', '', 'enabled', '300', 0, '菜单树缓存 TTL（秒，含随机偏移）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'menu.tree_cache_ttl'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '^[a-z][a-z0-9_-]{1,31}$',
    "remark" = '角色码格式（正则）',
    "updated_at" = datetime('now')
WHERE "code" IS 'role.code_pattern'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '^[a-z][a-z0-9_-]{1,31}$' OR "remark" IS NOT '角色码格式（正则）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '71693912059523690148536672366296563190', 'role.code_pattern', 'config', '', 'enabled', '^[a-z][a-z0-9_-]{1,31}$', 0, '角色码格式（正则）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'role.code_pattern'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = 'false',
    "remark" = 'AI 自动执行写操作开关（默认关闭；阶段十九消费）',
    "updated_at" = datetime('now')
WHERE "code" IS 'ai.auto_execute'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT 'false' OR "remark" IS NOT 'AI 自动执行写操作开关（默认关闭；阶段十九消费）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '45031895631078300774411291020242187545', 'ai.auto_execute', 'config', '', 'enabled', 'false', 0, 'AI 自动执行写操作开关（默认关闭；阶段十九消费）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'ai.auto_execute'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = 'false',
    "remark" = 'AI 自动审批开关（默认关闭；依赖 ai.auto_execute 开启）',
    "updated_at" = datetime('now')
WHERE "code" IS 'ai.auto_approve'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT 'false' OR "remark" IS NOT 'AI 自动审批开关（默认关闭；依赖 ai.auto_execute 开启）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '46390328693426649909641387009796332083', 'ai.auto_approve', 'config', '', 'enabled', 'false', 0, 'AI 自动审批开关（默认关闭；依赖 ai.auto_execute 开启）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'ai.auto_approve'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '90',
    "remark" = '操作日志归档保留天数',
    "updated_at" = datetime('now')
WHERE "code" IS 'audit.archive.operation_log_days'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '90' OR "remark" IS NOT '操作日志归档保留天数')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '83059166817922498815942019305932931417', 'audit.archive.operation_log_days', 'config', '', 'enabled', '90', 0, '操作日志归档保留天数', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'audit.archive.operation_log_days'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '90',
    "remark" = '登录日志归档保留天数',
    "updated_at" = datetime('now')
WHERE "code" IS 'audit.archive.login_log_days'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '90' OR "remark" IS NOT '登录日志归档保留天数')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '53762756738071609896999176926779376783', 'audit.archive.login_log_days', 'config', '', 'enabled', '90', 0, '登录日志归档保留天数', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'audit.archive.login_log_days'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '90',
    "remark" = '数据变更审计归档保留天数',
    "updated_at" = datetime('now')
WHERE "code" IS 'audit.archive.data_audit_log_days'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '90' OR "remark" IS NOT '数据变更审计归档保留天数')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '54950931105978370064166392661729178867', 'audit.archive.data_audit_log_days', 'config', '', 'enabled', '90', 0, '数据变更审计归档保留天数', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'audit.archive.data_audit_log_days'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '90',
    "remark" = '开放接口审计归档保留天数',
    "updated_at" = datetime('now')
WHERE "code" IS 'audit.archive.open_log_days'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '90' OR "remark" IS NOT '开放接口审计归档保留天数')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '71046940047324896811845709281694314378', 'audit.archive.open_log_days', 'config', '', 'enabled', '90', 0, '开放接口审计归档保留天数', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'audit.archive.open_log_days'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '30',
    "remark" = '租户注销保留期（天；改配置即时生效，过期即可物理清理）',
    "updated_at" = datetime('now')
WHERE "code" IS 'tenant.deletion.retention_days'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '30' OR "remark" IS NOT '租户注销保留期（天；改配置即时生效，过期即可物理清理）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '50424742273243994697713408911896064578', 'tenant.deletion.retention_days', 'config', '', 'enabled', '30', 0, '租户注销保留期（天；改配置即时生效，过期即可物理清理）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'tenant.deletion.retention_days'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '0',
    "remark" = '待办超时提醒天数（0=不启用）',
    "updated_at" = datetime('now')
WHERE "code" IS 'wf.task_timeout_days'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '0' OR "remark" IS NOT '待办超时提醒天数（0=不启用）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '50607126754792975088005312046037610788', 'wf.task_timeout_days', 'config', '', 'enabled', '0', 0, '待办超时提醒天数（0=不启用）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'wf.task_timeout_days'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '3600',
    "remark" = '开放接口访问令牌有效期（秒）',
    "updated_at" = datetime('now')
WHERE "code" IS 'open.access_token_ttl_seconds'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '3600' OR "remark" IS NOT '开放接口访问令牌有效期（秒）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '66206557328492445334937357702284616782', 'open.access_token_ttl_seconds', 'config', '', 'enabled', '3600', 0, '开放接口访问令牌有效期（秒）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'open.access_token_ttl_seconds'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '600',
    "remark" = '单应用默认限流档位：窗口内最大请求数',
    "updated_at" = datetime('now')
WHERE "code" IS 'open.rate_limit.max_requests'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '600' OR "remark" IS NOT '单应用默认限流档位：窗口内最大请求数')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '70250730893412571349790533633306308066', 'open.rate_limit.max_requests', 'config', '', 'enabled', '600', 0, '单应用默认限流档位：窗口内最大请求数', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'open.rate_limit.max_requests'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '60',
    "remark" = '单应用默认限流窗口（秒）',
    "updated_at" = datetime('now')
WHERE "code" IS 'open.rate_limit.window_seconds'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '60' OR "remark" IS NOT '单应用默认限流窗口（秒）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '68382365945494546666868194256328360395', 'open.rate_limit.window_seconds', 'config', '', 'enabled', '60', 0, '单应用默认限流窗口（秒）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'open.rate_limit.window_seconds'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '80',
    "remark" = '租户开放接口调用量配额用量告警阈值（百分比）',
    "updated_at" = datetime('now')
WHERE "code" IS 'open.quota.alert_threshold_percent'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '80' OR "remark" IS NOT '租户开放接口调用量配额用量告警阈值（百分比）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '67665918960973137784913408896919784766', 'open.quota.alert_threshold_percent', 'config', '', 'enabled', '80', 0, '租户开放接口调用量配额用量告警阈值（百分比）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'open.quota.alert_threshold_percent'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '5',
    "remark" = '网络回调出站推送单次超时（秒）',
    "updated_at" = datetime('now')
WHERE "code" IS 'open.webhook.timeout_seconds'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '5' OR "remark" IS NOT '网络回调出站推送单次超时（秒）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '82320085746636024567399436311515596238', 'open.webhook.timeout_seconds', 'config', '', 'enabled', '5', 0, '网络回调出站推送单次超时（秒）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'open.webhook.timeout_seconds'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '2',
    "remark" = '网络回调指数退避基数（秒）',
    "updated_at" = datetime('now')
WHERE "code" IS 'open.webhook.backoff_base_seconds'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '2' OR "remark" IS NOT '网络回调指数退避基数（秒）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '57789712260569002805794604650897394458', 'open.webhook.backoff_base_seconds', 'config', '', 'enabled', '2', 0, '网络回调指数退避基数（秒）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'open.webhook.backoff_base_seconds'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '5',
    "remark" = '网络回调最大重试次数（不含首次投递）',
    "updated_at" = datetime('now')
WHERE "code" IS 'open.webhook.max_retries'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '5' OR "remark" IS NOT '网络回调最大重试次数（不含首次投递）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '48858068632517780607513220172118852635', 'open.webhook.max_retries', 'config', '', 'enabled', '5', 0, '网络回调最大重试次数（不含首次投递）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'open.webhook.max_retries'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '10',
    "remark" = '网络回调订阅连续失败自动停用阈值',
    "updated_at" = datetime('now')
WHERE "code" IS 'open.webhook.fail_threshold'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '10' OR "remark" IS NOT '网络回调订阅连续失败自动停用阈值')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '67124953199177922230358492590785837333', 'open.webhook.fail_threshold', 'config', '', 'enabled', '10', 0, '网络回调订阅连续失败自动停用阈值', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'open.webhook.fail_threshold'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '90',
    "remark" = '调用日志热表保留 / 归档阈值天数',
    "updated_at" = datetime('now')
WHERE "code" IS 'open.log.threshold_days'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '90' OR "remark" IS NOT '调用日志热表保留 / 归档阈值天数')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '65900719430512050385922874023563680393', 'open.log.threshold_days', 'config', '', 'enabled', '90', 0, '调用日志热表保留 / 归档阈值天数', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'open.log.threshold_days'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '180',
    "remark" = '调用日志归档库保留天数',
    "updated_at" = datetime('now')
WHERE "code" IS 'open.log.retention_days'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '180' OR "remark" IS NOT '调用日志归档库保留天数')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '57548615146213090766632653663988054093', 'open.log.retention_days', 'config', '', 'enabled', '180', 0, '调用日志归档库保留天数', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'open.log.retention_days'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '30',
    "remark" = '开放接口调用失败率告警阈值（百分比）',
    "updated_at" = datetime('now')
WHERE "code" IS 'open.alert.failure_rate_percent'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '30' OR "remark" IS NOT '开放接口调用失败率告警阈值（百分比）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '59324114224681468438115057878913771001', 'open.alert.failure_rate_percent', 'config', '', 'enabled', '30', 0, '开放接口调用失败率告警阈值（百分比）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'open.alert.failure_rate_percent'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '60',
    "remark" = '开放接口调用失败率告警统计窗口（秒）',
    "updated_at" = datetime('now')
WHERE "code" IS 'open.alert.window_seconds'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '60' OR "remark" IS NOT '开放接口调用失败率告警统计窗口（秒）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '54166885937419903378474515185697015980', 'open.alert.window_seconds', 'config', '', 'enabled', '60', 0, '开放接口调用失败率告警统计窗口（秒）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'open.alert.window_seconds'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = 'false',
    "remark" = 'Grafana 入口启用开关',
    "updated_at" = datetime('now')
WHERE "code" IS 'monitor.grafana.enabled'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT 'false' OR "remark" IS NOT 'Grafana 入口启用开关')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '78886470114075510537094527555732200090', 'monitor.grafana.enabled', 'config', '', 'enabled', 'false', 0, 'Grafana 入口启用开关', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'monitor.grafana.enabled'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '',
    "remark" = 'Grafana 基址（空=未配置）',
    "updated_at" = datetime('now')
WHERE "code" IS 'monitor.grafana.base_url'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '' OR "remark" IS NOT 'Grafana 基址（空=未配置）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '53297069340887613544506856658854573024', 'monitor.grafana.base_url', 'config', '', 'enabled', '', 0, 'Grafana 基址（空=未配置）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'monitor.grafana.base_url'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = 'false',
    "remark" = 'Grafana 嵌入形态开关（true 嵌入 / false 跳转）',
    "updated_at" = datetime('now')
WHERE "code" IS 'monitor.grafana.embed_enabled'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT 'false' OR "remark" IS NOT 'Grafana 嵌入形态开关（true 嵌入 / false 跳转）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '47210793047986673749587790092321909283', 'monitor.grafana.embed_enabled', 'config', '', 'enabled', 'false', 0, 'Grafana 嵌入形态开关（true 嵌入 / false 跳转）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'monitor.grafana.embed_enabled'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '',
    "remark" = 'Grafana 默认看板路径（空=仅基址）',
    "updated_at" = datetime('now')
WHERE "code" IS 'monitor.grafana.dashboard_path'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '' OR "remark" IS NOT 'Grafana 默认看板路径（空=仅基址）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '64060987284590755143677812762844302635', 'monitor.grafana.dashboard_path', 'config', '', 'enabled', '', 0, 'Grafana 默认看板路径（空=仅基址）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'monitor.grafana.dashboard_path'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '',
    "remark" = '缓存前缀白名单收窄项（逗号分隔；空=代码登记全量白名单）',
    "updated_at" = datetime('now')
WHERE "code" IS 'monitor.cache.allowed_prefixes'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '' OR "remark" IS NOT '缓存前缀白名单收窄项（逗号分隔；空=代码登记全量白名单）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '63114900703149670724892090933224577496', 'monitor.cache.allowed_prefixes', 'config', '', 'enabled', '', 0, '缓存前缀白名单收窄项（逗号分隔；空=代码登记全量白名单）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'monitor.cache.allowed_prefixes'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '',
    "remark" = '热数据刷新域收窄开关（逗号分隔；空=全部已登记热数据域）',
    "updated_at" = datetime('now')
WHERE "code" IS 'monitor.cache.refresh_domains'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '' OR "remark" IS NOT '热数据刷新域收窄开关（逗号分隔；空=全部已登记热数据域）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '51600613223183783917872343924230514003', 'monitor.cache.refresh_domains', 'config', '', 'enabled', '', 0, '热数据刷新域收窄开关（逗号分隔；空=全部已登记热数据域）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'monitor.cache.refresh_domains'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = 'true',
    "remark" = '监控告警总开关',
    "updated_at" = datetime('now')
WHERE "code" IS 'monitor.alert.enabled'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT 'true' OR "remark" IS NOT '监控告警总开关')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '70907216543803551593676920232844462554', 'monitor.alert.enabled', 'config', '', 'enabled', 'true', 0, '监控告警总开关', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'monitor.alert.enabled'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = 'false',
    "remark" = '短信告警通道开关',
    "updated_at" = datetime('now')
WHERE "code" IS 'monitor.alert.sms_enabled'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT 'false' OR "remark" IS NOT '短信告警通道开关')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '76433691095212165889313237520746159556', 'monitor.alert.sms_enabled', 'config', '', 'enabled', 'false', 0, '短信告警通道开关', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'monitor.alert.sms_enabled'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '30',
    "remark" = '备份默认保留天数（1~3650）',
    "updated_at" = datetime('now')
WHERE "code" IS 'backup.default_retention_days'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '30' OR "remark" IS NOT '备份默认保留天数（1~3650）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '74886030236806291310484832346709841947', 'backup.default_retention_days', 'config', '', 'enabled', '30', 0, '备份默认保留天数（1~3650）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'backup.default_retention_days'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '3600',
    "remark" = '单次备份执行超时（秒；60~86400）',
    "updated_at" = datetime('now')
WHERE "code" IS 'backup.run_timeout_seconds'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '3600' OR "remark" IS NOT '单次备份执行超时（秒；60~86400）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '61567250334486547895589993739081966842', 'backup.run_timeout_seconds', 'config', '', 'enabled', '3600', 0, '单次备份执行超时（秒；60~86400）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'backup.run_timeout_seconds'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '3',
    "remark" = '备份执行失败最大重试次数（0~10；0=不重试）',
    "updated_at" = datetime('now')
WHERE "code" IS 'backup.max_retries'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '3' OR "remark" IS NOT '备份执行失败最大重试次数（0~10；0=不重试）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '54572551613589481065351528027623760064', 'backup.max_retries', 'config', '', 'enabled', '3', 0, '备份执行失败最大重试次数（0~10；0=不重试）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'backup.max_retries'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = '30',
    "remark" = '失败重试退避基数（秒；1~3600）',
    "updated_at" = datetime('now')
WHERE "code" IS 'backup.retry_backoff_seconds'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT '30' OR "remark" IS NOT '失败重试退避基数（秒；1~3600）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '43617804463527668683628475028235548179', 'backup.retry_backoff_seconds', 'config', '', 'enabled', '30', 0, '失败重试退避基数（秒；1~3600）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'backup.retry_backoff_seconds'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = 'true',
    "remark" = '备份失败告警开关',
    "updated_at" = datetime('now')
WHERE "code" IS 'backup.failure_alert_enabled'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT 'true' OR "remark" IS NOT '备份失败告警开关')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '51004265850856815816795105357994891170', 'backup.failure_alert_enabled', 'config', '', 'enabled', 'true', 0, '备份失败告警开关', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'backup.failure_alert_enabled'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_config"
SET "value" = 'false',
    "remark" = '异机存储开关（真机联调归部署阶段）',
    "updated_at" = datetime('now')
WHERE "code" IS 'backup.offsite_storage_enabled'
  AND "deleted_at" IS NULL
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba')
  AND ("value" IS NOT 'false' OR "remark" IS NOT '异机存储开关（真机联调归部署阶段）')
  AND "is_overridden" IS 0;

INSERT INTO "sys_config" ("id", "code", "form_key", "name", "status", "value", "is_overridden", "remark", "created_at", "updated_at", "version")
SELECT '43877671275025625763224235177216471516', 'backup.offsite_storage_enabled', 'config', '', 'enabled', 'false', 0, '异机存储开关（真机联调归部署阶段）', datetime('now'), datetime('now'), 1
WHERE NOT EXISTS (SELECT 1 FROM "sys_config" WHERE "code" IS 'backup.offsite_storage_enabled'
  AND "deleted_at" IS NULL)
  AND NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL AND "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

UPDATE "sys_seed_ledger"
SET "db_key" = 'tenant_platform_{tenant}',
    "declared_version" = 1,
    "content_hash" = '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba',
    "applied_at" = datetime('now'),
    "source" = 'script',
    "inserted_count" = 0,
    "updated_count" = 0,
    "skipped_count" = 0,
    "retired_count" = 0,
    "updated_at" = datetime('now'),
    "version" = "version" + 1
WHERE "name" = 'seed-config'
  AND "deleted_at" IS NULL
  AND ("declared_version" <> 1 OR "content_hash" <> '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba');

INSERT INTO "sys_seed_ledger" ("id", "name", "db_key", "declared_version", "content_hash", "applied_at", "source", "inserted_count", "updated_count", "skipped_count", "retired_count", "version", "created_at", "updated_at")
SELECT '71923277802890447456843645938873376554', 'seed-config', 'tenant_platform_{tenant}', 1, '496e1030dcee4ef6c69a99f8c31d50e776b646a33c0b137eb6ffe706a8049eba', datetime('now'), 'script', 0, 0, 0, 0, 1, datetime('now'), datetime('now')
WHERE NOT EXISTS (SELECT 1 FROM "sys_seed_ledger" WHERE "name" = 'seed-config' AND "deleted_at" IS NULL);

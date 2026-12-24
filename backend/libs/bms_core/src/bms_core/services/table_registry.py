"""表归属登记：表 → 「归属服务 + 归属业务域 + 库类别」单一来源（06_03；域维度 07C 03_01）。

- `TABLE_OWNERSHIP` 是种子（`ops/seed_tables.py`）、启动 / CI 双向对账（`ops/check_tables.py`）、
  静态硬校验与运行时守卫、迁移链表集派生的**单一来源**（与服务目录 `SERVICE_CATALOG` 同源模式）；
  **产品表归属经 `register_table_records()` 在装载期注入**，派生与校验统一取合并视图
  `table_ownership_view()`（12_04，机制与 12_03 服务目录注入同构）。
- 归属语义：每张表有唯一归属服务、唯一归属业务域（`owner` + `domain` 双字段并存，`03_01`）；
  `sys_` 为平台共享前缀，按**表级归属**判定（不再整前缀放行）。
- 业务域取值见 `deploy/boundaries/domain_layout.json`（域清单 + 代码归属的唯一声明源）；
  **空串 = 不归域**（仅基础设施表与测试遗留表），一致性由静态护栏断言（域已登记 + `owner` == 域承载服务）。
- 基础设施表（发件箱三表）归「每服务自有」（`OWNER_EVERY_SERVICE`），不参与跨服务归属判定，
  每条链（平台 / 租户）各含三表。
- 库类别（`Datasource`）：`platform` / `tenant` / `archive`；基础设施表取 `both`（两链各有）。
- 表结构以《数据库设计》数据表文件为唯一事实源（`sys_table_ownership`）。
"""

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, cast

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList, ConcurrentStableSet
from bms_core.core.objects import BaseFrameworkObject, BaseRegistryRecordContract
from bms_core.services.module_registry import ModuleRecord, service_catalog_view

TABLE_OWNERSHIP_NAME = "sys_table_ownership"
"""归属登记表名（平台链）。"""

OWNER_EVERY_SERVICE = "*"
"""归属哨兵：每服务自有（仅基础设施表可用）。"""

DOMAIN_NONE = ""
"""无归属业务域的哨兵（空串）：基础设施表与测试遗留表专用。"""

RESERVED_SERVICE_KEYS: ConcurrentStableList[str] = ConcurrentStableList(("permission",))
"""预留服务标识（服务目录尚未登记、但需被归属校验与库键解析识别的标签；随服务目录登记后收敛）。

> 2026-10-10 拍板：`permission` 为**可选演进位** —— 权限（角色 / 权限码 / 菜单表单字段 / 数据范围 /
> 用户-角色）现归 **platform 地基服务内的能力单元**（与被授权数据同库同事务，**不建设独立服务**）；
> 仅当未来被多产品高频复用且确需独立部署 / 扩缩、连库一并拆时才启用该标签。口径见《微服务演进规划》
> §1.1 原则 2 / §1.2 与 §2.2「权限归口」。
"""

_TABLE_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_DOMAIN_KEY_RE = re.compile(r"^[a-z][a-z0-9_]*$")
"""业务域标识形态（小写字母开头，仅小写字母、数字与下划线；与 `domain_layout.json` 同口径）。

登记型标识一律 snake_case（《命名规范》「大小写风格」节，2026-10-25 拍板）：连字符不是合法标识符字符，
且会污染清单名 / 版本记录表名 / 库对象名。
"""
_SHARED_TABLE_PREFIX = "sys_"
"""平台共享前缀：`sys_` 表按表级归属判定，不要求与归属服务表前缀一致。"""

NO_DOMAIN_TABLES: ConcurrentStableList[str] = ConcurrentStableList(("demo",))
"""**不归业务域**的表（测试遗留 / 待清理；`domain` 恒为空串）。"""


class Datasource(StrEnum):
    """库类别（`sys_table_ownership.datasource`）。"""

    PLATFORM = "platform"
    TENANT = "tenant"
    ARCHIVE = "archive"
    BOTH = "both"
    """两链各有（仅基础设施表可用）。"""


class TableStatus(StrEnum):
    """归属登记状态（`sys_table_ownership.status`）。"""

    ENABLED = "enabled"
    """已定案且进入迁移链（`chain_tables` 取之）。"""

    PLANNED = "planned"
    """归属已定但未定稿 / 未落库（含预留归属与骨架表）：库位「寄放」，**不进链**，随所属阶段转 `enabled`。"""


@dataclass(frozen=True)
class TableRecord(BaseRegistryRecordContract):
    """表归属登记记录（字段与 `sys_table_ownership` 对齐）。"""

    table_name: str
    owner: str
    domain: str = DOMAIN_NONE
    datasource: str = Datasource.TENANT
    status: str = TableStatus.ENABLED
    note: str = ""

    @classmethod
    def from_row(cls, row: object) -> TableRecord:
        """按登记字段从 ORM 行（或任意同构对象）构造记录（接库对账用）。

        Args:
            row: 具备登记字段的对象（如 `SysTableOwnership` 行）。

        Returns:
            TableRecord: 归属登记记录。
        """
        data = cast("Any", row)
        return cls(
            table_name=cast("str", data.table_name),
            owner=cast("str", data.owner),
            domain=cast("str", getattr(data, "domain", None) or DOMAIN_NONE),
            datasource=cast("str", data.datasource),
            status=cast("str", data.status),
            note=cast("str", data.note or ""),
        )


TABLE_OWNERSHIP: ConcurrentStableList[TableRecord] = ConcurrentStableList(
    (
        # ---- 归属登记自身（自举登记）----
        TableRecord(
            table_name=TABLE_OWNERSHIP_NAME,
            owner="platform",
            domain="platform_registry",
            datasource=Datasource.PLATFORM,
            note="表归属登记表（自举）",
        ),
        # ---- 基础设施：每服务自有（不参与跨服务归属判定）----
        TableRecord(
            table_name="sys_outbox",
            owner=OWNER_EVERY_SERVICE,
            domain="",
            datasource=Datasource.BOTH,
            note="事务性发件箱（每服务每链各一）",
        ),
        TableRecord(
            table_name="sys_event_consumed",
            owner=OWNER_EVERY_SERVICE,
            domain="",
            datasource=Datasource.BOTH,
            note="消费幂等去重（每服务每链各一）",
        ),
        TableRecord(
            table_name="sys_event_dead_letter",
            owner=OWNER_EVERY_SERVICE,
            domain="",
            datasource=Datasource.BOTH,
            note="死信（每服务每链各一）",
        ),
        TableRecord(
            table_name="sys_job",
            owner=OWNER_EVERY_SERVICE,
            domain="",
            datasource=Datasource.BOTH,
            note="异步作业记录（每服务每链各一；01_03）",
        ),
        TableRecord(
            table_name="sys_job_error",
            owner=OWNER_EVERY_SERVICE,
            domain="",
            datasource=Datasource.BOTH,
            note="作业行级错误明细（随 sys_job 同链；01_03）",
        ),
        TableRecord(
            table_name="sys_seed_ledger",
            owner=OWNER_EVERY_SERVICE,
            domain="",
            datasource=Datasource.BOTH,
            note="初始化项应用台账（每个目标库一份；平台库与各租户库同构，16-3）",
        ),
        # ---- 跨服务事务账本（TM 专属：平台侧独立基础设施库 `bms_txn`；去租户、与业务库物理分离）----
        TableRecord(
            table_name="txn_global",
            owner="txn",
            domain="txn",
            datasource=Datasource.PLATFORM,
            note="全局事务主记录（提交决定点唯一权威）",
        ),
        TableRecord(
            table_name="txn_global_branch",
            owner="txn",
            domain="txn",
            datasource=Datasource.PLATFORM,
            note="全局事务分支（`db_key` 为不透明库键）",
        ),
        TableRecord(
            table_name="txn_global_recovery",
            owner="txn",
            domain="txn",
            datasource=Datasource.PLATFORM,
            note="恢复 / 对账台账（只驱动协议，禁止改业务数据）",
        ),
        # ---- 平台层表（库类别 platform）----
        TableRecord(
            table_name="sys_tenant",
            owner="tenant",
            domain="tenant",
            datasource=Datasource.PLATFORM,
            note="租户注册",
        ),
        TableRecord(
            table_name="sys_tenant_database",
            owner="tenant",
            domain="tenant",
            datasource=Datasource.PLATFORM,
            note="租户库名对照（tenant_id ↔ db_basis）",
        ),
        TableRecord(
            table_name="sys_user_tenant",
            owner="tenant",
            domain="tenant",
            datasource=Datasource.PLATFORM,
            note="用户↔租户可达关系（租户自助：我加入的租户 / 切换）",
        ),
        TableRecord(
            table_name="sys_module",
            owner="platform",
            domain="platform_registry",
            datasource=Datasource.PLATFORM,
            note="服务目录登记",
        ),
        TableRecord(
            table_name="sys_module_i18n",
            owner="platform",
            domain="platform_registry",
            datasource=Datasource.PLATFORM,
            note="服务目录多语言",
        ),
        TableRecord(
            table_name="sys_product",
            owner="platform",
            domain="platform_registry",
            datasource=Datasource.PLATFORM,
            note="产品档案（产品级注册 / R4.1；`sys_module.product_key` 逻辑引用）",
        ),
        TableRecord(
            table_name="sys_capability_grant",
            owner="platform",
            domain="platform_registry",
            datasource=Datasource.PLATFORM,
            note="能力分配授权（能力 × 消费方；声明默认与人工授予同表；撤销不删行，07B 02_04）",
        ),
        TableRecord(
            table_name="sys_product_route",
            owner="platform",
            domain="platform_registry",
            datasource=Datasource.PLATFORM,
            note="产品级路由声明（前端命名空间 / 网关路由来源，07B 02_06）",
        ),
        TableRecord(
            table_name="sys_data_source",
            owner="platform",
            domain="platform_registry",
            datasource=Datasource.PLATFORM,
            note="数据源声明（平台内建与产品自持同表，07B 02_06）",
        ),
        TableRecord(
            table_name="sys_collaboration",
            owner="platform",
            domain="platform_registry",
            datasource=Datasource.PLATFORM,
            note="跨产品能力声明（第五类记录；能力视图与取址唯一来源，07B 02_06）",
        ),
        TableRecord(
            table_name="sys_collaboration_usage",
            owner="platform",
            domain="platform_registry",
            datasource=Datasource.PLATFORM,
            note="消费方使用声明（第八类记录；声明方即消费方，07B 02_06）",
        ),
        TableRecord(
            table_name="sys_seed",
            owner="platform",
            domain="platform_registry",
            datasource=Datasource.PLATFORM,
            note="产品数据种子声明（第六类记录；执行归平台统一编排，07B 02_06）",
        ),
        TableRecord(
            table_name="sys_errcode",
            owner="platform",
            domain="platform_registry",
            datasource=Datasource.PLATFORM,
            note="产品错误码声明（第七类记录；渲染与手册导出来源，07B 02_06）",
        ),
        TableRecord(
            table_name="sys_domain",
            owner="platform",
            domain="platform_registry",
            datasource=Datasource.PLATFORM,
            note="业务域声明（第九类记录；域布局权威落点，07B 04_02 重开）",
        ),
        TableRecord(
            table_name="sys_product_form",
            owner="platform",
            domain="platform_registry",
            datasource=Datasource.PLATFORM,
            note="产品表单声明（第十一类记录；业务码 + 表单，07B 02_08）",
        ),
        TableRecord(
            table_name="sys_product_form_field",
            owner="platform",
            domain="platform_registry",
            datasource=Datasource.PLATFORM,
            note="产品表单字段声明（第十一类记录明细；按业务码关联，07B 02_08）",
        ),
        TableRecord(
            table_name="sys_scope_resource_type",
            owner="platform",
            domain="platform_registry",
            datasource=Datasource.PLATFORM,
            note="作用域资源类型声明（第十类记录；三级作用域第三级约束，07D 01_01）",
        ),
        TableRecord(
            table_name="sys_tenant_topology",
            owner="platform",
            domain="platform_registry",
            datasource=Datasource.PLATFORM,
            note="租户部署拓扑（租户 × 业务域 → 部署单元；解析取最大版本，07C 02_01）",
        ),
        TableRecord(
            table_name="sys_release_manifest",
            owner="platform",
            domain="platform_registry",
            datasource=Datasource.PLATFORM,
            note="发布清单主表（一次发布一行；回滚的原子单位，07C 04_01）",
        ),
        TableRecord(
            table_name="sys_release_manifest_domain",
            owner="platform",
            domain="platform_registry",
            datasource=Datasource.PLATFORM,
            note="发布清单域明细（一次发布一域一行；结构 / 服务 / 契约三版本快照，07C 04_01）",
        ),
        TableRecord(
            table_name="sys_job_type",
            owner="platform",
            domain="job",
            datasource=Datasource.PLATFORM,
            note="作业类型目录（[[jobs]] 声明的只读投影；01_03）",
        ),
        TableRecord(
            table_name="sys_job_monitor",
            owner="platform",
            domain="job",
            datasource=Datasource.PLATFORM,
            note="平台作业监控投影（四条生命周期事件 upsert；01_03）",
        ),
        TableRecord(
            table_name="sys_tenant_quota",
            owner="tenant",
            domain="tenant",
            datasource=Datasource.PLATFORM,
            note="租户配额（用户数 / 存储字节 / 开放接口调用量；04_01 落库）",
        ),
        TableRecord(
            table_name="sys_tenant_module",
            owner="tenant",
            domain="tenant",
            datasource=Datasource.PLATFORM,
            note="租户-模块关系（开通清单与启停状态；04_01 落库）",
        ),
        TableRecord(
            table_name="sys_menu",
            owner="platform",
            domain="menu_form",
            datasource=Datasource.PLATFORM,
            note="平台菜单（动态路由依据；03_01 落库）",
        ),
        TableRecord(
            table_name="sys_menu_i18n",
            owner="platform",
            domain="menu_form",
            datasource=Datasource.PLATFORM,
            note="菜单名多语言（03_01 落库）",
        ),
        TableRecord(
            table_name="sys_business",
            owner="platform",
            domain="permission_meta",
            datasource=Datasource.PLATFORM,
            note="业务码字典（资源维度，平台统一维护；03_01 落库）",
        ),
        TableRecord(
            table_name="sys_business_i18n",
            owner="platform",
            domain="permission_meta",
            datasource=Datasource.PLATFORM,
            note="业务码名称多语言（03_01 落库）",
        ),
        TableRecord(
            table_name="sys_action",
            owner="platform",
            domain="permission_meta",
            datasource=Datasource.PLATFORM,
            note="动作码字典（全局动词维度；03_01 落库）",
        ),
        TableRecord(
            table_name="sys_action_i18n",
            owner="platform",
            domain="permission_meta",
            datasource=Datasource.PLATFORM,
            note="动作码名称多语言（03_01 落库）",
        ),
        TableRecord(
            table_name="sys_permission",
            owner="platform",
            domain="permission_meta",
            datasource=Datasource.PLATFORM,
            note="权限码（业务码 × 动作码组合；03_01 落库）",
        ),
        TableRecord(
            table_name="sys_form",
            owner="platform",
            domain="menu_form",
            datasource=Datasource.PLATFORM,
            note="平台表单（1:1 挂业务；菜单经 sys_menu_form 多对多；02_03 返工）",
        ),
        TableRecord(
            table_name="sys_menu_form",
            owner="platform",
            domain="menu_form",
            datasource=Datasource.PLATFORM,
            note="菜单 ↔ 表单关联（多对多；02_03 返工落库）",
        ),
        TableRecord(
            table_name="sys_field",
            owner="platform",
            domain="menu_form",
            datasource=Datasource.PLATFORM,
            note="表单字段（字段权限依据；03_01 落库）",
        ),
        TableRecord(
            table_name="sys_field_i18n",
            owner="platform",
            domain="menu_form",
            datasource=Datasource.PLATFORM,
            note="字段名多语言（03_01 落库）",
        ),
        TableRecord(
            table_name="sys_button",
            owner="platform",
            domain="menu_form",
            datasource=Datasource.PLATFORM,
            note="表单按钮（按钮 1:1 挂权限码；03_01 落库）",
        ),
        TableRecord(
            table_name="sys_form_layout",
            owner="platform",
            domain="form_design",
            datasource=Datasource.TENANT,
            note="表单三级布局（平台默认 / 租户覆盖 / 角色视图；10_01 落库）",
        ),
        TableRecord(
            table_name="sys_form_field_attr",
            owner="platform",
            domain="form_design",
            datasource=Datasource.TENANT,
            note="表单三级字段属性（必填 / 默认值 / 校验 / 组件形态 / 选项集来源；10_01 新增）",
        ),
        TableRecord(
            table_name="sys_field_ext",
            owner="platform",
            domain="form_design",
            datasource=Datasource.TENANT,
            note="租户自建字段元数据与 ext_* 物理列生命周期（10_01 落库）",
        ),
        TableRecord(
            table_name="sys_field_ext_i18n",
            owner="platform",
            domain="form_design",
            datasource=Datasource.TENANT,
            note="租户自建字段名多语言附表（10_01 落库）",
        ),
        TableRecord(
            table_name="sys_dashboard_card",
            owner="platform",
            domain="dashboard",
            datasource=Datasource.TENANT,
            note="工作台卡片注册表（内置功能卡 / 数据集图表卡；11_01 落库）",
        ),
        TableRecord(
            table_name="sys_dashboard_card_i18n",
            owner="platform",
            domain="dashboard",
            datasource=Datasource.TENANT,
            note="工作台卡片名多语言附表（11_01 落库）",
        ),
        TableRecord(
            table_name="sys_dashboard_template",
            owner="platform",
            domain="dashboard",
            datasource=Datasource.TENANT,
            note="工作台模板（平台默认 / 角色模板；11_01 落库）",
        ),
        TableRecord(
            table_name="sys_user_identity",
            owner="identity",
            domain="identity_federation",
            datasource=Datasource.PLATFORM,
            note="SSO 全局身份映射（外部身份 → 租户 / 用户）",
        ),
        TableRecord(
            table_name="sys_user",
            owner="platform",
            domain="user",
            datasource=Datasource.TENANT,
            note="用户（系统账号）最小模型（本地登录凭据 / 状态 / 锁定字段）；02_05 由主数据服务租户库迁入",
        ),
        TableRecord(
            table_name="sys_session",
            owner="identity",
            domain="auth",
            datasource=Datasource.TENANT,
            note="会话记录（登录 / 刷新 / 登出载体）",
        ),
        TableRecord(
            table_name="sys_account_lock",
            owner="platform",
            domain="user",
            datasource=Datasource.TENANT,
            note="账号锁定记录（与 sys_user 同库；02_05 由主数据服务租户库迁入）",
        ),
        TableRecord(
            table_name="sys_role",
            owner="platform",
            domain="role",
            datasource=Datasource.TENANT,
            note="角色（租户内角色定义；内置角色按配置常量判定）",
        ),
        TableRecord(
            table_name="sys_user_role",
            owner="platform",
            domain="role",
            datasource=Datasource.TENANT,
            note="角色 × 用户分配（与用户管理页「用户分配角色」同一张表；user_id 同库指向 sys_user.id）",
        ),
        TableRecord(
            table_name="sys_role_permission",
            owner="platform",
            domain="role",
            datasource=Datasource.TENANT,
            note="角色授权（菜单 / 表单 / 操作；带来源 source_menu_id；目标为平台元数据）",
        ),
        TableRecord(
            table_name="sys_role_field",
            owner="platform",
            domain="role",
            datasource=Datasource.TENANT,
            note="角色字段权限（visible/editable；默认全开、只存收窄项）",
        ),
        TableRecord(
            table_name="sys_data_scope",
            owner="platform",
            domain="role",
            datasource=Datasource.TENANT,
            note="角色数据权限（角色 × 字典 × 策略 → config；只选不编）",
        ),
        TableRecord(
            table_name="sys_identity_provider",
            owner="identity",
            domain="identity_federation",
            datasource=Datasource.TENANT,
            note="租户外部 IdP 配置（OIDC/CAS/企微/钉钉）",
        ),
        TableRecord(
            table_name="sys_client",
            owner="identity",
            domain="identity_federation",
            datasource=Datasource.TENANT,
            note="第三方应用客户端（BMS 兼作 IdP / 开放接口）",
        ),
        TableRecord(
            table_name="sys_ai_provider",
            owner="ai",
            domain="ai",
            datasource=Datasource.PLATFORM,
            status=TableStatus.PLANNED,
            note="AI 端点配置（预留）",
        ),
        # ---- 租户层表（库类别 tenant）----
        TableRecord(
            table_name="sys_query_scheme",
            owner="platform",
            domain="platform_config",
            datasource=Datasource.TENANT,
            note="查询方案",
        ),
        TableRecord(
            table_name="sys_config",
            owner="platform",
            domain="platform_config",
            datasource=Datasource.TENANT,
            note="系统参数（平台默认、租户覆盖）",
        ),
        TableRecord(
            table_name="sys_i18n_locale",
            owner="platform",
            domain="i18n",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="语言清单（默认语言标记 / RTL；05_01 落库，进租户链）",
        ),
        TableRecord(
            table_name="sys_i18n_message",
            owner="platform",
            domain="i18n",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="固定文案语言包（05_01 落库，进租户链）",
        ),
        TableRecord(
            table_name="sys_task",
            owner="platform",
            domain="task",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="定时任务定义（01_02 落库，进租户链）",
        ),
        TableRecord(
            table_name="sys_task_log",
            owner="platform",
            domain="task",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="定时任务执行记录（01_02 落库，进租户链）",
        ),
        TableRecord(
            table_name="sys_file",
            owner="file",
            domain="file",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="文件元数据与上传会话（03_01 落库，进租户链）",
        ),
        TableRecord(
            table_name="sys_file_part",
            owner="file",
            domain="file",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="文件分片状态（断点续传权威，只硬删）",
        ),
        TableRecord(
            table_name="sys_user_preference",
            owner="platform",
            domain="user",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="用户偏好（07_01 真实落库，已入租户链）",
        ),
        TableRecord(
            table_name="sys_icon",
            owner="platform",
            domain="permission_meta",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="租户自定义图标（03_03 真实落库，已入租户链）",
        ),
        TableRecord(
            table_name="sys_icon_i18n",
            owner="platform",
            domain="permission_meta",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="图标多语言（03_03 真实落库，已入租户链）",
        ),
        TableRecord(
            table_name="sys_notification",
            owner="notification",
            domain="notification",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="站内信 / 待办（07_01 真实落库，已入租户链）",
        ),
        TableRecord(
            table_name="sys_notice",
            owner="notification",
            domain="notification",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="全员公告（07_02 落库，已入租户链）",
        ),
        TableRecord(
            table_name="sys_notice_read",
            owner="notification",
            domain="notification",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="公告已读回执（07_02 落库，已入租户链）",
        ),
        TableRecord(
            table_name="sys_notice_i18n",
            owner="notification",
            domain="notification",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="公告标题 / 正文多语言附表（07_02 落库，已入租户链）",
        ),
        TableRecord(
            table_name="sys_mail_template",
            owner="notification",
            domain="notification",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="邮件模板（07_03 落库，已入租户链；平台默认在代码内置、租户可覆盖）",
        ),
        TableRecord(
            table_name="sys_mail_template_i18n",
            owner="notification",
            domain="notification",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="邮件模板主题 / 正文多语言附表（07_03 落库，已入租户链）",
        ),
        TableRecord(
            table_name="sys_mail_log",
            owner="notification",
            domain="notification",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="邮件发送记录（07_03 落库，已入租户链；不存正文）",
        ),
        TableRecord(
            table_name="sys_sms_template",
            owner="notification",
            domain="notification",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="短信模板（07_03 落库，已入租户链；按场景与渠道区分）",
        ),
        TableRecord(
            table_name="sys_sms_log",
            owner="notification",
            domain="notification",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="短信发送记录（07_03 落库，已入租户链；正文脱敏）",
        ),
        TableRecord(
            table_name="sys_help_category",
            owner="platform",
            domain="help",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="帮助分类树（08_03 落库，已入 platform 租户链）",
        ),
        TableRecord(
            table_name="sys_help_article",
            owner="platform",
            domain="help",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="帮助文章主体（08_03 落库，已入 platform 租户链）",
        ),
        TableRecord(
            table_name="sys_help_article_i18n",
            owner="platform",
            domain="help",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="帮助文章标题 / 正文多语言附表（08_03 落库，已入 platform 租户链）",
        ),
        TableRecord(
            table_name="sys_help_article_target",
            owner="platform",
            domain="help",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="帮助文章锚点关联（08_03 落库，已入 platform 租户链）",
        ),
        TableRecord(
            table_name="sys_help_package",
            owner="platform",
            domain="help",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="产品帮助包装载登记（08_03 落库，已入 platform 租户链）",
        ),
        TableRecord(
            table_name="sys_help_feedback",
            owner="platform",
            domain="help",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="帮助阅读反馈（12_01 落库，已入 platform 租户链；联合唯一、可改投）",
        ),
        TableRecord(
            table_name="ai_chat_log",
            owner="ai",
            domain="ai",
            datasource=Datasource.TENANT,
            status=TableStatus.PLANNED,
            note="AI 交互审计（未定稿，不进链）",
        ),
        TableRecord(
            table_name="demo",
            owner="platform",
            domain="",
            datasource=Datasource.TENANT,
            status=TableStatus.PLANNED,
            note="平台服务五层示例表（无表前缀；未定稿，不进链）",
        ),
        TableRecord(
            table_name="sys_user_extension",
            owner="platform",
            domain="user",
            datasource=Datasource.TENANT,
            note="用户扩展信息（具名插槽样例插件后端契约资源）",
        ),
        # ---- 审计日志（06_01：平台库集中存放；两张日志表按月分片，逻辑表不进迁移链）----
        TableRecord(
            table_name="sys_operation_log",
            owner="platform",
            domain="log",
            datasource=Datasource.PLATFORM,
            status=TableStatus.PLANNED,
            note="操作日志（逻辑表名；物理按月分片 sys_operation_log_yyyyMM，运行期建表；06_01）",
        ),
        TableRecord(
            table_name="sys_login_log",
            owner="platform",
            domain="log",
            datasource=Datasource.PLATFORM,
            status=TableStatus.PLANNED,
            note="登录日志（逻辑表名；物理按月分片 sys_login_log_yyyyMM，运行期建表；06_01）",
        ),
        TableRecord(
            table_name="sys_audit_shard",
            owner="platform",
            domain="log",
            datasource=Datasource.PLATFORM,
            status=TableStatus.ENABLED,
            note="审计分片台账（已建分片 / 归档清单；06_01 落库）",
        ),
        TableRecord(
            table_name="sys_data_audit_log",
            owner="platform",
            domain="audit",
            datasource=Datasource.PLATFORM,
            status=TableStatus.PLANNED,
            note="字段级变更审计（逻辑表名；物理按月分片 sys_data_audit_log_yyyyMM，运行期建表；06_02）",
        ),
        TableRecord(
            table_name="sys_open_log",
            owner="platform",
            domain="log",
            datasource=Datasource.PLATFORM,
            status=TableStatus.PLANNED,
            note="开放接口调用审计（逻辑表名；物理按月分片 sys_open_log_yyyyMM，运行期建表；01_02）",
        ),
        TableRecord(
            table_name="sys_archive_policy",
            owner="platform",
            domain="archive",
            datasource=Datasource.PLATFORM,
            status=TableStatus.ENABLED,
            note="归档策略（全表可配；14_01）",
        ),
        TableRecord(
            table_name="sys_archive_log",
            owner="platform",
            domain="archive",
            datasource=Datasource.PLATFORM,
            status=TableStatus.ENABLED,
            note="归档执行记录（批次 / 冷化 / 清理 / 销毁留痕；14_01）",
        ),
        TableRecord(
            table_name="sys_archive_record",
            owner="platform",
            domain="archive",
            datasource=Datasource.ARCHIVE,
            status=TableStatus.ENABLED,
            note="归档数据行（归档库 bms_archive 通用行表；14_01）",
        ),
        TableRecord(
            table_name="sys_archive_chain_tail",
            owner="platform",
            domain="archive",
            datasource=Datasource.PLATFORM,
            status=TableStatus.ENABLED,
            note="归档链尾（审计分片删表后按租户留存；14_01）",
        ),
        TableRecord(
            table_name="sys_backup_task",
            owner="platform",
            domain="backup",
            datasource=Datasource.PLATFORM,
            status=TableStatus.ENABLED,
            note="备份任务配置（平台库例外；01_01）",
        ),
        TableRecord(
            table_name="sys_backup_log",
            owner="platform",
            domain="backup",
            datasource=Datasource.PLATFORM,
            status=TableStatus.ENABLED,
            note="备份执行记录（平台库例外；01_01）",
        ),
        TableRecord(
            table_name="sys_recycle_log",
            owner="platform",
            domain="recycle",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="回收站超期清理批次（逐表条数 / 状态 / 耗时 / 保留期；13_01）",
        ),
        # ---- 开放接口服务租户库表（open 域；01_02 落库）----
        TableRecord(
            table_name="sys_webhook",
            owner="open",
            domain="open",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="网络回调订阅（开放接口服务租户库；01_02 落库）",
        ),
        TableRecord(
            table_name="sys_webhook_log",
            owner="open",
            domain="open",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="网络回调推送记录（开放接口服务租户库；01_02 落库）",
        ),
        # ---- 工作流域表（workflow 服务租户库；01_01：四主表 + 四辅助表）----
        TableRecord(
            table_name="wf_process",
            owner="workflow",
            domain="workflow",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="流程定义与版本（草稿 / 发布 / 下架；01_01）",
        ),
        TableRecord(
            table_name="wf_instance",
            owner="workflow",
            domain="workflow",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="流程实例（版本固定 / 四态 / 版本化引擎快照；01_01）",
        ),
        TableRecord(
            table_name="wf_instance_node",
            owner="workflow",
            domain="workflow",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="节点实例 / 结构化节点序列（会签聚合 / 驳回目标；01_01）",
        ),
        TableRecord(
            table_name="wf_task",
            owner="workflow",
            domain="workflow",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="审批待办 / 已办 / 转办 / 截止时间（01_01）",
        ),
        TableRecord(
            table_name="wf_record",
            owner="workflow",
            domain="workflow",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="审批记录（五类动作 / 附件 / 驳回与转办去向 / 幂等；01_01）",
        ),
        TableRecord(
            table_name="wf_process_template",
            owner="workflow",
            domain="workflow",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="产品自持业务流程模板登记与幂等导入结果（01_01）",
        ),
        TableRecord(
            table_name="wf_event_wait",
            owner="workflow",
            domain="workflow",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="定时 / 消息 / 信号事件等待与触发记录（01_01）",
        ),
        TableRecord(
            table_name="wf_task_reminder",
            owner="workflow",
            domain="workflow",
            datasource=Datasource.TENANT,
            status=TableStatus.ENABLED,
            note="待办超时提醒记录与去重（01_01）",
        ),
    )
)
"""表归属登记（单一来源）。

- `TableStatus.ENABLED`：归属已定案且进入迁移链（`chain_tables`）；
- `TableStatus.PLANNED`：归属已定但**未定稿 / 未落库**（骨架表与演示表），不进链，
  随所属阶段补表文件与模型并转 `enabled` 时自动进链（见《数据库开发规范》「迁移与建表口径」）；
- `sys_` 为平台共享前缀，按**表级归属**判定（不再整前缀放行）；
- `domain`：归属业务域标识（`deploy/boundaries/domain_layout.json` 的 `domain_key`；`""` = 不归域，
  仅基础设施表与测试遗留表）；与 `owner` 双字段并存，一致性由静态护栏断言（07C `03_01`）；
- **产品表归属注入（12_04）**：本常量为**平台侧**清单；产品表由产品仓在**装载期**经
  `register_table_records()` 注入，派生（`chain_tables` / `table_owner` / …）与校验一律取
  **合并视图** `table_ownership_view()`（平台清单 + 注入记录，同 `table_name` 同值去重、异值即拒）。
"""

_INJECTED_TABLE_RECORDS: ConcurrentStableList[TableRecord] = ConcurrentStableList()
"""产品侧注入的表归属记录（装载期经 `register_table_records()` 登记；插入序）。"""


def merge_table_records(
    platform_records: ConcurrentStableList[TableRecord] | ConcurrentStableList[TableRecord],
    injected_records: ConcurrentStableList[TableRecord],
) -> ConcurrentStableList[TableRecord]:
    """合并平台表归属清单与产品注入记录（**同 `table_name` 同值去重、异值即拒**；12_04）。

    产品表为**产品自持**（平台侧清单不登记）时按注入登记；若某表同时存在于平台侧清单且
    **逐字段同值**，则去重（保留平台侧一条，避免「表名重复登记」误拒）；**任一字段不同即两条并存**
    ——由 `TableOwnershipRegistry.validate()` 以「表名重复登记」拒绝（fail-closed，不静默取一侧）。

    Args:
        platform_records: 平台侧表归属清单（`TABLE_OWNERSHIP`）。
        injected_records: 产品侧注入记录（应用工厂 `table_records()` 返回值）。

    Returns:
        ConcurrentStableList[TableRecord]: 合并清单（平台清单顺序在前，未命中的注入记录顺延）。
    """
    platform_by_name = ConcurrentStableDict((record.table_name, record) for record in platform_records)
    merged: ConcurrentStableList[TableRecord] = ConcurrentStableList(platform_records)
    for record in injected_records:
        existing = platform_by_name.get(record.table_name)
        if existing is not None and existing == record:
            continue
        merged.add(record)
    return merged


def register_table_records(records: Iterable[TableRecord]) -> None:
    """登记产品侧表归属记录（**装载期**调用；**同值重复登记无操作**，幂等）。

    产品服务在应用装配（`BaseServiceApplicationFactory.table_records()`）与 ops / alembic 装载入口
    调用本函数；登记后 `chain_tables` / `table_owner` 等派生与归属校验即可见产品表。

    Args:
        records: 产品表归属记录（插入序）。
    """
    for record in records:
        if record not in _INJECTED_TABLE_RECORDS:
            _INJECTED_TABLE_RECORDS.add(record)


def injected_table_records() -> ConcurrentStableList[TableRecord]:
    """取已注入的产品表归属记录（插入序）。

    Returns:
        ConcurrentStableList[TableRecord]: 注入记录快照。
    """
    return ConcurrentStableList(_INJECTED_TABLE_RECORDS)


def reset_table_records() -> None:
    """清空已注入的产品表归属记录（**测试隔离用**；不影响 `TABLE_OWNERSHIP`）。"""
    _INJECTED_TABLE_RECORDS.clear()


def table_ownership_view() -> ConcurrentStableList[TableRecord]:
    """取表归属**合并视图**（平台清单 + 产品注入记录）——派生与校验的唯一入口。

    Returns:
        ConcurrentStableList[TableRecord]: 合并清单（平台清单顺序在前）。
    """
    return merge_table_records(TABLE_OWNERSHIP, injected_table_records())


def _owner_label(record: ModuleRecord) -> str:
    """服务目录行的归属标签（`service_key` 优先，缺省回落 `module_key`）。

    Args:
        record: 服务目录登记行。

    Returns:
        str: 归属标签。
    """
    return record.service_key or record.module_key


def known_service_keys() -> ConcurrentStableSet[str]:
    """可作为归属标签的服务标识集合（服务目录标签 ∪ 预留服务标识）。

    Returns:
        ConcurrentStableSet[str]: 归属标签集合（插入序）。
    """
    keys = ConcurrentStableSet(_owner_label(record) for record in service_catalog_view())
    keys.update(RESERVED_SERVICE_KEYS)
    return keys


def service_table_prefixes() -> ConcurrentStableDict[str, ConcurrentStableSet[str]]:
    """服务标识 → 该服务在服务目录登记的表前缀集合（合并视图：平台常量 + 已装载产品行）。

    Returns:
        ConcurrentStableDict[str, ConcurrentStableSet[str]]: 归属标签到前缀集合（插入序）。
    """
    prefixes: ConcurrentStableDict[str, ConcurrentStableSet[str]] = ConcurrentStableDict()
    for record in service_catalog_view():
        label = _owner_label(record)
        existing = prefixes.get(label)
        bucket: ConcurrentStableSet[str] = existing if existing is not None else ConcurrentStableSet()
        bucket.add(record.table_prefix)
        prefixes.set(label, bucket)
    return prefixes


def table_owner(table_name: str) -> str | None:
    """取表名归属（未登记返回 None）。

    Args:
        table_name: 表名。

    Returns:
        str | None: 归属服务标识；基础设施表返回 `*`；未登记返回 None。
    """
    for record in table_ownership_view():
        if record.table_name == table_name:
            return record.owner
    return None


def table_record(table_name: str) -> TableRecord | None:
    """取表归属登记记录（未登记返回 None）。

    Args:
        table_name: 表名。

    Returns:
        TableRecord | None: 登记记录。
    """
    return next((record for record in table_ownership_view() if record.table_name == table_name), None)


def table_domain(table_name: str) -> str | None:
    """取表名归属业务域（未登记返回 None；不归域返回空串）。

    Args:
        table_name: 表名。

    Returns:
        str | None: 归属业务域标识；未登记返回 None，不归域返回 `""`。
    """
    record = table_record(table_name)
    return None if record is None else record.domain


def registered_domains() -> ConcurrentStableSet[str]:
    """归属登记中出现过的业务域集合（不含「不归域」空串）。

    Returns:
        ConcurrentStableSet[str]: 业务域标识集合（插入序）。
    """
    return ConcurrentStableSet(record.domain for record in table_ownership_view() if record.domain != DOMAIN_NONE)


def owned_tables_for_domain(
    domain: str, *, datasource: str | None = None, include_planned: bool = True
) -> ConcurrentStableSet[str]:
    """取某业务域名下的表集合（可按库类别与状态过滤）。

    Args:
        domain: 业务域标识（`domain_key`）。
        datasource: 库类别过滤（`platform` / `tenant` / `archive` / `both`）；None 取全部。
        include_planned: 是否含预留归属（`planned`）。

    Returns:
        ConcurrentStableSet[str]: 表名集合（插入序）。
    """
    return ConcurrentStableSet(
        record.table_name
        for record in table_ownership_view()
        if record.domain == domain
        and (datasource is None or record.datasource == datasource)
        and (include_planned or record.status == TableStatus.ENABLED)
    )


def owned_tables_for(
    service: str, *, datasource: str | None = None, include_planned: bool = True
) -> ConcurrentStableSet[str]:
    """取某服务名下的表集合（可按库类别与状态过滤）。

    Args:
        service: 服务标识（归属标签）。
        datasource: 库类别过滤（`platform` / `tenant` / `archive` / `both`）；None 取全部。
        include_planned: 是否含预留归属（`planned`）。

    Returns:
        ConcurrentStableSet[str]: 表名集合（插入序）。
    """
    return ConcurrentStableSet(
        record.table_name
        for record in table_ownership_view()
        if record.owner == service
        and (datasource is None or record.datasource == datasource)
        and (include_planned or record.status == TableStatus.ENABLED)
    )


def infrastructure_tables() -> ConcurrentStableSet[str]:
    """基础设施表集合（每服务自有，不参与跨服务归属判定）。

    Returns:
        ConcurrentStableSet[str]: 表名集合（插入序）。
    """
    return ConcurrentStableSet(
        record.table_name
        for record in table_ownership_view()
        if record.owner == OWNER_EVERY_SERVICE and record.datasource == Datasource.BOTH
    )


def series_tables(domain: str, datasource: str) -> ConcurrentStableSet[str]:
    """取该业务域迁移清单 / 自动建表的**目标表集**（归属登记按域派生）。

    口径（07C `03_02`）：
    - **只含本域的表**：`domain` 命中且 `status = enabled`；`planned` 不参与，转 `enabled` 时
      自动进清单；
    - **基础设施表不进域清单**（每库一份、不归属任何业务域，架构 39 §4.1 例外）——由部署单元级
      建表集（`unit_tables`）追加；
    - 目标表集与「已有模型」取交集后才是实际建表集（见 `db/migration.py::series_metadata`）。

    Args:
        domain: 业务域标识（`domain_key`；空串表示不归域，返回空集）。
        datasource: 库类别（`platform` / `tenant` / `archive`）。

    Returns:
        ConcurrentStableSet[str]: 表名集合（插入序）。
    """
    if not domain:
        return ConcurrentStableSet()
    return ConcurrentStableSet(
        record.table_name
        for record in table_ownership_view()
        if record.domain == domain and record.datasource == datasource and record.status == TableStatus.ENABLED
    )


def unit_tables(unit_domains: Iterable[str], datasource: str) -> ConcurrentStableSet[str]:
    """取部署单元的**建表集**：所含各域表集并集 + 基础设施表（`platform` / `tenant` 库类别）。

    Args:
        unit_domains: 该单元所含业务域标识集合。
        datasource: 库类别。

    Returns:
        ConcurrentStableSet[str]: 表名集合（插入序；基础设施表在后）。
    """
    tables: ConcurrentStableSet[str] = ConcurrentStableSet()
    for domain in unit_domains:
        tables.update(series_tables(domain, datasource))
    if datasource == Datasource.ARCHIVE:
        return tables
    tables.update(
        record.table_name
        for record in table_ownership_view()
        if record.owner == OWNER_EVERY_SERVICE
        and record.datasource in (datasource, Datasource.BOTH)
        and record.status == TableStatus.ENABLED
    )
    return tables


def table_names() -> ConcurrentStableSet[str]:
    """全部已登记表名。

    Returns:
        ConcurrentStableSet[str]: 表名集合（插入序）。
    """
    return ConcurrentStableSet(record.table_name for record in table_ownership_view())


def registered_services() -> ConcurrentStableSet[str]:
    """有表登记在册的服务标识（含预留）。

    Returns:
        ConcurrentStableSet[str]: 服务标识集合（插入序）。
    """
    return ConcurrentStableSet(record.owner for record in table_ownership_view() if record.owner != OWNER_EVERY_SERVICE)


def _duplicates(values: ConcurrentStableList[str]) -> ConcurrentStableList[str]:
    """取重复值（保持首次出现顺序）。

    Args:
        values: 待检查值列表（插入序）。

    Returns:
        ConcurrentStableList[str]: 重复出现的值（插入序）。
    """
    counter = Counter(values)
    seen: ConcurrentStableSet[str] = ConcurrentStableSet()
    result: ConcurrentStableList[str] = ConcurrentStableList()
    for value in values:
        if counter[value] > 1 and value not in seen:
            seen.add(value)
            result.add(value)
    return result


class TableOwnershipRegistry(BaseFrameworkObject):
    """表归属校验 / 清单查询（离线，与服务目录校验同源模式）。"""

    def __init__(self, tables: ConcurrentStableList[TableRecord] | None = None) -> None:
        """初始化。

        Args:
            tables: 归属清单（插入序）；默认取**合并视图**（平台清单 + 产品注入记录）。
        """
        self._tables: ConcurrentStableList[TableRecord] = (
            table_ownership_view() if tables is None else ConcurrentStableList(tables)
        )

    def list_tables(
        self,
        *,
        owner: str | None = None,
        datasource: str | None = None,
        status: str | None = None,
    ) -> ConcurrentStableList[TableRecord]:
        """返回归属清单（可按归属 / 库类别 / 状态筛选）。

        Args:
            owner: 归属服务标识过滤；None 返回全部。
            datasource: 库类别过滤；None 返回全部。
            status: 状态过滤；None 返回全部。

        Returns:
            ConcurrentStableList[TableRecord]: 归属记录列表（插入序）。
        """
        result = self._tables
        if owner is not None:
            result = ConcurrentStableList(record for record in result if record.owner == owner)
        if datasource is not None:
            result = ConcurrentStableList(record for record in result if record.datasource == datasource)
        if status is not None:
            result = ConcurrentStableList(record for record in result if record.status == status)
        return ConcurrentStableList(result)

    def validate(self, *, domain_services: ConcurrentStableDict[str, str] | None = None) -> ConcurrentStableList[str]:
        """校验归属清单：表名唯一与格式 + 归属 / 库类别 / 状态合法 + 归属域合法 + 前缀归属一致。

        Args:
            domain_services: 业务域 → 承载服务映射（取自域布局声明）；None 时只校验域标识形态，
                不校验「域已登记 + owner 与承载服务一致」（运行期不读部署期声明）。

        Returns:
            ConcurrentStableList[str]: 非法明细；空列表表示通过。
        """
        errors: ConcurrentStableList[str] = ConcurrentStableList()
        for record in self._tables:
            errors.update(self._validate_record(record, domain_services))
        names = ConcurrentStableList(record.table_name for record in self._tables)
        for duplicate in _duplicates(names):
            errors.add(f"表名重复登记：{duplicate}")
        return errors

    def _validate_record(
        self, record: TableRecord, domain_services: ConcurrentStableDict[str, str] | None
    ) -> ConcurrentStableList[str]:
        """校验单条归属记录。

        Args:
            record: 归属记录。
            domain_services: 业务域 → 承载服务映射（None 表示不做成员校验）。

        Returns:
            ConcurrentStableList[str]: 非法明细。
        """
        errors: ConcurrentStableList[str] = ConcurrentStableList()
        name = record.table_name
        if not _TABLE_NAME_RE.match(name):
            errors.add(f"{name}：表名非法")
        services = known_service_keys()
        if record.owner != OWNER_EVERY_SERVICE and record.owner not in services:
            errors.add(f"{name}：归属服务未登记（{record.owner}）")
        if record.owner == OWNER_EVERY_SERVICE and record.datasource != Datasource.BOTH:
            errors.add(f"{name}：`{OWNER_EVERY_SERVICE}` 归属须为 `both` 库类别（现 {record.datasource}）")
        if record.datasource not in tuple(Datasource):
            errors.add(f"{name}：库类别非法（{record.datasource}）")
        elif record.datasource == Datasource.BOTH and record.owner != OWNER_EVERY_SERVICE:
            errors.add(f"{name}：`both` 库类别仅限「每服务自有」基础设施表")
        if record.status not in tuple(TableStatus):
            errors.add(f"{name}：状态非法（{record.status}）")
        errors.update(self._validate_domain(record, domain_services))
        errors.update(self._validate_prefix(record))
        return errors

    def _validate_domain(
        self, record: TableRecord, domain_services: ConcurrentStableDict[str, str] | None
    ) -> ConcurrentStableList[str]:
        """校验归属业务域：不归域范围 / 标识形态 / 已登记 / 与 `owner` 一致（07C `03_01`）。

        Args:
            record: 归属记录。
            domain_services: 业务域 → 承载服务映射（None 表示不做成员校验）。

        Returns:
            ConcurrentStableList[str]: 非法明细。
        """
        name = record.table_name
        no_domain = record.owner == OWNER_EVERY_SERVICE or name in NO_DOMAIN_TABLES
        if no_domain:
            if record.domain != DOMAIN_NONE:
                return ConcurrentStableList([f"{name}：基础设施表 / 不归域表不得登记业务域（现 {record.domain}）"])
            return ConcurrentStableList()
        if record.domain == DOMAIN_NONE:
            return ConcurrentStableList([f"{name}：未登记归属业务域"])
        if not _DOMAIN_KEY_RE.match(record.domain):
            return ConcurrentStableList([f"{name}：归属业务域标识非法（{record.domain}）"])
        if domain_services is None:
            return ConcurrentStableList()
        carrier = domain_services.get(record.domain)
        if carrier is None:
            return ConcurrentStableList([f"{name}：归属业务域未登记（{record.domain}）"])
        if carrier != record.owner:
            return ConcurrentStableList(
                [f"{name}：归属业务域 {record.domain} 由 {carrier} 承载，与归属服务 {record.owner} 不一致"]
            )
        return ConcurrentStableList()

    def _validate_prefix(self, record: TableRecord) -> ConcurrentStableList[str]:
        """校验表名前缀归属（`sys_` 共享前缀与无前缀表跳过）。

        Args:
            record: 归属记录。

        Returns:
            ConcurrentStableList[str]: 非法明细。
        """
        name = record.table_name
        if "_" not in name or name.startswith(_SHARED_TABLE_PREFIX):
            return ConcurrentStableList()
        prefix = f"{name.split('_', 1)[0]}_"
        prefixes = service_table_prefixes().get(record.owner, ConcurrentStableSet())
        if prefix not in prefixes:
            return ConcurrentStableList(
                [f"{name}：表前缀 {prefix} 不属于归属服务 {record.owner}（已登记前缀 {sorted(prefixes) or '无'}）"]
            )
        return ConcurrentStableList()


def validate_table_ownership(
    ownership: ConcurrentStableList[TableRecord],
    records: ConcurrentStableList[TableRecord],
) -> ConcurrentStableList[str]:
    """接库表归属校验（启动 / CI 共用）：库内校验 + 与清单双向对账。

    Args:
        ownership: 归属清单（`TABLE_OWNERSHIP`；插入序）。
        records: 库中未软删行转换结果（`TableRecord.from_row`；插入序）。

    Returns:
        ConcurrentStableList[str]: 冲突 / 非法明细；空列表表示通过。
    """
    errors = TableOwnershipRegistry(records).validate()
    errors.update(_diff_ownership(ownership, records))
    return errors


def _diff_ownership(
    ownership: Iterable[TableRecord], records: ConcurrentStableList[TableRecord]
) -> ConcurrentStableList[str]:
    """清单与库记录双向对账（缺行 / 清单外行 / 字段不符）。

    Args:
        ownership: 归属清单（仅迭代）。
        records: 库中未软删行转换结果（插入序）。

    Returns:
        ConcurrentStableList[str]: 对账明细。
    """
    expected = ConcurrentStableDict((record.table_name, record) for record in ownership)
    actual = ConcurrentStableDict((record.table_name, record) for record in records)
    errors: ConcurrentStableList[str] = ConcurrentStableList()
    for name in sorted(actual.keys() - expected.keys()):
        errors.add(f"库中登记行不在清单：{name}")
    for name in sorted(expected.keys() - actual.keys()):
        errors.add(f"库中缺登记行：{name}")
    for name in sorted(expected.keys() & actual.keys()):
        for field in ("owner", "domain", "datasource", "status", "note"):
            expected_value = getattr(expected[name], field)
            actual_value = getattr(actual[name], field)
            if expected_value != actual_value:
                errors.add(f"{name}：{field} 与清单不一致（库 {actual_value!r}，清单 {expected_value!r}）")
    return errors

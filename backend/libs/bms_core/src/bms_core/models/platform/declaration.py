"""产品声明注册表模型（07B `02_06`）：跨产品协同十一类声明的**权威落点**。

十张表（一表一类；表单类为表单行 + 字段行两表），与既有 `sys_module`（服务行）/ `sys_product`
（产品档案）共同构成注册表：

| 表 | 承载 |
| --- | --- |
| `sys_product_route` | 产品级路由（前端命名空间 / 网关路由） |
| `sys_data_source` | 数据源声明（字典 / 参考数据） |
| `sys_collaboration` | 能力声明（第五类记录） |
| `sys_collaboration_usage` | 消费方使用声明（第八类记录） |
| `sys_seed` | 数据种子声明（第六类记录） |
| `sys_errcode` | 错误码声明（第七类记录） |
| `sys_domain` | 业务域声明（第九类记录；07B `04_02` 重开） |
| `sys_scope_resource_type` | 作用域资源类型声明（第十类记录；07D `01_01`） |
| `sys_product_form` | 产品表单声明（第十一类记录；07B `02_08`） |
| `sys_product_form_field` | 产品表单字段声明（第十一类记录的明细；07B `02_08`） |

口径：

- 归属：各表归 `platform` 服务、库类别 `platform`（链 `platform:platform`，库 `bms_platform`），
  由 `bms_core/services/table_registry.py::TABLE_OWNERSHIP` 单一来源登记；
- 写入口**唯一**：产品注册通道（`PUT /api/v1/internal/declarations`）与平台自身清单注册；
- 退役不删行：本次全量注册未出现的记录置 `status = retired`，历史保留；
- `content_hash` 用于「内容未变不写」与变更检测；
- 表结构以《数据库设计》数据表文件为唯一事实源（`sys_*.md`）。
"""

from datetime import datetime

from sqlalchemy import CHAR, BigInteger, Boolean, DateTime, Index, Integer, SmallInteger, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from bms_core.models.base import BaseModel, SnowflakeId

__all__ = [
    "SysCollaboration",
    "SysCollaborationUsage",
    "SysDataSource",
    "SysDomain",
    "SysErrcode",
    "SysProductForm",
    "SysProductFormField",
    "SysProductRoute",
    "SysScopeResourceType",
    "SysSeed",
]


class SysProductRoute(BaseModel):
    """产品级路由声明（`sys_product_route`）：产品键 → 域段 → 承载服务键。"""

    __tablename__ = "sys_product_route"
    __table_args__ = (
        UniqueConstraint("product_key", "domain", "deleted_at", name="uq_sys_product_route_product_domain_deleted_at"),
        UniqueConstraint("domain", "deleted_at", name="uq_sys_product_route_domain_deleted_at"),
        UniqueConstraint("service_key", "deleted_at", name="uq_sys_product_route_service_deleted_at"),
    )

    product_key: Mapped[str] = mapped_column(String(32), comment="产品键（声明方）")
    domain: Mapped[str] = mapped_column(String(64), comment="域段（前端命名空间段，取产品键）")
    service_key: Mapped[str] = mapped_column(String(64), comment="承载服务键")
    description: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="说明")
    status: Mapped[str] = mapped_column(String(16), default="enabled", comment="状态（enabled/retired）")
    content_hash: Mapped[str] = mapped_column(CHAR(64), comment="声明要素稳定哈希（未变不写）")


class SysDataSource(BaseModel):
    """数据源声明（`sys_data_source`）：字典 / 参考数据的取数登记。"""

    __tablename__ = "sys_data_source"
    __table_args__ = (
        UniqueConstraint("data_source_key", "deleted_at", name="uq_sys_data_source_key_deleted_at"),
        Index("idx_sys_data_source_product_status", "product_key", "status"),
    )

    data_source_key: Mapped[str] = mapped_column(String(64), comment="数据源键（前端与后端共用标识）")
    product_key: Mapped[str] = mapped_column(String(32), comment="声明方产品键")
    name: Mapped[str] = mapped_column(String(64), comment="显示名")
    kind: Mapped[str] = mapped_column(String(16), default="dict", comment="数据源类型（dict/tree/remote）")
    data_source: Mapped[str] = mapped_column(String(128), comment="取数实现标识（如 {产品}.{域}.{表}）")
    origin: Mapped[str] = mapped_column(String(16), default="product", comment="来源（platform/product）")
    path: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="提供方访问面路径")
    allowlist: Mapped[str | None] = mapped_column(Text, nullable=True, comment="允许下发字段（JSON 数组）")
    cascade: Mapped[bool] = mapped_column(Boolean, default=False, comment="是否级联取数")
    strategies: Mapped[str | None] = mapped_column(Text, nullable=True, comment="取数策略（JSON 数组）")
    quota_dimensions: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="配额维度键（JSON 数组；kind=quota）"
    )
    quota_unit: Mapped[str | None] = mapped_column(
        String(16), nullable=True, comment="配额单位（count/bytes/qps/rpm/percent）"
    )
    quota_period: Mapped[str | None] = mapped_column(
        String(16), nullable=True, comment="配额周期（none/hour/day/month）"
    )
    quota_soft_limit: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="配额软限（告警线）")
    quota_hard_limit: Mapped[int | None] = mapped_column(BigInteger, nullable=True, comment="配额硬限（拒绝线）")
    status: Mapped[str] = mapped_column(String(16), default="enabled", comment="状态（enabled/retired）")
    content_hash: Mapped[str] = mapped_column(CHAR(64), comment="声明要素稳定哈希（未变不写）")


class SysCollaboration(BaseModel):
    """能力声明（`sys_collaboration`）：第五类记录，能力视图与取址的唯一来源。"""

    __tablename__ = "sys_collaboration"
    __table_args__ = (
        UniqueConstraint("name", "deleted_at", name="uq_sys_collaboration_name_deleted_at"),
        Index("idx_sys_collaboration_product_status", "product_key", "status"),
        Index("idx_sys_collaboration_domain_status", "domain", "status"),
    )

    name: Mapped[str] = mapped_column(String(128), comment="能力名（{产品}.{业务域}.{能力}，全局唯一）")
    product_key: Mapped[str] = mapped_column(String(32), comment="声明方产品键（提供方）")
    domain: Mapped[str] = mapped_column(String(64), comment="提供方业务域（须在域布局登记）")
    kind: Mapped[str] = mapped_column(String(16), comment="访问面类别（read/write/txn-branch/dataset/codes）")
    contract_version: Mapped[str] = mapped_column(String(16), comment="随提供方服务契约版本")
    path: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="访问面路径模板（codes 为空）")
    branch_id: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="事务分支标识（txn-branch）")
    branch_op: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="事务分支动作名（txn-branch）")
    data_source_key: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="关联数据源键（dataset）")
    permission_codes: Mapped[str | None] = mapped_column(Text, nullable=True, comment="业务码/权限码集合（JSON 数组）")
    frontend_prefix: Mapped[str | None] = mapped_column(String(32), nullable=True, comment="前端命名空间域段")
    default_consumers: Mapped[str | None] = mapped_column(Text, nullable=True, comment="默认分配消费方（JSON 数组）")
    replacement: Mapped[str | None] = mapped_column(String(128), nullable=True, comment="替代能力名（deprecated 必填）")
    status: Mapped[str] = mapped_column(
        String(16), default="enabled", comment="状态（enabled/disabled/deprecated/retired）"
    )
    content_hash: Mapped[str] = mapped_column(CHAR(64), comment="声明要素稳定哈希（未变不写）")


class SysDomain(BaseModel):
    """业务域声明（`sys_domain`）：第九类记录，域布局的权威落点（07B `04_02` 重开）。

    域布局从「独立 `deploy/boundaries/domain_layout.json` 文件」改为「产品自持声明」后，
    域信息随注册通道到达平台；`domain_layout.json` 降为**本仓清单渲染的生成物**。
    """

    __tablename__ = "sys_domain"
    __table_args__ = (
        UniqueConstraint("product_key", "domain_key", "deleted_at", name="uq_sys_domain_owner_key_deleted_at"),
        UniqueConstraint("domain_key", "deleted_at", name="uq_sys_domain_key_deleted_at"),
    )

    product_key: Mapped[str] = mapped_column(String(32), comment="声明方产品键")
    domain_key: Mapped[str] = mapped_column(String(64), comment="业务域标识（全局唯一）")
    service_key: Mapped[str] = mapped_column(String(64), comment="承载服务键（恒不变）")
    status: Mapped[str] = mapped_column(
        String(16), default="placement", comment="布局状态（placement/legacy/planned/retired）"
    )
    paths: Mapped[str | None] = mapped_column(Text, nullable=True, comment="域代码路径（JSON 数组，相对仓库根）")
    public_api: Mapped[str | None] = mapped_column(Text, nullable=True, comment="域公共出口模块名（JSON 数组，≤1）")
    content_hash: Mapped[str] = mapped_column(CHAR(64), comment="声明要素稳定哈希（未变不写）")


class SysCollaborationUsage(BaseModel):
    """消费方使用声明（`sys_collaboration_usage`）：第八类记录，声明方即消费方。"""

    __tablename__ = "sys_collaboration_usage"
    __table_args__ = (
        UniqueConstraint(
            "product_key",
            "capability_name",
            "deleted_at",
            name="uq_sys_collaboration_usage_owner_name_deleted_at",
        ),
        Index("idx_sys_collaboration_usage_capability", "capability_name", "status"),
    )

    product_key: Mapped[str] = mapped_column(String(32), comment="声明方（＝消费方）产品键")
    capability_name: Mapped[str] = mapped_column(String(128), comment="被消费能力名")
    degrade: Mapped[str] = mapped_column(String(16), default="none", comment="降级模式（none/empty/stale）")
    reason: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="降级理由")
    status: Mapped[str] = mapped_column(String(16), default="enabled", comment="状态（enabled/retired）")
    content_hash: Mapped[str] = mapped_column(CHAR(64), comment="声明要素稳定哈希（未变不写）")


class SysSeed(BaseModel):
    """数据种子声明（`sys_seed`）：第六类记录，执行归平台统一编排。"""

    __tablename__ = "sys_seed"
    __table_args__ = (
        UniqueConstraint("name", "deleted_at", name="uq_sys_seed_name_deleted_at"),
        Index("idx_sys_seed_product_status", "product_key", "status"),
        Index("idx_sys_seed_select", "owner_level", "db_kind", "status"),
    )

    name: Mapped[str] = mapped_column(String(64), comment="种子名（与平台自身种子共用命名空间）")
    product_key: Mapped[str] = mapped_column(String(32), comment="声明方产品键")
    service: Mapped[str] = mapped_column(String(64), comment="执行服务键（XA 分支参与方）")
    db_key: Mapped[str] = mapped_column(String(64), comment="目标库键（支持 {tenant} 占位）")
    module: Mapped[str] = mapped_column(String(255), comment="入口模块点分路径")
    entry: Mapped[str] = mapped_column(String(64), comment="入口函数名")
    op: Mapped[str | None] = mapped_column(String(64), nullable=True, comment="分支操作名（缺省同 name）")
    after: Mapped[str | None] = mapped_column(Text, nullable=True, comment="依赖种子名（JSON 数组）")
    description: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="说明")
    tables: Mapped[str | None] = mapped_column(Text, nullable=True, comment="目标表 → 自然键（JSON 对象）")
    kind: Mapped[str] = mapped_column(String(8), default="code", comment="载体（data/code）")
    data_file: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="数据文件相对路径")
    code_reason: Mapped[str | None] = mapped_column(String(500), nullable=True, comment="代码例外理由")
    declared_version: Mapped[int] = mapped_column(Integer, default=1, comment="声明版本戳（非乐观锁）")
    policy: Mapped[str] = mapped_column(String(16), default="", comment="幂等口径（insert_only/correct/retirable）")
    preserve: Mapped[str | None] = mapped_column(Text, nullable=True, comment="不覆盖的运行期列（JSON 数组）")
    environments: Mapped[str] = mapped_column(String(128), default="", comment="适用环境（逗号分隔）")
    owner_level: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="归属层级")
    db_kind: Mapped[str | None] = mapped_column(String(16), nullable=True, comment="目标库类别")
    status: Mapped[str] = mapped_column(String(16), default="enabled", comment="状态（enabled/retired）")
    content_hash: Mapped[str] = mapped_column(CHAR(64), comment="声明要素稳定哈希（未变不写）")


class SysErrcode(BaseModel):
    """错误码声明（`sys_errcode`）：第七类记录，渲染与手册导出的来源。"""

    __tablename__ = "sys_errcode"
    __table_args__ = (
        UniqueConstraint("code", "deleted_at", name="uq_sys_errcode_code_deleted_at"),
        Index("idx_sys_errcode_product_status", "product_key", "status"),
        Index("idx_sys_errcode_segment", "segment", "status"),
    )

    code: Mapped[int] = mapped_column(Integer, comment="错误码（6 位 = 2 位段 + 4 位序号）")
    product_key: Mapped[str] = mapped_column(String(32), comment="声明方产品键")
    segment: Mapped[str] = mapped_column(String(2), comment="段位（取自服务行 errcode_segment）")
    domain: Mapped[str] = mapped_column(String(64), comment="所属业务域")
    http_status: Mapped[int] = mapped_column(SmallInteger, comment="渲染用 HTTP 状态码")
    message_key: Mapped[str] = mapped_column(String(128), comment="文案键（<product>.error.<snake>）")
    severity: Mapped[str] = mapped_column(String(16), comment="严重级（info/warning/error）")
    description: Mapped[str | None] = mapped_column(String(255), nullable=True, comment="中文描述（回退与审计读用）")
    status: Mapped[str] = mapped_column(String(16), default="enabled", comment="状态（enabled/retired）")
    maps_from: Mapped[str | None] = mapped_column(
        Text, nullable=True, comment="承接的基座码（JSON 整数数组；07D 02_02）"
    )
    content_hash: Mapped[str] = mapped_column(CHAR(64), comment="声明要素稳定哈希（未变不写）")
    parent_id: Mapped[int | None] = mapped_column(
        SnowflakeId, nullable=True, comment="上级明细 ID（自引用同表 id；顶层 NULL）"
    )


class SysScopeResourceType(BaseModel):
    """作用域资源类型声明（`sys_scope_resource_type`）：第十类记录，三级作用域第三级约束（07D `01_01`）。

    - **声明态与运营态分列**：`status` 由声明写（enabled / disabled / retired），`admin_status` 只由
      运营期停用接口写——声明重放不覆盖运营态，避免「下次注册把紧急停用冲回来」；
    - **不落 `module_key` 列**：模块键与类型短名由 `resource_type_key`（`{module_key}.{kind}`）前缀派生，
      单一事实源，避免幂等漂移；
    - `declaration_version` 为声明版本（内容变更 +1，注册通道派生），与 `BaseModel.version`（乐观锁）无关。
    """

    __tablename__ = "sys_scope_resource_type"
    __table_args__ = (
        UniqueConstraint("resource_type_key", "deleted_at", name="uq_sys_scope_resource_type_key_deleted_at"),
    )

    resource_type_key: Mapped[str] = mapped_column(String(128), comment="类型标识（{module_key}.{kind}，全局唯一）")
    name: Mapped[str] = mapped_column(String(64), comment="显示名（人读，如「主题」）")
    name_pattern: Mapped[str] = mapped_column(String(128), comment="resource_key 取值正则")
    max_length: Mapped[int] = mapped_column(Integer, default=64, comment="resource_key 最大长度（1~255）")
    retention_days: Mapped[int] = mapped_column(Integer, default=0, comment="保留期（天；0=永久保留）")
    removal_policy: Mapped[str] = mapped_column(
        String(16), default="archive", comment="到期处置（archive 归档 / purge 物理删除）"
    )
    product_key: Mapped[str] = mapped_column(String(32), comment="声明方产品键（跨库逻辑外键 → sys_product）")
    status: Mapped[str] = mapped_column(
        String(16), default="enabled", comment="声明态（enabled/disabled/retired；退役由未声明表达）"
    )
    admin_status: Mapped[str] = mapped_column(
        String(16), default="enabled", comment="运营态（enabled/disabled；声明重放不写）"
    )
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, comment="最近运营期停用时间（UTC）")
    disabled_by: Mapped[int | None] = mapped_column(
        SnowflakeId, nullable=True, comment="停用操作人（平台租户 sys_user.id）"
    )
    declaration_version: Mapped[int] = mapped_column(Integer, default=1, comment="声明版本（内容变更 +1）")
    content_hash: Mapped[str] = mapped_column(CHAR(64), comment="声明要素稳定哈希（未变不写）")


class SysProductForm(BaseModel):
    """产品表单声明（`sys_product_form`）：第十一类记录，业务码 + 表单（07B `02_08`）。

    字段明细落 `sys_product_form_field`（按业务码关联，不设 `mid`）。本表是**声明要素**的权威
    落点；平台主表 `sys_business` / `sys_form` 由平台通用种子按声明落地。
    """

    __tablename__ = "sys_product_form"
    __table_args__ = (
        UniqueConstraint("product_key", "code", "deleted_at", name="uq_sys_product_form_owner_code_deleted_at"),
        UniqueConstraint("code", "deleted_at", name="uq_sys_product_form_code_deleted_at"),
    )

    product_key: Mapped[str] = mapped_column(String(32), comment="声明方产品键")
    code: Mapped[str] = mapped_column(String(64), comment="业务码（`sys_business.code`；全局唯一）")
    name: Mapped[str] = mapped_column(String(128), comment="业务码显示名")
    declared_form_key: Mapped[str] = mapped_column(
        String(64), comment="声明的表单键（清单 `form_key` 落库；`form_key` 系统字段只落业务实体表）"
    )
    component: Mapped[str | None] = mapped_column(
        String(255), nullable=True, comment="表单视图组件标识（空 = 只读投影）"
    )
    status: Mapped[str] = mapped_column(
        String(16), default="enabled", comment="声明态（enabled/disabled/retired；退役由未声明表达）"
    )
    content_hash: Mapped[str] = mapped_column(CHAR(64), comment="声明要素稳定哈希（含字段明细；未变不写）")


class SysProductFormField(BaseModel):
    """产品表单字段声明（`sys_product_form_field`）：第十一类记录的明细（07B `02_08`）。

    归属按**业务码**关联主表（`form_code`），不设 `mid`——《数据规范》「按业务码关联的子表不设 `mid`」。
    """

    __tablename__ = "sys_product_form_field"
    __table_args__ = (
        UniqueConstraint(
            "product_key",
            "form_code",
            "field_key",
            "deleted_at",
            name="uq_sys_product_form_field_owner_code_key_deleted_at",
        ),
    )

    product_key: Mapped[str] = mapped_column(String(32), comment="声明方产品键")
    form_code: Mapped[str] = mapped_column(
        String(64), index=True, comment="所属业务码（逻辑外键 → sys_product_form.code）"
    )
    field_key: Mapped[str] = mapped_column(String(64), comment="字段键（同一表单内唯一）")
    name: Mapped[str] = mapped_column(String(128), comment="字段名（默认文案）")
    type: Mapped[str] = mapped_column(String(32), comment="字段类型语义键（须在字段类型注册表内）")
    sort: Mapped[int] = mapped_column(Integer, default=0, comment="展示顺序（升序）")
    status: Mapped[str] = mapped_column(
        String(16), default="enabled", comment="声明态（enabled/disabled/retired；退役由未声明表达）"
    )

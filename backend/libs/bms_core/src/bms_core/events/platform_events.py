"""平台默认事件契约：架构《接口与集成》「事件模型清单」平台域部分的机读声明（v1.0.0）。

- 覆盖平台域事件（`sys` / `wf` / `file` / `notification` / `tenant` / `identity` 事件域）；
- 产品域事件（`pur` / `pay` / `sale` / `wh` / `sup` / `cw`）由产品仓库随服务实现声明，本模块不代声明；
- 字段取「事件模型清单」的「主要载荷」列（字段级规格为对外契约，新增只增不删、必须可选）；
- **租户事件**（`tenant.created` / `tenant.suspended` / `tenant.activated` / `tenant.deleted`）契约版本 `2.2.0`：
  负载租户位由 `tenant_code` 改 `tenant_id`（雪花 id 十进制字符串）；`2.1.0` 增可选 `version` 与 `tenant.deleted`；
  `2.2.0` 只给 `tenant.deleted` 增可选 `purge_at` / `reason`（两步注销：停写不授权删数据），
  并另立 `tenant.purged` `1.0.0`（平台已物理清理，此刻才授权产品删数据）；
- 经 `register_platform_event_contracts()` 幂等登记进默认注册表（应用装配与快照 CLI 共用）。

> 事件命名规则（首段为已登记事件域）见《命名规范》「基础设施命名」节；契约规则见
> `bms_core/events/contracts.py` 与《后端开发规范》「事件与任务规范」节。
"""

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableFrozenDict, ConcurrentStableList
from bms_core.events.contracts import (
    EventContract,
    EventContractRegistry,
    EventFieldSpec,
    EventSubscription,
    default_event_contract_registry,
)

__all__ = [
    "PLATFORM_EVENT_CONTRACTS",
    "PLATFORM_EVENT_SUBSCRIPTIONS",
    "TENANT_ID_PAYLOAD_KEY",
    "register_platform_event_contracts",
]

_STRING_REQUIRED = EventFieldSpec(type="string", required=True)
_STRING_OPTIONAL = EventFieldSpec(type="string")
_OBJECT_OPTIONAL = EventFieldSpec(type="object")
_INTEGER_REQUIRED = EventFieldSpec(type="integer", required=True)
_INTEGER_OPTIONAL = EventFieldSpec(type="integer")
_BOOLEAN_REQUIRED = EventFieldSpec(type="boolean", required=True)

TENANT_ID_PAYLOAD_KEY = "tenant_id"
"""平台事件负载中「租户主键」的键名（雪花 id 十进制字符串；**跨服务契约键**）。

与事件信封 `EventEnvelope.tenant_id` 同名同值——信封与负载的租户位统一表达；对象侧字段为
`TenantContext.tenant_id`，事件侧以本常量为单一来源。取代原 `tenant_code`（租户编码）负载键
（三条租户事件契约升主版本 `2.0.0`）。
"""

_TENANT_EVENT_VERSION = "2.2.0"
"""租户事件契约版本：`2.0.0` 把负载租户位由 `tenant_code`（编码）改 `tenant_id`（雪花 id，破坏性变更升主版本）；
`2.1.0` 增可选 `version`（版本戳）并新增 `tenant.deleted`；`2.2.0` 只给 `tenant.deleted` 增可选
`purge_at`（保留期截止）/ `reason`（注销原因）——主版本内只增不删，订阅方按主版本兼容。"""

_TENANT_PURGED_VERSION = "1.0.0"
"""`tenant.purged` 契约版本（独立事件：与状态类租户事件分属不同语义族，见任务 `04_03`）。"""

_USER_PAYLOAD: ConcurrentStableDict[str, EventFieldSpec] = ConcurrentStableDict(
    {
        "user_id": _STRING_REQUIRED,
        "username": _STRING_REQUIRED,
        "status": _STRING_REQUIRED,
    }
)
"""用户事件载荷：**不含 `dept_id`**（用户＝系统账号不落部门 / 岗位字段，关系归产品主数据域，需求 `07-11`）。"""

_USER_EVENT_VERSION = "2.0.0"
"""用户事件契约版本：载荷删除 `dept_id`（破坏性变更，升主版本；随需求 `07-11`）。"""

_HELP_ARTICLE_PAYLOAD: ConcurrentStableDict[str, EventFieldSpec] = ConcurrentStableDict(
    {
        "article_id": _STRING_REQUIRED,
        "category_id": _STRING_OPTIONAL,
        "target_key": _STRING_OPTIONAL,
    }
)

_TENANT_PAYLOAD: ConcurrentStableDict[str, EventFieldSpec] = ConcurrentStableDict(
    {
        TENANT_ID_PAYLOAD_KEY: _STRING_REQUIRED,
        "db_key": _STRING_REQUIRED,
        "status": _STRING_REQUIRED,
        # 版本戳（`sys_tenant.version` 乐观锁值）：业务级幂等键的第三段；旧生产者可不带（按 0 处理）。
        "version": _INTEGER_OPTIONAL,
    }
)

_TENANT_DELETED_PAYLOAD: ConcurrentStableDict[str, EventFieldSpec] = ConcurrentStableDict(
    {
        **_TENANT_PAYLOAD,
        # 保留期截止（ISO8601 UTC 字符串；归档未就绪时不写，产品据此展示「何时清理」）
        "purge_at": _STRING_OPTIONAL,
        "reason": _STRING_OPTIONAL,
    }
)
"""`tenant.deleted` 载荷：租户族公共字段 + 注销专属可选字段（**不并入 `_TENANT_PAYLOAD`**，
避免 created / suspended / activated 平白获得无意义字段）。"""

_TENANT_PURGED_PAYLOAD: ConcurrentStableDict[str, EventFieldSpec] = ConcurrentStableDict(
    {
        TENANT_ID_PAYLOAD_KEY: _STRING_REQUIRED,
        "db_key": _STRING_REQUIRED,
        "status": _STRING_REQUIRED,
        # 逐库清理结果计数：产品可据 failed_services 判「平台没清干净」而非误以为可删数据
        "dropped_services": _INTEGER_OPTIONAL,
        "failed_services": _INTEGER_OPTIONAL,
    }
)
"""`tenant.purged` 载荷：物理清理完成（**此刻才授权产品删数据**）。"""

PLATFORM_EVENT_CONTRACTS: ConcurrentStableList[EventContract] = ConcurrentStableList(
    (
        EventContract(
            event_type="sys.user.created",
            subscribable=True,
            description="用户创建后",
            fields=ConcurrentStableFrozenDict(_USER_PAYLOAD),
            version=_USER_EVENT_VERSION,
        ),
        EventContract(
            event_type="sys.user.updated",
            subscribable=True,
            description="用户修改后",
            fields=ConcurrentStableFrozenDict(_USER_PAYLOAD),
            version=_USER_EVENT_VERSION,
        ),
        EventContract(
            event_type="sys.user.deleted",
            subscribable=True,
            description="用户删除后",
            fields=ConcurrentStableFrozenDict(_USER_PAYLOAD),
            version=_USER_EVENT_VERSION,
        ),
        EventContract(
            event_type="sys.user.password_reset",
            subscribable=True,
            description="管理员重置密码或自助找回后",
            fields=ConcurrentStableFrozenDict({"user_id": _STRING_REQUIRED}),
        ),
        EventContract(
            event_type="sys.dept.changed",
            subscribable=False,
            description="部门增删改 / 移动",
            fields=ConcurrentStableFrozenDict({"dept_id": _STRING_REQUIRED, "parent_id": _STRING_OPTIONAL}),
        ),
        EventContract(
            event_type="wf.process.deployed",
            subscribable=True,
            description="流程定义发布新版本",
            fields=ConcurrentStableFrozenDict({"definition_key": _STRING_REQUIRED, "version": _STRING_REQUIRED}),
        ),
        EventContract(
            event_type="wf.instance.started",
            subscribable=True,
            version="1.1.0",
            description="流程实例启动",
            fields=ConcurrentStableFrozenDict(
                {
                    "instance_id": _STRING_REQUIRED,
                    "business_type": _STRING_REQUIRED,
                    "business_id": _STRING_REQUIRED,
                    "definition_key": _STRING_OPTIONAL,
                    "version": _STRING_OPTIONAL,
                    "initiator": _STRING_OPTIONAL,
                    "node_id": _STRING_OPTIONAL,
                    "node_name": _STRING_OPTIONAL,
                }
            ),
        ),
        EventContract(
            event_type="wf.task.created",
            subscribable=True,
            description="待办任务生成",
            fields=ConcurrentStableFrozenDict(
                {
                    "instance_id": _STRING_REQUIRED,
                    "task_id": _STRING_REQUIRED,
                    "node_id": _STRING_REQUIRED,
                    "approver": _STRING_REQUIRED,
                    "definition_key": _STRING_REQUIRED,
                    "version": _STRING_REQUIRED,
                    "business_type": _STRING_REQUIRED,
                    "business_id": _STRING_REQUIRED,
                    "node_name": _STRING_OPTIONAL,
                }
            ),
        ),
        EventContract(
            event_type="wf.task.completed",
            subscribable=True,
            version="1.1.0",
            description="审批节点通过",
            fields=ConcurrentStableFrozenDict(
                {
                    "task_id": _STRING_REQUIRED,
                    "instance_id": _STRING_REQUIRED,
                    "approver": _STRING_REQUIRED,
                    "action": _STRING_REQUIRED,
                    "node_id": _STRING_OPTIONAL,
                    "node_name": _STRING_OPTIONAL,
                    "definition_key": _STRING_OPTIONAL,
                    "version": _STRING_OPTIONAL,
                    "business_type": _STRING_OPTIONAL,
                    "business_id": _STRING_OPTIONAL,
                    "comment": _STRING_OPTIONAL,
                }
            ),
        ),
        EventContract(
            event_type="wf.instance.rejected",
            subscribable=True,
            version="1.1.0",
            description="流程被驳回",
            fields=ConcurrentStableFrozenDict(
                {
                    "instance_id": _STRING_REQUIRED,
                    "node_id": _STRING_REQUIRED,
                    "comment": _STRING_OPTIONAL,
                    "task_id": _STRING_OPTIONAL,
                    "definition_key": _STRING_OPTIONAL,
                    "version": _STRING_OPTIONAL,
                    "business_type": _STRING_OPTIONAL,
                    "business_id": _STRING_OPTIONAL,
                    "action": _STRING_OPTIONAL,
                    "approver": _STRING_OPTIONAL,
                }
            ),
        ),
        EventContract(
            event_type="wf.instance.finished",
            subscribable=True,
            version="1.1.0",
            description="流程实例结束",
            fields=ConcurrentStableFrozenDict(
                {
                    "instance_id": _STRING_REQUIRED,
                    "result": _STRING_REQUIRED,
                    "definition_key": _STRING_OPTIONAL,
                    "version": _STRING_OPTIONAL,
                    "business_type": _STRING_OPTIONAL,
                    "business_id": _STRING_OPTIONAL,
                }
            ),
        ),
        EventContract(
            event_type="wf.instance.withdrawn",
            subscribable=True,
            description="流程实例撤回",
            fields=ConcurrentStableFrozenDict(
                {
                    "instance_id": _STRING_REQUIRED,
                    "operator": _STRING_REQUIRED,
                    "definition_key": _STRING_REQUIRED,
                    "version": _STRING_REQUIRED,
                    "business_type": _STRING_REQUIRED,
                    "business_id": _STRING_REQUIRED,
                    "node_id": _STRING_OPTIONAL,
                    "node_name": _STRING_OPTIONAL,
                    "comment": _STRING_OPTIONAL,
                }
            ),
        ),
        EventContract(
            event_type="file.uploaded",
            subscribable=False,
            description="文件上传完成",
            fields=ConcurrentStableFrozenDict(
                {"file_id": _STRING_REQUIRED, "sha256": _STRING_REQUIRED, "size": _INTEGER_REQUIRED}
            ),
        ),
        EventContract(
            event_type="file.deleted",
            subscribable=False,
            description="文件软删除（元数据进回收站，对象待 13_01 清理）",
            fields=ConcurrentStableFrozenDict({"file_id": _STRING_REQUIRED, "sha256": _STRING_REQUIRED}),
        ),
        EventContract(
            event_type="file.upload.abandoned",
            subscribable=False,
            description="分片上传超期被回收（状态转 orphan）",
            fields=ConcurrentStableFrozenDict({"file_id": _STRING_REQUIRED, "upload_id": _STRING_OPTIONAL}),
        ),
        EventContract(
            event_type="notification.requested",
            subscribable=False,
            version="1.1.0",
            description="业务方请求发送一条通知（通知组消费落库；正文已按收件人语言渲染）",
            fields=ConcurrentStableFrozenDict(
                {
                    "user_id": _STRING_REQUIRED,
                    "title": _STRING_REQUIRED,
                    "type": _STRING_REQUIRED,
                    "content": _STRING_OPTIONAL,
                    "biz_type": _STRING_OPTIONAL,
                    "biz_id": _STRING_OPTIONAL,
                    "email": _STRING_OPTIONAL,
                    "phone": _STRING_OPTIONAL,
                    # 短信必须走厂商模板：携带模板 code 与扁平参数；未带时外发按失败记录
                    "sms_template_code": _STRING_OPTIONAL,
                    "sms_params": _OBJECT_OPTIONAL,
                }
            ),
        ),
        EventContract(
            event_type="notification.sent",
            subscribable=False,
            description="通知 / 邮件 / 短信发送",
            fields=ConcurrentStableFrozenDict(
                {"user_id": _STRING_REQUIRED, "type": _STRING_REQUIRED, "biz_type": _STRING_OPTIONAL}
            ),
        ),
        EventContract(
            event_type="sys.notice.published",
            subscribable=True,
            version="1.1.0",
            description="公告发布 / 更新 / 下线",
            fields=ConcurrentStableFrozenDict(
                {
                    "notice_id": _STRING_REQUIRED,
                    "title": _STRING_REQUIRED,
                    "is_top": _BOOLEAN_REQUIRED,
                    "action": _STRING_OPTIONAL,
                    "type": _STRING_OPTIONAL,
                    "priority": _STRING_OPTIONAL,
                    "publish_at": _STRING_OPTIONAL,
                    "expire_at": _STRING_OPTIONAL,
                }
            ),
        ),
        EventContract(
            event_type="sys.form.updated",
            subscribable=False,
            description="菜单 / 表单 / 字段 / 按钮变更（平台统一维护）",
            fields=ConcurrentStableFrozenDict(
                {
                    "form_id": _STRING_REQUIRED,
                    "menu_id": _STRING_OPTIONAL,
                    "business_id": _STRING_OPTIONAL,
                    "changed_type": _STRING_REQUIRED,
                }
            ),
        ),
        EventContract(
            event_type="sys.help.article.published",
            subscribable=False,
            description="帮助文章发布",
            fields=ConcurrentStableFrozenDict(_HELP_ARTICLE_PAYLOAD),
        ),
        EventContract(
            event_type="sys.help.article.updated",
            subscribable=False,
            description="帮助文章更新",
            fields=ConcurrentStableFrozenDict(_HELP_ARTICLE_PAYLOAD),
        ),
        EventContract(
            event_type="sys.help.article.deleted",
            subscribable=False,
            description="帮助文章删除",
            fields=ConcurrentStableFrozenDict(_HELP_ARTICLE_PAYLOAD),
        ),
        EventContract(
            event_type="sys.task.completed",
            subscribable=False,
            description="定时任务执行完成",
            fields=ConcurrentStableFrozenDict({"task_id": _STRING_REQUIRED, "status": _STRING_REQUIRED}),
        ),
        EventContract(
            event_type="sys.job.submitted",
            subscribable=False,
            description="异步作业提交成功",
            fields=ConcurrentStableFrozenDict(
                {
                    "job_id": _STRING_REQUIRED,
                    "job_type": _STRING_REQUIRED,
                    "service_key": _STRING_REQUIRED,
                    "status": _STRING_REQUIRED,
                }
            ),
        ),
        EventContract(
            event_type="sys.job.started",
            subscribable=False,
            description="异步作业开始执行",
            fields=ConcurrentStableFrozenDict(
                {
                    "job_id": _STRING_REQUIRED,
                    "job_type": _STRING_REQUIRED,
                    "service_key": _STRING_REQUIRED,
                    "attempt": _INTEGER_REQUIRED,
                }
            ),
        ),
        EventContract(
            event_type="sys.job.progress",
            subscribable=False,
            description="异步作业进度更新",
            fields=ConcurrentStableFrozenDict(
                {
                    "job_id": _STRING_REQUIRED,
                    "job_type": _STRING_REQUIRED,
                    "service_key": _STRING_REQUIRED,
                    "progress_done": _INTEGER_REQUIRED,
                    "progress_total": _INTEGER_OPTIONAL,
                }
            ),
        ),
        EventContract(
            event_type="sys.job.completed",
            subscribable=False,
            description="异步作业进入终态",
            fields=ConcurrentStableFrozenDict(
                {
                    "job_id": _STRING_REQUIRED,
                    "job_type": _STRING_REQUIRED,
                    "service_key": _STRING_REQUIRED,
                    "status": _STRING_REQUIRED,
                    "attempts": _INTEGER_REQUIRED,
                    "error": _STRING_OPTIONAL,
                }
            ),
        ),
        EventContract(
            event_type="tenant.created",
            subscribable=True,
            version=_TENANT_EVENT_VERSION,
            description="租户开通",
            fields=ConcurrentStableFrozenDict(_TENANT_PAYLOAD),
        ),
        EventContract(
            event_type="tenant.suspended",
            subscribable=True,
            version=_TENANT_EVENT_VERSION,
            description="租户停用",
            fields=ConcurrentStableFrozenDict(_TENANT_PAYLOAD),
        ),
        EventContract(
            event_type="tenant.activated",
            subscribable=True,
            version=_TENANT_EVENT_VERSION,
            description="租户启用",
            fields=ConcurrentStableFrozenDict(_TENANT_PAYLOAD),
        ),
        EventContract(
            event_type="tenant.deleted",
            subscribable=True,
            version=_TENANT_EVENT_VERSION,
            description="租户注销（保留期内可恢复；产品只停写不删数据，清理等 tenant.purged）",
            fields=ConcurrentStableFrozenDict(_TENANT_DELETED_PAYLOAD),
        ),
        EventContract(
            event_type="tenant.purged",
            subscribable=True,
            version=_TENANT_PURGED_VERSION,
            description="租户物理清理完成（授权产品删除该租户数据）",
            fields=ConcurrentStableFrozenDict(_TENANT_PURGED_PAYLOAD),
        ),
        EventContract(
            event_type="identity.user.jit_created",
            subscribable=True,
            description="SSO 首登自动建号",
            fields=ConcurrentStableFrozenDict({"user_id": _STRING_REQUIRED, "idp_key": _STRING_REQUIRED}),
        ),
        EventContract(
            event_type="sys.archive.completed",
            subscribable=False,
            description="归档批次完成",
            fields=ConcurrentStableFrozenDict(
                {"policy_id": _STRING_REQUIRED, "archived_count": _INTEGER_REQUIRED, "target": _STRING_REQUIRED}
            ),
        ),
        EventContract(
            event_type="sys.operation.logged",
            subscribable=False,
            description="操作审计记录（06_01；经审计链组有序消费落库）",
            fields=ConcurrentStableFrozenDict(
                {
                    "module": _STRING_REQUIRED,
                    "action": _STRING_REQUIRED,
                    "method": _STRING_REQUIRED,
                    "path": _STRING_REQUIRED,
                    "status": _INTEGER_REQUIRED,
                    "tenant_id": _STRING_OPTIONAL,
                    "user_id": _STRING_OPTIONAL,
                    "username": _STRING_OPTIONAL,
                    "query": _STRING_OPTIONAL,
                    "params": _STRING_OPTIONAL,
                    "ip": _STRING_OPTIONAL,
                    "user_agent": _STRING_OPTIONAL,
                    "cost_time": _INTEGER_OPTIONAL,
                    "error_msg": _STRING_OPTIONAL,
                }
            ),
        ),
        EventContract(
            event_type="sys.login.logged",
            subscribable=False,
            description="登录审计记录（06_01；成功 / 失败）",
            fields=ConcurrentStableFrozenDict(
                {
                    "username": _STRING_REQUIRED,
                    "status": _STRING_REQUIRED,
                    "tenant_id": _STRING_OPTIONAL,
                    "user_id": _STRING_OPTIONAL,
                    "ip": _STRING_OPTIONAL,
                    "user_agent": _STRING_OPTIONAL,
                    "fail_reason": _STRING_OPTIONAL,
                }
            ),
        ),
        EventContract(
            event_type="sys.data.changed",
            subscribable=False,
            description="字段级变更审计记录（06_02；一行一字段，经审计链组有序消费落库）",
            fields=ConcurrentStableFrozenDict(
                {
                    "table": _STRING_REQUIRED,
                    "field": _STRING_REQUIRED,
                    "tenant_id": _STRING_OPTIONAL,
                    "model_id": _STRING_OPTIONAL,
                    "operator_id": _STRING_OPTIONAL,
                    "domain_key": _STRING_OPTIONAL,
                    "old_value": _STRING_OPTIONAL,
                    "new_value": _STRING_OPTIONAL,
                }
            ),
        ),
        EventContract(
            event_type="open.call.logged",
            subscribable=False,
            description="开放接口调用审计记录（03_02；服务化内部事件，经审计链组有序消费落 sys_open_log）",
            fields=ConcurrentStableFrozenDict(
                {
                    "client_id": _STRING_REQUIRED,
                    "method": _STRING_REQUIRED,
                    "path": _STRING_REQUIRED,
                    "status": _INTEGER_REQUIRED,
                    "tenant_id": _STRING_OPTIONAL,
                    "ip": _STRING_OPTIONAL,
                    "cost_time": _INTEGER_OPTIONAL,
                    "error_code": _STRING_OPTIONAL,
                    "error_msg": _STRING_OPTIONAL,
                }
            ),
        ),
    )
)
"""平台默认事件契约（38 条；租户事件族 `2.2.0`、`tenant.purged` `1.0.0`、`wf` 实例 / 任务事件族 `1.1.0`、
其余 `1.0.0`）。

字段规格为对外契约，变更走兼容规则（主版本内只增不删、新增必须可选）；见 `bms_core/events/contracts.py`。
"""

PLATFORM_EVENT_SUBSCRIPTIONS: ConcurrentStableList[EventSubscription] = ConcurrentStableList()
"""平台内建消费方订阅声明（本期为空；服务级订阅随消费方实现落地登记）。"""


def register_platform_event_contracts(registry: EventContractRegistry | None = None) -> None:
    """登记平台默认事件契约与订阅（幂等；应用装配与快照 CLI 共用）。

    Args:
        registry: 目标注册表（缺省默认注册表）。
    """
    target = registry or default_event_contract_registry()
    for contract in PLATFORM_EVENT_CONTRACTS:
        target.register(contract)
    for subscription in PLATFORM_EVENT_SUBSCRIPTIONS:
        target.register_subscription(subscription)

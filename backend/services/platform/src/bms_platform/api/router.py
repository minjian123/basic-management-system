"""api 聚合路由：平台地基 / 配置路由经服务级登记表统一挂到 `/api/v1`。

探针路由（`/healthz` `/readyz`）由共享应用基座统一挂载，不在此处登记。
"""

from bms_core.api.base import mount_service_routers
from bms_core.core.concurrent import ConcurrentStableList
from bms_core.transaction.api import build_branch_router
from bms_platform.api import (
    codecheck,
    demo,
    outbox,
    plugins,
)
from bms_platform.domains.archive.api import data as archive_data_api
from bms_platform.domains.archive.api import logs as archive_logs_api
from bms_platform.domains.archive.api import policies as archive_policies_api
from bms_platform.domains.audit.api import chain as audit_chain_api
from bms_platform.domains.audit.api import data_changes as audit_data_change_api
from bms_platform.domains.backup.api import internal as backup_internal_api
from bms_platform.domains.backup.api import logs as backup_logs_api
from bms_platform.domains.backup.api import tasks as backup_tasks_api
from bms_platform.domains.dashboard.api import badges as dashboard_badges_api
from bms_platform.domains.dashboard.api import cards as dashboard_cards_api
from bms_platform.domains.dashboard.api import layout as dashboard_layout_api
from bms_platform.domains.dashboard.api import templates as dashboard_templates_api
from bms_platform.domains.form_design.api import effective as form_design_effective_api
from bms_platform.domains.form_design.api import fields as form_design_fields_api
from bms_platform.domains.form_design.api import layouts as form_design_layouts_api
from bms_platform.domains.help.api import manage as help_manage_api
from bms_platform.domains.help.api import packages as help_packages_api
from bms_platform.domains.help.api import reader as help_reader_api
from bms_platform.domains.i18n.api import locales as i18n_locales
from bms_platform.domains.i18n.api import messages as i18n_messages
from bms_platform.domains.import_export.api.exports import build_export_router
from bms_platform.domains.import_export.api.imports import build_import_router
from bms_platform.domains.job.api import internal_job as internal_job_api
from bms_platform.domains.job.api import job as job_api
from bms_platform.domains.log.api import internal_audit as internal_audit_api
from bms_platform.domains.log.api import internal_open_logs as internal_open_logs_api
from bms_platform.domains.log.api import internal_shards as internal_shards_api
from bms_platform.domains.log.api.logs import login_router as login_log_api
from bms_platform.domains.log.api.logs import router as operation_log_api
from bms_platform.domains.menu_form.api import form_key, menu
from bms_platform.domains.menu_form.api import help as menu_help
from bms_platform.domains.monitor.api import monitor as monitor_api
from bms_platform.domains.permission_meta.api import icon, permission, permission_meta
from bms_platform.domains.platform_config.api import configs, internal_config, query_scheme
from bms_platform.domains.platform_registry.api import (
    capability_grants,
    data_source,
    internal_capability_grants,
    internal_declarations,
    internal_seeds,
    internal_tenant_topologies,
    modules,
    option_set,
    products,
    releases,
    scope_resources,
    tenant_quotas,
    tenant_topologies,
)
from bms_platform.domains.platform_registry.api import dict as dict_api
from bms_platform.domains.recycle.api import recycle as recycle_api
from bms_platform.domains.role.api import role
from bms_platform.domains.task.api import task as task_api
from bms_platform.domains.user.api import (
    account_locks,
    internal_account_locks,
    internal_credentials,
    internal_preferences,
    internal_users,
    preference,
    profile,
    user_extensions,
    users,
)
from bms_platform.exports import build_export_definitions
from bms_platform.imports import build_import_definitions
from bms_platform.jobs import build_runner

api_router = mount_service_routers(
    ConcurrentStableList(
        [
            demo.router,
            modules.router,
            products.router,
            plugins.router,
            preference.router,
            profile.router,
            query_scheme.router,
            data_source.router,
            option_set.router,
            form_key.router,
            dict_api.router,
            icon.router,
            codecheck.router,
            outbox.router,
            internal_config.router,
            # 系统参数管理面（02_02）：分页 / 详情 / 新增 / 修改 / 重置 / 删除 / 恢复
            configs.router,
            user_extensions.router,
            internal_credentials.router,
            internal_users.router,
            internal_users.query_router,
            internal_account_locks.router,
            internal_preferences.router,
            permission.router,
            permission.read_router,
            account_locks.router,
            role.router,
            users.router,
            menu.menu_router,
            menu.form_router,
            menu.button_router,
            menu.field_router,
            # 页面内帮助解析（08_02）：五级链 / 未命中降级 / 按钮显隐（登录即可）
            menu_help.help_router,
            permission_meta.business_router,
            permission_meta.action_router,
            permission_meta.permission_router,
            # 作用域资源类型运营面（07D `01_01`）：查询 + 运营期停用 / 恢复
            scope_resources.router,
            # 租户配额只读视图（07D `02_03`）：产品配额投影，平台只读、不双写
            tenant_quotas.router,
            # 能力分配授权（07B `02_04`）：管理面 + 内部授权视图（新增路由追加在末尾，契约快照仅追加）
            capability_grants.router,
            internal_capability_grants.router,
            # 产品声明注册通道（07B `02_06`）：产品启动时全量上报 + 消费方拉取快照
            internal_declarations.router,
            # 种子统一编排（07B `02_03`）：部署初始化时由 CLI 触发，平台进程内执行
            internal_seeds.router,
            # 租户部署拓扑（07C `02_01`）：管理面分页 / 导出 / 整批写入（运维与部署编排面）
            tenant_topologies.router,
            # 拓扑全量快照（07C `02_02`）：服务间读取，各进程装配期拉取后登记第二段解析
            internal_tenant_topologies.router,
            # 发布清单（07C `04_01`）：只读管理面（发布与回滚是部署编排动作，经 `ops.release`）
            releases.router,
            # 任务调度（01_02）：任务定义 / 启停 / 手动触发 / 执行记录
            task_api.router,
            # 异步作业中心（01_03）：类型目录 / 统一列表 / 详情 / 取消 / 重试 + 服务内部面
            job_api.router,
            internal_job_api.router,
            # 跨服务事务参与端点（`/txn/branches*`；谁挂端点谁参与，05_07）
            build_branch_router(),
            # Excel 批量导入（04_01）：模板 / 执行 / 异步状态 / 错误明细
            build_import_router(
                definitions_factory=build_import_definitions,
                runner_factory=build_runner,
            ),
            # 列表导出（04_02）：Excel / 列表 PDF / 异步作业状态
            build_export_router(
                definitions_factory=build_export_definitions,
                runner_factory=build_runner,
            ),
            # 国际化（05_01）：语言清单维护 + 语言包下发 / 维护 / 缓存失效
            i18n_locales.router,
            i18n_messages.router,
            # 审计日志（06_01）：操作 / 登录日志查询 + 链校验 / 分片预创建内部面
            operation_log_api,
            login_log_api,
            internal_audit_api.router,
            internal_open_logs_api.router,
            # 通用分片表预创建（02_03）：按分片注册表已启用项驱动，服务间调用
            internal_shards_api.router,
            # 审计合规（06_02）：字段级变更审计查询 + 链校验
            audit_data_change_api.router,
            audit_chain_api.router,
            # 归档管理（14_01）：策略 / 执行记录 / 归档数据只读查询与销毁
            archive_policies_api.router,
            archive_logs_api.router,
            archive_data_api.router,
            # 回收站（13_01）：模块 / 列表 / 详情 / 恢复 / 清理记录
            recycle_api.router,
            # 表单定制（10_01）：布局 / 属性、自建字段与动态 DDL、渲染路径与动态校验
            form_design_layouts_api.router,
            form_design_fields_api.router,
            form_design_effective_api.effective_router,
            form_design_effective_api.validate_router,
            # 首页工作台（11_01）：布局解析 / 卡片注册 / 模板维护 / 角标聚合
            dashboard_layout_api.router,
            dashboard_cards_api.router,
            dashboard_templates_api.router,
            dashboard_badges_api.router,
            # 帮助内容（12_01）：读者面 / 管理面（分类 / 文章 / 统计）/ 帮助包管理
            help_reader_api.router,
            help_manage_api.router,
            help_packages_api.router,
            # 系统监控（03_01）：依赖状态 / Grafana 入口
            monitor_api.router,
            # 备份管理（05_01）：任务配置 / 启停 / 手动触发 + 服务内部调度派发
            backup_tasks_api.router,
            backup_logs_api.router,
            backup_internal_api.router,
        ]
    )
)

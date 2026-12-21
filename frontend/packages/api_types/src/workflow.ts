/**
 * 服务契约生成类型：workflow
 *
 * 本文件由 `frontend/packages/api_types/scripts/generate.mjs` 生成，请勿手工修改。
 * 来源：deploy/contracts/workflow.json（服务契约快照，唯一事实源）。
 * 重新生成：pnpm run api_types:gen
 */
export interface paths {
    "/": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Root
         * @description 应用信息。
         *
         *     显式声明 `x-error-codes: []`：本端点不触达业务判定，没有产品码可声明
         *     （与探针同性质，区别于「漏声明」）。
         *
         *     Returns:
         *         ApiResponse: {code, message, data:{name, version}}。
         */
        get: operations["root__get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/plugins": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Plugins
         * @description 插件清单（按能力分组，只读）。
         *
         *     Args:
         *         request: 请求对象。
         *         context: 入站身份（服务身份或登录态）。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为能力分组数组（`plugin_key` 升序）。
         *
         *     Raises:
         *         PermissionError: 登录态缺少 `platform:manage`（30001 / 403）。
         */
        get: operations["list_plugins_api_v1_plugins_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/plugins/{plugin_key}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get Plugin
         * @description 单能力插件明细（只读）。
         *
         *     Args:
         *         request: 请求对象。
         *         context: 入站身份（服务身份或登录态）。
         *         plugin_key: 能力域键。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为单能力分组。
         *
         *     Raises:
         *         PermissionError: 登录态缺少 `platform:manage`（30001 / 403）。
         *         NotFoundError: 未登记能力（10002 / 404，全局处理器统一转响应）。
         */
        get: operations["get_plugin_api_v1_plugins__plugin_key__get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/txn/branches": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Recover Branches
         * @description 列举悬挂分支（对账）。
         *
         *     Args:
         *         participant: 应用装配的参与方。
         *         db_key: 目标库键。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为悬挂分支清单。
         */
        get: operations["recover_branches_api_v1_txn_branches_get"];
        put?: never;
        /**
         * Execute Branch
         * @description 执行分支（单请求内 `XA_START → 业务写 → XA_END → XA_PREPARE`）。
         *
         *     Args:
         *         req: 分支执行请求。
         *         participant: 应用装配的参与方。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为分支状态。
         */
        post: operations["execute_branch_api_v1_txn_branches_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/txn/branches/{xid}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Branch State
         * @description 查询分支状态（TM 决定点前核验）。
         *
         *     Args:
         *         xid: 分支事务标识。
         *         participant: 应用装配的参与方。
         *         db_key: 目标库键。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为分支状态。
         */
        get: operations["branch_state_api_v1_txn_branches__xid__get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/txn/branches/{xid}/commit": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Commit Branch
         * @description 提交分支（TM 驱动）。
         *
         *     Args:
         *         xid: 分支事务标识。
         *         participant: 应用装配的参与方。
         *         db_key: 目标库键。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为分支状态。
         */
        post: operations["commit_branch_api_v1_txn_branches__xid__commit_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/txn/branches/{xid}/rollback": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Rollback Branch
         * @description 回滚分支（TM 驱动）。
         *
         *     Args:
         *         xid: 分支事务标识。
         *         participant: 应用装配的参与方。
         *         db_key: 目标库键。
         *
         *     Returns:
         *         ApiResponse: 统一响应，data 为分支状态。
         */
        post: operations["rollback_branch_api_v1_txn_branches__xid__rollback_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/wf/expressions/context": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Get Expression Context
         * @description 输出可用变量提示、白名单函数与限制上限。
         *
         *     Args:
         *         service: 表达式校验服务。
         *         req: 上下文目录请求。
         *
         *     Returns:
         *         ApiResponse[ExpressionContextResponse]: 上下文目录。
         */
        post: operations["get_expression_context_api_v1_wf_expressions_context_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/wf/expressions/validate": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Validate Expression
         * @description 校验条件 / 数值表达式或脚本正文并返回问题定位。
         *
         *     Args:
         *         service: 表达式校验服务。
         *         req: 校验请求。
         *
         *     Returns:
         *         ApiResponse[ExpressionValidateResponse]: 校验结果。
         */
        post: operations["validate_expression_api_v1_wf_expressions_validate_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/wf/instances": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Process Instances
         * @description 管理端流程实例分页查询（状态多值 IN 与多条件精确筛选）。
         *
         *     Args:
         *         uow: 请求级工作单元。
         *         page: 分页与排序参数。
         *         status: 实例状态（逗号分隔多值 IN）。
         *         business_type: 业务类型精确筛选。
         *         business_id: 业务单据标识精确筛选。
         *         initiator_id: 发起人用户标识精确筛选。
         *         definition_key: 流程标识精确筛选。
         *         start_at: 启动时间下限（UTC）。
         *         end_at: 启动时间上限（UTC）。
         *
         *     Returns:
         *         ApiResponse[BasePageResponse[ProcessInstanceSummary]]: 实例摘要分页。
         */
        get: operations["list_process_instances_api_v1_wf_instances_get"];
        put?: never;
        /**
         * Start Process Instance
         * @description 管理端启动流程实例（最新已发布版本；幂等键必填）。
         *
         *     Args:
         *         engine: 应用装配的工作流引擎。
         *         uow: 请求级工作单元。
         *         req: 启动请求。
         *         idempotency_key: 启动幂等键请求头。
         *
         *     Returns:
         *         ApiResponse[ProcessInstanceSummary]: 实例摘要。
         */
        post: operations["start_process_instance_api_v1_wf_instances_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/wf/instances/mine": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List My Instances
         * @description 我发起的流程实例分页查询（当前用户 initiator_id 固有过滤）。
         *
         *     Args:
         *         uow: 请求级工作单元。
         *         page: 分页与排序参数。
         *         status: 实例状态（逗号分隔多值 IN）。
         *         business_type: 业务类型精确筛选。
         *         business_id: 业务单据标识精确筛选。
         *         definition_key: 流程标识精确筛选。
         *         start_at: 启动时间下限（UTC）。
         *         end_at: 启动时间上限（UTC）。
         *
         *     Returns:
         *         ApiResponse[BasePageResponse[ProcessInstanceSummary]]: 实例摘要分页。
         */
        get: operations["list_my_instances_api_v1_wf_instances_mine_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/wf/instances/{instance_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get Process Instance
         * @description 取流程实例详情（摘要 + 固定版本 XML + 异常原因 + 人工节点序列 + 可操作标记）。
         *
         *     Args:
         *         uow: 请求级工作单元。
         *         instance_id: 实例主键。
         *
         *     Returns:
         *         ApiResponse[ProcessInstanceDetail]: 实例详情。
         *
         *     Raises:
         *         WorkflowDefinitionNotFoundError: 实例或固定版本定义行不存在（60001）。
         */
        get: operations["get_process_instance_api_v1_wf_instances__instance_id__get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/wf/instances/{instance_id}/abort": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Abort Process Instance
         * @description 人工中止异常实例（仅 abnormal 可中止；取消待办、跳过节点、置 rejected 并保留诊断；幂等键必填）。
         *
         *     Args:
         *         engine: 应用装配的工作流引擎。
         *         uow: 请求级工作单元。
         *         instance_id: 实例主键。
         *         idempotency_key: 写接口幂等键（必填）。
         *         req: 可选管理操作意见（仅入操作日志参数）。
         *
         *     Returns:
         *         ApiResponse[ProcessInstanceSummary]: 中止后的实例摘要（`status="rejected"`）。
         */
        post: operations["abort_process_instance_api_v1_wf_instances__instance_id__abort_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/wf/instances/{instance_id}/records": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Instance Records
         * @description 实例审批记录分页查询（按推进顺序，支持排序白名单）。
         *
         *     Args:
         *         uow: 请求级工作单元。
         *         instance_id: 实例主键。
         *         page: 分页与排序参数。
         *
         *     Returns:
         *         ApiResponse[BasePageResponse[WorkflowRecordItem]]: 审批记录分页。
         *
         *     Raises:
         *         WorkflowDefinitionNotFoundError: 实例不存在（60001）。
         */
        get: operations["list_instance_records_api_v1_wf_instances__instance_id__records_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/wf/instances/{instance_id}/resume": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Resume Process Instance
         * @description 人工恢复异常实例（仅 abnormal 可恢复；基于快照重放并对齐待办；幂等键必填）。
         *
         *     Args:
         *         engine: 应用装配的工作流引擎。
         *         uow: 请求级工作单元。
         *         instance_id: 实例主键。
         *         idempotency_key: 写接口幂等键（必填）。
         *         req: 可选管理操作意见（仅入操作日志参数）。
         *
         *     Returns:
         *         ApiResponse[ProcessInstanceSummary]: 恢复后的实例摘要（`status="running"` / `"finished"`）。
         */
        post: operations["resume_process_instance_api_v1_wf_instances__instance_id__resume_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/wf/instances/{instance_id}/withdraw": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Withdraw Process Instance
         * @description 撤回流程实例（仅发起人且实例运行中；写 withdraw 记录并置 rejected；幂等键必填）。
         *
         *     Args:
         *         engine: 应用装配的工作流引擎。
         *         uow: 请求级工作单元。
         *         instance_id: 实例主键。
         *         req: 撤回请求（意见 / 附件）。
         *         idempotency_key: 写接口幂等键（必填）。
         *
         *     Returns:
         *         ApiResponse[ProcessInstanceSummary]: 撤回后的实例摘要。
         */
        post: operations["withdraw_process_instance_api_v1_wf_instances__instance_id__withdraw_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/wf/internal/events/trigger": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Trigger Workflow Event
         * @description 内部事件触发（消息定向匹配 / 信号广播；能力分配鉴权 + 必填幂等键）。
         *
         *     Args:
         *         engine: 应用装配的工作流引擎。
         *         req: 触发请求（事件类型 / 名称 / 关联键 / 业务绑定 / 负载 / 触发引用）。
         *         idempotency_key: 写接口幂等键请求头（必填）。
         *
         *     Returns:
         *         ApiResponse[WorkflowEventTriggerResult]: 逐等待行触发结果摘要。
         */
        post: operations["trigger_workflow_event_api_v1_wf_internal_events_trigger_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/wf/internal/instances": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Query Business Instances
         * @description 按业务单据反查流程实例分页（产品能力契约：业务键必填，状态 / 流程标识可选筛选）。
         *
         *     Args:
         *         uow: 请求级工作单元。
         *         page: 分页与排序参数。
         *         business_type: 业务类型（必填，精确匹配）。
         *         business_id: 业务单据标识（必填，精确匹配）。
         *         status: 实例状态（逗号分隔多值 IN）。
         *         definition_key: 流程标识精确筛选。
         *
         *     Returns:
         *         ApiResponse[BasePageResponse[ProcessInstanceSummary]]: 实例摘要分页（结果 = status + ended_at）。
         */
        get: operations["query_business_instances_api_v1_wf_internal_instances_get"];
        put?: never;
        /**
         * Internal Start Process Instance
         * @description 内部按能力契约启动流程实例（发起人由请求体提供；幂等键必填）。
         *
         *     Args:
         *         engine: 应用装配的工作流引擎。
         *         uow: 请求级工作单元。
         *         req: 内部启动请求。
         *         idempotency_key: 启动幂等键请求头。
         *
         *     Returns:
         *         ApiResponse[ProcessInstanceSummary]: 实例摘要。
         */
        post: operations["internal_start_process_instance_api_v1_wf_internal_instances_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/wf/internal/process-templates/import": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Import Process Template
         * @description 登记并导入产品自持业务流程模板（幂等；草稿或声明发布）。
         *
         *     Args:
         *         service: 模板登记服务。
         *         product_key: 来源产品键（取自服务身份，不取请求体）。
         *         req: 模板导入请求。
         *
         *     Returns:
         *         ApiResponse[ProcessTemplateImportResult]: 登记记录与结果分类。
         */
        post: operations["import_process_template_api_v1_wf_internal_process_templates_import_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/wf/internal/todo-count": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Internal Todo Count
         * @description 按显式用户取待办计数（服务间专用，与待办列表可见集合同口径）。
         *
         *     Args:
         *         uow: 请求级工作单元。
         *         user_id: 用户主键（由调用方服务身份担保）。
         *
         *     Returns:
         *         ApiResponse[TodoCountResponse]: 统一响应，data 为 `{count}`。
         */
        get: operations["internal_todo_count_api_v1_wf_internal_todo_count_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/wf/process-templates": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Process Templates
         * @description 管理端分页查询业务流程模板登记记录（来源 / 版本 / 摘要 / 导入结果）。
         *
         *     Args:
         *         service: 模板登记服务。
         *         page: 分页与排序参数。
         *         product_key: 来源产品键精确筛选。
         *         template_key: 模板键精确筛选。
         *         definition_key: 流程定义标识精确筛选。
         *         template_version: 模板版本精确筛选。
         *         import_status: 导入状态精确筛选（imported / failed）。
         *
         *     Returns:
         *         ApiResponse[BasePageResponse[ProcessTemplateRecord]]: 登记记录分页。
         */
        get: operations["list_process_templates_api_v1_wf_process_templates_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/wf/process-templates/{template_id}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get Process Template
         * @description 取单条业务流程模板登记详情。
         *
         *     Args:
         *         service: 模板登记服务。
         *         template_id: 登记行主键。
         *
         *     Returns:
         *         ApiResponse[ProcessTemplateRecord]: 登记记录详情。
         */
        get: operations["get_process_template_api_v1_wf_process_templates__template_id__get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/wf/processes": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Process Definitions
         * @description 流程定义版本分页列表（含版本 / 状态筛选）。
         *
         *     Args:
         *         service: 流程定义管理服务。
         *         page: 分页与排序参数。
         *         definition_key: 流程标识精确筛选。
         *         keyword: 流程标识 / 名称模糊筛选。
         *         status: 状态筛选（`draft` / `published` / `offline`）。
         *         definition_version: 版本号精确筛选。
         *
         *     Returns:
         *         ApiResponse[BasePageResponse[ProcessDefinitionListItem]]: 版本摘要分页。
         */
        get: operations["list_process_definitions_api_v1_wf_processes_get"];
        put?: never;
        /**
         * Save Process Definition
         * @description 保存流程定义草稿（同 `definition_key` 覆盖唯一草稿）。
         *
         *     Args:
         *         service: 流程定义管理服务。
         *         req: 保存草稿请求。
         *
         *     Returns:
         *         ApiResponse[ProcessDefinitionDetail]: 保存后的草稿详情。
         */
        post: operations["save_process_definition_api_v1_wf_processes_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/wf/processes/{definition_key}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Get Process Definition
         * @description 取流程定义版本详情（缺省最大版本行；可指定历史版本只读查询）。
         *
         *     Args:
         *         service: 流程定义管理服务。
         *         definition_key: 流程标识。
         *         definition_version: 版本号（None 取最大版本）。
         *
         *     Returns:
         *         ApiResponse[ProcessDefinitionDetail]: 版本详情（含 BPMN XML）。
         */
        get: operations["get_process_definition_api_v1_wf_processes__definition_key__get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/wf/processes/{definition_key}/deploy": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Deploy Process Definition
         * @description 发布流程当前草稿（原地置已发布并写 `wf.process.deployed` 事件）。
         *
         *     Args:
         *         service: 流程定义管理服务。
         *         definition_key: 流程标识。
         *
         *     Returns:
         *         ApiResponse[ProcessDefinitionDetail]: 已发布版本详情（无草稿且已发布时幂等返回）。
         */
        post: operations["deploy_process_definition_api_v1_wf_processes__definition_key__deploy_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/wf/processes/{definition_key}/versions": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Process Versions
         * @description 取流程全部版本摘要（按版本号倒序、只读）。
         *
         *     Args:
         *         service: 流程定义管理服务。
         *         definition_key: 流程标识。
         *
         *     Returns:
         *         ApiResponse[list[ProcessDefinitionListItem]]: 版本摘要清单（统一响应 data 数组）。
         */
        get: operations["list_process_versions_api_v1_wf_processes__definition_key__versions_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/wf/processes/{definition_key}/versions/{definition_version}": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        post?: never;
        /**
         * Delete Process Definition
         * @description 软删除流程定义版本（被未删实例引用返回 60007；重复删除幂等）。
         *
         *     Args:
         *         service: 流程定义管理服务。
         *         definition_key: 流程标识。
         *         definition_version: 版本号。
         *
         *     Returns:
         *         ApiResponse[None]: 删除成功 `data=null`。
         */
        delete: operations["delete_process_definition_api_v1_wf_processes__definition_key__versions__definition_version__delete"];
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/wf/processes/{definition_key}/versions/{definition_version}/offline": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Offline Process Definition
         * @description 下架已发布版本（不改实例与快照；重复下架幂等）。
         *
         *     Args:
         *         service: 流程定义管理服务。
         *         definition_key: 流程标识。
         *         definition_version: 版本号。
         *
         *     Returns:
         *         ApiResponse[ProcessDefinitionListItem]: 下架后的版本摘要。
         */
        post: operations["offline_process_definition_api_v1_wf_processes__definition_key__versions__definition_version__offline_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/wf/service-task-handlers": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List Service Task Handlers
         * @description 查询服务任务处理器清单（供建模器属性面板与校验消费）。
         *
         *     Args:
         *         registry: 处理器注册表（默认只读目录 / 测试可注入覆盖）。
         *
         *     Returns:
         *         ApiResponse[ServiceTaskHandlerListResult]: 处理器完整描述符清单与总数。
         */
        get: operations["list_service_task_handlers_api_v1_wf_service_task_handlers_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/wf/tasks/done": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List My Done Tasks
         * @description 我的已办分页查询（当前用户已完成任务，不限实例状态）。
         *
         *     Args:
         *         uow: 请求级工作单元。
         *         page: 分页与排序参数。
         *         business_type: 业务类型精确筛选。
         *         business_id: 业务单据标识精确筛选。
         *         definition_key: 流程标识精确筛选。
         *         start_at: 任务完成时间下限（UTC）。
         *         end_at: 任务完成时间上限（UTC）。
         *
         *     Returns:
         *         ApiResponse[BasePageResponse[WorkflowTaskItem]]: 已办分页条目。
         */
        get: operations["list_my_done_tasks_api_v1_wf_tasks_done_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/wf/tasks/todo": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * List My Todo Tasks
         * @description 我的待办分页查询（当前用户 pending 任务且实例 running）。
         *
         *     Args:
         *         uow: 请求级工作单元。
         *         page: 分页与排序参数。
         *         business_type: 业务类型精确筛选。
         *         business_id: 业务单据标识精确筛选。
         *         definition_key: 流程标识精确筛选。
         *         start_at: 任务创建时间下限（UTC）。
         *         end_at: 任务创建时间上限（UTC）。
         *
         *     Returns:
         *         ApiResponse[BasePageResponse[WorkflowTaskItem]]: 待办分页条目。
         */
        get: operations["list_my_todo_tasks_api_v1_wf_tasks_todo_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/wf/tasks/{task_id}/approve": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Approve Task
         * @description 任务审批动作（同意 / 驳回 / 评论；驳回支持三种去向；幂等键必填）。
         *
         *     Args:
         *         engine: 应用装配的工作流引擎。
         *         uow: 请求级工作单元。
         *         task_id: 任务主键。
         *         req: 审批动作请求。
         *         idempotency_key: 写接口幂等键（必填）。
         *
         *     Returns:
         *         ApiResponse[ProcessInstanceSummary]: 操作后的实例摘要。
         */
        post: operations["approve_task_api_v1_wf_tasks__task_id__approve_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/api/v1/wf/tasks/{task_id}/transfer": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        get?: never;
        put?: never;
        /**
         * Transfer Task
         * @description 转办待办任务（旧任务取消、同节点新建目标任务并写转办记录；幂等键必填）。
         *
         *     Args:
         *         engine: 应用装配的工作流引擎。
         *         uow: 请求级工作单元。
         *         task_id: 原任务主键。
         *         req: 转办请求（目标审批人 / 意见）。
         *         idempotency_key: 写接口幂等键（必填）。
         *
         *     Returns:
         *         ApiResponse[ProcessInstanceSummary]: 实例摘要。
         */
        post: operations["transfer_task_api_v1_wf_tasks__task_id__transfer_post"];
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/healthz": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Healthz
         * @description 存活检查端点。
         *
         *     显式声明 `x-error-codes: []`：探针不触达业务判定，没有产品码可声明（区别于漏声明）。
         *
         *     Args:
         *         request: 当前请求（取服务身份）。
         *
         *     Returns:
         *         dict: 服务状态与身份，固定返回 {"status": "ok", "service": 名, "version": 版}。
         */
        get: operations["healthz_healthz_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
    "/readyz": {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        /**
         * Readyz
         * @description 就绪检查端点（启动完成态 + 停机摘流 + 注册表聚合）。
         *
         *     显式声明 `x-error-codes: []`：探针不触达业务判定，没有产品码可声明（区别于漏声明）。
         *
         *     Args:
         *         request: 当前请求（取应用启动完成态 / 停机摘流标记 / 服务身份）。
         *         registry: 健康检查项注册表（依赖注入）。
         *
         *     Returns:
         *         JSONResponse: 全部就绪 200；未就绪、启动未完成或停机中 503。
         */
        get: operations["readyz_readyz_get"];
        put?: never;
        post?: never;
        delete?: never;
        options?: never;
        head?: never;
        patch?: never;
        trace?: never;
    };
}
export type webhooks = Record<string, never>;
export interface components {
    schemas: {
        /**
         * ApiResponse
         * @description 统一响应体：`code=0` 成功，非 0 业务错误码。
         *
         *     - `data` 为业务数据（泛型）；失败时为 `null`；分页载荷复用分页契约基类。
         *     - 雪花 ID 在 JSON 中以字符串输出（`BaseSchema` 统一序列化口径）。
         */
        ApiResponse: {
            /**
             * Code
             * @default 0
             */
            code: number;
            /** Data */
            data?: unknown | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[BasePageResponse[ProcessDefinitionListItem]] */
        ApiResponse_BasePageResponse_ProcessDefinitionListItem__: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["BasePageResponse_ProcessDefinitionListItem_"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[BasePageResponse[ProcessInstanceSummary]] */
        ApiResponse_BasePageResponse_ProcessInstanceSummary__: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["BasePageResponse_ProcessInstanceSummary_"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[BasePageResponse[ProcessTemplateRecord]] */
        ApiResponse_BasePageResponse_ProcessTemplateRecord__: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["BasePageResponse_ProcessTemplateRecord_"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[BasePageResponse[WorkflowRecordItem]] */
        ApiResponse_BasePageResponse_WorkflowRecordItem__: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["BasePageResponse_WorkflowRecordItem_"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[BasePageResponse[WorkflowTaskItem]] */
        ApiResponse_BasePageResponse_WorkflowTaskItem__: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["BasePageResponse_WorkflowTaskItem_"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[BranchRecoverView] */
        ApiResponse_BranchRecoverView_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["BranchRecoverView"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[BranchStateView] */
        ApiResponse_BranchStateView_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["BranchStateView"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[ExpressionContextResponse] */
        ApiResponse_ExpressionContextResponse_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["ExpressionContextResponse"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[ExpressionValidateResponse] */
        ApiResponse_ExpressionValidateResponse_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["ExpressionValidateResponse"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[NoneType] */
        ApiResponse_NoneType_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            /** Data */
            data?: null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[ProcessDefinitionDetail] */
        ApiResponse_ProcessDefinitionDetail_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["ProcessDefinitionDetail"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[ProcessDefinitionListItem] */
        ApiResponse_ProcessDefinitionListItem_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["ProcessDefinitionListItem"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[ProcessInstanceDetail] */
        ApiResponse_ProcessInstanceDetail_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["ProcessInstanceDetail"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[ProcessInstanceSummary] */
        ApiResponse_ProcessInstanceSummary_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["ProcessInstanceSummary"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[ProcessTemplateImportResult] */
        ApiResponse_ProcessTemplateImportResult_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["ProcessTemplateImportResult"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[ProcessTemplateRecord] */
        ApiResponse_ProcessTemplateRecord_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["ProcessTemplateRecord"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[ServiceTaskHandlerListResult] */
        ApiResponse_ServiceTaskHandlerListResult_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["ServiceTaskHandlerListResult"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[TodoCountResponse] */
        ApiResponse_TodoCountResponse_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["TodoCountResponse"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[WorkflowEventTriggerResult] */
        ApiResponse_WorkflowEventTriggerResult_: {
            /**
             * Code
             * @default 0
             */
            code: number;
            data?: components["schemas"]["WorkflowEventTriggerResult"] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /** ApiResponse[list[ProcessDefinitionListItem]] */
        ApiResponse_list_ProcessDefinitionListItem__: {
            /**
             * Code
             * @default 0
             */
            code: number;
            /** Data */
            data?: components["schemas"]["ProcessDefinitionListItem"][] | null;
            /**
             * Message
             * @default ok
             */
            message: string;
        };
        /**
         * ApprovalAttachment
         * @description 审批附件对象（文件标识与展示信息，不存文件内容）。
         */
        ApprovalAttachment: {
            /**
             * File Id
             * @description 文件标识（文件服务返回）
             */
            file_id: string;
            /**
             * Name
             * @description 附件文件名（展示）
             */
            name: string;
            /**
             * Size
             * @description 文件大小（字节，可选）
             */
            size?: number | null;
            /**
             * Url
             * @description 预览地址（可选）
             */
            url?: string | null;
        };
        /** BasePageResponse[ProcessDefinitionListItem] */
        BasePageResponse_ProcessDefinitionListItem_: {
            /** List */
            list: components["schemas"]["ProcessDefinitionListItem"][];
            /** Page */
            page: number;
            /** Size */
            size: number;
            /** Total */
            total: number;
        };
        /** BasePageResponse[ProcessInstanceSummary] */
        BasePageResponse_ProcessInstanceSummary_: {
            /** List */
            list: components["schemas"]["ProcessInstanceSummary"][];
            /** Page */
            page: number;
            /** Size */
            size: number;
            /** Total */
            total: number;
        };
        /** BasePageResponse[ProcessTemplateRecord] */
        BasePageResponse_ProcessTemplateRecord_: {
            /** List */
            list: components["schemas"]["ProcessTemplateRecord"][];
            /** Page */
            page: number;
            /** Size */
            size: number;
            /** Total */
            total: number;
        };
        /** BasePageResponse[WorkflowRecordItem] */
        BasePageResponse_WorkflowRecordItem_: {
            /** List */
            list: components["schemas"]["WorkflowRecordItem"][];
            /** Page */
            page: number;
            /** Size */
            size: number;
            /** Total */
            total: number;
        };
        /** BasePageResponse[WorkflowTaskItem] */
        BasePageResponse_WorkflowTaskItem_: {
            /** List */
            list: components["schemas"]["WorkflowTaskItem"][];
            /** Page */
            page: number;
            /** Size */
            size: number;
            /** Total */
            total: number;
        };
        /**
         * BranchExecuteRequest
         * @description 分支执行请求（由发起方给出；`ops` 按序在**同一分支**内执行）。
         *
         *     一个分支＝一条 XA 事务＝一条数据库连接，故分支内的全部操作必须一次请求提交；
         *     调用方可把同库的多个写入合并进同一分支（如「用户-岗位 + 用户-部门」）。
         */
        BranchExecuteRequest: {
            /** Db Key */
            db_key: string;
            /**
             * Ops
             * @description 分支操作清单（按序执行；非空）
             */
            ops?: components["schemas"]["BranchOpRequest"][];
            /** Xid */
            xid: string;
        };
        /**
         * BranchOpRequest
         * @description 分支内的单个业务操作（`op` 映射参与方**已有服务层方法**）。
         */
        BranchOpRequest: {
            /**
             * Args
             * @description 业务载荷（交给参与方已有服务层）
             */
            args?: {
                [key: string]: unknown;
            };
            /** Op */
            op: string;
        };
        /**
         * BranchRecoverView
         * @description 悬挂分支列举视图。
         */
        BranchRecoverView: {
            /** Db Key */
            db_key: string;
            /**
             * Xids
             * @description 悬挂分支 `xid` 文本形态清单
             */
            xids?: string[];
        };
        /**
         * BranchStateView
         * @description 分支状态视图。
         */
        BranchStateView: {
            /** State */
            state: string;
            /** Xid */
            xid: string;
        };
        /**
         * EventTriggerRequest
         * @description 内部事件触发请求（消息定向 / 信号广播）。
         */
        EventTriggerRequest: {
            /**
             * Business Id
             * @description 业务单据标识（与 business_type 成对时按实例业务绑定匹配消息）
             */
            business_id?: string | null;
            /**
             * Business Type
             * @description 业务类型（与 business_id 成对时按实例业务绑定匹配消息）
             */
            business_type?: string | null;
            /**
             * Correlation Key
             * @description 消息关联键（自定义 / 业务关联键；消息时与业务绑定至少提供其一）
             */
            correlation_key?: string | null;
            /**
             * Event Name
             * @description 事件名（BPMN 顶层消息 / 信号声明 name）
             */
            event_name: string;
            /**
             * Event Type
             * @description 事件类型（message 定向消息 / signal 广播信号）
             */
            event_type: string;
            /**
             * Payload
             * @description 事件负载（可选 JSON 对象；合并到捕获任务数据）
             */
            payload?: {
                [key: string]: unknown;
            } | null;
            /**
             * Trigger Ref
             * @description 外部触发引用（可选；落等待行 trigger_ref，缺省取幂等键）
             */
            trigger_ref?: string | null;
        };
        /**
         * ExpressionContextRequest
         * @description 表达式上下文目录请求（变量提示 / 白名单函数 / 上限）。
         */
        ExpressionContextRequest: {
            /**
             * Bpmn Xml
             * @description 当前草稿 BPMN XML（提供时优先于 definition_key）
             */
            bpmn_xml?: string | null;
            /**
             * Definition Key
             * @description 流程标识（无 bpmn_xml 时读取已保存定义）
             */
            definition_key?: string | null;
            /**
             * Definition Version
             * @description 流程版本号（仅 definition_key 来源生效）
             */
            definition_version?: number | null;
        };
        /**
         * ExpressionContextResponse
         * @description 表达式上下文目录响应。
         */
        ExpressionContextResponse: {
            /**
             * Functions
             * @description 白名单函数目录
             */
            functions: components["schemas"]["ExpressionFunctionView"][];
            /** @description 表达式引擎上限 */
            limits: components["schemas"]["ExpressionLimitsView"];
            /**
             * Variables
             * @description 可用变量提示（内置上下文 → 声明变量 → 表单字段）
             */
            variables: components["schemas"]["ExpressionVariableView"][];
        };
        /**
         * ExpressionFunctionView
         * @description 白名单函数目录条目。
         */
        ExpressionFunctionView: {
            /**
             * Description
             * @description 中文说明
             */
            description: string;
            /**
             * Name
             * @description 函数名
             */
            name: string;
            /**
             * Return Type
             * @description 返回类型
             */
            return_type: string;
            /**
             * Signature
             * @description 可读签名
             */
            signature: string;
        };
        /**
         * ExpressionIssueView
         * @description 表达式问题明细（含定位与可选变量 / 函数名）。
         */
        ExpressionIssueView: {
            /**
             * Code
             * @description 稳定问题码（EXPRESSION_*）
             */
            code: string;
            /**
             * Column
             * @description 1 起字符列号
             */
            column?: number | null;
            /**
             * Length
             * @description 问题片段长度（字符）
             */
            length?: number | null;
            /**
             * Line
             * @description 1 起行号
             */
            line?: number | null;
            /**
             * Message
             * @description 中文可读错误文案
             */
            message: string;
            /**
             * Offset
             * @description 0 起字符偏移
             */
            offset?: number | null;
            /**
             * Variable
             * @description 相关变量 / 函数名（适用时）
             */
            variable?: string | null;
        };
        /**
         * ExpressionLimitsView
         * @description 表达式引擎上限摘要（与后端常量同源）。
         */
        ExpressionLimitsView: {
            /**
             * Max Ast Nodes
             * @description 语法树节点数上限
             */
            max_ast_nodes: number;
            /**
             * Max Evaluation Steps
             * @description 单次求值步数上限
             */
            max_evaluation_steps: number;
            /**
             * Max Evaluation Timeout Seconds
             * @description 单次求值耗时上限（秒）
             */
            max_evaluation_timeout_seconds: number;
            /**
             * Max Expression Length
             * @description 条件 / 数值表达式长度上限
             */
            max_expression_length: number;
            /**
             * Max Nesting Depth
             * @description 嵌套深度上限
             */
            max_nesting_depth: number;
            /**
             * Max Script Length
             * @description 脚本正文长度上限
             */
            max_script_length: number;
            /**
             * Max Script Statements
             * @description 脚本语句数上限
             */
            max_script_statements: number;
            /**
             * Max Variables Json Length
             * @description bms:variables 属性长度上限
             */
            max_variables_json_length: number;
        };
        /**
         * ExpressionValidateRequest
         * @description 条件 / 数值表达式或脚本正文校验请求。
         */
        ExpressionValidateRequest: {
            /**
             * Bpmn Xml
             * @description 当前草稿 BPMN XML（提供时优先于 definition_key，用于未保存草稿同源校验）
             */
            bpmn_xml?: string | null;
            /**
             * Definition Key
             * @description 流程标识（无 bpmn_xml 时读取已保存定义提取变量 schema）
             */
            definition_key?: string | null;
            /**
             * Definition Version
             * @description 流程版本号（仅 definition_key 来源生效）
             */
            definition_version?: number | null;
            /**
             * Expression
             * @description 待校验表达式或脚本正文
             */
            expression: string;
            /**
             * Kind
             * @description 校验类型：condition（条件）/ numeric（数值）/ script（脚本）
             * @enum {string}
             */
            kind: "condition" | "numeric" | "script";
        };
        /**
         * ExpressionValidateResponse
         * @description 表达式校验结果。
         */
        ExpressionValidateResponse: {
            /**
             * Errors
             * @description 问题明细列表（最多 20 条，按位置稳定排序）
             */
            errors: components["schemas"]["ExpressionIssueView"][];
            /**
             * Kind
             * @description 回显请求的校验类型
             */
            kind: string;
            /**
             * Valid
             * @description 是否合规（无问题时为 true）
             */
            valid: boolean;
        };
        /**
         * ExpressionVariableView
         * @description 可用变量提示。
         */
        ExpressionVariableView: {
            /**
             * Name
             * @description 变量或字段路径（如 business_type / amount / order.dept / form["a-b"]）
             */
            name: string;
            /**
             * Readonly
             * @description 是否只读
             */
            readonly: boolean;
            /**
             * Source
             * @description 来源（context / declared / form）
             */
            source: string;
            /**
             * Type
             * @description 类型名（string / number / boolean / list / object / any）
             */
            type: string;
        };
        /** HTTPValidationError */
        HTTPValidationError: {
            /** Detail */
            detail?: components["schemas"]["ValidationError"][];
        };
        /**
         * InstanceAssignee
         * @description 节点审批人（标识 + 名称快照）。
         */
        InstanceAssignee: {
            /**
             * Name
             * @description 审批人展示名
             * @default
             */
            name: string;
            /**
             * User Id
             * @description 审批人用户标识（雪花 ID 字符串）
             */
            user_id: string;
        };
        /**
         * InstanceNodeItem
         * @description 结构化节点序列条目（仅人工审批节点，按流程推进顺序展示）。
         */
        InstanceNodeItem: {
            /**
             * Assignees
             * @description 审批人清单（未进入节点为空列表）
             */
            assignees: components["schemas"]["InstanceAssignee"][];
            /**
             * Deadline
             * @description 节点待办截止时间（UTC；取该节点最新进入任务中最早的非空截止时间，空表示未启用）
             */
            deadline?: string | null;
            /**
             * Name
             * @description 节点名称
             * @default
             */
            name: string;
            /**
             * Node Id
             * @description BPMN 节点标识（同一节点多次进入合并为一条）
             */
            node_id: string;
            /**
             * Node Type
             * @description 节点类型（userTask / manualTask）
             * @default userTask
             */
            node_type: string;
            /**
             * Rejected Target
             * @description 被驳回节点指向的退回目标节点 ID
             */
            rejected_target?: string | null;
            /**
             * Signed
             * @description 是否会签节点
             * @default false
             */
            signed: boolean;
            /**
             * Signed Done
             * @description 已签人数（会签聚合）
             * @default 0
             */
            signed_done: number;
            /**
             * Signed Total
             * @description 应签人数（会签聚合）
             * @default 0
             */
            signed_total: number;
            /**
             * Status
             * @description 节点状态（done / active / pending / rejected / skipped）
             */
            status: string;
            /**
             * Time
             * @description 处理时间 / 进入时间（UTC；未进入为空）
             */
            time?: string | null;
        };
        /**
         * ProcessDefinitionDetail
         * @description 流程定义版本详情（含 BPMN XML，只读）。
         */
        ProcessDefinitionDetail: {
            /**
             * Bpmn Xml
             * @description BPMN 2.0 定义 XML（含 DI 布局信息；只读快照）
             */
            bpmn_xml: string;
            /**
             * Created At
             * Format: date-time
             * @description 创建时间（UTC）
             */
            created_at: string;
            /**
             * Definition Key
             * @description 流程标识（同一流程多版本共享）
             */
            definition_key: string;
            /**
             * Definition Version
             * @description 业务版本号
             */
            definition_version: number;
            /**
             * Id
             * @description 定义版本行主键（雪花 ID，字符串输出）
             */
            id: string;
            /**
             * Name
             * @description 流程名称
             */
            name: string;
            /**
             * Offline At
             * @description 下架时间（UTC）
             */
            offline_at?: string | null;
            /**
             * Published At
             * @description 发布时间（UTC）
             */
            published_at?: string | null;
            /**
             * Remark
             * @description 备注 / 版本说明
             */
            remark?: string | null;
            /**
             * Status
             * @description 状态（draft / published / offline）
             */
            status: string;
            /**
             * Updated At
             * Format: date-time
             * @description 更新时间（UTC）
             */
            updated_at: string;
        };
        /**
         * ProcessDefinitionListItem
         * @description 流程定义版本摘要（列表 / 历史版本 / 下架响应）。
         */
        ProcessDefinitionListItem: {
            /**
             * Created At
             * Format: date-time
             * @description 创建时间（UTC）
             */
            created_at: string;
            /**
             * Definition Key
             * @description 流程标识（同一流程多版本共享）
             */
            definition_key: string;
            /**
             * Definition Version
             * @description 业务版本号
             */
            definition_version: number;
            /**
             * Id
             * @description 定义版本行主键（雪花 ID，字符串输出）
             */
            id: string;
            /**
             * Name
             * @description 流程名称
             */
            name: string;
            /**
             * Offline At
             * @description 下架时间（UTC）
             */
            offline_at?: string | null;
            /**
             * Published At
             * @description 发布时间（UTC）
             */
            published_at?: string | null;
            /**
             * Remark
             * @description 备注 / 版本说明
             */
            remark?: string | null;
            /**
             * Status
             * @description 状态（draft / published / offline）
             */
            status: string;
            /**
             * Updated At
             * Format: date-time
             * @description 更新时间（UTC）
             */
            updated_at: string;
        };
        /**
         * ProcessDefinitionSaveRequest
         * @description 保存流程定义草稿请求（同 `definition_key` 覆盖唯一草稿）。
         */
        ProcessDefinitionSaveRequest: {
            /**
             * Bpmn Xml
             * @description BPMN 2.0 定义 XML（非空，UTF-8 ≤ 60000 字节；校验失败 60006）
             */
            bpmn_xml: string;
            /**
             * Definition Key
             * @description 流程标识（同一流程多版本共享；snake_case，1~64）
             */
            definition_key: string;
            /**
             * Name
             * @description 流程名称（缺省取 BPMN 流程名 / 流程标识）
             */
            name?: string | null;
            /**
             * Remark
             * @description 备注 / 版本说明
             */
            remark?: string | null;
        };
        /**
         * ProcessInstanceDetail
         * @description 流程实例详情（固定版本定义 XML、异常原因、人工节点序列与当前用户可操作标记）。
         */
        ProcessInstanceDetail: {
            /**
             * Abnormal Reason
             * @description 异常原因（status=abnormal 时记录）
             */
            abnormal_reason?: string | null;
            /**
             * Approvable
             * @description 当前登录用户可审批（存在该实例待办且实例运行中）
             * @default false
             */
            approvable: boolean;
            /**
             * Bpmn Xml
             * @description 固定版本 BPMN 2.0 定义 XML（含 DI 布局信息）
             */
            bpmn_xml: string;
            /**
             * Business Id
             * @description 业务单据标识
             */
            business_id: string;
            /**
             * Business Type
             * @description 业务类型
             */
            business_type: string;
            /**
             * Current Node Id
             * @description 当前节点标识
             * @default
             */
            current_node_id: string;
            /**
             * Current Node Name
             * @description 当前节点名称
             * @default
             */
            current_node_name: string;
            /**
             * Definition Key
             * @description 流程标识
             */
            definition_key: string;
            /**
             * Definition Version
             * @description 固定引用的流程版本号
             */
            definition_version: number;
            /**
             * Ended At
             * @description 终态时间（UTC）
             */
            ended_at?: string | null;
            /**
             * Id
             * @description 实例主键（雪花 ID，字符串输出）
             */
            id: string;
            /**
             * Initiator Id
             * @description 发起人用户标识
             */
            initiator_id: string;
            /**
             * Initiator Name
             * @description 发起人展示名
             * @default
             */
            initiator_name: string;
            /**
             * Nodes
             * @description 人工审批节点序列（含未走节点与驳回目标）
             */
            nodes: components["schemas"]["InstanceNodeItem"][];
            /**
             * Started At
             * Format: date-time
             * @description 启动时间（UTC）
             */
            started_at: string;
            /**
             * Status
             * @description 实例状态（running / finished / rejected / abnormal）
             */
            status: string;
            /**
             * Withdrawable
             * @description 当前登录用户可撤回（发起人且实例运行中）
             * @default false
             */
            withdrawable: boolean;
        };
        /**
         * ProcessInstanceInternalStartRequest
         * @description 内部服务身份启动请求（发起人由请求体提供）。
         */
        ProcessInstanceInternalStartRequest: {
            /**
             * Business Id
             * @description 业务单据标识（字符串）
             */
            business_id: string;
            /**
             * Business Type
             * @description 业务类型
             */
            business_type: string;
            /**
             * Definition Key
             * @description 流程标识（按最新已发布版本启动；snake_case，1~64）
             */
            definition_key: string;
            /**
             * Initiator Id
             * @description 发起人用户标识（必填，正整数雪花 ID 字符串）
             */
            initiator_id: number;
            /**
             * Initiator Name
             * @description 发起人展示名（可选；缺省空串）
             */
            initiator_name?: string | null;
            /**
             * Variables
             * @description 启动流程变量（可选 JSON 对象；按定义 bms:variables schema 校验）
             */
            variables?: {
                [key: string]: unknown;
            } | null;
        };
        /**
         * ProcessInstanceManageRequest
         * @description 异常实例人工中止 / 恢复请求（可选意见仅入操作日志参数，不写审批记录）。
         */
        ProcessInstanceManageRequest: {
            /**
             * Comment
             * @description 管理操作意见（可选；不翻译、不裁剪，仅用于操作审计留痕）
             */
            comment?: string | null;
        };
        /**
         * ProcessInstanceStartRequest
         * @description 流程实例启动请求（管理端；发起人取当前登录用户）。
         */
        ProcessInstanceStartRequest: {
            /**
             * Business Id
             * @description 业务单据标识（字符串）
             */
            business_id: string;
            /**
             * Business Type
             * @description 业务类型
             */
            business_type: string;
            /**
             * Definition Key
             * @description 流程标识（按最新已发布版本启动；snake_case，1~64）
             */
            definition_key: string;
            /**
             * Initiator Name
             * @description 发起人展示名（可选；缺省空串）
             */
            initiator_name?: string | null;
            /**
             * Variables
             * @description 启动流程变量（可选 JSON 对象；按定义 bms:variables schema 校验）
             */
            variables?: {
                [key: string]: unknown;
            } | null;
        };
        /**
         * ProcessInstanceSummary
         * @description 流程实例摘要（启动响应 / 详情公共字段）。
         */
        ProcessInstanceSummary: {
            /**
             * Business Id
             * @description 业务单据标识
             */
            business_id: string;
            /**
             * Business Type
             * @description 业务类型
             */
            business_type: string;
            /**
             * Current Node Id
             * @description 当前节点标识
             * @default
             */
            current_node_id: string;
            /**
             * Current Node Name
             * @description 当前节点名称
             * @default
             */
            current_node_name: string;
            /**
             * Definition Key
             * @description 流程标识
             */
            definition_key: string;
            /**
             * Definition Version
             * @description 固定引用的流程版本号
             */
            definition_version: number;
            /**
             * Ended At
             * @description 终态时间（UTC）
             */
            ended_at?: string | null;
            /**
             * Id
             * @description 实例主键（雪花 ID，字符串输出）
             */
            id: string;
            /**
             * Initiator Id
             * @description 发起人用户标识
             */
            initiator_id: string;
            /**
             * Initiator Name
             * @description 发起人展示名
             * @default
             */
            initiator_name: string;
            /**
             * Started At
             * Format: date-time
             * @description 启动时间（UTC）
             */
            started_at: string;
            /**
             * Status
             * @description 实例状态（running / finished / rejected / abnormal）
             */
            status: string;
        };
        /**
         * ProcessInstanceWithdrawRequest
         * @description 实例撤回请求（仅发起人且实例运行中可撤回；不推进引擎、不接收变量）。
         */
        ProcessInstanceWithdrawRequest: {
            /**
             * Attachments
             * @description 附件对象数组（可选，最多 20 个）
             */
            attachments?: components["schemas"]["ApprovalAttachment"][] | null;
            /**
             * Comment
             * @description 撤回意见（可选；不翻译用户输入）
             */
            comment?: string | null;
        };
        /**
         * ProcessTemplateImportRequest
         * @description 业务流程模板登记导入请求（来源产品取服务身份，不在请求体提供）。
         */
        ProcessTemplateImportRequest: {
            /**
             * Bpmn Xml
             * @description BPMN 2.0 定义 XML（空 / 超 60000 字节 / 非法由校验器返回 60006）
             */
            bpmn_xml: string;
            /**
             * Definition Key
             * @description 导入后的流程定义标识（缺省等于 template_key）
             */
            definition_key?: string | null;
            /**
             * Name
             * @description 流程名称（缺省按 XML 流程名 / 定义标识回落）
             */
            name?: string | null;
            /**
             * Publish
             * @description 是否导入后直接发布并写 wf.process.deployed 事件
             * @default true
             */
            publish: boolean;
            /**
             * Remark
             * @description 版本备注（去首尾空白）
             */
            remark?: string | null;
            /**
             * Template Key
             * @description 模板键（产品内唯一，snake_case 1~64）
             */
            template_key: string;
            /**
             * Template Version
             * @description 模板版本（去空白后 1~32，字母数字开头）
             */
            template_version: string;
        };
        /**
         * ProcessTemplateImportResult
         * @description 模板导入结果（登记记录 + 结果分类）。
         */
        ProcessTemplateImportResult: {
            /**
             * Content Hash
             * @description 模板内容 SHA-256 摘要（原始 UTF-8 XML）
             */
            content_hash: string;
            /**
             * Created At
             * Format: date-time
             * @description 创建时间（UTC）
             */
            created_at: string;
            /**
             * Definition Key
             * @description 导入后对应的流程定义标识
             */
            definition_key: string;
            /**
             * Error Message
             * @description 导入失败原因（≤512）
             */
            error_message?: string | null;
            /**
             * Id
             * @description 登记行主键（雪花 ID，字符串输出）
             */
            id: string;
            /**
             * Import Status
             * @description 导入状态（imported / failed）
             */
            import_status: string;
            /**
             * Imported At
             * @description 导入 / 失败登记时间（UTC）
             */
            imported_at?: string | null;
            /**
             * Imported Version
             * @description 导入产生的流程版本号（失败为空）
             */
            imported_version?: number | null;
            /**
             * Name
             * @description 流程名称
             */
            name: string;
            /**
             * Outcome
             * @description 导入结果（imported 新导入 / 重试成功，skipped 幂等跳过）
             * @enum {string}
             */
            outcome: "imported" | "skipped";
            /**
             * Process Id
             * @description 关联 wf_process 行主键（失败为空）
             */
            process_id?: string | null;
            /**
             * Product Key
             * @description 来源产品键（取自服务身份）
             */
            product_key: string;
            /**
             * Template Key
             * @description 模板键
             */
            template_key: string;
            /**
             * Template Version
             * @description 模板版本
             */
            template_version: string;
            /**
             * Updated At
             * Format: date-time
             * @description 更新时间（UTC）
             */
            updated_at: string;
        };
        /**
         * ProcessTemplateRecord
         * @description 业务模板登记记录（列表 / 详情 / 导入响应共用）。
         */
        ProcessTemplateRecord: {
            /**
             * Content Hash
             * @description 模板内容 SHA-256 摘要（原始 UTF-8 XML）
             */
            content_hash: string;
            /**
             * Created At
             * Format: date-time
             * @description 创建时间（UTC）
             */
            created_at: string;
            /**
             * Definition Key
             * @description 导入后对应的流程定义标识
             */
            definition_key: string;
            /**
             * Error Message
             * @description 导入失败原因（≤512）
             */
            error_message?: string | null;
            /**
             * Id
             * @description 登记行主键（雪花 ID，字符串输出）
             */
            id: string;
            /**
             * Import Status
             * @description 导入状态（imported / failed）
             */
            import_status: string;
            /**
             * Imported At
             * @description 导入 / 失败登记时间（UTC）
             */
            imported_at?: string | null;
            /**
             * Imported Version
             * @description 导入产生的流程版本号（失败为空）
             */
            imported_version?: number | null;
            /**
             * Name
             * @description 流程名称
             */
            name: string;
            /**
             * Process Id
             * @description 关联 wf_process 行主键（失败为空）
             */
            process_id?: string | null;
            /**
             * Product Key
             * @description 来源产品键（取自服务身份）
             */
            product_key: string;
            /**
             * Template Key
             * @description 模板键
             */
            template_key: string;
            /**
             * Template Version
             * @description 模板版本
             */
            template_version: string;
            /**
             * Updated At
             * Format: date-time
             * @description 更新时间（UTC）
             */
            updated_at: string;
        };
        /**
         * ServiceTaskFieldItem
         * @description 服务任务处理器字段契约项。
         */
        ServiceTaskFieldItem: {
            /**
             * Description
             * @description 字段说明
             * @default
             */
            description: string;
            /**
             * Name
             * @description 字段名（字母 / 下划线开头，1～64）
             */
            name: string;
            /**
             * Required
             * @description 是否必填
             * @default false
             */
            required: boolean;
            /**
             * Type
             * @description 值类型（string / number / boolean / list / object / any）
             */
            type: string;
        };
        /**
         * ServiceTaskHandlerItem
         * @description 服务任务处理器描述符项（清单接口响应行）。
         */
        ServiceTaskHandlerItem: {
            /**
             * Capability Name
             * @description 关联能力名（可空）
             */
            capability_name?: string | null;
            /**
             * Description
             * @description 处理器说明
             * @default
             */
            description: string;
            /**
             * Error Policy
             * @description 错误策略（fail 首次失败终止 / retry 按策略重试）
             */
            error_policy: string;
            /**
             * Handler Key
             * @description 处理器键（BPMN bms:handlerKey 引用值）
             */
            handler_key: string;
            /**
             * Implementation
             * @description 实现方式（in_process 进程内 / capability 服务间能力契约调用）
             */
            implementation: string;
            /**
             * Input Fields
             * @description 入参契约字段列表
             */
            input_fields?: components["schemas"]["ServiceTaskFieldItem"][];
            /**
             * Max Retries
             * @description 最大重试次数（不含首次，0～5）
             */
            max_retries: number;
            /**
             * Name
             * @description 处理器名称
             */
            name: string;
            /**
             * Output Fields
             * @description 出参契约字段列表
             */
            output_fields?: components["schemas"]["ServiceTaskFieldItem"][];
            /**
             * Rate Limit Per Minute
             * @description capability 调用每分钟限流（0 表示不限）
             */
            rate_limit_per_minute: number;
            /**
             * Required Permission
             * @description 所需权限码元数据（可空）
             */
            required_permission?: string | null;
            /**
             * Retry Backoff Seconds
             * @description 重试指数退避基数秒（0～10）
             */
            retry_backoff_seconds: number;
            /**
             * Sensitive Input Fields
             * @description 敏感入参字段名列表（日志脱敏声明）
             */
            sensitive_input_fields?: string[];
            /**
             * Timeout Seconds
             * @description 单次尝试超时秒数（0.1～30）
             */
            timeout_seconds: number;
        };
        /**
         * ServiceTaskHandlerListResult
         * @description 服务任务处理器清单响应（非分页全量，按处理器键升序）。
         */
        ServiceTaskHandlerListResult: {
            /**
             * Handlers
             * @description 处理器描述符列表
             */
            handlers?: components["schemas"]["ServiceTaskHandlerItem"][];
            /**
             * Total
             * @description 处理器总数
             * @default 0
             */
            total: number;
        };
        /**
         * TaskApproveRequest
         * @description 任务审批动作请求（同意 / 驳回 / 评论；归属与状态校验在服务层）。
         */
        TaskApproveRequest: {
            /**
             * Action
             * @description 动作（approve 同意 / reject 驳回 / comment 评论）
             */
            action: string;
            /**
             * Attachments
             * @description 审批附件对象数组（可选，最多 20 个）
             */
            attachments?: components["schemas"]["ApprovalAttachment"][] | null;
            /**
             * Comment
             * @description 审批意见 / 评论原文（驳回与评论必填非空；不翻译、不改写、不裁剪）
             */
            comment?: string | null;
            /**
             * Reject Mode
             * @description 驳回去向（previous 上一节点 / node 指定节点 / terminate 终止实例；仅 action=reject 可用）
             */
            reject_mode?: string | null;
            /**
             * Target Node Id
             * @description 驳回退回目标节点 ID（仅 reject_mode=node 必填）
             */
            target_node_id?: string | null;
            /**
             * Variables
             * @description 动作携带流程变量（可选 JSON 对象；同意 / 驳回转入引擎，评论只落记录）
             */
            variables?: {
                [key: string]: unknown;
            } | null;
        };
        /**
         * TaskTransferRequest
         * @description 转办待办请求（当前登录用户须为原任务审批人）。
         */
        TaskTransferRequest: {
            /**
             * Comment
             * @description 转办意见（可选，不翻译用户输入）
             */
            comment?: string | null;
            /**
             * Target User Id
             * @description 目标审批人用户标识（正整数雪花 ID 字符串）
             */
            target_user_id: number;
        };
        /**
         * TodoCountResponse
         * @description 内部待办计数响应（与通知服务内部未读响应同形）。
         */
        TodoCountResponse: {
            /**
             * Count
             * @description 当前用户可见待办数
             */
            count: number;
        };
        /** ValidationError */
        ValidationError: {
            /** Context */
            ctx?: Record<string, never>;
            /** Input */
            input?: unknown;
            /** Location */
            loc: (string | number)[];
            /** Message */
            msg: string;
            /** Error Type */
            type: string;
        };
        /**
         * WorkflowEventInstanceResult
         * @description 单条等待行的触发结果。
         */
        WorkflowEventInstanceResult: {
            /**
             * Current Node Id
             * @description 处理后的当前节点标识（未知为空串）
             * @default
             */
            current_node_id: string;
            /**
             * Instance Id
             * @description 流程实例主键（雪花 ID，字符串输出）
             */
            instance_id: string;
            /**
             * Instance Status
             * @description 处理后的实例状态（未知为空串）
             * @default
             */
            instance_status: string;
            /**
             * Node Id
             * @description 等待 BPMN 节点标识
             * @default
             */
            node_id: string;
            /**
             * Outcome
             * @description 结果分类（triggered / expired / canceled / skipped / failed）
             */
            outcome: string;
            /**
             * Wait Id
             * @description 等待记录主键（雪花 ID，字符串输出）
             */
            wait_id: string;
        };
        /**
         * WorkflowEventTriggerResult
         * @description 内部事件触发结果摘要（逐等待行结果 + 计数汇总）。
         */
        WorkflowEventTriggerResult: {
            /**
             * Canceled
             * @description 已取消的等待行数
             * @default 0
             */
            canceled: number;
            /**
             * Event Name
             * @description 事件名
             */
            event_name: string;
            /**
             * Event Type
             * @description 事件类型（message / signal）
             */
            event_type: string;
            /**
             * Expired
             * @description 条件置 expired 的等待行数
             * @default 0
             */
            expired: number;
            /**
             * Failed
             * @description 推进失败置实例 abnormal 的等待行数
             * @default 0
             */
            failed: number;
            /**
             * Instances
             * @description 逐等待行结果（按等待行主键升序）
             */
            instances?: components["schemas"]["WorkflowEventInstanceResult"][];
            /**
             * Matched
             * @description 命中的等待行总数（受上限保护）
             * @default 0
             */
            matched: number;
            /**
             * Skipped
             * @description 锁内复判跳过 / 无需推进的等待行数
             * @default 0
             */
            skipped: number;
            /**
             * Status
             * @description 结果分类（triggered / unmatched / expired / canceled / failed / skipped）
             */
            status: string;
            /**
             * Triggered
             * @description 条件置 triggered 并推进的等待行数
             * @default 0
             */
            triggered: number;
            /**
             * Truncated
             * @description 候选数超过匹配上限（剩余等待行保留待下次触发）
             * @default false
             */
            truncated: boolean;
        };
        /**
         * WorkflowRecordItem
         * @description 审批记录条目（实例全链路轨迹，`action` 覆盖五类动作）。
         */
        WorkflowRecordItem: {
            /**
             * Action
             * @description 动作（approve / reject / withdraw / transfer / comment）
             */
            action: string;
            /**
             * Assignee Id
             * @description 动作执行人用户 ID
             */
            assignee_id: string;
            /**
             * Assignee Name
             * @description 动作执行人展示名（快照）
             * @default
             */
            assignee_name: string;
            /**
             * Attachments
             * @description 审批附件对象数组（缺省空列表）
             */
            attachments: components["schemas"]["ApprovalAttachment"][];
            /**
             * Comment
             * @description 审批意见 / 评论原文（不翻译、不裁剪）
             */
            comment?: string | null;
            /**
             * Created At
             * Format: date-time
             * @description 记录创建时间（UTC）
             */
            created_at: string;
            /**
             * Id
             * @description 记录主键（雪花 ID，字符串输出）
             */
            id: string;
            /**
             * Instance Id
             * @description 所属流程实例
             */
            instance_id: string;
            /**
             * Node Id
             * @description BPMN 节点标识（可空，归一为空串）
             * @default
             */
            node_id: string;
            /**
             * Node Instance Id
             * @description 关联节点实例（实例级动作为空）
             */
            node_instance_id?: string | null;
            /**
             * Node Name
             * @description 节点名称（快照）
             * @default
             */
            node_name: string;
            /**
             * Target Node Id
             * @description 驳回退回目标节点 ID（终止驳回为空）
             */
            target_node_id?: string | null;
            /**
             * Target Task Id
             * @description 转办新建目标任务 ID
             */
            target_task_id?: string | null;
            /**
             * Task Id
             * @description 关联审批任务（实例级动作为空）
             */
            task_id?: string | null;
            /**
             * Transfer To Id
             * @description 转办目标审批人用户 ID
             */
            transfer_to_id?: string | null;
            /**
             * Transfer To Name
             * @description 转办目标审批人展示名
             */
            transfer_to_name?: string | null;
        };
        /**
         * WorkflowTaskItem
         * @description 我的待办 / 已办条目（任务摘要 + 所属实例摘要）。
         */
        WorkflowTaskItem: {
            /**
             * Assignee Id
             * @description 审批人用户标识
             */
            assignee_id: string;
            /**
             * Assignee Name
             * @description 审批人展示名（快照）
             * @default
             */
            assignee_name: string;
            /**
             * Completed At
             * @description 完成时间（UTC；待办为空）
             */
            completed_at?: string | null;
            /**
             * Created At
             * Format: date-time
             * @description 任务创建时间（UTC）
             */
            created_at: string;
            /**
             * Deadline
             * @description 截止时间（UTC；为空表示未启用超时）
             */
            deadline?: string | null;
            /**
             * Id
             * @description 任务主键（雪花 ID，字符串输出）
             */
            id: string;
            /** @description 所属流程实例摘要 */
            instance: components["schemas"]["ProcessInstanceSummary"];
            /**
             * Instance Id
             * @description 所属流程实例主键
             */
            instance_id: string;
            /**
             * Node Id
             * @description BPMN 节点标识
             */
            node_id: string;
            /**
             * Node Instance Id
             * @description 所属节点实例主键
             */
            node_instance_id: string;
            /**
             * Node Name
             * @description 节点名称（快照）
             * @default
             */
            node_name: string;
            /**
             * Status
             * @description 任务状态（pending / done）
             */
            status: string;
        };
    };
    responses: never;
    parameters: never;
    requestBodies: never;
    headers: never;
    pathItems: never;
}
export type $defs = Record<string, never>;
export interface operations {
    root__get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    list_plugins_api_v1_plugins_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    get_plugin_api_v1_plugins__plugin_key__get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                /** @description 能力域键（如 object_storage） */
                plugin_key: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    recover_branches_api_v1_txn_branches_get: {
        parameters: {
            query: {
                /** @description 目标库键（不透明库键） */
                db_key: string;
            };
            header?: {
                Authorization?: string | null;
            };
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_BranchRecoverView_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    execute_branch_api_v1_txn_branches_post: {
        parameters: {
            query?: never;
            header?: {
                Authorization?: string | null;
            };
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["BranchExecuteRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_BranchStateView_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    branch_state_api_v1_txn_branches__xid__get: {
        parameters: {
            query: {
                /** @description 目标库键（不透明库键） */
                db_key: string;
            };
            header?: {
                Authorization?: string | null;
            };
            path: {
                xid: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_BranchStateView_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    commit_branch_api_v1_txn_branches__xid__commit_post: {
        parameters: {
            query: {
                /** @description 目标库键（不透明库键） */
                db_key: string;
            };
            header?: {
                Authorization?: string | null;
            };
            path: {
                xid: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_BranchStateView_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    rollback_branch_api_v1_txn_branches__xid__rollback_post: {
        parameters: {
            query: {
                /** @description 目标库键（不透明库键） */
                db_key: string;
            };
            header?: {
                Authorization?: string | null;
            };
            path: {
                xid: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_BranchStateView_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    get_expression_context_api_v1_wf_expressions_context_post: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ExpressionContextRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_ExpressionContextResponse_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    validate_expression_api_v1_wf_expressions_validate_post: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ExpressionValidateRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_ExpressionValidateResponse_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    list_process_instances_api_v1_wf_instances_get: {
        parameters: {
            query?: {
                /** @description 实例状态（逗号分隔多值 IN：running / finished / rejected / abnormal） */
                status?: string | null;
                /** @description 业务类型（精确筛选） */
                business_type?: string | null;
                /** @description 业务单据标识（精确筛选） */
                business_id?: string | null;
                /** @description 发起人用户标识（正整数） */
                initiator_id?: number | null;
                /** @description 流程标识（精确筛选） */
                definition_key?: string | null;
                /** @description 时间下限（ISO 8601 UTC） */
                start_at?: string | null;
                /** @description 时间上限（ISO 8601 UTC） */
                end_at?: string | null;
                /** @description 页码（从 1 起） */
                page?: number;
                /** @description 每页条数（默认 20，上限 200） */
                size?: number;
                /** @description 排序字段，逗号分隔多值（如 status,created_at） */
                order_by?: string | null;
                /** @description 排序方向数组，与 order_by 位置一一对应 */
                order?: string[] | null;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_BasePageResponse_ProcessInstanceSummary__"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    start_process_instance_api_v1_wf_instances_post: {
        parameters: {
            query?: never;
            header: {
                /** @description 写接口幂等键（必填；缺失 / 空白 / 超长 10001） */
                "Idempotency-Key": string;
            };
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ProcessInstanceStartRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_ProcessInstanceSummary_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    list_my_instances_api_v1_wf_instances_mine_get: {
        parameters: {
            query?: {
                /** @description 实例状态（逗号分隔多值 IN：running / finished / rejected / abnormal） */
                status?: string | null;
                /** @description 业务类型（精确筛选） */
                business_type?: string | null;
                /** @description 业务单据标识（精确筛选） */
                business_id?: string | null;
                /** @description 流程标识（精确筛选） */
                definition_key?: string | null;
                /** @description 时间下限（ISO 8601 UTC） */
                start_at?: string | null;
                /** @description 时间上限（ISO 8601 UTC） */
                end_at?: string | null;
                /** @description 页码（从 1 起） */
                page?: number;
                /** @description 每页条数（默认 20，上限 200） */
                size?: number;
                /** @description 排序字段，逗号分隔多值（如 status,created_at） */
                order_by?: string | null;
                /** @description 排序方向数组，与 order_by 位置一一对应 */
                order?: string[] | null;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_BasePageResponse_ProcessInstanceSummary__"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    get_process_instance_api_v1_wf_instances__instance_id__get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                /** @description 流程实例主键（雪花 ID，正整数） */
                instance_id: number;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_ProcessInstanceDetail_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    abort_process_instance_api_v1_wf_instances__instance_id__abort_post: {
        parameters: {
            query?: never;
            header: {
                /** @description 写接口幂等键（必填；缺失 / 空白 / 超长 10001） */
                "Idempotency-Key": string;
            };
            path: {
                /** @description 流程实例主键（雪花 ID，正整数） */
                instance_id: number;
            };
            cookie?: never;
        };
        requestBody?: {
            content: {
                "application/json": components["schemas"]["ProcessInstanceManageRequest"] | null;
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_ProcessInstanceSummary_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    list_instance_records_api_v1_wf_instances__instance_id__records_get: {
        parameters: {
            query?: {
                /** @description 页码（从 1 起） */
                page?: number;
                /** @description 每页条数（默认 20，上限 200） */
                size?: number;
                /** @description 排序字段，逗号分隔多值（如 status,created_at） */
                order_by?: string | null;
                /** @description 排序方向数组，与 order_by 位置一一对应 */
                order?: string[] | null;
            };
            header?: never;
            path: {
                /** @description 流程实例主键（雪花 ID，正整数） */
                instance_id: number;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_BasePageResponse_WorkflowRecordItem__"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    resume_process_instance_api_v1_wf_instances__instance_id__resume_post: {
        parameters: {
            query?: never;
            header: {
                /** @description 写接口幂等键（必填；缺失 / 空白 / 超长 10001） */
                "Idempotency-Key": string;
            };
            path: {
                /** @description 流程实例主键（雪花 ID，正整数） */
                instance_id: number;
            };
            cookie?: never;
        };
        requestBody?: {
            content: {
                "application/json": components["schemas"]["ProcessInstanceManageRequest"] | null;
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_ProcessInstanceSummary_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    withdraw_process_instance_api_v1_wf_instances__instance_id__withdraw_post: {
        parameters: {
            query?: never;
            header: {
                /** @description 写接口幂等键（必填；缺失 / 空白 / 超长 10001） */
                "Idempotency-Key": string;
            };
            path: {
                /** @description 流程实例主键（雪花 ID，正整数） */
                instance_id: number;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ProcessInstanceWithdrawRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_ProcessInstanceSummary_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    trigger_workflow_event_api_v1_wf_internal_events_trigger_post: {
        parameters: {
            query?: never;
            header: {
                /** @description 写接口幂等键（必填；缺失 / 空白 / 超长 10001） */
                "Idempotency-Key": string;
                Authorization?: string | null;
            };
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["EventTriggerRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_WorkflowEventTriggerResult_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    query_business_instances_api_v1_wf_internal_instances_get: {
        parameters: {
            query: {
                /** @description 业务类型（必填，精确匹配） */
                business_type: string;
                /** @description 业务单据标识（必填，精确匹配） */
                business_id: string;
                /** @description 实例状态（逗号分隔多值 IN：running / finished / rejected / abnormal） */
                status?: string | null;
                /** @description 流程标识（精确筛选） */
                definition_key?: string | null;
                /** @description 页码（从 1 起） */
                page?: number;
                /** @description 每页条数（默认 20，上限 200） */
                size?: number;
                /** @description 排序字段，逗号分隔多值（如 status,created_at） */
                order_by?: string | null;
                /** @description 排序方向数组，与 order_by 位置一一对应 */
                order?: string[] | null;
            };
            header?: {
                Authorization?: string | null;
            };
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_BasePageResponse_ProcessInstanceSummary__"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    internal_start_process_instance_api_v1_wf_internal_instances_post: {
        parameters: {
            query?: never;
            header: {
                /** @description 写接口幂等键（必填；缺失 / 空白 / 超长 10001） */
                "Idempotency-Key": string;
                Authorization?: string | null;
            };
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ProcessInstanceInternalStartRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_ProcessInstanceSummary_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    import_process_template_api_v1_wf_internal_process_templates_import_post: {
        parameters: {
            query?: never;
            header?: {
                Authorization?: string | null;
            };
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ProcessTemplateImportRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_ProcessTemplateImportResult_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    internal_todo_count_api_v1_wf_internal_todo_count_get: {
        parameters: {
            query: {
                /** @description 用户主键（由调用方服务身份担保） */
                user_id: number;
            };
            header?: {
                Authorization?: string | null;
            };
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_TodoCountResponse_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    list_process_templates_api_v1_wf_process_templates_get: {
        parameters: {
            query?: {
                /** @description 来源产品键（精确筛选） */
                product_key?: string | null;
                /** @description 模板键（精确筛选） */
                template_key?: string | null;
                /** @description 流程定义标识（精确筛选） */
                definition_key?: string | null;
                /** @description 模板版本（精确筛选） */
                template_version?: string | null;
                /** @description 导入状态（imported / failed） */
                import_status?: string | null;
                /** @description 页码（从 1 起） */
                page?: number;
                /** @description 每页条数（默认 20，上限 200） */
                size?: number;
                /** @description 排序字段，逗号分隔多值（如 status,created_at） */
                order_by?: string | null;
                /** @description 排序方向数组，与 order_by 位置一一对应 */
                order?: string[] | null;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_BasePageResponse_ProcessTemplateRecord__"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    get_process_template_api_v1_wf_process_templates__template_id__get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                /** @description 模板登记行主键 */
                template_id: number;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_ProcessTemplateRecord_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    list_process_definitions_api_v1_wf_processes_get: {
        parameters: {
            query?: {
                /** @description 流程标识（精确筛选） */
                definition_key?: string | null;
                /** @description 流程标识 / 名称关键字（模糊筛选） */
                keyword?: string | null;
                /** @description 状态（draft / published / offline） */
                status?: string | null;
                /** @description 流程版本号（详情缺省最大版本） */
                definition_version?: number | null;
                /** @description 页码（从 1 起） */
                page?: number;
                /** @description 每页条数（默认 20，上限 200） */
                size?: number;
                /** @description 排序字段，逗号分隔多值（如 status,created_at） */
                order_by?: string | null;
                /** @description 排序方向数组，与 order_by 位置一一对应 */
                order?: string[] | null;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_BasePageResponse_ProcessDefinitionListItem__"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    save_process_definition_api_v1_wf_processes_post: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["ProcessDefinitionSaveRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_ProcessDefinitionDetail_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    get_process_definition_api_v1_wf_processes__definition_key__get: {
        parameters: {
            query?: {
                /** @description 流程版本号（详情缺省最大版本） */
                definition_version?: number | null;
            };
            header?: never;
            path: {
                /** @description 流程标识（snake_case，1~64） */
                definition_key: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_ProcessDefinitionDetail_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    deploy_process_definition_api_v1_wf_processes__definition_key__deploy_post: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                /** @description 流程标识（snake_case，1~64） */
                definition_key: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_ProcessDefinitionDetail_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    list_process_versions_api_v1_wf_processes__definition_key__versions_get: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                /** @description 流程标识（snake_case，1~64） */
                definition_key: string;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_list_ProcessDefinitionListItem__"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    delete_process_definition_api_v1_wf_processes__definition_key__versions__definition_version__delete: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                /** @description 流程标识（snake_case，1~64） */
                definition_key: string;
                /** @description 流程版本号 */
                definition_version: number;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_NoneType_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    offline_process_definition_api_v1_wf_processes__definition_key__versions__definition_version__offline_post: {
        parameters: {
            query?: never;
            header?: never;
            path: {
                /** @description 流程标识（snake_case，1~64） */
                definition_key: string;
                /** @description 流程版本号 */
                definition_version: number;
            };
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_ProcessDefinitionListItem_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    list_service_task_handlers_api_v1_wf_service_task_handlers_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_ServiceTaskHandlerListResult_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    list_my_done_tasks_api_v1_wf_tasks_done_get: {
        parameters: {
            query?: {
                /** @description 业务类型（精确筛选） */
                business_type?: string | null;
                /** @description 业务单据标识（精确筛选） */
                business_id?: string | null;
                /** @description 流程标识（精确筛选） */
                definition_key?: string | null;
                /** @description 时间下限（ISO 8601 UTC） */
                start_at?: string | null;
                /** @description 时间上限（ISO 8601 UTC） */
                end_at?: string | null;
                /** @description 页码（从 1 起） */
                page?: number;
                /** @description 每页条数（默认 20，上限 200） */
                size?: number;
                /** @description 排序字段，逗号分隔多值（如 status,created_at） */
                order_by?: string | null;
                /** @description 排序方向数组，与 order_by 位置一一对应 */
                order?: string[] | null;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_BasePageResponse_WorkflowTaskItem__"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    list_my_todo_tasks_api_v1_wf_tasks_todo_get: {
        parameters: {
            query?: {
                /** @description 业务类型（精确筛选） */
                business_type?: string | null;
                /** @description 业务单据标识（精确筛选） */
                business_id?: string | null;
                /** @description 流程标识（精确筛选） */
                definition_key?: string | null;
                /** @description 时间下限（ISO 8601 UTC） */
                start_at?: string | null;
                /** @description 时间上限（ISO 8601 UTC） */
                end_at?: string | null;
                /** @description 页码（从 1 起） */
                page?: number;
                /** @description 每页条数（默认 20，上限 200） */
                size?: number;
                /** @description 排序字段，逗号分隔多值（如 status,created_at） */
                order_by?: string | null;
                /** @description 排序方向数组，与 order_by 位置一一对应 */
                order?: string[] | null;
            };
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_BasePageResponse_WorkflowTaskItem__"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    approve_task_api_v1_wf_tasks__task_id__approve_post: {
        parameters: {
            query?: never;
            header: {
                /** @description 写接口幂等键（必填；缺失 / 空白 / 超长 10001） */
                "Idempotency-Key": string;
            };
            path: {
                /** @description 审批任务主键（雪花 ID，正整数） */
                task_id: number;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["TaskApproveRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_ProcessInstanceSummary_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    transfer_task_api_v1_wf_tasks__task_id__transfer_post: {
        parameters: {
            query?: never;
            header: {
                /** @description 写接口幂等键（必填；缺失 / 空白 / 超长 10001） */
                "Idempotency-Key": string;
            };
            path: {
                /** @description 审批任务主键（雪花 ID，正整数） */
                task_id: number;
            };
            cookie?: never;
        };
        requestBody: {
            content: {
                "application/json": components["schemas"]["TaskTransferRequest"];
            };
        };
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse_ProcessInstanceSummary_"];
                };
            };
            /** @description 未认证 */
            401: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 无权限 */
            403: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 资源不存在 */
            404: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description Validation Error */
            422: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["HTTPValidationError"];
                };
            };
            /** @description 限流 */
            429: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
            /** @description 服务异常 */
            500: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": components["schemas"]["ApiResponse"];
                };
            };
        };
    };
    healthz_healthz_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": {
                        [key: string]: unknown;
                    };
                };
            };
        };
    };
    readyz_readyz_get: {
        parameters: {
            query?: never;
            header?: never;
            path?: never;
            cookie?: never;
        };
        requestBody?: never;
        responses: {
            /** @description Successful Response */
            200: {
                headers: {
                    [name: string]: unknown;
                };
                content: {
                    "application/json": unknown;
                };
            };
        };
    };
}

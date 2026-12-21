"""服务任务能力域公共出口（03_06）：描述符、注册表、内建声明、执行器与映射契约。"""

from bms_workflow.domains.workflow.services.service_task.builtin import (
    PLATFORM_ECHO_HANDLER_KEY,
    PLATFORM_USER_LOOKUP_HANDLER_KEY,
    PlatformEchoHandler,
    PlatformUserLookupHandler,
    builtin_declarations,
    default_service_task_registry,
)
from bms_workflow.domains.workflow.services.service_task.contracts import (
    apply_output_mapping,
    parse_json_mapping,
    parse_output_mapping,
    resolve_input_mapping,
    resolve_variable_path,
    validate_input_mapping_object,
    validate_output_mapping_object,
    validate_outputs,
)
from bms_workflow.domains.workflow.services.service_task.descriptors import (
    ERROR_POLICY_FAIL,
    ERROR_POLICY_RETRY,
    REASON_FAILED,
    REASON_INPUT_INVALID,
    REASON_OUTPUT_INVALID,
    REASON_TIMEOUT,
    REASON_UNREGISTERED,
    SERVICE_TASK_REASONS,
    ServiceTaskFieldSchema,
    ServiceTaskHandlerDescriptor,
    validate_handler_descriptor,
)
from bms_workflow.domains.workflow.services.service_task.executor import (
    ServiceTaskCallRequest,
    ServiceTaskExecutor,
)
from bms_workflow.domains.workflow.services.service_task.handlers import (
    BaseServiceTaskHandler,
    ServiceTaskExecutionFailure,
    ServiceTaskHandlerContext,
    ServiceTaskInvocation,
)
from bms_workflow.domains.workflow.services.service_task.registry import (
    RegisteredServiceTaskHandler,
    ServiceTaskHandlerRegistry,
    default_allowed_capabilities,
)
from bms_workflow.domains.workflow.services.service_task.runtime import (
    ServiceTaskRuntimeContext,
    current_service_task_context,
    using_service_task_context,
)

__all__ = [
    "ERROR_POLICY_FAIL",
    "ERROR_POLICY_RETRY",
    "PLATFORM_ECHO_HANDLER_KEY",
    "PLATFORM_USER_LOOKUP_HANDLER_KEY",
    "REASON_FAILED",
    "REASON_INPUT_INVALID",
    "REASON_OUTPUT_INVALID",
    "REASON_TIMEOUT",
    "REASON_UNREGISTERED",
    "SERVICE_TASK_REASONS",
    "BaseServiceTaskHandler",
    "PlatformEchoHandler",
    "PlatformUserLookupHandler",
    "RegisteredServiceTaskHandler",
    "ServiceTaskCallRequest",
    "ServiceTaskExecutionFailure",
    "ServiceTaskExecutor",
    "ServiceTaskFieldSchema",
    "ServiceTaskHandlerContext",
    "ServiceTaskHandlerDescriptor",
    "ServiceTaskHandlerRegistry",
    "ServiceTaskInvocation",
    "ServiceTaskRuntimeContext",
    "apply_output_mapping",
    "builtin_declarations",
    "current_service_task_context",
    "default_allowed_capabilities",
    "default_service_task_registry",
    "parse_json_mapping",
    "parse_output_mapping",
    "resolve_input_mapping",
    "resolve_variable_path",
    "using_service_task_context",
    "validate_handler_descriptor",
    "validate_input_mapping_object",
    "validate_output_mapping_object",
    "validate_outputs",
]

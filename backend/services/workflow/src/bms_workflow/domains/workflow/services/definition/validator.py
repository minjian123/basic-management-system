"""流程定义校验器与装配资源：保存 / 发布前的 BPMN 全量校验与 SpiffWorkflow 预解析。

- `DefinitionValidator.validate`：空值 / 60000 字节上限 / 专用线程池内结构校验 + SpiffWorkflow 预解析；
  空 / 超限 / 解析 / 结构校验失败统一映射 `60006`，错误数据保留 02_01 字段并追加
  `errors` / 顶层 `elementId` / `errors_truncated`；线程池超时映射 `60009`；
- `DefinitionValidationResource`：服务装配期创建（`configure_service` 注入并登记到
  `app.state.resources`，停机统一回收），选项复用 `[workflow_engine].options`；
- 校验器是保存 / 发布校验的唯一入口；脚本表达式校验与服务任务处理器目录可注入，
  02_03 / 03_06 分别替换真实实现。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, cast

from fastapi import Request

from bms_core.core.capability import BaseAsyncResource
from bms_core.core.concurrent import (
    ConcurrentStableDict,
    ConcurrentStableFrozenList,
    ConcurrentStableList,
)
from bms_core.core.config import Settings
from bms_core.core.objects import BaseValueObject
from bms_core.core.roots import BaseFrameworkObject
from bms_core.core.serialization import normalize_collections
from bms_core.workflow.errors import WorkflowDefinitionInvalidError, WorkflowEngineError
from bms_workflow.domains.workflow.services.definition.bpmn_validator import (
    BpmnDefinitionValidator,
    BpmnValidationIssue,
    BpmnValidationReport,
)
from bms_workflow.domains.workflow.services.definition.service_tasks import ServiceTaskHandlerCatalog
from bms_workflow.domains.workflow.services.engine.executor import AsyncThreadRunner
from bms_workflow.domains.workflow.services.engine.options import WorkflowEngineOptions
from bms_workflow.domains.workflow.services.engine.spiff_runtime import ParsedDefinition, SpiffRuntime
from bms_workflow.domains.workflow.services.expression.engine import SafeExpressionEngine

__all__ = [
    "MAX_BPMN_XML_BYTES",
    "DefinitionValidationResource",
    "DefinitionValidator",
    "get_definition_validator",
]

MAX_BPMN_XML_BYTES = 60000
"""BPMN XML 应用侧字节上限（UTF-8；超限映射 60006）。"""


def _error_data(
    reason: str,
    *,
    definition_key: str | None = None,
    definition_version: int | None = None,
    issues: ConcurrentStableList[BpmnValidationIssue] | None = None,
    errors_truncated: bool = False,
    detail: str | None = None,
    **extra: object,
) -> Any:
    """构造校验异常随附数据（原因 + 可选定义标识 + 可选错误明细；规整为 JSON 内置容器）。

    Args:
        reason: 原因分类（`empty` / `too_large` / `parse_error` / `validation_failed` / `timeout`）。
        definition_key: 流程标识（可空）。
        definition_version: 版本号（可空）。
        issues: 错误明细列表（可空；为 None 时不输出 `errors`）。
        errors_truncated: 错误明细是否被截断（错误明细存在时输出）。
        detail: 解析失败详情（可空；存在时输出）。
        **extra: 额外字段（如 `size` / `limit` / `timeout_seconds`）。

    Returns:
        Any: 数据映射（内置 dict，可被统一异常响应直接序列化）。
    """
    data: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    data.set("reason", reason)
    if definition_key is not None:
        data.set("definition_key", definition_key)
    if definition_version is not None:
        data.set("definition_version", definition_version)
    if issues is not None:
        normalized_issues: ConcurrentStableList[object] = ConcurrentStableList()
        first_element_id: str | None = None
        for issue in issues:
            if first_element_id is None and issue.element_id is not None:
                first_element_id = issue.element_id
            normalized_issues.add(issue.to_data())
        data.set("errors", normalized_issues)
        data.set("errors_truncated", errors_truncated)
        if first_element_id is not None:
            data.set("elementId", first_element_id)
    if detail is not None:
        data.set("detail", detail)
    for key, value in extra.items():
        data.set(key, value)
    return normalize_collections(data)


def _issue_list(issue: BpmnValidationIssue) -> ConcurrentStableList[BpmnValidationIssue]:
    """将单条错误包装为列表。

    Args:
        issue: 错误明细。

    Returns:
        ConcurrentStableList[BpmnValidationIssue]: 仅含一条错误的列表。
    """
    return ConcurrentStableList((issue,))


@dataclass(frozen=True)
class _ValidationOutcome(BaseValueObject):
    """单次线程池校验结果（解析成功或校验失败二选一）。"""

    parsed: ParsedDefinition | None = None
    report: BpmnValidationReport | None = None


class DefinitionValidator(BaseFrameworkObject):
    """流程定义预解析校验器（结构校验 + 同步 SpiffWorkflow 解析经专用线程池 + 超时）。"""

    def __init__(
        self,
        *,
        runtime: SpiffRuntime,
        runner: AsyncThreadRunner,
        timeout_seconds: float,
        structure_validator: BpmnDefinitionValidator | None = None,
        expression_engine: SafeExpressionEngine | None = None,
        handler_catalog: ServiceTaskHandlerCatalog | None = None,
    ) -> None:
        """初始化校验器。

        Args:
            runtime: SpiffWorkflow 同步适配内核。
            runner: 专用线程池执行器。
            timeout_seconds: 单次解析超时（秒）。
            structure_validator: 结构校验器（缺省按端口构造）。
            expression_engine: 统一安全表达式引擎（透传结构校验器）。
            handler_catalog: 服务任务处理器目录端口（透传结构校验器）。
        """
        self._runtime = runtime
        self._runner = runner
        self._timeout_seconds = timeout_seconds
        self._structure_validator = structure_validator or BpmnDefinitionValidator(
            expression_engine=expression_engine,
            handler_catalog=handler_catalog,
        )

    def _validate_sync(self, bpmn_xml: str) -> _ValidationOutcome:
        """线程内同步执行结构校验与 Spiff 预解析。

        Args:
            bpmn_xml: BPMN 2.0 XML 文本。

        Returns:
            _ValidationOutcome: 预解析结果或校验报告。
        """
        report = self._structure_validator.validate(bpmn_xml)
        if report.parse_error or len(report.issues.to_list()) > 0:
            return _ValidationOutcome(report=report)
        try:
            parsed = self._runtime.parse_definition(bpmn_xml)
        except Exception as exc:
            detail = str(exc)[:255]
            raw_element_id = getattr(exc, "id", "")
            element_id = raw_element_id.strip() if isinstance(raw_element_id, str) and raw_element_id.strip() else None
            raw_tag = getattr(exc, "tag", "")
            element_type = raw_tag.rsplit(":", 1)[-1] if isinstance(raw_tag, str) and raw_tag else None
            issue = BpmnValidationIssue(
                code="SPIFF_PARSE_ERROR",
                message=f"SpiffWorkflow 预解析失败：{detail}"[:255],
                element_id=element_id,
                element_type=element_type,
            )
            parse_report = BpmnValidationReport(
                issues=ConcurrentStableFrozenList((issue,)),
                truncated=False,
                parse_error=True,
            )
            return _ValidationOutcome(report=parse_report)
        return _ValidationOutcome(parsed=parsed)

    async def validate(
        self,
        bpmn_xml: str,
        *,
        definition_key: str | None = None,
        definition_version: int | None = None,
    ) -> ParsedDefinition:
        """校验空值 / 字节上限 / 结构与安全规则并执行 SpiffWorkflow 预解析。

        Args:
            bpmn_xml: BPMN 2.0 XML 文本。
            definition_key: 流程标识（错误随附数据）。
            definition_version: 版本号（错误随附数据）。

        Returns:
            ParsedDefinition: 解析后的入口流程标识与名称。

        Raises:
            WorkflowDefinitionInvalidError: 空 XML / 超过 60000 字节 / 解析失败 / 结构校验失败（60006）。
            WorkflowEngineError: 解析超时（60009，`reason="timeout"`）。
        """
        if not bpmn_xml.strip():
            issue = BpmnValidationIssue(code="EMPTY_XML", message="流程定义 XML 为空")
            raise WorkflowDefinitionInvalidError(
                "流程定义 XML 为空",
                data=_error_data(
                    "empty",
                    definition_key=definition_key,
                    definition_version=definition_version,
                    issues=_issue_list(issue),
                ),
            )
        size = len(bpmn_xml.encode("utf-8"))
        if size > MAX_BPMN_XML_BYTES:
            issue = BpmnValidationIssue(
                code="XML_TOO_LARGE",
                message="流程定义 XML 超过 60000 字节上限",
            )
            raise WorkflowDefinitionInvalidError(
                "流程定义 XML 超过 60000 字节上限",
                data=_error_data(
                    "too_large",
                    definition_key=definition_key,
                    definition_version=definition_version,
                    issues=_issue_list(issue),
                    size=size,
                    limit=MAX_BPMN_XML_BYTES,
                ),
            )
        try:
            outcome = await self._runner.run(
                lambda: self._validate_sync(bpmn_xml),
                timeout_seconds=self._timeout_seconds,
            )
        except WorkflowEngineError as exc:
            raise WorkflowEngineError(
                "流程定义解析超时",
                data=_error_data(
                    "timeout",
                    definition_key=definition_key,
                    definition_version=definition_version,
                    timeout_seconds=self._timeout_seconds,
                ),
            ) from exc
        except Exception as exc:
            raise WorkflowDefinitionInvalidError(
                "流程定义解析失败",
                data=_error_data(
                    "parse_error",
                    definition_key=definition_key,
                    definition_version=definition_version,
                    detail=str(exc)[:255],
                ),
            ) from exc
        if outcome.report is not None:
            report = outcome.report
            issues = ConcurrentStableList(report.issues.to_list())
            first_issue = report.issues.to_list()[0]
            if report.parse_error:
                raise WorkflowDefinitionInvalidError(
                    "流程定义 XML 解析失败",
                    data=_error_data(
                        "parse_error",
                        definition_key=definition_key,
                        definition_version=definition_version,
                        issues=issues,
                        errors_truncated=report.truncated,
                        detail=first_issue.message[:255],
                    ),
                )
            raise WorkflowDefinitionInvalidError(
                "流程定义校验失败",
                data=_error_data(
                    "validation_failed",
                    definition_key=definition_key,
                    definition_version=definition_version,
                    issues=issues,
                    errors_truncated=report.truncated,
                ),
            )
        return cast("ParsedDefinition", outcome.parsed)


class DefinitionValidationResource(BaseAsyncResource):
    """定义校验器应用资源：持有线程池与校验器，停机统一回收。"""

    def __init__(self, *, validator: DefinitionValidator, runner: AsyncThreadRunner) -> None:
        """初始化资源。

        Args:
            validator: 定义校验器实例。
            runner: 校验器专用线程池（释放时关闭）。
        """
        self._validator = validator
        self._runner = runner

    @property
    def validator(self) -> DefinitionValidator:
        """定义校验器实例。

        Returns:
            DefinitionValidator: 校验器。
        """
        return self._validator

    @classmethod
    def from_settings(cls, settings: Settings) -> DefinitionValidationResource:
        """按 `[workflow_engine].options` 构造校验器资源。

        Args:
            settings: 应用配置。

        Returns:
            DefinitionValidationResource: 新资源（线程池惰性创建）。
        """
        options = WorkflowEngineOptions.from_selection(settings.workflow_engine.options)
        runner = AsyncThreadRunner(max_workers=options.max_workers)
        from bms_workflow.domains.workflow.services.service_task.builtin import default_service_task_registry

        validator = DefinitionValidator(
            runtime=SpiffRuntime(),
            runner=runner,
            timeout_seconds=options.timeout_seconds,
            handler_catalog=default_service_task_registry(),
        )
        return cls(validator=validator, runner=runner)

    async def aclose(self) -> None:
        """关闭校验器线程池（幂等）。"""
        await self._runner.aclose()


def get_definition_validator(request: Request) -> DefinitionValidator:
    """取应用装配的定义校验器（依赖注入提供者）。

    Args:
        request: 请求对象。

    Returns:
        DefinitionValidator: 校验器实例。

    Raises:
        RuntimeError: 应用未装配定义校验器（未走 `ApplicationFactory.configure_service` 的局部壳）。
    """
    validator = getattr(request.app.state, "definition_validator", None)
    if validator is None:
        raise RuntimeError("定义校验器未装配：请经 ApplicationFactory 启动服务")
    return cast("DefinitionValidator", validator)

"""表达式校验接口业务服务（02_03）：来源解析、schema 组装与目录输出。

- `validate` / `context` 按 `bpmn_xml`（优先）或 `definition_key`（缺省最大版本 / 指定版本）解析变量
  schema；两者都缺省时仅使用内置上下文与白名单函数；
- 正常表达式校验始终返回成功业务响应（`valid=false` 表示表达式不合规）；XML 非法 / 变量声明非法
  统一映射既有 `60006`，流程定义不存在映射 `60001`；
- 只读：不写库、不执行表达式、不发事件。
"""

from __future__ import annotations

from typing import cast

from bms_core.core.concurrent import ConcurrentStableDict, ConcurrentStableList
from bms_core.core.roots import BaseFrameworkObject
from bms_core.core.serialization import normalize_collections
from bms_core.db.session import DbSession
from bms_core.db.unit_of_work import UnitOfWork
from bms_core.workflow.errors import WorkflowDefinitionInvalidError, WorkflowDefinitionNotFoundError
from bms_workflow.domains.workflow.repositories.process import WfProcessRepository
from bms_workflow.domains.workflow.schemas.expression import (
    EXPRESSION_KIND_CONDITION,
    EXPRESSION_KIND_NUMERIC,
    ExpressionContextRequest,
    ExpressionContextResponse,
    ExpressionFunctionView,
    ExpressionIssueView,
    ExpressionLimitsView,
    ExpressionValidateRequest,
    ExpressionValidateResponse,
    ExpressionVariableView,
)
from bms_workflow.domains.workflow.services.expression.engine import SafeExpressionEngine
from bms_workflow.domains.workflow.services.expression.functions import FUNCTION_SPECS
from bms_workflow.domains.workflow.services.expression.issues import ExpressionIssue
from bms_workflow.domains.workflow.services.expression.schema import VariableSchema, empty_variable_schema
from bms_workflow.domains.workflow.services.expression.xml_schema import extract_schema_from_xml

__all__ = ["ExpressionService"]

_PARSE_ERROR_CODES = ("XML_INVALID", "XML_UNSAFE")


def _invalid_error(
    issue: ExpressionIssue,
    *,
    definition_key: str | None,
    definition_version: int | None,
) -> WorkflowDefinitionInvalidError:
    """把表达式来源解析问题映射为 60006 业务异常。

    Args:
        issue: 问题明细。
        definition_key: 流程标识（可空）。
        definition_version: 版本号（可空）。

    Returns:
        WorkflowDefinitionInvalidError: 60006 异常实例。
    """
    data: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    data.set("reason", "parse_error" if issue.code in _PARSE_ERROR_CODES else "validation_failed")
    if definition_key is not None:
        data.set("definition_key", definition_key)
    if definition_version is not None:
        data.set("definition_version", definition_version)
    item: ConcurrentStableDict[str, object] = ConcurrentStableDict()
    item.set("code", issue.code)
    item.set("message", issue.message)
    errors: ConcurrentStableList[ConcurrentStableDict[str, object]] = ConcurrentStableList((item,))
    data.set("errors", errors)
    data.set("errors_truncated", False)
    return WorkflowDefinitionInvalidError(
        "流程定义变量来源解析失败",
        data=normalize_collections(data),
    )


def _issue_view(issue: ExpressionIssue) -> ExpressionIssueView:
    """问题明细 → 接口契约视图。

    Args:
        issue: 引擎问题明细。

    Returns:
        ExpressionIssueView: 契约视图。
    """
    return ExpressionIssueView(
        code=issue.code,
        message=issue.message,
        line=issue.line,
        column=issue.column,
        offset=issue.offset,
        length=issue.length,
        variable=issue.variable,
    )


class ExpressionService(BaseFrameworkObject):
    """表达式校验 / 上下文目录服务（请求级：工作单元 + 统一表达式引擎）。"""

    def __init__(self, *, uow: UnitOfWork, engine: SafeExpressionEngine) -> None:
        """初始化。

        Args:
            uow: 请求级工作单元（workflow 服务租户库）。
            engine: 统一安全表达式引擎。
        """
        self._uow = uow
        self._engine = engine

    async def validate(self, req: ExpressionValidateRequest) -> ExpressionValidateResponse:
        """校验表达式 / 脚本正文。

        Args:
            req: 校验请求。

        Returns:
            ExpressionValidateResponse: 校验结果（valid + 问题列表）。
        """
        schema = await self._resolve_schema(
            bpmn_xml=req.bpmn_xml,
            definition_key=req.definition_key,
            definition_version=req.definition_version,
        )
        if req.kind == EXPRESSION_KIND_CONDITION:
            issues = self._engine.validate_condition(req.expression, schema)
        elif req.kind == EXPRESSION_KIND_NUMERIC:
            issues = self._engine.validate_numeric(req.expression, schema)
        else:
            issues = self._engine.validate_script(req.expression, schema)
        errors: ConcurrentStableList[ExpressionIssueView] = ConcurrentStableList()
        for issue in issues:
            errors.add(_issue_view(issue))
        return ExpressionValidateResponse(valid=len(errors) == 0, kind=req.kind, errors=errors)

    async def context(self, req: ExpressionContextRequest) -> ExpressionContextResponse:
        """输出表达式上下文目录（变量提示 / 白名单函数 / 上限）。

        Args:
            req: 上下文目录请求。

        Returns:
            ExpressionContextResponse: 上下文目录。
        """
        schema = await self._resolve_schema(
            bpmn_xml=req.bpmn_xml,
            definition_key=req.definition_key,
            definition_version=req.definition_version,
        )
        variables: ConcurrentStableList[ExpressionVariableView] = ConcurrentStableList()
        for hint in schema.hints():
            variables.add(
                ExpressionVariableView(
                    name=hint.name,
                    type=hint.type,
                    source=hint.source,
                    readonly=hint.readonly,
                )
            )
        functions: ConcurrentStableList[ExpressionFunctionView] = ConcurrentStableList()
        for spec in FUNCTION_SPECS.values():
            functions.add(
                ExpressionFunctionView(
                    name=spec.name,
                    signature=spec.signature,
                    return_type=spec.return_type,
                    description=spec.description,
                )
            )
        limits = self._engine.limits
        return ExpressionContextResponse(
            variables=variables,
            functions=functions,
            limits=ExpressionLimitsView(
                max_expression_length=limits.max_expression_length,
                max_script_length=limits.max_script_length,
                max_script_statements=limits.max_script_statements,
                max_ast_nodes=limits.max_ast_nodes,
                max_nesting_depth=limits.max_nesting_depth,
                max_evaluation_steps=limits.max_evaluation_steps,
                max_evaluation_timeout_seconds=limits.evaluation_timeout_seconds,
                max_variables_json_length=limits.max_variables_json_length,
            ),
        )

    async def _resolve_schema(
        self,
        *,
        bpmn_xml: str | None,
        definition_key: str | None,
        definition_version: int | None,
    ) -> VariableSchema:
        """按来源解析变量 schema。

        Args:
            bpmn_xml: 草稿 XML（优先）。
            definition_key: 流程标识。
            definition_version: 流程版本号。

        Returns:
            VariableSchema: 变量 schema。

        Raises:
            WorkflowDefinitionInvalidError: XML / 变量声明非法（60006）。
            WorkflowDefinitionNotFoundError: 流程定义不存在（60001）。
        """
        if bpmn_xml is not None:
            return self._schema_from_xml(bpmn_xml, definition_key=definition_key, definition_version=definition_version)
        if definition_key is None:
            return empty_variable_schema()
        async with self._uow.begin():
            repo = WfProcessRepository(cast("DbSession", self._uow.session))
            row = (
                await repo.get_by_key_version(definition_key, definition_version)
                if definition_version is not None
                else await repo.get_latest(definition_key)
            )
            if row is None:
                data: ConcurrentStableDict[str, object] = ConcurrentStableDict()
                data.set("reason", "definition_not_found")
                data.set("definition_key", definition_key)
                if definition_version is not None:
                    data.set("definition_version", definition_version)
                raise WorkflowDefinitionNotFoundError(
                    "流程定义不存在",
                    data=normalize_collections(data),
                )
            stored_xml = str(row.bpmn_xml)
            stored_version = int(row.definition_version)
        return self._schema_from_xml(
            stored_xml,
            definition_key=definition_key,
            definition_version=stored_version,
        )

    @staticmethod
    def _schema_from_xml(
        bpmn_xml: str,
        *,
        definition_key: str | None,
        definition_version: int | None,
    ) -> VariableSchema:
        """从 XML 提取 schema，失败映射 60006。

        Args:
            bpmn_xml: BPMN XML 文本。
            definition_key: 流程标识（错误随附数据）。
            definition_version: 版本号（错误随附数据）。

        Returns:
            VariableSchema: 变量 schema。

        Raises:
            WorkflowDefinitionInvalidError: XML / 变量声明非法（60006）。
        """
        result = extract_schema_from_xml(bpmn_xml)
        if result.issue is not None:
            raise _invalid_error(
                result.issue,
                definition_key=definition_key,
                definition_version=definition_version,
            )
        return result.schema

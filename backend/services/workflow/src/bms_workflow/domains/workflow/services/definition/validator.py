"""流程定义校验器与装配资源：保存 / 发布前的 XML 上限与 SpiffWorkflow 预解析。

- `DefinitionValidator.validate`：空值 / 60000 字节上限 / 专用线程池内 SpiffWorkflow 预解析；
  解析失败映射 `60006`，线程池超时映射 `60009`；`data` 带 `reason` 与定义标识；
- `DefinitionValidationResource`：服务装配期创建（`configure_service` 注入并登记到
  `app.state.resources`，停机统一回收），选项复用 `[workflow_engine].options`；
- 校验器是保存 / 发布校验的唯一入口，02_02 / 02_03 在本类内扩展全量校验与错误定位。
"""

from __future__ import annotations

from typing import Any, cast

from fastapi import Request

from bms_core.core.capability import BaseAsyncResource
from bms_core.core.concurrent import ConcurrentStableDict
from bms_core.core.config import Settings
from bms_core.core.roots import BaseFrameworkObject
from bms_core.core.serialization import normalize_collections
from bms_core.workflow.errors import WorkflowDefinitionInvalidError, WorkflowEngineError
from bms_workflow.domains.workflow.services.engine.executor import AsyncThreadRunner
from bms_workflow.domains.workflow.services.engine.options import WorkflowEngineOptions
from bms_workflow.domains.workflow.services.engine.spiff_runtime import ParsedDefinition, SpiffRuntime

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
    **extra: object,
) -> Any:
    """构造校验异常随附数据（原因 + 可选定义标识；规整为 JSON 内置容器）。

    Args:
        reason: 原因分类（`empty` / `too_large` / `parse_error` / `timeout`）。
        definition_key: 流程标识（可空）。
        definition_version: 版本号（可空）。
        **extra: 额外字段（如 `detail` / `size` / `limit`）。

    Returns:
        Any: 数据映射（内置 dict，可被统一异常响应直接序列化）。
    """
    data = ConcurrentStableDict[str, object]()
    data.set("reason", reason)
    if definition_key is not None:
        data.set("definition_key", definition_key)
    if definition_version is not None:
        data.set("definition_version", definition_version)
    for key, value in extra.items():
        data.set(key, value)
    return normalize_collections(data)


class DefinitionValidator(BaseFrameworkObject):
    """流程定义预解析校验器（同步 SpiffWorkflow 解析经专用线程池 + 超时）。"""

    def __init__(
        self,
        *,
        runtime: SpiffRuntime,
        runner: AsyncThreadRunner,
        timeout_seconds: float,
    ) -> None:
        """初始化校验器。

        Args:
            runtime: SpiffWorkflow 同步适配内核。
            runner: 专用线程池执行器。
            timeout_seconds: 单次解析超时（秒）。
        """
        self._runtime = runtime
        self._runner = runner
        self._timeout_seconds = timeout_seconds

    async def validate(
        self,
        bpmn_xml: str,
        *,
        definition_key: str | None = None,
        definition_version: int | None = None,
    ) -> ParsedDefinition:
        """校验空值 / 字节上限并执行 SpiffWorkflow 预解析。

        Args:
            bpmn_xml: BPMN 2.0 XML 文本。
            definition_key: 流程标识（错误随附数据）。
            definition_version: 版本号（错误随附数据）。

        Returns:
            ParsedDefinition: 解析后的入口流程标识与名称。

        Raises:
            WorkflowDefinitionInvalidError: 空 XML / 超过 60000 字节 / 解析失败（60006）。
            WorkflowEngineError: 解析超时（60009，`reason="timeout"`）。
        """
        if not bpmn_xml.strip():
            raise WorkflowDefinitionInvalidError(
                "流程定义 XML 为空",
                data=_error_data("empty", definition_key=definition_key, definition_version=definition_version),
            )
        size = len(bpmn_xml.encode("utf-8"))
        if size > MAX_BPMN_XML_BYTES:
            raise WorkflowDefinitionInvalidError(
                "流程定义 XML 超过 60000 字节上限",
                data=_error_data(
                    "too_large",
                    definition_key=definition_key,
                    definition_version=definition_version,
                    size=size,
                    limit=MAX_BPMN_XML_BYTES,
                ),
            )
        try:
            return await self._runner.run(
                lambda: self._runtime.parse_definition(bpmn_xml),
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
        validator = DefinitionValidator(
            runtime=SpiffRuntime(),
            runner=runner,
            timeout_seconds=options.timeout_seconds,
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

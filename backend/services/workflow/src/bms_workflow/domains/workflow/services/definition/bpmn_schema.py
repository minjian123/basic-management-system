"""BPMN 2.0 支持清单、属性白名单与校验常量（02_02 单一来源）。

支持清单以 SpiffWorkflow 3.2.0 解析器能力与 01_02 门禁 21 场景 + 02_02 补充实测为准；
DMN、未知命名空间、未支持事件定义与未纳入实测的元素统一拒绝。
"""

from __future__ import annotations

from bms_core.core.concurrent import ConcurrentStableFrozenDict, ConcurrentStableFrozenSet

__all__ = [
    "ACTIVITY_ELEMENTS",
    "ALLOWED_XML_NAMESPACES",
    "BMS_ATTRIBUTES_BY_ELEMENT",
    "BMS_NAMESPACE",
    "BPMN_DI_NAMESPACE",
    "BPMN_NAMESPACE",
    "CONDITION_SOURCE_ELEMENTS",
    "DATASTORE_ELEMENTS",
    "DC_NAMESPACE",
    "DI_NAMESPACE",
    "EVENT_DEFINITION_BY_ELEMENT",
    "EVENT_DEFINITION_REF_ATTRS",
    "FLOW_NODE_ELEMENTS",
    "GATEWAY_ELEMENTS",
    "MAX_NAME_LENGTH",
    "MAX_VALIDATION_ERRORS",
    "SCRIPT_FORMAT_CONTROLLED",
    "START_EVENT_DEFINITIONS",
    "SUB_SCOPE_ELEMENTS",
    "SUPPORTED_BPMN_ELEMENTS",
    "SUPPORTED_DI_ELEMENTS",
    "SUPPORTED_EVENT_DEFINITIONS",
    "XML_NAMESPACE",
    "XSI_NAMESPACE",
    "is_dmn_namespace",
]

BPMN_NAMESPACE = "http://www.omg.org/spec/BPMN/20100524/MODEL"
BPMN_DI_NAMESPACE = "http://www.omg.org/spec/BPMN/20100524/DI"
DC_NAMESPACE = "http://www.omg.org/spec/DD/20100524/DC"
DI_NAMESPACE = "http://www.omg.org/spec/DD/20100524/DI"
XSI_NAMESPACE = "http://www.w3.org/2001/XMLSchema-instance"
XML_NAMESPACE = "http://www.w3.org/XML/1998/namespace"
BMS_NAMESPACE = "http://bms.local/schema/bpmn"
"""平台扩展属性命名空间（决策 3；definitions 上声明 xmlns:bms）。"""

ALLOWED_XML_NAMESPACES: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet(
    {BPMN_NAMESPACE, BPMN_DI_NAMESPACE, DC_NAMESPACE, DI_NAMESPACE, XSI_NAMESPACE, XML_NAMESPACE, BMS_NAMESPACE}
)
"""XML 中允许出现的命名空间（其余命名空间默认拒绝；DMN 另行识别）。"""

MAX_VALIDATION_ERRORS = 100
"""单次校验返回的错误明细上限（超出截断并置 errors_truncated）。"""

MAX_NAME_LENGTH = 128
"""节点 / 流程名称最大长度（与 wf_process.name / 节点名口径一致）。"""

SCRIPT_FORMAT_CONTROLLED = "bms_expression"
"""脚本任务受控安全表达式格式常量。"""

SUPPORTED_BPMN_ELEMENTS: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet(
    {
        "definitions",
        "process",
        "collaboration",
        "participant",
        "laneSet",
        "lane",
        "flowNodeRef",
        "documentation",
        "extensionElements",
        "message",
        "signal",
        "error",
        "escalation",
        "correlationProperty",
        "correlationPropertyRetrievalExpression",
        "correlationKey",
        "correlationPropertyRef",
        "messagePath",
        "formalExpression",
        "dataObject",
        "dataObjectReference",
        "startEvent",
        "endEvent",
        "intermediateCatchEvent",
        "intermediateThrowEvent",
        "boundaryEvent",
        "eventBasedGateway",
        "exclusiveGateway",
        "parallelGateway",
        "inclusiveGateway",
        "userTask",
        "task",
        "manualTask",
        "scriptTask",
        "serviceTask",
        "sendTask",
        "receiveTask",
        "subProcess",
        "transaction",
        "adHocSubProcess",
        "callActivity",
        "sequenceFlow",
        "conditionExpression",
        "incoming",
        "outgoing",
        "standardLoopCharacteristics",
        "multiInstanceLoopCharacteristics",
        "loopCardinality",
        "loopCondition",
        "completionCondition",
        "loopDataInputRef",
        "loopDataOutputRef",
        "inputDataItem",
        "outputDataItem",
        "script",
        "timerEventDefinition",
        "timeDate",
        "timeDuration",
        "timeCycle",
        "messageEventDefinition",
        "signalEventDefinition",
        "errorEventDefinition",
        "escalationEventDefinition",
        "terminateEventDefinition",
        "cancelEventDefinition",
        "conditionalEventDefinition",
        "condition",
    }
)
"""允许出现的 BPMN 元素（SpiffWorkflow 3.2.0 解析器能力 + 补充实测通过项）。"""

SUPPORTED_DI_ELEMENTS: ConcurrentStableFrozenDict[str, ConcurrentStableFrozenSet[str]] = ConcurrentStableFrozenDict(
    {
        BPMN_DI_NAMESPACE: ConcurrentStableFrozenSet(
            {"BPMNDiagram", "BPMNPlane", "BPMNShape", "BPMNEdge", "BPMNLabel", "BPMNLabelStyle"}
        ),
        DC_NAMESPACE: ConcurrentStableFrozenSet({"Bounds", "Point"}),
        DI_NAMESPACE: ConcurrentStableFrozenSet({"waypoint"}),
    }
)
"""允许出现的 BPMN DI 元素（按命名空间分组）。"""

EVENT_DEFINITION_BY_ELEMENT: ConcurrentStableFrozenDict[str, ConcurrentStableFrozenSet[str]] = (
    ConcurrentStableFrozenDict(
        {
            "startEvent": ConcurrentStableFrozenSet(
                {
                    "messageEventDefinition",
                    "signalEventDefinition",
                    "timerEventDefinition",
                    "conditionalEventDefinition",
                }
            ),
            "endEvent": ConcurrentStableFrozenSet(
                {
                    "messageEventDefinition",
                    "cancelEventDefinition",
                    "errorEventDefinition",
                    "escalationEventDefinition",
                    "terminateEventDefinition",
                }
            ),
            "intermediateCatchEvent": ConcurrentStableFrozenSet(
                {
                    "messageEventDefinition",
                    "signalEventDefinition",
                    "timerEventDefinition",
                    "conditionalEventDefinition",
                }
            ),
            "intermediateThrowEvent": ConcurrentStableFrozenSet(
                {
                    "messageEventDefinition",
                    "signalEventDefinition",
                    "timerEventDefinition",
                    "escalationEventDefinition",
                }
            ),
            "boundaryEvent": ConcurrentStableFrozenSet(
                {
                    "messageEventDefinition",
                    "signalEventDefinition",
                    "timerEventDefinition",
                    "conditionalEventDefinition",
                    "cancelEventDefinition",
                    "errorEventDefinition",
                    "escalationEventDefinition",
                }
            ),
        }
    )
)
"""各事件位置允许的受支持事件定义（SpiffWorkflow 3.2.0 事件解析器支持范围）。"""

SUPPORTED_EVENT_DEFINITIONS: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet(
    {
        "messageEventDefinition",
        "signalEventDefinition",
        "timerEventDefinition",
        "conditionalEventDefinition",
        "cancelEventDefinition",
        "errorEventDefinition",
        "escalationEventDefinition",
        "terminateEventDefinition",
    }
)
"""全部受支持的事件定义元素。"""

START_EVENT_DEFINITIONS: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet(
    {"messageEventDefinition", "signalEventDefinition", "timerEventDefinition", "conditionalEventDefinition"}
)
"""事件子流程开始事件允许的事件定义。"""

EVENT_DEFINITION_REF_ATTRS: ConcurrentStableFrozenDict[str, str] = ConcurrentStableFrozenDict(
    {
        "messageEventDefinition": "messageRef",
        "signalEventDefinition": "signalRef",
        "errorEventDefinition": "errorRef",
        "escalationEventDefinition": "escalationRef",
    }
)
"""引用型事件定义元素 → 引用属性名。"""

FLOW_NODE_ELEMENTS: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet(
    {
        "startEvent",
        "endEvent",
        "intermediateCatchEvent",
        "intermediateThrowEvent",
        "boundaryEvent",
        "eventBasedGateway",
        "exclusiveGateway",
        "parallelGateway",
        "inclusiveGateway",
        "userTask",
        "task",
        "manualTask",
        "scriptTask",
        "serviceTask",
        "sendTask",
        "receiveTask",
        "subProcess",
        "transaction",
        "adHocSubProcess",
        "callActivity",
    }
)
"""流程节点（顺序流 sourceRef / targetRef 可指向的元素）。"""

ACTIVITY_ELEMENTS: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet(
    {
        "userTask",
        "task",
        "manualTask",
        "scriptTask",
        "serviceTask",
        "sendTask",
        "receiveTask",
        "subProcess",
        "transaction",
        "adHocSubProcess",
        "callActivity",
    }
)
"""活动节点（边界事件 attachedToRef 可挂载的元素）。"""

GATEWAY_ELEMENTS: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet(
    {"exclusiveGateway", "parallelGateway", "inclusiveGateway", "eventBasedGateway"}
)
"""网关元素。"""

CONDITION_SOURCE_ELEMENTS: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet(
    {"exclusiveGateway", "inclusiveGateway"}
)
"""允许携带条件表达式 / 默认流配置的网关。"""

SUB_SCOPE_ELEMENTS: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet(
    {"process", "subProcess", "transaction", "adHocSubProcess"}
)
"""具备独立流程作用域的容器元素。"""

DATASTORE_ELEMENTS: ConcurrentStableFrozenSet[str] = ConcurrentStableFrozenSet({"dataStore", "dataStoreReference"})
"""SpiffWorkflow 3.2.0 默认无实现的数据存储元素（明确拒绝）。"""

BMS_ATTRIBUTES_BY_ELEMENT: ConcurrentStableFrozenDict[str, ConcurrentStableFrozenSet[str]] = ConcurrentStableFrozenDict(
    {
        "process": ConcurrentStableFrozenSet({"variables"}),
        "userTask": ConcurrentStableFrozenSet(
            {
                "assigneeSource",
                "assigneeValue",
                "multiRule",
                "timeoutValue",
                "timeoutUnit",
                "notify",
                "nameI18n",
                "formFields",
            }
        ),
        "serviceTask": ConcurrentStableFrozenSet({"handlerKey", "inputMapping", "outputMapping"}),
    }
)
"""各元素允许的 bms 命名空间扩展属性（其余 bms:* 属性拒绝）。"""


def is_dmn_namespace(namespace: str) -> bool:
    """判定命名空间是否为 DMN 命名空间（阶段九明确不支持）。

    Args:
        namespace: XML 命名空间 URI。

    Returns:
        bool: 属于 DMN 命名空间返回 True。
    """
    return "/dmn/" in namespace.lower()

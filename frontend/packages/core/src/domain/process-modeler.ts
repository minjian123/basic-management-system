/**
 * 流程建模领域纯函数：全量 BPMN 2.0 支持清单（不含 DMN）、零依赖 XML 扫描与结构提取、
 * 结构键与往返语义等价、属性元数据 schema 与节点 / 流程级属性读取校验、全量结构校验与
 * 稳定错误定位、版本推进、内容派生幂等键与错误码定位。
 *
 * 说明：**不依赖 bpmn-js / bpmn-moddle / XML 第三方库**（核心包依赖面为空）；
 * XML 扫描仅做语义提取与校验，保存 / 导入强解析与属性写回由 ui_ep 的 bpmn-js / bpmn-moddle 承担。
 */

import { fnv1aHex, stableStringify } from './serialize'

/** BPMN 2.0 支持元素类型（保留原六类基础元素值并扩展至 02_02 支持清单）。 */
export type ModelerElementType =
  | 'startEvent'
  | 'endEvent'
  | 'intermediateCatchEvent'
  | 'intermediateThrowEvent'
  | 'boundaryEvent'
  | 'eventBasedGateway'
  | 'exclusiveGateway'
  | 'parallelGateway'
  | 'inclusiveGateway'
  | 'userTask'
  | 'task'
  | 'manualTask'
  | 'sendTask'
  | 'receiveTask'
  | 'scriptTask'
  | 'serviceTask'
  | 'subProcess'
  | 'transaction'
  | 'adHocSubProcess'
  | 'callActivity'
  | 'dataObjectReference'
  | 'participant'
  | 'lane'
  | 'sequenceFlow'

/** 属性适用范围（元素类型或流程级）。 */
export type ModelerPropertyScope = ModelerElementType | 'process'

/** 顶层声明类型。 */
export type ModelerDeclarationKind = 'message' | 'signal' | 'error' | 'escalation' | 'correlationProperty' | 'dataObject'

/** 顶层声明。 */
export interface ModelerDeclaration {
  /** 声明类型。 */
  kind: ModelerDeclarationKind
  /** 声明标识。 */
  id: string
  /** 声明名称。 */
  name: string
}

/** 流程级属性。 */
export interface ModelerProcessProperties {
  /** 流程标识（外部定义元数据，可缺省）。 */
  definitionKey?: string
  /** 流程名称。 */
  name?: string
  /** 流程变量声明 JSON 文本（`bms:variables`）。 */
  variables?: string
  /** 顶层声明清单。 */
  declarations?: ModelerDeclaration[]
}

/** 建模阶段。 */
export type ModelerPhase = 'idle' | 'loading' | 'saving' | 'deploying' | 'validating' | 'done' | 'failed'

/** 校验结果来源。 */
export type ModelerValidateSource = 'structure' | 'engine'

/** 用户任务审批人来源。 */
export type ModelerAssigneeSource = 'subject-chain' | 'user' | 'dept' | 'initiator-manager' | 'form-field'

/** 多人规则（会签 / 或签）。 */
export type ModelerMultiRule = 'any' | 'all'

/** 事件定义类型（XML 子元素本地名）。 */
export type ModelerEventDefinition =
  | 'none'
  | 'messageEventDefinition'
  | 'signalEventDefinition'
  | 'timerEventDefinition'
  | 'conditionalEventDefinition'
  | 'errorEventDefinition'
  | 'escalationEventDefinition'
  | 'cancelEventDefinition'
  | 'terminateEventDefinition'

/** 循环 / 多实例类型。 */
export type ModelerLoopType = 'none' | 'standard' | 'parallel' | 'sequential'

/** 表达式校验类型。 */
export type ModelerExpressionKind = 'condition' | 'numeric' | 'script'

/** 扩展数据加载状态。 */
export type ModelerExtensionState = 'idle' | 'loading' | 'ready' | 'empty' | 'error'

/** 属性控件取值形态。 */
export type ModelerPropertyKind = 'text' | 'textarea' | 'select' | 'number' | 'switch' | 'expression' | 'script' | 'json'

/** 定义状态。 */
export type ModelerDefinitionStatus = 'draft' | 'published'

/** 建模元素运行态。 */
export interface ModelerElement {
  /** 元素标识。 */
  id: string
  /** 元素类型。 */
  type: ModelerElementType
  /** 元素名称。 */
  name?: string
}

/** 顺序流运行态。 */
export interface ModelerFlow {
  /** 流标识。 */
  id: string
  /** 起点元素标识。 */
  sourceRef: string
  /** 终点元素标识。 */
  targetRef: string
  /** 名称（展示于连线标签）。 */
  name?: string
  /** 条件表达式（网关出线）。 */
  condition?: string
  /** 是否默认流。 */
  default?: boolean
}

/** BPMN 结构（零依赖提取结果）。 */
export interface BpmnStructure {
  /** 元素集合（按 id 排序）。 */
  elements: ModelerElement[]
  /** 顺序流集合（按 id 排序）。 */
  flows: ModelerFlow[]
  /** 顶层声明（存在时）。 */
  declarations?: ModelerDeclaration[]
  /** 流程级属性摘要（存在时）。 */
  process?: ModelerProcessProperties
  /** 规范化语义树（用于结构键与往返等价；不参与业务读取）。 */
  semantics?: unknown
}

/** 校验错误。 */
export interface ModelerValidateError {
  /** 元素标识（可定位时给出）。 */
  elementId?: string
  /** 错误文案。 */
  message: string
  /** 稳定错误码（可选）。 */
  code?: string
  /** 元素类型（可选）。 */
  elementType?: string
  /** 出错属性名（可选）。 */
  property?: string
  /** 行号（表达式问题可选）。 */
  line?: number
  /** 列号（表达式问题可选）。 */
  column?: number
  /** 字符偏移（表达式问题可选）。 */
  offset?: number
  /** 问题片段长度（表达式问题可选）。 */
  length?: number
  /** 相关变量 / 函数名（表达式问题可选）。 */
  variable?: string
}

/** 校验结果。 */
export interface ModelerValidateResult {
  /** 是否合法。 */
  valid: boolean
  /** 错误清单。 */
  errors: ModelerValidateError[]
  /** 结论来源。 */
  source: ModelerValidateSource
  /** 错误是否因上限截断（可选）。 */
  errorsTruncated?: boolean
}

/** 节点属性值集合（全量支持清单）。 */
export interface ModelerElementProperties {
  /** 节点名称。 */
  name?: string
  /** 说明。 */
  documentation?: string
  /** 审批人来源。 */
  assigneeSource?: ModelerAssigneeSource
  /** 审批人取值（主体链标识 / 用户 / 部门 / 表单字段）。 */
  assigneeValue?: string
  /** 多人规则。 */
  multiRule?: ModelerMultiRule
  /** 超时数值。 */
  timeoutValue?: number
  /** 超时单位。 */
  timeoutUnit?: 'day' | 'hour'
  /** 是否发送通知。 */
  notify?: boolean
  /** 节点名称多语言（JSON 文本）。 */
  nameI18n?: string
  /** 表单字段范围（JSON 文本）。 */
  formFields?: string
  /** 循环 / 多实例类型。 */
  loopType?: ModelerLoopType
  /** 标准循环最大次数。 */
  loopMaximum?: number
  /** 标准循环先判断条件。 */
  testBefore?: boolean
  /** 标准循环条件。 */
  loopCondition?: string
  /** 多实例循环基数表达式。 */
  loopCardinality?: string
  /** 多实例集合输入引用。 */
  loopDataInputRef?: string
  /** 多实例完成条件。 */
  completionCondition?: string
  /** 服务任务处理器键。 */
  handlerKey?: string
  /** 服务任务入参映射（JSON 文本）。 */
  inputMapping?: string
  /** 服务任务出参映射（JSON 文本）。 */
  outputMapping?: string
  /** 脚本任务正文。 */
  script?: string
  /** 脚本格式。 */
  scriptFormat?: string
  /** 事件定义。 */
  eventDefinition?: ModelerEventDefinition
  /** 定时类型。 */
  timerType?: 'timeDate' | 'timeDuration' | 'timeCycle'
  /** 定时值。 */
  timerValue?: string
  /** 消息引用。 */
  messageRef?: string
  /** 信号引用。 */
  signalRef?: string
  /** 错误引用。 */
  errorRef?: string
  /** 升级引用。 */
  escalationRef?: string
  /** 边界是否中断。 */
  cancelActivity?: boolean
  /** 边界挂载活动节点。 */
  attachedToRef?: string
  /** 条件表达式（网关出线 / 条件事件）。 */
  condition?: string
  /** 是否默认流（顺序流）。 */
  defaultFlow?: boolean
  /** 默认流标识（网关默认出线）。 */
  defaultFlowId?: string
  /** 事件子流程标记。 */
  triggeredByEvent?: boolean
  /** 调用活动目标流程。 */
  calledElement?: string
  /** 特化子流程完成时取消剩余实例。 */
  cancelRemainingInstances?: boolean
  /** 数据对象引用声明。 */
  dataObjectRef?: string
  /** 参与者关联流程。 */
  processRef?: string
  /** 泳道包含节点（逗号分隔）。 */
  flowNodeRefs?: string
}

/** 属性项 schema。 */
export interface ModelerPropertyItem {
  /** 属性键。 */
  key: keyof ModelerElementProperties | keyof ModelerProcessProperties
  /** 展示名。 */
  label: string
  /** 控件形态。 */
  kind: ModelerPropertyKind
  /** 适用元素类型 / 流程级。 */
  appliesTo: ModelerPropertyScope[]
  /** 选项（`select` 用）。 */
  options?: { value: string; label: string }[]
  /** 是否必填。 */
  required?: boolean
  /** 占位提示。 */
  placeholder?: string
  /** 分组名。 */
  group?: string
  /** 条件显隐（按当前属性值）。 */
  visibleWhen?: (properties: ModelerElementProperties) => boolean
  /** 表达式期望类型（expression / script 控件用）。 */
  exprKind?: ModelerExpressionKind
}

/** 服务任务处理器字段契约。 */
export interface ModelerServiceTaskField {
  /** 字段名。 */
  name: string
  /** 值类型。 */
  type: string
  /** 是否必填。 */
  required: boolean
  /** 字段说明。 */
  description: string
}

/** 服务任务处理器描述符。 */
export interface ModelerServiceTaskHandler {
  /** 处理器键。 */
  handlerKey: string
  /** 处理器名称。 */
  name: string
  /** 处理器说明。 */
  description: string
  /** 实现方式。 */
  implementation: 'in_process' | 'capability'
  /** 关联能力名（可空）。 */
  capabilityName?: string
  /** 入参契约。 */
  inputFields: ModelerServiceTaskField[]
  /** 出参契约。 */
  outputFields: ModelerServiceTaskField[]
  /** 单次尝试超时秒数。 */
  timeoutSeconds: number
  /** 错误策略。 */
  errorPolicy: string
  /** 最大重试次数。 */
  maxRetries: number
  /** 重试退避基数秒。 */
  retryBackoffSeconds: number
  /** 每分钟限流。 */
  rateLimitPerMinute: number
  /** 所需权限元数据（可空）。 */
  requiredPermission?: string
  /** 敏感入参字段。 */
  sensitiveInputFields: string[]
}

/** 表达式变量提示项。 */
export interface ModelerExpressionVariable {
  /** 变量 / 字段路径。 */
  name: string
  /** 类型名。 */
  type: string
  /** 来源。 */
  source: 'context' | 'declared' | 'form'
  /** 是否只读。 */
  readonly: boolean
}

/** 表达式白名单函数项。 */
export interface ModelerExpressionFunction {
  /** 函数名。 */
  name: string
  /** 可读签名。 */
  signature: string
  /** 返回类型。 */
  returnType: string
  /** 中文说明。 */
  description: string
}

/** 表达式上限摘要（前端驼峰映射）。 */
export interface ModelerExpressionLimits {
  /** 条件 / 数值表达式长度上限。 */
  maxExpressionLength: number
  /** 脚本正文长度上限。 */
  maxScriptLength: number
  /** 脚本语句数上限。 */
  maxScriptStatements: number
  /** 语法树节点上限。 */
  maxAstNodes: number
  /** 嵌套深度上限。 */
  maxNestingDepth: number
  /** 求值步数上限。 */
  maxEvaluationSteps: number
  /** 单次求值耗时上限（秒）。 */
  maxEvaluationTimeoutSeconds: number
  /** 变量声明 JSON 长度上限。 */
  maxVariablesJsonLength: number
}

/** 表达式上下文目录。 */
export interface ModelerExpressionContext {
  /** 可用变量。 */
  variables: ModelerExpressionVariable[]
  /** 白名单函数。 */
  functions: ModelerExpressionFunction[]
  /** 上限摘要。 */
  limits: ModelerExpressionLimits
}

/** 表达式问题项。 */
export interface ModelerExpressionIssue {
  /** 问题码。 */
  code: string
  /** 中文文案。 */
  message: string
  /** 行号。 */
  line?: number
  /** 列号。 */
  column?: number
  /** 字符偏移。 */
  offset?: number
  /** 长度。 */
  length?: number
  /** 相关变量 / 函数名。 */
  variable?: string
}

/** 表达式校验结果。 */
export interface ModelerExpressionValidation {
  /** 是否合法。 */
  valid: boolean
  /** 表达式类型。 */
  kind: ModelerExpressionKind | string
  /** 问题列表。 */
  errors: ModelerExpressionIssue[]
}

/** 校验选项。 */
export interface ModelerValidateOptions {
  /** 已加载的服务任务处理器清单（提供时校验存在性与契约；未提供时跳过存在性判定）。 */
  handlers?: readonly ModelerServiceTaskHandler[]
}

/** 定义装载输入。 */
export interface ModelerDefinitionInput {
  /** 定义标识。 */
  definitionKey?: string
  /** 定义名称。 */
  name?: string
  /** 版本号。 */
  version?: number
  /** BPMN XML。 */
  xml?: string
  /** 定义状态。 */
  status?: ModelerDefinitionStatus
}

/** 定义运行态。 */
export interface ModelerDefinition {
  /** 定义标识。 */
  definitionKey: string
  /** 定义名称。 */
  name: string
  /** 版本号。 */
  version: number
  /** BPMN XML。 */
  xml: string
  /** 定义状态。 */
  status: ModelerDefinitionStatus
}

/** 提交结果。 */
export interface ModelerSubmitResult {
  /** 版本号。 */
  version?: number
  /** 定义标识。 */
  definitionKey?: string
  /** 提示文案。 */
  message?: string
}

/** 错误码定位处置。 */
export interface ModelerErrorTarget {
  /** 错误码。 */
  code: number
  /** 定位元素标识。 */
  elementId?: string
  /** i18n 文案键。 */
  i18nKey: string
  /** 是否重取定义。 */
  refresh: boolean
}

/** 定义与版本管理权限码。 */
export const MODELER_DEFINE_PERM = 'wf:define'

/** 占位文案（数据通路未就绪）。 */
export const MODELER_PLACEHOLDER_TEXT = '流程建模器未就绪（占位）'

/** 导入覆盖确认文案。 */
export const MODELER_IMPORT_CONFIRM_TEXT = '导入将覆盖当前画布内容，是否继续？'

/** 原六类基础元素子集（兼容导出）。 */
export const MODELER_SUBSET: readonly ModelerElementType[] = [
  'startEvent',
  'endEvent',
  'userTask',
  'exclusiveGateway',
  'parallelGateway',
  'sequenceFlow',
]

/** 全量支持元素清单（调板顺序）。 */
export const MODELER_ELEMENTS: readonly ModelerElementType[] = [
  'startEvent',
  'endEvent',
  'intermediateCatchEvent',
  'intermediateThrowEvent',
  'boundaryEvent',
  'userTask',
  'task',
  'manualTask',
  'sendTask',
  'receiveTask',
  'scriptTask',
  'serviceTask',
  'exclusiveGateway',
  'parallelGateway',
  'inclusiveGateway',
  'eventBasedGateway',
  'subProcess',
  'transaction',
  'adHocSubProcess',
  'callActivity',
  'dataObjectReference',
  'participant',
  'lane',
  'sequenceFlow',
]

/** 调板分组项。 */
export interface ModelerPaletteItem {
  /** 元素类型。 */
  type: ModelerElementType
  /** 中文标签。 */
  label: string
}

/** 调板分组。 */
export interface ModelerPaletteGroup {
  /** 分组键。 */
  key: string
  /** 分组标题。 */
  label: string
  /** 分组元素。 */
  items: ModelerPaletteItem[]
}

/** 元素中文标签。 */
export const MODELER_ELEMENT_LABELS: Readonly<Record<ModelerElementType, string>> = {
  startEvent: '开始事件',
  endEvent: '结束事件',
  intermediateCatchEvent: '中间捕获事件',
  intermediateThrowEvent: '中间抛出事件',
  boundaryEvent: '边界事件',
  eventBasedGateway: '事件网关',
  exclusiveGateway: '排他网关',
  parallelGateway: '并行网关',
  inclusiveGateway: '包容网关',
  userTask: '用户任务',
  task: '无类型任务',
  manualTask: '手动任务',
  sendTask: '发送任务',
  receiveTask: '接收任务',
  scriptTask: '脚本任务',
  serviceTask: '服务任务',
  subProcess: '嵌入子流程',
  transaction: '事务子流程',
  adHocSubProcess: '特化子流程',
  callActivity: '调用活动',
  dataObjectReference: '数据对象引用',
  participant: '池 / 参与者',
  lane: '泳道',
  sequenceFlow: '顺序流',
}

/** 调板分类（事件 / 任务 / 网关 / 子流程与调用 / 数据与协作 / 连线）。 */
export const MODELER_PALETTE_GROUPS: readonly ModelerPaletteGroup[] = [
  {
    key: 'event',
    label: '事件',
    items: ['startEvent', 'endEvent', 'intermediateCatchEvent', 'intermediateThrowEvent', 'boundaryEvent'].map((type) => ({
      type: type as ModelerElementType,
      label: MODELER_ELEMENT_LABELS[type as ModelerElementType],
    })),
  },
  {
    key: 'task',
    label: '任务',
    items: ['userTask', 'task', 'manualTask', 'sendTask', 'receiveTask', 'scriptTask', 'serviceTask'].map((type) => ({
      type: type as ModelerElementType,
      label: MODELER_ELEMENT_LABELS[type as ModelerElementType],
    })),
  },
  {
    key: 'gateway',
    label: '网关',
    items: ['exclusiveGateway', 'parallelGateway', 'inclusiveGateway', 'eventBasedGateway'].map((type) => ({
      type: type as ModelerElementType,
      label: MODELER_ELEMENT_LABELS[type as ModelerElementType],
    })),
  },
  {
    key: 'subprocess',
    label: '子流程与调用',
    items: ['subProcess', 'transaction', 'adHocSubProcess', 'callActivity'].map((type) => ({
      type: type as ModelerElementType,
      label: MODELER_ELEMENT_LABELS[type as ModelerElementType],
    })),
  },
  {
    key: 'data',
    label: '数据与协作',
    items: ['dataObjectReference', 'participant', 'lane'].map((type) => ({
      type: type as ModelerElementType,
      label: MODELER_ELEMENT_LABELS[type as ModelerElementType],
    })),
  },
  {
    key: 'flow',
    label: '连线',
    items: [{ type: 'sequenceFlow', label: MODELER_ELEMENT_LABELS.sequenceFlow }],
  },
]

/** 平台扩展命名空间 URI。 */
export const MODELER_BMS_NAMESPACE = 'http://bms.local/schema/bpmn'

/** BPMN 2.0 命名空间 URI。 */
export const MODELER_BPMN_NAMESPACE = 'http://www.omg.org/spec/BPMN/20100524/MODEL'

/** 空流程模板（最小合法结构：开始 → 用户任务 → 结束，含规范扩展属性与 DI）。 */
export const MODELER_BLANK_XML = [
  '<?xml version="1.0" encoding="UTF-8"?>',
  '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"',
  '  xmlns:bms="http://bms.local/schema/bpmn"',
  '  xmlns:bpmndi="http://www.omg.org/spec/BPMN/20100524/DI"',
  '  xmlns:dc="http://www.omg.org/spec/DD/20100524/DC"',
  '  xmlns:di="http://www.omg.org/spec/DD/20100524/DI"',
  '  id="Definitions_blank" targetNamespace="http://bms.local/bpmn">',
  '  <bpmn:process id="Process_blank" isExecutable="true">',
  '    <bpmn:startEvent id="start_1" name="发起" />',
  '    <bpmn:userTask id="task_1" name="审批" bms:assigneeSource="subject-chain" bms:assigneeValue="dept-manager" bms:multiRule="all" />',
  '    <bpmn:endEvent id="end_1" name="结束" />',
  '    <bpmn:sequenceFlow id="flow_1" sourceRef="start_1" targetRef="task_1" />',
  '    <bpmn:sequenceFlow id="flow_2" sourceRef="task_1" targetRef="end_1" />',
  '  </bpmn:process>',
  '  <bpmndi:BPMNDiagram id="Diagram_blank">',
  '    <bpmndi:BPMNPlane id="Plane_blank" bpmnElement="Process_blank">',
  '      <bpmndi:BPMNShape id="start_1_di" bpmnElement="start_1"><dc:Bounds x="160" y="80" width="36" height="36" /></bpmndi:BPMNShape>',
  '      <bpmndi:BPMNShape id="task_1_di" bpmnElement="task_1"><dc:Bounds x="250" y="58" width="100" height="80" /></bpmndi:BPMNShape>',
  '      <bpmndi:BPMNShape id="end_1_di" bpmnElement="end_1"><dc:Bounds x="410" y="80" width="36" height="36" /></bpmndi:BPMNShape>',
  '      <bpmndi:BPMNEdge id="flow_1_di" bpmnElement="flow_1"><di:waypoint x="196" y="98" /><di:waypoint x="250" y="98" /></bpmndi:BPMNEdge>',
  '      <bpmndi:BPMNEdge id="flow_2_di" bpmnElement="flow_2"><di:waypoint x="350" y="98" /><di:waypoint x="410" y="98" /></bpmndi:BPMNEdge>',
  '    </bpmndi:BPMNPlane>',
  '  </bpmndi:BPMNDiagram>',
  '</bpmn:definitions>',
].join('\n')

/** 元素类型集合。 */
const ELEMENT_TYPES = new Set<string>(MODELER_ELEMENTS)

/** 流程节点类型（顺序流可连接）。 */
const FLOW_NODES = new Set<string>([
  'startEvent',
  'endEvent',
  'intermediateCatchEvent',
  'intermediateThrowEvent',
  'boundaryEvent',
  'eventBasedGateway',
  'exclusiveGateway',
  'parallelGateway',
  'inclusiveGateway',
  'userTask',
  'task',
  'manualTask',
  'sendTask',
  'receiveTask',
  'scriptTask',
  'serviceTask',
  'subProcess',
  'transaction',
  'adHocSubProcess',
  'callActivity',
])

/** 活动节点类型。 */
const ACTIVITY_TYPES = new Set<string>([
  'userTask',
  'task',
  'manualTask',
  'sendTask',
  'receiveTask',
  'scriptTask',
  'serviceTask',
  'subProcess',
  'transaction',
  'adHocSubProcess',
  'callActivity',
])

/** 网关类型。 */
const GATEWAY_TYPES = new Set<string>(['exclusiveGateway', 'parallelGateway', 'inclusiveGateway', 'eventBasedGateway'])

/** 条件 / 默认流允许网关。 */
const CONDITIONAL_GATEWAYS = new Set<string>(['exclusiveGateway', 'inclusiveGateway'])

/** 支持的事件定义集合。 */
const SUPPORTED_EVENT_DEFINITIONS = new Set<string>([
  'messageEventDefinition',
  'signalEventDefinition',
  'timerEventDefinition',
  'conditionalEventDefinition',
  'cancelEventDefinition',
  'errorEventDefinition',
  'escalationEventDefinition',
  'terminateEventDefinition',
])

/** 各事件位置允许的事件定义。 */
const EVENT_DEFINITION_BY_ELEMENT: Readonly<Record<string, ReadonlySet<string>>> = {
  startEvent: new Set([
    'messageEventDefinition',
    'signalEventDefinition',
    'timerEventDefinition',
    'conditionalEventDefinition',
  ]),
  endEvent: new Set([
    'messageEventDefinition',
    'cancelEventDefinition',
    'errorEventDefinition',
    'escalationEventDefinition',
    'terminateEventDefinition',
  ]),
  intermediateCatchEvent: new Set([
    'messageEventDefinition',
    'signalEventDefinition',
    'timerEventDefinition',
    'conditionalEventDefinition',
  ]),
  intermediateThrowEvent: new Set([
    'messageEventDefinition',
    'signalEventDefinition',
    'timerEventDefinition',
    'escalationEventDefinition',
  ]),
  boundaryEvent: new Set([
    'messageEventDefinition',
    'signalEventDefinition',
    'timerEventDefinition',
    'conditionalEventDefinition',
    'cancelEventDefinition',
    'errorEventDefinition',
    'escalationEventDefinition',
  ]),
}

/** 事件子流程开始事件允许的事件定义。 */
const START_EVENT_DEFINITIONS = new Set([
  'messageEventDefinition',
  'signalEventDefinition',
  'timerEventDefinition',
  'conditionalEventDefinition',
])

/** 事件定义引用属性映射。 */
const EVENT_DEF_REF_ATTRS: Readonly<Record<string, string>> = {
  messageEventDefinition: 'messageRef',
  signalEventDefinition: 'signalRef',
  errorEventDefinition: 'errorRef',
  escalationEventDefinition: 'escalationRef',
}

/** 事件定义引用对应的声明类型。 */
const EVENT_DEF_REF_KINDS: Readonly<Record<string, ModelerDeclarationKind>> = {
  messageEventDefinition: 'message',
  signalEventDefinition: 'signal',
  errorEventDefinition: 'error',
  escalationEventDefinition: 'escalation',
}

/** 支持的 BPMN 元素（含结构 / 子元素 / 声明）。 */
const SUPPORTED_BPMN_ELEMENTS = new Set<string>([
  'definitions',
  'process',
  'collaboration',
  'participant',
  'laneSet',
  'lane',
  'flowNodeRef',
  'documentation',
  'extensionElements',
  'message',
  'signal',
  'error',
  'escalation',
  'correlationProperty',
  'correlationPropertyRetrievalExpression',
  'correlationKey',
  'correlationPropertyRef',
  'messagePath',
  'formalExpression',
  'dataObject',
  'dataObjectReference',
  'startEvent',
  'endEvent',
  'intermediateCatchEvent',
  'intermediateThrowEvent',
  'boundaryEvent',
  'eventBasedGateway',
  'exclusiveGateway',
  'parallelGateway',
  'inclusiveGateway',
  'userTask',
  'task',
  'manualTask',
  'scriptTask',
  'serviceTask',
  'sendTask',
  'receiveTask',
  'subProcess',
  'transaction',
  'adHocSubProcess',
  'callActivity',
  'sequenceFlow',
  'conditionExpression',
  'incoming',
  'outgoing',
  'standardLoopCharacteristics',
  'multiInstanceLoopCharacteristics',
  'loopCardinality',
  'loopCondition',
  'completionCondition',
  'loopDataInputRef',
  'loopDataOutputRef',
  'inputDataItem',
  'outputDataItem',
  'script',
  'timerEventDefinition',
  'timeDate',
  'timeDuration',
  'timeCycle',
  'messageEventDefinition',
  'signalEventDefinition',
  'errorEventDefinition',
  'escalationEventDefinition',
  'terminateEventDefinition',
  'cancelEventDefinition',
  'conditionalEventDefinition',
  'condition',
])

/** 支持的 DI 元素（按本地名）。 */
const SUPPORTED_DI_ELEMENTS = new Set([
  'BPMNDiagram',
  'BPMNPlane',
  'BPMNShape',
  'BPMNEdge',
  'BPMNLabel',
  'BPMNLabelStyle',
  'Bounds',
  'Point',
  'waypoint',
])

/** 允许的 XML 命名空间。 */
const ALLOWED_NAMESPACES = new Set<string>([
  MODELER_BPMN_NAMESPACE,
  'http://www.omg.org/spec/BPMN/20100524/DI',
  'http://www.omg.org/spec/DD/20100524/DC',
  'http://www.omg.org/spec/DD/20100524/DI',
  'http://www.w3.org/2001/XMLSchema-instance',
  'http://www.w3.org/XML/1998/namespace',
  MODELER_BMS_NAMESPACE,
])

/** 平台扩展属性白名单。 */
const BMS_ATTRIBUTES_BY_ELEMENT: Readonly<Record<string, ReadonlySet<string>>> = {
  process: new Set(['variables']),
  userTask: new Set([
    'assigneeSource',
    'assigneeValue',
    'multiRule',
    'timeoutValue',
    'timeoutUnit',
    'notify',
    'nameI18n',
    'formFields',
  ]),
  serviceTask: new Set(['handlerKey', 'inputMapping', 'outputMapping']),
}

/** 不支持的数据存储 / IO 元素。 */
const DATASOURCE_ELEMENTS = new Set(['dataStore', 'dataStoreReference'])
/** 不支持的数据输入输出元素。 */
const UNSUPPORTED_IO_ELEMENTS = new Set([
  'ioSpecification',
  'dataInput',
  'dataOutput',
  'inputSet',
  'outputSet',
  'dataInputAssociation',
  'dataOutputAssociation',
])

/** DMN 专属元素。 */
const DMN_ELEMENTS = new Set(['businessRuleTask', 'decision', 'decisionTable', 'literalExpression'])

/** 顶层声明元素对应的声明类型。 */
const DECLARATION_ELEMENTS: Readonly<Record<string, ModelerDeclarationKind>> = {
  message: 'message',
  signal: 'signal',
  error: 'error',
  escalation: 'escalation',
  correlationProperty: 'correlationProperty',
  dataObject: 'dataObject',
}

/** 用户任务审批人来源枚举。 */
const ASSIGNEE_SOURCES: readonly { value: ModelerAssigneeSource; label: string }[] = [
  { value: 'subject-chain', label: '主体链（部门负责人 / 岗位 / 角色）' },
  { value: 'user', label: '指定用户' },
  { value: 'dept', label: '指定部门' },
  { value: 'initiator-manager', label: '发起人主管' },
  { value: 'form-field', label: '表单字段人员' },
]

/** 多人规则选项。 */
const MULTI_RULES: readonly { value: ModelerMultiRule; label: string }[] = [
  { value: 'all', label: '会签（全部同意方通过）' },
  { value: 'any', label: '或签（任一同意即通过）' },
]

/** 超时单位选项。 */
const TIMEOUT_UNITS: readonly { value: string; label: string }[] = [
  { value: 'day', label: '天' },
  { value: 'hour', label: '小时' },
]

/** 循环 / 多实例类型选项。 */
const LOOP_TYPES: readonly { value: string; label: string }[] = [
  { value: 'none', label: '无' },
  { value: 'standard', label: '标准循环' },
  { value: 'parallel', label: '多实例（并行）' },
  { value: 'sequential', label: '多实例（顺序）' },
]

/** 事件定义选项标签。 */
const EVENT_DEF_LABELS: Readonly<Record<string, string>> = {
  none: '无事件定义',
  messageEventDefinition: '消息事件',
  signalEventDefinition: '信号事件',
  timerEventDefinition: '定时事件',
  conditionalEventDefinition: '条件事件',
  errorEventDefinition: '错误事件',
  escalationEventDefinition: '升级事件',
  cancelEventDefinition: '取消事件',
  terminateEventDefinition: '终止事件',
}

/** 定时类型选项。 */
const TIMER_TYPES: readonly { value: string; label: string }[] = [
  { value: 'timeDate', label: 'timeDate（绝对时间）' },
  { value: 'timeDuration', label: 'timeDuration（持续时长）' },
  { value: 'timeCycle', label: 'timeCycle（周期）' },
]

/** 声明类型选项。 */
const DECLARATION_KINDS: readonly { value: ModelerDeclarationKind; label: string }[] = [
  { value: 'message', label: '消息' },
  { value: 'signal', label: '信号' },
  { value: 'error', label: '错误' },
  { value: 'escalation', label: '升级' },
  { value: 'correlationProperty', label: '相关性' },
  { value: 'dataObject', label: '数据对象' },
]

/** 表达式上限常量（与后端 02_03 同源镜像）。 */
const EXPRESSION_LIMITS = {
  maxExpressionLength: 2000,
  maxScriptLength: 8000,
  maxScriptStatements: 50,
  maxAstNodes: 200,
  maxNestingDepth: 16,
  maxEvaluationSteps: 1000,
  maxEvaluationTimeoutSeconds: 0.5,
  maxVariablesJsonLength: 4000,
} as const

/** 保留名（内置上下文 / form / 白名单函数）。 */
const RESERVED_VARIABLES = new Set([
  'business_type',
  'business_id',
  'initiator_id',
  'initiator_name',
  'current_node_id',
  'current_node_name',
  'instance_id',
  'definition_key',
  'definition_version',
  'form',
  'len',
  'abs',
  'min',
  'max',
  'round',
  'int',
  'float',
  'str',
  'bool',
  'lower',
  'upper',
  'contains',
  'startswith',
  'endswith',
])

/** 顶层声明名称 / 变量名模式。 */
const VARIABLE_NAME_PATTERN = /^[A-Za-z_][A-Za-z0-9_]{0,63}$/
/** 表单字段键模式。 */
const FIELD_KEY_PATTERN = /^[A-Za-z_][A-Za-z0-9_.-]{0,127}$/
/** 映射键名模式。 */
const MAPPING_KEY_PATTERN = /^[A-Za-z_][A-Za-z0-9_.-]{0,63}$/
/** 输出映射目标变量模式。 */
const OUTPUT_TARGET_PATTERN = /^[A-Za-z][A-Za-z0-9_]{0,63}$/
/** 变量引用路径模式。 */
const VAR_PATH_PATTERN = /^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$/
/** 语言环境键模式。 */
const LOCALE_KEY_PATTERN = /^[a-z]{2,3}(?:-[A-Z]{2})?$/
/** XML 最大字节数。 */
const MAX_XML_BYTES = 60000
/** 校验错误最大条数。 */
const MAX_ERRORS = 100
/** 节点名称最大长度。 */
const MAX_NAME_LENGTH = 128

/** XML 节点。 */
interface XmlNode {
  /** 完整标签名（含前缀）。 */
  tag: string
  /** 前缀。 */
  prefix: string
  /** 本地标签名。 */
  local: string
  /** 命名空间 URI。 */
  namespace: string
  /** 命名空间映射。 */
  namespaces: Record<string, string>
  /** 属性（名称 / 值）。 */
  attrs: { name: string; value: string }[]
  /** 子节点。 */
  children: XmlNode[]
  /** 文本聚合。 */
  text: string
  /** 父节点。 */
  parent: XmlNode | undefined
}

/** 解析 XML 标签树（零依赖轻量扫描器）。 */
function parseXml(source: string): XmlNode[] {
  const roots: XmlNode[] = []
  const stack: XmlNode[] = []
  let index = 0
  const length = source.length
  const appendText = (text: string): void => {
    const current = stack[stack.length - 1]
    if (text === '' || current === undefined) {
      return
    }
    current.text += decodeXmlText(text)
  }
  while (index < length) {
    const lt = source.indexOf('<', index)
    if (lt < 0) {
      appendText(source.slice(index))
      break
    }
    if (lt > index) {
      appendText(source.slice(index, lt))
    }
    if (source.startsWith('<!--', lt)) {
      const end = source.indexOf('-->', lt + 4)
      if (end < 0) {
        throw new Error('未闭合的注释')
      }
      index = end + 3
      continue
    }
    if (source.startsWith('<![CDATA[', lt)) {
      const end = source.indexOf(']]>', lt + 9)
      if (end < 0) {
        throw new Error('未闭合的 CDATA')
      }
      const cdata = source.slice(lt + 9, end)
      const current = stack[stack.length - 1]
      if (current !== undefined) {
        current.text += cdata
      }
      index = end + 3
      continue
    }
    if (source.startsWith('<?', lt)) {
      const end = source.indexOf('?>', lt + 2)
      if (end < 0) {
        throw new Error('未闭合的处理指令')
      }
      index = end + 2
      continue
    }
    if (source.startsWith('<!', lt)) {
      const end = source.indexOf('>', lt + 2)
      if (end < 0) {
        throw new Error('未闭合的声明')
      }
      index = end + 1
      continue
    }
    if (source.startsWith('</', lt)) {
      const end = source.indexOf('>', lt + 2)
      if (end < 0) {
        throw new Error('未闭合的结束标签')
      }
      const closing = source.slice(lt + 2, end).trim()
      const current = stack.pop()
      if (current === undefined || current.tag !== closing) {
        throw new Error(`标签不匹配：${closing}`)
      }
      index = end + 1
      continue
    }
    let cursor = lt + 1
    let quote = ''
    while (cursor < length) {
      const char = source[cursor]
      if (quote !== '') {
        if (char === quote) {
          quote = ''
        }
      } else if (char === '"' || char === "'") {
        quote = char
      } else if (char === '>') {
        break
      }
      cursor += 1
    }
    if (cursor >= length) {
      throw new Error('未闭合的开始标签')
    }
    const raw = source.slice(lt + 1, cursor)
    index = cursor + 1
    const selfClosing = raw.endsWith('/')
    const body = selfClosing ? raw.slice(0, -1) : raw
    const nameMatch = /^\s*([A-Za-z_][A-Za-z0-9_.:-]*)/.exec(body)
    if (nameMatch === null) {
      throw new Error('非法标签名')
    }
    const tag = nameMatch[1] as string
    const attrs = parseAttrs(body.slice(nameMatch[0].length))
    const colon = tag.indexOf(':')
    const prefix = colon >= 0 ? tag.slice(0, colon) : ''
    const local = colon >= 0 ? tag.slice(colon + 1) : tag
    const parent = stack.length > 0 ? stack[stack.length - 1] : undefined
    const namespaces: Record<string, string> = parent === undefined ? { '': MODELER_BPMN_NAMESPACE } : { ...parent.namespaces }
    for (const attr of attrs) {
      if (attr.name === 'xmlns') {
        namespaces[''] = attr.value
      } else if (attr.name.startsWith('xmlns:')) {
        namespaces[attr.name.slice(6)] = attr.value
      }
    }
    const namespace = namespaces[prefix] ?? ''
    const node: XmlNode = {
      tag,
      prefix,
      local,
      namespace,
      namespaces,
      attrs,
      children: [],
      text: '',
      parent,
    }
    if (parent === undefined) {
      roots.push(node)
    } else {
      parent.children.push(node)
    }
    if (!selfClosing) {
      stack.push(node)
    }
  }
  if (stack.length > 0) {
    throw new Error('存在未闭合标签')
  }
  return roots
}

/** 解析属性列表。 */
function parseAttrs(source: string): { name: string; value: string }[] {
  const attrs: { name: string; value: string }[] = []
  const pattern = /([A-Za-z_][A-Za-z0-9_.:-]*)\s*=\s*(?:"([^"]*)"|'([^']*)')/g
  let hit: RegExpExecArray | null = pattern.exec(source)
  while (hit !== null) {
    const name = hit[1] as string
    const doubleQuoted = hit[2]
    const value = doubleQuoted !== undefined ? doubleQuoted : (hit[3] as string)
    attrs.push({ name, value: decodeXmlText(value) })
    hit = pattern.exec(source)
  }
  return attrs
}

/** 还原 XML 文本实体。 */
function decodeXmlText(value: string): string {
  return value
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"')
    .replace(/&apos;/g, "'")
    .replace(/&#(\d+);/g, (_match, code: string) => String.fromCodePoint(Number(code)))
    .replace(/&amp;/g, '&')
}

/** 遍历节点树（文档顺序）。 */
function walkNodes(nodes: readonly XmlNode[], visit: (node: XmlNode) => void): void {
  for (const node of nodes) {
    visit(node)
    walkNodes(node.children, visit)
  }
}

/** 读取标准属性。 */
function attrOf(node: XmlNode, name: string): string | undefined {
  const exact = node.attrs.find((item) => item.name === name)
  if (exact !== undefined) {
    return exact.value
  }
  return undefined
}

/** 读取平台扩展属性（按 BMS 命名空间或约定前缀）。 */
function bmsAttrOf(node: XmlNode, name: string): string | undefined {
  const hit = node.attrs.find((item) => {
    const colon = item.name.indexOf(':')
    if (colon < 0) {
      return false
    }
    const prefix = item.name.slice(0, colon)
    const local = item.name.slice(colon + 1)
    if (local !== name) {
      return false
    }
    return node.namespaces[prefix] === MODELER_BMS_NAMESPACE || prefix === 'bms'
  })
  return hit?.value
}

/** 子元素列表（按本地名）。 */
function childrenByLocal(node: XmlNode, local: string): XmlNode[] {
  return node.children.filter((child) => child.local === local)
}

/** 首个指定子元素。 */
function firstChild(node: XmlNode, local: string): XmlNode | undefined {
  return childrenByLocal(node, local)[0]
}

/** 读取子元素文本（去首尾空白）。 */
function childText(node: XmlNode, local: string): string {
  return (firstChild(node, local)?.text ?? '').trim()
}

/** 标签转元素类型。 */
function nodeElementType(local: string): ModelerElementType | undefined {
  return ELEMENT_TYPES.has(local) && local !== 'sequenceFlow' ? (local as ModelerElementType) : undefined
}

/** 读取循环 / 多实例配置。 */
function readLoopProperties(node: XmlNode): Partial<ModelerElementProperties> {
  const standard = firstChild(node, 'standardLoopCharacteristics')
  const multi = firstChild(node, 'multiInstanceLoopCharacteristics')
  const result: Partial<ModelerElementProperties> = { loopType: 'none' }
  if (standard !== undefined) {
    result.loopType = 'standard'
    const maxRaw = attrOf(standard, 'loopMaximum')
    if (maxRaw !== undefined && maxRaw.trim() !== '' && Number.isFinite(Number(maxRaw))) {
      result.loopMaximum = Number(maxRaw)
    }
    const testBefore = attrOf(standard, 'testBefore')
    if (testBefore === 'true') {
      result.testBefore = true
    } else if (testBefore === 'false') {
      result.testBefore = false
    }
    const condition = childText(standard, 'loopCondition')
    if (condition !== '') {
      result.loopCondition = condition
    }
  } else if (multi !== undefined) {
    result.loopType = attrOf(multi, 'isSequential') === 'true' ? 'sequential' : 'parallel'
    const cardinality = childText(multi, 'loopCardinality')
    if (cardinality !== '') {
      result.loopCardinality = cardinality
    }
    const inputRef = childText(multi, 'loopDataInputRef')
    if (inputRef !== '') {
      result.loopDataInputRef = inputRef
    }
    const completion = childText(multi, 'completionCondition')
    if (completion !== '') {
      result.completionCondition = completion
    }
  }
  return result
}

/** 读取事件定义相关属性。 */
function readEventProperties(node: XmlNode): Partial<ModelerElementProperties> {
  const result: Partial<ModelerElementProperties> = {}
  const local = node.local
  if (local === 'boundaryEvent') {
    result.cancelActivity = attrOf(node, 'cancelActivity') !== 'false'
    const attached = attrOf(node, 'attachedToRef')
    if (attached !== undefined && attached !== '') {
      result.attachedToRef = attached
    }
  }
  const eventDefs = node.children.filter((child) => child.local.endsWith('EventDefinition'))
  const first = eventDefs[0]
  if (first === undefined) {
    result.eventDefinition = 'none'
    return result
  }
  result.eventDefinition = first.local as ModelerEventDefinition
  if (first.local === 'timerEventDefinition') {
    for (const timerType of ['timeDate', 'timeDuration', 'timeCycle'] as const) {
      const child = firstChild(first, timerType)
      if (child !== undefined) {
        result.timerType = timerType
        result.timerValue = child.text.trim()
        break
      }
    }
  }
  if (first.local === 'conditionalEventDefinition') {
    const condition = childText(first, 'condition')
    if (condition !== '') {
      result.condition = condition
    }
  }
  const refAttr = EVENT_DEF_REF_ATTRS[first.local]
  if (refAttr !== undefined) {
    const refValue = attrOf(first, refAttr)
    if (refValue !== undefined && refValue !== '') {
      if (first.local === 'messageEventDefinition') result.messageRef = refValue
      if (first.local === 'signalEventDefinition') result.signalRef = refValue
      if (first.local === 'errorEventDefinition') result.errorRef = refValue
      if (first.local === 'escalationEventDefinition') result.escalationRef = refValue
    }
  }
  return result
}

/** 元素属性读取（通过节点）。 */
function readNodeProperties(node: XmlNode, defaultFlowIds: ReadonlySet<string>): ModelerElementProperties {
  const properties: ModelerElementProperties = {}
  const name = attrOf(node, 'name')
  if (name !== undefined && name !== '') {
    properties.name = name
  }
  const documentation = firstChild(node, 'documentation')?.text.trim()
  if (documentation !== undefined && documentation !== '') {
    properties.documentation = documentation
  }
  const local = node.local
  if (local === 'userTask') {
    const source = bmsAttrOf(node, 'assigneeSource')
    if (source !== undefined && source !== '') {
      properties.assigneeSource = source as ModelerAssigneeSource
    }
    const value = bmsAttrOf(node, 'assigneeValue')
    if (value !== undefined && value !== '') {
      properties.assigneeValue = value
    }
    const rule = bmsAttrOf(node, 'multiRule')
    if (rule !== undefined && rule !== '') {
      properties.multiRule = rule as ModelerMultiRule
    }
    const timeout = bmsAttrOf(node, 'timeoutValue')
    if (timeout !== undefined && timeout !== '' && Number.isFinite(Number(timeout))) {
      properties.timeoutValue = Number(timeout)
    }
    const unit = bmsAttrOf(node, 'timeoutUnit')
    if (unit === 'day' || unit === 'hour') {
      properties.timeoutUnit = unit
    }
    const notify = bmsAttrOf(node, 'notify')
    if (notify !== undefined) {
      properties.notify = notify === 'true'
    }
    const nameI18n = bmsAttrOf(node, 'nameI18n')
    if (nameI18n !== undefined && nameI18n !== '') {
      properties.nameI18n = nameI18n
    }
    const formFields = bmsAttrOf(node, 'formFields')
    if (formFields !== undefined && formFields !== '') {
      properties.formFields = formFields
    }
  }
  if (ACTIVITY_TYPES.has(local)) {
    Object.assign(properties, readLoopProperties(node))
  }
  if (local === 'serviceTask') {
    const handlerKey = bmsAttrOf(node, 'handlerKey')
    if (handlerKey !== undefined && handlerKey !== '') {
      properties.handlerKey = handlerKey
    }
    const inputMapping = bmsAttrOf(node, 'inputMapping')
    if (inputMapping !== undefined && inputMapping !== '') {
      properties.inputMapping = inputMapping
    }
    const outputMapping = bmsAttrOf(node, 'outputMapping')
    if (outputMapping !== undefined && outputMapping !== '') {
      properties.outputMapping = outputMapping
    }
  }
  if (local === 'scriptTask') {
    const script = childText(node, 'script')
    if (script !== '') {
      properties.script = script
    }
    const scriptFormat = attrOf(node, 'scriptFormat')
    if (scriptFormat !== undefined && scriptFormat !== '') {
      properties.scriptFormat = scriptFormat
    }
  }
  if (local in EVENT_DEFINITION_BY_ELEMENT || local === 'startEvent' || local === 'endEvent') {
    Object.assign(properties, readEventProperties(node))
  }
  if (local === 'sendTask' || local === 'receiveTask') {
    const messageRef = attrOf(node, 'messageRef')
    if (messageRef !== undefined && messageRef !== '') {
      properties.messageRef = messageRef
    }
  }
  if (local === 'subProcess') {
    properties.triggeredByEvent = attrOf(node, 'triggeredByEvent') === 'true'
  }
  if (local === 'adHocSubProcess') {
    const completion = childText(node, 'completionCondition')
    if (completion !== '') {
      properties.completionCondition = completion
    }
    properties.cancelRemainingInstances = attrOf(node, 'cancelRemainingInstances') === 'true'
  }
  if (local === 'callActivity') {
    const called = attrOf(node, 'calledElement')
    if (called !== undefined && called !== '') {
      properties.calledElement = called
    }
  }
  if (local === 'dataObjectReference') {
    const ref = attrOf(node, 'dataObjectRef')
    if (ref !== undefined && ref !== '') {
      properties.dataObjectRef = ref
    }
  }
  if (local === 'participant') {
    const processRef = attrOf(node, 'processRef')
    if (processRef !== undefined && processRef !== '') {
      properties.processRef = processRef
    }
  }
  if (local === 'lane') {
    const refs = childrenByLocal(node, 'flowNodeRef').map((child) => child.text.trim()).filter((item) => item !== '')
    if (refs.length > 0) {
      properties.flowNodeRefs = refs.join(',')
    }
  }
  if (local === 'sequenceFlow') {
    const condition = childText(node, 'conditionExpression')
    if (condition !== '') {
      properties.condition = condition
    }
  }
  if (CONDITIONAL_GATEWAYS.has(local)) {
    const defaultFlow = attrOf(node, 'default')
    if (defaultFlow !== undefined && defaultFlow !== '') {
      properties.defaultFlowId = defaultFlow
    }
  }
  const id = attrOf(node, 'id')
  if (local === 'sequenceFlow' && id !== undefined && defaultFlowIds.has(id)) {
    properties.defaultFlow = true
  }
  return properties
}

/** 规范化语义树（忽略命名空间前缀 / 属性顺序 / 缩进空白；保留语义与 DI）。 */function canonicalNode(node: XmlNode): unknown {
  const attrs: Record<string, string> = {}
  for (const attr of node.attrs) {
    if (attr.name === 'xmlns' || attr.name.startsWith('xmlns:')) {
      continue
    }
    const colon = attr.name.indexOf(':')
    if (colon >= 0) {
      const prefix = attr.name.slice(0, colon)
      const local = attr.name.slice(colon + 1)
      const ns = node.namespaces[prefix] ?? ''
      attrs[`{${ns}}${local}`] = attr.value
    } else {
      attrs[attr.name] = attr.value
    }
  }
  const children = node.children.map((child) => canonicalNode(child))
  const text = node.text.trim()
  return {
    ns: node.namespace,
    local: node.local,
    attrs,
    text: text === '' ? '' : text,
    children,
  }
}

/** 读取流程节点（首个可执行 process 或首个 process）。 */
function findProcessNode(nodes: readonly XmlNode[]): XmlNode | undefined {
  const processes: XmlNode[] = []
  walkNodes(nodes, (node) => {
    if (node.local === 'process') {
      processes.push(node)
    }
  })
  return processes.find((node) => attrOf(node, 'isExecutable') !== 'false') ?? processes[0]
}

/**
 * 构造校验结果。
 *
 * @param errors 错误清单。
 * @param source 结论来源。
 * @returns 校验结果。
 */
function result(errors: ModelerValidateError[], source: ModelerValidateSource = 'structure'): ModelerValidateResult {
  return { valid: errors.length === 0, errors, source }
}

/** 文本比较（码点顺序稳定）。 */
function compareText(left: string, right: string): number {
  if (left === right) {
    return 0
  }
  return left < right ? -1 : 1
}

/** 读取 UTF-8 字节长度（前端近似：按字符码点编码计算）。 */
function utf8Length(text: string): number {
  if (typeof TextEncoder !== 'undefined') {
    return new TextEncoder().encode(text).length
  }
  let bytes = 0
  for (const char of text) {
    const code = char.codePointAt(0) as number
    bytes += code <= 0x7f ? 1 : code <= 0x7ff ? 2 : code <= 0xffff ? 3 : 4
  }
  return bytes
}

/**
 * 提取 BPMN 结构（零依赖；元素与流按 id 排序，保留声明 / 流程级摘要与语义树）。
 *
 * @param xml XML 文本。
 * @returns BPMN 结构。
 */
export function extractBpmnStructure(xml: string): BpmnStructure {
  const source = String(xml ?? '')
  const elements: ModelerElement[] = []
  const flows: ModelerFlow[] = []
  const declarations: ModelerDeclaration[] = []
  const nodes: XmlNode[] = []
  let roots: XmlNode[]
  try {
    roots = parseXml(source)
    walkNodes(roots, (node) => nodes.push(node))
  } catch {
    return { elements, flows }
  }
  const defaultFlowIds = new Set<string>()
  for (const node of nodes) {
    const defaultId = attrOf(node, 'default')
    if (defaultId !== undefined && defaultId !== '') {
      defaultFlowIds.add(defaultId)
    }
    const elementType = nodeElementType(node.local)
    if (elementType !== undefined) {
      const id = attrOf(node, 'id')
      if (id !== undefined && id !== '') {
        const rawName = attrOf(node, 'name')
        elements.push(rawName === undefined ? { id, type: elementType } : { id, type: elementType, name: rawName })
      }
    } else if (node.local === 'sequenceFlow') {
      const id = attrOf(node, 'id')
      const sourceRef = attrOf(node, 'sourceRef')
      const targetRef = attrOf(node, 'targetRef')
      if (id !== undefined && id !== '' && sourceRef !== undefined && targetRef !== undefined) {
        const flow: ModelerFlow = { id, sourceRef, targetRef }
        const name = attrOf(node, 'name')
        if (name !== undefined) {
          flow.name = name
        }
        const condition = childText(node, 'conditionExpression')
        if (condition !== '') {
          flow.condition = condition
        }
        if (defaultFlowIds.has(id)) {
          flow.default = true
        }
        flows.push(flow)
      }
    } else if (node.local in DECLARATION_ELEMENTS) {
      const id = attrOf(node, 'id') ?? ''
      const name = attrOf(node, 'name') ?? ''
      if (id !== '') {
        declarations.push({ kind: DECLARATION_ELEMENTS[node.local] as ModelerDeclarationKind, id, name })
      }
    }
  }
  elements.sort((left, right) => compareText(left.id, right.id))
  flows.sort((left, right) => compareText(left.id, right.id))
  declarations.sort((left, right) => compareText(left.kind, right.kind) || compareText(left.id, right.id))
  const structure: BpmnStructure = { elements, flows }
  if (declarations.length > 0) {
    structure.declarations = declarations
  }
  const processNode = findProcessNode(roots)
  if (processNode !== undefined) {
    const processProps: ModelerProcessProperties = {}
    const processName = attrOf(processNode, 'name')
    if (processName !== undefined && processName !== '') {
      processProps.name = processName
    }
    const variables = bmsAttrOf(processNode, 'variables')
    if (variables !== undefined) {
      processProps.variables = variables
    }
    if (declarations.length > 0) {
      processProps.declarations = declarations
    }
    if (Object.keys(processProps).length > 0) {
      structure.process = processProps
    }
  }
  structure.semantics = roots.map((root) => canonicalNode(root))
  return structure
}

/**
 * 结构键（与命名空间前缀 / 属性顺序 / 空白无关）。
 *
 * @param structure BPMN 结构。
 * @returns 结构键。
 */
export function structureKey(structure: BpmnStructure): string {
  return stableStringify(structure.semantics !== undefined ? structure.semantics : structure)
}

/**
 * 判定两份 XML 是否结构等价（语义等价，忽略格式化 / 前缀 / 属性顺序差异）。
 *
 * @param left 左 XML。
 * @param right 右 XML。
 * @returns 是否等价。
 */
export function equivalentBpmnStructure(left: string, right: string): boolean {
  return structureKey(extractBpmnStructure(left)) === structureKey(extractBpmnStructure(right))
}

/**
 * 判定元素类型是否在基础六类子集内（兼容口径）。
 *
 * @param type 元素类型文本。
 * @returns 是否在子集内。
 */
export function isSubsetElement(type: string): boolean {
  return MODELER_SUBSET.includes(type as ModelerElementType)
}

/**
 * 判定元素类型是否在全量支持清单内。
 *
 * @param type 元素类型文本。
 * @returns 是否支持。
 */
export function isSupportedElement(type: string): boolean {
  return ELEMENT_TYPES.has(type)
}

/**
 * 读取元素类型（按元素标识）。
 *
 * @param xml XML 文本。
 * @param elementId 元素标识。
 * @returns 元素类型；未命中返回 `undefined`。
 */
export function elementTypeOf(xml: string, elementId: string): ModelerElementType | undefined {
  return extractBpmnStructure(xml).elements.find((element) => element.id === elementId)?.type
}

/**
 * 读取元素属性（全量支持清单；节点 / 连线 / 事件 / 服务 / 脚本 / 循环等）。
 *
 * @param xml XML 文本。
 * @param elementId 元素标识。
 * @returns 属性值集合（未配置项省略）；未命中返回空对象。
 */
export function readElementProperties(xml: string, elementId: string): ModelerElementProperties {
  const source = String(xml ?? '')
  try {
    const roots = parseXml(source)
    const nodes: XmlNode[] = []
    walkNodes(roots, (node) => nodes.push(node))
    const defaultFlowIds = new Set<string>()
    for (const node of nodes) {
      const defaultId = attrOf(node, 'default')
      if (defaultId !== undefined && defaultId !== '') {
        defaultFlowIds.add(defaultId)
      }
    }
    const hit = nodes.find((node) => attrOf(node, 'id') === elementId)
    if (hit === undefined) {
      return {}
    }
    return readNodeProperties(hit, defaultFlowIds)
  } catch {
    return {}
  }
}

/**
 * 读取流程级属性（流程名称 / 流程变量声明 / 顶层声明）。
 *
 * @param xml XML 文本。
 * @returns 流程级属性。
 */
export function readProcessProperties(xml: string): ModelerProcessProperties {
  const source = String(xml ?? '')
  const properties: ModelerProcessProperties = { declarations: [] }
  try {
    const roots = parseXml(source)
    const nodes: XmlNode[] = []
    walkNodes(roots, (node) => nodes.push(node))
    const processNode = findProcessNode(roots)
    if (processNode !== undefined) {
      const processName = attrOf(processNode, 'name')
      if (processName !== undefined) {
        properties.name = processName
      }
      const variables = bmsAttrOf(processNode, 'variables')
      if (variables !== undefined) {
        properties.variables = variables
      }
    }
    const declarations: ModelerDeclaration[] = []
    for (const node of nodes) {
      const kind = DECLARATION_ELEMENTS[node.local]
      const id = attrOf(node, 'id')
      if (kind !== undefined && id !== undefined && id !== '') {
        declarations.push({ kind, id, name: attrOf(node, 'name') ?? '' })
      }
    }
    properties.declarations = declarations
  } catch {
    properties.declarations = []
  }
  return properties
}

/** 流程级属性项。 */
const PROCESS_PROPERTY_ITEMS: readonly ModelerPropertyItem[] = [
  { key: 'definitionKey', label: '流程标识', kind: 'text', appliesTo: ['process'], group: '流程基础' },
  { key: 'name', label: '流程名称', kind: 'text', appliesTo: ['process'], group: '流程基础' },
  {
    key: 'variables',
    label: '流程变量声明（bms:variables，JSON 对象）',
    kind: 'json',
    appliesTo: ['process'],
    group: '流程变量声明',
    placeholder: '{"amount":"number"}',
  },
  { key: 'declarations', label: '顶层声明', kind: 'json', appliesTo: ['process'], group: '顶层声明' },
]

/** 节点基础属性项。 */
const BASE_ELEMENT_FIELDS: readonly ModelerPropertyItem[] = [
  { key: 'name', label: '名称', kind: 'text', appliesTo: [...MODELER_ELEMENTS], group: '基础', placeholder: '请输入名称' },
  { key: 'documentation', label: '说明', kind: 'textarea', appliesTo: [...MODELER_ELEMENTS], group: '基础', placeholder: '可选说明文本' },
]

/** 选中元素基础属性项（按类型过滤）。 */
function elementFields(type: ModelerElementType): ModelerPropertyItem[] {
  const items: ModelerPropertyItem[] = BASE_ELEMENT_FIELDS.map((item) => ({ ...item, appliesTo: [type] }))
  if (type === 'userTask') {
    items.push(
      {
        key: 'assigneeSource',
        label: '审批人来源',
        kind: 'select',
        appliesTo: ['userTask'],
        options: ASSIGNEE_SOURCES.map((item) => ({ value: item.value, label: item.label })),
        required: true,
        group: '审批配置',
      },
      {
        key: 'assigneeValue',
        label: '审批人取值',
        kind: 'text',
        appliesTo: ['userTask'],
        required: true,
        placeholder: '主体链标识 / 用户 / 部门 / 表单字段',
        group: '审批配置',
      },
      {
        key: 'multiRule',
        label: '多人规则',
        kind: 'select',
        appliesTo: ['userTask'],
        options: MULTI_RULES.map((item) => ({ value: item.value, label: item.label })),
        required: true,
        group: '审批配置',
      },
      { key: 'timeoutValue', label: '超时数值', kind: 'number', appliesTo: ['userTask'], placeholder: '正整数', group: '审批配置' },
      {
        key: 'timeoutUnit',
        label: '超时单位',
        kind: 'select',
        appliesTo: ['userTask'],
        options: TIMEOUT_UNITS.map((item) => ({ value: item.value, label: item.label })),
        group: '审批配置',
      },
      { key: 'notify', label: '待办通知', kind: 'switch', appliesTo: ['userTask'], group: '审批配置' },
      { key: 'nameI18n', label: '节点名称多语言', kind: 'json', appliesTo: ['userTask'], placeholder: '{"en-US":"..."}', group: '扩展属性（JSON）' },
      { key: 'formFields', label: '表单字段范围', kind: 'json', appliesTo: ['userTask'], placeholder: '{"amount":"editable"}', group: '扩展属性（JSON）' },
    )
  }
  if (ACTIVITY_TYPES.has(type)) {
    items.push(
      {
        key: 'loopType',
        label: '循环 / 多实例类型',
        kind: 'select',
        appliesTo: [type],
        options: LOOP_TYPES.map((item) => ({ value: item.value, label: item.label })),
        group: '循环与多实例',
      },
      {
        key: 'loopMaximum',
        label: '最大次数',
        kind: 'number',
        appliesTo: [type],
        group: '循环与多实例',
        visibleWhen: (properties) => properties.loopType === 'standard',
      },
      {
        key: 'testBefore',
        label: '先判断条件（testBefore）',
        kind: 'switch',
        appliesTo: [type],
        group: '循环与多实例',
        visibleWhen: (properties) => properties.loopType === 'standard',
      },
      {
        key: 'loopCondition',
        label: '循环条件',
        kind: 'expression',
        appliesTo: [type],
        group: '循环与多实例',
        exprKind: 'condition',
        placeholder: '如 amount < 10000',
        visibleWhen: (properties) => properties.loopType === 'standard',
      },
      {
        key: 'loopCardinality',
        label: '循环基数',
        kind: 'expression',
        appliesTo: [type],
        group: '循环与多实例',
        exprKind: 'numeric',
        placeholder: '如 3 或 count(items)',
        visibleWhen: (properties) => properties.loopType === 'parallel' || properties.loopType === 'sequential',
      },
      {
        key: 'loopDataInputRef',
        label: '集合输入引用',
        kind: 'text',
        appliesTo: [type],
        group: '循环与多实例',
        placeholder: '与循环基数二选一',
        visibleWhen: (properties) => properties.loopType === 'parallel' || properties.loopType === 'sequential',
      },
      {
        key: 'completionCondition',
        label: '完成条件',
        kind: 'expression',
        appliesTo: [type],
        group: '循环与多实例',
        exprKind: 'condition',
        placeholder: '可选，如 amount > 1000',
        visibleWhen: (properties) => properties.loopType === 'parallel' || properties.loopType === 'sequential',
      },
    )
  }
  if (type === 'serviceTask') {
    items.push(
      { key: 'handlerKey', label: '处理器（平台登记白名单）', kind: 'select', appliesTo: ['serviceTask'], required: true, group: '服务任务处理器' },
      { key: 'inputMapping', label: '入参映射（JSON）', kind: 'json', appliesTo: ['serviceTask'], placeholder: '{"value":{"$var":"amount"}}', group: '服务任务处理器' },
      { key: 'outputMapping', label: '出参映射（JSON）', kind: 'json', appliesTo: ['serviceTask'], placeholder: '{"echo":"sync_result"}', group: '服务任务处理器' },
    )
  }
  if (type === 'scriptTask') {
    items.push(
      { key: 'script', label: '脚本正文（受控安全表达式）', kind: 'script', appliesTo: ['scriptTask'], required: true, exprKind: 'script', placeholder: '如 level = str(amount)', group: '脚本任务安全表达式' },
      { key: 'scriptFormat', label: '脚本格式', kind: 'text', appliesTo: ['scriptTask'], placeholder: 'bms_expression', group: '脚本任务安全表达式' },
    )
  }
  if (type in EVENT_DEFINITION_BY_ELEMENT || type === 'startEvent' || type === 'endEvent') {
    const defs = (type === 'startEvent'
      ? ['none', 'messageEventDefinition', 'signalEventDefinition', 'timerEventDefinition', 'conditionalEventDefinition']
      : type === 'endEvent'
        ? ['none', 'messageEventDefinition', 'cancelEventDefinition', 'errorEventDefinition', 'escalationEventDefinition', 'terminateEventDefinition']
        : type === 'intermediateCatchEvent'
          ? ['messageEventDefinition', 'signalEventDefinition', 'timerEventDefinition', 'conditionalEventDefinition']
          : type === 'intermediateThrowEvent'
            ? ['none', 'messageEventDefinition', 'signalEventDefinition', 'timerEventDefinition', 'escalationEventDefinition']
            : ['messageEventDefinition', 'signalEventDefinition', 'timerEventDefinition', 'conditionalEventDefinition', 'cancelEventDefinition', 'errorEventDefinition', 'escalationEventDefinition']) as string[]
    items.push({
      key: 'eventDefinition',
      label: '事件定义',
      kind: 'select',
      appliesTo: [type],
      required: type === 'boundaryEvent' || type === 'intermediateCatchEvent',
      options: defs.map((value) => ({ value, label: EVENT_DEF_LABELS[value] as string })),
      group: '事件定义配置',
    })
    if (type === 'boundaryEvent') {
      items.push(
        { key: 'cancelActivity', label: '中断边界（取消活动）', kind: 'switch', appliesTo: ['boundaryEvent'], group: '事件定义配置' },
        { key: 'attachedToRef', label: '挂载活动节点', kind: 'select', appliesTo: ['boundaryEvent'], group: '事件定义配置' },
      )
    }
    items.push(
      { key: 'timerType', label: '定时类型', kind: 'select', appliesTo: [type], options: TIMER_TYPES.map((item) => ({ value: item.value, label: item.label })), group: '事件定义配置', visibleWhen: (properties) => properties.eventDefinition === 'timerEventDefinition' },
      { key: 'timerValue', label: '定时值', kind: 'text', appliesTo: [type], placeholder: '如 PT24H / R3/PT1H', group: '事件定义配置', visibleWhen: (properties) => properties.eventDefinition === 'timerEventDefinition' },
      { key: 'messageRef', label: '消息引用', kind: 'select', appliesTo: [type], group: '事件定义配置', visibleWhen: (properties) => properties.eventDefinition === 'messageEventDefinition' },
      { key: 'signalRef', label: '信号引用', kind: 'select', appliesTo: [type], group: '事件定义配置', visibleWhen: (properties) => properties.eventDefinition === 'signalEventDefinition' },
      { key: 'errorRef', label: '错误引用', kind: 'select', appliesTo: [type], group: '事件定义配置', visibleWhen: (properties) => properties.eventDefinition === 'errorEventDefinition' },
      { key: 'escalationRef', label: '升级引用', kind: 'select', appliesTo: [type], group: '事件定义配置', visibleWhen: (properties) => properties.eventDefinition === 'escalationEventDefinition' },
      { key: 'condition', label: '条件表达式', kind: 'expression', appliesTo: [type], exprKind: 'condition', group: '事件定义配置', placeholder: '如 vip == True', visibleWhen: (properties) => properties.eventDefinition === 'conditionalEventDefinition' },
    )
  }
  if (type === 'sendTask' || type === 'receiveTask') {
    items.push({ key: 'messageRef', label: '消息引用', kind: 'select', appliesTo: [type], required: true, group: '消息配置' })
  }
  if (type === 'subProcess') {
    items.push({ key: 'triggeredByEvent', label: '事件子流程（由事件触发）', kind: 'switch', appliesTo: ['subProcess'], group: '子流程配置' })
  }
  if (type === 'adHocSubProcess') {
    items.push(
      { key: 'completionCondition', label: '完成条件', kind: 'expression', appliesTo: ['adHocSubProcess'], required: true, exprKind: 'condition', placeholder: '如 amount > 0', group: '特化子流程配置' },
      { key: 'cancelRemainingInstances', label: '完成时取消剩余实例', kind: 'switch', appliesTo: ['adHocSubProcess'], group: '特化子流程配置' },
    )
  }
  if (type === 'callActivity') {
    items.push({ key: 'calledElement', label: '目标流程标识', kind: 'text', appliesTo: ['callActivity'], required: true, placeholder: '同文档可执行流程标识（禁止循环调用）', group: '调用活动配置' })
  }
  if (type === 'dataObjectReference') {
    items.push({ key: 'dataObjectRef', label: '数据对象声明', kind: 'select', appliesTo: ['dataObjectReference'], required: true, group: '数据对象' })
  }
  if (type === 'participant') {
    items.push({ key: 'processRef', label: '关联流程标识', kind: 'text', appliesTo: ['participant'], placeholder: '如 Process_1', group: '参与者配置' })
  }
  if (type === 'lane') {
    items.push({ key: 'flowNodeRefs', label: '包含节点标识（逗号分隔）', kind: 'text', appliesTo: ['lane'], placeholder: '如 task_1, task_2', group: '泳道配置' })
  }
  if (type === 'exclusiveGateway' || type === 'inclusiveGateway') {
    items.push({ key: 'defaultFlowId', label: '默认流（出线）', kind: 'select', appliesTo: [type], group: '网关配置' })
  }
  if (type === 'sequenceFlow') {
    items.push(
      { key: 'condition', label: '条件表达式', kind: 'expression', appliesTo: ['sequenceFlow'], exprKind: 'condition', group: '条件分支', placeholder: '如 amount > 10000', visibleWhen: (properties) => properties.defaultFlow !== true },
      { key: 'defaultFlow', label: '设为网关默认流', kind: 'switch', appliesTo: ['sequenceFlow'], group: '条件分支' },
    )
  }
  return items
}

/**
 * 解析适用某元素类型的属性 schema（`undefined` 返回空数组，`'process'` 返回流程级属性）。
 *
 * @param type 元素类型 / 流程级。
 * @returns 属性项清单。
 */
export function propertiesFor(type: ModelerPropertyScope | undefined): ModelerPropertyItem[] {
  if (type === undefined) {
    return []
  }
  if (type === 'process') {
    return PROCESS_PROPERTY_ITEMS.map((item) => ({ ...item, appliesTo: ['process'] }))
  }
  if (!ELEMENT_TYPES.has(type)) {
    return []
  }
  return elementFields(type)
}

/** 属性面板全量 schema（兼容导出）。 */
export const MODELER_PROPERTIES: readonly ModelerPropertyItem[] = [
  ...elementFields('userTask'),
  ...elementFields('serviceTask').filter(
    (item) => !elementFields('userTask').some((exists) => exists.key === item.key),
  ),
]

/** 校验单个 JSON 对象属性文本。 */
function isValidJsonObjectText(text: unknown): text is string {
  if (typeof text !== 'string') {
    return false
  }
  try {
    const parsed: unknown = JSON.parse(text.trim())
    return typeof parsed === 'object' && parsed !== null && !Array.isArray(parsed)
  } catch {
    return false
  }
}

/** 解析 JSON 对象（失败返回 undefined）。 */
function parseJsonObject(text: unknown): Record<string, unknown> | undefined {
  if (typeof text !== 'string') {
    return undefined
  }
  try {
    const parsed: unknown = JSON.parse(text)
    if (typeof parsed === 'object' && parsed !== null && !Array.isArray(parsed)) {
      return parsed as Record<string, unknown>
    }
  } catch {
    return undefined
  }
  return undefined
}

/** 表达式轻量本地检查（长度 / 括号 / 禁止构造 / 脚本赋值目标）。 */
function validateExpressionLocally(
  expression: string,
  kind: ModelerExpressionKind,
  declaredVariables: ReadonlySet<string>,
): ModelerExpressionIssue[] {
  const text = String(expression)
  const errors: ModelerExpressionIssue[] = []
  const maxLength = kind === 'script' ? EXPRESSION_LIMITS.maxScriptLength : EXPRESSION_LIMITS.maxExpressionLength
  if (text.length > maxLength) {
    errors.push({ code: 'EXPRESSION_TOO_LONG', message: `表达式长度超过上限 ${maxLength}`, line: 1, column: 1, offset: 0, length: text.length })
  }
  if (/(^|\s)(import|from)\b/.test(text) || /__/.test(text) || /\b(eval|exec|open|getattr|setattr|compile|__import__)\s*\(/.test(text) || /\.[A-Za-z_][A-Za-z0-9_]*\s*\(/.test(text)) {
    errors.push({ code: 'EXPRESSION_UNSAFE', message: '表达式包含不允许的语法或调用', line: 1, column: 1, offset: 0 })
  }
  let depth = 0
  let unbalanced = false
  for (const char of text) {
    if (char === '(') {
      depth += 1
    } else if (char === ')') {
      depth -= 1
      if (depth < 0) {
        unbalanced = true
        break
      }
    }
  }
  if (unbalanced || depth !== 0) {
    errors.push({ code: 'EXPRESSION_SYNTAX_ERROR', message: '括号不配对', line: 1, column: 1, offset: 0 })
  }
  if (kind === 'script') {
    const lines = text.split(/\r?\n/)
    if (lines.length > EXPRESSION_LIMITS.maxScriptStatements) {
      errors.push({ code: 'EXPRESSION_TOO_COMPLEX', message: `脚本语句数超过上限 ${EXPRESSION_LIMITS.maxScriptStatements}`, line: 1, column: 1, offset: 0 })
    }
    lines.forEach((lineText, index) => {
      const match = /^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=/.exec(lineText)
      if (match !== null) {
        const target = match[1] as string
        if (RESERVED_VARIABLES.has(target) || !declaredVariables.has(target)) {
          errors.push({
            code: 'EXPRESSION_INVALID_ASSIGNMENT',
            message: `脚本赋值目标未在流程变量声明中：${target}`,
            line: index + 1,
            column: 1,
            offset: 0,
            variable: target,
          })
        }
      }
    })
  }
  return errors.slice(0, 20)
}

/** 校验流程变量声明 JSON。 */
function validateVariablesDeclaration(text: string | undefined, declared: Set<string>): ModelerValidateError[] {
  const errors: ModelerValidateError[] = []
  if (text === undefined || text.trim() === '') {
    return errors
  }
  if (text.length > EXPRESSION_LIMITS.maxVariablesJsonLength) {
    errors.push({ code: 'INVALID_ATTRIBUTE_VALUE', message: '流程变量声明超过长度上限', property: 'bms:variables' })
    return errors
  }
  let parsed: unknown
  try {
    parsed = JSON.parse(text)
  } catch {
    errors.push({ code: 'INVALID_ATTRIBUTE_VALUE', message: '流程变量声明必须为合法 JSON 对象', property: 'bms:variables' })
    return errors
  }
  if (typeof parsed !== 'object' || parsed === null || Array.isArray(parsed)) {
    errors.push({ code: 'INVALID_ATTRIBUTE_VALUE', message: '流程变量声明必须为 JSON 对象', property: 'bms:variables' })
    return errors
  }
  const record = parsed as Record<string, unknown>
  const names = Object.keys(record)
  if (names.length > 100) {
    errors.push({ code: 'INVALID_ATTRIBUTE_VALUE', message: '流程变量声明数量超过上限', property: 'bms:variables' })
  }
  const allowedTypes = new Set(['string', 'number', 'boolean', 'list', 'object', 'any'])
  const validateType = (value: unknown, depth: number): boolean => {
    if (depth > 8) {
      return false
    }
    if (typeof value === 'string') {
      return allowedTypes.has(value)
    }
    if (typeof value !== 'object' || value === null || Array.isArray(value)) {
      return false
    }
    const typeObject = value as Record<string, unknown>
    const kind = typeObject.type
    if (kind === 'object' && typeof typeObject.fields === 'object' && typeObject.fields !== null && !Array.isArray(typeObject.fields)) {
      const fields = typeObject.fields as Record<string, unknown>
      return Object.entries(fields).every(([key, item]) => FIELD_KEY_PATTERN.test(key) && validateType(item, depth + 1))
    }
    if (kind === 'list' && typeObject.item !== undefined) {
      return validateType(typeObject.item, depth + 1)
    }
    return typeof kind === 'string' && allowedTypes.has(kind)
  }
  for (const name of names) {
    if (!VARIABLE_NAME_PATTERN.test(name) || RESERVED_VARIABLES.has(name)) {
      errors.push({ code: 'INVALID_ATTRIBUTE_VALUE', message: `流程变量名非法或为保留名：${name}`, property: 'bms:variables' })
      continue
    }
    if (!validateType(record[name], 0)) {
      errors.push({ code: 'INVALID_ATTRIBUTE_VALUE', message: `流程变量类型声明非法：${name}`, property: 'bms:variables' })
      continue
    }
    declared.add(name)
  }
  return errors
}

/** 收集声明清单（按类型）。 */
function declarationIds(declarations: readonly ModelerDeclaration[], kind: ModelerDeclarationKind): Set<string> {
  return new Set(declarations.filter((item) => item.kind === kind && item.id !== '').map((item) => item.id))
}

/** 校验 JSON 引用路径对象（`$var`）。 */
function validateVarReference(value: unknown, depth: number): boolean {
  if (depth > 8) {
    return false
  }
  if (Array.isArray(value)) {
    return value.every((item) => validateVarReference(item, depth + 1))
  }
  if (typeof value === 'object' && value !== null) {
    const record = value as Record<string, unknown>
    if ('$var' in record) {
      if (Object.keys(record).length !== 1) {
        return false
      }
      const path = record.$var
      return typeof path === 'string' && path.length > 0 && path.length <= 128 && VAR_PATH_PATTERN.test(path)
    }
    return Object.values(record).every((item) => validateVarReference(item, depth + 1))
  }
  return true
}

/** 判定文本是否含控制字符。 */
function hasControlChars(value: string): boolean {
  for (let index = 0; index < value.length; index += 1) {
    if (value.charCodeAt(index) < 32) {
      return true
    }
  }
  return false
}

/** 判定字面量是否符合字段类型。 */
function literalMatchesType(value: unknown, type: string): boolean {
  if (type === 'any') {
    return true
  }
  if (type === 'string') {
    return typeof value === 'string'
  }
  if (type === 'number') {
    return typeof value === 'number'
  }
  if (type === 'boolean') {
    return typeof value === 'boolean'
  }
  if (type === 'list') {
    return Array.isArray(value)
  }
  if (type === 'object') {
    return typeof value === 'object' && value !== null && !Array.isArray(value)
  }
  return false
}

/** 校验服务任务映射（按可选处理器描述符）。 */
function validateServiceMapping(
  node: XmlNode,
  property: 'inputMapping' | 'outputMapping',
  raw: string,
  handler: ModelerServiceTaskHandler | undefined,
): ModelerValidateError[] {
  const errors: ModelerValidateError[] = []
  const propName = `bms:${property}`
  if (raw.length > 2000) {
    errors.push({ code: 'SERVICE_HANDLER_INVALID', message: '映射 JSON 超过长度上限', property: propName })
    return errors
  }
  const parsed = parseJsonObject(raw)
  if (parsed === undefined) {
    errors.push({ code: 'SERVICE_HANDLER_INVALID', message: '映射须为合法 JSON 对象', property: propName })
    return errors
  }
  if (property === 'inputMapping') {
    const fields = handler?.inputFields ?? []
    for (const key of Object.keys(parsed)) {
      if (!MAPPING_KEY_PATTERN.test(key)) {
        errors.push({ code: 'SERVICE_HANDLER_INVALID', message: `入参映射键名非法：${key}`, property: propName })
        continue
      }
      if (handler !== undefined) {
        const field = fields.find((item) => item.name === key)
        if (field === undefined) {
          errors.push({ code: 'SERVICE_HANDLER_INVALID', message: `处理器入参未声明：${key}`, property: propName })
          continue
        }
        const value = parsed[key]
        const isVarRef = typeof value === 'object' && value !== null && !Array.isArray(value) && '$var' in (value as Record<string, unknown>)
        if (isVarRef) {
          if (!validateVarReference(value, 0)) {
            errors.push({ code: 'SERVICE_HANDLER_INVALID', message: `变量引用路径非法：${key}`, property: propName })
          }
        } else if (!validateVarReference(value, 0) || !literalMatchesType(value, field.type)) {
          errors.push({ code: 'SERVICE_HANDLER_INVALID', message: `入参类型不符：${key}`, property: propName })
        }
      } else if (!validateVarReference(parsed[key], 0)) {
        errors.push({ code: 'SERVICE_HANDLER_INVALID', message: `变量引用路径非法：${key}`, property: propName })
      }
    }
    if (handler !== undefined) {
      for (const field of fields) {
        if (field.required && !(field.name in parsed)) {
          errors.push({ code: 'SERVICE_HANDLER_INVALID', message: `处理器缺少必填入参：${field.name}`, property: propName })
        }
      }
    }
  } else {
    const outputs = new Set((handler?.outputFields ?? []).map((item) => item.name))
    for (const [key, value] of Object.entries(parsed)) {
      if (handler !== undefined && !outputs.has(key)) {
        errors.push({ code: 'SERVICE_HANDLER_INVALID', message: `处理器出参未声明：${key}`, property: propName })
      }
      if (typeof value !== 'string' || !OUTPUT_TARGET_PATTERN.test(value)) {
        errors.push({ code: 'SERVICE_HANDLER_INVALID', message: `出参映射目标变量名非法：${key}`, property: propName })
      }
    }
  }
  void node
  return errors
}

/** 校验节点属性（结构化字段级；供面板即时校验）。 */
function validatePropertiesFor(type: ModelerPropertyScope, values: Record<string, unknown>): ModelerValidateResult {
  const errors: ModelerValidateError[] = []
  const push = (code: string, message: string, property: string): void => {
    errors.push({ code, message, property })
  }
  if (type === 'process') {
    const variables = typeof values.variables === 'string' ? values.variables : undefined
    const declared = new Set<string>()
    for (const error of validateVariablesDeclaration(variables, declared)) {
      errors.push(error)
    }
    if (typeof values.variables === 'string' && values.variables.trim() !== '' && !isValidJsonObjectText(values.variables)) {
      push('INVALID_ATTRIBUTE_VALUE', '流程变量声明须为合法 JSON 对象', 'variables')
    }
    const declarations = Array.isArray(values.declarations) ? (values.declarations as unknown[]) : []
    const seen = new Set<string>()
    for (const item of declarations) {
      if (typeof item !== 'object' || item === null) continue
      const record = item as Record<string, unknown>
      const id = typeof record.id === 'string' ? record.id : ''
      const name = typeof record.name === 'string' ? record.name : ''
      if (id.trim() === '') {
        push('MISSING_REQUIRED_ATTRIBUTE', '顶层声明缺少标识', 'id')
      } else if (seen.has(id)) {
        push('DUPLICATE_ID', `顶层声明标识重复：${id}`, 'id')
      } else {
        seen.add(id)
      }
      if (name.trim() === '') {
        push('MISSING_REQUIRED_ATTRIBUTE', '顶层声明缺少名称', 'name')
      }
    }
    return result(errors)
  }
  if (!ELEMENT_TYPES.has(type)) {
    return result(errors)
  }
  const props = values as ModelerElementProperties
  const name = String(props.name ?? '').trim()
  if (name === '') {
    if (type === 'userTask') {
      push('MISSING_REQUIRED_ATTRIBUTE', '用户任务缺少必填节点名称', 'name')
    } else {
      push('MISSING_REQUIRED_ATTRIBUTE', '节点名称必填', 'name')
    }
  } else if (name.length > MAX_NAME_LENGTH) {
    push('INVALID_ATTRIBUTE_VALUE', '节点名称超过 128 字符', 'name')
  }
  if (type === 'userTask') {
    if (props.assigneeSource === undefined || !ASSIGNEE_SOURCES.some((item) => item.value === props.assigneeSource)) {
      push(props.assigneeSource === undefined ? 'MISSING_REQUIRED_ATTRIBUTE' : 'INVALID_ATTRIBUTE_VALUE', '审批人来源必填且在枚举内', 'assigneeSource')
    }
    if (String(props.assigneeValue ?? '').trim() === '') {
      push('MISSING_REQUIRED_ATTRIBUTE', '审批人取值必填', 'assigneeValue')
    } else if (String(props.assigneeValue).length > 255) {
      push('INVALID_ATTRIBUTE_VALUE', '审批人取值超过 255 字符', 'assigneeValue')
    }
    if (props.multiRule === undefined || !MULTI_RULES.some((item) => item.value === props.multiRule)) {
      push(props.multiRule === undefined ? 'MISSING_REQUIRED_ATTRIBUTE' : 'INVALID_ATTRIBUTE_VALUE', '多人规则必填且在枚举内', 'multiRule')
    }
    if (props.timeoutValue !== undefined && !(Number.isInteger(props.timeoutValue) && props.timeoutValue > 0 && props.timeoutValue <= 100000)) {
      push('INVALID_ATTRIBUTE_VALUE', '超时须为正整数', 'timeoutValue')
    }
    if (props.timeoutUnit !== undefined && !TIMEOUT_UNITS.some((item) => item.value === props.timeoutUnit)) {
      push('INVALID_ATTRIBUTE_VALUE', '超时单位非法', 'timeoutUnit')
    }
    if (props.nameI18n !== undefined && String(props.nameI18n).trim() !== '' && !isValidJsonObjectText(props.nameI18n)) {
      push('INVALID_ATTRIBUTE_VALUE', '节点名称多语言须为合法 JSON 对象', 'nameI18n')
    }
    if (props.formFields !== undefined && String(props.formFields).trim() !== '') {
      const fields = parseJsonObject(props.formFields)
      if (fields === undefined) {
        push('INVALID_ATTRIBUTE_VALUE', '表单字段范围须为合法 JSON 对象', 'formFields')
      } else {
        for (const [key, value] of Object.entries(fields)) {
          if (!FIELD_KEY_PATTERN.test(key) || !['visible', 'readonly', 'editable'].includes(String(value))) {
            push('INVALID_ATTRIBUTE_VALUE', `表单字段配置非法：${key}`, 'formFields')
          }
        }
      }
    }
  }
  if (ACTIVITY_TYPES.has(type) && props.loopType !== undefined && props.loopType !== 'none') {
    if (props.loopType === 'standard') {
      const hasMax = Number.isInteger(props.loopMaximum) && Number(props.loopMaximum) > 0
      const hasCondition = String(props.loopCondition ?? '').trim() !== ''
      if (!hasMax && !hasCondition) {
        push('LOOP_CONFIG_INVALID', '标准循环须指定最大次数或循环条件', 'loopType')
      }
      if (hasCondition) {
        const conditionErrors = validateExpressionLocally(String(props.loopCondition), 'condition', new Set())
        if (conditionErrors.length > 0) push((conditionErrors[0] as ModelerExpressionIssue).code, '循环条件非法', 'loopCondition')
      }
    } else {
      const hasCardinality = String(props.loopCardinality ?? '').trim() !== ''
      const hasDataInput = String(props.loopDataInputRef ?? '').trim() !== ''
      if (hasCardinality === hasDataInput) {
        push('LOOP_CONFIG_INVALID', '多实例须在循环基数与集合输入引用中恰选一个', 'loopDataInputRef')
      }
      if (String(props.completionCondition ?? '').trim() !== '') {
        const conditionErrors = validateExpressionLocally(String(props.completionCondition), 'condition', new Set())
        if (conditionErrors.length > 0) push((conditionErrors[0] as ModelerExpressionIssue).code, '完成条件非法', 'completionCondition')
      }
    }
  }
  if (type === 'serviceTask') {
    const handlerKey = String(props.handlerKey ?? '').trim()
    if (handlerKey === '') {
      push('MISSING_REQUIRED_ATTRIBUTE', '服务任务缺少必填处理器键', 'handlerKey')
    } else if (!/^[A-Za-z][A-Za-z0-9_.-]{0,127}$/.test(handlerKey)) {
      push('SERVICE_HANDLER_INVALID', '处理器键格式非法', 'handlerKey')
    }
    if (props.inputMapping !== undefined && String(props.inputMapping).trim() !== '') {
      const inputErrors = validateServiceMapping({} as XmlNode, 'inputMapping', String(props.inputMapping), undefined)
      errors.push(...inputErrors)
    }
    if (props.outputMapping !== undefined && String(props.outputMapping).trim() !== '') {
      const outputErrors = validateServiceMapping({} as XmlNode, 'outputMapping', String(props.outputMapping), undefined)
      errors.push(...outputErrors)
    }
  }
  if (type === 'scriptTask') {
    if (String(props.script ?? '').trim() === '') {
      push('MISSING_REQUIRED_ATTRIBUTE', '脚本任务缺少必填脚本正文', 'script')
    }
    if (props.scriptFormat !== undefined && props.scriptFormat !== '' && props.scriptFormat !== 'bms_expression') {
      push('INVALID_ATTRIBUTE_VALUE', '脚本格式仅允许 bms_expression', 'scriptFormat')
    }
    if (String(props.script ?? '').trim() !== '') {
      const localDeclared = new Set<string>()
      for (const line of String(props.script).split(/\r?\n/)) {
        const match = /^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=/.exec(line)
        if (match?.[1] !== undefined) {
          localDeclared.add(match[1])
        }
      }
      const scriptErrors = validateExpressionLocally(String(props.script), 'script', localDeclared)
      if (scriptErrors.length > 0) {
        const first = scriptErrors[0] as ModelerExpressionIssue
        push(first.code === 'EXPRESSION_UNSAFE' ? 'SCRIPT_UNSAFE' : first.code, first.message, 'script')
      }
    }
  }
  if (type === 'boundaryEvent' || type === 'intermediateCatchEvent') {
    if (props.eventDefinition === undefined || props.eventDefinition === 'none') {
      push('EVENT_CONFIG_INVALID', '事件节点须配置受支持的事件定义', 'eventDefinition')
    }
  }
  if (type === 'boundaryEvent') {
    if (String(props.attachedToRef ?? '').trim() === '') {
      push('EVENT_CONFIG_INVALID', '边界事件必须挂载到活动节点', 'attachedToRef')
    }
  }
  if (type === 'adHocSubProcess') {
    if (String(props.completionCondition ?? '').trim() === '') {
      push('SUBPROCESS_CONFIG_INVALID', '特化子流程须配置非空完成条件', 'completionCondition')
    }
  }
  if (type === 'callActivity' && String(props.calledElement ?? '').trim() === '') {
    push('MISSING_REQUIRED_ATTRIBUTE', '调用活动缺少目标流程标识', 'calledElement')
  }
  if (type === 'dataObjectReference' && String(props.dataObjectRef ?? '').trim() === '') {
    push('MISSING_REQUIRED_ATTRIBUTE', '数据对象引用缺少数据对象声明', 'dataObjectRef')
  }
  return result(errors)
}

/**
 * 校验节点属性（必填 / 枚举 / 范围 / JSON 形态 / 事件 / 循环 / 映射等）。
 *
 * @param type 元素类型 / 流程级。
 * @param values 属性值集合。
 * @returns 校验结果。
 */
export function validateProperties(
  type: ModelerPropertyScope | undefined,
  values: ModelerElementProperties | ModelerProcessProperties,
): ModelerValidateResult {
  if (type === undefined) {
    return result([])
  }
  return validatePropertiesFor(type, values as Record<string, unknown>)
}

/** 作用域内节点辅助：直接子流节点 / 顺序流。 */
function scopeFlowNodes(scope: XmlNode): XmlNode[] {
  return scope.children.filter((child) => FLOW_NODES.has(child.local))
}

/** 作用域内顺序流。 */
function scopeFlows(scope: XmlNode): XmlNode[] {
  return scope.children.filter((child) => child.local === 'sequenceFlow')
}

/** 校验 BPMN 结构（全量支持清单；纯同步无副作用）。 */
export function validateBpmnStructure(xml: string, options: ModelerValidateOptions = {}): ModelerValidateResult {
  const source = String(xml ?? '')
  if (source.trim() === '') {
    return result([{ code: 'EMPTY_XML', message: 'BPMN XML 为空' }])
  }
  if (utf8Length(source) > MAX_XML_BYTES) {
    return result([{ code: 'XML_TOO_LARGE', message: '流程定义 XML 超过 60000 字节上限' }])
  }
  if (/<!DOCTYPE|<!ENTITY/i.test(source)) {
    return result([{ code: 'XML_UNSAFE', message: 'XML 不允许 DOCTYPE / ENTITY 声明' }])
  }
  let roots: XmlNode[]
  try {
    roots = parseXml(source)
  } catch {
    return result([{ code: 'XML_INVALID', message: 'BPMN XML 解析失败' }])
  }
  if (roots.length === 0) {
    return result([{ code: 'XML_INVALID', message: 'BPMN XML 解析失败' }])
  }
  const errors: ModelerValidateError[] = []
  const push = (
    code: string,
    message: string,
    elementId?: string,
    elementType?: string,
    property?: string,
  ): void => {
    if (errors.length >= MAX_ERRORS) {
      return
    }
    const error: ModelerValidateError = { code, message }
    if (elementId !== undefined && elementId !== '') error.elementId = elementId
    if (elementType !== undefined && elementType !== '') error.elementType = elementType
    if (property !== undefined && property !== '') error.property = property
    errors.push(error)
  }
  const nodes: XmlNode[] = []
  walkNodes(roots, (node) => nodes.push(node))
  const declaredVariables = new Set<string>()
  const declarations: ModelerDeclaration[] = []
  let processNode: XmlNode | undefined

  // 命名空间 / 元素 / 属性 / 重复 id / 声明基础校验
  const ids = new Map<string, XmlNode>()
  for (const node of nodes) {
    if (node.namespace !== '' && !ALLOWED_NAMESPACES.has(node.namespace)) {
      const isDmn = node.namespace.toLowerCase().includes('dmn')
      push(
        isDmn ? 'DMN_UNSUPPORTED' : 'UNSUPPORTED_NAMESPACE',
        isDmn ? '阶段九不支持 DMN 命名空间' : `不支持的元素命名空间：${node.namespace}`,
        attrOf(node, 'id'),
        node.local,
      )
      continue
    }
    for (const attr of node.attrs) {
      if (!attr.name.includes(':')) {
        continue
      }
      const prefix = attr.name.slice(0, attr.name.indexOf(':'))
      const local = attr.name.slice(attr.name.indexOf(':') + 1)
      if (prefix === 'xmlns' || attr.name === 'xmlns') {
        continue
      }
      const ns = node.namespaces[prefix] ?? ''
      if (ns !== '' && !ALLOWED_NAMESPACES.has(ns)) {
        const isDmn = ns.toLowerCase().includes('dmn')
        push(
          isDmn ? 'DMN_UNSUPPORTED' : 'UNSUPPORTED_NAMESPACE',
          isDmn ? '阶段九不支持 DMN 命名空间属性' : `不支持的属性命名空间：${ns}`,
          attrOf(node, 'id'),
          node.local,
          attr.name,
        )
        continue
      }
      if (ns === MODELER_BMS_NAMESPACE || prefix === 'bms') {
        const allowed = BMS_ATTRIBUTES_BY_ELEMENT[node.local]
        if (allowed === undefined || !allowed.has(local)) {
          push('UNSUPPORTED_ATTRIBUTE', `元素 ${node.local} 不支持扩展属性 bms:${local}`, attrOf(node, 'id'), node.local, `bms:${local}`)
        }
      }
    }
    const id = attrOf(node, 'id')
    if (id !== undefined && id !== '') {
      const existing = ids.get(id)
      if (existing !== undefined) {
        push('DUPLICATE_ID', '元素 / 流标识重复', id, node.local)
      } else {
        ids.set(id, node)
      }
    }
    const local = node.local
    if (node.namespace === MODELER_BPMN_NAMESPACE || node.namespace === '') {
      if (DMN_ELEMENTS.has(local) || local === 'businessRuleTask') {
        push('DMN_UNSUPPORTED', local === 'businessRuleTask' ? '阶段九不支持 DMN 决策任务，不提供编辑入口' : '阶段九不支持 DMN 元素', id, local)
        continue
      }
      if (DATASOURCE_ELEMENTS.has(local)) {
        push('DATASOURCE_UNSUPPORTED', `不支持的数据存储元素：${local}`, id, local)
        continue
      }
      if (UNSUPPORTED_IO_ELEMENTS.has(local)) {
        push('UNSUPPORTED_ELEMENT', `不支持的数据输入输出元素：${local}`, id, local)
        continue
      }
      if (SUPPORTED_BPMN_ELEMENTS.has(local) || SUPPORTED_DI_ELEMENTS.has(local)) {
        // 允许元素；DI / 子元素不参与后续节点校验
      } else {
        push('UNSUPPORTED_ELEMENT', `不支持的 BPMN 元素：${local}`, id, local)
        continue
      }
    }
    if (local in DECLARATION_ELEMENTS) {
      const kind = DECLARATION_ELEMENTS[local] as ModelerDeclarationKind
      const declId = id ?? ''
      const declName = attrOf(node, 'name') ?? ''
      if (declId === '') {
        push('MISSING_REQUIRED_ATTRIBUTE', `顶层声明 ${local} 缺少必填属性：id`, undefined, local, 'id')
      }
      if (declName.trim() === '') {
        push('MISSING_REQUIRED_ATTRIBUTE', `顶层声明 ${local} 缺少可解析名称`, declId, local, 'name')
      }
      if (declId !== '') {
        declarations.push({ kind, id: declId, name: declName })
      }
    }
    if (local === 'serviceTask' && attrOf(node, 'implementation') !== undefined) {
      push('UNSUPPORTED_ATTRIBUTE', '服务任务不允许使用标准 implementation 属性，请使用 bms:handlerKey', id, local, 'implementation')
    }
    if (local === 'process' && processNode === undefined && attrOf(node, 'isExecutable') !== 'false') {
      processNode = node
    }
  }
  if (processNode === undefined) {
    push('NO_EXECUTABLE_PROCESS', '缺少可执行的流程定义（process）')
    return result(errors)
  }
  // 流程变量声明
  const variablesRaw = bmsAttrOf(processNode, 'variables')
  for (const error of validateVariablesDeclaration(variablesRaw, declaredVariables)) {
    errors.push({ ...error, elementId: attrOf(processNode, 'id'), elementType: 'process' })
  }
  const declIds: Record<ModelerDeclarationKind, Set<string>> = {
    message: declarationIds(declarations, 'message'),
    signal: declarationIds(declarations, 'signal'),
    error: declarationIds(declarations, 'error'),
    escalation: declarationIds(declarations, 'escalation'),
    correlationProperty: declarationIds(declarations, 'correlationProperty'),
    dataObject: declarationIds(declarations, 'dataObject'),
  }
  // 声明本身重复 id 已由全局 id 检查覆盖；声明 id 缺失已报。
  // 作用域结构校验
  const scopes: XmlNode[] = []
  walkNodes(roots, (node) => {
    if (node.local === 'process' || node.local === 'subProcess' || node.local === 'transaction' || node.local === 'adHocSubProcess') {
      scopes.push(node)
    }
  })
  for (const scope of scopes) {
    const scopeId = attrOf(scope, 'id')
    const scopeType = scope.local
    const flowNodes = scopeFlowNodes(scope)
    const flows = scopeFlows(scope)
    if (scopeType === 'adHocSubProcess') {
      if (flowNodes.some((node) => node.local === 'startEvent' || node.local === 'endEvent')) {
        push('SUBPROCESS_CONFIG_INVALID', '特化子流程不允许包含开始 / 结束事件', scopeId, scopeType)
      }
      if (attrOf(scope, 'ordering') === 'sequential') {
        push('SUBPROCESS_CONFIG_INVALID', '特化子流程不支持顺序化', scopeId, scopeType, 'ordering')
      }
      if (childText(scope, 'completionCondition') === '') {
        push('SUBPROCESS_CONFIG_INVALID', '特化子流程须配置非空完成条件', scopeId, scopeType, 'completionCondition')
      }
    } else {
      const starts = flowNodes.filter((node) => node.local === 'startEvent')
      const ends = flowNodes.filter((node) => node.local === 'endEvent')
      if (scopeType !== 'process') {
        if (starts.length !== 1 || ends.length === 0) {
          push('SUBPROCESS_CONFIG_INVALID', '子流程 / 事务须恰有一个开始事件且至少一个结束事件', scopeId, scopeType)
        }
      }
      if (scopeType === 'process') {
        if (starts.length === 0) {
          push('MISSING_START_EVENT', '缺少开始事件', scopeId, scopeType)
        }
        if (ends.length === 0) {
          push('MISSING_END_EVENT', '缺少结束事件', scopeId, scopeType)
        }
      }
      if (scopeType === 'subProcess' && attrOf(scope, 'triggeredByEvent') === 'true' && starts.length === 1) {
        const start = starts[0] as XmlNode
        const definitions = start.children.filter((child) => child.local.endsWith('EventDefinition'))
        if (definitions.length === 0 || definitions.some((def) => !START_EVENT_DEFINITIONS.has(def.local))) {
          push('SUBPROCESS_CONFIG_INVALID', '事件子流程开始事件须使用消息 / 信号 / 定时 / 条件事件定义', scopeId, scopeType)
        }
      }
    }
    // 映射本地节点与流
    const nodeIds = new Set(flowNodes.map((node) => attrOf(node, 'id') ?? '').filter((id) => id !== ''))
    const outgoing = new Map<string, XmlNode[]>()
    const incoming = new Map<string, XmlNode[]>()
    const defaultIds = new Map<string, string>()
    const flowById = new Map<string, XmlNode>()
    for (const node of flowNodes) {
      const id = attrOf(node, 'id') ?? ''
      if (id !== '') {
        outgoing.set(id, [])
        incoming.set(id, [])
      }
      const defaultId = attrOf(node, 'default')
      if (defaultId !== undefined && defaultId !== '') {
        defaultIds.set(id, defaultId)
        if (!CONDITIONAL_GATEWAYS.has(node.local)) {
          push('DEFAULT_FLOW_INVALID', '仅排他 / 包容网关允许配置默认流', id, node.local, 'default')
        }
      }
    }
    for (const flow of flows) {
      const flowId = attrOf(flow, 'id') ?? ''
      if (flowId !== '') flowById.set(flowId, flow)
      const sourceRef = attrOf(flow, 'sourceRef') ?? ''
      const targetRef = attrOf(flow, 'targetRef') ?? ''
      if (sourceRef === '' || !nodeIds.has(sourceRef)) {
        push('REFERENCE_NOT_FOUND', `顺序流起点不存在：${sourceRef}`, flowId, 'sequenceFlow', 'sourceRef')
      }
      if (targetRef === '' || !nodeIds.has(targetRef)) {
        push('REFERENCE_NOT_FOUND', `顺序流终点不存在：${targetRef}`, flowId, 'sequenceFlow', 'targetRef')
      }
      if (sourceRef !== '' && nodeIds.has(sourceRef)) {
        outgoing.get(sourceRef)?.push(flow)
      }
      if (targetRef !== '' && nodeIds.has(targetRef)) {
        incoming.get(targetRef)?.push(flow)
      }
    }
    // 默认流引用 / 条件表达式规则
    for (const node of flowNodes) {
      const id = attrOf(node, 'id') ?? ''
      const nodeOutgoing = outgoing.get(id) ?? []
      const defaultId = defaultIds.get(id)
      if (defaultId !== undefined) {
        const defaultFlow = flowById.get(defaultId)
        if (defaultFlow === undefined || attrOf(defaultFlow, 'sourceRef') !== id) {
          push('DEFAULT_FLOW_INVALID', '默认流必须指向本节点的一条出线', id, node.local, 'default')
        } else if (childText(defaultFlow, 'conditionExpression') !== '') {
          push('DEFAULT_FLOW_INVALID', '默认流不得配置条件表达式', defaultId, 'sequenceFlow', 'conditionExpression')
        }
      }
      if (CONDITIONAL_GATEWAYS.has(node.local)) {
        for (const flow of nodeOutgoing) {
          const flowId = attrOf(flow, 'id') ?? ''
          const condition = childText(flow, 'conditionExpression')
          const isDefault = defaultId === flowId
          if (isDefault) continue
          if (nodeOutgoing.length > 1 && condition === '') {
            push('CONDITION_REQUIRED', '排他 / 包容网关多条出线须配置条件或设为默认流', flowId, 'sequenceFlow', 'conditionExpression')
          }
          if (condition !== '') {
            const issues = validateExpressionLocally(condition, 'condition', declaredVariables)
            if (issues.length > 0) {
              const first = issues[0] as ModelerExpressionIssue
              push(first.code, `出线条件非法：${first.message}`, flowId, 'sequenceFlow', 'conditionExpression')
            }
          }
        }
      }
      if (node.local === 'eventBasedGateway') {
        for (const flow of nodeOutgoing) {
          const flowId = attrOf(flow, 'id') ?? ''
          const targetRef = attrOf(flow, 'targetRef') ?? ''
          const target = flowNodes.find((item) => attrOf(item, 'id') === targetRef)
          if (target === undefined || target.local !== 'intermediateCatchEvent') {
            push('INVALID_CONNECTION', '事件网关出线目标必须为中间捕获事件', flowId, 'sequenceFlow', 'targetRef')
          }
          if (childText(flow, 'conditionExpression') !== '') {
            push('CONDITION_NOT_ALLOWED', '事件网关出线不允许配置条件表达式', flowId, 'sequenceFlow', 'conditionExpression')
          }
        }
      }
      if (!CONDITIONAL_GATEWAYS.has(node.local)) {
        for (const flow of nodeOutgoing) {
          const flowId = attrOf(flow, 'id') ?? ''
          if (childText(flow, 'conditionExpression') !== '') {
            push('CONDITION_NOT_ALLOWED', '仅排他 / 包容网关出线允许配置条件表达式', flowId, 'sequenceFlow', 'conditionExpression')
          }
        }
      }
    }
    // 事件定义 / 边界 / 循环 / 节点属性
    for (const node of flowNodes) {
      const id = attrOf(node, 'id') ?? ''
      const local = node.local
      if (local === 'boundaryEvent') {
        const attached = attrOf(node, 'attachedToRef') ?? ''
        const host = flowNodes.find((item) => attrOf(item, 'id') === attached)
        if (attached === '' || host === undefined) {
          push('EVENT_CONFIG_INVALID', '边界事件必须挂载到存在的活动节点', id, local, 'attachedToRef')
        } else if (!ACTIVITY_TYPES.has(host.local)) {
          push('EVENT_CONFIG_INVALID', '边界事件挂载目标必须为活动节点', id, local, 'attachedToRef')
        }
        const cancel = attrOf(node, 'cancelActivity')
        if (cancel !== undefined && cancel !== 'true' && cancel !== 'false') {
          push('INVALID_ATTRIBUTE_VALUE', 'cancelActivity 仅允许 true / false', id, local, 'cancelActivity')
        }
      }
      const eventDefs = node.children.filter((child) => child.local.endsWith('EventDefinition'))
      for (const def of eventDefs) {
        if (!SUPPORTED_EVENT_DEFINITIONS.has(def.local)) {
          if (def.local === 'linkEventDefinition' || def.local === 'compensateEventDefinition') {
            push('UNSUPPORTED_ELEMENT', `不支持的事件定义：${def.local}`, id, local)
          } else {
            push('EVENT_CONFIG_INVALID', `不支持的事件定义：${def.local}`, id, local, def.local)
          }
          continue
        }
        const allowed = EVENT_DEFINITION_BY_ELEMENT[local]
        if (allowed !== undefined && !allowed.has(def.local)) {
          push('EVENT_CONFIG_INVALID', `事件类型 ${local} 不允许事件定义 ${def.local}`, id, local, def.local)
        }
        if (def.local === 'timerEventDefinition') {
          const timerChildren = ['timeDate', 'timeDuration', 'timeCycle'].filter((tag) => firstChild(def, tag) !== undefined)
          const validCount = timerChildren.filter((tag) => childText(def, tag) !== '').length
          if (validCount !== 1 || timerChildren.length !== 1) {
            push('EVENT_CONFIG_INVALID', '定时事件须恰选 timeDate / timeDuration / timeCycle 之一且非空', id, local, 'timerEventDefinition')
          }
        }
        if (def.local === 'conditionalEventDefinition') {
          const condition = childText(def, 'condition')
          if (condition === '') {
            push('EVENT_CONFIG_INVALID', '条件事件须配置非空条件', id, local, 'condition')
          } else {
            const issues = validateExpressionLocally(condition, 'condition', declaredVariables)
            if (issues.length > 0) {
              const first = issues[0] as ModelerExpressionIssue
              push(first.code, `条件事件表达式非法：${first.message}`, id, local, 'condition')
            }
          }
        }
        const refAttr = EVENT_DEF_REF_ATTRS[def.local]
        if (refAttr !== undefined) {
          const refKind = EVENT_DEF_REF_KINDS[def.local] as ModelerDeclarationKind
          const refValue = attrOf(def, refAttr) ?? ''
          const exists = refValue !== '' && declIds[refKind].has(refValue)
          if (!exists) {
            if (refValue === '') {
              push('EVENT_CONFIG_INVALID', `事件定义缺少 ${refAttr} 引用`, id, local, refAttr)
            } else {
              push('REFERENCE_NOT_FOUND', `事件定义引用的声明不存在：${refValue}`, id, local, refAttr)
            }
          }
        }
        if (def.local === 'cancelEventDefinition') {
          if (local !== 'boundaryEvent') {
            push('EVENT_CONFIG_INVALID', '取消事件定义仅允许用于边界事件', id, local, 'cancelEventDefinition')
          } else {
            const attached = attrOf(node, 'attachedToRef') ?? ''
            const host = flowNodes.find((item) => attrOf(item, 'id') === attached)
            if (host !== undefined && host.local !== 'transaction') {
              push('EVENT_CONFIG_INVALID', '取消边界事件仅允许挂在事务子流程', id, local, 'cancelEventDefinition')
            }
          }
        }
      }
      if ((local === 'boundaryEvent' || local === 'intermediateCatchEvent') && eventDefs.length === 0) {
        push('EVENT_CONFIG_INVALID', '事件节点须配置受支持的事件定义', id, local, 'eventDefinition')
      }
      if (local === 'userTask') {
        const name = attrOf(node, 'name') ?? ''
        if (name.trim() === '') {
          push('MISSING_REQUIRED_ATTRIBUTE', '用户任务缺少必填属性：节点名称', id, local, 'name')
        } else if (name.trim().length > MAX_NAME_LENGTH) {
          push('INVALID_ATTRIBUTE_VALUE', '节点名称超过 128 字符', id, local, 'name')
        }
        const source = bmsAttrOf(node, 'assigneeSource')
        if (source === undefined || source === '') {
          push('MISSING_REQUIRED_ATTRIBUTE', '用户任务缺少必填属性：审批人来源', id, local, 'bms:assigneeSource')
        } else if (!ASSIGNEE_SOURCES.some((item) => item.value === source)) {
          push('INVALID_ATTRIBUTE_VALUE', '审批人来源取值非法', id, local, 'bms:assigneeSource')
        }
        const value = bmsAttrOf(node, 'assigneeValue')
        if (value === undefined || value.trim() === '') {
          push('MISSING_REQUIRED_ATTRIBUTE', '用户任务缺少必填属性：审批人取值', id, local, 'bms:assigneeValue')
        } else if (value.length > 255 || hasControlChars(value)) {
          push('INVALID_ATTRIBUTE_VALUE', '审批人取值超长或含控制字符', id, local, 'bms:assigneeValue')
        }
        const rule = bmsAttrOf(node, 'multiRule')
        if (rule === undefined || rule === '') {
          push('MISSING_REQUIRED_ATTRIBUTE', '用户任务缺少必填属性：多人规则', id, local, 'bms:multiRule')
        } else if (!MULTI_RULES.some((item) => item.value === rule)) {
          push('INVALID_ATTRIBUTE_VALUE', '多人规则取值非法', id, local, 'bms:multiRule')
        }
        const timeoutValue = bmsAttrOf(node, 'timeoutValue')
        const timeoutUnit = bmsAttrOf(node, 'timeoutUnit')
        if ((timeoutValue === undefined) !== (timeoutUnit === undefined)) {
          push('INVALID_ATTRIBUTE_VALUE', '超时数值与单位须成对出现', id, local, timeoutValue === undefined ? 'bms:timeoutValue' : 'bms:timeoutUnit')
        } else if (timeoutValue !== undefined) {
          const numeric = Number(timeoutValue)
          if (!Number.isInteger(numeric) || numeric < 1 || numeric > 100000) {
            push('INVALID_ATTRIBUTE_VALUE', '超时数值须为 1~100000 的正整数', id, local, 'bms:timeoutValue')
          }
          if (timeoutUnit !== 'day' && timeoutUnit !== 'hour') {
            push('INVALID_ATTRIBUTE_VALUE', '超时单位仅允许 day / hour', id, local, 'bms:timeoutUnit')
          }
        }
        const notify = bmsAttrOf(node, 'notify')
        if (notify !== undefined && notify !== 'true' && notify !== 'false') {
          push('INVALID_ATTRIBUTE_VALUE', '待办通知仅允许 true / false', id, local, 'bms:notify')
        }
        const nameI18n = bmsAttrOf(node, 'nameI18n')
        if (nameI18n !== undefined && nameI18n !== '') {
          if (nameI18n.length > 2000) {
            push('INVALID_ATTRIBUTE_VALUE', '节点名称多语言超过长度上限', id, local, 'bms:nameI18n')
          } else {
            const parsed = parseJsonObject(nameI18n)
            if (parsed === undefined) {
              push('INVALID_ATTRIBUTE_VALUE', '节点名称多语言须为合法 JSON 对象', id, local, 'bms:nameI18n')
            } else {
              for (const [locale, text] of Object.entries(parsed)) {
                if (!LOCALE_KEY_PATTERN.test(locale) || typeof text !== 'string' || text.length > 128) {
                  push('INVALID_ATTRIBUTE_VALUE', `节点名称多语言项非法：${locale}`, id, local, 'bms:nameI18n')
                }
              }
            }
          }
        }
        const formFields = bmsAttrOf(node, 'formFields')
        if (formFields !== undefined && formFields !== '') {
          if (formFields.length > 2000) {
            push('INVALID_ATTRIBUTE_VALUE', '表单字段范围超过长度上限', id, local, 'bms:formFields')
          } else {
            const parsed = parseJsonObject(formFields)
            if (parsed === undefined) {
              push('INVALID_ATTRIBUTE_VALUE', '表单字段范围须为合法 JSON 对象', id, local, 'bms:formFields')
            } else {
              for (const [key, value] of Object.entries(parsed)) {
                if (!FIELD_KEY_PATTERN.test(key) || !['visible', 'readonly', 'editable'].includes(String(value))) {
                  push('INVALID_ATTRIBUTE_VALUE', `表单字段配置非法：${key}`, id, local, 'bms:formFields')
                }
              }
            }
          }
        }
      }
      if (local === 'scriptTask') {
        const scripts = childrenByLocal(node, 'script')
        const scriptText = scripts.length === 1 ? (scripts[0] as XmlNode).text.trim() : ''
        if (scripts.length !== 1 || scriptText === '') {
          push('MISSING_REQUIRED_ATTRIBUTE', '脚本任务须恰有一个非空脚本正文', id, local, 'script')
        } else {
          const issues = validateExpressionLocally(scriptText, 'script', declaredVariables)
          if (issues.length > 0) {
            const first = issues[0] as ModelerExpressionIssue
            const code = first.code === 'EXPRESSION_UNSAFE' || first.code === 'EXPRESSION_INVALID_ASSIGNMENT' ? 'SCRIPT_UNSAFE' : first.code
            push(code, `脚本任务正文非法：${first.message}`, id, local, 'script')
          }
        }
        const format = attrOf(node, 'scriptFormat')
        if (format !== undefined && format !== '' && format !== 'bms_expression') {
          push('INVALID_ATTRIBUTE_VALUE', '脚本格式仅允许 bms_expression', id, local, 'scriptFormat')
        }
      }
      if (local === 'serviceTask') {
        const handlerKey = bmsAttrOf(node, 'handlerKey') ?? ''
        if (handlerKey.trim() === '') {
          push('MISSING_REQUIRED_ATTRIBUTE', '服务任务缺少必填处理器键', id, local, 'bms:handlerKey')
        } else if (!/^[A-Za-z][A-Za-z0-9_.-]{0,127}$/.test(handlerKey)) {
          push('SERVICE_HANDLER_INVALID', '处理器键格式非法', id, local, 'bms:handlerKey')
        }
        const handlersProvided = options.handlers !== undefined
        const handler = options.handlers?.find((item) => item.handlerKey === handlerKey)
        if (handlersProvided && handlerKey.trim() !== '' && handler === undefined) {
          push('SERVICE_HANDLER_UNREGISTERED', `服务任务处理器未登记：${handlerKey}`, id, local, 'bms:handlerKey')
        }
        const inputMapping = bmsAttrOf(node, 'inputMapping')
        if (inputMapping !== undefined && inputMapping !== '') {
          for (const error of validateServiceMapping(node, 'inputMapping', inputMapping, handler)) {
            errors.push({ ...error, elementId: id, elementType: local })
          }
        } else if (handler !== undefined) {
          for (const field of handler.inputFields) {
            if (field.required) {
              push('SERVICE_HANDLER_INVALID', `处理器缺少必填入参：${field.name}`, id, local, 'bms:inputMapping')
            }
          }
        }
        const outputMapping = bmsAttrOf(node, 'outputMapping')
        if (outputMapping !== undefined && outputMapping !== '') {
          for (const error of validateServiceMapping(node, 'outputMapping', outputMapping, handler)) {
            errors.push({ ...error, elementId: id, elementType: local })
          }
        }
        for (const unsupportedAttr of ['implementation', 'class', 'expression', 'delegateExpression']) {
          if (attrOf(node, unsupportedAttr) !== undefined && unsupportedAttr !== 'implementation') {
            push('UNSUPPORTED_ATTRIBUTE', `服务任务不允许使用属性 ${unsupportedAttr}`, id, local, unsupportedAttr)
          }
        }
      }
      if (local === 'sendTask' || local === 'receiveTask') {
        const messageRef = attrOf(node, 'messageRef') ?? ''
        if (messageRef === '' || !declIds.message.has(messageRef)) {
          push(
            messageRef === '' ? 'EVENT_CONFIG_INVALID' : 'REFERENCE_NOT_FOUND',
            messageRef === '' ? '发送 / 接收任务须配置消息引用' : `消息引用不存在：${messageRef}`,
            id,
            local,
            'messageRef',
          )
        }
      }
      // 循环 / 多实例
      const standardCount = childrenByLocal(node, 'standardLoopCharacteristics').length
      const multiCount = childrenByLocal(node, 'multiInstanceLoopCharacteristics').length
      if (standardCount > 1 || multiCount > 1 || (standardCount > 0 && multiCount > 0)) {
        push('LOOP_CONFIG_INVALID', '同一节点标准循环与多实例不得同时存在或重复出现', id, local, 'loopCharacteristics')
      }
      if (standardCount === 1) {
        const standard = firstChild(node, 'standardLoopCharacteristics') as XmlNode
        const maxRaw = attrOf(standard, 'loopMaximum')
        const condition = childText(standard, 'loopCondition')
        if ((maxRaw === undefined || maxRaw.trim() === '') && condition === '') {
          push('LOOP_CONFIG_INVALID', '标准循环须指定最大次数或循环条件', id, local, 'standardLoopCharacteristics')
        }
        if (maxRaw !== undefined && maxRaw.trim() !== '' && /^\d+$/.test(maxRaw.trim()) && Number(maxRaw) < 1) {
          push('LOOP_CONFIG_INVALID', '标准循环最大次数须为正整数', id, local, 'loopMaximum')
        }
        const testBefore = attrOf(standard, 'testBefore')
        if (testBefore !== undefined && testBefore !== 'true' && testBefore !== 'false') {
          push('INVALID_ATTRIBUTE_VALUE', 'testBefore 仅允许 true / false', id, local, 'testBefore')
        }
        if (condition !== '') {
          const issues = validateExpressionLocally(condition, 'condition', declaredVariables)
          if (issues.length > 0) push((issues[0] as ModelerExpressionIssue).code, `循环条件非法：${(issues[0] as ModelerExpressionIssue).message}`, id, local, 'loopCondition')
        }
      }
      if (multiCount === 1) {
        const multi = firstChild(node, 'multiInstanceLoopCharacteristics') as XmlNode
        const cardinality = childText(multi, 'loopCardinality')
        const dataInputRef = childText(multi, 'loopDataInputRef')
        if ((cardinality === '') === (dataInputRef === '')) {
          push('LOOP_CONFIG_INVALID', '多实例须在循环基数与集合输入引用中恰选一个', id, local, 'multiInstanceLoopCharacteristics')
        }
        if (cardinality !== '') {
          if (/^\d+$/.test(cardinality) && Number(cardinality) < 1) {
            push('LOOP_CONFIG_INVALID', '多实例循环基数须为正整数', id, local, 'loopCardinality')
          }
          const issues = validateExpressionLocally(cardinality, 'numeric', declaredVariables)
          if (issues.length > 0) push((issues[0] as ModelerExpressionIssue).code, `循环基数非法：${(issues[0] as ModelerExpressionIssue).message}`, id, local, 'loopCardinality')
        }
        const isSequential = attrOf(multi, 'isSequential')
        if (isSequential !== undefined && isSequential !== 'true' && isSequential !== 'false') {
          push('INVALID_ATTRIBUTE_VALUE', 'isSequential 仅允许 true / false', id, local, 'isSequential')
        }
        const completion = childText(multi, 'completionCondition')
        if (completion !== '') {
          const issues = validateExpressionLocally(completion, 'condition', declaredVariables)
          if (issues.length > 0) push((issues[0] as ModelerExpressionIssue).code, `完成条件非法：${(issues[0] as ModelerExpressionIssue).message}`, id, local, 'completionCondition')
        }
      }
      if (local === 'adHocSubProcess') {
        if (attrOf(node, 'ordering') === 'sequential') {
          push('SUBPROCESS_CONFIG_INVALID', '特化子流程不支持顺序化', id, local, 'ordering')
        }
        const completion = childText(node, 'completionCondition')
        if (completion === '') {
          push('SUBPROCESS_CONFIG_INVALID', '特化子流程须配置非空完成条件', id, local, 'completionCondition')
        }
      }
      if (local === 'callActivity') {
        const called = attrOf(node, 'calledElement') ?? ''
        if (called === '') {
          push('MISSING_REQUIRED_ATTRIBUTE', '调用活动缺少目标流程标识', id, local, 'calledElement')
        } else if (called === attrOf(processNode, 'id')) {
          push('SUBPROCESS_CONFIG_INVALID', '调用活动不得自调用', id, local, 'calledElement')
        } else {
          const target = nodes.find((item) => item.local === 'process' && attrOf(item, 'id') === called)
          if (target === undefined) {
            push('REFERENCE_NOT_FOUND', `调用活动目标流程不存在：${called}`, id, local, 'calledElement')
          } else if (attrOf(target, 'isExecutable') === 'false') {
            push('SUBPROCESS_CONFIG_INVALID', `调用活动目标流程不可执行：${called}`, id, local, 'calledElement')
          }
        }
      }
      // 出线约束 / 孤立节点 / 连通性
      const inFlows = incoming.get(id) ?? []
      const outFlows = outgoing.get(id) ?? []
      if (local === 'startEvent') {
        if (inFlows.length > 0) push('INVALID_CONNECTION', '开始事件不得有入线', id, local)
      } else if (local === 'endEvent') {
        if (outFlows.length > 0) push('INVALID_CONNECTION', '结束事件不得有出线', id, local)
      } else if (local === 'boundaryEvent') {
        if (inFlows.length > 0) push('INVALID_CONNECTION', '边界事件不计主流程普通入线', id, local)
      } else if (inFlows.length === 0) {
        push('ISOLATED_NODE', '节点无入边（孤立节点）', id, local)
      }
      if (local === 'startEvent' || local === 'boundaryEvent') {
        if (outFlows.length === 0 && local === 'boundaryEvent') {
          push('ISOLATED_NODE', '节点无出边（孤立节点）', id, local)
        }
      } else if (local !== 'endEvent' && outFlows.length === 0) {
        push('ISOLATED_NODE', '节点无出边（孤立节点）', id, local)
      }
      if (local !== 'startEvent' && !GATEWAY_TYPES.has(local) && outFlows.length > 1) {
        push('UNSUPPORTED_MULTIPLE_OUTGOING', '非网关 / 开始事件节点出线至多一条', id, local)
      }
    }
    // 可达性（从开始事件沿顺序流遍历，边界事件随宿主）
    if (flowNodes.length > 0) {
      const startIds = flowNodes.filter((node) => node.local === 'startEvent').map((node) => attrOf(node, 'id') ?? '')
      const visited = new Set<string>()
      const queue = [...startIds]
      while (queue.length > 0) {
        const current = queue.shift() as string
        if (current === '' || visited.has(current)) continue
        visited.add(current)
        for (const flow of outgoing.get(current) ?? []) {
          const target = attrOf(flow, 'targetRef') ?? ''
          if (target !== '' && !visited.has(target)) queue.push(target)
        }
      }
      for (const node of flowNodes) {
        const id = attrOf(node, 'id') ?? ''
        if (id === '' || visited.has(id)) continue
        if (node.local === 'boundaryEvent') {
          const hostId = attrOf(node, 'attachedToRef') ?? ''
          if (visited.has(hostId)) continue
        }
        push('UNREACHABLE_NODE', '节点不可达（孤立节点）', id, node.local)
      }
    }
  }
  // 顶层 / 非流程节点引用校验（数据对象引用 / 参与者 / 泳道 / 顺序流）
  for (const node of nodes) {
    if (node.local === 'dataObjectReference') {
      const ref = attrOf(node, 'dataObjectRef') ?? ''
      if (ref === '' || !declIds.dataObject.has(ref)) {
        push(
          'REFERENCE_NOT_FOUND',
          ref === '' ? 'dataObjectReference 缺少必填属性：dataObjectRef' : `引用的数据对象不存在：${ref}`,
          attrOf(node, 'id'),
          node.local,
          'dataObjectRef',
        )
      }
    }
    if (node.local === 'lane') {
      for (const ref of childrenByLocal(node, 'flowNodeRef')) {
        const targetId = ref.text.trim()
        if (targetId === '' || ids.get(targetId) === undefined) {
          push('REFERENCE_NOT_FOUND', `泳道引用的节点不存在：${targetId}`, attrOf(node, 'id'), 'lane', 'flowNodeRef')
        }
      }
    }
    if (node.local === 'participant') {
      const processRef = attrOf(node, 'processRef')
      if (processRef !== undefined && processRef !== '' && ids.get(processRef) === undefined) {
        push('REFERENCE_NOT_FOUND', `参与者引用的流程不存在：${processRef}`, attrOf(node, 'id'), 'participant', 'processRef')
      }
    }
    if (node.local === 'sequenceFlow') {
      const sourceRef = attrOf(node, 'sourceRef') ?? ''
      const targetRef = attrOf(node, 'targetRef') ?? ''
      if (!FLOW_NODES.has(ids.get(sourceRef)?.local ?? '')) {
        // 已在作用域内报错（跨作用域引用也按无效连接拒绝）
        const already = errors.some(
          (error) => error.elementId === (attrOf(node, 'id') ?? '') && error.property === 'sourceRef',
        )
        if (!already) {
          push('REFERENCE_NOT_FOUND', `顺序流起点不存在：${sourceRef}`, attrOf(node, 'id'), 'sequenceFlow', 'sourceRef')
        }
      }
      if (!FLOW_NODES.has(ids.get(targetRef)?.local ?? '')) {
        const already = errors.some(
          (error) => error.elementId === (attrOf(node, 'id') ?? '') && error.property === 'targetRef',
        )
        if (!already) {
          push('REFERENCE_NOT_FOUND', `顺序流终点不存在：${targetRef}`, attrOf(node, 'id'), 'sequenceFlow', 'targetRef')
        }
      }
    }
  }
  const truncated = errors.length >= MAX_ERRORS
  const resultValue = result(errors)
  if (truncated) {
    resultValue.errorsTruncated = true
  }
  return resultValue
}

/**
 * 合并前端结构校验与引擎预解析结论（任一不通过即不通过）。
 *
 * @param structure 前端结构校验结果。
 * @param engine 引擎预解析结果（未注入时省略）。
 * @returns 合并结果。
 */
export function mergeValidateResults(
  structure: ModelerValidateResult,
  engine?: ModelerValidateResult,
): ModelerValidateResult {
  if (engine === undefined) {
    return structure
  }
  return {
    valid: structure.valid && engine.valid,
    errors: [...structure.errors, ...engine.errors],
    source: 'engine',
  }
}

/**
 * 推进版本号（发布新版本）。
 *
 * @param version 当前版本。
 * @returns 下一版本（下界 1）。
 */
export function nextVersion(version: number): number {
  const base = Number.isFinite(version) ? Math.trunc(version) : 0
  return base < 0 ? 1 : base + 1
}

/**
 * 归一流程定义（XML 为空时回落空流程模板）。
 *
 * @param input 装载输入。
 * @returns 运行态定义。
 */
export function normalizeDefinition(input?: ModelerDefinitionInput): ModelerDefinition {
  const xml = String(input?.xml ?? '')
  return {
    definitionKey: String(input?.definitionKey ?? ''),
    name: String(input?.name ?? ''),
    version: Number.isFinite(input?.version) ? Math.trunc(input?.version as number) : 0,
    xml: xml.trim() === '' ? MODELER_BLANK_XML : xml,
    status: input?.status ?? 'draft',
  }
}

/**
 * 派生内容派生幂等键（同内容同键、内容变更换键）。
 *
 * @param definitionKey 定义标识。
 * @param version 版本号。
 * @param structure BPMN 结构。
 * @returns 幂等键（`wfd:{8 位十六进制}`）。
 */
export function deriveModelerKey(definitionKey: string, version: number, structure: BpmnStructure): string {
  const content = `${String(definitionKey ?? '')}:${version}:${structureKey(structure)}`
  return `wfd:${fnv1aHex(content)}`
}

/**
 * 从错误对象解析数值错误码。
 *
 * @param error 错误对象。
 * @returns 错误码；无则返回 `undefined`。
 */
export function resolveModelerErrorCode(error: unknown): number | undefined {
  if (typeof error !== 'object' || error === null) {
    return undefined
  }
  const code = (error as { code?: unknown }).code
  return typeof code === 'number' ? code : undefined
}

/**
 * 解析错误码定位（60006 定位元素 / 60007 定义级 / 60001 与 60010 刷新提示）。
 *
 * @param code 错误码。
 * @param structure 结构（可选，用于校正错误元素是否真实存在）。
 * @param elementId 后端给出的元素标识（可选）。
 * @returns 定位处置；未命中返回 `undefined`。
 */
export function resolveModelerErrorTarget(
  code: number | undefined,
  structure?: BpmnStructure,
  elementId?: string,
): ModelerErrorTarget | undefined {
  if (code === 60001) {
    return { code, i18nKey: 'error.60001', refresh: true }
  }
  if (code === 60006) {
    const hit =
      elementId !== undefined &&
      elementId !== '' &&
      (structure === undefined || structure.elements.some((element) => element.id === elementId))
    return hit
      ? { code, elementId, i18nKey: 'error.60006', refresh: false }
      : { code, i18nKey: 'error.60006', refresh: false }
  }
  if (code === 60007) {
    return { code, i18nKey: 'error.60007', refresh: true }
  }
  if (code === 60010) {
    return { code, i18nKey: 'error.60010', refresh: true }
  }
  return undefined
}

/** 表达式上限常量导出（供组件展示与测试）。 */
export { EXPRESSION_LIMITS as MODELER_EXPRESSION_LIMITS }

/** 声明类型选项导出（供组件渲染）。 */
export { DECLARATION_KINDS as MODELER_DECLARATION_KINDS }

/** 事件定义标签导出。 */
export { EVENT_DEF_LABELS as MODELER_EVENT_DEF_LABELS }

/**
 * 流程建模器编排契约（`@bms/core/testing`）。
 *
 * 建模器为「同一契约多实现」（PC `ui-ep` 为首个实现；移动端不提供建模，但仍保留端中立口径），
 * 各自在本套件中传入适配器跑同一套断言。契约面为**结构化接口**（非具体基类）。
 *
 * 阶段九 06_02 按「兼容扩面」登记为 v1.1：保留原六类元素值、全部既有 Props / 事件 / 插槽 /
 * 数据标记 / `bpmn` 独立分包入口；扩展全量支持元素清单、属性 schema、流程级声明、错误明细、
 * 服务任务处理器清单与表达式上下文 / 校验可选处理函数（未注入即占位、零请求、不阻断画布与保存）。
 */

import { describe, expect, it } from 'vitest'

/** 契约目标：定义（最小面）。 */
export interface ModelerContractDefinition {
  /** 定义标识。 */
  definitionKey?: string
  /** 定义名称。 */
  name?: string
  /** 版本号。 */
  version?: number
  /** BPMN XML。 */
  xml?: string
  /** 定义状态。 */
  status?: 'draft' | 'published'
}

/** 校验错误明细（最小面，兼容 02_02 元素级定位字段）。 */
export interface ModelerContractValidationError {
  /** 元素标识（可定位时给出）。 */
  elementId?: string
  /** 中文错误文案。 */
  message: string
  /** 稳定错误码（可选）。 */
  code?: string
  /** 元素类型（可选）。 */
  elementType?: string
  /** 出错属性名（可选）。 */
  property?: string
}

/** 校验结果（最小面）。 */
export interface ModelerContractValidation {
  /** 是否合法。 */
  valid: boolean
  /** 结论来源。 */
  source: string
  /** 错误清单。 */
  errors: ModelerContractValidationError[]
}

/** 服务任务处理器字段契约项（最小面）。 */
export interface ModelerContractField {
  /** 字段名。 */
  name: string
  /** 值类型。 */
  type: string
  /** 是否必填。 */
  required: boolean
  /** 字段说明。 */
  description: string
}

/** 服务任务处理器描述符（最小面）。 */
export interface ModelerContractServiceTaskHandler {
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
  inputFields: ModelerContractField[]
  /** 出参契约。 */
  outputFields: ModelerContractField[]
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

/** 表达式变量提示项（最小面）。 */
export interface ModelerContractExpressionVariable {
  /** 变量 / 字段路径。 */
  name: string
  /** 类型名。 */
  type: string
  /** 来源。 */
  source: 'context' | 'declared' | 'form'
  /** 是否只读。 */
  readonly: boolean
}

/** 表达式白名单函数项（最小面）。 */
export interface ModelerContractExpressionFunction {
  /** 函数名。 */
  name: string
  /** 可读签名。 */
  signature: string
  /** 返回类型。 */
  returnType: string
  /** 中文说明。 */
  description: string
}

/** 表达式上下文目录（最小面）。 */
export interface ModelerContractExpressionContext {
  /** 可用变量。 */
  variables: ModelerContractExpressionVariable[]
  /** 白名单函数。 */
  functions: ModelerContractExpressionFunction[]
  /** 上限摘要。 */
  limits: Record<string, number>
}

/** 表达式问题项（最小面）。 */
export interface ModelerContractExpressionIssue {
  /** 问题码。 */
  code: string
  /** 中文文案。 */
  message: string
  /** 行号（1 起）。 */
  line?: number
  /** 列号（1 起）。 */
  column?: number
  /** 字符偏移。 */
  offset?: number
  /** 长度。 */
  length?: number
  /** 相关变量 / 函数名。 */
  variable?: string
}

/** 表达式校验结果（最小面）。 */
export interface ModelerContractExpressionValidation {
  /** 是否合法。 */
  valid: boolean
  /** 表达式类型。 */
  kind: 'condition' | 'numeric' | 'script' | string
  /** 问题明细。 */
  errors: ModelerContractExpressionIssue[]
}

/** 契约处理函数集（结构化最小面；未注入的项按占位）。 */
export interface ModelerContractHandlers {
  /** 取定义。 */
  loadDefinition?: (input: { definitionKey: string; version?: number }) => Promise<ModelerContractDefinition | undefined>
  /** 保存草稿。 */
  saveDraft?: (input: { definitionKey: string; version: number; idempotencyKey: string }) => Promise<{ version?: number } | undefined>
  /** 发布版本。 */
  deploy?: (input: { definitionKey: string; version: number; idempotencyKey: string }) => Promise<{ version?: number } | undefined>
  /** 引擎预解析。 */
  validate?: (input: { xml: string }) => Promise<ModelerContractValidation | undefined>
  /** 取服务任务处理器清单（可选；未注入按占位）。 */
  loadServiceTaskHandlers?: () => Promise<ModelerContractServiceTaskHandler[] | undefined>
  /** 取表达式上下文目录（可选；未注入按占位）。 */
  loadExpressionContext?: (input: {
    xml: string
    definitionKey?: string
    version?: number
  }) => Promise<ModelerContractExpressionContext | undefined>
  /** 校验表达式（可选；未注入按占位）。 */
  validateExpression?: (input: {
    expression: string
    kind: 'condition' | 'numeric' | 'script'
    xml: string
    definitionKey?: string
    version?: number
  }) => Promise<ModelerContractExpressionValidation | undefined>
}

/** 契约面：流程建模器编排。 */
export interface ProcessModelerContractTarget {
  /** 数据通路是否就绪。 */
  readonly ready: boolean
  /** 是否降级（占位）态。 */
  readonly degraded: boolean
  /** 是否禁用（占位态强制禁用）。 */
  readonly disabled: boolean
  /** 是否只读。 */
  readonly readOnlyState: boolean
  /** 请求计数（占位期恒 0）。 */
  readonly requestCount: number
  /** 当前阶段。 */
  readonly phase: string
  /** 定义标识。 */
  readonly definitionKey: string
  /** 版本号。 */
  readonly version: number
  /** 是否有未保存变更。 */
  readonly dirty: boolean
  /** 是否可编辑。 */
  readonly canEdit: boolean
  /** 当前 XML。 */
  xml(): string
  /** 当前结构（元素 / 顺序流标识）。 */
  structure(): { elements: string[]; flows: string[] }
  /** 选中元素标识。 */
  selectedId(): string
  /** 校验结论来源。 */
  validateSource(): string | undefined
  /** 校验错误元素标识清单。 */
  errorElementIds(): string[]
  /** 错误码定位元素标识。 */
  errorTargetElement(): string | undefined
  /** 全部 60006 错误明细。 */
  errorDetails(): ModelerContractValidationError[]
  /** 全量支持元素类型清单（兼容六类基础元素值）。 */
  supportedElements(): string[]
  /** 按元素类型（含 `process`）读取属性 schema 键清单。 */
  propertyKeys(type: string): string[]
  /** 读取元素属性（用于验证属性解析与往返）。 */
  readElementProperties(elementId: string): Record<string, unknown>
  /** 当前服务任务处理器缓存状态（`idle` / `loading` / `ready` / `empty` / `error`）。 */
  serviceTaskHandlerState(): string
  /** 当前处理器键清单（缓存值）。 */
  serviceTaskHandlerKeys(): string[]
  /** 加载处理器清单（返回处理器键清单；占位 / 未注入时为 `[]` 且零请求）。 */
  loadServiceTaskHandlers(force?: boolean): Promise<string[]>
  /** 当前表达式上下文缓存状态。 */
  expressionContextState(): string
  /** 当前表达式变量路径清单（缓存值）。 */
  expressionVariableNames(): string[]
  /** 加载表达式上下文（返回变量路径清单；占位 / 未注入时为 `[]` 且零请求）。 */
  loadExpressionContext(options?: { force?: boolean }): Promise<string[]>
  /** 校验表达式（占位 / 未注入 / 失败时返回 `undefined` 且不阻断）。 */
  validateExpression(input: {
    expression: string
    kind: 'condition' | 'numeric' | 'script'
  }): Promise<ModelerContractExpressionValidation | undefined>
  /** 切换就绪态。 */
  setReady(value: boolean): void
  /** 切换只读。 */
  setReadOnly(value: boolean): void
  /** 注入权限码集合（`undefined` 表示不注入权限上下文）。 */
  setAccess(codes: readonly string[] | undefined): void
  /** 注入处理函数集。 */
  setHandlers(handlers: ModelerContractHandlers): void
  /** 装载定义。 */
  applyDefinition(input?: ModelerContractDefinition): void
  /** 取定义。 */
  load(definitionKey?: string, version?: number): Promise<boolean>
  /** 更新 XML。 */
  updateXml(xml: string): void
  /** 导入 XML（结构校验通过才生效）。 */
  importXml(xml: string): boolean
  /** 请求导入（待确认）。 */
  requestImport(xml: string): boolean
  /** 确认导入。 */
  confirmImport(): boolean
  /** 取消导入。 */
  cancelImport(): void
  /** 导出 XML。 */
  exportXml(): string
  /** 选中元素。 */
  select(elementId?: string): { id: string; type: string } | undefined
  /** 校验。 */
  validate(options?: { engine?: boolean }): Promise<ModelerContractValidation>
  /** 保存草稿。 */
  saveDraft(): Promise<unknown>
  /** 发布版本。 */
  deploy(): Promise<unknown>
  /** 重试失败提交。 */
  retry(): Promise<unknown>
  /** 幂等键。 */
  idempotencyKey(kind: 'draft' | 'deploy'): string
  /** 撤销未保存变更。 */
  discard(): void
}

/** 契约目标约定：最小合法流程（开始 → 用户任务 → 结束，含规范 XML 契约属性）。 */
const VALID_XML = [
  '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" xmlns:bms="http://bms.local/schema/bpmn">',
  '  <bpmn:process id="Process_1" isExecutable="true">',
  '    <bpmn:startEvent id="s1" name="发起" />',
  '    <bpmn:userTask id="t1" name="审批" bms:assigneeSource="subject-chain" bms:assigneeValue="dept-manager" bms:multiRule="all" />',
  '    <bpmn:endEvent id="e1" name="结束" />',
  '    <bpmn:sequenceFlow id="f1" sourceRef="s1" targetRef="t1" />',
  '    <bpmn:sequenceFlow id="f2" sourceRef="t1" targetRef="e1" />',
  '  </bpmn:process>',
  '</bpmn:definitions>',
].join('\n')

/** 契约目标约定：高级元素合法流程（事件 / 服务任务 / 脚本任务 / 条件与默认流 / 数据对象 / 变量声明）。 */
const ADVANCED_XML = [
  '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" xmlns:bms="http://bms.local/schema/bpmn" id="Definitions_adv" targetNamespace="http://bms.local/bpmn">',
  '  <bpmn:message id="msg1" name="审批消息" />',
  '  <bpmn:signal id="sig1" name="撤回信号" />',
  '  <bpmn:process id="Process_advanced" isExecutable="true" bms:variables="{&quot;amount&quot;:&quot;number&quot;,&quot;vip&quot;:&quot;boolean&quot;,&quot;level&quot;:&quot;string&quot;}">',
  '    <bpmn:dataObject id="data1" name="申请单" />',
  '    <bpmn:dataObjectReference id="dataRef1" name="申请单引用" dataObjectRef="data1" />',
  '    <bpmn:startEvent id="s1" name="发起" />',
  '    <bpmn:userTask id="t1" name="主管审批" bms:assigneeSource="subject-chain" bms:assigneeValue="role:manager" bms:multiRule="all" bms:formFields="{&quot;amount&quot;:&quot;editable&quot;}" />',
  '    <bpmn:exclusiveGateway id="gw1" name="金额分支" default="f5" />',
  '    <bpmn:serviceTask id="svc1" name="同步结果" bms:handlerKey="platform.echo" bms:inputMapping="{&quot;value&quot;:{&quot;$var&quot;:&quot;amount&quot;}}" bms:outputMapping="{&quot;echo&quot;:&quot;sync_result&quot;}" />',
  '    <bpmn:scriptTask id="sc1" name="计算等级" scriptFormat="bms_expression"><bpmn:script>level = str(amount)</bpmn:script></bpmn:scriptTask>',
  '    <bpmn:endEvent id="e1" name="结束" />',
  '    <bpmn:sequenceFlow id="f1" sourceRef="s1" targetRef="t1" />',
  '    <bpmn:sequenceFlow id="f2" sourceRef="t1" targetRef="gw1" />',
  '    <bpmn:sequenceFlow id="f3" sourceRef="gw1" targetRef="svc1"><bpmn:conditionExpression>amount &gt; 0</bpmn:conditionExpression></bpmn:sequenceFlow>',
  '    <bpmn:sequenceFlow id="f4" sourceRef="gw1" targetRef="sc1"><bpmn:conditionExpression>vip == True</bpmn:conditionExpression></bpmn:sequenceFlow>',
  '    <bpmn:sequenceFlow id="f5" sourceRef="gw1" targetRef="e1" />',
  '    <bpmn:sequenceFlow id="f6" sourceRef="svc1" targetRef="e1" />',
  '    <bpmn:sequenceFlow id="f7" sourceRef="sc1" targetRef="e1" />',
  '  </bpmn:process>',
  '</bpmn:definitions>',
].join('\n')

/** 契约目标约定：缺结束事件的非法流程。 */
const INVALID_XML = [
  '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" xmlns:bms="http://bms.local/schema/bpmn">',
  '  <bpmn:process id="Process_1" isExecutable="true">',
  '    <bpmn:startEvent id="s1" />',
  '    <bpmn:userTask id="t1" name="审批" bms:assigneeSource="subject-chain" bms:assigneeValue="dept-manager" bms:multiRule="all" />',
  '    <bpmn:sequenceFlow id="f1" sourceRef="s1" targetRef="t1" />',
  '  </bpmn:process>',
  '</bpmn:definitions>',
].join('\n')

/** 契约目标约定：含 DMN 决策任务的非法流程。 */
const DMN_XML = ADVANCED_XML.replace(
  '    <bpmn:endEvent id="e1" name="结束" />',
  '    <bpmn:businessRuleTask id="dmn1" name="决策任务" />\n    <bpmn:endEvent id="e1" name="结束" />',
)

/** 契约目标约定：服务任务处理器清单夹具。 */
const ECHO_HANDLER: ModelerContractServiceTaskHandler = {
  handlerKey: 'platform.echo',
  name: '回显处理器',
  description: '将入参 value 原样回显到出参 echo',
  implementation: 'in_process',
  inputFields: [{ name: 'value', type: 'any', required: false, description: '任意 JSON 值' }],
  outputFields: [{ name: 'echo', type: 'any', required: true, description: '回显值' }],
  timeoutSeconds: 5,
  errorPolicy: 'fail',
  maxRetries: 0,
  retryBackoffSeconds: 0,
  rateLimitPerMinute: 0,
  sensitiveInputFields: [],
}

/** 契约目标约定：表达式上下文夹具。 */
const EXPRESSION_CONTEXT: ModelerContractExpressionContext = {
  variables: [
    { name: 'amount', type: 'number', source: 'declared', readonly: false },
    { name: 'form.amount', type: 'any', source: 'form', readonly: true },
  ],
  functions: [{ name: 'str', signature: 'str(x: any) -> string', returnType: 'string', description: '转为文本' }],
  limits: {
    maxExpressionLength: 2000,
    maxScriptLength: 8000,
    maxScriptStatements: 50,
    maxAstNodes: 200,
    maxNestingDepth: 16,
    maxEvaluationSteps: 1000,
    maxEvaluationTimeoutSeconds: 0.5,
    maxVariablesJsonLength: 4000,
  },
}

/**
 * 流程建模器契约（`BaseProcessModeler` / `useBaseProcessModeler` 投影；`08-8-2` 首次落地，`06_02` 兼容扩面 v1.1）。
 *
 * 目标约定：定义 `leave`（`version = 2`，合法最小流程）；引擎预解析处理函数初始未注入；
 * 权限上下文含 `wf:define`。
 *
 * @param name 契约名。
 * @param create 目标工厂。
 */
export function describeProcessModelerContract(name: string, create: () => ProcessModelerContractTarget): void {
  /** 构造「已就绪且已装载」的目标。 */
  const readyTarget = (handlers: ModelerContractHandlers = {}): ProcessModelerContractTarget => {
    const target = create()
    target.setHandlers(handlers)
    target.setReady(true)
    target.applyDefinition({ definitionKey: 'leave', name: '请假流程', version: 2, xml: VALID_XML })
    return target
  }

  describe(name, () => {
    it('未就绪时降级且禁用，不产生请求', async () => {
      const target = create()
      target.setHandlers({ loadDefinition: async () => ({ definitionKey: 'leave', xml: VALID_XML }) })
      expect(target.ready).toBe(false)
      expect(target.degraded).toBe(true)
      expect(target.disabled).toBe(true)
      await target.load('leave')
      expect(target.requestCount).toBe(0)
    })

    it('就绪但未注入处理函数时不产生请求、不再降级', async () => {
      const target = create()
      target.setReady(true)
      await target.load('leave')
      expect(target.requestCount).toBe(0)
      expect(target.degraded).toBe(false)
    })

    it('装载定义：XML 为空回落模板、初始不脏', () => {
      const target = create()
      target.setReady(true)
      target.applyDefinition({ definitionKey: 'x' })
      expect(target.xml()).not.toBe('')
      expect(target.dirty).toBe(false)
      expect(target.version).toBe(0)
    })

    it('取定义并装载（结构可读、基线不脏）', async () => {
      const target = create()
      target.setHandlers({ loadDefinition: async () => ({ definitionKey: 'leave', name: '请假流程', version: 2, xml: VALID_XML }) })
      target.setReady(true)
      await expect(target.load('leave')).resolves.toBe(true)
      expect(target.requestCount).toBe(1)
      expect(target.definitionKey).toBe('leave')
      expect(target.version).toBe(2)
      expect(target.dirty).toBe(false)
      expect(target.structure().elements).toEqual(['e1', 's1', 't1'])
      expect(target.structure().flows).toEqual(['f1', 'f2'])
    })

    it('updateXml 置脏，discard 回滚清脏', () => {
      const target = readyTarget()
      expect(target.dirty).toBe(false)
      target.updateXml(VALID_XML.replace('name="审批"', 'name="复核"'))
      expect(target.dirty).toBe(true)
      target.discard()
      expect(target.dirty).toBe(false)
    })

    it('结构校验：缺结束事件等错误可定位', () => {
      const target = readyTarget()
      expect(target.importXml(INVALID_XML)).toBe(false)
      expect(target.xml()).toBe(VALID_XML)
      expect(target.errorElementIds()).toContain('t1')
    })

    it('导入覆盖两段式：请求后待确认，确认生效、取消保持原画布', () => {
      const target = readyTarget()
      target.setAccess(['wf:define'])
      const next = VALID_XML.replace('name="审批"', 'name="复核"')
      expect(target.requestImport(next)).toBe(true)
      target.cancelImport()
      expect(target.confirmImport()).toBe(false)
      expect(target.xml()).toBe(VALID_XML)

      expect(target.requestImport(next)).toBe(true)
      expect(target.confirmImport()).toBe(true)
      expect(target.xml()).toContain('复核')
    })

    it('XML 往返语义等价（导入后导出结构等价）', () => {
      const target = readyTarget()
      const reformatted = VALID_XML.replace(/\n\s*/g, '\n    ')
      expect(target.importXml(reformatted)).toBe(true)
      expect(target.structure()).toEqual({ elements: ['e1', 's1', 't1'], flows: ['f1', 'f2'] })
    })

    it('校验合并：引擎段未注入时来源为 structure，注入后为 engine', async () => {
      const structureOnly = readyTarget()
      await structureOnly.validate()
      expect(structureOnly.validateSource()).toBe('structure')

      const withEngine = readyTarget({
        validate: async () => ({ valid: true, source: 'engine', errors: [] }),
      })
      await withEngine.validate()
      expect(withEngine.validateSource()).toBe('engine')
      expect(withEngine.errorElementIds()).toEqual([])

      const engineFail = readyTarget({
        validate: async () => ({ valid: false, source: 'engine', errors: [{ elementId: 't1', message: '引擎不可解析' }] }),
      })
      await engineFail.validate()
      expect(engineFail.validateSource()).toBe('engine')
      expect(engineFail.errorElementIds()).toContain('t1')
    })

    it('select 命中与清空', () => {
      const target = readyTarget()
      expect(target.select('t1')).toEqual({ id: 't1', type: 'userTask' })
      expect(target.selectedId()).toBe('t1')
      expect(target.select(undefined)).toBeUndefined()
      expect(target.selectedId()).toBe('')
    })

    it('保存草稿与发布：幂等键同内容同键、内容变更换键', async () => {
      const keys: string[] = []
      const target = readyTarget({
        saveDraft: async (input) => {
          keys.push(input.idempotencyKey)
          return { version: input.version }
        },
      })
      target.setAccess(['wf:define'])
      await target.saveDraft()
      await target.saveDraft()
      expect(keys).toHaveLength(2)
      expect(keys[0]).toBe(keys[1])

      target.updateXml(VALID_XML.replace('name="审批"', 'name="复核"'))
      expect(target.idempotencyKey('draft')).not.toBe(keys[1])
    })

    it('发布成功推进版本并清脏', async () => {
      const target = readyTarget({ deploy: async () => ({ version: 3 }) })
      target.setAccess(['wf:define'])
      target.updateXml(VALID_XML.replace('name="审批"', 'name="复核"'))
      expect(target.dirty).toBe(true)
      await target.deploy()
      expect(target.version).toBe(3)
      expect(target.dirty).toBe(false)
      expect(target.phase).toBe('done')
    })

    it('未注入保存处理时不请求且保留本地变更', async () => {
      const target = readyTarget({})
      target.setAccess(['wf:define'])
      target.updateXml(VALID_XML.replace('name="审批"', 'name="复核"'))
      const before = target.requestCount
      await expect(target.saveDraft()).resolves.toBeUndefined()
      expect(target.requestCount).toBe(before)
      expect(target.dirty).toBe(true)
    })

    it('校验不通过时保存与发布被阻断且不请求', async () => {
      const target = readyTarget({ saveDraft: async () => ({ version: 1 }), deploy: async () => ({ version: 3 }) })
      target.setAccess(['wf:define'])
      target.updateXml(INVALID_XML)
      const before = target.requestCount
      await expect(target.saveDraft()).resolves.toBeUndefined()
      await expect(target.deploy()).resolves.toBeUndefined()
      expect(target.requestCount).toBe(before)
    })

    it('只读态不可编辑 / 保存 / 发布，导出仍可用', async () => {
      const target = readyTarget({ saveDraft: async () => ({ version: 1 }) })
      target.setAccess(['wf:define'])
      target.setReadOnly(true)
      expect(target.canEdit).toBe(false)
      await expect(target.saveDraft()).resolves.toBeUndefined()
      expect(target.exportXml()).toBe(VALID_XML)
      expect(target.requestImport(VALID_XML)).toBe(false)
    })

    it('无权（缺 wf:define）不可编辑', () => {
      const target = readyTarget()
      target.setAccess([])
      expect(target.canEdit).toBe(false)
      target.setAccess(['wf:define'])
      expect(target.canEdit).toBe(true)
    })

    it('错误码 60006 定位元素 / 60007 定义级提示与重试', async () => {
      let attempt = 0
      const target = readyTarget({
        deploy: async () => {
          attempt += 1
          if (attempt === 1) {
            throw Object.assign(new Error('BPMN 非法'), { code: 60006, elementId: 't1' })
          }
          return { version: 3 }
        },
      })
      target.setAccess(['wf:define'])
      await target.deploy()
      expect(target.phase).toBe('failed')
      expect(target.errorTargetElement()).toBe('t1')
      await expect(target.retry()).resolves.toEqual({ version: 3 })
      expect(target.phase).toBe('done')
    })

    it('进行中重复提交不动作', async () => {
      let release: () => void = () => {}
      const gate = new Promise<void>((resolve) => {
        release = resolve
      })
      let calls = 0
      const target = readyTarget({
        saveDraft: async () => {
          calls += 1
          await gate
          return { version: 2 }
        },
      })
      target.setAccess(['wf:define'])
      const pending = target.saveDraft()
      await expect(target.saveDraft()).resolves.toBeUndefined()
      release()
      await pending
      expect(calls).toBe(1)
    })

    it('全量支持元素清单与属性 schema（含流程级属性）可读', () => {
      const target = readyTarget()
      expect(target.supportedElements()).toEqual(
        expect.arrayContaining([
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
          'dataObjectReference',
          'participant',
          'lane',
          'sequenceFlow',
        ]),
      )
      expect(target.propertyKeys('userTask')).toEqual(
        expect.arrayContaining([
          'name',
          'assigneeSource',
          'assigneeValue',
          'multiRule',
          'timeoutValue',
          'timeoutUnit',
          'notify',
          'nameI18n',
          'formFields',
          'loopType',
        ]),
      )
      expect(target.propertyKeys('serviceTask')).toEqual(
        expect.arrayContaining(['name', 'handlerKey', 'inputMapping', 'outputMapping', 'loopType']),
      )
      expect(target.propertyKeys('scriptTask')).toEqual(expect.arrayContaining(['name', 'script', 'scriptFormat', 'loopType']))
      expect(target.propertyKeys('startEvent')).toEqual(expect.arrayContaining(['name', 'eventDefinition']))
      expect(target.propertyKeys('boundaryEvent')).toEqual(
        expect.arrayContaining(['name', 'eventDefinition', 'cancelActivity', 'attachedToRef']),
      )
      expect(target.propertyKeys('sequenceFlow')).toEqual(expect.arrayContaining(['name', 'condition', 'defaultFlow']))
      expect(target.propertyKeys('process')).toEqual(expect.arrayContaining(['definitionKey', 'name', 'variables', 'declarations']))
    })

    it('高级元素 XML 结构提取与校验通过，属性解析齐全', async () => {
      const target = readyTarget({
        loadServiceTaskHandlers: async () => [ECHO_HANDLER],
        loadExpressionContext: async () => EXPRESSION_CONTEXT,
      })
      target.setAccess(['wf:define'])
      await expect(target.loadServiceTaskHandlers()).resolves.toEqual(['platform.echo'])
      target.updateXml(ADVANCED_XML)
      const structure = target.structure()
      expect(structure.elements).toEqual(expect.arrayContaining(['s1', 't1', 'gw1', 'svc1', 'sc1', 'e1']))
      expect(structure.flows).toEqual(expect.arrayContaining(['f1', 'f2', 'f3', 'f4', 'f5', 'f6', 'f7']))
      const result = await target.validate({ engine: false })
      expect(result).toMatchObject({ valid: true, errors: [] })
      expect(target.readElementProperties('t1')).toMatchObject({
        name: '主管审批',
        assigneeSource: 'subject-chain',
        assigneeValue: 'role:manager',
        multiRule: 'all',
      })
      expect(target.readElementProperties('svc1')).toMatchObject({
        handlerKey: 'platform.echo',
        inputMapping: '{"value":{"$var":"amount"}}',
        outputMapping: '{"echo":"sync_result"}',
      })
      expect(target.readElementProperties('sc1')).toMatchObject({
        script: 'level = str(amount)',
        scriptFormat: 'bms_expression',
      })
      expect(target.readElementProperties('gw1')).toMatchObject({ defaultFlowId: 'f5' })
      expect(target.readElementProperties('f3')).toMatchObject({ condition: 'amount > 0' })
    })

    it('DMN 拒绝：导入不生效，校验返回 DMN_UNSUPPORTED 并定位元素', async () => {
      const target = readyTarget()
      target.setAccess(['wf:define'])
      expect(target.importXml(DMN_XML)).toBe(false)
      expect(target.xml()).toBe(VALID_XML)
      target.updateXml(DMN_XML)
      const result = await target.validate({ engine: false })
      expect(result.valid).toBe(false)
      expect(result.errors).toEqual(
        expect.arrayContaining([expect.objectContaining({ code: 'DMN_UNSUPPORTED', elementId: 'dmn1' })]),
      )
    })

    it('服务任务处理器清单：懒加载 / 缓存 / 强制刷新 / 占位零请求 / 失败降级', async () => {
      let calls = 0
      const target = readyTarget({
        loadServiceTaskHandlers: async () => {
          calls += 1
          return [ECHO_HANDLER]
        },
      })
      await expect(target.loadServiceTaskHandlers()).resolves.toEqual(['platform.echo'])
      expect(target.serviceTaskHandlerState()).toBe('ready')
      expect(target.serviceTaskHandlerKeys()).toEqual(['platform.echo'])
      await expect(target.loadServiceTaskHandlers()).resolves.toEqual(['platform.echo'])
      expect(calls).toBe(1)
      await expect(target.loadServiceTaskHandlers(true)).resolves.toEqual(['platform.echo'])
      expect(calls).toBe(2)

      const placeholder = create()
      placeholder.setHandlers({ loadServiceTaskHandlers: async () => [ECHO_HANDLER] })
      await expect(placeholder.loadServiceTaskHandlers()).resolves.toEqual([])
      expect(placeholder.requestCount).toBe(0)

      const failed = readyTarget({
        loadServiceTaskHandlers: async () => {
          throw new Error('offline')
        },
      })
      await expect(failed.loadServiceTaskHandlers()).resolves.toEqual([])
      expect(failed.serviceTaskHandlerState()).toBe('error')
      expect(failed.serviceTaskHandlerKeys()).toEqual([])
    })

    it('表达式上下文与校验：按需加载 / 缓存 / 变更后重新加载 / 占位与失败降级', async () => {
      let contextCalls = 0
      let validateCalls = 0
      let lastValidateInput: { xml: string; expression: string; kind: string } | undefined
      const target = readyTarget({
        loadExpressionContext: async () => {
          contextCalls += 1
          return EXPRESSION_CONTEXT
        },
        validateExpression: async (input) => {
          validateCalls += 1
          lastValidateInput = { xml: input.xml, expression: input.expression, kind: input.kind }
          return input.expression === 'bad'
            ? {
                valid: false,
                kind: input.kind,
                errors: [{ code: 'EXPRESSION_UNKNOWN_VARIABLE', message: '表达式引用了未声明的变量：bad', variable: 'bad' }],
              }
            : { valid: true, kind: input.kind, errors: [] }
        },
      })
      target.setAccess(['wf:define'])
      target.updateXml(ADVANCED_XML)
      await expect(target.loadExpressionContext()).resolves.toEqual(['amount', 'form.amount'])
      expect(target.expressionContextState()).toBe('ready')
      expect(target.expressionVariableNames()).toEqual(['amount', 'form.amount'])
      await target.loadExpressionContext()
      expect(contextCalls).toBe(1)
      target.updateXml(ADVANCED_XML.replace('主管审批', '复核审批'))
      await target.loadExpressionContext()
      expect(contextCalls).toBe(2)
      await target.loadExpressionContext({ force: true })
      expect(contextCalls).toBe(3)

      await expect(target.validateExpression({ expression: 'amount > 0', kind: 'condition' })).resolves.toMatchObject({
        valid: true,
        kind: 'condition',
        errors: [],
      })
      expect(validateCalls).toBe(1)
      expect(lastValidateInput).toMatchObject({ expression: 'amount > 0', kind: 'condition' })
      expect(lastValidateInput?.xml).toContain('Process_advanced')
      await expect(target.validateExpression({ expression: 'bad', kind: 'condition' })).resolves.toMatchObject({
        valid: false,
        errors: [expect.objectContaining({ code: 'EXPRESSION_UNKNOWN_VARIABLE', variable: 'bad' })],
      })

      const placeholder = create()
      placeholder.setHandlers({
        loadExpressionContext: async () => EXPRESSION_CONTEXT,
        validateExpression: async () => ({ valid: true, kind: 'condition', errors: [] }),
      })
      await expect(placeholder.loadExpressionContext()).resolves.toEqual([])
      await expect(placeholder.validateExpression({ expression: 'amount > 0', kind: 'condition' })).resolves.toBeUndefined()
      expect(placeholder.requestCount).toBe(0)

      const failed = readyTarget({
        loadExpressionContext: async () => {
          throw new Error('offline')
        },
        validateExpression: async () => {
          throw new Error('offline')
        },
      })
      await expect(failed.loadExpressionContext()).resolves.toEqual([])
      expect(failed.expressionContextState()).toBe('error')
      await expect(failed.validateExpression({ expression: 'amount > 0', kind: 'condition' })).resolves.toBeUndefined()
    })

    it('60006 全部错误明细透出到 errorDetails', async () => {
      const target = readyTarget({
        deploy: async () => {
          throw Object.assign(new Error('BPMN 校验未通过'), {
            code: 60006,
            elementId: 't1',
            errors: [
              {
                code: 'MISSING_REQUIRED_ATTRIBUTE',
                message: '用户任务缺少必填属性：审批人来源',
                elementId: 't1',
                elementType: 'userTask',
                property: 'bms:assigneeSource',
              },
              {
                code: 'SERVICE_HANDLER_UNREGISTERED',
                message: '服务任务处理器未登记：unknown.handler',
                elementId: 'svc1',
                elementType: 'serviceTask',
                property: 'bms:handlerKey',
              },
            ],
          })
        },
      })
      target.setAccess(['wf:define'])
      await target.deploy()
      expect(target.phase).toBe('failed')
      expect(target.errorTargetElement()).toBe('t1')
      expect(target.errorDetails()).toEqual(
        expect.arrayContaining([
          expect.objectContaining({
            code: 'MISSING_REQUIRED_ATTRIBUTE',
            elementId: 't1',
            elementType: 'userTask',
            property: 'bms:assigneeSource',
          }),
          expect.objectContaining({
            code: 'SERVICE_HANDLER_UNREGISTERED',
            elementId: 'svc1',
            elementType: 'serviceTask',
            property: 'bms:handlerKey',
          }),
        ]),
      )
    })
  })
}

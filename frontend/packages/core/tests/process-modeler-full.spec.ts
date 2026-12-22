// kiwi_id: 3610
/** 流程建模器全量元素扩展用例（06_02）：全量支持清单 / 零依赖结构与属性 / 前端全量校验 / 能力基类扩展数据通路。 */

import { describe, expect, it } from 'vitest'

import {
  BaseAccess,
  BaseNotice,
  BaseProcessModeler,
  MODELER_BLANK_XML,
  MODELER_ELEMENTS,
  MODELER_PALETTE_GROUPS,
  isSubsetElement,
  isSupportedElement,
  propertiesFor,
  readElementProperties,
  readProcessProperties,
  validateBpmnStructure,
  validateProperties,
  type ModelerDeclaration,
  type ModelerExpressionContext,
  type ModelerJobs,
  type ModelerServiceTaskHandler,
} from '../src'

/** 具体流程建模编排件（可实例化）。 */
class ProcessModelerState extends BaseProcessModeler {}

/** 权限上下文。 */
class DemoAccess extends BaseAccess {}

/** 高级元素合法流程。 */
const ADVANCED_XML = [
  '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" xmlns:bms="http://bms.local/schema/bpmn" id="Definitions_adv" targetNamespace="http://bms.local/bpmn">',
  '  <bpmn:message id="msg1" name="审批消息" />',
  '  <bpmn:signal id="sig1" name="撤回信号" />',
  '  <bpmn:error id="err1" name="驳回错误" />',
  '  <bpmn:escalation id="esc1" name="升级" />',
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

/** 处理器夹具。 */
const ECHO_HANDLER: ModelerServiceTaskHandler = {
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

/** 上下文夹具。 */
const CONTEXT: ModelerExpressionContext = {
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

/** 构造就绪建模器。 */
function readyModeler(jobs: ModelerJobs = {}): BaseProcessModeler {
  const modeler = new ProcessModelerState()
  modeler.setJobs(jobs)
  modeler.setReady(true)
  modeler.applyDefinition({ definitionKey: 'leave', name: '请假流程', version: 2, xml: ADVANCED_XML })
  modeler.setAccess(new DemoAccess())
  modeler.access?.setCodes(['wf:define'])
  return modeler
}

describe('全量支持清单与分类', () => {
  it('保留原六类子集并扩展全量清单与调板分组', () => {
    expect(MODELER_ELEMENTS).toHaveLength(24)
    expect(MODELER_ELEMENTS).toEqual(
      expect.arrayContaining([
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
      ]),
    )
    expect(MODELER_PALETTE_GROUPS.map((group) => group.key)).toEqual([
      'event',
      'task',
      'gateway',
      'subprocess',
      'data',
      'flow',
    ])
    expect(MODELER_PALETTE_GROUPS.flatMap((group) => group.items)).toHaveLength(24)
    expect(isSubsetElement('userTask')).toBe(true)
    expect(isSubsetElement('serviceTask')).toBe(false)
    expect(isSupportedElement('serviceTask')).toBe(true)
    expect(isSupportedElement('businessRuleTask')).toBe(false)
  })

  it('空白模板为规范 XML 且结构校验通过', () => {
    const result = validateBpmnStructure(MODELER_BLANK_XML)
    expect(result).toMatchObject({ valid: true, errors: [] })
  })

  it('属性 schema 覆盖全量类型与流程级属性', () => {
    expect(propertiesFor('userTask').map((item) => item.key)).toEqual(
      expect.arrayContaining([
        'name',
        'documentation',
        'assigneeSource',
        'assigneeValue',
        'multiRule',
        'timeoutValue',
        'timeoutUnit',
        'notify',
        'nameI18n',
        'formFields',
        'loopType',
        'loopMaximum',
        'testBefore',
        'loopCondition',
        'loopCardinality',
        'loopDataInputRef',
        'completionCondition',
      ]),
    )
    expect(propertiesFor('serviceTask').map((item) => item.key)).toEqual(
      expect.arrayContaining(['name', 'handlerKey', 'inputMapping', 'outputMapping', 'loopType']),
    )
    expect(propertiesFor('scriptTask').map((item) => item.key)).toEqual(
      expect.arrayContaining(['name', 'script', 'scriptFormat', 'loopType']),
    )
    expect(propertiesFor('startEvent').map((item) => item.key)).toEqual(
      expect.arrayContaining(['name', 'eventDefinition', 'timerType', 'timerValue', 'messageRef', 'condition']),
    )
    expect(propertiesFor('boundaryEvent').map((item) => item.key)).toEqual(
      expect.arrayContaining(['name', 'eventDefinition', 'cancelActivity', 'attachedToRef']),
    )
    expect(propertiesFor('sequenceFlow').map((item) => item.key)).toEqual(
      expect.arrayContaining(['name', 'condition', 'defaultFlow']),
    )
    expect(propertiesFor('exclusiveGateway').map((item) => item.key)).toContain('defaultFlowId')
    expect(propertiesFor('callActivity').map((item) => item.key)).toContain('calledElement')
    expect(propertiesFor('adHocSubProcess').map((item) => item.key)).toEqual(
      expect.arrayContaining(['completionCondition', 'cancelRemainingInstances']),
    )
    expect(propertiesFor('subProcess').map((item) => item.key)).toContain('triggeredByEvent')
    expect(propertiesFor('dataObjectReference').map((item) => item.key)).toContain('dataObjectRef')
    expect(propertiesFor('participant').map((item) => item.key)).toContain('processRef')
    expect(propertiesFor('lane').map((item) => item.key)).toContain('flowNodeRefs')
    expect(propertiesFor('process').map((item) => item.key)).toEqual(
      expect.arrayContaining(['definitionKey', 'name', 'variables', 'declarations']),
    )
    expect(propertiesFor(undefined)).toEqual([])
    expect(propertiesFor('businessRuleTask' as never)).toEqual([])
  })
})

describe('高级结构与属性读取 / 校验', () => {
  it('提取全量高级元素、流、声明与流程级属性，属性读取齐全', () => {
    const result = validateBpmnStructure(ADVANCED_XML, { handlers: [ECHO_HANDLER] })
    expect(result).toMatchObject({ valid: true, errors: [] })
    const processProps = readProcessProperties(ADVANCED_XML)
    expect(processProps.variables).toContain('amount')
    expect(processProps.declarations).toEqual(
      expect.arrayContaining([
        expect.objectContaining({ kind: 'message', id: 'msg1', name: '审批消息' }),
        expect.objectContaining({ kind: 'dataObject', id: 'data1', name: '申请单' }),
      ]),
    )
    expect(readElementProperties(ADVANCED_XML, 't1')).toMatchObject({
      name: '主管审批',
      assigneeSource: 'subject-chain',
      assigneeValue: 'role:manager',
      multiRule: 'all',
      formFields: '{"amount":"editable"}',
      loopType: 'none',
    })
    expect(readElementProperties(ADVANCED_XML, 'svc1')).toMatchObject({
      handlerKey: 'platform.echo',
      inputMapping: '{"value":{"$var":"amount"}}',
      outputMapping: '{"echo":"sync_result"}',
      loopType: 'none',
    })
    expect(readElementProperties(ADVANCED_XML, 'sc1')).toMatchObject({
      script: 'level = str(amount)',
      scriptFormat: 'bms_expression',
      loopType: 'none',
    })
    expect(readElementProperties(ADVANCED_XML, 'gw1')).toMatchObject({ defaultFlowId: 'f5' })
    expect(readElementProperties(ADVANCED_XML, 'f3')).toMatchObject({ condition: 'amount > 0' })
    expect(readElementProperties(ADVANCED_XML, 'f5')).toMatchObject({ defaultFlow: true })
    expect(readElementProperties(ADVANCED_XML, 'dataRef1')).toMatchObject({ dataObjectRef: 'data1' })
    expect(readElementProperties(ADVANCED_XML, 'absent')).toEqual({})
    expect(readElementProperties('not xml <', 't1')).toEqual({})
  })

  it('读取循环 / 多实例 / 事件 / 子流程 / 泳道 / 参与者属性', () => {
    const xml = [
      '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" xmlns:bms="http://bms.local/schema/bpmn">',
      '  <bpmn:message id="m1" name="消息" />',
      '  <bpmn:process id="P" name="流程" isExecutable="true">',
      '    <bpmn:startEvent id="s" name="发起"><bpmn:timerEventDefinition><bpmn:timeCycle>R3/PT1H</bpmn:timeCycle></bpmn:timerEventDefinition></bpmn:startEvent>',
      '    <bpmn:userTask id="u" name="审批" bms:assigneeSource="user" bms:assigneeValue="1" bms:multiRule="any">',
      '      <bpmn:standardLoopCharacteristics loopMaximum="3" testBefore="true"><bpmn:loopCondition>amount &gt; 0</bpmn:loopCondition></bpmn:standardLoopCharacteristics>',
      '    </bpmn:userTask>',
      '    <bpmn:task id="t" name="集合"><bpmn:multiInstanceLoopCharacteristics isSequential="true"><bpmn:loopCardinality>2</bpmn:loopCardinality><bpmn:completionCondition>amount &gt; 1</bpmn:completionCondition></bpmn:multiInstanceLoopCharacteristics></bpmn:task>',
      '    <bpmn:boundaryEvent id="b" attachedToRef="u" cancelActivity="false"><bpmn:messageEventDefinition messageRef="m1" /></bpmn:boundaryEvent>',
      '    <bpmn:intermediateCatchEvent id="ic" name="条件"><bpmn:conditionalEventDefinition><bpmn:condition>amount &gt; 1</bpmn:condition></bpmn:conditionalEventDefinition></bpmn:intermediateCatchEvent>',
      '    <bpmn:sendTask id="send" name="发送" messageRef="m1" />',
      '    <bpmn:subProcess id="sub" name="子流程" triggeredByEvent="false"><bpmn:startEvent id="s2" /><bpmn:endEvent id="e2" /></bpmn:subProcess>',
      '    <bpmn:adHocSubProcess id="adhoc" name="特化"><bpmn:completionCondition>amount &gt; 2</bpmn:completionCondition></bpmn:adHocSubProcess>',
      '    <bpmn:callActivity id="call" name="调用" calledElement="P2" />',
      '    <bpmn:participant id="part" name="参与者" processRef="P" />',
      '    <bpmn:lane id="lane1" name="泳道"><bpmn:flowNodeRef>u</bpmn:flowNodeRef></bpmn:lane>',
      '    <bpmn:endEvent id="e" name="结束" />',
      '  </bpmn:process>',
      '  <bpmn:process id="P2" isExecutable="true"><bpmn:startEvent id="s3" /><bpmn:endEvent id="e3" /></bpmn:process>',
      '</bpmn:definitions>',
    ].join('\n')
    expect(readProcessProperties(xml)).toMatchObject({ name: '流程' })
    expect(readElementProperties(xml, 's')).toMatchObject({
      eventDefinition: 'timerEventDefinition',
      timerType: 'timeCycle',
      timerValue: 'R3/PT1H',
    })
    expect(readElementProperties(xml, 'u')).toMatchObject({
      loopType: 'standard',
      loopMaximum: 3,
      testBefore: true,
      loopCondition: 'amount > 0',
    })
    expect(readElementProperties(xml, 't')).toMatchObject({
      loopType: 'sequential',
      loopCardinality: '2',
      completionCondition: 'amount > 1',
    })
    expect(readElementProperties(xml, 'b')).toMatchObject({
      eventDefinition: 'messageEventDefinition',
      messageRef: 'm1',
      cancelActivity: false,
      attachedToRef: 'u',
    })
    expect(readElementProperties(xml, 'ic')).toMatchObject({
      eventDefinition: 'conditionalEventDefinition',
      condition: 'amount > 1',
    })
    expect(readElementProperties(xml, 'send')).toMatchObject({ messageRef: 'm1' })
    expect(readElementProperties(xml, 'sub')).toMatchObject({ triggeredByEvent: false })
    expect(readElementProperties(xml, 'adhoc')).toMatchObject({ completionCondition: 'amount > 2' })
    expect(readElementProperties(xml, 'call')).toMatchObject({ calledElement: 'P2' })
    expect(readElementProperties(xml, 'part')).toMatchObject({ processRef: 'P' })
    expect(readElementProperties(xml, 'lane1')).toMatchObject({ flowNodeRefs: 'u' })
  })

  it('属性校验：流程级 / 循环 / 事件 / 服务 / 脚本 / 子流程 / 调用 / 数据对象', () => {
    expect(validateProperties('process', { variables: '{bad', declarations: [{ kind: 'message', id: '', name: '' }] }).valid).toBe(false)
    expect(
      validateProperties('process', {
        variables: '{"amount":"number"}',
        declarations: [{ kind: 'message', id: 'm1', name: '消息' }],
      }).valid,
    ).toBe(true)
    expect(
      validateProperties('process', {
        variables: '{"amount":"number"}',
        declarations: [
          { kind: 'message', id: 'm1', name: '消息' },
          { kind: 'message', id: 'm1', name: '重复' },
        ],
      }).valid,
    ).toBe(false)
    expect(validateProperties('process', { variables: '[]', declarations: [] }).valid).toBe(false)
    expect(validateProperties('process', { variables: '{bad', declarations: [] }).valid).toBe(false)

    expect(validateProperties('userTask', { name: '审批', assigneeSource: 'user', assigneeValue: '1', multiRule: 'any', timeoutValue: 0 }).valid).toBe(false)
    expect(validateProperties('userTask', { name: '审批', assigneeSource: 'user', assigneeValue: '1', multiRule: 'any', timeoutUnit: 'bad' as never }).valid).toBe(false)
    expect(validateProperties('userTask', { name: '审批', assigneeSource: 'user', assigneeValue: '1', multiRule: 'any', nameI18n: '[]' }).valid).toBe(false)
    expect(validateProperties('userTask', { name: '审批', assigneeSource: 'user', assigneeValue: '1', multiRule: 'any', formFields: '{"a":"bad"}' }).valid).toBe(false)
    expect(validateProperties('userTask', { name: '审批', assigneeSource: 'user', assigneeValue: '1', multiRule: 'any', formFields: '{bad' }).valid).toBe(false)
    expect(validateProperties('userTask', { name: '审批', assigneeSource: 'user', assigneeValue: '1', multiRule: 'any', formFields: '{"amount":"editable"}' }).valid).toBe(true)

    expect(validateProperties('task', { name: '任务', loopType: 'standard' }).valid).toBe(false)
    expect(validateProperties('task', { name: '任务', loopType: 'standard', loopMaximum: 2, loopCondition: '' }).valid).toBe(true)
    expect(validateProperties('task', { name: '任务', loopType: 'standard', loopCondition: 'a > 1' }).valid).toBe(true)
    expect(validateProperties('task', { name: '任务', loopType: 'parallel' }).valid).toBe(false)
    expect(validateProperties('task', { name: '任务', loopType: 'parallel', loopCardinality: '2', loopDataInputRef: 'items' }).valid).toBe(false)
    expect(validateProperties('task', { name: '任务', loopType: 'parallel', loopCardinality: '2', completionCondition: 'a > 1' }).valid).toBe(true)

    expect(validateProperties('serviceTask', { name: '服务' }).valid).toBe(false)
    expect(validateProperties('serviceTask', { name: '服务', handlerKey: 'bad key' }).valid).toBe(false)
    expect(validateProperties('serviceTask', { name: '服务', handlerKey: 'platform.echo', inputMapping: '[]' }).valid).toBe(false)
    expect(validateProperties('serviceTask', { name: '服务', handlerKey: 'platform.echo', outputMapping: '{"echo":"1bad"}' }).valid).toBe(false)
    expect(validateProperties('serviceTask', { name: '服务', handlerKey: 'platform.echo', inputMapping: '{"value":1}', outputMapping: '{"echo":"ok"}' }).valid).toBe(true)

    expect(validateProperties('scriptTask', { name: '脚本' }).valid).toBe(false)
    expect(validateProperties('scriptTask', { name: '脚本', script: 'import os', scriptFormat: 'python' }).valid).toBe(false)
    expect(validateProperties('scriptTask', { name: '脚本', script: 'x = 1', scriptFormat: 'bms_expression' }).valid).toBe(true)

    expect(validateProperties('boundaryEvent', { name: '边界' }).valid).toBe(false)
    expect(validateProperties('boundaryEvent', { name: '边界', eventDefinition: 'timerEventDefinition', attachedToRef: 'u' }).valid).toBe(true)
    expect(validateProperties('intermediateCatchEvent', { name: '捕获' }).valid).toBe(false)
    expect(validateProperties('adHocSubProcess', { name: '特化' }).valid).toBe(false)
    expect(validateProperties('adHocSubProcess', { name: '特化', completionCondition: 'a > 1' }).valid).toBe(true)
    expect(validateProperties('callActivity', { name: '调用' }).valid).toBe(false)
    expect(validateProperties('callActivity', { name: '调用', calledElement: 'P2' }).valid).toBe(true)
    expect(validateProperties('dataObjectReference', { name: '引用' }).valid).toBe(false)
    expect(validateProperties('dataObjectReference', { name: '引用', dataObjectRef: 'd1' }).valid).toBe(true)
    expect(validateProperties('sequenceFlow', { name: '流', condition: 'a > 1' }).valid).toBe(true)
  })
})

describe('前端全量结构校验与错误定位', () => {
  const invalidCases: [string, string, string][] = [
    ['空 XML', '   ', 'EMPTY_XML'],
    ['超长 XML', `<bpmn:definitions>${'a'.repeat(60001)}</bpmn:definitions>`, 'XML_TOO_LARGE'],
    ['DOCTYPE', '<!DOCTYPE x><bpmn:definitions />', 'XML_UNSAFE'],
    ['畸形 XML', '<bpmn:definitions><bpmn:process>', 'XML_INVALID'],
    ['DMN 决策任务', ADVANCED_XML.replace('<bpmn:endEvent id="e1" name="结束" />', '<bpmn:businessRuleTask id="dmn1" name="决策" /><bpmn:endEvent id="e1" name="结束" />'), 'DMN_UNSUPPORTED'],
    ['不支持复杂网关', ADVANCED_XML.replace('<bpmn:exclusiveGateway id="gw1" name="金额分支" default="f5" />', '<bpmn:complexGateway id="gw1" name="复杂" />'), 'UNSUPPORTED_ELEMENT'],
    ['数据存储', ADVANCED_XML.replace('<bpmn:process id="Process_advanced"', '<bpmn:dataStore id="ds1" name="存储" /><bpmn:process id="Process_advanced"'), 'DATASOURCE_UNSUPPORTED'],
    ['未知命名空间', ADVANCED_XML.replace('xmlns:bms="http://bms.local/schema/bpmn"', 'xmlns:bms="http://bms.local/schema/bpmn" xmlns:zeebe="http://camunda.org/schema/zeebe/1.0"').replace('<bpmn:startEvent id="s1" name="发起" />', '<bpmn:startEvent id="s1" name="发起" zeebe:foo="1" />'), 'UNSUPPORTED_NAMESPACE'],
    ['未知扩展属性', ADVANCED_XML.replace('bms:multiRule="all"', 'bms:multiRule="all" bms:unknown="1"'), 'UNSUPPORTED_ATTRIBUTE'],
    ['服务任务 implementation', ADVANCED_XML.replace('bms:handlerKey="platform.echo"', 'bms:handlerKey="platform.echo" implementation="http://x"'), 'UNSUPPORTED_ATTRIBUTE'],
    ['缺可执行流程', '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"><bpmn:process id="P" isExecutable="false" /></bpmn:definitions>', 'NO_EXECUTABLE_PROCESS'],
    ['缺开始事件', ADVANCED_XML.replace('<bpmn:startEvent id="s1" name="发起" />', '').replace('<bpmn:sequenceFlow id="f1" sourceRef="s1" targetRef="t1" />', ''), 'MISSING_START_EVENT'],
    ['缺结束事件', ADVANCED_XML.replace('<bpmn:endEvent id="e1" name="结束" />', '').replace(/<bpmn:sequenceFlow id="f[567]"[^>]*\/>/g, ''), 'MISSING_END_EVENT'],
    ['重复 ID', ADVANCED_XML.replace('id="e1"', 'id="t1"'), 'DUPLICATE_ID'],
    ['悬空引用', ADVANCED_XML.replace('targetRef="t1"', 'targetRef="absent"'), 'REFERENCE_NOT_FOUND'],
    ['孤立节点', ADVANCED_XML.replace('<bpmn:sequenceFlow id="f2" sourceRef="t1" targetRef="gw1" />', ''), 'ISOLATED_NODE'],
    ['条件缺少', ADVANCED_XML.replace('<bpmn:conditionExpression>amount &gt; 0</bpmn:conditionExpression>', '').replace('default="f5"', ''), 'CONDITION_REQUIRED'],
    ['条件位置非法', ADVANCED_XML.replace('<bpmn:sequenceFlow id="f1" sourceRef="s1" targetRef="t1" />', '<bpmn:sequenceFlow id="f1" sourceRef="s1" targetRef="t1"><bpmn:conditionExpression>amount &gt; 0</bpmn:conditionExpression></bpmn:sequenceFlow>'), 'CONDITION_NOT_ALLOWED'],
    ['默认流非法', ADVANCED_XML.replace('default="f5"', 'default="f3"'), 'DEFAULT_FLOW_INVALID'],
    ['事件定义非法', ADVANCED_XML.replace('<bpmn:startEvent id="s1" name="发起" />', '<bpmn:startEvent id="s1" name="发起"><bpmn:timerEventDefinition /></bpmn:startEvent>'), 'EVENT_CONFIG_INVALID'],
    ['循环配置非法', ADVANCED_XML.replace('bms:multiRule="all"', 'bms:multiRule="all"><bpmn:standardLoopCharacteristics /></bpmn:userTask><bpmn:userTask id="unused" bms:assigneeSource="user" bms:assigneeValue="1" bms:multiRule="any"'), 'LOOP_CONFIG_INVALID'],
    ['处理器映射非法', ADVANCED_XML.replace('bms:inputMapping="{&quot;value&quot;:{&quot;$var&quot;:&quot;amount&quot;}}"', 'bms:inputMapping="[1]"'), 'SERVICE_HANDLER_INVALID'],
    ['脚本危险', ADVANCED_XML.replace('<bpmn:script>level = str(amount)</bpmn:script>', '<bpmn:script>import os</bpmn:script>'), 'SCRIPT_UNSAFE'],
    ['调用活动自调用', ADVANCED_XML.replace('<bpmn:scriptTask id="sc1" name="计算等级" scriptFormat="bms_expression"><bpmn:script>level = str(amount)</bpmn:script></bpmn:scriptTask>', '<bpmn:callActivity id="sc1" name="调用" calledElement="Process_advanced" />'), 'SUBPROCESS_CONFIG_INVALID'],
    ['数据对象悬空', ADVANCED_XML.replace('dataObjectRef="data1"', 'dataObjectRef="absent"'), 'REFERENCE_NOT_FOUND'],
    ['用户任务必填缺失', ADVANCED_XML.replace('bms:assigneeSource="subject-chain" ', ''), 'MISSING_REQUIRED_ATTRIBUTE'],
    ['变量声明非法', ADVANCED_XML.replace(/bms:variables="[^"]*"/, 'bms:variables="{bad"'), 'INVALID_ATTRIBUTE_VALUE'],
    ['声明缺名称', ADVANCED_XML.replace('<bpmn:message id="msg1" name="审批消息" />', '<bpmn:message id="msg1" />'), 'MISSING_REQUIRED_ATTRIBUTE'],
  ]

  it.each(invalidCases)('%s 返回 %s', (_name, xml, code) => {
    const result = validateBpmnStructure(xml)
    expect(result.valid).toBe(false)
    expect(result.errors.some((error) => error.code === code)).toBe(true)
  })

  it('处理器清单未提供跳过存在性；提供空清单拒绝未登记处理器', () => {
    const xml = ADVANCED_XML.replace('bms:handlerKey="platform.echo"', 'bms:handlerKey="unknown.handler"')
    expect(validateBpmnStructure(xml).valid).toBe(true)
    expect(validateBpmnStructure(xml, { handlers: [] }).errors.some((error) => error.code === 'SERVICE_HANDLER_UNREGISTERED')).toBe(true)
    expect(validateBpmnStructure(ADVANCED_XML, { handlers: [ECHO_HANDLER] }).valid).toBe(true)
  })

  it('错误项携带元素标识 / 类型 / 属性定位，且结果稳定', () => {
    const missing = ADVANCED_XML.replace('bms:assigneeSource="subject-chain" ', '')
    const result = validateBpmnStructure(missing)
    expect(result.errors).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          code: 'MISSING_REQUIRED_ATTRIBUTE',
          elementId: 't1',
          elementType: 'userTask',
          property: 'bms:assigneeSource',
        }),
      ]),
    )
    expect(validateBpmnStructure(missing).errors).toEqual(result.errors)
  })

  it('子流程 / 事件子流程 / 特化 / 事务 / 事件网关 / 边界规则校验', () => {
    const xml = [
      '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" xmlns:bms="http://bms.local/schema/bpmn">',
      '  <bpmn:process id="P" isExecutable="true">',
      '    <bpmn:startEvent id="s" name="发起" />',
      '    <bpmn:exclusiveGateway id="g" name="网关" />',
      '    <bpmn:intermediateCatchEvent id="ic" name="捕获"><bpmn:signalEventDefinition signalRef="sig1" /></bpmn:intermediateCatchEvent>',
      '    <bpmn:subProcess id="sub" name="事件子流程" triggeredByEvent="true"><bpmn:startEvent id="s2" /><bpmn:startEvent id="s3"><bpmn:errorEventDefinition errorRef="err1" /></bpmn:startEvent><bpmn:endEvent id="e2" /></bpmn:subProcess>',
      '    <bpmn:adHocSubProcess id="adhoc" name="特化"><bpmn:startEvent id="bad" /></bpmn:adHocSubProcess>',
      '    <bpmn:transaction id="tx" name="事务"><bpmn:startEvent id="s4" /><bpmn:endEvent id="e4" /></bpmn:transaction>',
      '    <bpmn:endEvent id="e" name="结束" />',
      '    <bpmn:sequenceFlow id="f1" sourceRef="g" targetRef="s" />',
      '  </bpmn:process>',
      '  <bpmn:signal id="sig1" name="信号" />',
      '  <bpmn:error id="err1" name="错误" />',
      '</bpmn:definitions>',
    ].join('\n')
    const result = validateBpmnStructure(xml)
    expect(result.valid).toBe(false)
    expect(result.errors.some((error) => error.code === 'SUBPROCESS_CONFIG_INVALID')).toBe(true)
  })
})

describe('能力基类扩展数据通路', () => {
  it('处理器清单懒加载 / 缓存 / 强制刷新 / 占位零请求 / 失败降级', async () => {
    let calls = 0
    const modeler = readyModeler({
      loadServiceTaskHandlers: async () => {
        calls += 1
        return [ECHO_HANDLER]
      },
    })
    await expect(modeler.loadServiceTaskHandlers()).resolves.toEqual(['platform.echo'])
    expect(modeler.serviceTaskHandlerState).toBe('ready')
    await expect(modeler.loadServiceTaskHandlers()).resolves.toEqual(['platform.echo'])
    expect(calls).toBe(1)
    await expect(modeler.loadServiceTaskHandlers(true)).resolves.toEqual(['platform.echo'])
    expect(calls).toBe(2)

    const empty = readyModeler({ loadServiceTaskHandlers: async () => [] })
    await expect(empty.loadServiceTaskHandlers()).resolves.toEqual([])
    expect(empty.serviceTaskHandlerState).toBe('empty')

    const failed = readyModeler({
      loadServiceTaskHandlers: async () => {
        throw new Error('offline')
      },
    })
    await expect(failed.loadServiceTaskHandlers()).resolves.toEqual([])
    expect(failed.serviceTaskHandlerState).toBe('error')
    expect(failed.serviceTaskHandlerError).toBe('offline')

    const placeholder = new ProcessModelerState()
    placeholder.setJobs({ loadServiceTaskHandlers: async () => [ECHO_HANDLER] })
    await expect(placeholder.loadServiceTaskHandlers()).resolves.toEqual([])
    expect(placeholder.requestCount).toBe(0)

    const notInjected = readyModeler()
    await expect(notInjected.loadServiceTaskHandlers()).resolves.toEqual([])
    expect(notInjected.requestCount).toBe(0)
  })

  it('表达式上下文 / 校验懒加载、过期刷新、缓存与失败降级', async () => {
    let contextCalls = 0
    let validateCalls = 0
    const seen: { xml: string; expression: string; kind: string }[] = []
    const modeler = readyModeler({
      loadExpressionContext: async () => {
        contextCalls += 1
        return CONTEXT
      },
      validateExpression: async (input) => {
        validateCalls += 1
        seen.push({ xml: input.xml, expression: input.expression, kind: input.kind })
        return {
          valid: input.expression !== 'bad',
          kind: input.kind,
          errors: input.expression === 'bad' ? [{ code: 'EXPRESSION_UNKNOWN_VARIABLE', message: '未知变量', variable: 'bad' }] : [],
        }
      },
    })
    await expect(modeler.loadExpressionContext()).resolves.toEqual(['amount', 'form.amount'])
    expect(modeler.expressionContextState).toBe('ready')
    await modeler.loadExpressionContext()
    expect(contextCalls).toBe(1)
    modeler.updateXml(ADVANCED_XML.replace('主管审批', '复核审批'))
    expect(modeler.expressionContextStale).toBe(true)
    await modeler.loadExpressionContext()
    expect(contextCalls).toBe(2)
    await modeler.loadExpressionContext({ force: true })
    expect(contextCalls).toBe(3)

    await expect(modeler.validateExpression({ expression: 'amount > 0', kind: 'condition' })).resolves.toMatchObject({
      valid: true,
      kind: 'condition',
    })
    expect(validateCalls).toBe(1)
    expect(seen[0]?.xml).toContain('Process_advanced')
    await expect(modeler.validateExpression({ expression: 'bad', kind: 'condition' })).resolves.toMatchObject({
      valid: false,
    })
    modeler.invalidateExpressionContext()
    expect(modeler.expressionContextStale).toBe(true)

    const failed = readyModeler({
      loadExpressionContext: async () => {
        throw new Error('offline')
      },
      validateExpression: async () => {
        throw new Error('offline')
      },
    })
    await expect(failed.loadExpressionContext()).resolves.toEqual([])
    expect(failed.expressionContextState).toBe('error')
    expect(failed.expressionContextError).toBe('offline')
    await expect(failed.validateExpression({ expression: 'a > 1', kind: 'condition' })).resolves.toBeUndefined()

    const placeholder = new ProcessModelerState()
    placeholder.setJobs({
      loadExpressionContext: async () => CONTEXT,
      validateExpression: async () => ({ valid: true, kind: 'condition', errors: [] }),
    })
    await expect(placeholder.loadExpressionContext()).resolves.toEqual([])
    await expect(placeholder.validateExpression({ expression: 'a > 1', kind: 'condition' })).resolves.toBeUndefined()
    expect(placeholder.requestCount).toBe(0)
  })

  it('校验自动加载处理器清单并透传；applyDefinition / setJobs 重置扩展缓存；元数据更新', async () => {
    let calls = 0
    const modeler = new ProcessModelerState()
    modeler.setReady(true)
    modeler.setJobs({
      loadServiceTaskHandlers: async () => {
        calls += 1
        return [ECHO_HANDLER]
      },
    })
    modeler.applyDefinition({ definitionKey: 'leave', name: '请假', version: 2, xml: ADVANCED_XML })
    modeler.setAccess(new DemoAccess())
    modeler.access?.setCodes(['wf:define'])
    const result = await modeler.validate({ engine: false })
    expect(result.valid).toBe(true)
    expect(calls).toBe(1)
    expect(modeler.requestCount).toBe(1)
    modeler.applyDefinition({ definitionKey: 'leave', name: '请假', version: 2, xml: ADVANCED_XML })
    expect(modeler.serviceTaskHandlerState).toBe('ready')
    expect(modeler.expressionContextState).toBe('idle')
    modeler.updateDefinitionMeta({ definitionKey: 'leave2', name: '新名称' })
    expect(modeler.definition.definitionKey).toBe('leave2')
    expect(modeler.definition.name).toBe('新名称')
    modeler.setJobs({})
    expect(modeler.serviceTaskHandlerState).toBe('idle')
    expect(modeler.serviceTaskHandlers).toEqual([])

    const unknownModeler = readyModeler({ loadServiceTaskHandlers: async () => [] })
    unknownModeler.updateXml(ADVANCED_XML.replace('bms:handlerKey="platform.echo"', 'bms:handlerKey="unknown.handler"'))
    const unknownResult = await unknownModeler.validate({ engine: false })
    expect(unknownResult.valid).toBe(false)
    expect(unknownResult.errors.some((error) => error.code === 'SERVICE_HANDLER_UNREGISTERED')).toBe(true)
  })

  it('声明同步与流程级属性与 60006 明细保留', async () => {
    const modeler = readyModeler()
    const declarations: ModelerDeclaration[] = [{ kind: 'message', id: 'm1', name: '消息' }]
    expect(validateProperties('process', { declarations, variables: '{"amount":"number"}' }).valid).toBe(true)
    modeler.updateXml(ADVANCED_XML.replace('name="主管审批"', 'name="复核审批"'))
    expect(modeler.xml).toContain('复核审批')
  })

  it('顺序流选中：以 sequenceFlow 类型参与属性面板（含命名与未命中）', () => {
    const modeler = readyModeler()
    expect(modeler.select('f1')).toEqual({ id: 'f1', type: 'sequenceFlow' })
    expect(modeler.selected).toEqual({ id: 'f1', type: 'sequenceFlow' })
    expect(modeler.selectedId).toBe('f1')
    const named = readyModeler()
    named.updateXml(
      ADVANCED_XML.replace(
        '<bpmn:sequenceFlow id="f1" sourceRef="s1" targetRef="t1" />',
        '<bpmn:sequenceFlow id="f1" name="发起流" sourceRef="s1" targetRef="t1" />',
      ),
    )
    expect(named.select('f1')).toEqual({ id: 'f1', type: 'sequenceFlow', name: '发起流' })
    expect(named.select('missing')).toBeUndefined()
    expect(named.select('')).toBeUndefined()
    expect(named.select(undefined)).toBeUndefined()
    expect(named.selected).toBeUndefined()
  })

  it('扩展数据通路边界分支：无参数 / 空定义 / 非数组 / 非 Error / 已释放 / 校验引擎缺省', async () => {
    const bare = new ProcessModelerState()
    bare.discard()
    bare.setReady(true)
    expect(bare.canEdit).toBe(true)
    expect(bare.canDeploy).toBe(true)

    const partial = readyModeler()
    partial.updateDefinitionMeta({ name: '仅名称' })
    expect(partial.definition.name).toBe('仅名称')
    partial.updateDefinitionMeta({ definitionKey: 'only_key' })
    expect(partial.definition.definitionKey).toBe('only_key')
    partial.updateXml(undefined as unknown as string)
    expect(partial.xml).toBe('')
    partial.requestImport(undefined as unknown as string)
    expect(partial.importPending).toBe('')

    const loadUndefined = readyModeler({
      loadDefinition: async () => undefined,
    })
    await expect(loadUndefined.load()).resolves.toBe(false)
    expect(loadUndefined.phase).toBe('done')

    const loadPublished = readyModeler({
      loadDefinition: async () => ({
        definitionKey: undefined,
        name: '发布版',
        version: 3,
        xml: ADVANCED_XML,
        status: 'published',
      }),
    })
    await expect(loadPublished.load('leave', 2)).resolves.toBe(true)
    expect(loadPublished.definition.definitionKey).toBe('leave')
    expect(loadPublished.readOnly).toBe(false)

    const engineUndefined = readyModeler({ validate: async () => undefined })
    await expect(engineUndefined.validate()).resolves.toMatchObject({ valid: true, source: 'structure' })
    const engineInvalid = readyModeler({
      validate: async () => ({ valid: false, source: 'engine', errors: [] }),
    })
    await expect(engineInvalid.validate()).resolves.toMatchObject({ valid: false, source: 'engine' })
    expect(engineInvalid.errorMessage).toBe('BPMN 校验未通过')

    const emptyImport = new ProcessModelerState()
    emptyImport.setReady(true)
    expect(emptyImport.importXml('')).toBe(false)
    expect(emptyImport.errorTarget).toBeUndefined()

    const importWithHandlers = readyModeler({ loadServiceTaskHandlers: async () => [ECHO_HANDLER] })
    await importWithHandlers.loadServiceTaskHandlers()
    expect(importWithHandlers.importXml(ADVANCED_XML)).toBe(true)

    const nonArrayHandlers = readyModeler({
      loadServiceTaskHandlers: async () => undefined,
    })
    await expect(nonArrayHandlers.loadServiceTaskHandlers()).resolves.toEqual([])
    expect(nonArrayHandlers.serviceTaskHandlerState).toBe('empty')

    const emptyError = readyModeler({
      loadServiceTaskHandlers: async () => {
        throw 'plain'
      },
      loadExpressionContext: async () => undefined,
    })
    await expect(emptyError.loadServiceTaskHandlers()).resolves.toEqual([])
    expect(emptyError.serviceTaskHandlerError).toBe('服务任务处理器清单加载失败')
    await expect(emptyError.loadExpressionContext()).resolves.toEqual([])
    expect(emptyError.expressionContextState).toBe('empty')

    const emptyExpressionError = readyModeler({
      loadExpressionContext: async () => {
        throw 'plain'
      },
      validateExpression: async () => {
        throw 'plain'
      },
    })
    await expect(emptyExpressionError.loadExpressionContext()).resolves.toEqual([])
    expect(emptyExpressionError.expressionContextError).toBe('表达式上下文加载失败')
    await expect(emptyExpressionError.validateExpression({ expression: 'a', kind: 'condition' })).resolves.toBeUndefined()
    expect(emptyExpressionError.errorMessage).toBe('表达式校验失败')

    const noKey = readyModeler({ loadExpressionContext: async () => CONTEXT, validateExpression: async () => ({ valid: true, kind: 'condition', errors: [] }) })
    noKey.applyDefinition({ definitionKey: '', version: 0, xml: ADVANCED_XML })
    await noKey.loadExpressionContext()
    await noKey.validateExpression({ expression: 'a', kind: 'condition' })
    expect(noKey.saveReady).toBe(false)
    expect(noKey.deployReady).toBe(false)
    noKey.setNotice(new (class extends BaseNotice {})())

    const loadError = readyModeler({
      loadDefinition: async () => {
        throw new Error('加载失败')
      },
    })
    await expect(loadError.load('x')).resolves.toBe(false)
    expect(loadError.phase).toBe('failed')

    const validateError = readyModeler({
      validate: async () => {
        throw new Error('引擎失败')
      },
    })
    await expect(validateError.validate()).resolves.toMatchObject({ valid: true, source: 'structure' })
    expect(validateError.phase).toBe('failed')

    const notice = new (class extends BaseNotice {})()
    const notified = readyModeler({
      saveDraft: async () => ({ version: 2 }),
      deploy: async () => ({ version: 3 }),
    })
    notified.setNotice(notice)
    expect(notified.saveReady).toBe(true)
    expect(notified.deployReady).toBe(true)
    await notified.saveDraft()
    await notified.deploy()
    expect(notice.queue.length).toBe(2)

    let releaseValidate: () => void = () => {}
    const validateGate = new Promise<void>((resolve) => {
      releaseValidate = resolve
    })
    const disposedValidate = readyModeler({
      validate: async () => {
        await validateGate
        return { valid: true, source: 'engine', errors: [] }
      },
    })
    const pendingValidate = disposedValidate.validate()
    disposedValidate.dispose()
    releaseValidate()
    await expect(pendingValidate).resolves.toMatchObject({ valid: true })
    expect(disposedValidate.phase).toBe('validating')

    let releaseServiceError: () => void = () => {}
    const serviceErrorGate = new Promise<void>((resolve) => {
      releaseServiceError = resolve
    })
    const disposedServiceError = readyModeler({
      loadServiceTaskHandlers: async () => {
        await serviceErrorGate
        throw new Error('x')
      },
    })
    const pendingServiceError = disposedServiceError.loadServiceTaskHandlers()
    disposedServiceError.dispose()
    releaseServiceError()
    await expect(pendingServiceError).resolves.toEqual([])

    const disposedContextError2 = readyModeler({
      loadExpressionContext: async () => {
        throw new Error('x')
      },
    })
    disposedContextError2.dispose()
    await expect(disposedContextError2.loadExpressionContext()).resolves.toEqual([])

    const importUndefined = new ProcessModelerState()
    importUndefined.setReady(true)
    expect(importUndefined.importXml(undefined as unknown as string)).toBe(false)
    expect(importUndefined.importXml(ADVANCED_XML)).toBe(true)
    expect(importUndefined.importXml('<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"></bpmn:definitions>')).toBe(false)
    expect(importUndefined.errorTarget).toBeUndefined()

    const submitUndefined = readyModeler({
      saveDraft: async () => undefined,
      deploy: async () => ({ version: undefined }),
    })
    await expect(submitUndefined.saveDraft()).resolves.toEqual({})
    await expect(submitUndefined.deploy()).resolves.toEqual({ version: undefined })

    // 错误明细完整字段 + 非法类型过滤
    const detailModeler = readyModeler({
      deploy: async () => {
        throw Object.assign(new Error('明细'), {
          code: 60006,
          errors: [
            { message: 1 },
            { message: '完整', elementId: 't1', code: 'C', elementType: 'userTask', property: 'p', line: 1, column: 2, offset: 3, length: 4, variable: 'v' },
            { message: '仅文本' },
          ],
        })
      },
    })
    await detailModeler.deploy()
    expect(detailModeler.errorDetails[0]).toMatchObject({
      message: '完整',
      elementId: 't1',
      code: 'C',
      elementType: 'userTask',
      property: 'p',
      line: 1,
      column: 2,
      offset: 3,
      length: 4,
      variable: 'v',
    })
  })

  it('释放期间异步返回不写入状态', async () => {
    let releaseLoad: () => void = () => {}
    const loadGate = new Promise<void>((resolve) => {
      releaseLoad = resolve
    })
    const disposedLoad = readyModeler({ loadDefinition: async () => { await loadGate; return { definitionKey: 'x', xml: ADVANCED_XML } } })
    const pendingLoad = disposedLoad.load('x')
    disposedLoad.dispose()
    releaseLoad()
    await expect(pendingLoad).resolves.toBe(false)

    let releaseHandlers: () => void = () => {}
    const handlerGate = new Promise<void>((resolve) => {
      releaseHandlers = resolve
    })
    const disposedHandlers = readyModeler({ loadServiceTaskHandlers: async () => { await handlerGate; return [ECHO_HANDLER] } })
    const pendingHandlers = disposedHandlers.loadServiceTaskHandlers()
    disposedHandlers.dispose()
    releaseHandlers()
    await expect(pendingHandlers).resolves.toEqual([])

    let releaseContext: () => void = () => {}
    const contextGate = new Promise<void>((resolve) => {
      releaseContext = resolve
    })
    const disposedContext = readyModeler({ loadExpressionContext: async () => { await contextGate; return CONTEXT } })
    const pendingContext = disposedContext.loadExpressionContext()
    disposedContext.dispose()
    releaseContext()
    await expect(pendingContext).resolves.toEqual([])

    let releaseContextError: () => void = () => {}
    const contextErrorGate = new Promise<void>((resolve) => {
      releaseContextError = resolve
    })
    const disposedContextError = readyModeler({
      loadExpressionContext: async () => {
        await contextErrorGate
        throw new Error('x')
      },
      validateExpression: async () => {
        throw new Error('x')
      },
    })
    const pendingContextError = disposedContextError.loadExpressionContext()
    disposedContextError.dispose()
    releaseContextError()
    await expect(pendingContextError).resolves.toEqual([])
    await expect(disposedContextError.validateExpression({ expression: 'a', kind: 'condition' })).resolves.toBeUndefined()

    let releaseSave: () => void = () => {}
    const saveGate = new Promise<void>((resolve) => {
      releaseSave = resolve
    })
    const disposedSave = readyModeler({ saveDraft: async () => { await saveGate; return { version: 1 } } })
    const pendingSave = disposedSave.saveDraft()
    disposedSave.dispose()
    releaseSave()
    await expect(pendingSave).resolves.toBeUndefined()
    const failedDisposed = readyModeler({
      deploy: async () => {
        throw new Error('x')
      },
    })
    // 失败态释放后不抛错
    failedDisposed.dispose()
    await expect(failedDisposed.deploy()).resolves.toBeUndefined()
  })
})

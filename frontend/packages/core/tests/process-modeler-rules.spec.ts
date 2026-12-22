/** 流程建模领域规则补充用例（06_02）：XML 扫描边界 / 属性读取与 schema / 前端全量规则分支。 */

import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  deriveModelerKey,
  equivalentBpmnStructure,
  extractBpmnStructure,
  nextVersion,
  propertiesFor,
  readElementProperties,
  readProcessProperties,
  structureKey,
  validateBpmnStructure,
  validateProperties,
  type BpmnStructure,
  type ModelerServiceTaskHandler,
} from '../src'

const HEAD = '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" xmlns:bms="http://bms.local/schema/bpmn">'
const FOOT = '</bpmn:definitions>'

/** 包裹一个可执行流程。 */
function xmlWithProcess(body: string, processAttrs = 'id="P" isExecutable="true"'): string {
  return `${HEAD}<bpmn:process ${processAttrs}>${body}</bpmn:process>${FOOT}`
}

/** 最小合法起止流模板。 */
function minimalFlow(inner = ''): string {
  return xmlWithProcess(
    `<bpmn:startEvent id="s" /><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f" sourceRef="s" targetRef="e" />${inner}`,
  )
}

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('零依赖 XML 扫描边界', () => {
  it('注释 / CDATA / 处理指令 / 声明 / 空前缀与实体还原', () => {
    const xml = [
      '<?xml version="1.0" encoding="UTF-8"?>',
      '<!FOO bar>',
      '<![CDATA[root]]>',
      HEAD,
      '  <!-- 注释 -->',
      '  <bpmn:process id="P" name="A&#66;C &amp; &lt;D&gt;">',
      '    <bpmn:documentation><![CDATA[说明 <文本>]]></bpmn:documentation>',
      '    <bpmn:startEvent id="s" name=\'单引号\' />',
      '    <bpmn:endEvent id="e" />',
      '    <bpmn:sequenceFlow id="f" sourceRef="s" targetRef="e" />',
      '  </bpmn:process>',
      FOOT,
      '尾部文本',
    ].join('\n')
    const structure = extractBpmnStructure(xml)
    expect(structure.elements.map((item) => item.id)).toEqual(['e', 's'])
    expect(structure.elements.find((item) => item.id === 's')?.name).toBe('单引号')
    expect(structure.process?.name).toBe('ABC & <D>')
    expect(readElementProperties(xml, 'P').documentation).toBe('说明 <文本>')
    expect(readProcessProperties(xml).name).toBe('ABC & <D>')

    const docXml = xmlWithProcess(
      '<bpmn:startEvent id="s" /><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f" sourceRef="s" targetRef="e" /><bpmn:userTask id="u" name="任务" bms:assigneeSource="user" bms:assigneeValue="1" bms:multiRule="any"><bpmn:documentation><![CDATA[说明 <文本>]]></bpmn:documentation></bpmn:userTask>',
    )
    expect(readElementProperties(docXml, 'u').documentation).toBe('说明 <文本>')
  })

  it('无前缀与默认命名空间 / 未声明前缀属性 / 单引号属性', () => {
    const plain = [
      '<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL">',
      '  <process id="P" isExecutable="true">',
      '    <startEvent id="s" />',
      '    <endEvent id="e" />',
      '    <sequenceFlow id="f" sourceRef="s" targetRef="e" />',
      '  </process>',
      '</definitions>',
    ].join('\n')
    expect(validateBpmnStructure(plain).valid).toBe(true)
    const mixed = `<bpmn:definitions ${'xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"'} foo:bar="1" id='D1'><bpmn:process id="P" isExecutable="true"><bpmn:startEvent id="s" /><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f" sourceRef="s" targetRef="e" /></bpmn:process></bpmn:definitions>`
    const structure = extractBpmnStructure(mixed)
    expect(structure.semantics).toBeDefined()
    expect(structureKey(structure)).toContain('D1')
  })

  it('各类畸形 XML 均解析失败并返回空结构 / XML_INVALID', () => {
    const badInputs = [
      '<bpmn:definitions><!-- 未闭合',
      '<bpmn:definitions><![CDATA[未闭合',
      '<?xml 未闭合',
      '<!DECL 未闭合',
      '<bpmn:definitions></bpmn:definitions',
      '<a></b>',
      '<1bad />',
      '<bpmn:definitions>',
    ]
    for (const bad of badInputs) {
      expect(extractBpmnStructure(bad)).toEqual({ elements: [], flows: [] })
      expect(validateBpmnStructure(bad).errors[0]?.code).toBe('XML_INVALID')
    }
  })

  it('仅注释 / 无根元素返回 XML_INVALID；超长中文按 UTF-8 字节计算', () => {
    expect(validateBpmnStructure('<!-- 只有注释 -->').errors[0]?.code).toBe('XML_INVALID')
    const chinese = xmlWithProcess(
      `<bpmn:startEvent id="s" name="${'中'.repeat(10)}" /><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f" sourceRef="s" targetRef="e" />`,
    )
    expect(validateBpmnStructure(chinese).valid).toBe(true)
    vi.stubGlobal('TextEncoder', undefined)
    expect(validateBpmnStructure(`${chinese}${' '.repeat(1)}`).valid).toBe(true)
    const huge = `<bpmn:definitions>${'中'.repeat(20000)}</bpmn:definitions>`
    expect(validateBpmnStructure(huge).errors[0]?.code).toBe('XML_TOO_LARGE')
    // 覆盖 2 字节 / 3 字节 / 4 字节码点计数分支
    const mixed = `<bpmn:definitions>${'é'.repeat(1)}${'中'.repeat(1)}${'😀'.repeat(1)}</bpmn:definitions>`
    expect(validateBpmnStructure(mixed).errors.some((error) => error.code === 'NO_EXECUTABLE_PROCESS')).toBe(true)
  })
})

describe('结构提取与流程级读取分支', () => {
  it('元素 / 流 / 声明缺字段跳过，重复与无序排序比较器全面覆盖', () => {
    const xml = [
      HEAD,
      '  <bpmn:message id="m2" name="二" />',
      '  <bpmn:message id="m1" name="一" />',
      '  <bpmn:message id="m1" name="重复" />',
      '  <bpmn:signal id="s2" name="信号二" />',
      '  <bpmn:signal id="s1" name="信号一" />',
      '  <bpmn:signal name="无标识" />',
      '  <bpmn:dataObject id="d2" name="" />',
      '  <bpmn:dataObject id="d1" />',
      '  <bpmn:correlationProperty id="c1" name="相关" />',
      '  <bpmn:process id="P2" isExecutable="false" name="不可执行" />',
      '  <bpmn:process id="P1" name="" isExecutable="true">',
      '    <bpmn:startEvent id="s" />',
      '    <bpmn:endEvent id="e" />',
      '    <bpmn:userTask id="a" name="甲" />',
      '    <bpmn:userTask id="a" name="重复甲" />',
      '    <bpmn:sequenceFlow id="f2" sourceRef="s" targetRef="e" name="命名流" />',
      '    <bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="e" />',
      '    <bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="e" />',
      '    <bpmn:sequenceFlow id="f3" name="缺引用" />',
      '    <bpmn:sequenceFlow sourceRef="s" targetRef="e" />',
      '    <bpmn:userTask name="无标识任务" />',
      '  </bpmn:process>',
      FOOT,
    ].join('\n')
    const structure = extractBpmnStructure(xml)
    expect(structure.declarations?.map((item) => `${item.kind}:${item.id}`)).toEqual([
      'correlationProperty:c1',
      'dataObject:d1',
      'dataObject:d2',
      'message:m1',
      'message:m1',
      'message:m2',
      'signal:s1',
      'signal:s2',
    ])
    expect(structure.elements.filter((item) => item.id === 'a')).toHaveLength(2)
    expect(structure.flows.find((item) => item.id === 'f2')?.name).toBe('命名流')
    expect(structure.flows.filter((item) => item.id === 'f1')).toHaveLength(2)
    expect(structure.process?.name).toBeUndefined()
    // 仅为不可执行流程时仍命中首个流程（extract 不做可执行性拒绝）
    const onlyDisabled = `<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL"><bpmn:process id="P" name="禁用" isExecutable="false" /></bpmn:definitions>`
    expect(extractBpmnStructure(onlyDisabled).process?.name).toBe('禁用')
    // 无 process 的提取
    expect(extractBpmnStructure(`<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" />`).process).toBeUndefined()
    // 兼容旧结构对象（无 semantics）
    const legacy: BpmnStructure = { elements: [], flows: [] }
    expect(structureKey(legacy)).toContain('elements')
  })

  it('readElementProperties / readProcessProperties 空参、缺省与失败分支', () => {
    expect(readElementProperties(undefined as unknown as string, 'x')).toEqual({})
    expect(readProcessProperties(undefined as unknown as string)).toEqual({ declarations: [] })
    expect(readProcessProperties('<bad')).toEqual({ declarations: [] })
    expect(readProcessProperties(`<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" />`)).toEqual({
      declarations: [],
    })

    const xml = xmlWithProcess(
      [
        '<bpmn:startEvent id="s" />',
        '<bpmn:endEvent id="e" />',
        '<bpmn:sequenceFlow id="f" sourceRef="s" targetRef="e" />',
        '<bpmn:userTask id="u" bms:assigneeSource="user" bms:assigneeValue="1" bms:multiRule="any" bms:timeoutValue="abc" bms:timeoutUnit="week" bms:notify="false" bms:nameI18n="{&quot;en-US&quot;:&quot;Task&quot;}" />',
        '<bpmn:serviceTask id="svc" />',
        '<bpmn:scriptTask id="sc" />',
        '<bpmn:task id="t" name="集合"><bpmn:multiInstanceLoopCharacteristics isSequential="false"><bpmn:loopDataInputRef>items</bpmn:loopDataInputRef></bpmn:multiInstanceLoopCharacteristics></bpmn:task>',
        '<bpmn:task id="t2"><bpmn:standardLoopCharacteristics loopMaximum="" testBefore="false" /></bpmn:task>',
        '<bpmn:boundaryEvent id="b" />',
        '<bpmn:intermediateThrowEvent id="throw" />',
        '<bpmn:sendTask id="send" messageRef="m1" />',
        '<bpmn:receiveTask id="recv" messageRef="m1" />',
        '<bpmn:adHocSubProcess id="adhoc" cancelRemainingInstances="true"><bpmn:completionCondition>a &gt; 1</bpmn:completionCondition></bpmn:adHocSubProcess>',
        '<bpmn:callActivity id="call" calledElement="P2" />',
        '<bpmn:dataObjectReference id="dref" dataObjectRef="d1" />',
        '<bpmn:participant id="part" processRef="P" />',
        '<bpmn:lane id="lane"><bpmn:flowNodeRef> u </bpmn:flowNodeRef><bpmn:flowNodeRef> </bpmn:flowNodeRef></bpmn:lane>',
        '<bpmn:exclusiveGateway id="gw" />',
        '<bpmn:sequenceFlow id="cf" sourceRef="s" targetRef="e"><bpmn:conditionExpression>amount &gt; 1</bpmn:conditionExpression></bpmn:sequenceFlow>',
        '<bpmn:message id="m1" name="消息" />',
      ].join(''),
      'id="P" name="流程" isExecutable="true" bms:variables="{&quot;a&quot;:&quot;number&quot;}"',
    )
    expect(readElementProperties(xml, 'u')).toMatchObject({
      assigneeSource: 'user',
      assigneeValue: '1',
      multiRule: 'any',
      notify: false,
      nameI18n: '{"en-US":"Task"}',
    })
    expect(readElementProperties(xml, 'u')).not.toHaveProperty('timeoutValue')
    expect(readElementProperties(xml, 'u')).not.toHaveProperty('timeoutUnit')
    expect(readElementProperties(xml, 'svc').loopType).toBe('none')
    expect(readElementProperties(xml, 'sc').loopType).toBe('none')
    expect(readElementProperties(xml, 't')).toMatchObject({
      loopType: 'parallel',
      loopDataInputRef: 'items',
    })
    expect(readElementProperties(xml, 't2')).toMatchObject({ loopType: 'standard', testBefore: false })
    expect(readElementProperties(xml, 't2')).not.toHaveProperty('loopMaximum')
    expect(readElementProperties(xml, 'b')).toMatchObject({ cancelActivity: true, eventDefinition: 'none' })
    expect(readElementProperties(xml, 'b')).not.toHaveProperty('attachedToRef')
    expect(readElementProperties(xml, 'throw')).toMatchObject({ eventDefinition: 'none' })
    expect(readElementProperties(xml, 'send')).toMatchObject({ messageRef: 'm1' })
    expect(readElementProperties(xml, 'recv')).toMatchObject({ messageRef: 'm1' })
    expect(readElementProperties(xml, 'adhoc')).toMatchObject({ completionCondition: 'a > 1', cancelRemainingInstances: true })
    expect(readElementProperties(xml, 'call')).toMatchObject({ calledElement: 'P2' })
    expect(readElementProperties(xml, 'dref')).toMatchObject({ dataObjectRef: 'd1' })
    expect(readElementProperties(xml, 'part')).toMatchObject({ processRef: 'P' })
    expect(readElementProperties(xml, 'lane')).toMatchObject({ flowNodeRefs: 'u' })
    expect(readElementProperties(xml, 'gw')).toEqual({})
    expect(readElementProperties(xml, 'cf')).toMatchObject({ condition: 'amount > 1' })
    expect(readProcessProperties(xml)).toMatchObject({
      name: '流程',
      variables: '{"a":"number"}',
      declarations: [{ kind: 'message', id: 'm1', name: '消息' }],
    })

    const multiNoise = xmlWithProcess(
      [
        '<bpmn:startEvent id="s"><bpmn:timerEventDefinition><bpmn:timeDate>2026-01-01T00:00:00Z</bpmn:timeDate></bpmn:timerEventDefinition></bpmn:startEvent>',
        '<bpmn:endEvent id="e"><bpmn:signalEventDefinition signalRef="sig1" /></bpmn:endEvent>',
        '<bpmn:sequenceFlow id="f" sourceRef="s" targetRef="e" />',
        '<bpmn:boundaryEvent id="b" attachedToRef="s"><bpmn:timerEventDefinition><bpmn:timeDuration>PT1H</bpmn:timeDuration></bpmn:timerEventDefinition></bpmn:boundaryEvent>',
        '<bpmn:intermediateCatchEvent id="ic"><bpmn:conditionalEventDefinition><bpmn:condition>a &gt; 1</bpmn:condition></bpmn:conditionalEventDefinition></bpmn:intermediateCatchEvent>',
        '<bpmn:intermediateThrowEvent id="it"><bpmn:errorEventDefinition errorRef="err1" /></bpmn:intermediateThrowEvent>',
        '<bpmn:intermediateThrowEvent id="esc"><bpmn:escalationEventDefinition escalationRef="esc1" /></bpmn:intermediateThrowEvent>',
        '<bpmn:signal id="sig1" name="信号" />',
        '<bpmn:error id="err1" name="错误" />',
        '<bpmn:escalation id="esc1" name="升级" />',
      ].join(''),
      'id="P" isExecutable="true"',
    )
    expect(readElementProperties(multiNoise, 's')).toMatchObject({
      eventDefinition: 'timerEventDefinition',
      timerType: 'timeDate',
      timerValue: '2026-01-01T00:00:00Z',
    })
    expect(readElementProperties(multiNoise, 'e')).toMatchObject({ eventDefinition: 'signalEventDefinition', signalRef: 'sig1' })
    expect(readElementProperties(multiNoise, 'b')).toMatchObject({
      eventDefinition: 'timerEventDefinition',
      timerType: 'timeDuration',
      timerValue: 'PT1H',
      attachedToRef: 's',
    })
    expect(readElementProperties(multiNoise, 'it')).toMatchObject({ errorRef: 'err1' })
    expect(readElementProperties(multiNoise, 'esc')).toMatchObject({ escalationRef: 'esc1' })
    // 事件定义缺引用字段 / 条件缺正文均省略
    const sparse = xmlWithProcess(
      '<bpmn:startEvent id="s"><bpmn:timerEventDefinition /><bpmn:timeCycle>R1/PT1H</bpmn:timeCycle></bpmn:startEvent><bpmn:boundaryEvent id="b" attachedToRef="s"><bpmn:messageEventDefinition /></bpmn:boundaryEvent><bpmn:endEvent id="e"><bpmn:conditionalEventDefinition /></bpmn:endEvent>',
    )
    expect(readElementProperties(sparse, 's')).toMatchObject({ eventDefinition: 'timerEventDefinition' })
    expect(readElementProperties(sparse, 's')).not.toHaveProperty('timerValue')
    expect(readElementProperties(sparse, 'b')).not.toHaveProperty('messageRef')
    expect(readElementProperties(sparse, 'e')).not.toHaveProperty('condition')
  })

  it('bms 扩展属性按命名空间或约定前缀识别', () => {
    const xml = `<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" xmlns:x="http://bms.local/schema/bpmn" xmlns:o="http://other.local"><bpmn:process id="P" isExecutable="true"><bpmn:startEvent id="s" /><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f" sourceRef="s" targetRef="e" /><bpmn:userTask id="u" x:assigneeSource="user" x:assigneeValue="1" x:multiRule="any" o:assigneeSource="ignored" /><bpmn:userTask id="u2" bms:assigneeSource="dept" bms:assigneeValue="2" bms:multiRule="all" /></bpmn:process></bpmn:definitions>`
    expect(readElementProperties(xml, 'u')).toMatchObject({ assigneeSource: 'user', assigneeValue: '1', multiRule: 'any' })
    expect(readElementProperties(xml, 'u2')).toMatchObject({ assigneeSource: 'dept', assigneeValue: '2', multiRule: 'all' })
  })
})

describe('属性 schema 与属性级校验分支', () => {
  it('全量类型 schema 生成并调用所有可见性回调', () => {
    const types = [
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
    ] as const
    for (const type of types) {
      const items = propertiesFor(type)
      expect(items.length).toBeGreaterThan(0)
      for (const item of items) {
        if (item.visibleWhen !== undefined) {
          expect(typeof item.visibleWhen({})).toBe('boolean')
          expect(
            typeof item.visibleWhen({
              loopType: 'parallel',
              eventDefinition: 'timerEventDefinition',
              defaultFlow: true,
            }),
          ).toBe('boolean')
          expect(
            typeof item.visibleWhen({
              loopType: 'standard',
              eventDefinition: 'messageEventDefinition',
              defaultFlow: false,
            }),
          ).toBe('boolean')
        }
      }
    }
    const loopItems = propertiesFor('task')
    const standardOnly = loopItems.find((item) => item.key === 'loopMaximum')
    expect(standardOnly?.visibleWhen?.({ loopType: 'standard' })).toBe(true)
    expect(standardOnly?.visibleWhen?.({ loopType: 'none' })).toBe(false)
    const multiOnly = loopItems.find((item) => item.key === 'loopCardinality')
    expect(multiOnly?.visibleWhen?.({ loopType: 'parallel' })).toBe(true)
    expect(multiOnly?.visibleWhen?.({ loopType: 'sequential' })).toBe(true)
    expect(multiOnly?.visibleWhen?.({ loopType: 'standard' })).toBe(false)
    const condItems = propertiesFor('sequenceFlow')
    const conditionItem = condItems.find((item) => item.key === 'condition')
    expect(conditionItem?.visibleWhen?.({ defaultFlow: true })).toBe(false)
    expect(conditionItem?.visibleWhen?.({})).toBe(true)
    const eventItems = propertiesFor('startEvent')
    for (const def of [
      'timerEventDefinition',
      'messageEventDefinition',
      'signalEventDefinition',
      'errorEventDefinition',
      'escalationEventDefinition',
      'conditionalEventDefinition',
      'none',
    ]) {
      for (const item of eventItems) {
        if (item.visibleWhen !== undefined) {
          expect(typeof item.visibleWhen({ eventDefinition: def as never })).toBe('boolean')
        }
      }
    }
    expect(propertiesFor('sendTask').map((item) => item.key)).toContain('messageRef')
    expect(propertiesFor('receiveTask').map((item) => item.key)).toContain('messageRef')
  })

  it('流程级属性校验：变量声明解析 / 类型递归 / 名称上限与声明列表防御', () => {
    expect(validateProperties('process', {}).valid).toBe(true)
    expect(validateProperties('process', { variables: 123 as never }).valid).toBe(true)
    expect(validateProperties('process', { variables: 'x'.repeat(4001) }).valid).toBe(false)
    expect(validateProperties('process', { variables: '{"a":"number"}' }).valid).toBe(true)
    expect(validateProperties('process', { variables: '{"form":"string"}' }).valid).toBe(false)
    expect(validateProperties('process', { variables: '{"1bad":"string"}' }).valid).toBe(false)
    expect(validateProperties('process', { variables: '{"a":"unknown"}' }).valid).toBe(false)
    const many = Object.fromEntries(Array.from({ length: 101 }, (_, index) => [`v${index}`, 'string']))
    expect(validateProperties('process', { variables: JSON.stringify(many) }).errors.some((error) => error.message.includes('数量超过上限'))).toBe(true)

    const deepNested = '{"a":' + '{"type":"list","item":'.repeat(10) + '"string"' + '}'.repeat(10) + '}'
    expect(validateProperties('process', { variables: deepNested }).valid).toBe(false)
    const objectFields = '{"a":{"type":"object","fields":{"x":"number","y":{"type":"list","item":"string"}}}}'
    expect(validateProperties('process', { variables: objectFields }).valid).toBe(true)
    const badFieldKey = '{"a":{"type":"object","fields":{"1bad":"string"}}}'
    expect(validateProperties('process', { variables: badFieldKey }).valid).toBe(false)
    const badFieldType = '{"a":{"type":"object","fields":{"x":"bad"}}}'
    expect(validateProperties('process', { variables: badFieldType }).valid).toBe(false)
    const objectNoFields = '{"a":{"type":"object"}}'
    expect(validateProperties('process', { variables: objectNoFields }).valid).toBe(true)
    const listNoItem = '{"a":{"type":"list"}}'
    expect(validateProperties('process', { variables: listNoItem }).valid).toBe(true)
    const listBadItem = '{"a":{"type":"list","item":"bad"}}'
    expect(validateProperties('process', { variables: listBadItem }).valid).toBe(false)
    for (const bad of ['{"a":1}', '{"a":null}', '{"a":[]}', '{"a":{}}']) {
      expect(validateProperties('process', { variables: bad }).valid).toBe(false)
    }

    expect(validateProperties('process', { declarations: 'x' as never }).valid).toBe(true)
    const declResult = validateProperties('process', {
      declarations: [null, 'x', { id: 1, name: 2 }] as never,
    })
    expect(declResult.errors.some((error) => error.code === 'MISSING_REQUIRED_ATTRIBUTE')).toBe(true)
    expect(validateProperties('businessRuleTask' as never, {}).valid).toBe(true)
  })

  it('节点级属性校验：必填 / 长度 / 枚举 / 超时 / JSON / 循环 / 脚本', () => {
    expect(validateProperties('task', {}).errors.some((error) => error.property === 'name')).toBe(true)
    expect(validateProperties('task', { name: 'a'.repeat(129) }).errors.some((error) => error.message.includes('128'))).toBe(true)
    expect(validateProperties('userTask', { ...validUser(), assigneeSource: 'bad' as never }).errors.some((error) => error.code === 'INVALID_ATTRIBUTE_VALUE')).toBe(true)
    expect(validateProperties('userTask', { ...validUser(), assigneeValue: '' }).errors.some((error) => error.property === 'assigneeValue')).toBe(true)
    expect(validateProperties('userTask', { ...validUser(), assigneeValue: 'a'.repeat(256) }).valid).toBe(false)
    expect(validateProperties('userTask', { ...validUser(), multiRule: undefined as never }).errors.some((error) => error.code === 'MISSING_REQUIRED_ATTRIBUTE')).toBe(true)
    expect(validateProperties('userTask', { ...validUser(), multiRule: 'bad' as never }).errors.some((error) => error.code === 'INVALID_ATTRIBUTE_VALUE')).toBe(true)
    expect(validateProperties('userTask', { ...validUser(), timeoutValue: 100001 }).valid).toBe(false)
    expect(validateProperties('userTask', { ...validUser(), timeoutValue: 1, timeoutUnit: 'hour' }).valid).toBe(true)
    expect(validateProperties('userTask', { ...validUser(), nameI18n: 123 as never }).valid).toBe(false)
    expect(validateProperties('userTask', { ...validUser(), nameI18n: '   ' }).valid).toBe(true)
    expect(validateProperties('userTask', { ...validUser(), formFields: 123 as never }).valid).toBe(false)
    expect(validateProperties('userTask', { ...validUser(), formFields: '   ' }).valid).toBe(true)

    expect(validateProperties('task', { name: '任务', loopType: 'standard', loopMaximum: 0 }).valid).toBe(false)
    expect(validateProperties('task', { name: '任务', loopType: 'standard', loopCondition: 'a > 1' }).valid).toBe(true)
    expect(validateProperties('task', { name: '任务', loopType: 'standard', loopMaximum: 2, loopCondition: '(a' }).errors.some((error) => error.code === 'EXPRESSION_SYNTAX_ERROR')).toBe(true)
    expect(validateProperties('task', { name: '任务', loopType: 'parallel', loopCardinality: '2', completionCondition: 'a > 1' }).valid).toBe(true)
    expect(validateProperties('task', { name: '任务', loopType: 'sequential', loopDataInputRef: 'items', completionCondition: '(a > 1' }).errors.some((error) => error.code === 'EXPRESSION_SYNTAX_ERROR')).toBe(true)
    expect(validateProperties('task', { name: '任务', loopType: 'none' }).valid).toBe(true)

    expect(validateProperties('serviceTask', { name: '服务', handlerKey: 'platform.echo', inputMapping: '{"bad key":1}' }).valid).toBe(false)
    expect(validateProperties('serviceTask', { name: '服务', handlerKey: 'platform.echo', inputMapping: '{"value":{"$var":"1bad"}}' }).valid).toBe(false)
    expect(validateProperties('serviceTask', { name: '服务', handlerKey: 'platform.echo', inputMapping: '{"a":{"b":"ok"}}' }).valid).toBe(true)
    expect(validateProperties('serviceTask', { name: '服务', handlerKey: 'platform.echo', inputMapping: `{"a":"${'x'.repeat(2000)}"}` }).errors.some((error) => error.message.includes('长度上限'))).toBe(true)
    expect(validateProperties('serviceTask', { name: '服务', handlerKey: 'platform.echo', outputMapping: '{"echo":"ok"}' }).valid).toBe(true)
    expect(validateProperties('serviceTask', { name: '服务', handlerKey: 'platform.echo', outputMapping: '{"echo":"1bad"}' }).valid).toBe(false)

    expect(validateProperties('scriptTask', { name: '脚本', script: 'form = 1' }).errors.some((error) => error.code === 'EXPRESSION_INVALID_ASSIGNMENT')).toBe(true)
    expect(validateProperties('scriptTask', { name: '脚本', script: '(a' }).errors.some((error) => error.code === 'EXPRESSION_SYNTAX_ERROR')).toBe(true)
    expect(validateProperties('scriptTask', { name: '脚本', script: 'a)' }).errors.some((error) => error.code === 'EXPRESSION_SYNTAX_ERROR')).toBe(true)
    expect(validateProperties('scriptTask', { name: '脚本', script: Array.from({ length: 51 }, (_, index) => `x${index} = 1`).join('\n') }).errors.some((error) => error.code === 'EXPRESSION_TOO_COMPLEX')).toBe(true)
    expect(validateProperties('scriptTask', { name: '脚本', script: ' '.repeat(8001) }).errors.some((error) => error.message.includes('不能为空') || error.code === 'MISSING_REQUIRED_ATTRIBUTE')).toBe(true)
    expect(validateProperties('scriptTask', { name: '脚本', script: 'x = 1' + ' '.repeat(8000) }).errors.some((error) => error.code === 'EXPRESSION_TOO_LONG')).toBe(true)
    expect(validateProperties('scriptTask', { name: '脚本', script: 'x = 1', scriptFormat: 'bms_expression' }).valid).toBe(true)
    expect(validateProperties('boundaryEvent', { name: '边界', eventDefinition: 'none', attachedToRef: 'u' }).valid).toBe(false)
    expect(validateProperties('boundaryEvent', { name: '边界', eventDefinition: 'timerEventDefinition' }).errors.some((error) => error.property === 'attachedToRef')).toBe(true)
    expect(validateProperties('sequenceFlow', { name: '流' }).valid).toBe(true)
  })

  it('版本推进 / 幂等键 / 空入参归一兼容', () => {
    expect(nextVersion(1)).toBe(2)
    expect(nextVersion(Number.NaN)).toBe(1)
    expect(nextVersion(Number.POSITIVE_INFINITY)).toBe(1)
    expect(nextVersion(-3)).toBe(1)
    expect(nextVersion(2.9)).toBe(3)
    expect(deriveModelerKey(undefined as unknown as string, 1, { elements: [], flows: [] })).toMatch(/^wfd:[0-9a-f]{8}$/)
    expect(equivalentBpmnStructure(minimalFlow(), minimalFlow().replace(/\n/g, ''))).toBe(true)
  })
})

/** 合法用户任务属性基线。 */
function validUser(): Record<string, unknown> {
  return { name: '审批', assigneeSource: 'user', assigneeValue: '1', multiRule: 'any' }
}

/** 构造最小合规用户任务流程。 */
function userTaskXml(attrs: string, children = ''): string {
  return xmlWithProcess(
    `<bpmn:startEvent id="s" /><bpmn:userTask id="u" ${attrs}>${children}</bpmn:userTask><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="u" /><bpmn:sequenceFlow id="f2" sourceRef="u" targetRef="e" />`,
  )
}

const USER_ATTRS = 'name="审批" bms:assigneeSource="user" bms:assigneeValue="1" bms:multiRule="any"'

/** 构造最小合规服务任务流程。 */
function serviceTaskXml(attrs: string, extra = ''): string {
  return xmlWithProcess(
    `<bpmn:startEvent id="s" /><bpmn:serviceTask id="svc" ${attrs} /><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="svc" /><bpmn:sequenceFlow id="f2" sourceRef="svc" targetRef="e" />${extra}`,
  )
}

/** 构造处理器描述符。 */
function makeHandler(
  handlerKey: string,
  inputFields: { name: string; type: string; required?: boolean }[] = [],
  outputFields: string[] = [],
): ModelerServiceTaskHandler {
  return {
    handlerKey,
    name: handlerKey,
    description: '测试处理器',
    implementation: 'in_process',
    inputFields: inputFields.map((field) => ({
      name: field.name,
      type: field.type,
      required: field.required === true,
      description: field.name,
    })),
    outputFields: outputFields.map((name) => ({ name, type: 'any', required: false, description: name })),
    timeoutSeconds: 5,
    errorPolicy: 'fail',
    maxRetries: 0,
    retryBackoffSeconds: 0,
    rateLimitPerMinute: 0,
    sensitiveInputFields: [],
  }
}

describe('全量结构校验：命名空间 / 元素 / 声明 / 流程选择', () => {
  it('DMN 与未知命名空间（元素与属性）、扩展属性白名单与备用前缀', () => {
    const head =
      '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" xmlns:bms="http://bms.local/schema/bpmn" xmlns:x="http://bms.local/schema/bpmn" xmlns:dmn="http://www.omg.org/spec/DMN/20191111/MODEL" xmlns:ext="http://ext.local" xmlns:o="http://other.local">'
    const xml = [
      head,
      '  <dmn:decision id="nsDmn" />',
      '  <ext:foo id="nsExt" />',
      '  <bpmn:process id="P" isExecutable="true">',
      '    <bpmn:decision id="d2" />',
      '    <bpmn:startEvent id="s" dmn:bar="1" />',
      '    <bpmn:task id="t" o:foo="1" foo:bar="2" />',
      '    <bpmn:startEvent id="s3" bms:foo="1" />',
      '    <bpmn:userTask id="alt" name="备选" x:assigneeSource="user" x:assigneeValue="1" x:multiRule="any" />',
      '    <bpmn:endEvent id="e" />',
      '    <bpmn:sequenceFlow id="f" sourceRef="s" targetRef="e" />',
      '  </bpmn:process>',
      FOOT,
    ].join('\n')
    const result = validateBpmnStructure(xml)
    expect(result.errors.some((error) => error.code === 'DMN_UNSUPPORTED' && error.elementId === 'nsDmn')).toBe(true)
    expect(result.errors.some((error) => error.code === 'DMN_UNSUPPORTED' && error.elementId === 'd2')).toBe(true)
    expect(result.errors.some((error) => error.code === 'DMN_UNSUPPORTED' && error.elementId === 's' && error.property === 'dmn:bar')).toBe(true)
    expect(result.errors.some((error) => error.code === 'UNSUPPORTED_NAMESPACE' && error.elementId === 'nsExt')).toBe(true)
    expect(result.errors.some((error) => error.code === 'UNSUPPORTED_NAMESPACE' && error.elementId === 't' && error.property === 'o:foo')).toBe(true)
    expect(result.errors.some((error) => error.code === 'UNSUPPORTED_ATTRIBUTE' && error.elementId === 's3')).toBe(true)
    expect(result.errors.some((error) => error.code === 'UNSUPPORTED_ATTRIBUTE' && error.property?.startsWith('bms:x'))).toBe(false)
    expect(result.errors.some((error) => error.code === 'UNSUPPORTED_ATTRIBUTE' && error.elementId === 'alt')).toBe(false)

    // 未声明 xmlns:bms 但使用 bms 前缀仍按平台扩展属性识别
    const noDecl = [
      '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL">',
      '  <bpmn:process id="P" isExecutable="true">',
      '    <bpmn:startEvent id="s" />',
      '    <bpmn:userTask id="u" name="审批" bms:assigneeSource="user" bms:assigneeValue="1" bms:multiRule="any" />',
      '    <bpmn:endEvent id="e" />',
      '    <bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="u" />',
      '    <bpmn:sequenceFlow id="f2" sourceRef="u" targetRef="e" />',
      '  </bpmn:process>',
      '</bpmn:definitions>',
    ].join('\n')
    expect(validateBpmnStructure(noDecl).valid).toBe(true)
  })

  it('声明缺标识 / 缺名称 / 最多错误截断', () => {
    const xml = xmlWithProcess(
      `<bpmn:message name="无标识" /><bpmn:signal id="sig" /><bpmn:correlationProperty id="cp" name="相关" /><bpmn:startEvent id="s" /><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f" sourceRef="s" targetRef="e" />`,
    )
    const result = validateBpmnStructure(xml)
    expect(result.errors.some((error) => error.code === 'MISSING_REQUIRED_ATTRIBUTE' && error.property === 'id')).toBe(true)
    expect(result.errors.some((error) => error.code === 'MISSING_REQUIRED_ATTRIBUTE' && error.property === 'name' && error.elementId === 'sig')).toBe(true)

    const tasks = Array.from({ length: 40 }, (_, index) => `<bpmn:userTask id="u${index}" />`).join('')
    const many = xmlWithProcess(`<bpmn:startEvent id="s" />${tasks}<bpmn:endEvent id="e" />`)
    const capped = validateBpmnStructure(many)
    expect(capped.errors).toHaveLength(100)
    expect(capped.errorsTruncated).toBe(true)
  })

  it('流程选择：跳过不可执行流程，多流程均可执行时取首个', () => {
    const xml = [
      HEAD,
      '  <bpmn:process id="P1" isExecutable="false">',
      '    <bpmn:startEvent id="a1" /><bpmn:endEvent id="a2" /><bpmn:sequenceFlow id="af" sourceRef="a1" targetRef="a2" />',
      '  </bpmn:process>',
      '  <bpmn:process id="P2" isExecutable="true" bms:variables="{\\"bad\\":\\"x\\"}">',
      '    <bpmn:startEvent id="b1" /><bpmn:endEvent id="b2" /><bpmn:sequenceFlow id="bf" sourceRef="b1" targetRef="b2" />',
      '  </bpmn:process>',
      '  <bpmn:process id="P3" isExecutable="true">',
      '    <bpmn:startEvent id="c1" /><bpmn:endEvent id="c2" /><bpmn:sequenceFlow id="cf" sourceRef="c1" targetRef="c2" />',
      '  </bpmn:process>',
      FOOT,
    ].join('\n')
    const result = validateBpmnStructure(xml)
    expect(result.errors.some((error) => error.elementId === 'P2' && error.elementType === 'process')).toBe(true)
    expect(result.errors.some((error) => error.elementId === 'P3')).toBe(false)
  })

  it('变量声明非法时错误附带流程定位', () => {
    const xml = xmlWithProcess(
      '<bpmn:startEvent id="s" /><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f" sourceRef="s" targetRef="e" />',
      'id="P" isExecutable="true" bms:variables="{&quot;a&quot;:&quot;bad&quot;}"',
    )
    const result = validateBpmnStructure(xml)
    expect(result.errors).toEqual(
      expect.arrayContaining([
        expect.objectContaining({ code: 'INVALID_ATTRIBUTE_VALUE', elementId: 'P', elementType: 'process' }),
      ]),
    )
  })
})

describe('全量结构校验：作用域 / 网关 / 事件 / 循环 / 任务', () => {
  it('子流程 / 事务 / 特化子流程 / 事件子流程', () => {
    const valid = [
      HEAD,
      '  <bpmn:process id="P" isExecutable="true">',
      '    <bpmn:startEvent id="s" />',
      '    <bpmn:subProcess id="sub">',
      '      <bpmn:startEvent id="ss" /><bpmn:endEvent id="se" /><bpmn:sequenceFlow id="sf" sourceRef="ss" targetRef="se" />',
      '    </bpmn:subProcess>',
      '    <bpmn:transaction id="tx">',
      '      <bpmn:startEvent id="ts" /><bpmn:endEvent id="te" /><bpmn:sequenceFlow id="tf" sourceRef="ts" targetRef="te" />',
      '    </bpmn:transaction>',
      '    <bpmn:adHocSubProcess id="adhoc">',
      '      <bpmn:completionCondition>a &gt; 1</bpmn:completionCondition>',
      '    </bpmn:adHocSubProcess>',
      '    <bpmn:endEvent id="e" />',
      '    <bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="sub" />',
      '    <bpmn:sequenceFlow id="f2" sourceRef="sub" targetRef="tx" />',
      '    <bpmn:sequenceFlow id="f3" sourceRef="tx" targetRef="adhoc" />',
      '    <bpmn:sequenceFlow id="f4" sourceRef="adhoc" targetRef="e" />',
      '  </bpmn:process>',
      FOOT,
    ].join('\n')
    expect(validateBpmnStructure(valid)).toEqual({ valid: true, errors: [], source: 'structure' })

    const badAdHoc = xmlWithProcess(
      '<bpmn:startEvent id="s" /><bpmn:adHocSubProcess id="adhoc" ordering="sequential"><bpmn:startEvent id="bad" /></bpmn:adHocSubProcess><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="adhoc" /><bpmn:sequenceFlow id="f2" sourceRef="adhoc" targetRef="e" />',
    )
    const badAdHocResult = validateBpmnStructure(badAdHoc)
    expect(badAdHocResult.errors.some((error) => error.message.includes('不允许包含开始'))).toBe(true)
    expect(badAdHocResult.errors.some((error) => error.property === 'ordering')).toBe(true)
    expect(badAdHocResult.errors.some((error) => error.property === 'completionCondition')).toBe(true)

    const badTx = xmlWithProcess(
      '<bpmn:startEvent id="s" /><bpmn:transaction id="tx"><bpmn:startEvent id="ts" /></bpmn:transaction><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="tx" /><bpmn:sequenceFlow id="f2" sourceRef="tx" targetRef="e" />',
    )
    expect(validateBpmnStructure(badTx).errors.some((error) => error.message.includes('恰有一个开始事件'))).toBe(true)

    const eventSub = (startChild: string) =>
      xmlWithProcess(
        `<bpmn:startEvent id="s" /><bpmn:subProcess id="sub" triggeredByEvent="true"><bpmn:startEvent id="ss">${startChild}</bpmn:startEvent><bpmn:endEvent id="se" /><bpmn:sequenceFlow id="sf" sourceRef="ss" targetRef="se" /></bpmn:subProcess><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="sub" /><bpmn:sequenceFlow id="f2" sourceRef="sub" targetRef="e" />`,
      )
    expect(
      validateBpmnStructure(eventSub('')).errors.some((error) => error.message.includes('事件子流程开始事件')),
    ).toBe(true)
    expect(
      validateBpmnStructure(eventSub('<bpmn:errorEventDefinition />')).errors.some((error) =>
        error.message.includes('事件子流程开始事件'),
      ),
    ).toBe(true)
    const validEventSub = [
      HEAD,
      '  <bpmn:message id="m1" name="消息" />',
      '  <bpmn:process id="P" isExecutable="true">',
      '    <bpmn:startEvent id="s" />',
      '    <bpmn:subProcess id="sub" triggeredByEvent="true">',
      '      <bpmn:startEvent id="ss"><bpmn:messageEventDefinition messageRef="m1" /></bpmn:startEvent>',
      '      <bpmn:endEvent id="se" />',
      '      <bpmn:sequenceFlow id="sf" sourceRef="ss" targetRef="se" />',
      '    </bpmn:subProcess>',
      '    <bpmn:endEvent id="e" />',
      '    <bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="sub" />',
      '    <bpmn:sequenceFlow id="f2" sourceRef="sub" targetRef="e" />',
      '  </bpmn:process>',
      FOOT,
    ].join('\n')
    expect(validateBpmnStructure(validEventSub).valid).toBe(true)
  })

  it('默认流 / 网关条件 / 事件网关连线', () => {
    const baseHead = HEAD
    const validGateway = [
      baseHead,
      '  <bpmn:process id="P" isExecutable="true">',
      '    <bpmn:startEvent id="s" />',
      '    <bpmn:exclusiveGateway id="gw" default="df" />',
      '    <bpmn:task id="a" />',
      '    <bpmn:task id="b" />',
      '    <bpmn:endEvent id="e" />',
      '    <bpmn:sequenceFlow id="f0" sourceRef="s" targetRef="gw" />',
      '    <bpmn:sequenceFlow id="f1" sourceRef="gw" targetRef="a"><bpmn:conditionExpression>amount &gt; 0</bpmn:conditionExpression></bpmn:sequenceFlow>',
      '    <bpmn:sequenceFlow id="df" sourceRef="gw" targetRef="b" />',
      '    <bpmn:sequenceFlow id="f2" sourceRef="a" targetRef="e" />',
      '    <bpmn:sequenceFlow id="f3" sourceRef="b" targetRef="e" />',
      '  </bpmn:process>',
      FOOT,
    ].join('\n')
    expect(validateBpmnStructure(validGateway).valid).toBe(true)

    const defaultNotGateway = xmlWithProcess(
      '<bpmn:startEvent id="s" /><bpmn:task id="t" default="f2" /><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="t" /><bpmn:sequenceFlow id="f2" sourceRef="t" targetRef="e" />',
    )
    expect(validateBpmnStructure(defaultNotGateway).errors.some((error) => error.code === 'DEFAULT_FLOW_INVALID')).toBe(true)

    const defaultMissing = xmlWithProcess(
      '<bpmn:startEvent id="s" /><bpmn:exclusiveGateway id="gw" default="nope" /><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="gw" /><bpmn:sequenceFlow id="f2" sourceRef="gw" targetRef="e" />',
    )
    expect(validateBpmnStructure(defaultMissing).errors.some((error) => error.code === 'DEFAULT_FLOW_INVALID')).toBe(true)

    const defaultWrongSource = xmlWithProcess(
      '<bpmn:startEvent id="s" /><bpmn:exclusiveGateway id="gw" default="f1" /><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="gw" /><bpmn:sequenceFlow id="f2" sourceRef="gw" targetRef="e" />',
    )
    expect(validateBpmnStructure(defaultWrongSource).errors.some((error) => error.code === 'DEFAULT_FLOW_INVALID')).toBe(true)

    const defaultWithCondition = xmlWithProcess(
      '<bpmn:startEvent id="s" /><bpmn:exclusiveGateway id="gw" default="f2" /><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="gw" /><bpmn:sequenceFlow id="f2" sourceRef="gw" targetRef="e"><bpmn:conditionExpression>a &gt; 0</bpmn:conditionExpression></bpmn:sequenceFlow>',
    )
    expect(validateBpmnStructure(defaultWithCondition).errors.some((error) => error.code === 'DEFAULT_FLOW_INVALID')).toBe(true)

    const badCondition = xmlWithProcess(
      '<bpmn:startEvent id="s" /><bpmn:exclusiveGateway id="gw" /><bpmn:task id="a" /><bpmn:task id="b" /><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f0" sourceRef="s" targetRef="gw" /><bpmn:sequenceFlow id="f1" sourceRef="gw" targetRef="a"><bpmn:conditionExpression>(amount &gt; 0</bpmn:conditionExpression></bpmn:sequenceFlow><bpmn:sequenceFlow id="f2" sourceRef="gw" targetRef="b"><bpmn:conditionExpression>amount &gt; 0</bpmn:conditionExpression></bpmn:sequenceFlow><bpmn:sequenceFlow id="f3" sourceRef="a" targetRef="e" /><bpmn:sequenceFlow id="f4" sourceRef="b" targetRef="e" />',
    )
    const badConditionResult = validateBpmnStructure(badCondition)
    expect(badConditionResult.errors.some((error) => error.code === 'EXPRESSION_SYNTAX_ERROR' && error.property === 'conditionExpression')).toBe(true)
    expect(badConditionResult.errors.some((error) => error.code === 'CONDITION_REQUIRED')).toBe(false)

    const validEventGateway = [
      HEAD,
      '  <bpmn:signal id="sig1" name="信号" />',
      '  <bpmn:process id="P" isExecutable="true">',
      '    <bpmn:startEvent id="s" />',
      '    <bpmn:eventBasedGateway id="eg" />',
      '    <bpmn:intermediateCatchEvent id="ic1"><bpmn:timerEventDefinition><bpmn:timeDuration>PT1H</bpmn:timeDuration></bpmn:timerEventDefinition></bpmn:intermediateCatchEvent>',
      '    <bpmn:intermediateCatchEvent id="ic2"><bpmn:signalEventDefinition signalRef="sig1" /></bpmn:intermediateCatchEvent>',
      '    <bpmn:endEvent id="e" />',
      '    <bpmn:sequenceFlow id="f0" sourceRef="s" targetRef="eg" />',
      '    <bpmn:sequenceFlow id="f1" sourceRef="eg" targetRef="ic1" />',
      '    <bpmn:sequenceFlow id="f2" sourceRef="eg" targetRef="ic2" />',
      '    <bpmn:sequenceFlow id="f3" sourceRef="ic1" targetRef="e" />',
      '    <bpmn:sequenceFlow id="f4" sourceRef="ic2" targetRef="e" />',
      '  </bpmn:process>',
      FOOT,
    ].join('\n')
    expect(validateBpmnStructure(validEventGateway).valid).toBe(true)

    const badEventGateway = xmlWithProcess(
      '<bpmn:startEvent id="s" /><bpmn:eventBasedGateway id="eg" /><bpmn:task id="t" /><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f0" sourceRef="s" targetRef="eg" /><bpmn:sequenceFlow id="f1" sourceRef="eg" targetRef="t"><bpmn:conditionExpression>a &gt; 0</bpmn:conditionExpression></bpmn:sequenceFlow><bpmn:sequenceFlow id="f2" sourceRef="t" targetRef="e" />',
    )
    const badEventGatewayResult = validateBpmnStructure(badEventGateway)
    expect(badEventGatewayResult.errors.some((error) => error.code === 'INVALID_CONNECTION')).toBe(true)
    expect(badEventGatewayResult.errors.some((error) => error.code === 'CONDITION_NOT_ALLOWED')).toBe(true)
  })

  it('事件定义 / 边界 / 取消 / 定时 / 条件与引用校验', () => {
    const boundaryFlow = (boundaryAttrs: string, defs: string) =>
      xmlWithProcess(
        `<bpmn:startEvent id="s" /><bpmn:userTask id="u" ${USER_ATTRS} /><bpmn:boundaryEvent id="b" ${boundaryAttrs}>${defs}</bpmn:boundaryEvent><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="u" /><bpmn:sequenceFlow id="f2" sourceRef="u" targetRef="e" /><bpmn:sequenceFlow id="f3" sourceRef="b" targetRef="e" />`,
      )
    expect(
      validateBpmnStructure(boundaryFlow('', '<bpmn:messageEventDefinition messageRef="m1" />')).errors.some(
        (error) => error.property === 'attachedToRef',
      ),
    ).toBe(true)
    expect(
      validateBpmnStructure(boundaryFlow('attachedToRef="missing"', '<bpmn:messageEventDefinition messageRef="m1" />')).errors.some(
        (error) => error.message.includes('挂载到存在的活动节点'),
      ),
    ).toBe(true)
    const attachedToGateway = xmlWithProcess(
      '<bpmn:startEvent id="s" /><bpmn:exclusiveGateway id="gw" /><bpmn:boundaryEvent id="b" attachedToRef="gw"><bpmn:messageEventDefinition messageRef="m1" /></bpmn:boundaryEvent><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="gw" /><bpmn:sequenceFlow id="f2" sourceRef="gw" targetRef="e" /><bpmn:sequenceFlow id="f3" sourceRef="b" targetRef="e" />',
    )
    expect(validateBpmnStructure(attachedToGateway).errors.some((error) => error.message.includes('挂载目标必须为活动节点'))).toBe(true)
    expect(
      validateBpmnStructure(boundaryFlow('attachedToRef="u" cancelActivity="maybe"', '<bpmn:messageEventDefinition messageRef="m1" />')).errors.some(
        (error) => error.property === 'cancelActivity',
      ),
    ).toBe(true)

    const eventDefs = (defs: string) =>
      validateBpmnStructure(xmlWithProcess(`<bpmn:startEvent id="s"><bpmn:${defs} /></bpmn:startEvent><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f" sourceRef="s" targetRef="e" />`))
    expect(eventDefs('linkEventDefinition').errors.some((error) => error.code === 'UNSUPPORTED_ELEMENT')).toBe(true)
    expect(eventDefs('compensateEventDefinition').errors.some((error) => error.code === 'UNSUPPORTED_ELEMENT')).toBe(true)
    expect(eventDefs('weirdEventDefinition').errors.some((error) => error.code === 'EVENT_CONFIG_INVALID')).toBe(true)
    expect(eventDefs('errorEventDefinition').errors.some((error) => error.message.includes('不允许事件定义'))).toBe(true)
    expect(eventDefs('timerEventDefinition').errors.some((error) => error.property === 'timerEventDefinition')).toBe(true)

    const timerEmptyText = xmlWithProcess(
      '<bpmn:startEvent id="s"><bpmn:timerEventDefinition><bpmn:timeDate>   </bpmn:timeDate></bpmn:timerEventDefinition></bpmn:startEvent><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f" sourceRef="s" targetRef="e" />',
    )
    expect(validateBpmnStructure(timerEmptyText).errors.some((error) => error.property === 'timerEventDefinition')).toBe(true)
    const timerMultiple = xmlWithProcess(
      '<bpmn:startEvent id="s"><bpmn:timerEventDefinition><bpmn:timeDate>2026-01-01T00:00:00Z</bpmn:timeDate><bpmn:timeDuration>PT1H</bpmn:timeDuration></bpmn:timerEventDefinition></bpmn:startEvent><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f" sourceRef="s" targetRef="dummy" />',
    )
    expect(validateBpmnStructure(timerMultiple).errors.some((error) => error.property === 'timerEventDefinition')).toBe(true)

    const conditional = (inner: string) =>
      validateBpmnStructure(
        xmlWithProcess(
          `<bpmn:startEvent id="s"><bpmn:conditionalEventDefinition>${inner}</bpmn:conditionalEventDefinition></bpmn:startEvent><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f" sourceRef="s" targetRef="e" />`,
        ),
      )
    expect(conditional('<bpmn:condition>a &gt; 1</bpmn:condition>').valid).toBe(true)
    expect(conditional('').errors.some((error) => error.message.includes('条件事件须配置非空条件'))).toBe(true)
    expect(conditional('<bpmn:condition>(a</bpmn:condition>').errors.some((error) => error.code === 'EXPRESSION_SYNTAX_ERROR')).toBe(true)

    const refXml = (def: string) =>
      xmlWithProcess(
        `<bpmn:startEvent id="s"><bpmn:messageEventDefinition ${def} /></bpmn:startEvent><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f" sourceRef="s" targetRef="e" />`,
      )
    expect(validateBpmnStructure(refXml('')).errors.some((error) => error.message.includes('缺少 messageRef'))).toBe(true)
    expect(validateBpmnStructure(refXml('messageRef="absent"')).errors.some((error) => error.code === 'REFERENCE_NOT_FOUND')).toBe(true)
    expect(
      validateBpmnStructure(`${HEAD.replace(FOOT, '')}<bpmn:message id="m1" name="消息" /><bpmn:process id="P" isExecutable="true"><bpmn:startEvent id="s"><bpmn:messageEventDefinition messageRef="m1" /></bpmn:startEvent><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f" sourceRef="s" targetRef="e" /></bpmn:process></bpmn:definitions>`).valid,
    ).toBe(true)

    const cancelNonBoundary = xmlWithProcess(
      '<bpmn:startEvent id="s" /><bpmn:endEvent id="e"><bpmn:cancelEventDefinition /></bpmn:endEvent><bpmn:sequenceFlow id="f" sourceRef="s" targetRef="e" />',
    )
    expect(validateBpmnStructure(cancelNonBoundary).errors.some((error) => error.message.includes('仅允许用于边界事件'))).toBe(true)
    expect(
      validateBpmnStructure(boundaryFlow('attachedToRef="u"', '<bpmn:cancelEventDefinition />')).errors.some((error) =>
        error.message.includes('仅允许挂在事务子流程'),
      ),
    ).toBe(true)
    expect(
      validateBpmnStructure(boundaryFlow('', '<bpmn:cancelEventDefinition />')).errors.some((error) => error.property === 'attachedToRef'),
    ).toBe(true)
    const cancelTransaction = [
      HEAD,
      '  <bpmn:process id="P" isExecutable="true">',
      '    <bpmn:startEvent id="s" />',
      '    <bpmn:transaction id="tx">',
      '      <bpmn:startEvent id="ts" /><bpmn:endEvent id="te" /><bpmn:sequenceFlow id="tf" sourceRef="ts" targetRef="te" />',
      '    </bpmn:transaction>',
      '    <bpmn:boundaryEvent id="b" attachedToRef="tx"><bpmn:cancelEventDefinition /></bpmn:boundaryEvent>',
      '    <bpmn:endEvent id="e" />',
      '    <bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="tx" />',
      '    <bpmn:sequenceFlow id="f2" sourceRef="tx" targetRef="e" />',
      '    <bpmn:sequenceFlow id="f3" sourceRef="b" targetRef="e" />',
      '  </bpmn:process>',
      FOOT,
    ].join('\n')
    expect(validateBpmnStructure(cancelTransaction).valid).toBe(true)

    const plainBoundary = xmlWithProcess(
      '<bpmn:startEvent id="s" /><bpmn:task id="t" /><bpmn:boundaryEvent id="b" attachedToRef="t" /><bpmn:intermediateCatchEvent id="ic" /><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="t" /><bpmn:sequenceFlow id="f2" sourceRef="t" targetRef="e" />',
    )
    const plainResult = validateBpmnStructure(plainBoundary)
    expect(plainResult.errors.some((error) => error.elementId === 'b' && error.property === 'eventDefinition')).toBe(true)
    expect(plainResult.errors.some((error) => error.elementId === 'ic' && error.property === 'eventDefinition')).toBe(true)
  })

  it('用户任务属性校验全覆盖', () => {
    const errorsOf = (attrs: string, children = '') => validateBpmnStructure(userTaskXml(attrs, children)).errors
    expect(errorsOf('bms:assigneeSource="user" bms:assigneeValue="1" bms:multiRule="any"').some((error) => error.property === 'name')).toBe(true)
    expect(errorsOf('name="   " bms:assigneeSource="user" bms:assigneeValue="1" bms:multiRule="any"').some((error) => error.message.includes('节点名称'))).toBe(true)
    expect(errorsOf(`name="${'a'.repeat(129)}" bms:assigneeSource="user" bms:assigneeValue="1" bms:multiRule="any"`).some((error) => error.message.includes('128'))).toBe(true)
    expect(errorsOf('name="审批" bms:assigneeValue="1" bms:multiRule="any"').some((error) => error.property === 'bms:assigneeSource')).toBe(true)
    expect(errorsOf('name="审批" bms:assigneeSource="bad" bms:assigneeValue="1" bms:multiRule="any"').some((error) => error.message.includes('审批人来源取值非法'))).toBe(true)
    expect(errorsOf('name="审批" bms:assigneeSource="user" bms:assigneeValue="  " bms:multiRule="any"').some((error) => error.property === 'bms:assigneeValue')).toBe(true)
    expect(errorsOf(`name="审批" bms:assigneeSource="user" bms:assigneeValue="${'a'.repeat(256)}" bms:multiRule="any"`).some((error) => error.message.includes('超长'))).toBe(true)
    expect(errorsOf('name="审批" bms:assigneeSource="user" bms:assigneeValue="a&#1;b" bms:multiRule="any"').some((error) => error.message.includes('控制字符'))).toBe(true)
    expect(errorsOf('name="审批" bms:assigneeSource="user" bms:assigneeValue="1"').some((error) => error.property === 'bms:multiRule')).toBe(true)
    expect(errorsOf('name="审批" bms:assigneeSource="user" bms:assigneeValue="1" bms:multiRule=""').some((error) => error.property === 'bms:multiRule')).toBe(true)
    expect(errorsOf('name="审批" bms:assigneeSource="user" bms:assigneeValue="1" bms:multiRule="bad"').some((error) => error.message.includes('多人规则取值非法'))).toBe(true)
    expect(errorsOf(`${USER_ATTRS} bms:timeoutValue="2"`).some((error) => error.property === 'bms:timeoutUnit')).toBe(true)
    expect(errorsOf(`${USER_ATTRS} bms:timeoutUnit="day"`).some((error) => error.property === 'bms:timeoutValue')).toBe(true)
    expect(errorsOf(`${USER_ATTRS} bms:timeoutValue="0" bms:timeoutUnit="week"`).some((error) => error.message.includes('1~100000'))).toBe(true)
    expect(errorsOf(`${USER_ATTRS} bms:timeoutValue="0" bms:timeoutUnit="week"`).some((error) => error.message.includes('超时单位'))).toBe(true)
    expect(errorsOf(`${USER_ATTRS} bms:timeoutValue="3" bms:timeoutUnit="hour"`).some((error) => error.property?.startsWith('bms:timeout'))).toBe(false)
    expect(errorsOf(`${USER_ATTRS} bms:notify="yes"`).some((error) => error.property === 'bms:notify')).toBe(true)
    expect(errorsOf(`${USER_ATTRS} bms:notify="true"`).some((error) => error.property === 'bms:notify')).toBe(false)
    expect(errorsOf(`${USER_ATTRS} bms:nameI18n="${'x'.repeat(2001)}"`).some((error) => error.message.includes('多语言超过'))).toBe(true)
    expect(errorsOf(`${USER_ATTRS} bms:nameI18n="{bad"`).some((error) => error.message.includes('合法 JSON 对象'))).toBe(true)
    expect(errorsOf(`${USER_ATTRS} bms:nameI18n='{"EN":"x"}'`).some((error) => error.message.includes('多语言项非法'))).toBe(true)
    expect(errorsOf(`${USER_ATTRS} bms:nameI18n='{"en":{"a":1}}'`).some((error) => error.message.includes('多语言项非法'))).toBe(true)
    expect(errorsOf(`${USER_ATTRS} bms:nameI18n='{"en":"${'x'.repeat(129)}"}'`).some((error) => error.message.includes('多语言项非法'))).toBe(true)
    expect(errorsOf(`${USER_ATTRS} bms:nameI18n='{"en-US":"Task"}'`).some((error) => error.property === 'bms:nameI18n')).toBe(false)
    expect(errorsOf(`${USER_ATTRS} bms:formFields="${'x'.repeat(2001)}"`).some((error) => error.message.includes('表单字段范围超过'))).toBe(true)
    expect(errorsOf(`${USER_ATTRS} bms:formFields="{bad"`).some((error) => error.message.includes('合法 JSON 对象'))).toBe(true)
    expect(errorsOf(`${USER_ATTRS} bms:formFields='{"1bad":"editable"}'`).some((error) => error.message.includes('表单字段配置非法'))).toBe(true)
    expect(errorsOf(`${USER_ATTRS} bms:formFields='{"amount":"weird"}'`).some((error) => error.message.includes('表单字段配置非法'))).toBe(true)
    expect(errorsOf(`${USER_ATTRS} bms:formFields='{"amount":"editable"}'`).some((error) => error.property === 'bms:formFields')).toBe(false)
  })

  it('脚本任务正文 / 格式校验', () => {
    const errorsOf = (inner: string, format = '') =>
      validateBpmnStructure(
        xmlWithProcess(
          `<bpmn:startEvent id="s" /><bpmn:scriptTask id="sc" name="脚本" ${format}>${inner}</bpmn:scriptTask><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="sc" /><bpmn:sequenceFlow id="f2" sourceRef="sc" targetRef="e" />`,
          'id="P" isExecutable="true" bms:variables="{&quot;x&quot;:&quot;number&quot;}"',
        ),
      ).errors
    expect(errorsOf('').some((error) => error.message.includes('恰有一个非空脚本正文'))).toBe(true)
    expect(errorsOf('<bpmn:script> </bpmn:script>').some((error) => error.message.includes('恰有一个非空脚本正文'))).toBe(true)
    expect(errorsOf('<bpmn:script>x = 1</bpmn:script><bpmn:script>y = 2</bpmn:script>').some((error) => error.message.includes('恰有一个非空脚本正文'))).toBe(true)
    expect(errorsOf('<bpmn:script>x = 1</bpmn:script>', 'scriptFormat="bms_expression"').some((error) => error.property === 'script')).toBe(false)
    expect(errorsOf('<bpmn:script>z = 1</bpmn:script>').some((error) => error.code === 'SCRIPT_UNSAFE')).toBe(true)
    expect(errorsOf('<bpmn:script>(a</bpmn:script>').some((error) => error.code === 'EXPRESSION_SYNTAX_ERROR')).toBe(true)
    expect(errorsOf('<bpmn:script>x = 1</bpmn:script>', 'scriptFormat="python"').some((error) => error.property === 'scriptFormat')).toBe(true)
  })

  it('服务任务处理器 / 映射 / 属性与类型校验', () => {
    const errorsOf = (attrs: string, handlers?: ModelerServiceTaskHandler[]) =>
      validateBpmnStructure(serviceTaskXml(attrs), handlers === undefined ? undefined : { handlers }).errors

    expect(errorsOf('').some((error) => error.property === 'bms:handlerKey')).toBe(true)
    expect(errorsOf('bms:handlerKey="  "').some((error) => error.message.includes('缺少必填处理器键'))).toBe(true)
    expect(errorsOf('bms:handlerKey="1bad"').some((error) => error.code === 'SERVICE_HANDLER_INVALID')).toBe(true)
    expect(errorsOf('bms:handlerKey="platform.echo"').some((error) => error.property === 'bms:handlerKey')).toBe(false)

    const echo = makeHandler('platform.echo', [{ name: 'value', type: 'any' }], ['echo'])
    expect(errorsOf('bms:handlerKey="platform.echo"', [echo]).some((error) => error.code === 'SERVICE_HANDLER_UNREGISTERED')).toBe(false)
    expect(errorsOf('bms:handlerKey="missing.key"', [echo]).some((error) => error.code === 'SERVICE_HANDLER_UNREGISTERED')).toBe(true)

    const requiredHandler = makeHandler('platform.req', [{ name: 'value', type: 'string', required: true }], ['echo'])
    expect(errorsOf('bms:handlerKey="platform.req"', [requiredHandler]).some((error) => error.message.includes('缺少必填入参'))).toBe(true)
    expect(
      errorsOf(`bms:handlerKey="platform.req" bms:inputMapping='{"value":"x"}'`, [requiredHandler]).some(
        (error) => error.property === 'bms:inputMapping',
      ),
    ).toBe(false)

    const badMappings = errorsOf(
      `bms:handlerKey="platform.echo" bms:inputMapping='{"bad key":1,"unknown":1,"value":{"$var":"1bad"}}' bms:outputMapping='{"nope":"ok","echo":"1bad"}'`,
      [echo],
    )
    expect(badMappings.some((error) => error.message.includes('入参映射键名非法'))).toBe(true)
    expect(badMappings.some((error) => error.message.includes('处理器入参未声明'))).toBe(true)
    expect(badMappings.some((error) => error.message.includes('变量引用路径非法'))).toBe(true)
    expect(badMappings.some((error) => error.message.includes('处理器出参未声明'))).toBe(true)
    expect(badMappings.some((error) => error.message.includes('出参映射目标变量名非法'))).toBe(true)

    const typedHandler = makeHandler(
      'platform.typed',
      [
        { name: 'anyField', type: 'any' },
        { name: 'strField', type: 'string' },
        { name: 'numField', type: 'number' },
        { name: 'boolField', type: 'boolean' },
        { name: 'listField', type: 'list' },
        { name: 'objField', type: 'object' },
        { name: 'dateField', type: 'date' },
        { name: 'reqField', type: 'string', required: true },
      ],
      ['echo'],
    )
    const mappingOk = `{"anyField":1,"strField":"x","numField":2,"boolField":true,"listField":[],"objField":{},"reqField":"y"}`
    expect(
      errorsOf(`bms:handlerKey="platform.typed" bms:inputMapping='${mappingOk}'`, [typedHandler]).some(
        (error) => error.property === 'bms:inputMapping',
      ),
    ).toBe(false)
    expect(
      errorsOf(`bms:handlerKey="platform.typed" bms:inputMapping='{"reqField":"y","dateField":"x"}'`, [typedHandler]).some(
        (error) => error.property === 'bms:inputMapping',
      ),
    ).toBe(true)
    const mappingWrong = `{"strField":1,"numField":"x","boolField":"x","listField":{},"objField":null}`
    const wrongErrors = errorsOf(`bms:handlerKey="platform.typed" bms:inputMapping='${mappingWrong}'`, [typedHandler])
    expect(wrongErrors.some((error) => error.message.includes('入参类型不符'))).toBe(true)
    expect(wrongErrors.some((error) => error.message.includes('缺少必填入参'))).toBe(true)
    expect(wrongErrors.some((error) => error.message.includes('处理器缺少必填入参'))).toBe(true)
    const mappingWrong2 = `{"anyField":[{"$var":"1bad"}],"objField":[]}`
    expect(errorsOf(`bms:handlerKey="platform.typed" bms:inputMapping='${mappingWrong2}'`, [typedHandler]).some((error) => error.property === 'bms:inputMapping')).toBe(true)
    const mappingNestedBad = `{"anyField":{"nested":{"$var":"1bad"}}}`
    expect(errorsOf(`bms:handlerKey="platform.typed" bms:inputMapping='${mappingNestedBad}'`, [typedHandler]).some((error) => error.property === 'bms:inputMapping')).toBe(true)
    const mappingNestedOk = `{"anyField":{"nested":{"$var":"form.amount"}},"reqField":"y"}`
    expect(errorsOf(`bms:handlerKey="platform.typed" bms:inputMapping='${mappingNestedOk}'`, [typedHandler]).some((error) => error.property === 'bms:inputMapping')).toBe(false)
    const mappingMixedVar = `{"anyField":{"$var":"amount","extra":1}}`
    expect(errorsOf(`bms:handlerKey="platform.typed" bms:inputMapping='${mappingMixedVar}'`, [typedHandler]).some((error) => error.property === 'bms:inputMapping')).toBe(true)
    const deep = `{"anyField":${'['.repeat(9)}"string"${']'.repeat(9)}}`
    expect(errorsOf(`bms:handlerKey="platform.typed" bms:inputMapping='${deep}'`, [typedHandler]).some((error) => error.property === 'bms:inputMapping')).toBe(true)

    const longMapping = `bms:handlerKey="platform.echo" bms:inputMapping='{"value":"${'x'.repeat(2000)}"}'`
    expect(errorsOf(longMapping, [echo]).some((error) => error.message.includes('映射 JSON 超过长度上限'))).toBe(true)

    expect(errorsOf(`bms:handlerKey="platform.echo" class="X" expression="Y" delegateExpression="Z"`).filter((error) => error.code === 'UNSUPPORTED_ATTRIBUTE').length).toBeGreaterThanOrEqual(3)
    expect(errorsOf(`bms:handlerKey="platform.echo" implementation="http://x"`).some((error) => error.code === 'UNSUPPORTED_ATTRIBUTE')).toBe(true)
  })

  it('循环 / 多实例配置校验', () => {
    const taskWith = (inner: string) =>
      validateBpmnStructure(
        xmlWithProcess(
          `<bpmn:startEvent id="s" /><bpmn:task id="t">${inner}</bpmn:task><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="t" /><bpmn:sequenceFlow id="f2" sourceRef="t" targetRef="e" />`,
        ),
      ).errors
    expect(taskWith('<bpmn:standardLoopCharacteristics /><bpmn:standardLoopCharacteristics />').some((error) => error.message.includes('不得同时存在或重复'))).toBe(true)
    expect(taskWith('<bpmn:multiInstanceLoopCharacteristics /><bpmn:multiInstanceLoopCharacteristics />').some((error) => error.message.includes('不得同时存在或重复'))).toBe(true)
    expect(taskWith('<bpmn:standardLoopCharacteristics /><bpmn:multiInstanceLoopCharacteristics />').some((error) => error.message.includes('不得同时存在或重复'))).toBe(true)
    expect(taskWith('<bpmn:standardLoopCharacteristics />').some((error) => error.message.includes('标准循环须指定'))).toBe(true)
    expect(taskWith('<bpmn:standardLoopCharacteristics loopMaximum="" />').some((error) => error.message.includes('标准循环须指定'))).toBe(true)
    expect(taskWith('<bpmn:standardLoopCharacteristics loopMaximum="0" />').some((error) => error.message.includes('标准循环最大次数须为正整数'))).toBe(true)
    expect(taskWith('<bpmn:standardLoopCharacteristics loopMaximum="3" testBefore="maybe" />').some((error) => error.property === 'testBefore')).toBe(true)
    expect(taskWith('<bpmn:standardLoopCharacteristics loopMaximum="3" testBefore="false" />').some((error) => error.property === 'testBefore')).toBe(false)
    expect(taskWith('<bpmn:standardLoopCharacteristics loopMaximum="3"><bpmn:loopCondition>(a</bpmn:loopCondition></bpmn:standardLoopCharacteristics>').some((error) => error.code === 'EXPRESSION_SYNTAX_ERROR')).toBe(true)
    expect(taskWith('<bpmn:standardLoopCharacteristics loopMaximum="abc"><bpmn:loopCondition>a &gt; 1</bpmn:loopCondition></bpmn:standardLoopCharacteristics>').some((error) => error.message.includes('最大次数须为'))).toBe(false)
    expect(taskWith('<bpmn:standardLoopCharacteristics><bpmn:loopCondition>a &gt; 1</bpmn:loopCondition></bpmn:standardLoopCharacteristics>').some((error) => error.message.includes('标准循环须指定'))).toBe(false)
    expect(taskWith('<bpmn:multiInstanceLoopCharacteristics />').some((error) => error.message.includes('恰选一个'))).toBe(true)
    expect(taskWith('<bpmn:multiInstanceLoopCharacteristics><bpmn:loopCardinality>2</bpmn:loopCardinality><bpmn:loopDataInputRef>items</bpmn:loopDataInputRef></bpmn:multiInstanceLoopCharacteristics>').some((error) => error.message.includes('恰选一个'))).toBe(true)
    expect(taskWith('<bpmn:multiInstanceLoopCharacteristics><bpmn:loopCardinality>0</bpmn:loopCardinality></bpmn:multiInstanceLoopCharacteristics>').some((error) => error.message.includes('循环基数须为正整数'))).toBe(true)
    expect(taskWith('<bpmn:multiInstanceLoopCharacteristics><bpmn:loopCardinality>(a</bpmn:loopCardinality></bpmn:multiInstanceLoopCharacteristics>').some((error) => error.code === 'EXPRESSION_SYNTAX_ERROR')).toBe(true)
    expect(taskWith('<bpmn:multiInstanceLoopCharacteristics isSequential="maybe"><bpmn:loopDataInputRef>items</bpmn:loopDataInputRef></bpmn:multiInstanceLoopCharacteristics>').some((error) => error.property === 'isSequential')).toBe(true)
    expect(taskWith('<bpmn:multiInstanceLoopCharacteristics isSequential="true"><bpmn:loopDataInputRef>items</bpmn:loopDataInputRef><bpmn:completionCondition>(a</bpmn:completionCondition></bpmn:multiInstanceLoopCharacteristics>').some((error) => error.code === 'EXPRESSION_SYNTAX_ERROR')).toBe(true)
    expect(taskWith('<bpmn:multiInstanceLoopCharacteristics isSequential="false"><bpmn:loopCardinality>2</bpmn:loopCardinality><bpmn:completionCondition>a &gt; 1</bpmn:completionCondition></bpmn:multiInstanceLoopCharacteristics>').some((error) => error.property?.startsWith('loop') || error.property === 'isSequential' || error.property === 'completionCondition')).toBe(false)
  })

  it('发送 / 接收任务、数据对象、泳道、参与者、跨作用域顺序流', () => {
    const send = (tag: string, attrs: string, extra = '') =>
      validateBpmnStructure(
        xmlWithProcess(
          `<bpmn:startEvent id="s" /><bpmn:${tag} id="m" name="消息任务" ${attrs} /><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="m" /><bpmn:sequenceFlow id="f2" sourceRef="m" targetRef="e" />${extra}`,
        ),
      ).errors
    expect(send('sendTask', '').some((error) => error.code === 'EVENT_CONFIG_INVALID' && error.property === 'messageRef')).toBe(true)
    expect(send('receiveTask', '').some((error) => error.code === 'EVENT_CONFIG_INVALID' && error.property === 'messageRef')).toBe(true)
    expect(send('sendTask', 'messageRef="nope"').some((error) => error.code === 'REFERENCE_NOT_FOUND')).toBe(true)
    expect(send('sendTask', 'messageRef="m1"', '<bpmn:message id="m1" name="消息" />').some((error) => error.elementId === 'm' && error.property === 'messageRef')).toBe(false)
    expect(send('receiveTask', 'messageRef="m1"', '<bpmn:message id="m1" name="消息" />').some((error) => error.elementId === 'm' && error.property === 'messageRef')).toBe(false)

    const refs = [
      HEAD,
      '  <bpmn:dataObject id="d1" name="数据" />',
      '  <bpmn:process id="P" isExecutable="true">',
      '    <bpmn:startEvent id="s" />',
      '    <bpmn:dataObjectReference id="dr0" />',
      '    <bpmn:dataObjectReference id="dr1" dataObjectRef="absent" />',
      '    <bpmn:dataObjectReference id="dr2" dataObjectRef="d1" />',
      '    <bpmn:lane id="lane1"><bpmn:flowNodeRef> </bpmn:flowNodeRef><bpmn:flowNodeRef>nope</bpmn:flowNodeRef></bpmn:lane>',
      '    <bpmn:lane id="lane2"><bpmn:flowNodeRef>s</bpmn:flowNodeRef></bpmn:lane>',
      '    <bpmn:endEvent id="e" />',
      '    <bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="e" />',
      '    <bpmn:participant id="pt0" />',
      '    <bpmn:participant id="pt1" processRef="" />',
      '    <bpmn:participant id="pt2" processRef="missing" />',
      '    <bpmn:participant id="pt3" processRef="P" />',
      '  </bpmn:process>',
      '  <bpmn:sequenceFlow id="outer1" sourceRef="absent" targetRef="nope" />',
      '  <bpmn:sequenceFlow sourceRef="d1" targetRef="lane1" />',
      '  <bpmn:sequenceFlow id="innerBad" sourceRef="missing" targetRef="e" />',
      FOOT,
    ].join('\n')
    const refResult = validateBpmnStructure(refs)
    expect(refResult.errors.some((error) => error.elementId === 'dr0' && error.message.includes('缺少必填属性'))).toBe(true)
    expect(refResult.errors.some((error) => error.elementId === 'dr1' && error.message.includes('数据对象不存在'))).toBe(true)
    expect(refResult.errors.some((error) => error.elementId === 'dr2')).toBe(false)
    expect(refResult.errors.some((error) => error.elementId === 'lane1' && error.property === 'flowNodeRef')).toBe(true)
    expect(refResult.errors.some((error) => error.elementId === 'lane2')).toBe(false)
    expect(refResult.errors.some((error) => error.elementId === 'pt2' && error.property === 'processRef')).toBe(true)
    expect(refResult.errors.some((error) => error.elementId === 'pt0' || error.elementId === 'pt1' || error.elementId === 'pt3')).toBe(false)
    expect(refResult.errors.some((error) => error.elementId === 'outer1')).toBe(true)
    expect(refResult.errors.some((error) => error.property === 'sourceRef' && error.message.includes('起点不存在'))).toBe(true)
    expect(refResult.errors.some((error) => error.elementId === 'innerBad')).toBe(true)
  })

  it('调用活动目标流程校验', () => {
    const base = (called: string, extraProcess = '') =>
      validateBpmnStructure(
        `${HEAD}<bpmn:process id="P" isExecutable="true"><bpmn:startEvent id="s" /><bpmn:callActivity id="call" name="调用" ${called} /><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="call" /><bpmn:sequenceFlow id="f2" sourceRef="call" targetRef="e" /></bpmn:process>${extraProcess}${FOOT}`,
      ).errors
    expect(base('').some((error) => error.code === 'MISSING_REQUIRED_ATTRIBUTE' && error.property === 'calledElement')).toBe(true)
    expect(base('calledElement="P"').some((error) => error.message.includes('不得自调用'))).toBe(true)
    expect(base('calledElement="missing"').some((error) => error.code === 'REFERENCE_NOT_FOUND')).toBe(true)
    const disabled = '<bpmn:process id="P2" isExecutable="false"><bpmn:startEvent id="s2" /><bpmn:endEvent id="e2" /><bpmn:sequenceFlow id="f3" sourceRef="s2" targetRef="e2" /></bpmn:process>'
    expect(base('calledElement="P2"', disabled).some((error) => error.message.includes('不可执行'))).toBe(true)
    const enabled = '<bpmn:process id="P2" isExecutable="true"><bpmn:startEvent id="s2" /><bpmn:endEvent id="e2" /><bpmn:sequenceFlow id="f3" sourceRef="s2" targetRef="e2" /></bpmn:process>'
    expect(base('calledElement="P2"', enabled).some((error) => error.elementId === 'call')).toBe(false)
  })

  it('属性读取缺省分支与声明无名回落', () => {
    const xml = xmlWithProcess(
      [
        '<bpmn:startEvent id="s" />',
        '<bpmn:endEvent id="e" />',
        '<bpmn:sequenceFlow id="f" sourceRef="s" targetRef="e" />',
        '<bpmn:userTask id="u" name="普通" />',
        '<bpmn:sendTask id="send" name="发送" />',
        '<bpmn:adHocSubProcess id="adhoc" />',
        '<bpmn:callActivity id="call" name="调用" />',
        '<bpmn:dataObjectReference id="dr" />',
        '<bpmn:participant id="pt" />',
        '<bpmn:lane id="lane" />',
        '<bpmn:task id="t"><bpmn:standardLoopCharacteristics /></bpmn:task>',
      ].join(''),
    )
    expect(readElementProperties(xml, 'u')).toEqual({ name: '普通', loopType: 'none' })
    expect(readElementProperties(xml, 'send')).toEqual({ name: '发送', loopType: 'none' })
    expect(readElementProperties(xml, 'adhoc')).toEqual({ cancelRemainingInstances: false, loopType: 'none' })
    expect(readElementProperties(xml, 'call')).toEqual({ name: '调用', loopType: 'none' })
    expect(readElementProperties(xml, 'dr')).toEqual({})
    expect(readElementProperties(xml, 'pt')).toEqual({})
    expect(readElementProperties(xml, 'lane')).toEqual({})
    expect(readElementProperties(xml, 't')).toEqual({ loopType: 'standard' })

    const noNameDecl = `${HEAD}<bpmn:message id="m1" /><bpmn:process id="P" isExecutable="true" /></bpmn:definitions>`
    expect(readProcessProperties(noNameDecl).declarations).toEqual([{ kind: 'message', id: 'm1', name: '' }])
    expect(extractBpmnStructure(undefined as unknown as string).elements).toEqual([])
    expect(validateBpmnStructure(undefined as unknown as string).errors[0]?.code).toBe('EMPTY_XML')
    expect(validateProperties(undefined, {}).valid).toBe(true)
  })

  it('不支持的数据输入输出元素 / 特化子流程仅结束事件 / 缺标识与无引用节点流', () => {
    const io = validateBpmnStructure(
      xmlWithProcess(
        '<bpmn:startEvent id="s" /><bpmn:ioSpecification id="io" /><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f" sourceRef="s" targetRef="e" />',
      ),
    )
    expect(io.errors.some((error) => error.code === 'UNSUPPORTED_ELEMENT' && error.elementId === 'io')).toBe(true)

    const adHocEnd = validateBpmnStructure(
      xmlWithProcess(
        '<bpmn:startEvent id="s" /><bpmn:adHocSubProcess id="adhoc"><bpmn:completionCondition>a &gt; 1</bpmn:completionCondition><bpmn:endEvent id="se" /></bpmn:adHocSubProcess><bpmn:endEvent id="e" /><bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="adhoc" /><bpmn:sequenceFlow id="f2" sourceRef="adhoc" targetRef="e" />',
      ),
    )
    expect(adHocEnd.errors.some((error) => error.message.includes('不允许包含开始 / 结束事件'))).toBe(true)

    const broken = validateBpmnStructure(
      xmlWithProcess(
        [
          '<bpmn:startEvent id="s" />',
          '<bpmn:startEvent />',
          '<bpmn:task name="无标识任务" />',
          '<bpmn:task id="multi" />',
          '<bpmn:endEvent id="e" />',
          '<bpmn:exclusiveGateway id="gw" />',
          '<bpmn:eventBasedGateway id="eg" />',
          '<bpmn:boundaryEvent id="b" attachedToRef="multi"><bpmn:messageEventDefinition messageRef="m1" /></bpmn:boundaryEvent>',
          '<bpmn:sequenceFlow id="good" sourceRef="s" targetRef="e" />',
          '<bpmn:sequenceFlow sourceRef="s" targetRef="e" />',
          '<bpmn:sequenceFlow id="noRefs" />',
          '<bpmn:sequenceFlow id="noTarget" sourceRef="s" />',
          '<bpmn:sequenceFlow id="back" sourceRef="e" targetRef="s" />',
          '<bpmn:sequenceFlow sourceRef="gw" targetRef="e" />',
          '<bpmn:sequenceFlow sourceRef="eg" />',
          '<bpmn:sequenceFlow id="m1" sourceRef="multi" targetRef="e" />',
          '<bpmn:sequenceFlow id="m2" sourceRef="multi" targetRef="e" />',
          '<bpmn:sequenceFlow id="toB" sourceRef="s" targetRef="b" />',
          '<bpmn:sequenceFlow id="outB" sourceRef="b" targetRef="e" />',
        ].join(''),
      ),
    )
    expect(broken.valid).toBe(false)
    expect(broken.errors.some((error) => error.code === 'UNSUPPORTED_MULTIPLE_OUTGOING')).toBe(true)
    expect(broken.errors.some((error) => error.elementId === 'b' && error.message.includes('不计主流程普通入线'))).toBe(true)
  })
})

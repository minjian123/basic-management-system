/** 流程建模属性面板单测（06_02）：全量类型字段 / 流程级声明 / 表达式校验 / 处理器契约 / 事件输入分支。 */

import { mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'

import type { ModelerExpressionContext, ModelerServiceTaskHandler } from '@bms/core'
import { ProcessProperties } from '../src'
import ExpressionEditor from '../src/components/interaction/ExpressionEditor.vue'

const CONTEXT: ModelerExpressionContext = {
  variables: [{ name: 'amount', type: 'number', source: 'declared', readonly: false }],
  functions: [{ name: 'str', signature: 'str(x) -> string', returnType: 'string', description: '转文本' }],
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

/** 处理器夹具。 */
function handler(overrides: Partial<ModelerServiceTaskHandler> = {}): ModelerServiceTaskHandler {
  return {
    handlerKey: 'platform.echo',
    name: '回显',
    description: '回显',
    implementation: 'in_process',
    inputFields: [{ name: 'v', type: 'any', required: false, description: '值' }],
    outputFields: [{ name: 'o', type: 'any', required: true, description: '出' }],
    timeoutSeconds: 5,
    errorPolicy: 'fail',
    maxRetries: 0,
    retryBackoffSeconds: 0,
    rateLimitPerMinute: 0,
    sensitiveInputFields: [],
    ...overrides,
  }
}

const DECLARATIONS = [
  { kind: 'message' as const, id: 'm1', name: '消息' },
  { kind: 'message' as const, id: 'm2', name: '' },
  { kind: 'message' as const, id: '', name: '空标识' },
  { kind: 'signal' as const, id: 'sig1', name: '信号' },
  { kind: 'signal' as const, id: 'sig2', name: '' },
  { kind: 'error' as const, id: 'err1', name: '错误' },
  { kind: 'error' as const, id: 'err2', name: '' },
  { kind: 'escalation' as const, id: 'esc1', name: '升级' },
  { kind: 'escalation' as const, id: 'esc2', name: '' },
  { kind: 'dataObject' as const, id: 'd1', name: '数据' },
  { kind: 'dataObject' as const, id: 'd2', name: '' },
]

describe('ProcessProperties 流程级属性与声明', () => {
  it('流程级输入 / 声明增删改 / 属性监听回落', async () => {
    const wrapper = mount(ProcessProperties, {
      props: {
        selectedId: '',
        definitionKey: 'leave',
        definitionName: '请假',
        processProperties: {
          definitionKey: 'leave',
          name: '请假',
          variables: '{"amount":"number"}',
          declarations: [{ kind: 'message', id: 'm1', name: '消息' }],
        },
      },
    })
    expect((wrapper.vm as unknown as { errors: unknown[] }).errors).toEqual([])
    await wrapper.find('[data-test="property-definitionKey"] input').setValue('leave2')
    expect(wrapper.emitted('process-change')?.at(-1)).toEqual([{ key: 'definitionKey', value: 'leave2' }])
    await wrapper.find('[data-test="property-name"] input').setValue('新请假')
    expect(wrapper.emitted('process-change')?.at(-1)).toEqual([{ key: 'name', value: '新请假' }])
    await wrapper.find('[data-test="property-variables"] textarea').setValue('{"amount":"string"}')
    expect(wrapper.emitted('process-change')?.at(-1)).toEqual([{ key: 'variables', value: '{"amount":"string"}' }])

    await wrapper.find('[data-test="process-declaration-add"]').trigger('click')
    expect((wrapper.vm as unknown as { processDraft: { declarations: unknown[] } }).processDraft.declarations).toHaveLength(2)
    await wrapper.find('[data-test="process-declaration-1"] select').setValue('signal')
    expect(wrapper.emitted('process-change')?.at(-1)?.[0]).toMatchObject({ key: 'declarations' })
    await wrapper.find('[data-test="process-declaration-1"] input[placeholder="标识"]').setValue('sig1')
    await wrapper.find('[data-test="process-declaration-1"] input[placeholder="名称"]').setValue('信号')
    await wrapper.find('[data-test="process-declaration-0"] button').trigger('click')
    expect(wrapper.emitted('process-change')?.at(-1)?.[0]).toMatchObject({
      key: 'declarations',
      value: [{ kind: 'signal', id: 'sig1', name: '信号' }],
    })

    // 监听回落：缺字段时使用 props / 默认值
    await wrapper.setProps({
      processProperties: { definitionKey: 'onlyKey', name: undefined, variables: undefined, declarations: undefined },
    })
    expect(wrapper.text()).toContain('onlyKey')
    await wrapper.setProps({ processProperties: { definitionKey: undefined, name: 'onlyName', variables: '', declarations: [] } })
    await wrapper.setProps({ processProperties: { definitionKey: 'k', name: 'n', variables: 'v', declarations: [] } })
    // 外部错误未指定 elementId 也参与字段定位
    await wrapper.setProps({
      errors: [{ code: 'C', message: '变量声明错误' }],
    })
    expect(wrapper.find('[data-test="property-error-variables"]').exists()).toBe(true)
  })
})

describe('ProcessProperties 元素字段与选项', () => {
  it('事件 / 数据对象 / 边界 / 网关下拉选项按声明与宿主生成', async () => {
    const common = { processProperties: { declarations: DECLARATIONS } }
    const message = mount(ProcessProperties, {
      props: {
        ...common,
        selectedId: 's1',
        selectedType: 'startEvent',
        properties: { name: '消息开始', eventDefinition: 'messageEventDefinition' },
      },
    })
    const messageOptions = message
      .find('[data-test="property-messageRef"] select')
      .findAll('option')
      .map((item) => item.text())
    expect(messageOptions).toEqual(['请选择', 'm1（消息）', 'm2'])

    const signal = mount(ProcessProperties, {
      props: {
        ...common,
        selectedId: 's1',
        selectedType: 'startEvent',
        properties: { name: '信号开始', eventDefinition: 'signalEventDefinition' },
      },
    })
    expect(signal.find('[data-test="property-signalRef"] select').findAll('option').map((item) => item.text())).toEqual([
      '请选择',
      'sig1（信号）',
      'sig2',
    ])

    const error = mount(ProcessProperties, {
      props: {
        ...common,
        selectedId: 'e1',
        selectedType: 'endEvent',
        properties: { name: '错误结束', eventDefinition: 'errorEventDefinition' },
      },
    })
    expect(error.find('[data-test="property-errorRef"] select').findAll('option').map((item) => item.text())).toEqual([
      '请选择',
      'err1（错误）',
      'err2',
    ])

    const escalation = mount(ProcessProperties, {
      props: {
        ...common,
        selectedId: 'e1',
        selectedType: 'endEvent',
        properties: { name: '升级结束', eventDefinition: 'escalationEventDefinition' },
      },
    })
    expect(
      escalation.find('[data-test="property-escalationRef"] select').findAll('option').map((item) => item.text()),
    ).toEqual(['请选择', 'esc1（升级）', 'esc2'])

    const dataObject = mount(ProcessProperties, {
      props: {
        ...common,
        selectedId: 'dr1',
        selectedType: 'dataObjectReference',
        properties: { name: '数据引用' },
      },
    })
    expect(dataObject.find('[data-test="property-dataObjectRef"] select').findAll('option').map((item) => item.text())).toEqual([
      '请选择',
      'd1（数据）',
      'd2',
    ])

    const boundary = mount(ProcessProperties, {
      props: {
        selectedId: 'b1',
        selectedType: 'boundaryEvent',
        properties: { name: '边界', eventDefinition: 'timerEventDefinition' },
        activityOptions: [{ value: 'u1', label: 'u1（审批）' }],
      },
    })
    expect(boundary.find('[data-test="property-attachedToRef"] select').findAll('option').map((item) => item.text())).toContain(
      'u1（审批）',
    )

    const gateway = mount(ProcessProperties, {
      props: {
        selectedId: 'gw1',
        selectedType: 'exclusiveGateway',
        properties: { name: '网关' },
        outgoingFlowOptions: [{ value: 'f1', label: 'f1（通过）' }],
      },
    })
    expect(gateway.find('[data-test="property-defaultFlowId"] select').findAll('option').map((item) => item.text())).toContain(
      'f1（通过）',
    )
  })

  it('顺序流条件字段按来源可见；事件条件 / 未选类型 / 未知类型标签', async () => {
    const flow = mount(ProcessProperties, {
      props: {
        selectedId: 'f1',
        selectedType: 'sequenceFlow',
        properties: { name: '流' },
        flowConditionAllowed: false,
      },
    })
    expect(flow.find('[data-test="property-condition"]').exists()).toBe(false)
    expect(flow.find('[data-test="property-defaultFlow"]').exists()).toBe(false)
    await flow.setProps({ flowConditionAllowed: true })
    expect(flow.find('[data-test="property-condition"]').exists()).toBe(true)
    expect(flow.find('[data-test="property-defaultFlow"]').exists()).toBe(true)

    const eventCondition = mount(ProcessProperties, {
      props: {
        selectedId: 's1',
        selectedType: 'startEvent',
        properties: { name: '条件开始', eventDefinition: 'conditionalEventDefinition', condition: 'a > 1' },
      },
    })
    expect(eventCondition.find('[data-test="property-condition"]').exists()).toBe(true)

    const noType = mount(ProcessProperties, {
      props: { selectedId: 'x1' },
      global: { stubs: { ExpressionEditor: true } },
    })
    expect(noType.find('[data-test="properties-selected"]').text()).toBe('x1（）')

    const unknownType = mount(ProcessProperties, {
      props: { selectedId: 'x1', selectedType: 'unknownType' as never },
    })
    expect(unknownType.find('[data-test="properties-selected"]').text()).toContain('unknownType')

    // 选中态外部错误过滤与空列表
    expect((unknownType.vm as unknown as { errors: unknown[] }).errors).toEqual([])
  })

  it('事件 / 循环 / 脚本输入、数字与复选框分支及表达式更新', async () => {
    const user = mount(ProcessProperties, {
      props: {
        selectedId: 'u1',
        selectedType: 'userTask',
        properties: {
          name: '审批',
          assigneeSource: 'user',
          assigneeValue: '1',
          multiRule: 'any',
          notify: false,
          formFields: '{"amount":"editable"}',
          loopType: 'standard',
          loopCondition: 'a > 1',
        },
      },
    })
    await user.find('[data-test="property-name"] input').setValue('新审批')
    expect(user.emitted('property-change')?.at(-1)).toEqual([{ key: 'name', value: '新审批' }])
    await user.find('[data-test="property-assigneeSource"] select').setValue('dept')
    expect(user.emitted('property-change')?.at(-1)).toEqual([{ key: 'assigneeSource', value: 'dept' }])
    const timeoutInput = user.find('[data-test="property-timeoutValue"] input')
    await timeoutInput.setValue('2')
    expect(user.emitted('property-change')?.at(-1)).toEqual([{ key: 'timeoutValue', value: 2 }])
    await timeoutInput.setValue('')
    expect(user.emitted('property-change')?.at(-1)).toEqual([{ key: 'timeoutValue', value: undefined }])
    await user.find('[data-test="property-notify"] input').setValue(true)
    expect(user.emitted('property-change')?.at(-1)).toEqual([{ key: 'notify', value: true }])
    await user.find('[data-test="property-formFields"] textarea').setValue('{"amount":"readonly"}')
    expect(user.emitted('property-change')?.at(-1)).toEqual([{ key: 'formFields', value: '{"amount":"readonly"}' }])
    await user.find('[data-test="property-name"] input').setValue('a'.repeat(130))
    expect(user.emitted('validate')?.at(-1)?.[0]).toMatchObject({ valid: false })
    user.findComponent(ExpressionEditor).vm.$emit('update:modelValue', 'a > 2')
    expect(user.emitted('property-change')?.at(-1)).toEqual([{ key: 'loopCondition', value: 'a > 2' }])

    const script = mount(ProcessProperties, {
      props: {
        selectedId: 'sc1',
        selectedType: 'scriptTask',
        properties: {},
        expressionContext: undefined,
      },
    })
    expect(script.find('[data-test="expression-context-state"]').exists()).toBe(false)
  })
})

describe('ProcessProperties 表达式上下文 / 校验与处理器契约', () => {
  it('校验回调缺省 / 返回 undefined / 问题时缺行号 / 表达式上下文状态', async () => {
    const noValidator = mount(ProcessProperties, {
      props: {
        selectedId: 'sc1',
        selectedType: 'scriptTask',
        properties: { name: '脚本', script: 'x = 1' },
      },
    })
    await noValidator.find('[data-test="script-editor"] [data-test="validate"]').trigger('click')
    expect(noValidator.find('[data-test="expression-context-state"]').exists()).toBe(false)

    const returnUndefined = mount(ProcessProperties, {
      props: {
        selectedId: 'sc1',
        selectedType: 'scriptTask',
        properties: { name: '脚本', script: 'x = 1' },
        expressionContext: CONTEXT,
        expressionValidator: vi.fn(async () => undefined),
        expressionContextState: 'loading',
      },
    })
    expect(returnUndefined.text()).toContain('表达式上下文加载中')
    await returnUndefined.find('[data-test="script-editor"] [data-test="validate"]').trigger('click')
    expect(returnUndefined.text()).toContain('表达式上下文加载中')

    const issueWithoutLine = mount(ProcessProperties, {
      props: {
        selectedId: 'sc1',
        selectedType: 'scriptTask',
        properties: { name: '脚本', script: 'x = 1' },
        expressionContextState: 'error',
        expressionContextError: '',
        expressionValidator: vi.fn(async () => ({
          valid: false,
          kind: 'script',
          errors: [{ code: 'C', message: '无行号问题' }],
        })),
      },
    })
    expect(issueWithoutLine.text()).toContain('表达式上下文加载失败，可刷新')
    await issueWithoutLine.find('[data-test="script-editor"] [data-test="validate"]').trigger('click')
    expect(issueWithoutLine.text()).toContain('无行号问题')

    const errorWithMessage = mount(ProcessProperties, {
      props: {
        selectedId: 'sc1',
        selectedType: 'scriptTask',
        properties: { name: '脚本', script: 'x = 1' },
        expressionContextState: 'error',
        expressionContextError: '后端不可用',
      },
    })
    expect(errorWithMessage.text()).toContain('后端不可用')

    const fallbackModelValue = mount(ProcessProperties, {
      props: {
        selectedId: 'sc1',
        selectedType: 'scriptTask',
        properties: { name: '脚本' },
      },
    })
    expect(fallbackModelValue.find('[data-test="script-editor"]').exists()).toBe(true)
  })

  it('处理器契约展示：能力 / 进程内、必填标记、空入出参与失败回落', async () => {
    const capability = mount(ProcessProperties, {
      props: {
        selectedId: 'svc1',
        selectedType: 'serviceTask',
        properties: { name: '服务', handlerKey: 'cap.echo' },
        serviceTaskHandlers: [
          handler({
            handlerKey: 'cap.echo',
            implementation: 'capability',
            capabilityName: 'cap.echo.v1',
            inputFields: [],
            outputFields: [],
          }),
        ],
        serviceTaskHandlerState: 'ready',
      },
    })
    expect(capability.find('[data-test="handler-contract"]').text()).toContain('能力契约调用')
    expect(capability.find('[data-test="handler-contract"]').text()).toContain('cap.echo.v1')
    expect(capability.find('[data-test="handler-contract"]').text()).toContain('入参：无')
    expect(capability.find('[data-test="handler-contract"]').text()).toContain('出参：无')

    const inProcess = mount(ProcessProperties, {
      props: {
        selectedId: 'svc1',
        selectedType: 'serviceTask',
        properties: { name: '服务', handlerKey: 'platform.echo' },
        serviceTaskHandlers: [handler()],
        serviceTaskHandlerState: 'loading',
      },
    })
    expect(inProcess.find('[data-test="handlers-state"]').text()).toContain('加载中')
    const contract = inProcess.find('[data-test="handler-contract"]').text()
    expect(contract).toContain('进程内')
    expect(contract).toContain('入参：v: any — 值')
    expect(contract).toContain('出参：o: any（必填） — 出')

    const errorFallback = mount(ProcessProperties, {
      props: {
        selectedId: 'svc1',
        selectedType: 'serviceTask',
        properties: { name: '服务', handlerKey: 'platform.echo' },
        serviceTaskHandlerState: 'error',
        serviceTaskHandlerError: '',
      },
    })
    expect(errorFallback.find('[data-test="handlers-state"]').text()).toContain('可重试')
  })
})

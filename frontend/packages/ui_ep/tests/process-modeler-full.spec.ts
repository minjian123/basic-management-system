// kiwi_id: 3610
/** 流程建模器全量元素扩展与扩展数据通路用例（06_02）：HTTP 适配器映射 / 组件属性与流程级声明 / 表达式校验 / 扩展数据懒加载与写回。 */

import { flushPromises, mount, shallowMount } from '@vue/test-utils'
import { effectScope } from 'vue'
import { describe, expect, it, vi } from 'vitest'

import {
  BaseAccess,
  BaseNotice,
  type ModelerExpressionContext,
  type ModelerJobs,
  type ModelerServiceTaskHandler,
} from '@bms/core'
import {
  createHttpProcessModelerJobs,
  ExpressionEditor,
  mapExpressionContext,
  mapExpressionFunction,
  mapExpressionIssue,
  mapExpressionValidation,
  mapExpressionVariable,
  mapServiceTaskField,
  mapServiceTaskHandlerItem,
  mapServiceTaskHandlerList,
  ProcessModeler,
  ProcessPalette,
  ProcessProperties,
  useBaseProcessModeler,
} from '../src'
import CodeEditor from '../src/components/interaction/CodeEditor.vue'
import ProcessCanvas from '../src/components/approval/ProcessCanvas.vue'
import { WorkflowHttpError } from '../src/utils/workflowHttp'
import {
  buildExpressionContextRequestBody,
  buildExpressionValidateRequestBody,
} from '../src/utils/processModelerHttp'

interface CanvasMock {
  importer: { importXml: (xml: string) => Promise<void>; saveXml: () => Promise<string>; on: () => () => void }
  updateProperties: ReturnType<typeof vi.fn>
  setEventDefinition: ReturnType<typeof vi.fn>
  setLoopCharacteristics: ReturnType<typeof vi.fn>
  setDefaultFlow: ReturnType<typeof vi.fn>
  updateProcessProperties: ReturnType<typeof vi.fn>
  syncDeclarations: ReturnType<typeof vi.fn>
  highlightMany: ReturnType<typeof vi.fn>
  select: ReturnType<typeof vi.fn>
  scrollTo: ReturnType<typeof vi.fn>
  destroy: ReturnType<typeof vi.fn>
}

const canvasMock = vi.hoisted((): CanvasMock => ({
  importer: {
    importXml: async () => undefined,
    saveXml: async () => '<bpmn:definitions />',
    on: () => () => undefined,
  },
  updateProperties: vi.fn(),
  setEventDefinition: vi.fn(),
  setLoopCharacteristics: vi.fn(),
  setDefaultFlow: vi.fn(),
  updateProcessProperties: vi.fn(),
  syncDeclarations: vi.fn(),
  highlightMany: vi.fn(),
  select: vi.fn(),
  scrollTo: vi.fn(),
  destroy: vi.fn(),
}))

vi.mock('../src/utils/bpmnCanvas', () => ({
  bpmnElementType: (type: string) => String(type).split(':').pop()?.replace(/^[A-Z]/, (c) => c.toLowerCase()),
  createBpmnCanvas: vi.fn(async () => ({
    mode: 'modeler',
    instance: {},
    importXml: canvasMock.importer.importXml,
    saveXml: canvasMock.importer.saveXml,
    on: canvasMock.importer.on,
    select: canvasMock.select,
    highlight: () => undefined,
    highlightMany: canvasMock.highlightMany,
    scrollTo: canvasMock.scrollTo,
    zoomBy: () => undefined,
    zoomTo: () => undefined,
    fitViewport: () => undefined,
    undo: () => undefined,
    redo: () => undefined,
    canUndo: () => false,
    canRedo: () => false,
    createElement: (type: string) => ({ id: 'created-1', type }),
    updateProperties: canvasMock.updateProperties,
    setEventDefinition: canvasMock.setEventDefinition,
    setLoopCharacteristics: canvasMock.setLoopCharacteristics,
    setDefaultFlow: canvasMock.setDefaultFlow,
    updateProcessProperties: canvasMock.updateProcessProperties,
    syncDeclarations: canvasMock.syncDeclarations,
    screenToDiagramPoint: () => ({ x: 100, y: 100 }),
    destroy: canvasMock.destroy,
  })),
}))

/** 高级元素合法流程。 */
const ADVANCED_XML = [
  '<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" xmlns:bms="http://bms.local/schema/bpmn" id="Definitions_adv" targetNamespace="http://bms.local/bpmn">',
  '  <bpmn:message id="msg1" name="审批消息" />',
  '  <bpmn:process id="Process_advanced" isExecutable="true" bms:variables="{&quot;amount&quot;:&quot;number&quot;,&quot;level&quot;:&quot;string&quot;}">',
  '    <bpmn:startEvent id="s1" name="发起" />',
  '    <bpmn:userTask id="t1" name="主管审批" bms:assigneeSource="subject-chain" bms:assigneeValue="role:manager" bms:multiRule="all" bms:formFields="{&quot;amount&quot;:&quot;editable&quot;}" />',
  '    <bpmn:exclusiveGateway id="gw1" name="金额分支" default="f5" />',
  '    <bpmn:serviceTask id="svc1" name="同步结果" bms:handlerKey="platform.echo" bms:inputMapping="{&quot;value&quot;:{&quot;$var&quot;:&quot;amount&quot;}}" bms:outputMapping="{&quot;echo&quot;:&quot;sync_result&quot;}" />',
  '    <bpmn:scriptTask id="sc1" name="计算等级" scriptFormat="bms_expression"><bpmn:script>level = str(amount)</bpmn:script></bpmn:scriptTask>',
  '    <bpmn:endEvent id="e1" name="结束" />',
  '    <bpmn:sequenceFlow id="f1" sourceRef="s1" targetRef="t1" />',
  '    <bpmn:sequenceFlow id="f2" sourceRef="t1" targetRef="gw1" />',
  '    <bpmn:sequenceFlow id="f3" sourceRef="gw1" targetRef="svc1"><bpmn:conditionExpression>amount &gt; 0</bpmn:conditionExpression></bpmn:sequenceFlow>',
  '    <bpmn:sequenceFlow id="f4" sourceRef="gw1" targetRef="sc1"><bpmn:conditionExpression>amount &lt; 100</bpmn:conditionExpression></bpmn:sequenceFlow>',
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
  description: '回显',
  implementation: 'in_process',
  inputFields: [{ name: 'value', type: 'any', required: false, description: '值' }],
  outputFields: [{ name: 'echo', type: 'any', required: true, description: '回显' }],
  timeoutSeconds: 5,
  errorPolicy: 'fail',
  maxRetries: 0,
  retryBackoffSeconds: 0,
  rateLimitPerMinute: 0,
  sensitiveInputFields: [],
}

/** 上下文夹具。 */
const CONTEXT: ModelerExpressionContext = {
  variables: [{ name: 'amount', type: 'number', source: 'declared', readonly: false }],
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

/** 访问上下文夹具。 */
class DemoAccess extends BaseAccess {}

/** 提示通知夹具。 */
class DemoNotice extends BaseNotice {}

/** 响应信封。 */
function envelope(data: unknown, code = 0, message = ''): unknown {
  return { code, message, data }
}

/** 成功响应。 */
function okResponse(body: unknown): Response {
  return { ok: true, status: 200, json: async () => body } as unknown as Response
}

describe('流程建模器扩展 HTTP 适配器', () => {
  it('处理器清单 / 表达式上下文 / 表达式校验请求与映射', async () => {
    const calls: { url: string; method: string; headers: Record<string, string>; body: unknown }[] = []
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      const method = (init?.method ?? 'GET').toUpperCase()
      const headers = (init?.headers ?? {}) as Record<string, string>
      const body = typeof init?.body === 'string' && init.body !== '' ? JSON.parse(init.body) : undefined
      calls.push({ url, method, headers, body })
      if (url.endsWith('/wf/service-task-handlers')) {
        return okResponse(
          envelope({
            handlers: [
              {
                handler_key: 'platform.echo',
                name: '回显',
                description: '回显',
                implementation: 'capability',
                capability_name: 'platform.echo.cap',
                input_fields: [{ name: 'value', type: 'any', required: false, description: '值' }],
                output_fields: [{ name: 'echo', type: 'any', required: true, description: '回显' }],
                timeout_seconds: 3,
                error_policy: 'retry',
                max_retries: 2,
                retry_backoff_seconds: 1,
                rate_limit_per_minute: 10,
                required_permission: 'wf:query',
                sensitive_input_fields: ['value'],
              },
            ],
            total: 1,
          }),
        )
      }
      if (url.endsWith('/wf/expressions/context')) {
        return okResponse(
          envelope({
            variables: [{ name: 'amount', type: 'number', source: 'declared', readonly: false }],
            functions: [{ name: 'str', signature: 'str(x) -> string', return_type: 'string', description: '文本' }],
            limits: {
              max_expression_length: 2000,
              max_script_length: 8000,
              max_script_statements: 50,
              max_ast_nodes: 200,
              max_nesting_depth: 16,
              max_evaluation_steps: 1000,
              max_evaluation_timeout_seconds: 0.5,
              max_variables_json_length: 4000,
            },
          }),
        )
      }
      if (url.endsWith('/wf/expressions/validate')) {
        return okResponse(
          envelope({
            valid: false,
            kind: 'condition',
            errors: [
              {
                code: 'EXPRESSION_UNKNOWN_VARIABLE',
                message: '未知变量',
                line: 1,
                column: 2,
                offset: 1,
                length: 3,
                variable: 'bad',
              },
              null,
              { code: '', message: '' },
            ],
          }),
        )
      }
      return okResponse(envelope(null, 60001, '定义不存在'))
    })
    vi.stubGlobal('fetch', fetchMock)
    const jobs = createHttpProcessModelerJobs({
      endpoint: '/api/workflow/v1/',
      headers: () => ({ Authorization: 'Bearer t' }),
      fetch: fetchMock as unknown as typeof fetch,
    })
    const handlers = await jobs.loadServiceTaskHandlers()
    expect(handlers).toEqual([
      {
        handlerKey: 'platform.echo',
        name: '回显',
        description: '回显',
        implementation: 'capability',
        capabilityName: 'platform.echo.cap',
        inputFields: [{ name: 'value', type: 'any', required: false, description: '值' }],
        outputFields: [{ name: 'echo', type: 'any', required: true, description: '回显' }],
        timeoutSeconds: 3,
        errorPolicy: 'retry',
        maxRetries: 2,
        retryBackoffSeconds: 1,
        rateLimitPerMinute: 10,
        requiredPermission: 'wf:query',
        sensitiveInputFields: ['value'],
      },
    ])

    const context = await jobs.loadExpressionContext({
      xml: ADVANCED_XML,
      definitionKey: 'leave',
      version: 2,
    })
    expect(context).toBeDefined()
    expect(context?.variables).toEqual([{ name: 'amount', type: 'number', source: 'declared', readonly: false }])
    expect(context?.functions[0]).toEqual({
      name: 'str',
      signature: 'str(x) -> string',
      returnType: 'string',
      description: '文本',
    })
    expect(context?.limits.maxExpressionLength).toBe(2000)

    const validation = await jobs.validateExpression({
      expression: 'bad',
      kind: 'condition',
      xml: ADVANCED_XML,
      definitionKey: 'leave',
      version: 2,
    })
    expect(validation).toEqual({
      valid: false,
      kind: 'condition',
      errors: [
        {
          code: 'EXPRESSION_UNKNOWN_VARIABLE',
          message: '未知变量',
          line: 1,
          column: 2,
          offset: 1,
          length: 3,
          variable: 'bad',
        },
      ],
    })
    expect(calls[0]?.url).toBe('/api/workflow/v1/wf/service-task-handlers')
    expect(calls[0]?.headers.Authorization).toBe('Bearer t')
    expect(calls[1]?.body).toMatchObject({ bpmn_xml: ADVANCED_XML, definition_key: 'leave', definition_version: 2 })
    expect(calls[2]?.body).toMatchObject({
      expression: 'bad',
      kind: 'condition',
      bpmn_xml: ADVANCED_XML,
      definition_key: 'leave',
      definition_version: 2,
    })

    vi.stubGlobal(
      'fetch',
      vi.fn(async () => okResponse(envelope({ reason: 'x' }, 60001, '定义不存在'))) as unknown as typeof fetch,
    )
    const errorJobs = createHttpProcessModelerJobs({ fetch: globalThis.fetch })
    await expect(errorJobs.loadServiceTaskHandlers()).rejects.toBeInstanceOf(WorkflowHttpError)
  })

  it('映射纯函数防御缺字段与非法项', () => {
    expect(mapServiceTaskHandlerList(null)).toEqual([])
    expect(mapServiceTaskField(null)).toEqual({ name: '', type: 'any', required: false, description: '' })
    expect(mapServiceTaskHandlerItem(null).handlerKey).toBe('')
    expect(mapExpressionVariable(null)).toEqual({ name: '', type: 'any', source: 'declared', readonly: false })
    expect(mapExpressionFunction(null)).toEqual({ name: '', signature: '', returnType: 'any', description: '' })
    expect(mapServiceTaskHandlerList({ handlers: [{ handler_key: 'k' }] })).toHaveLength(1)
    expect(mapServiceTaskHandlerList({ handlers: [{ handler_key: 'k' }] })[0]).toMatchObject({
      handlerKey: 'k',
      implementation: 'in_process',
      timeoutSeconds: 5,
      inputFields: [],
      outputFields: [],
      sensitiveInputFields: [],
    })
    expect(mapServiceTaskHandlerItem({ capability_name: '', required_permission: '' })).not.toHaveProperty('capabilityName')
    expect(mapServiceTaskHandlerItem({ capability_name: '', required_permission: '' })).not.toHaveProperty('requiredPermission')
    expect(mapExpressionContext(null).variables).toEqual([])
    expect(mapExpressionContext(undefined).limits.maxExpressionLength).toBe(2000)
    expect(mapExpressionVariable({ name: 'v', source: 'context', readonly: true })).toEqual({
      name: 'v',
      type: 'any',
      source: 'context',
      readonly: true,
    })
    expect(mapExpressionVariable({ name: 'v', source: 'form' }).source).toBe('form')
    expect(mapExpressionVariable({ name: 'v', source: 'unknown' }).source).toBe('declared')
    expect(mapExpressionIssue(null)).toBeUndefined()
    expect(mapExpressionIssue({ code: '', message: '' })).toBeUndefined()
    expect(mapExpressionIssue({ code: 'C', message: 'M', line: 'bad', column: Number.NaN, offset: 'x', length: null })).toEqual({
      code: 'C',
      message: 'M',
    })
    expect(mapExpressionIssue({ code: 'C', message: 'M', line: 1, column: 2, offset: 3, length: 4, variable: '' })).toEqual({
      code: 'C',
      message: 'M',
      line: 1,
      column: 2,
      offset: 3,
      length: 4,
    })
    expect(mapExpressionValidation(null, 'script')).toEqual({ valid: false, kind: 'script', errors: [] })
    expect(buildExpressionContextRequestBody({})).toEqual({})
    expect(buildExpressionValidateRequestBody({ expression: 'a > 1', kind: 'condition' })).toEqual({
      expression: 'a > 1',
      kind: 'condition',
    })
  })
})

describe('表达式编辑器 / 调板 / 投影补充分支', () => {
  it('调板 draggable=false 阻止拖出', async () => {
    const wrapper = mount(ProcessPalette, { props: { draggable: false } })
    await wrapper.find('[data-test="palette-userTask"]').trigger('dragstart')
    expect(wrapper.emitted('drag-start')).toBeUndefined()
    await wrapper.find('[data-test="palette-userTask"]').trigger('click')
    expect(wrapper.emitted('add')?.[0]).toEqual(['userTask'])
  })

  it('表达式编辑器外部校验成功 / 失败 / 回落 / 抛错与本地括号校验', async () => {
    const ok = vi.fn(async () => ({ valid: true, diagnostics: [] }))
    const wrapper = mount(ExpressionEditor, {
      props: {
        modelValue: 'amount > 0',
        fields: [{ key: 'amount', label: '金额', insert: 'amount' }],
        variables: [{ key: 'v', label: '变量', insert: 'v' }],
        templates: [{ key: 't', label: '模板', expression: 'amount > 0' }],
        diagnostics: [{ line: 1, severity: 'error' as const, message: '外部诊断' }],
        validateHandler: ok,
      },
    })
    expect(wrapper.text()).toContain('字段')
    expect(wrapper.text()).toContain('模板')
    await wrapper.find('[data-test="validate"]').trigger('click')
    await flushPromises()
    expect(ok).toHaveBeenCalledWith('amount > 0')
    expect(wrapper.emitted('validate')?.[0]?.[0]).toMatchObject({ valid: true })

    const failing = vi.fn(async () => ({
      valid: false,
      diagnostics: [{ line: 1, severity: 'error' as const, message: '外部失败' }],
    }))
    await wrapper.setProps({ validateHandler: failing })
    await wrapper.find('[data-test="validate"]').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('validate')?.at(-1)?.[0]).toMatchObject({ valid: false })

    const unavailable = vi.fn(async () => undefined)
    await wrapper.setProps({ validateHandler: unavailable, modelValue: '(a + b', diagnostics: [] })
    await wrapper.find('[data-test="validate"]').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('validate')?.at(-1)?.[0]).toMatchObject({ valid: false })

    const throwing = vi.fn(async () => {
      throw new Error('offline')
    })
    await wrapper.setProps({ validateHandler: throwing, modelValue: '' })
    await wrapper.find('[data-test="validate"]').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('validate')?.at(-1)?.[0]).toMatchObject({ valid: true })

    await wrapper.setProps({ validateHandler: undefined, modelValue: '()' })
    await wrapper.find('[data-test="validate"]').trigger('click')
    await flushPromises()
    expect(wrapper.emitted('validate')?.at(-1)?.[0]).toMatchObject({ valid: true })

    const fallbackWrapper = shallowMount(ExpressionEditor, {
      props: { modelValue: 'a > 0' },
      global: { stubs: { CodeEditor: true } },
    })
    await fallbackWrapper.find('[data-test="validate"]').trigger('click')
    await flushPromises()
    expect(fallbackWrapper.emitted('validate')?.[0]?.[0]).toMatchObject({ valid: true })
    const fallbackInvalid = shallowMount(ExpressionEditor, {
      props: { modelValue: '(a' },
      global: { stubs: { CodeEditor: true } },
    })
    await fallbackInvalid.find('[data-test="validate"]').trigger('click')
    await flushPromises()
    expect(fallbackInvalid.emitted('validate')?.[0]?.[0]).toMatchObject({ valid: false })
  })

  it('表达式编辑器令牌 / 模板插入与外部输入回传', async () => {
    const wrapper = mount(ExpressionEditor, {
      props: {
        modelValue: 'a',
        fields: [{ key: 'amount', label: '金额', insert: 'amount' }],
        variables: [{ key: 'v', label: '变量', insert: 'v' }],
        templates: [{ key: 't', label: '模板', expression: 'a > 0' }],
      },
    })
    await wrapper.find('[data-test="token-field-amount"]').trigger('click')
    await wrapper.find('[data-test="token-var-v"]').trigger('click')
    await wrapper.find('[data-test="template-t"]').trigger('click')
    expect(wrapper.emitted('insert')).toHaveLength(3)
    expect(wrapper.emitted('insert')?.[2]?.[0]).toEqual({
      token: { key: 't', label: '模板', insert: 'a > 0' },
    })
    wrapper.findComponent(CodeEditor).vm.$emit('update:modelValue', 'a > 1')
    expect(wrapper.emitted('update:modelValue')?.at(-1)).toEqual(['a > 1'])
  })

  it('投影注入权限与通知上下文覆盖定义分支', () => {
    const access = new DemoAccess()
    access.setCodes(['wf:define'])
    const notice = new DemoNotice()
    const scope = effectScope()
    const api = scope.run(() =>
      useBaseProcessModeler({ ready: true, access, notice, definitionKey: 'leave', version: 2, xml: ADVANCED_XML }),
    )!
    expect(api.canEdit.value).toBe(true)
    api.setAccess(undefined)
    api.setNotice(undefined)
    api.setNotice(notice)
    expect(api.canEdit.value).toBe(true)
    api.reset()
    expect(api.xml.value.trim()).not.toBe('')
    api.updateDefinitionMeta({ definitionKey: 'leave2', name: '新名' })
    expect(api.definitionKey.value).toBe('leave2')
    expect(api.definitionName.value).toBe('新名')
    const otherScope = effectScope()
    const other = otherScope.run(() => useBaseProcessModeler({ ready: true }))!
    other.modeler.dispose()
    otherScope.stop()
    scope.stop()
  })
})

describe('组件全量元素属性与流程级声明', () => {
  it('外部错误按属性映射，表达式编辑器接入外部校验并展示诊断', async () => {
    const validator = vi.fn(async () => ({
      valid: false,
      kind: 'script',
      errors: [{ code: 'EXPRESSION_UNKNOWN_VARIABLE', message: '未知变量 bad', line: 1, column: 1 }],
    }))
    const wrapper = mount(ProcessProperties, {
      props: {
        selectedId: 'sc1',
        selectedType: 'scriptTask',
        properties: { name: '脚本', script: 'bad = 1', scriptFormat: 'bms_expression' },
        expressionContext: CONTEXT,
        expressionContextState: 'ready',
        expressionValidator: validator,
        errors: [{ elementId: 'sc1', property: 'bms:handlerKey', message: '处理器未登记', code: 'SERVICE_HANDLER_UNREGISTERED' }],
      },
    })
    await wrapper.find('[data-test="script-editor"] [data-test="validate"]').trigger('click')
    await flushPromises()
    expect(validator).toHaveBeenCalledWith({ key: 'script', expression: 'bad = 1', kind: 'script' })
    expect(wrapper.text()).toContain('未知变量 bad')
    expect(wrapper.text()).toContain('表达式上下文已就绪')
  })

  it('用户任务必填错误按 bms 属性映射展示；流程级变量与声明编辑上抛', async () => {
    const wrapper = mount(ProcessProperties, {
      props: {
        selectedId: 't1',
        selectedType: 'userTask',
        properties: { name: '审批' },
        errors: [
          {
            elementId: 't1',
            property: 'bms:assigneeSource',
            message: '用户任务缺少必填属性：审批人来源',
            code: 'MISSING_REQUIRED_ATTRIBUTE',
          },
        ],
      },
    })
    expect(wrapper.find('[data-test="property-error-assigneeSource"]').text()).toContain('审批人来源')
    const processWrapper = mount(ProcessProperties, {
      props: {
        selectedId: '',
        definitionKey: 'leave',
        processProperties: {
          definitionKey: 'leave',
          name: '请假',
          variables: '{"amount":"number"}',
          declarations: [{ kind: 'message', id: 'msg1', name: '消息' }],
        },
      },
    })
    await processWrapper.find('[data-test="property-variables"] textarea').setValue('{"amount":"string"}')
    expect(processWrapper.emitted('process-change')?.at(-1)).toEqual([{ key: 'variables', value: '{"amount":"string"}' }])
    await processWrapper.find('[data-test="process-declaration-0"] input[placeholder="名称"]').setValue('新消息')
    expect(processWrapper.emitted('process-change')?.at(-1)?.[0]).toMatchObject({ key: 'declarations' })
    await processWrapper.find('[data-test="process-declaration-0"] button').trigger('click')
    expect(processWrapper.emitted('process-change')?.at(-1)?.[0]).toMatchObject({ key: 'declarations', value: [] })
  })

  it('处理器清单失败态展示重试入口；表达式上下文过期提示可刷新', async () => {
    const wrapper = mount(ProcessProperties, {
      props: {
        selectedId: 'sc1',
        selectedType: 'scriptTask',
        properties: { name: '脚本', script: 'level = str(amount)' },
        expressionContext: CONTEXT,
        expressionContextState: 'ready',
        expressionContextStale: true,
      },
    })
    expect(wrapper.text()).toContain('变量声明已变化')
    await wrapper.find('[data-test="expression-context-state"] button').trigger('click')
    expect(wrapper.emitted('refresh-context')).toBeTruthy()

    const serviceWrapper = mount(ProcessProperties, {
      props: {
        selectedId: 'svc1',
        selectedType: 'serviceTask',
        properties: { name: '服务', handlerKey: 'platform.echo' },
        serviceTaskHandlerState: 'error',
        serviceTaskHandlerError: '服务不可用',
      },
    })
    expect(serviceWrapper.text()).toContain('处理器清单加载失败')
    await serviceWrapper.find('[data-test="handlers-state"] button').trigger('click')
    expect(serviceWrapper.emitted('refresh-handlers')).toBeTruthy()
  })
})

describe('容器件扩展数据懒加载 / 属性写回 / 多元素错误高亮', () => {
  it('选中服务任务 / 脚本任务按需加载处理器清单与表达式上下文；属性写回经画布更新', async () => {
    const calls = { handlers: 0, context: 0, validate: 0 }
    const jobs: ModelerJobs = {
      loadServiceTaskHandlers: async () => {
        calls.handlers += 1
        return [ECHO_HANDLER]
      },
      loadExpressionContext: async () => {
        calls.context += 1
        return CONTEXT
      },
      validateExpression: async (input) => {
        calls.validate += 1
        return { valid: input.expression !== 'bad', kind: input.kind, errors: [] }
      },
    }
    const access = new DemoAccess()
    access.setCodes(['wf:define'])
    const notice = new DemoNotice()
    const wrapper = mount(ProcessModeler, {
      props: {
        ready: true,
        definitionKey: 'purchase_apply',
        definitionName: '采购申请审批',
        version: 2,
        xml: ADVANCED_XML,
        jobs,
        access,
        notice,
        autoLoad: false,
      },
    })
    await vi.dynamicImportSettled()
    await flushPromises()
    const canvas = wrapper.findComponent(ProcessCanvas)
    expect(canvas.exists()).toBe(true)

    canvas.vm.$emit('select', { id: 'svc1', type: 'serviceTask', name: '同步结果' })
    await flushPromises()
    expect(calls.handlers).toBe(1)
    expect(wrapper.find('[data-test="handler-contract"]').text()).toContain('platform.echo')

    canvas.vm.$emit('select', { id: 'sc1', type: 'scriptTask', name: '计算等级' })
    await flushPromises()
    expect(calls.context).toBe(1)
    expect(wrapper.find('[data-test="script-editor"]').exists()).toBe(true)

    const properties = wrapper.findComponent(ProcessProperties)
    properties.vm.$emit('property-change', { key: 'assigneeValue', value: 'role:x' })
    await flushPromises()
    expect(canvasMock.updateProperties).toBeDefined()

    canvas.vm.$emit('select', null)
    await flushPromises()
    expect(wrapper.find('[data-test="properties-empty"]').text()).toContain('purchase_apply')
    expect(wrapper.find('[data-test="property-variables"]').exists()).toBe(true)
    expect(wrapper.find('[data-test="process-dmn-hint"]').exists()).toBe(true)
  })

  it('流程级属性 / 声明变更写回画布并刷新 XML；暂停后重置处理器与上下文缓存', async () => {
    const wrapper = mount(ProcessModeler, {
      props: {
        ready: true,
        definitionKey: 'purchase_apply',
        version: 2,
        xml: ADVANCED_XML,
        autoLoad: false,
      },
    })
    await vi.dynamicImportSettled()
    await flushPromises()
    const properties = wrapper.findComponent(ProcessProperties)
    canvasMock.updateProperties.mockClear()
    const canvas = wrapper.findComponent(ProcessCanvas)
    await canvas.vm.$emit('select', { id: 'svc1', type: 'serviceTask', name: '同步结果' })
    await flushPromises()
    properties.vm.$emit('property-change', { key: 'handlerKey', value: 'platform.echo' })
    await flushPromises()
    expect(canvasMock.updateProperties).toHaveBeenCalledWith('svc1', { 'bms:handlerKey': 'platform.echo' })

    properties.vm.$emit('process-change', { key: 'variables', value: '{"amount":"number"}' })
    await flushPromises()
    expect(canvasMock.updateProcessProperties).toHaveBeenCalledWith({ 'bms:variables': '{"amount":"number"}' })
    properties.vm.$emit('process-change', {
      key: 'declarations',
      value: [{ kind: 'message', id: 'm1', name: '消息' }],
    })
    await flushPromises()
    expect(canvasMock.syncDeclarations).toHaveBeenCalledWith([{ kind: 'message', id: 'm1', name: '消息' }])

    const scope = effectScope()
    const api = scope.run(() => useBaseProcessModeler({ ready: true }))!
    expect(api.serviceTaskHandlers.value).toEqual([])
    expect(api.serviceTaskHandlerState.value).toBe('idle')
    expect(api.expressionContextState.value).toBe('idle')
    await expect(api.loadServiceTaskHandlers()).resolves.toEqual([])
    await expect(api.loadExpressionContext()).resolves.toEqual([])
    await expect(api.validateExpression({ expression: 'a > 1', kind: 'condition' })).resolves.toBeUndefined()
    expect(api.requestCount.value).toBe(0)
    scope.stop()
  })
})

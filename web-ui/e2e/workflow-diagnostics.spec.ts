import { expect, test } from '@playwright/test'

const nodes = [
  { id: 'later', type: 'agent', title: '后续节点', x: 300, y: 80 },
  { id: 'first', type: 'entry', title: '已完成入口', x: 40, y: 80 },
  { id: 'other', type: 'agent', title: '另一失败', x: 300, y: 240 },
]

test.beforeEach(async ({ page }) => {
  await page.route(url => url.pathname.startsWith('/api/'), async route => {
    const path = new URL(route.request().url()).pathname
    let data: unknown = []
    if (path === '/api/auth/csrf') data = { token: 'test-csrf-token' }
    if (path === '/api/auth/me') data = { userId: 1, username: 'test', displayName: 'Test', roles: ['admin'] }
    if (path === '/api/workspace/workflow') data = [{ id: 1, name: '工单整理', status: 'draft', config: { nodes, edges: [{ source: 'first', target: 'later' }, { source: 'first', target: 'other' }] } }]
    if (path.endsWith('/executions')) data = [{ id: 9, status: 'failed', result: { steps: [{ nodeId: 'first', status: 'completed' }, { nodeId: 'later', status: 'failed' }, { nodeId: 'other', status: 'failed' }] } }]
    if (path.endsWith('/diagnostics')) data = { graph: { nodes, edges: [{ source: 'first', target: 'later' }, { source: 'first', target: 'other' }] }, events: [{ id: 1, sequence: 1, eventType: 'queued', timestamp: '2026-12-15T00:00:00Z' }], nodeRuns: ['later', 'other'].map((nodeId, index) => ({ nodeId, agentId: index + 1, status: 'failed', errorType: 'TIMEOUT', attempt: 1, timestamp: '2026-12-15T00:00:00Z', missingFields: [] })) }
    await route.fulfill({ json: { code: 200, data } })
  })
})

test('compare latest attempts without treating missing nodes as fixes', async ({ page }) => {
  await page.route('**/1/executions', route => route.fulfill({ json:{code:200,data:[{id:9},{id:8}]} }))
  await page.route('**/9/diagnostics', route => route.fulfill({ json:{code:200,data:{nodeRuns:[
    {nodeId:'later',attempt:2,status:'completed'}, {nodeId:'later',attempt:1,status:'failed'},
    {nodeId:'other',attempt:1,status:'failed'}, {nodeId:'extra',attempt:1,status:'failed'},
  ]}} }))
  await page.route('**/8/diagnostics', route => route.fulfill({ json:{code:200,data:{nodeRuns:
    ['later','other','absent'].map(nodeId=>({nodeId,status:'failed',attempt:1}))}} }))
  await page.goto('/console/workflows')
  await page.getByRole('button',{name:'运行对比'}).click()
  await page.getByLabel('基准运行').selectOption('8')
  for(const text of ['已修复','持续失败','本次无记录','新增记录']) await expect(page.locator('.review')).toContainText(text)
})

test('trace respects summary and unknown cost; timeline switches back', async ({ page }) => {
  await page.route('**/9/diagnostics', route => route.fulfill({json:{code:200,data:{nodeRuns:
    ['a','b'].map(traceId=>({nodeId:traceId,status:'failed',traceId,attempt:1}))}}}))
  await page.route('**/product/traces/*', route => route.fulfill({json:{code:200,data:{summaryOnly:route.request().url().endsWith('/a'),model:'model-test',total_cost:0,spans:[{id:1,span_type:'tool',duration_ms:23}]}}}))
  await page.goto('/console/workflows')
  await page.getByRole('button',{name:'Trace',exact:true}).click()
  await page.locator('.review select').selectOption('a')
  await expect(page.locator('.review')).toContainText('仅 Trace 摘要')
  await expect(page.locator('.review')).not.toContainText('model-test')
  await page.locator('.review select').selectOption('b')
  await expect(page.locator('.review')).toContainText('23 ms')
  await expect(page.locator('.review')).toContainText('估算成本 未知')
  await page.getByRole('button',{name:'时间线',exact:true}).click()
  await expect(page.getByText('UNKNOWN · 暂无事件记录')).toBeVisible()
  await page.getByRole('button',{name:'流程图',exact:true}).click()
  await expect(page.locator('.studio-shell')).toBeVisible()
})

test('highlights actual node identity and lists every failure', async ({ page }) => {
  await page.goto('/console/workflows')
  await expect(page.locator('[data-node-id="first"]')).toHaveClass(/completed/)
  await expect(page.locator('[data-node-id="later"]')).toHaveClass(/failed/)
  await expect(page.locator('[data-node-id="other"]')).toHaveClass(/failed/)
  await expect(page.locator('.failure-list tbody tr')).toHaveCount(2)
  await expect(page.locator('.connector')).toHaveCount(2)
  await expect(page.locator('.connector').first()).toHaveAttribute('data-source', 'first')
  await expect(page.getByText('重试 2 次后继续')).toHaveCount(0)
  await page.screenshot({ path: 'test-results/workflow-diagnostics-desktop.png', fullPage: true })
  await page.setViewportSize({ width: 390, height: 844 })
  await page.screenshot({ path: 'test-results/workflow-diagnostics-mobile.png', fullPage: true })
  const sizes = await page.evaluate(() => [document.documentElement.scrollWidth, document.documentElement.clientWidth])
  expect(sizes[0]).toBeLessThanOrEqual(sizes[1]!)
})

test('nested drafts save a new template reference without changing the execution', async ({ page }) => {
  let saved: any
  await page.route('**/api/product/workflows/templates', route => {
    saved = route.request().postDataJSON()
    return route.fulfill({ json: { code: 200, data: { id: 88 } } })
  })
  await page.goto('/console/workflows')
  await page.getByRole('button', { name: '编辑定义', exact: true }).click()
  await page.locator('.node-palette button').filter({ hasText: '子流程' }).click()
  await page.getByText('编辑子流程', { exact: true }).click()
  await page.getByLabel('节点名称').fill('新入口')
  await page.getByText('保存子流程版本', { exact: true }).click()
  await expect(page.getByText('编辑子流程', { exact: true })).toBeVisible()
  expect(saved.config.nodes[0].title).toBe('新入口')
  const request = page.waitForRequest(req => req.method() === 'PUT' && req.url().endsWith('/workflow/1'))
  await page.getByText('保存草稿', { exact: true }).click()
  expect((await request).postDataJSON().config.nodes.at(-1).templateId).toBe(88)
})

test('restricted diagnostics omit context and retry controls', async ({ page }) => {
  await page.route('**/diagnostics', route => route.fulfill({ json: { code: 200, data: {
    summaryOnly: true, nodeRuns: [{ nodeId: 'limited', status: 'failed', attempt: 1, errorType: 'TIMEOUT' }],
  } } }))
  await page.goto('/console/workflows')
  await expect(page.locator('.failure-list')).toContainText('limited')
  await expect(page.locator('.studio-shell')).toHaveCount(0)
  await expect(page.getByText('重试执行')).toHaveCount(0)
})

test('uncertain dispatch requires an explicit admin decision before retry', async ({ page }) => {
  await page.route('**/diagnostics', route => route.fulfill({ json: { code: 200, data: { nodeRuns: [
    { nodeId: 'send', status: 'failed', attempt: 3, dispatchId: 'dispatch', requiresReconciliation: true, missingFields: [] },
  ] } } }))
  await page.goto('/console/workflows')
  await page.getByText('确认未执行', { exact: true }).click()
  await expect(page.getByText('重试执行')).toHaveCount(0)
  const request = page.waitForRequest(req => req.url().endsWith('/transition'))
  await page.locator('.el-message-box__btns .el-button--primary').click()
  expect((await request).postDataJSON()).toEqual({ action: 'reconcile', decision: 'not_applied', nodeId: 'send', attempt: 3, dispatchId: 'dispatch' })
})

test('three failures, unknown status and anomalous events remain distinct on mobile', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.route('**/diagnostics', route => route.fulfill({ json: { code: 200, data: {
    status: 'FUTURE_STATE', graph: { nodes, edges: [] },
    nodeRuns: nodes.map((n, i) => ({ nodeId: n.id, agentId: i+1, status: 'FAILED', errorType: 'TIMEOUT', attempt: 1 })),
    events: [{id:2,sequence:2,eventType:'node_started',nodeId:'first'}, {id:1,sequence:1,eventType:'node_completed',nodeId:'first'}],
  } } }))
  await page.goto('/console/workflows')
  await expect(page.locator('.run-head')).toContainText('未知状态 · FUTURE_STATE')
  await expect(page.locator('.failure-list tbody tr')).toHaveCount(3)
  await expect(page.locator('.execution-timeline')).toContainText('状态异常')
  await page.locator('[data-node-id="first"]').click()
  await expect(page.locator('.property-panel')).toContainText('Agent #2')
  await expect(page.locator('.flow-canvas')).toBeHidden()
  await page.getByRole('button',{name:'依赖图',exact:true}).click()
  await expect(page.locator('.flow-canvas')).toBeVisible()
})

test('nested failure opens the frozen graph with upstream paths and incomplete events', async ({page}) => {
  await page.route('**/diagnostics', route=>route.fulfill({json:{code:200,data:{
    graph:{nodes:[{id:'sub',type:'subflow',childGraph:{nodes:[{id:'sub/a',type:'entry'},{id:'sub/b',type:'agent'}],edges:[{source:'sub/a',target:'sub/b'}]}}],edges:[]},
    nodeRuns:[{nodeId:'sub/b',attempt:1,status:'failed',errorType:'UNKNOWN'}],
    events:[{id:1,eventType:'execution_error',missingFields:['timestamp']}],
  }}}))
  await page.goto('/console/workflows')
  await expect(page.locator('.connector.upstream')).toHaveCount(1)
  await expect(page.locator('.execution-timeline')).toContainText('缺失 timestamp')
  await page.getByText('返回上层 · sub').click()
  await page.getByText('查看历史子图').click()
  await expect(page.locator('[data-node-id="sub/b"]')).toHaveClass(/failed/)
})

test('branch saves typed conditions and both destinations',async ({page})=>{
  await page.goto('/console/workflows')
  await page.getByText('编辑定义',{exact:true}).click()
  await page.getByText('条件分支',{exact:true}).click()
  await page.getByLabel('等于（JSON 值）').fill('true')
  for (const title of ['yes','no']) {
    await page.locator('.node-palette button').filter({hasText:'输出'}).click()
    await page.getByLabel('节点名称').fill(title)
  }
  await page.locator('.flow-node-card.branch').click()
  for (const [index,title] of ['yes','no'].entries()) {
    await page.locator('.property-panel .el-select').nth(index+1).click()
    const list = await page.locator('.property-panel [role=combobox][aria-expanded=true]').getAttribute('aria-controls')
    await page.locator(`#${list}`).getByRole('option',{name:new RegExp('^'+title)}).click()
    await page.keyboard.press('Escape')
  }
  const saved = page.waitForRequest(r=>r.method()==='PUT' && r.url().endsWith('/workflow/1'),{timeout:8000})
  await page.getByText('保存草稿',{exact:true}).click()
  const config = (await saved).postDataJSON().config
  expect(config.nodes.find((n:any)=>n.type==='branch').condition.equals).toBe(true)
  expect(config.edges.slice(-2).map((e:any)=>e.condition)).toEqual(['true','false'])
})

test('diagnostic errors remain visible', async ({ page }) => {
  await page.route('**/diagnostics', route => route.fulfill({ status: 503, json: { message: 'unavailable' } }))
  await page.goto('/console/workflows')
  await expect(page.locator('.failure-list')).toContainText('诊断数据读取失败')
})

test('a failed save prevents workflow execution', async ({ page }) => {
  let runs = 0
  await page.route('**/api/workspace/workflow/1', route => route.fulfill({ json: { code: 400, message: 'invalid graph' } }))
  await page.route('**/api/workspace/workflow/1/run', route => {
    runs++
    return route.fulfill({ json: { code: 200, data: {} } })
  })
  await page.goto('/console/workflows')
  await expect(page.locator('[data-node-id="first"]')).toBeVisible()
  await page.getByRole('button', { name: '编辑定义', exact: true }).click()
  await page.getByRole('button', { name: '运行流程', exact: true }).click()
  await expect(page.getByText('invalid graph', { exact: true })).toBeVisible()
  expect(runs).toBe(0)
})

test('a successful retry clears only its historical failure', async ({ page }) => {
  await page.route('**/diagnostics', route => route.fulfill({ json: { code: 200, data: { nodeRuns: [
    { nodeId: 'later', status: 'failed', attempt: 1, missingFields: [] },
    { nodeId: 'other', status: 'failed', attempt: 1, missingFields: [], suggestedAction: 'Review inputRefs', ruleId: 'workflow.error.dependency_missing' },
    { nodeId: 'later', status: 'completed', attempt: 2, missingFields: [] },
  ] } } }))
  await page.goto('/console/workflows')
  await expect(page.locator('.failure-list tbody tr')).toHaveCount(1)
  await expect(page.locator('.failure-list tbody tr')).toContainText('other')
  await expect(page.locator('.failure-list')).toContainText('Review inputRefs')
})

test('the reproducible workflow tutorial is served from the docs page', async ({ page }) => {
  await page.goto('/docs?doc=workflow-diagnostics.md')
  await page.getByRole('checkbox',{name:'配置并发布 Agent'}).check()
  await expect(page.getByText('演练自查 1/6')).toBeVisible()
  await expect(page.locator('.reader-meta')).toContainText('implemented')
  await expect(page.getByRole('heading', { name: '完成一次成功交接', exact: true })).toBeVisible()
  await expect(page.getByRole('heading', { name: '安全故障演练', exact: true })).toBeVisible()
  await expect(page.getByText('diagnostics.failure-injection.enabled=true', { exact: false }).first()).toBeVisible()
})

test('retry and approval resume are legal; restart after cancellation is flagged', async ({page})=>{
  const events=['node_failed','node_retrying','node_started','node_waiting_for_approval','node_started','node_cancelled','node_running'].map((eventType,id)=>({id,sequence:id,nodeId:'later',eventType}))
  await page.route('**/9/diagnostics',route=>route.fulfill({json:{code:200,data:{events,nodeRuns:[{nodeId:'later',status:'cancelled',attempt:2}]}}}))
  await page.goto('/console/workflows')
  await expect(page.locator('.execution-timeline [role=alert]')).toHaveCount(1)
  await expect(page.locator('.execution-timeline [role=alert]')).toContainText('node_cancelled → node_running')
})

test('manual retry requires confirmation and sends an explicit side-effect acknowledgment', async ({ page }) => {
  let body: Record<string, unknown> | undefined
  await page.route('**/api/workspace/workflow/executions/9/transition', route => {
    body = route.request().postDataJSON()
    return route.fulfill({ json: { code: 200, data: { executionId: 9, status: 'queued' } } })
  })
  await page.goto('/console/workflows')
  const retry = page.getByRole('button', { name: '重试执行', exact: true })
  await expect(retry).toBeDisabled()
  await page.getByRole('checkbox', { name: '我已核对外部动作并确认重试的副作用' }).check()
  await retry.click()
  await expect(page.getByText('执行状态已更新', { exact: true })).toBeVisible()
  expect(body).toEqual({ action: 'retry', confirmSideEffects: true })
  await expect(retry).toBeDisabled()
})

test('approval targets the waiting node and authorization failure remains visible', async ({ page }) => {
  await page.route('**/api/workspace/workflow/1/executions', route => route.fulfill({ json: { code: 200, data: [{ id: 9, status: 'waiting_for_approval', result: { steps: [] } }] } }))
  await page.route('**/diagnostics', route => route.fulfill({ json: { code: 200, data: { graph: { nodes, edges: [] }, nodeRuns: [{ nodeId: 'review', status: 'waiting_for_approval', attempt: 1, missingFields: [] }], events: [] } } }))
  let body: Record<string, unknown> | undefined
  await page.route('**/api/workspace/workflow/executions/9/transition', route => {
    body = route.request().postDataJSON()
    return route.fulfill({ json: { code: 403, message: 'Only the workflow owner may approve' } })
  })
  await page.goto('/console/workflows')
  await expect(page.getByRole('button', { name: '重试执行', exact: true })).toHaveCount(0)
  await page.getByRole('button', { name: '批准', exact: true }).click()
  await expect(page.getByText('Only the workflow owner may approve', { exact: true })).toBeVisible()
  expect(body).toEqual({ action: 'approve', nodeId: 'review', confirmSideEffects: false })
  await expect(page.getByRole('button', { name: '拒绝', exact: true })).toBeEnabled()
})

test('historical graph stays read-only and shows dependencies, impact and ordered events', async ({ page }) => {
  await page.route('**/diagnostics', route => route.fulfill({ json: { code: 200, data: {
    graph: { nodes: [
      { id: 'historic', type: 'agent', title: '历史 Agent', x: 40, y: 80 },
      { id: 'downstream', type: 'output', title: '受影响输出', x: 300, y: 80, inputRefs: [{ fromNodeId: 'historic', outputKey: 'result' }] },
    ], edges: [] },
    nodeRuns: [{ nodeId: 'historic', agentId: 1, agentVersion: 3, model: 'frozen-model', traceId: 'trace-linked', status: 'failed', attempt: 1, errorType: 'TIMEOUT', missingFields: [] }],
    events: [{ id: 10, sequence: 1, eventType: 'node_started', nodeId: 'historic', timestamp: '2026-12-15T00:00:00Z' },
      { id: 11, sequence: 2, eventType: 'execution_error', nodeId: 'historic', parentEventId: 10, causationId: 10, timestamp: '2026-12-15T00:00:01Z' }],
  } } }))
  await page.goto('/console/workflows')
  await expect(page.locator('[data-node-id="historic"]')).toHaveClass(/failed/)
  await expect(page.locator('[data-node-id="downstream"]')).toHaveClass(/affected/)
  await expect(page.locator('[data-node-id="first"]')).toHaveCount(0)
  await expect(page.locator('.connector.input')).toHaveCount(1)
  await expect(page.locator('.execution-timeline li')).toHaveCount(2)
  await expect(page.locator('.execution-timeline li').last()).toContainText('来源事件 10')
  await page.locator('[data-node-id="historic"]').click()
  await expect(page.locator('.property-panel input').first()).toBeDisabled()
  await expect(page.locator('.trace-identity')).toContainText('frozen-model')
  await expect(page.getByRole('button', { name: '保存草稿', exact: true })).toBeDisabled()
  await page.getByRole('button', { name: '编辑定义', exact: true }).click()
  await expect(page.locator('[data-node-id="first"]')).toBeVisible()
  await expect(page.locator('[data-node-id="historic"]')).toHaveCount(0)
})

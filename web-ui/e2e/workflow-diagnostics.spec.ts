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
    if (path.endsWith('/diagnostics')) data = { nodeRuns: ['later', 'other'].map((nodeId, index) => ({ nodeId, agentId: index + 1, status: 'failed', errorType: 'TIMEOUT', attempt: 1, timestamp: '2026-12-15T00:00:00Z', missingFields: [] })) }
    await route.fulfill({ json: { code: 200, data } })
  })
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
  await expect(page.getByRole('heading', { name: '完成一次成功交接', exact: true })).toBeVisible()
  await expect(page.getByRole('heading', { name: '安全故障演练', exact: true })).toBeVisible()
  await expect(page.getByText('diagnostics.failure-injection.enabled=true', { exact: false }).first()).toBeVisible()
})

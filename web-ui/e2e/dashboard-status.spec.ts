import { expect, test } from '@playwright/test'

const overview = {
  agents: { total: 4, published: 2 }, governance: { pendingApprovals: 1 },
  usage: { last7Days: [] }, runtime: { status: 'UP' }, recentActivity: [],
}

test.beforeEach(async ({ page }) => {
  await page.route(url => url.pathname.startsWith('/api/'), route => {
    const path = new URL(route.request().url()).pathname
    const data = path === '/api/auth/me'
      ? { userId: 1, username: 'test', displayName: 'Test', roles: ['admin'] }
      : path === '/api/platform/overview' ? overview : []
    return route.fulfill({ json: { code: 200, data } })
  })
})

test('observed failures are separate from unavailable measurements', async ({ page }) => {
  await page.route('**/api/platform/overview', route => route.fulfill({json:{code:200,data:{...overview,runtime:{},
    observations:{failed:3,waiting:2,running:1,calls:[{kind:'model',samples:9,failed:2}]}}}}))
  await page.goto('/console/dashboard')
  await expect(page.locator('.runtime-panel')).toContainText('模型：9 次调用，2 次失败')
  await expect(page.locator('.runtime-panel')).toContainText('工具：数据尚不可用')
  await expect(page.locator('.runtime-badge')).toHaveText('UNKNOWN')
  await expect(page.locator('.metric-grid article').first().locator('strong')).toHaveText('3')
  await expect(page.locator('.usage-foot')).not.toContainText('USD')
})

test('dashboard links a failure to its exact workflow and run on mobile', async ({page})=>{
  await page.setViewportSize({width:390,height:844})
  await page.route('**/api/platform/overview', route=>route.fulfill({json:{code:200,data:{...overview,observations:{recent:[{resource_id:12,id:2,name:'回归工作流',status:'failed'}]}}}}))
  await page.route('**/api/workspace/workflow',route=>route.fulfill({json:{code:200,data:[{id:12,name:'回归工作流',config:{nodes:[]}}]}}))
  await page.route('**/12/executions',route=>route.fulfill({json:{code:200,data:[{id:3,status:'completed'},{id:2,status:'failed'}]}}))
  await page.route('**/2/diagnostics',route=>route.fulfill({json:{code:200,data:{summaryOnly:true,nodeRuns:[{nodeId:'calculate',status:'failed',errorType:'POLICY_REJECTED'}]}}}))
  await page.goto('/console/dashboard')
  await page.getByRole('link',{name:/回归工作流/}).click()
  await expect(page.locator('.run-head')).toContainText('#2')
  await expect(page.locator('.failure-list')).toContainText('POLICY_REJECTED')
})

test('failed overview hides default metrics and recovers after refresh', async ({ page }) => {
  await page.route('**/api/platform/overview', route => route.fulfill({ status: 503, json: { message: 'unavailable' } }))
  await page.goto('/console/dashboard')
  await expect(page.getByRole('alert')).toContainText('工作台数据读取失败')
  await expect(page.locator('.metric-grid')).toHaveCount(0)
  await expect(page.locator('.service-map')).toHaveCount(0)
  await page.unroute('**/api/platform/overview')
  await page.getByRole('button', { name: '刷新', exact: true }).click()
  await expect(page.locator('.metric-grid')).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Python 运行时可用', exact: true })).toBeVisible()
  await expect(page.locator('.service-node').filter({ hasText: 'Data Layer' })).toContainText('UNKNOWN')
})

test('incomplete overview stays unavailable and failed refresh hides stale values', async ({ page }) => {
  await page.route('**/api/platform/overview', route => route.fulfill({ json: { code: 200, data: {} } }))
  await page.goto('/console/dashboard')
  await expect(page.getByRole('alert')).toContainText('工作台数据读取失败')
  await expect(page.locator('.metric-grid')).toHaveCount(0)
  await page.unroute('**/api/platform/overview')
  await page.getByRole('button', { name: '刷新', exact: true }).click()
  await expect(page.locator('.metric-grid')).toBeVisible()
  await page.route('**/api/platform/overview', route => route.fulfill({ status: 503, json: {} }))
  await page.getByRole('button', { name: '刷新', exact: true }).click()
  await expect(page.getByRole('alert')).toBeVisible()
  await expect(page.locator('.metric-grid')).toHaveCount(0)
})

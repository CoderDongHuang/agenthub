import { expect, test, type Page } from '@playwright/test'

const consoleErrors: string[] = []

function watchConsole(page: Page) {
  page.on('console', message => {
    if (message.type() === 'error') consoleErrors.push(message.text())
  })
  page.on('pageerror', error => consoleErrors.push(error.message))
}

async function expectNoPageOverflow(page: Page) {
  const sizes = await page.evaluate(() => ({
    clientWidth: document.documentElement.clientWidth,
    scrollWidth: document.documentElement.scrollWidth,
  }))
  expect(sizes.scrollWidth).toBeLessThanOrEqual(sizes.clientWidth)
}

async function loginWithLocalDemoAccount(page: Page) {
  await page.goto('/login')
  await page.getByRole('button', { name: '填入 admin / admin123' }).click()
  await page.getByRole('button', { name: '进入工作台' }).click()
  await expect(page).toHaveURL(/\/console\/dashboard$/)
  await expect(page.getByRole('heading', { name: '工作台' })).toBeVisible()
}

test.describe.serial('AgentMesh live system in Microsoft Edge', () => {
  test.beforeEach(async ({ page }) => {
    consoleErrors.length = 0
    watchConsole(page)
  })

  test('public and authenticated pages remain usable on desktop and mobile', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 })
    await page.goto('/')
    await expect(page.locator('h1')).toBeVisible()
    await expectNoPageOverflow(page)

    await page.setViewportSize({ width: 390, height: 844 })
    await page.reload()
    await expect(page.locator('h1')).toBeVisible()
    await expectNoPageOverflow(page)

    await loginWithLocalDemoAccount(page)
    await expectNoPageOverflow(page)
    expect(consoleErrors).toEqual([])
  })

  test('creates and runs a persisted workflow through the real services', async ({ page }) => {
    await page.setViewportSize({ width: 1440, height: 900 })
    await loginWithLocalDemoAccount(page)
    await page.goto('/console/workflows')
    await expect(page.getByRole('heading', { name: '流程编排' })).toBeVisible()
    await expectNoPageOverflow(page)
    await page.getByRole('button', { name: '新建流程' }).click()
    await expect(page.getByText('工单输入交接').first()).toBeVisible()

    const executionResponse = page.waitForResponse(response =>
      response.request().method() === 'POST' && /\/api\/workspace\/workflow\/\d+\/run$/.test(response.url()))
    await page.getByRole('button', { name: '运行流程' }).click()
    const executionPayload = await (await executionResponse).json()
    expect(executionPayload.code, executionPayload.message).toBe(200)
    expect(executionPayload.data?.executionId || executionPayload.data?.id).toBeTruthy()
    await expect(page.getByText('流程执行完成')).toBeVisible({ timeout: 100_000 })
    await expect(page.locator('.workflow-summary').getByText('completed', { exact: true })).toBeVisible()
    expect(consoleErrors).toEqual([])
  })

  test('executes a Python tool from a persisted workflow', async ({ page }) => {
    await loginWithLocalDemoAccount(page)
    const created = await page.evaluate(async () => {
      const csrf = await (await fetch('/api/auth/csrf')).json()
      const token = decodeURIComponent(document.cookie.split('; ').find(item => item.startsWith('XSRF-TOKEN='))?.slice(11) || '')
      const response = await fetch('/api/workspace/workflow', {
        method: 'POST', headers: { 'Content-Type': 'application/json', 'X-XSRF-TOKEN': token || csrf.data.token },
        body: JSON.stringify({ name: 'Python tool live test', status: 'draft', config: { version: 1, nodes: [
          { id: 'calculate', type: 'tool', title: 'Calculate', toolName: 'calculator', arguments: { expression: '2+3' }, x: 40, y: 80 },
        ], edges: [] } }),
      })
      return response.json()
    })
    expect(created.code, created.message).toBe(200)
    await page.goto('/console/workflows')
    await expect(page.getByText('Python tool live test').first()).toBeVisible()
    const executionResponse = page.waitForResponse(response => response.request().method() === 'POST' && response.url().endsWith(`/api/workspace/workflow/${created.data.id}/run`))
    await page.getByRole('button', { name: '运行流程' }).click()
    const payload = await (await executionResponse).json()
    expect(payload.code, payload.message).toBe(200)
    await expect(page.getByText('流程执行完成')).toBeVisible({ timeout: 100_000 })
    await expect(page.locator('.workflow-summary').getByText('completed', { exact: true })).toBeVisible()
    expect(consoleErrors).toEqual([])
  })
})

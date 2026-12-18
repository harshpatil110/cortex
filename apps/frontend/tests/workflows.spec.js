import { test, expect } from '@playwright/test'

const memory = {
  id: 'memory-1',
  content_type: 'web_page',
  created_at: '2026-06-01T10:00:00Z',
  raw_transcript: 'Full saved document text',
  ai_summary: {
    title: 'Saved document',
    abstract: 'A useful document',
    tags: ['test'],
  },
}
const syllabus = {
  id: 'path-1',
  title: 'Document curriculum',
  topic_context: 'Documents',
  syllabus_structure: {
    title: 'Document curriculum',
    steps: [
      {
        order: 1,
        memory_id: memory.id,
        step_title: 'Read the document',
        objectives: ['Learn'],
        estimated_minutes: 5,
      },
    ],
  },
}

test.beforeEach(async ({ page }) => {
  page.on('pageerror', (error) => {
    throw error
  })
  await page.route('**/api/**', async (route) => {
    const path = new URL(route.request().url()).pathname
    let body = {}
    if (path === '/api/memories') body = { results: [memory] }
    if (path === `/api/memories/${memory.id}`) body = memory
    if (path === '/api/plates') body = { data: [] }
    if (path === '/api/search')
      body = {
        results: [
          {
            id: memory.id,
            title: 'Search result',
            content_type: 'web_page',
            snippet:
              '<mark>saved</mark><img src=x onerror="window.injected=true">',
          },
        ],
      }
    if (path === '/api/graph')
      body = {
        nodes: [
          { id: memory.id, title: 'Saved document', content_type: 'web_page' },
        ],
        edges: [],
      }
    if (path === '/api/syllabus')
      body = {
        data: route.request().method() === 'POST' ? syllabus : [syllabus],
      }
    if (path === '/api/syllabus/path-1') body = { data: syllabus }
    if (path === '/api/ingest/url')
      body = { job_id: 'job-1', memory_id: memory.id }
    if (path === '/api/jobs/job-1/stream') {
      return route.fulfill({
        contentType: 'text/event-stream',
        body: 'data: {"status":"COMPLETE","current_stage":"COMPLETE"}\n\n',
      })
    }
    if (path === '/api/chat') {
      return route.fulfill({
        contentType: 'text/event-stream',
        body: 'data: {"type":"token","text":"Answer [Saved document]"}\n\ndata: {"type":"sources","sources":[{"memory_id":"memory-1","title":"Saved document"}]}\n\n',
      })
    }
    return route.fulfill({ json: body })
  })
})

test('search safely renders hostile snippets and opens full document', async ({
  page,
}) => {
  await page.goto('/search?q=saved')
  await expect(page.locator('mark')).toHaveText('saved')
  await expect(page.locator('img[src="x"]')).toHaveCount(0)
  expect(await page.evaluate(() => window.injected)).toBeUndefined()
  await page.getByText('Search result', { exact: true }).click()
  await expect(page.getByText('Full saved document text')).toHaveCount(1)
})

test('dashboard opens ingestion, generates a curriculum, and persists step completion', async ({
  page,
}) => {
  const errors = []
  page.on('pageerror', (error) => errors.push(error.message))
  await page.goto('/dashboard')
  await page.getByRole('button', { name: 'Add content', exact: true }).click()
  await page
    .getByPlaceholder('https://www.instagram.com/reel/...')
    .fill('https://example.com/article')
  await page.getByRole('button', { name: 'Ingest URL' }).click()
  await expect(page.getByText('Complete', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Close add content' }).click()
  await page.getByRole('button', { name: 'Select', exact: true }).click()
  await page.getByRole('heading', { name: 'Saved document' }).click()
  await page.getByPlaceholder('e.g., Learn Machine Learning').fill('Documents')
  await page.getByRole('button', { name: 'Generate Learning Path' }).click()
  await expect(page).toHaveURL(/syllabus\/path-1/)
  await page
    .getByRole('button', { name: 'Mark step 1 complete', exact: true })
    .click()
  await page.reload()
  await expect(
    page.getByRole('button', { name: 'Mark step 1 incomplete' })
  ).toHaveAttribute('aria-pressed', 'true')
  expect(errors).toEqual([])
})

test('syllabus index lists saved paths and graph clears filtered nodes', async ({
  page,
}) => {
  await page.goto('/syllabus')
  await page
    .getByRole('link', { name: 'Document curriculum Documents' })
    .click()
  await expect(page.getByText('Step 1: Read the document')).toBeVisible()
  await page.goto('/graph')
  await expect(
    page.locator('svg[aria-label="Memory knowledge graph"] circle')
  ).toHaveCount(1)
  await page.getByLabel('Articles', { exact: true }).uncheck()
  await expect(
    page.locator('svg[aria-label="Memory knowledge graph"] circle')
  ).toHaveCount(0)
})

test('chat streams an answer and opens a citation', async ({ page }) => {
  await page.goto('/chat')
  await page
    .getByPlaceholder('Ask Cortex anything... (Shift+Enter for new line)')
    .fill('What did I save?')
  await page
    .getByPlaceholder('Ask Cortex anything... (Shift+Enter for new line)')
    .press('Enter')
  await expect(
    page.getByText('Answer [Saved document]', { exact: true })
  ).toBeVisible()
  await page.getByRole('button', { name: 'Saved document Memory' }).click()
  await expect(page.getByText('Full saved document text')).toBeVisible()
})

test('chat handles an unterminated final event and service failure', async ({
  page,
}) => {
  await page.route('**/api/chat', (route) =>
    route.fulfill({
      contentType: 'text/event-stream',
      body: 'data: {"type":"error","error":"AI service unavailable"}',
    })
  )
  await page.goto('/chat')
  const input = page.getByPlaceholder(
    'Ask Cortex anything... (Shift+Enter for new line)'
  )
  await input.fill('Question')
  await input.press('Enter')
  await expect(page.getByText('Error: AI service unavailable')).toBeVisible()
  await expect(input).toBeEnabled()
})

test('dashboard distinguishes failed loading from an empty library', async ({
  page,
}) => {
  await page.route('**/api/memories?**', (route) =>
    route.fulfill({ status: 503, json: { message: 'Unavailable' } })
  )
  await page.goto('/dashboard')
  await expect(page.getByRole('alert')).toContainText(
    'Unable to load memories',
    { timeout: 15000 }
  )
  await expect(page.getByText('No memories yet')).toHaveCount(0)
})

test('empty-state add button opens ingestion', async ({ page }) => {
  await page.route('**/api/memories?**', (route) =>
    route.fulfill({ json: { results: [] } })
  )
  await page.goto('/dashboard')
  await page.getByRole('button', { name: 'Add your first memory' }).click()
  await expect(page.getByRole('button', { name: 'Ingest URL' })).toBeVisible()
})

test('mobile dashboard remains within viewport', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/dashboard')
  await expect(
    page.getByRole('heading', { name: 'Dashboard', exact: true })
  ).toBeVisible()
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth)
  ).toBeLessThanOrEqual(390)
})

test('normal app routes emit no browser console errors', async ({ page }) => {
  const errors = []
  page.on('console', (message) => {
    if (message.type() === 'error') errors.push(message.text())
  })
  page.on('pageerror', (error) => errors.push(error.message))
  for (const path of [
    '/dashboard',
    '/search?q=saved',
    '/graph',
    '/chat',
    '/syllabus',
  ]) {
    await page.goto(path)
    await expect(page.locator('main')).toBeVisible()
  }
  expect(errors).toEqual([])
})

test('memory and search cards are usable from the keyboard', async ({
  page,
}) => {
  await page.goto('/dashboard')
  const card = page.getByRole('button', { name: 'Open Saved document' })
  await card.focus()
  await page.keyboard.press('Enter')
  await expect(page.getByText('Full saved document text')).toBeVisible()
  await page.getByRole('button', { name: 'Close memory details' }).click()
  await page.goto('/search?q=saved')
  const result = page.getByRole('button', { name: 'Open Search result' })
  await result.focus()
  await page.keyboard.press('Space')
  await expect(page.getByText('Full saved document text')).toBeVisible()
  await page.goto('/graph')
  const node = page.locator(
    'svg[aria-label="Memory knowledge graph"] circle[role="button"]'
  )
  await node.focus()
  await page.keyboard.press('Enter')
  await expect(page.getByText('Full saved document text')).toBeVisible()
})

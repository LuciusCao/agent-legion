import { expect, test, type Browser, type Page } from '@playwright/test'
import { existsSync, mkdirSync, readFileSync } from 'node:fs'
import { dirname } from 'node:path'
import {
  assertTitleControlsAndTabs,
  verifyAgentPanelAndWorkspaceTabs,
  writeAcceptanceNotes,
} from './studioAgentLayout'

type Credentials = { username: string; password: string }
type Runtime = {
  frontend_url: string
  admin: Credentials
  editor: Credentials
  viewer: Credentials
  studio: {
    agent_id: string
    home_workspace_id: string
    planning_content_hash: string
    requests: Record<'share' | 'run_resume', string>
  }
}

const runtimePath =
  process.env.E2E_EXPANSION_RUNTIME ??
  new URL('../../data/e2e-run-expansion/environment.json', import.meta.url)
    .pathname
const hasRuntime = existsSync(runtimePath)
test.skip(!hasRuntime, 'needs the isolated Studio acceptance runtime')
const runtime = (
  hasRuntime ? JSON.parse(readFileSync(runtimePath, 'utf8')) : {}
) as Runtime
const CSRF = { 'x-agent-legion-request': '1' }

test.use({
  baseURL: runtime.frontend_url,
  viewport: { width: 1440, height: 900 },
  deviceScaleFactor: 2,
  locale: 'zh-CN',
})

async function login(page: Page, credentials: Credentials) {
  const response = await page.request.post('/api/auth/login', {
    headers: CSRF,
    data: credentials,
  })
  expect(response.ok()).toBeTruthy()
}

async function capture(page: Page, filename: string, selector?: string) {
  const output = process.env.UI_ACCEPTANCE_DIR
  if (!output) return
  const path = `${output}/1569-studio-agent-workspace/${filename}.png`
  if (process.env.UI_ACCEPTANCE_ONLY_NEW === '1' && existsSync(path)) return
  mkdirSync(dirname(path), { recursive: true })
  if (selector) {
    await page.locator(selector).screenshot({ path, animations: 'disabled' })
  } else {
    await page.screenshot({ path, fullPage: true, animations: 'disabled' })
  }
}

async function createMemberContext(
  browser: Browser,
  credentials: Credentials,
  mobile = false
) {
  const context = await browser.newContext({
    baseURL: runtime.frontend_url,
    viewport: mobile
      ? { width: 390, height: 844 }
      : { width: 1440, height: 900 },
    deviceScaleFactor: 2,
    locale: 'zh-CN',
  })
  const page = await context.newPage()
  await login(page, credentials)
  return { context, page }
}

test('Agent 顶部 controls 与 Workspace 权限 tab 布局', async ({ page }) => {
  test.setTimeout(180_000)
  await login(page, runtime.admin)
  await page.goto(
    `/workspaces/${runtime.studio.home_workspace_id}/workflow-studio`
  )
  await verifyAgentPanelAndWorkspaceTabs(
    page,
    capture,
    runtime.studio.agent_id,
    runtime.studio.home_workspace_id
  )
  writeAcceptanceNotes()
})

test('新布局保留下双门卡片与 viewer 控制', async ({ browser }) => {
  test.setTimeout(120_000)
  const { context: editorContext, page: editorPage } =
    await createMemberContext(browser, runtime.editor)
  await editorPage.goto(
    `/workspaces/${runtime.studio.home_workspace_id}/workflow-studio`
  )
  await editorPage.getByRole('button', { name: '选择会话' }).click()
  await editorPage
    .getByRole('list', { name: '会话列表' })
    .locator('button')
    .filter({ hasText: '跨 Workspace 人工确认' })
    .first()
    .click()
  await assertTitleControlsAndTabs(editorPage, false, false)
  const share = editorPage.locator(
    `[data-request-id="${runtime.studio.requests.share}"]`
  )
  const resume = editorPage.locator(
    `[data-request-id="${runtime.studio.requests.run_resume}"]`
  )
  await expect(share).toHaveAttribute('data-request-status', 'confirmed')
  await expect(resume).toHaveAttribute('data-request-status', 'confirmed')
  await expect(resume.getByText(/共 6 条/).first()).toBeVisible()
  await expect(
    resume.getByText(runtime.studio.planning_content_hash)
  ).toHaveCount(0)
  await resume.scrollIntoViewIfNeeded()
  await capture(editorPage, '09-editor-confirmed-cards-layout')
  await capture(
    editorPage,
    '09b-editor-confirmed-card-detail',
    `[data-request-id="${runtime.studio.requests.run_resume}"]`
  )
  await editorContext.close()

  const { context: viewerContext, page: viewerPage } =
    await createMemberContext(browser, runtime.viewer, true)
  await viewerPage.goto(
    `/workspaces/${runtime.studio.home_workspace_id}/workflow-studio`
  )
  await assertTitleControlsAndTabs(viewerPage, true, false)
  await expect(
    viewerPage.getByRole('button', { name: '＋ 新对话' })
  ).toBeDisabled()
  const tabs = viewerPage.getByRole('tablist', { name: 'Agent 助手视图' })
  await tabs.getByRole('tab', { name: /后台任务/ }).click()
  await expect(tabs.getByRole('tab', { name: /后台任务/ })).toHaveAttribute(
    'aria-selected',
    'true'
  )
  await tabs.getByRole('tab', { name: '对话', exact: true }).click()
  await capture(viewerPage, '10-viewer-controls-mobile')
  await viewerContext.close()
  writeAcceptanceNotes()
})

import { expect, test, type Browser, type Page } from '@playwright/test'
import { existsSync, mkdirSync, readFileSync } from 'node:fs'
import { dirname } from 'node:path'
import type { components } from '../src/generated/api'
import {
  openWorkspacePermissions,
  verifyAgentPanelAndWorkspaceTabs,
  writeAcceptanceNotes,
} from './studioAgentLayout'

type Credentials = { username: string; password: string }
type ActionRequest = components['schemas']['StudioAgentActionRequestRecord']
type Runtime = {
  frontend_url: string
  admin: Credentials
  viewer: Credentials
  editor: Credentials
  seed: { source_workspace_id: string; target_workspace_id: string }
  editor_scoped_token?: string
  studio: {
    session_id: string
    agent_id: string
    home_workspace_id: string
    source_workspace_id: string
    share_target_workspace_id: string
    run_id: string
    planning_content_hash: string
    items_total: number
    requests: Record<
      'share' | 'run_create' | 'run_resume' | 'cancel' | 'revoke',
      string
    >
    request_payloads: Record<string, ActionRequest>
    editor_user_id: string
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

function editorScopedToken(): string {
  if (runtime.editor_scoped_token) return runtime.editor_scoped_token
  const sinkPath = new URL(
    '../../data/e2e-run-expansion/studio-agent-main.json.sink.jsonl',
    import.meta.url
  ).pathname
  const events = readFileSync(sinkPath, 'utf8')
    .split(/\r?\n/)
    .filter((line) => line.trim().length > 0)
    .map(
      (line) =>
        JSON.parse(line) as {
          received?: {
            method?: string
            params?: {
              mcpServers: { headers: { name: string; value: string }[] }[]
            }
          }
        }
    )
  const sessionNew = events.find(
    (event) => event.received?.method === 'session/new'
  )!
  const headers = sessionNew.received!.params.mcpServers[0].headers as {
    name: string
    value: string
  }[]
  return headers
    .find((header) => header.name === 'Authorization')!
    .value.replace(/^Bearer /, '')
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

function requestCard(page: Page, key: string) {
  return page.locator(`[data-request-id="${runtime.studio.requests[key]}"]`)
}

async function dialogConfirmationKey(page: Page): Promise<string> {
  const key = await page
    .getByRole('dialog')
    .getByText('确认幂等键', { exact: true })
    .locator('..')
    .locator('code')
    .textContent()
  expect(key).toBeTruthy()
  return key!
}

async function submitConfirmation(
  page: Page,
  requestId: string,
  confirmName: string,
  confirmationKey: string
) {
  const dialog = page.getByRole('dialog')
  const [response] = await Promise.all([
    page.waitForResponse(
      (candidate) =>
        candidate
          .url()
          .endsWith(`/api/studio-agent/action-requests/${requestId}/confirm`) &&
        candidate.request().method() === 'POST'
    ),
    dialog.getByRole('button', { name: confirmName, exact: true }).click(),
  ])
  expect(response.ok()).toBeTruthy()
  expect(response.request().postDataJSON()).toMatchObject({
    confirmation_key: confirmationKey,
  })
  const body = (await response.json()) as { request: ActionRequest }
  expect(body.request.confirmation_key).toBe(confirmationKey)
  return body.request
}

async function confirmCard(
  page: Page,
  key: string,
  triggerName: string,
  confirmName: string,
  screenshot?: string
) {
  const card = requestCard(page, key)
  await card.scrollIntoViewIfNeeded()
  const trigger = card.getByRole('button', { name: triggerName, exact: true })
  await expect(trigger).toBeEnabled()
  await trigger.click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).toBeVisible()
  await page.keyboard.press('Tab')
  expect(
    await dialog.evaluate((node) => node.contains(document.activeElement))
  ).toBe(true)
  await page.keyboard.press('Shift+Tab')
  expect(
    await dialog.evaluate((node) => node.contains(document.activeElement))
  ).toBe(true)
  if (screenshot) await capture(page, screenshot, '[role="dialog"]')
  const confirmationKey = await dialogConfirmationKey(page)
  await submitConfirmation(
    page,
    (await card.getAttribute('data-request-id'))!,
    confirmName,
    confirmationKey
  )
  await expect(dialog).toBeHidden()
  await expect(card).toHaveAttribute('data-request-status', 'confirmed')
  expect(
    await card.evaluate((node) => node.contains(document.activeElement))
  ).toBe(true)
  return confirmationKey
}

async function repeatConfirmation(
  page: Page,
  key: string,
  acceptedKey: string,
  screenshot?: string
) {
  const card = requestCard(page, key)
  await card
    .getByRole('button', { name: '重复确认（幂等）', exact: true })
    .click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).toBeVisible()
  expect(await dialogConfirmationKey(page)).toBe(acceptedKey)
  if (screenshot) await capture(page, screenshot, '[role="dialog"]')
  await submitConfirmation(
    page,
    (await card.getAttribute('data-request-id'))!,
    '再次确认（幂等）',
    acceptedKey
  )
  await expect(dialog).toBeHidden()
  await expect(card).toHaveAttribute('data-request-status', 'confirmed')
  await expect(card.getByText(/没有创建第二条分享、run 或 items/)).toBeVisible()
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

async function assertLegacySessionGuards(page: Page, adminPage: Page) {
  const token = editorScopedToken()
  const authorization = { Authorization: `Bearer ${token}` }
  await expect
    .poll(
      async () => {
        const own = await page.request.get(
          `/api/studio-agent/tools/chat-sessions/${runtime.studio.session_id}/context`,
          { headers: authorization }
        )
        return own.status()
      },
      { timeout: 30_000 }
    )
    .toBe(200)

  const created = await adminPage.request.post(
    `/api/workspaces/${runtime.studio.home_workspace_id}/studio-chat/sessions`,
    {
      headers: CSRF,
      data: {
        agent_id: runtime.studio.agent_id,
        title: 'admin private session',
      },
    }
  )
  expect(created.ok()).toBeTruthy()
  const victimId = (await created.json()).session.id as string
  const nonOwner = await page.request.get(
    `/api/studio-agent/tools/chat-sessions/${victimId}/context`,
    { headers: authorization }
  )
  const unknown = await page.request.get(
    '/api/studio-agent/tools/chat-sessions/no-such-session/context',
    { headers: authorization }
  )
  expect(nonOwner.status()).toBe(404)
  expect(unknown.status()).toBe(404)
  expect(await nonOwner.json()).toEqual(await unknown.json())

  const jobs = await adminPage.request.get(
    `/api/workspaces/${runtime.studio.home_workspace_id}/jobs?limit=1`
  )
  expect(jobs.ok()).toBeTruthy()
  const jobId = (await jobs.json()).jobs[0].id as string
  const nonOwnerJob = await page.request.get(
    `/api/studio-agent/tools/chat-sessions/${victimId}/job-context?job_id=${encodeURIComponent(jobId)}`,
    { headers: authorization }
  )
  expect(nonOwnerJob.status()).toBe(404)
  expect(await nonOwnerJob.json()).toEqual({ detail: 'Chat session not found' })
  const closed = await adminPage.request.delete(
    `/api/workspaces/${runtime.studio.home_workspace_id}/studio-chat/sessions/${victimId}`,
    { headers: CSRF }
  )
  expect(closed.ok()).toBeTruthy()
}

test('Studio Agent 角色矩阵、Share 与 Run 双门、键盘焦点和移动布局', async ({
  page,
  browser,
}, testInfo) => {
  test.setTimeout(300_000)
  await login(page, runtime.editor)
  await page.goto(
    `/workspaces/${runtime.studio.home_workspace_id}/workflow-studio`
  )
  await expect(
    page.getByRole('heading', { name: 'Studio Agent' })
  ).toBeVisible()
  await expect(page.getByText('member · 无 Home authoring')).toBeVisible()
  const editorDiscovery = await openWorkspacePermissions(page)
  await expect(editorDiscovery.getByText('验收分享目标')).toBeVisible()
  await expect(
    editorDiscovery.getByText('effective_role=editor').first()
  ).toBeVisible()
  await capture(page, '00-editor-discovery-desktop')
  await page.getByRole('tab', { name: '对话', exact: true }).click()

  await page.getByRole('button', { name: '选择会话' }).click()
  await page
    .getByRole('list', { name: '会话列表' })
    .locator('button')
    .filter({ hasText: '跨 Workspace 人工确认' })
    .filter({ hasNotText: '已关闭' })
    .first()
    .click()
  const composer = page.getByRole('textbox', { name: '消息输入' })
  await expect(composer).toBeEnabled()
  await composer.fill('请展示待确认请求')
  await composer.press('Enter')
  await expect(requestCard(page, 'share')).toBeVisible()
  await expect(requestCard(page, 'run_resume')).toBeVisible()

  const shareConfirmationKey = await confirmCard(
    page,
    'share',
    '完整会话确认',
    '完整会话确认',
    '01-share-confirmation-dialog'
  )
  await repeatConfirmation(
    page,
    'share',
    shareConfirmationKey,
    '01b-share-repeat-confirmation-dialog'
  )
  const shareAfterReplay = await page.request.get(
    `/api/workspaces/${runtime.studio.home_workspace_id}/studio-chat/action-requests/${runtime.studio.requests.share}`
  )
  expect(shareAfterReplay.ok()).toBeTruthy()
  const shareRequestAfterReplay = (
    (await shareAfterReplay.json()) as { request: ActionRequest }
  ).request
  expect(shareRequestAfterReplay.confirmation_key).toBe(shareConfirmationKey)
  expect(shareRequestAfterReplay.result?.share_id).toBeTruthy()

  await requestCard(page, 'cancel')
    .getByRole('button', { name: '取消请求' })
    .click()
  await expect(requestCard(page, 'cancel')).toHaveAttribute(
    'data-request-status',
    'cancelled'
  )

  await confirmCard(page, 'run_create', '完整会话确认', '确认并生成计划')
  const resumeCard = requestCard(page, 'run_resume')
  await expect(resumeCard.getByText(/items_total=6/).first()).toBeVisible()
  await expect(resumeCard.getByTestId('preview-content-hash')).toContainText(
    runtime.studio.planning_content_hash
  )
  await expect(
    resumeCard.getByText(runtime.studio.planning_content_hash).first()
  ).toBeVisible()
  await expect(
    resumeCard.getByText(/bundle_id|storage_key|target_spec/)
  ).toHaveCount(0)
  await resumeCard.getByRole('button', { name: '下一页' }).click()
  await expect(resumeCard.getByText('#4', { exact: true })).toBeVisible()
  await expect(resumeCard.getByTestId('preview-content-hash')).toContainText(
    runtime.studio.planning_content_hash
  )
  await expect(
    resumeCard.getByText(runtime.studio.planning_content_hash).first()
  ).toBeVisible()
  await capture(page, '02-run-resume-preview-desktop')
  const resumeConfirmationKey = await confirmCard(
    page,
    'run_resume',
    '确认并继续运行',
    '确认并继续运行'
  )

  const jobsPath = `/api/workspaces/${runtime.studio.home_workspace_id}/jobs?run_id=${encodeURIComponent(runtime.studio.run_id)}&limit=100`
  await expect
    .poll(async () => {
      const response = await page.request.get(jobsPath)
      expect(response.ok()).toBeTruthy()
      return ((await response.json()) as { jobs: unknown[] }).jobs.length
    })
    .toBe(runtime.studio.items_total)
  await repeatConfirmation(page, 'run_resume', resumeConfirmationKey)
  const jobsAfterReplay = await page.request.get(jobsPath)
  expect(
    ((await jobsAfterReplay.json()) as { jobs: unknown[] }).jobs
  ).toHaveLength(runtime.studio.items_total)
  await capture(page, '03-run-confirmed-desktop')

  const visual = await resumeCard.evaluate((card) => {
    const actions = card.querySelector(':scope > div:last-of-type')
    const buttons = [...card.querySelectorAll<HTMLElement>('button')].filter(
      (button) => button.offsetParent !== null && button.querySelector('svg')
    )
    return {
      divider: actions ? getComputedStyle(actions) : null,
      offsets: buttons.map((button) => {
        const icon = button.querySelector('svg')!
        const buttonRect = button.getBoundingClientRect()
        const iconRect = icon.getBoundingClientRect()
        return Math.abs(
          buttonRect.top +
            buttonRect.height / 2 -
            (iconRect.top + iconRect.height / 2)
        )
      }),
    }
  })
  expect(visual.offsets.every((offset) => offset <= 1.1)).toBe(true)
  expect(visual.divider?.marginTop).toBe('12px')
  expect(visual.divider?.paddingTop).toBe('12px')
  expect(visual.divider?.borderTopWidth).toBe('1px')

  const { context: viewerContext, page: viewerPage } =
    await createMemberContext(browser, runtime.viewer, true)
  await viewerPage.goto(
    `/workspaces/${runtime.studio.home_workspace_id}/workflow-studio`
  )
  await expect(
    viewerPage.getByRole('heading', { name: 'Studio Agent' })
  ).toBeVisible()
  const viewerDiscovery = await openWorkspacePermissions(viewerPage)
  await expect(
    viewerDiscovery.getByText('effective_role=viewer').first()
  ).toBeVisible()
  await capture(viewerPage, '04-viewer-mobile')
  await viewerPage.getByRole('tab', { name: '对话', exact: true }).click()
  await expect(
    viewerPage.getByRole('button', { name: '＋ 新对话' })
  ).toBeDisabled()
  await viewerPage.getByRole('button', { name: '选择会话' }).click()
  await expect(viewerPage.getByText('暂无会话')).toBeVisible()
  await viewerPage.keyboard.press('Escape')
  expect(
    await viewerPage.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth
    )
  ).toBe(true)
  await capture(viewerPage, '04b-viewer-chat-mobile')
  const viewerRead = await viewerPage.request.get(
    `/api/workspaces/${runtime.studio.home_workspace_id}/studio-chat/action-requests/${runtime.studio.requests.share}`
  )
  expect(viewerRead.status()).toBe(404)
  await viewerContext.close()

  const { context: adminContext, page: adminPage } = await createMemberContext(
    browser,
    runtime.admin
  )
  await assertLegacySessionGuards(page, adminPage)

  const outsiderSuffix = `${testInfo.project.name}-${testInfo.retry}`
    .toLowerCase()
    .replace(/[^a-z0-9_-]/g, '_')
  const outsiderCredentials = {
    username: `accept-outsider-${outsiderSuffix}`,
    password: 'accept-outsider-password-1',
  }
  const outsider = await adminPage.request.post('/api/users', {
    headers: CSRF,
    data: {
      ...outsiderCredentials,
      display_name: 'Acceptance Outsider',
      role: 'member',
    },
  })
  expect(outsider.ok()).toBeTruthy()
  const { context: outsiderContext, page: outsiderPage } =
    await createMemberContext(browser, outsiderCredentials)
  const outsiderDiscovery = await outsiderPage.request.get(
    `/api/workspaces/${runtime.studio.home_workspace_id}/studio-chat/accessible-workspaces`
  )
  expect(outsiderDiscovery.status()).toBe(404)
  const outsiderConfirm = await outsiderPage.request.post(
    `/api/studio-agent/action-requests/${runtime.studio.requests.share}/confirm`,
    {
      headers: CSRF,
      data: {
        expected_payload_hash:
          runtime.studio.request_payloads.share.payload_hash,
        expected_version: runtime.studio.request_payloads.share.version,
        confirmation_key: 'acceptance-outsider-confirm-v1',
      },
    }
  )
  expect(outsiderConfirm.status()).toBe(404)
  await outsiderPage.goto(
    `/workspaces/${runtime.studio.home_workspace_id}/workflow-studio`
  )
  await expect(outsiderPage.getByText(/Agent 列表加载失败/)).toBeVisible()
  await outsiderContext.close()

  const membership = await adminPage.request.put(
    `/api/workspaces/${runtime.studio.share_target_workspace_id}/members`,
    {
      headers: CSRF,
      data: { user_id: runtime.studio.editor_user_id, role: 'viewer' },
    }
  )
  expect(membership.ok()).toBeTruthy()
  await openWorkspacePermissions(page)
  await page.getByRole('button', { name: '重新加载 workspaces' }).click()
  await page.getByRole('tab', { name: '对话', exact: true }).click()
  const revokedTrigger = requestCard(page, 'revoke').getByRole('button', {
    name: '完整会话确认',
  })
  await expect(revokedTrigger).toBeDisabled()
  const revokedPayload = runtime.studio.request_payloads.revoke
  const revoked = await page.request.post(
    `/api/studio-agent/action-requests/${revokedPayload.id}/confirm`,
    {
      headers: CSRF,
      data: {
        expected_payload_hash: revokedPayload.payload_hash,
        expected_version: revokedPayload.version,
        confirmation_key: 'acceptance-revoked-confirm-v1',
      },
    }
  )
  expect(revoked.status()).toBe(403)
  await capture(page, '05-revoked-editor')

  const discovery = await adminPage.request.get(
    `/api/workspaces/${runtime.studio.home_workspace_id}/studio-chat/accessible-workspaces`
  )
  expect(discovery.ok()).toBeTruthy()
  expect(
    (await discovery.json()).workspaces.every(
      (workspace: { effective_role: string }) =>
        workspace.effective_role === 'admin'
    )
  ).toBe(true)
  await adminPage.goto(
    `/workspaces/${runtime.studio.home_workspace_id}/workflow-studio`
  )
  await verifyAgentPanelAndWorkspaceTabs(
    adminPage,
    capture,
    runtime.studio.agent_id,
    runtime.studio.home_workspace_id
  )
  await adminContext.close()
  writeAcceptanceNotes()
})

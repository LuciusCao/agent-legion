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
      | 'share'
      | 'manifest'
      | 'manifest_cancel'
      | 'run_create'
      | 'run_resume'
      | 'cancel'
      | 'revoke',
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

async function openStudioSession(page: Page) {
  await page.getByRole('tab', { name: '对话', exact: true }).click()
  await page.getByRole('button', { name: '选择会话' }).click()
  await page
    .getByRole('list', { name: '会话列表' })
    .locator('button')
    .filter({ hasText: '跨 Workspace 人工确认' })
    .filter({ hasNotText: '已关闭' })
    .first()
    .click()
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

async function dialogConfirmationKey(
  page: Page,
  requestId: string
): Promise<string> {
  const key = await page.evaluate(
    (id) => window.localStorage.getItem(`studio-agent-confirmation:${id}`),
    requestId
  )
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
  const requestId = (await card.getAttribute('data-request-id'))!
  const confirmationKey = await dialogConfirmationKey(page, requestId)
  await submitConfirmation(page, requestId, confirmName, confirmationKey)
  await expect(dialog).toBeHidden()
  await expect(card).toHaveAttribute('data-request-status', 'confirmed')
  return confirmationKey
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

test('Studio Agent 发布清单、角色矩阵、Share 与 Run 双门、键盘焦点和移动布局', async ({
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
  await expect(page.getByText('成员 · 按 Workspace 权限操作')).toBeVisible()
  const editorDiscovery = await openWorkspacePermissions(page)
  await expect(editorDiscovery.getByText('验收分享目标')).toBeVisible()
  await expect(editorDiscovery.getByText('可编辑').first()).toBeVisible()
  await capture(page, '00-editor-discovery-desktop')
  await openStudioSession(page)

  const composer = page.getByRole('textbox', { name: '消息输入' })
  await expect(composer).toBeEnabled()
  await composer.fill('请展示待确认请求')
  await composer.press('Enter')
  await expect(requestCard(page, 'share')).toBeVisible()
  await expect(requestCard(page, 'run_resume')).toBeVisible()
  const manifestCard = requestCard(page, 'manifest')
  const manifestCancelCard = requestCard(page, 'manifest_cancel')
  expect(runtime.studio.request_payloads.manifest.target_workspace_id).toBe(
    runtime.studio.home_workspace_id
  )
  expect(runtime.studio.request_payloads.share.target_workspace_id).toBe(
    runtime.studio.share_target_workspace_id
  )
  await expect(manifestCard).toHaveAttribute('data-request-status', 'pending')
  await expect(manifestCancelCard).toHaveAttribute(
    'data-request-status',
    'pending'
  )
  const conversationUrl = page.url()
  await manifestCard.scrollIntoViewIfNeeded()
  await capture(page, '01a-home-manifest-pending-desktop')

  const manifestTrigger = manifestCard.getByRole('button', {
    name: '保存清单',
    exact: true,
  })
  await expect(manifestTrigger).toBeEnabled()
  await manifestTrigger.focus()
  await page.keyboard.press('Enter')
  const manifestDialog = page.getByRole('dialog')
  await expect(manifestDialog).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(manifestDialog).toBeHidden()
  await expect(manifestTrigger).toBeFocused()
  await confirmCard(
    page,
    'manifest',
    '保存清单',
    '保存清单',
    '01b-home-manifest-confirmation-dialog'
  )
  await expect(manifestTrigger).toHaveCount(0)
  await expect(manifestCard.getByText('已完成', { exact: true })).toBeVisible()
  expect(page.url()).toBe(conversationUrl)

  await page.reload()
  await openStudioSession(page)
  await expect(manifestCard).toHaveAttribute('data-request-status', 'confirmed')
  await expect(manifestCard.getByText('已完成', { exact: true })).toBeVisible()
  expect(page.url()).toBe(conversationUrl)
  const manifestAfterReload = await page.request.get(
    `/api/workspaces/${runtime.studio.home_workspace_id}/release-manifest`
  )
  expect(manifestAfterReload.ok()).toBeTruthy()
  expect((await manifestAfterReload.json()).artifact_names).toEqual([
    'acceptance_report.md',
    'acceptance_result.json',
  ])
  await manifestCard.scrollIntoViewIfNeeded()
  await capture(page, '01c-home-manifest-confirmed-reload')

  await page.setViewportSize({ width: 390, height: 844 })
  await manifestCancelCard.scrollIntoViewIfNeeded()
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth
    )
  ).toBe(true)
  const manifestCancelTrigger = manifestCancelCard.getByRole('button', {
    name: '保存清单',
    exact: true,
  })
  await manifestCancelTrigger.click()
  await expect(manifestDialog).toBeVisible()
  await capture(page, '01d-home-manifest-dialog-mobile', '[role="dialog"]')
  await page.keyboard.press('Escape')
  await expect(manifestDialog).toBeHidden()
  await expect(manifestCancelTrigger).toBeFocused()
  await manifestCancelCard.getByRole('button', { name: '取消操作' }).click()
  await expect(manifestCancelCard).toHaveAttribute(
    'data-request-status',
    'cancelled'
  )
  expect(page.url()).toBe(conversationUrl)
  await capture(page, '01e-home-manifest-cancelled-mobile')
  await page.setViewportSize({ width: 1440, height: 900 })

  const shareConfirmationKey = await confirmCard(
    page,
    'share',
    '分享发布包',
    '分享发布包',
    '01-share-confirmation-dialog'
  )
  await expect(
    requestCard(page, 'share').getByRole('button', {
      name: '分享发布包',
      exact: true,
    })
  ).toHaveCount(0)
  await expect(
    requestCard(page, 'share').getByText('已完成', { exact: true })
  ).toBeVisible()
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
    .getByRole('button', { name: '取消操作' })
    .click()
  await expect(requestCard(page, 'cancel')).toHaveAttribute(
    'data-request-status',
    'cancelled'
  )

  await confirmCard(page, 'run_create', '确认并生成计划', '确认并生成计划')
  const resumeCard = requestCard(page, 'run_resume')
  await expect(resumeCard.getByText(/共 6 条/).first()).toBeVisible()
  await expect(
    resumeCard.getByText(runtime.studio.planning_content_hash)
  ).toHaveCount(0)
  await expect(
    resumeCard.getByText(/bundle_id|storage_key|target_spec/)
  ).toHaveCount(0)
  await resumeCard.getByRole('button', { name: '下一页' }).click()
  await expect(resumeCard.getByText('#4', { exact: true })).toBeVisible()
  await expect(resumeCard.getByText(/共 6 条/).first()).toBeVisible()
  await expect(
    resumeCard.getByText(runtime.studio.planning_content_hash)
  ).toHaveCount(0)
  await capture(page, '02-run-resume-preview-desktop')
  await confirmCard(page, 'run_resume', '确认并继续运行', '确认并继续运行')

  const jobsPath = `/api/workspaces/${runtime.studio.home_workspace_id}/jobs?run_id=${encodeURIComponent(runtime.studio.run_id)}&limit=100`
  await expect
    .poll(async () => {
      const response = await page.request.get(jobsPath)
      expect(response.ok()).toBeTruthy()
      return ((await response.json()) as { jobs: unknown[] }).jobs.length
    })
    .toBe(runtime.studio.items_total)
  await expect(
    resumeCard.getByRole('button', { name: '确认并继续运行', exact: true })
  ).toHaveCount(0)
  const jobsAfterCompletion = await page.request.get(jobsPath)
  expect(
    ((await jobsAfterCompletion.json()) as { jobs: unknown[] }).jobs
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
  await expect(viewerDiscovery.getByText('仅查看').first()).toBeVisible()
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
    name: '分享发布包',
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

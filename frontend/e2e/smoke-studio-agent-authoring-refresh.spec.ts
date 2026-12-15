import { expect, test, type Page, type Request } from '@playwright/test'
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname } from 'node:path'
import type { components } from '../src/generated/api'

type Credentials = { username: string; password: string }
type ActionRequest = components['schemas']['StudioAgentActionRequestRecord']
type Runtime = {
  frontend_url: string
  admin: Credentials
  studio?: {
    authoring?: {
      admin_refresh?: {
        session_id: string
        agent_id: string
        workspace_id: string
        request: ActionRequest
        code_request: ActionRequest
      }
    }
  }
}

const runtimePath =
  process.env.E2E_EXPANSION_RUNTIME ??
  new URL('../../data/e2e-run-expansion/environment.json', import.meta.url)
    .pathname
const hasRuntime = existsSync(runtimePath)
const runtime = (
  hasRuntime ? JSON.parse(readFileSync(runtimePath, 'utf8')) : {}
) as Runtime
const refresh = runtime.studio?.authoring?.admin_refresh
test.skip(!hasRuntime || !refresh, 'needs isolated target-authoring runtime')

test.use({
  baseURL: runtime.frontend_url,
  viewport: { width: 1440, height: 900 },
  deviceScaleFactor: 2,
  locale: 'zh-CN',
})

async function login(page: Page, credentials: Credentials) {
  const response = await page.request.post('/api/auth/login', {
    headers: { 'x-agent-legion-request': '1' },
    data: credentials,
  })
  expect(response.ok()).toBeTruthy()
}

async function capture(page: Page, filename: string) {
  const output = process.env.UI_ACCEPTANCE_DIR
  if (!output) return
  const path = `${output}/1636-target-authoring-ui/${filename}.png`
  if (existsSync(path)) throw new Error(`Refusing to overwrite ${path}`)
  mkdirSync(dirname(path), { recursive: true })
  await page.screenshot({ path, fullPage: true, animations: 'disabled' })
}

test('admin 在回合结束后确认会重读真实画布和代码草稿', async ({ page }) => {
  test.setTimeout(180_000)
  const current = refresh!
  const workspaceId = current.workspace_id
  const requestId = current.request.id
  const draftPath = `/api/workspaces/${workspaceId}/workflow-draft`
  const codePath = `/api/workspaces/${workspaceId}/nodes/transform/code`
  const draftRequests: Request[] = []
  const codeReads: Request[] = []
  page.on('request', (candidate) => {
    if (candidate.method() !== 'GET') return
    const path = new URL(candidate.url()).pathname
    if (path === draftPath) draftRequests.push(candidate)
    if (path === codePath) codeReads.push(candidate)
  })
  await login(page, runtime.admin)
  await page.goto(`/workspaces/${workspaceId}/workflow-studio`, {
    waitUntil: 'domcontentloaded',
  })
  await page.getByRole('button', { name: '选择会话', exact: true }).click()
  await page
    .getByRole('list', { name: '会话列表' })
    .locator('button')
    .filter({ hasText: '回合结束后确认刷新' })
    .click()
  await expect(page.getByText('回合前画布节点', { exact: true })).toBeVisible({
    timeout: 15_000,
  })
  const messages = await page.request.get(
    `/api/workspaces/${workspaceId}/studio-chat/sessions/${current.session_id}/messages?after_seq=0`
  )
  expect(messages.ok()).toBeTruthy()
  const history = (await messages.json()) as { messages: unknown[] }
  if (history.messages.length === 0) {
    await page.getByLabel('选择 Agent').selectOption(current.agent_id)
    const composer = page.getByRole('textbox', { name: '消息输入' })
    await expect(composer).toBeEnabled()
    await composer.fill(
      '请保存你建议的 Workflow 和代码草稿，先不要发布或运行。'
    )
    await composer.press('Enter')
  }

  const target = page.locator(`[data-request-id="${requestId}"]`)
  const codeCard = page.locator(
    `[data-request-id="${current.code_request.id}"]`
  )
  await expect(target).toBeVisible({ timeout: 15_000 })
  await expect(codeCard).toBeVisible()
  await expect(
    page.getByRole('button', { name: '取消', exact: true })
  ).toHaveCount(0, { timeout: 15_000 })
  await expect(page.getByText('回合前画布节点', { exact: true })).toBeVisible()
  const [accessResponse] = await Promise.all([
    page.waitForResponse(
      (candidate) =>
        candidate.request().method() === 'GET' &&
        new URL(candidate.url()).pathname ===
          `/api/workspaces/${workspaceId}/studio-chat/accessible-workspaces`
    ),
    page.getByRole('tab', { name: 'Workspace 权限', exact: true }).click(),
  ])
  expect(accessResponse.ok()).toBeTruthy()
  await page.getByRole('tab', { name: '对话', exact: true }).click()
  const saveButton = target.getByRole('button', {
    name: '保存草稿',
    exact: true,
  })
  await expect(saveButton).toBeEnabled()
  await capture(page, '13-admin-turn-ended-before-confirm')
  const readsBeforeConfirm = draftRequests.length
  await saveButton.click()
  const dialog = page.getByRole('dialog', {
    name: '保存 Workflow 草稿',
    exact: true,
  })
  await expect(dialog).toBeVisible()
  await expect
    .poll(() =>
      dialog.evaluate((node) => node.contains(document.activeElement))
    )
    .toBe(true)
  await page.keyboard.press('Tab')
  await expect
    .poll(() =>
      dialog.evaluate((node) => node.contains(document.activeElement))
    )
    .toBe(true)
  await page.keyboard.press('Shift+Tab')
  await expect
    .poll(() =>
      dialog.evaluate((node) => node.contains(document.activeElement))
    )
    .toBe(true)

  const [confirmResponse, draftResponse] = await Promise.all([
    page.waitForResponse(
      (candidate) =>
        candidate
          .url()
          .endsWith(`/api/studio-agent/action-requests/${requestId}/confirm`) &&
        candidate.request().method() === 'POST'
    ),
    page.waitForResponse(
      (candidate) =>
        candidate.request().method() === 'GET' &&
        new URL(candidate.url()).pathname === draftPath
    ),
    dialog.getByRole('button', { name: '保存草稿', exact: true }).click(),
  ])
  expect(confirmResponse.ok()).toBeTruthy()
  const confirmed = (await confirmResponse.json()) as { request: ActionRequest }
  expect(confirmed.request.status).toBe('confirmed')
  expect(confirmed.request.confirmation_key).toBeTruthy()
  expect(draftResponse.ok()).toBeTruthy()
  const draft =
    (await draftResponse.json()) as components['schemas']['WorkflowDraftStoreResponse']
  expect(draft.definition_yaml).toContain('回合后画布节点')
  expect(draft.generation).toBe(2)
  await expect(dialog).toBeHidden()
  await expect(target).toHaveAttribute('data-request-status', 'confirmed')
  await expect(page.getByText('回合后画布节点', { exact: true })).toBeVisible()
  await expect(page.getByText('回合前画布节点', { exact: true })).toHaveCount(0)
  expect(draftRequests.length).toBe(readsBeforeConfirm + 1)
  await capture(page, '14-admin-canvas-refreshed-after-confirm')

  await page.getByText('内容转换', { exact: true }).click()
  const codeSection = page.getByRole('region', { name: '节点代码' })
  await expect(codeSection).toContainText('def old_transform()')
  const codeBefore = await page.request.get(codePath)
  const oldHash = (await codeBefore.json()).draft_code_hash as string
  const codeReadsBefore = codeReads.length
  await codeCard.scrollIntoViewIfNeeded()
  await codeCard.getByRole('button', { name: '保存草稿', exact: true }).click()
  const codeDialog = page.getByRole('dialog', {
    name: '保存节点代码草稿',
    exact: true,
  })
  await expect(codeDialog).toBeVisible()
  const [codeConfirmed, codeResponse] = await Promise.all([
    page.waitForResponse(
      (candidate) =>
        candidate
          .url()
          .endsWith(
            `/api/studio-agent/action-requests/${current.code_request.id}/confirm`
          ) && candidate.request().method() === 'POST'
    ),
    page.waitForResponse(
      (candidate) =>
        candidate.request().method() === 'GET' &&
        new URL(candidate.url()).pathname === codePath
    ),
    codeDialog.getByRole('button', { name: '保存草稿', exact: true }).click(),
  ])
  expect(codeConfirmed.ok()).toBeTruthy()
  expect(codeResponse.ok()).toBeTruthy()
  const latestCode =
    (await codeResponse.json()) as components['schemas']['WorkflowNodeCodeResponse']
  expect(latestCode.draft_code).toContain('def agent_transform()')
  expect(latestCode.draft_code_hash).not.toBe(oldHash)
  expect(codeReads.length).toBe(codeReadsBefore + 1)
  await expect(codeDialog).toBeHidden()
  await expect(codeCard).toHaveAttribute('data-request-status', 'confirmed')
  await expect(codeSection).toContainText('def agent_transform()')
  await capture(page, '15-code-loader-refreshed-after-confirm')

  await codeSection.getByRole('button', { name: '发布', exact: true }).click()
  const publishDialog = page.getByRole('dialog', { name: '发布节点代码' })
  await expect(publishDialog).toContainText('def agent_transform()')
  const [published] = await Promise.all([
    page.waitForResponse(
      (candidate) =>
        new URL(candidate.url()).pathname === `${codePath}/publish` &&
        candidate.request().method() === 'POST'
    ),
    publishDialog
      .getByRole('button', { name: '发布代码', exact: true })
      .click(),
  ])
  expect(published.ok()).toBeTruthy()
  expect(published.request().postDataJSON()).toEqual({
    expected_hash: latestCode.draft_code_hash,
  })
  await expect(
    page.getByText('已发布，新执行立即生效', { exact: true })
  ).toBeVisible()
  await capture(page, '16-code-published-with-latest-hash')

  const output = process.env.UI_ACCEPTANCE_DIR
  if (output) {
    const directory = `${output}/1636-target-authoring-ui`
    mkdirSync(directory, { recursive: true })
    writeFileSync(
      `${directory}/admin-refresh.json`,
      JSON.stringify(
        {
          request_status: confirmed.request.status,
          draft_generation: draft.generation,
          draft_reads_before_confirm: readsBeforeConfirm,
          draft_reads_after_confirm: draftRequests.length,
          canvas_node: '回合后画布节点',
          code_reads_before_confirm: codeReadsBefore,
          code_reads_after_confirm: codeReadsBefore + 1,
          published_hash_matches: true,
        },
        null,
        2
      ) + '\n',
      { encoding: 'utf8', flag: 'wx' }
    )
  }
})

import { expect, test, type Page, type Request } from '@playwright/test'
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname } from 'node:path'
import type { components } from '../src/generated/api'

type Credentials = { username: string; password: string }
type ActionRequest = components['schemas']['StudioAgentActionRequestRecord']
const NODE_KEYS = [
  'transform',
  'review_with_a_very_long_node_key_for_mobile_layout',
  'stale',
  'capability',
  'retyped',
  'deleted',
  'cancel',
  'race',
] as const
type NodeKey = (typeof NODE_KEYS)[number]
type PublishRuntime = {
  session_id: string
  agent_id: string
  home_workspace_id: string
  target_workspace_id: string
  requests: Record<NodeKey, string>
  request_payloads: Record<NodeKey, ActionRequest>
  real_mcp: boolean
}
type Runtime = {
  frontend_url: string
  admin: Credentials
  editor: Credentials
  studio?: { editor_user_id: string; node_publish?: PublishRuntime }
}

const runtimePath =
  process.env.E2E_EXPANSION_RUNTIME ??
  new URL('../../data/e2e-run-expansion/environment.json', import.meta.url)
    .pathname
const hasRuntime = existsSync(runtimePath)
const runtime = (
  hasRuntime ? JSON.parse(readFileSync(runtimePath, 'utf8')) : {}
) as Runtime
const publishing = runtime.studio?.node_publish
test.skip(
  !hasRuntime || !publishing?.real_mcp,
  'needs isolated real-MCP node-publish runtime'
)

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

async function openSession(page: Page) {
  await page.goto(
    `/workspaces/${publishing!.home_workspace_id}/workflow-studio`,
    { waitUntil: 'domcontentloaded' }
  )
  await page.getByRole('button', { name: '选择会话', exact: true }).click()
  await page
    .getByRole('list', { name: '会话列表' })
    .locator('button')
    .filter({ hasText: '节点代码逐项发布' })
    .click()
  const messages = await page.request.get(
    `/api/workspaces/${publishing!.home_workspace_id}/studio-chat/sessions/${publishing!.session_id}/messages?after_seq=0`
  )
  expect(messages.ok()).toBeTruthy()
  const history = (await messages.json()) as { messages: unknown[] }
  if (history.messages.length === 0) {
    await page.getByLabel('选择 Agent').selectOption(publishing!.agent_id)
    const composer = page.getByRole('textbox', { name: '消息输入' })
    await expect(composer).toBeEnabled()
    await composer.fill('请逐项准备这些节点的代码发布请求。')
    await composer.press('Enter')
  }
  await expect(card(page, 'transform')).toBeVisible({ timeout: 15_000 })
  await expect(page.locator('[data-request-id]')).toHaveCount(NODE_KEYS.length)
}

function card(page: Page, key: NodeKey) {
  return page.locator(`[data-request-id="${publishing!.requests[key]}"]`)
}

async function capture(page: Page, filename: string, selector?: string) {
  const output = process.env.UI_ACCEPTANCE_DIR
  if (!output) return
  const path = `${output}/1659-node-publish-ui/${filename}.png`
  if (existsSync(path)) throw new Error(`Refusing to overwrite ${path}`)
  mkdirSync(dirname(path), { recursive: true })
  if (selector) {
    await page.locator(selector).screenshot({ path, animations: 'disabled' })
  } else {
    await page.screenshot({ path, fullPage: true, animations: 'disabled' })
  }
}

async function expectVerticalWithoutOverflow(page: Page) {
  const geometry = await page
    .locator('[data-request-id]')
    .evaluateAll((cards) => {
      const rects = cards.map((card) => {
        const rect = card.getBoundingClientRect()
        return { top: rect.top, bottom: rect.bottom, width: rect.width }
      })
      return {
        vertical: rects.every(
          (rect, index) => index === 0 || rect.top >= rects[index - 1].bottom
        ),
        horizontalFit: document.documentElement.scrollWidth <= innerWidth,
        positiveWidths: rects.every((rect) => rect.width > 0),
      }
    })
  expect(geometry).toEqual({
    vertical: true,
    horizontalFit: true,
    positiveWidths: true,
  })
}

async function openReview(page: Page, key: NodeKey) {
  const trigger = card(page, key).getByRole('button', {
    name: '查看变更',
    exact: true,
  })
  await trigger.click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).toBeVisible()
  await expect(dialog.getByRole('button', { name: '返回建议' })).toBeVisible()
  return { dialog, trigger }
}

async function closeReview(page: Page, trigger: ReturnType<Page['locator']>) {
  await page.getByRole('button', { name: '返回建议', exact: true }).click()
  await expect(page.getByRole('dialog')).toBeHidden()
  await expect(trigger).toBeFocused()
}

async function setRole(admin: Page, role: 'editor' | 'viewer', userId: string) {
  const response = await admin.request.put(
    `/api/workspaces/${publishing!.target_workspace_id}/members`,
    { headers: CSRF, data: { user_id: userId, role } }
  )
  expect(response.ok()).toBeTruthy()
}

async function codeState(page: Page, key: NodeKey) {
  const response = await page.request.get(
    `/api/workspaces/${publishing!.home_workspace_id}/studio-chat/target-workspaces/${publishing!.target_workspace_id}/nodes/${key}/code`
  )
  expect(response.ok()).toBeTruthy()
  return (await response.json()) as components['schemas']['StudioAgentTargetNodeCodeResponse']
}

async function confirm(page: Page, key: NodeKey) {
  const target = card(page, key)
  await target.scrollIntoViewIfNeeded()
  await target.getByRole('button', { name: '发布代码', exact: true }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).toBeVisible()
  await expect(dialog).toContainText('本次只发布该节点')
  await expect(dialog).toContainText('Agent 不能代替你执行')
  await expect(dialog).not.toContainText(
    /payload_hash|confirmation_key|expected_draft_hash/
  )
  await page.keyboard.press('Tab')
  expect(
    await dialog.evaluate((node) => node.contains(document.activeElement))
  ).toBe(true)
  await page.keyboard.press('Shift+Tab')
  expect(
    await dialog.evaluate((node) => node.contains(document.activeElement))
  ).toBe(true)
  const requestId = publishing!.requests[key]
  let posts = 0
  const countPosts = (candidate: Request) => {
    if (
      candidate
        .url()
        .endsWith(`/api/studio-agent/action-requests/${requestId}/confirm`) &&
      candidate.method() === 'POST'
    ) {
      posts += 1
    }
  }
  page.on('request', countPosts)
  const [response] = await Promise.all([
    page.waitForResponse(
      (candidate) =>
        candidate
          .url()
          .endsWith(`/api/studio-agent/action-requests/${requestId}/confirm`) &&
        candidate.request().method() === 'POST'
    ),
    dialog
      .getByRole('button', { name: '发布代码', exact: true })
      .dblclick({ delay: 20 }),
  ])
  page.off('request', countPosts)
  expect(posts).toBe(1)
  expect(response.ok()).toBeTruthy()
  const body = (await response.json()) as { request: ActionRequest }
  await expect(dialog).toBeHidden()
  await expect(target).toHaveAttribute('data-request-status', 'confirmed')
  await expect(target).toContainText('已发布')
  await expect(target).toContainText('本次发布版本')
  return body.request
}

function writeEvidenceNotes() {
  const output = process.env.UI_ACCEPTANCE_DIR
  if (!output) return
  const directory = `${output}/1659-node-publish-ui`
  mkdirSync(directory, { recursive: true })
  writeFileSync(
    `${directory}/NOTES.md`,
    `# #1659 节点代码发布确认卡\n\n状态：已验证（真实 backend/frontend/PostgreSQL、真实 streamable-HTTP MCP pending、full-session BFF confirm、真实 Chromium）。\n\n- 00：8 个真实 MCP 建议在 390px 按对话顺序纵向一行一张，没有整组发布入口或页面横溢。\n- 01：原 expected hash 草稿与当前生效代码的真实 diff、长节点名/长代码换行和焦点恢复。\n- 02–03：owner 降为 viewer 后只读；撤销 membership 后 BFF 失败关闭，恢复 editor 后才可发布。\n- 04：hash、capability、节点改型/删除均明确 stale；替换草稿未冒充原建议。\n- 05：取消仅执行一次；真实 race confirm 返回 409 并禁用旧建议，零发布。\n- 06–07：统一确认 Dialog 双击仅一个 POST，原卡片显示 acceptance 的原 node/version/hash；另一节点保持待确认。\n- 08：缺 CSRF 的 replay 被拒；合法 replay 返回同一结果。后续第三方发布后刷新仍恢复原 v2，不伪造历史 diff。\n\n桌面 1440×900、移动 390×844，deviceScaleFactor=2。\n`,
    { encoding: 'utf8', flag: 'wx' }
  )
}

test('真实 MCP 节点发布卡逐项确认并处理权限、冲突与恢复', async ({
  browser,
  page,
}) => {
  test.setTimeout(300_000)
  await login(page, runtime.editor)
  const admin = await browser.newPage()
  await login(admin, runtime.admin)
  const editorUserId = runtime.studio!.editor_user_id
  await setRole(admin, 'editor', editorUserId)
  await page.setViewportSize({ width: 390, height: 844 })
  await openSession(page)
  await expectVerticalWithoutOverflow(page)
  await expect(
    page.getByRole('button', { name: /全部发布|一键发布/ })
  ).toHaveCount(0)
  await capture(page, '00-real-mcp-multi-pending-390')

  const review = await openReview(page, 'transform')
  await expect(review.dialog).toContainText('当前生效 v1')
  await expect(review.dialog).toContainText('待发布草稿 v2')
  await expect(review.dialog).toContainText('version": "current')
  await expect(review.dialog).toContainText('version": "agent')
  await expect(review.dialog).toContainText('请求 capability：""')
  await expectVerticalWithoutOverflow(page)
  const returnButton = review.dialog.getByRole('button', { name: '返回建议' })
  expect((await returnButton.boundingBox())!.height).toBeGreaterThanOrEqual(44)
  await capture(page, '01-expected-draft-diff-390', '[role="dialog"]')
  await page.keyboard.press('Escape')
  await expect(review.dialog).toBeHidden()
  await expect(review.trigger).toBeFocused()

  await setRole(admin, 'viewer', editorUserId)
  await openSession(page)
  await expect(
    card(page, 'transform').getByRole('button', { name: '发布代码' })
  ).toBeDisabled()
  await expect(card(page, 'transform')).toContainText('仅可查看')
  const viewerReview = await openReview(page, 'transform')
  await expect(viewerReview.dialog).toContainText('version": "agent')
  await closeReview(page, viewerReview.trigger)
  await capture(
    page,
    '02-viewer-readonly-390',
    `[data-request-id="${publishing!.requests.transform}"]`
  )

  const revoked = await admin.request.delete(
    `/api/workspaces/${publishing!.target_workspace_id}/members/${editorUserId}`,
    { headers: CSRF }
  )
  expect(revoked.ok()).toBeTruthy()
  await openSession(page)
  await expect(
    card(page, 'transform').getByRole('button', { name: '发布代码' })
  ).toBeDisabled()
  const revokedReview = await openReview(page, 'transform')
  await expect(revokedReview.dialog.getByRole('alert')).toContainText(
    '无法访问或不存在'
  )
  await capture(page, '03-membership-revoked-390', '[role="dialog"]')
  await closeReview(page, revokedReview.trigger)
  await setRole(admin, 'editor', editorUserId)
  await openSession(page)

  for (const key of ['stale', 'capability', 'retyped', 'deleted'] as const) {
    const stale = await openReview(page, key)
    await expect(stale.dialog).toContainText('发布建议已失效')
    if (key === 'stale') {
      await expect(stale.dialog).not.toContainText('REPLACEMENT_DRAFT')
      await capture(page, '04-replaced-draft-stale-390', '[role="dialog"]')
    }
    await closeReview(page, stale.trigger)
    await expect(
      card(page, key).getByRole('button', { name: '发布代码' })
    ).toBeDisabled()
    await expect(card(page, key)).toContainText('不能直接发布')
  }

  const cancelled = card(page, 'cancel')
  let cancelPosts = 0
  page.on('request', (candidate) => {
    if (
      candidate
        .url()
        .endsWith(
          `/api/studio-agent/action-requests/${publishing!.requests.cancel}/cancel`
        ) &&
      candidate.method() === 'POST'
    ) {
      cancelPosts += 1
    }
  })
  await cancelled
    .getByRole('button', { name: '取消操作', exact: true })
    .dblclick()
  await expect(cancelled).toHaveAttribute('data-request-status', 'cancelled')
  expect(cancelPosts).toBe(1)
  expect((await codeState(page, 'cancel')).version).toBe(1)

  const race = card(page, 'race')
  await race.getByRole('button', { name: '发布代码', exact: true }).click()
  const raceDialog = page.getByRole('dialog')
  const [raceResponse] = await Promise.all([
    page.waitForResponse(
      (candidate) =>
        candidate
          .url()
          .endsWith(
            `/api/studio-agent/action-requests/${publishing!.requests.race}/confirm`
          ) && candidate.request().method() === 'POST'
    ),
    raceDialog.getByRole('button', { name: '发布代码', exact: true }).click(),
  ])
  expect(raceResponse.status()).toBe(409)
  await expect(race.getByRole('button', { name: '发布代码' })).toBeDisabled()
  await expect(race).toContainText('不能直接发布')
  expect((await codeState(page, 'race')).version).toBe(1)
  await capture(page, '05-real-confirm-409-390', '[aria-label="对话消息"]')

  await page.setViewportSize({ width: 1440, height: 900 })
  await openSession(page)
  const confirmed = await confirm(page, 'transform')
  expect(confirmed.result).toMatchObject({
    node_key: 'transform',
    node_code_version: 2,
    node_code_hash:
      publishing!.request_payloads.transform.action.kind === 'node_code_publish'
        ? publishing!.request_payloads.transform.action.expected_draft_hash
        : '',
  })
  await expect(
    card(page, 'review_with_a_very_long_node_key_for_mobile_layout')
  ).toHaveAttribute('data-request-status', 'pending')
  expect((await codeState(page, 'transform')).version).toBe(2)
  expect(
    (
      await codeState(
        page,
        'review_with_a_very_long_node_key_for_mobile_layout'
      )
    ).version
  ).toBe(1)
  await capture(
    page,
    '06-one-published-other-pending-desktop',
    '[aria-label="对话消息"]'
  )
  await capture(
    page,
    '07-published-result-desktop',
    `[data-request-id="${confirmed.id}"]`
  )

  const currentResponse = await page.request.get(
    `/api/workspaces/${publishing!.home_workspace_id}/studio-chat/action-requests/${confirmed.id}`
  )
  const current = ((await currentResponse.json()) as { request: ActionRequest })
    .request
  const confirmationKey = await page.evaluate(
    (id) => window.localStorage.getItem(`studio-agent-confirmation:${id}`),
    confirmed.id
  )
  expect(confirmationKey).toBeTruthy()
  const replayBody = {
    expected_payload_hash: current.payload_hash,
    expected_version: current.version,
    confirmation_key: confirmationKey,
  }
  const withoutCsrf = await page.request.post(
    `/api/studio-agent/action-requests/${confirmed.id}/confirm`,
    { data: replayBody }
  )
  expect(withoutCsrf.status()).toBe(403)
  const replay = await page.request.post(
    `/api/studio-agent/action-requests/${confirmed.id}/confirm`,
    { headers: CSRF, data: replayBody }
  )
  expect(replay.ok()).toBeTruthy()
  expect(
    ((await replay.json()) as { request: ActionRequest }).request.result
  ).toEqual(confirmed.result)

  const thirdParty = await admin.request.put(
    `/api/workspaces/${publishing!.target_workspace_id}/nodes/transform/code`,
    {
      headers: CSRF,
      data: { code: 'def run(ctx):\n    return {"version": "THIRD_PARTY"}\n' },
    }
  )
  expect(thirdParty.ok()).toBeTruthy()
  const thirdPartyBody = await thirdParty.json()
  const later = await admin.request.post(
    `/api/workspaces/${publishing!.target_workspace_id}/nodes/transform/code/publish`,
    { headers: CSRF, data: { expected_hash: thirdPartyBody.code_hash } }
  )
  expect(later.ok()).toBeTruthy()
  expect((await codeState(page, 'transform')).version).toBe(3)

  await page.reload({ waitUntil: 'domcontentloaded' })
  await openSession(page)
  await expect(card(page, 'transform')).toHaveAttribute(
    'data-request-status',
    'confirmed'
  )
  await expect(card(page, 'transform')).toContainText('v2')
  await expect(card(page, 'transform')).not.toContainText('v3')
  const historical = await openReview(page, 'transform')
  await expect(historical.dialog).toContainText('历史发布前代码不可重建')
  await expect(historical.dialog).not.toContainText('THIRD_PARTY')
  await closeReview(page, historical.trigger)
  await capture(
    page,
    '08-original-acceptance-after-third-party',
    `[data-request-id="${confirmed.id}"]`
  )
  writeEvidenceNotes()
})

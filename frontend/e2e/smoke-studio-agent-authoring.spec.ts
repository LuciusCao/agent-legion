import {
  expect,
  test,
  type Browser,
  type Page,
  type Request,
} from '@playwright/test'
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname } from 'node:path'
import type { components } from '../src/generated/api'

type Credentials = { username: string; password: string }
type ActionRequest = components['schemas']['StudioAgentActionRequestRecord']
type AuthoringRuntime = {
  session_id: string
  agent_id: string
  home_workspace_id: string
  target_workspace_id: string
  workflow_target_workspace_id: string
  editor_user_id?: string
  requests: Record<
    'workflow' | 'code' | 'prompt' | 'skill' | 'shared' | 'conflict',
    string
  >
  request_payloads: Record<string, ActionRequest>
  admin_refresh: {
    session_id: string
    agent_id: string
    workspace_id: string
    request: ActionRequest
  }
}
type Runtime = {
  frontend_url: string
  admin: Credentials
  editor: Credentials
  studio?: { editor_user_id: string; authoring?: AuthoringRuntime }
}

const runtimePath =
  process.env.E2E_EXPANSION_RUNTIME ??
  new URL('../../data/e2e-run-expansion/environment.json', import.meta.url)
    .pathname
const hasRuntime = existsSync(runtimePath)
const runtime = (
  hasRuntime ? JSON.parse(readFileSync(runtimePath, 'utf8')) : {}
) as Runtime
const authoring = runtime.studio?.authoring
test.skip(!hasRuntime || !authoring, 'needs isolated target-authoring runtime')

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
    `/workspaces/${authoring!.home_workspace_id}/workflow-studio`,
    { waitUntil: 'domcontentloaded' }
  )
  await page.getByRole('button', { name: '选择会话', exact: true }).click()
  await page
    .getByRole('list', { name: '会话列表' })
    .locator('button')
    .filter({ hasText: '五类定向创作' })
    .click()
  const messages = await page.request.get(
    `/api/workspaces/${authoring!.home_workspace_id}/studio-chat/sessions/${authoring!.session_id}/messages?after_seq=0`
  )
  expect(messages.ok()).toBeTruthy()
  const history = (await messages.json()) as { messages: unknown[] }
  if (history.messages.length === 0) {
    await page.getByLabel('选择 Agent').selectOption(authoring!.agent_id)
    const composer = page.getByRole('textbox', { name: '消息输入' })
    await expect(composer).toBeEnabled()
    await composer.fill(
      '请把审核流程、代码、Prompt、Skill 与共享参考文件保存到对应目标，先不要发布或运行。'
    )
    await composer.press('Enter')
  }
  await expect(card(page, 'workflow')).toBeVisible({ timeout: 15_000 })
}

function card(page: Page, key: keyof AuthoringRuntime['requests']) {
  return page.locator(`[data-request-id="${authoring!.requests[key]}"]`)
}

async function capture(page: Page, filename: string, selector?: string) {
  const output = process.env.UI_ACCEPTANCE_DIR
  if (!output) return
  const path = `${output}/1636-target-authoring-ui/${filename}.png`
  if (existsSync(path)) throw new Error(`Refusing to overwrite ${path}`)
  mkdirSync(dirname(path), { recursive: true })
  if (selector) {
    await page.locator(selector).screenshot({ path, animations: 'disabled' })
  } else {
    await page.screenshot({ path, fullPage: true, animations: 'disabled' })
  }
}

async function assertHitTarget(
  page: Page,
  locator: ReturnType<Page['locator']>
) {
  await locator.scrollIntoViewIfNeeded()
  const geometry = await locator.evaluate((element) => {
    const rect = element.getBoundingClientRect()
    const hit = document.elementFromPoint(
      rect.left + rect.width / 2,
      rect.top + rect.height / 2
    )
    return {
      height: rect.height,
      hit: hit === element || (hit !== null && element.contains(hit)),
      horizontalFit: document.documentElement.scrollWidth <= innerWidth,
    }
  })
  expect(geometry).toEqual({
    height: expect.any(Number),
    hit: true,
    horizontalFit: true,
  })
  expect(geometry.height).toBeGreaterThanOrEqual(44)
}

async function openChanges(
  page: Page,
  key: keyof AuthoringRuntime['requests']
) {
  const target = card(page, key)
  const trigger = target.getByRole('button', { name: '查看变更', exact: true })
  await trigger.click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).toBeVisible()
  await expect(dialog.getByRole('button', { name: '返回建议' })).toBeVisible()
  return { dialog, trigger }
}

async function closeChanges(page: Page, trigger: ReturnType<Page['locator']>) {
  await page.getByRole('button', { name: '返回建议', exact: true }).click()
  await expect(page.getByRole('dialog')).toBeHidden()
  await expect(trigger).toBeFocused()
}

async function confirm(
  page: Page,
  key: keyof AuthoringRuntime['requests'],
  label: string
) {
  const target = card(page, key)
  await target.scrollIntoViewIfNeeded()
  await target.getByRole('button', { name: label, exact: true }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).toBeVisible()
  await expect(dialog).toContainText('Agent 不能代替你执行')
  await page.keyboard.press('Tab')
  expect(
    await dialog.evaluate((node) => node.contains(document.activeElement))
  ).toBe(true)
  await page.keyboard.press('Shift+Tab')
  expect(
    await dialog.evaluate((node) => node.contains(document.activeElement))
  ).toBe(true)
  await expect(dialog).not.toContainText(
    /payload_hash|expected_base|confirmation_key|effective_role/
  )
  const requestId = authoring!.requests[key]
  const confirmationKey = await page.evaluate(
    (id) => window.localStorage.getItem(`studio-agent-confirmation:${id}`),
    requestId
  )
  expect(confirmationKey).toBeTruthy()
  let confirmPosts = 0
  const countConfirmPosts = (candidate: Request) => {
    if (
      candidate
        .url()
        .endsWith(`/api/studio-agent/action-requests/${requestId}/confirm`) &&
      candidate.method() === 'POST'
    ) {
      confirmPosts += 1
    }
  }
  page.on('request', countConfirmPosts)
  const confirmButton = dialog.getByRole('button', { name: label, exact: true })
  const [response] = await Promise.all([
    page.waitForResponse(
      (candidate) =>
        candidate
          .url()
          .endsWith(`/api/studio-agent/action-requests/${requestId}/confirm`) &&
        candidate.request().method() === 'POST'
    ),
    key === 'workflow'
      ? confirmButton.dblclick({ delay: 20 })
      : confirmButton.click(),
  ])
  page.off('request', countConfirmPosts)
  expect(confirmPosts).toBe(1)
  if (!response.ok()) {
    throw new Error(
      `${key} confirm failed (${response.status()}): ${await response.text()}`
    )
  }
  const body = (await response.json()) as { request: ActionRequest }
  expect(body.request.confirmation_key).toBe(confirmationKey)
  await expect(dialog).toBeHidden()
  await expect(target).toHaveAttribute('data-request-status', 'confirmed')
  await expect(
    target.getByRole('button', { name: label, exact: true })
  ).toHaveCount(0)
  return body.request
}

async function setRole(
  admin: Page,
  workspaceId: string,
  role: 'editor' | 'viewer'
) {
  const response = await admin.request.put(
    `/api/workspaces/${workspaceId}/members`,
    {
      headers: CSRF,
      data: { user_id: runtime.studio!.editor_user_id, role },
    }
  )
  expect(response.ok()).toBeTruthy()
}

async function verifySavedResources(page: Page) {
  const home = authoring!.home_workspace_id
  const target = authoring!.target_workspace_id
  const workflowTarget = authoring!.workflow_target_workspace_id
  const prefix = (workspaceId: string) =>
    `/api/workspaces/${home}/studio-chat/target-workspaces/${workspaceId}`
  const workflow = await page.request.get(
    `${prefix(workflowTarget)}/workflow/draft`
  )
  expect(workflow.ok()).toBeTruthy()
  expect((await workflow.json()).definition_yaml).toContain(
    'Agent 建议 Workflow'
  )
  const code = await page.request.get(`${prefix(target)}/nodes/transform/code`)
  expect((await code.json()).draft_code).toContain('agent')
  const prompt = await page.request.get(`${prefix(target)}/workflow/draft`)
  const promptYaml = (await prompt.json()).definition_yaml
  expect(promptYaml).toContain('Agent 建议的自定义 Prompt')
  expect(promptYaml).toContain('prompt_mode: overwrite')
  const skill = await page.request.get(
    `${prefix(target)}/skills/${target}/review`
  )
  const skillBody = await skill.json()
  expect(skillBody.commit).not.toBe(
    authoring!.request_payloads.skill.action.expected_head
  )
  expect(skillBody.files).toEqual(
    expect.arrayContaining([
      expect.objectContaining({
        path: 'SKILL.md',
        content: expect.stringContaining('Agent 审核说明'),
      }),
      expect.objectContaining({ path: 'references/keep.md' }),
      expect.objectContaining({
        path: 'README.md',
        content: '# Agent 更新 README\n',
      }),
      expect.objectContaining({
        path: 'assets/notes.txt',
        content: 'Agent 更新 assets 文本\n',
      }),
      expect.objectContaining({
        path: 'assets/new.txt',
        content: 'Agent 新增 assets 文本\n',
      }),
      expect.objectContaining({
        path: 'references/shared-existing.md',
        content: '共享源覆盖内容\n',
      }),
      expect.objectContaining({
        path: 'scripts/shared-new.py',
        content: 'SYNCED = True\n',
      }),
      expect.objectContaining({
        path: 'references/shared-same.md',
        content: '已同步内容\n',
      }),
    ])
  )
  const shared = await page.request.get(`${prefix(target)}/skills-shared`)
  const sharedBody = await shared.json()
  expect(sharedBody.files).toEqual(
    expect.arrayContaining([
      expect.objectContaining({
        path: 'references/new.md',
        content: 'Agent 新增共享参考\n',
      }),
    ])
  )
  expect(sharedBody.files).not.toEqual(
    expect.arrayContaining([
      expect.objectContaining({ path: 'references/old.md' }),
    ])
  )
  for (const workspaceId of [target, workflowTarget]) {
    const active = await page.request.get(
      `${prefix(workspaceId)}/workflow/active`
    )
    expect((await active.json()).state).toBe('empty')
  }
}

function writeEvidenceNotes() {
  const output = process.env.UI_ACCEPTANCE_DIR
  if (!output) return
  const directory = `${output}/1636-target-authoring-ui`
  mkdirSync(directory, { recursive: true })
  writeFileSync(
    `${directory}/NOTES.md`,
    `# #1636 五类定向创作 UI\n\n状态：已验证（真实 backend/frontend/PostgreSQL、真实 scoped token、fake ACP 回执、真实 Git/共享文件写入）。\n\n- 00：五类建议与独立 409 建议在同一真实会话中逐项呈现，没有整组写入入口。\n- 01：390px Workflow 真实 diff、44px 操作区与 elementFromPoint 命中。\n- 02：长代码行在 390px 下换行、无页面横向溢出，查看/返回焦点恢复。\n- 03：editor 降为 viewer 后可查看但不能保存；04：撤权后读取与写入均失败关闭。\n- 05–09：Workflow、代码、Prompt、Skill、共享材料的统一确认；Skill latest、4 个显式文件、3 个自动同步路径与保存时权威源重读提示均可见。\n- 07b：Skill 完整基线中的 root README、既有 assets 与共享映射覆盖显示为修改；自动新增和已同步路径进入同一真实 diff。\n- 08a：预览 GET 注入 422 后保留旧 diff，但确认框移除同步提示；成功重读后提示恢复。\n- 10：409 后旧建议禁用并展示最新权威内容；11：取消后无新增效果。\n- 05b：Workflow 在 Chromium 中真实 dblclick 后完成，confirm POST 恰好一次；所有确认框均执行 Tab/Shift+Tab 圈定。\n- 12：五类真实保存结果，包括 README/assets 与共享自动同步写集；草稿/本地版本与发布保持分离。\n- 13–14：独立 admin 目标在回合结束后确认，真实 workflow-draft 再次返回且画布节点从旧文本更新为新文本。\n\n桌面 1440×900、移动 390×844，deviceScaleFactor=2。本会话另有新对话往返与确认幂等回放检查。\n`,
    { encoding: 'utf8', flag: 'wx' }
  )
  writeFileSync(
    `${output}/README.md`,
    '# UI 发版验收\n\n- `1636-target-authoring-ui/`：五类定向创作消息卡、查看变更与统一确认（已验证）\n',
    { encoding: 'utf8', flag: 'wx' }
  )
}

test('五类定向创作通过真实消息流、查看变更与统一确认', async ({
  browser,
  page,
}) => {
  test.setTimeout(300_000)
  await login(page, runtime.editor)
  const admin = await browser.newPage()
  await login(admin, runtime.admin)
  await setRole(admin, authoring!.target_workspace_id, 'editor')
  await setRole(admin, authoring!.workflow_target_workspace_id, 'editor')
  await page.setViewportSize({ width: 390, height: 844 })
  await openSession(page)
  await expect(page.locator('[data-request-id]')).toHaveCount(6, {
    timeout: 15_000,
  })
  await expect(
    page.getByRole('button', { name: /一键|全组|全部保存/ })
  ).toHaveCount(0)
  await capture(page, '00-five-suggestions-mobile')

  const workflowView = await openChanges(page, 'workflow')
  await expect(workflowView.dialog).toContainText('当前提示词')
  await expect(workflowView.dialog).toContainText('Agent 建议的完整提示词')
  await assertHitTarget(
    page,
    workflowView.dialog.getByRole('button', { name: '返回建议' })
  )
  await capture(page, '01-workflow-diff-mobile', '[role="dialog"]')
  await page.keyboard.press('Escape')
  await expect(workflowView.trigger).toBeFocused()
  await assertHitTarget(
    page,
    card(page, 'workflow').getByRole('button', { name: '保存草稿' })
  )

  const codeView = await openChanges(page, 'code')
  await expect(codeView.dialog).toContainText('version": "current')
  await expect(codeView.dialog).toContainText('version": "agent')
  await assertHitTarget(
    page,
    codeView.dialog.getByRole('button', { name: '重新读取' })
  )
  await capture(page, '02-long-code-mobile', '[role="dialog"]')
  await closeChanges(page, codeView.trigger)

  await setRole(admin, authoring!.target_workspace_id, 'viewer')
  await setRole(admin, authoring!.workflow_target_workspace_id, 'viewer')
  await openSession(page)
  await expect(
    card(page, 'workflow').getByRole('button', { name: '保存草稿' })
  ).toBeDisabled()
  await expect(card(page, 'workflow')).toContainText('仅可查看')
  await capture(
    page,
    '03-viewer-readonly-mobile',
    `[data-request-id="${authoring!.requests.workflow}"]`
  )
  const viewerView = await openChanges(page, 'workflow')
  await expect(
    viewerView.dialog.getByRole('button', { name: '保存草稿' })
  ).toHaveCount(0)
  await closeChanges(page, viewerView.trigger)

  await admin.request.delete(
    `/api/workspaces/${authoring!.target_workspace_id}/members/${runtime.studio!.editor_user_id}`,
    { headers: CSRF }
  )
  await openSession(page)
  const revokedView = await openChanges(page, 'code')
  await expect(revokedView.dialog.getByRole('alert')).toContainText(
    '无法访问或不存在'
  )
  await expect(revokedView.dialog).not.toContainText(
    authoring!.target_workspace_id
  )
  await capture(page, '04-target-revoked-mobile', '[role="dialog"]')
  await closeChanges(page, revokedView.trigger)
  await expect(
    card(page, 'code').getByRole('button', { name: '保存草稿' })
  ).toBeDisabled()
  await setRole(admin, authoring!.target_workspace_id, 'editor')
  await setRole(admin, authoring!.workflow_target_workspace_id, 'editor')
  await page.setViewportSize({ width: 1440, height: 900 })
  await openSession(page)

  await page.getByRole('button', { name: '＋ 新对话', exact: true }).click()
  await expect(page.locator('[data-request-id]')).toHaveCount(0)
  await page.getByRole('button', { name: '选择会话', exact: true }).click()
  await page
    .getByRole('list', { name: '会话列表' })
    .locator('button')
    .filter({ hasText: '五类定向创作' })
    .click()
  await expect(page.locator('[data-request-id]')).toHaveCount(6)

  const skillView = await openChanges(page, 'skill')
  for (const path of ['README.md', 'assets/notes.txt']) {
    const change = skillView.dialog.getByRole('region', {
      name: `${path}变更`,
      exact: true,
    })
    await expect(change).toContainText('修改')
    await expect(change).not.toContainText('当前内容不完整')
  }
  await expect(skillView.dialog).toContainText('# 当前 README')
  await expect(skillView.dialog).toContainText('# Agent 更新 README')
  await expect(skillView.dialog).toContainText('当前 assets 文本')
  await expect(skillView.dialog).toContainText('Agent 更新 assets 文本')
  const sharedOverwrite = skillView.dialog.getByRole('region', {
    name: 'references/shared-existing.md变更',
    exact: true,
  })
  await expect(sharedOverwrite).toContainText('修改')
  await expect(sharedOverwrite).toContainText('Skill 旧共享副本')
  await expect(sharedOverwrite).toContainText('共享源覆盖内容')
  const sharedAdded = skillView.dialog.getByRole('region', {
    name: 'scripts/shared-new.py变更',
    exact: true,
  })
  await expect(sharedAdded).toContainText('新增')
  await expect(sharedAdded).toContainText('SYNCED = True')
  await expect(
    skillView.dialog.getByRole('region', {
      name: 'references/shared-same.md变更',
      exact: true,
    })
  ).toContainText('内容不变')
  await expect(skillView.dialog).toContainText('共享映射自动同步')
  await expect(skillView.dialog).toContainText(
    '保存时会重新读取并校验权威共享源'
  )
  await capture(page, '07b-skill-root-assets-diff', '[role="dialog"]')

  const previewPath = `/api/workspaces/${authoring!.home_workspace_id}/studio-chat/target-workspaces/${authoring!.target_workspace_id}/action-requests/${authoring!.requests.skill}/skill-version-preview`
  await page.route(`**${previewPath}`, (route) =>
    route.fulfill({
      status: 422,
      contentType: 'application/json',
      body: JSON.stringify({ detail: '验收注入：共享源读取失败' }),
    })
  )
  await skillView.dialog
    .getByRole('button', { name: '重新读取', exact: true })
    .click()
  await expect(skillView.dialog.getByRole('alert')).toContainText(
    '验收注入：共享源读取失败'
  )
  await expect(sharedOverwrite).toContainText('Skill 旧共享副本')
  await closeChanges(page, skillView.trigger)
  await card(page, 'skill')
    .getByRole('button', { name: '保存本地版本', exact: true })
    .click()
  const failedConfirmation = page.getByRole('dialog')
  await expect(failedConfirmation).toBeVisible()
  await expect(failedConfirmation).not.toContainText('共享映射自动同步')
  await expect(failedConfirmation).not.toContainText('权威共享源')
  await capture(page, '08a-skill-confirmation-read-error', '[role="dialog"]')
  await page.keyboard.press('Escape')
  await expect(failedConfirmation).toBeHidden()
  await page.unroute(`**${previewPath}`)

  const recoveredView = await openChanges(page, 'skill')
  await recoveredView.dialog
    .getByRole('button', { name: '重新读取', exact: true })
    .click()
  await expect(recoveredView.dialog).toContainText('共享映射自动同步 3 个路径')
  await expect(recoveredView.dialog).toContainText(
    '保存时会重新读取并校验权威共享源'
  )
  await closeChanges(page, recoveredView.trigger)

  for (const [key, label, marker] of [
    ['workflow', '保存草稿', '05-workflow-confirmation'],
    ['code', '保存草稿', '06-code-confirmation'],
    ['prompt', '保存草稿', '07-prompt-confirmation'],
    ['skill', '保存本地版本', '08-skill-confirmation'],
    ['shared', '保存共享文件', '09-shared-confirmation'],
  ] as const) {
    const target = card(page, key)
    await target.scrollIntoViewIfNeeded()
    await target.getByRole('button', { name: label, exact: true }).click()
    const dialog = page.getByRole('dialog')
    await expect(dialog).toBeVisible()
    if (key === 'skill') {
      await expect(dialog).toContainText('跟随最新版本')
      await expect(dialog).toContainText('Agent 显式建议')
      await expect(dialog).toContainText('4 个文件')
      await expect(dialog).toContainText('共享映射自动同步 3 个路径')
      await expect(dialog).toContainText('保存时会重新读取并校验权威共享源')
      await expect(dialog).not.toContainText('其余文件保留')
    }
    if (key === 'shared')
      await expect(dialog).toContainText('未包含的现有文件会删除')
    await capture(page, marker, '[role="dialog"]')
    await page.keyboard.press('Escape')
    await expect(dialog).toBeHidden()
    await confirm(page, key, label)
    if (key === 'workflow') {
      await capture(
        page,
        '05b-workflow-double-click-result',
        `[data-request-id="${authoring!.requests.workflow}"]`
      )
    }
  }
  await verifySavedResources(page)
  await capture(page, '12-five-save-results', '[aria-label="对话消息"]')

  const conflict = card(page, 'conflict')
  await conflict.scrollIntoViewIfNeeded()
  await conflict.getByRole('button', { name: '保存草稿', exact: true }).click()
  const conflictDialog = page.getByRole('dialog')
  const conflictId = authoring!.requests.conflict
  const [conflictResponse] = await Promise.all([
    page.waitForResponse(
      (candidate) =>
        candidate
          .url()
          .endsWith(
            `/api/studio-agent/action-requests/${conflictId}/confirm`
          ) && candidate.request().method() === 'POST'
    ),
    conflictDialog
      .getByRole('button', { name: '保存草稿', exact: true })
      .click(),
  ])
  expect(conflictResponse.status()).toBe(409)
  await expect(
    conflict.getByRole('button', { name: '保存草稿', exact: true })
  ).toBeDisabled()
  const latest = await openChanges(page, 'conflict')
  await expect(latest.dialog).toContainText('Agent 建议 Workflow')
  await expect(latest.dialog).toContainText('冲突前的旧建议')
  await expect(latest.dialog).toContainText('目标内容已更新')
  await capture(page, '10-conflict-latest-content', '[role="dialog"]')
  await closeChanges(page, latest.trigger)
  await conflict.getByRole('button', { name: '取消操作', exact: true }).click()
  await expect(conflict).toHaveAttribute('data-request-status', 'cancelled')
  await capture(
    page,
    '11-conflict-cancelled',
    `[data-request-id="${conflictId}"]`
  )

  const original = authoring!.request_payloads.workflow
  const confirmed = await page.request.get(
    `/api/workspaces/${authoring!.home_workspace_id}/studio-chat/action-requests/${original.id}`
  )
  const current = (await confirmed.json()).request as ActionRequest
  const key = await page.evaluate(
    (id) => window.localStorage.getItem(`studio-agent-confirmation:${id}`),
    original.id
  )
  const replay = await page.request.post(
    `/api/studio-agent/action-requests/${original.id}/confirm`,
    {
      headers: CSRF,
      data: {
        expected_payload_hash: current.payload_hash,
        expected_version: current.version,
        confirmation_key: key,
      },
    }
  )
  expect(replay.ok()).toBeTruthy()
  expect((await replay.json()).request.result).toEqual(current.result)
  await verifySavedResources(page)
  writeEvidenceNotes()
})

test('admin 在回合结束后确认会重读并刷新真实画布', async ({ page }) => {
  test.setTimeout(120_000)
  const refresh = authoring!.admin_refresh
  const workspaceId = refresh.workspace_id
  const requestId = refresh.request.id
  const draftPath = `/api/workspaces/${workspaceId}/workflow-draft`
  const draftRequests: Request[] = []
  page.on('request', (candidate) => {
    if (
      candidate.method() === 'GET' &&
      new URL(candidate.url()).pathname === draftPath
    ) {
      draftRequests.push(candidate)
    }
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
    `/api/workspaces/${workspaceId}/studio-chat/sessions/${refresh.session_id}/messages?after_seq=0`
  )
  expect(messages.ok()).toBeTruthy()
  const history = (await messages.json()) as { messages: unknown[] }
  if (history.messages.length === 0) {
    await page.getByLabel('选择 Agent').selectOption(refresh.agent_id)
    const composer = page.getByRole('textbox', { name: '消息输入' })
    await expect(composer).toBeEnabled()
    await composer.fill('请保存你建议的 Workflow 草稿，先不要发布或运行。')
    await composer.press('Enter')
  }

  const target = page.locator(`[data-request-id="${requestId}"]`)
  await expect(target).toBeVisible({ timeout: 15_000 })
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
        },
        null,
        2
      ) + '\n',
      { encoding: 'utf8', flag: 'wx' }
    )
  }
})

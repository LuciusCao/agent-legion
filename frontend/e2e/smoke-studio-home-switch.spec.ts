import { expect, test, type Page } from '@playwright/test'
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname } from 'node:path'
import type { components } from '../src/generated/api'
import { openWorkspacePermissions } from './studioAgentLayout'

type Credentials = { username: string; password: string }
type ActionRequest = components['schemas']['StudioAgentActionRequestRecord']
type HomeSwitchRuntime = {
  session_id: string
  agent_id: string
  origin_workspace_id: string
  target_workspace_id: string
  viewer_workspace_id: string
  nonmember_workspace_id: string
  request: ActionRequest
  script: string
  editor_user_id: string
}
type Runtime = {
  frontend_url: string
  admin: Credentials
  editor: Credentials
  viewer: Credentials
  studio?: { home_switch?: HomeSwitchRuntime }
}

const runtimePath =
  process.env.E2E_EXPANSION_RUNTIME ??
  new URL('../../data/e2e-run-expansion/environment.json', import.meta.url)
    .pathname
const hasRuntime = existsSync(runtimePath)
const runtime = (
  hasRuntime ? JSON.parse(readFileSync(runtimePath, 'utf8')) : {}
) as Runtime
const home = runtime.studio?.home_switch
test.skip(!hasRuntime || !home, 'needs isolated Home-switch runtime')

const CSRF = { 'x-agent-legion-request': '1' }
const ORIGIN_NAME = '验收目标'
const TARGET_NAME = '验收分享目标'
const VIEWER_NAME = '验收来源'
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

function sessionPath(sessionId = home!.session_id) {
  return `/api/workspaces/${home!.origin_workspace_id}/studio-chat/sessions/${sessionId}`
}

function homeSwitchPath() {
  return `${sessionPath()}/home`
}

function currentHome(page: Page, name: string) {
  return page.getByLabel(`当前创作 Workspace：${name}`, { exact: true })
}

function workspaceCard(page: Page, name: string) {
  return page
    .getByRole('heading', { name, exact: true })
    .locator('..')
    .locator('..')
}

async function selectSession(page: Page) {
  await page.goto(`/workspaces/${home!.origin_workspace_id}/workflow-studio`, {
    waitUntil: 'domcontentloaded',
  })
  await page.getByRole('button', { name: '选择会话', exact: true }).click()
  await page
    .getByRole('list', { name: '会话列表' })
    .locator('button')
    .filter({ hasText: 'Home 切换 · 保留历史' })
    .click()
  await expect(page.getByText(/Home A 的原始历史/)).toBeVisible()
  await expect(
    page.locator(`[data-request-id="${home!.request.id}"]`)
  ).toBeVisible()
}

async function readSession(page: Page) {
  const response = await page.request.get(sessionPath())
  expect(response.ok()).toBeTruthy()
  return (await response.json()).session
}

async function setTargetRole(page: Page, role: 'editor' | 'viewer') {
  const response = await page.request.put(
    `/api/workspaces/${home!.target_workspace_id}/members`,
    {
      headers: CSRF,
      data: { user_id: home!.editor_user_id, role },
    }
  )
  expect(response.ok()).toBeTruthy()
}

function latestToken(): string {
  const sink = `${dirname(runtimePath)}/${home!.script}.sink.jsonl`
  const events = readFileSync(sink, 'utf8')
    .split(/\r?\n/)
    .filter(Boolean)
    .map((line) => JSON.parse(line))
  const openings = events.filter((event) =>
    ['session/new', 'session/load'].includes(event.received?.method)
  )
  const opening = openings.at(-1)
  expect(opening).toBeTruthy()
  const headers = opening.received.params.mcpServers[0].headers as {
    name: string
    value: string
  }[]
  return headers
    .find((header) => header.name === 'Authorization')!
    .value.replace(/^Bearer /, '')
}

async function contextStatus(page: Page, token: string) {
  const response = await page.request.get(
    `/api/studio-agent/tools/chat-sessions/${home!.session_id}/context`,
    { headers: { Authorization: `Bearer ${token}` } }
  )
  return { status: response.status(), body: await response.json() }
}

async function capture(page: Page, filename: string, selector?: string) {
  const output = process.env.UI_ACCEPTANCE_DIR
  if (!output) return
  const path = `${output}/${filename}.png`
  if (existsSync(path)) throw new Error(`Refusing to overwrite ${path}`)
  mkdirSync(dirname(path), { recursive: true })
  if (selector) {
    await page.locator(selector).screenshot({ path, animations: 'disabled' })
  } else {
    await page.screenshot({ path, fullPage: true, animations: 'disabled' })
  }
}

async function send(page: Page, text: string) {
  await page.getByRole('tab', { name: '对话', exact: true }).click()
  const composer = page.getByRole('textbox', { name: '消息输入' })
  await expect(composer).toBeEnabled()
  await composer.fill(text)
  await composer.press('Enter')
  await expect(page.getByText(text, { exact: true })).toBeVisible()
  await expect
    .poll(async () => (await readSession(page)).status, { timeout: 30_000 })
    .toBe('idle')
}

async function refreshPermissions(page: Page) {
  const panel = await openWorkspacePermissions(page)
  await page.getByRole('button', { name: '重新加载 workspaces' }).click()
  await expect(
    page.getByRole('button', { name: '重新加载 workspaces' })
  ).toBeEnabled()
  return panel
}

test('Home A→B→A preserves one session, immutable targets and live permissions', async ({
  page,
  browser,
}, testInfo) => {
  test.setTimeout(300_000)
  await login(page, runtime.editor)
  await selectSession(page)
  const initialToken = latestToken()
  expect((await contextStatus(page, initialToken)).body.workspace_id).toBe(
    home!.origin_workspace_id
  )

  const switchBodies: string[] = []
  page.on('request', (request) => {
    if (request.url().endsWith(homeSwitchPath()) && request.method() === 'POST')
      switchBodies.push(request.postData() ?? '')
  })
  await openWorkspacePermissions(page)
  const targetSwitch = workspaceCard(page, TARGET_NAME).getByRole('button', {
    name: '切到这里创作',
  })
  await expect(targetSwitch).toBeEnabled()
  await page.route(`**${homeSwitchPath()}`, (route) => route.abort('failed'))
  await targetSwitch.click()
  await expect(page.getByRole('alert')).toContainText('Home Workspace 切换失败')
  await capture(page, '00-switch-error-desktop')
  await page.unroute(`**${homeSwitchPath()}`)

  await targetSwitch.dblclick()
  await expect(currentHome(page, TARGET_NAME)).toBeVisible({
    timeout: 90_000,
  })
  await expect(currentHome(page, TARGET_NAME)).toBeFocused()
  expect(switchBodies).toHaveLength(2)
  expect(new Set(switchBodies).size).toBe(1)
  let record = await readSession(page)
  expect(record.workspace_id).toBe(home!.origin_workspace_id)
  expect(record.home_workspace_id).toBe(home!.target_workspace_id)
  expect(record.home_generation).toBe(2)
  expect((await contextStatus(page, initialToken)).status).toBe(401)
  const targetToken = latestToken()
  expect(targetToken).not.toBe(initialToken)
  expect((await contextStatus(page, targetToken)).body.workspace_id).toBe(
    home!.target_workspace_id
  )
  expect(
    (
      await page.request.post(homeSwitchPath(), {
        headers: CSRF,
        data: {
          target_workspace_id: home!.nonmember_workspace_id,
          expected_generation: 2,
          intent_id: 'nonmember-switch',
        },
      })
    ).status()
  ).toBe(404)
  await capture(page, '01-home-b-desktop')

  const fixed = await page.request.get(
    `/api/workspaces/${home!.origin_workspace_id}/studio-chat/action-requests/${home!.request.id}`
  )
  expect(fixed.ok()).toBeTruthy()
  expect((await fixed.json()).request.target_workspace_id).toBe(
    home!.target_workspace_id
  )
  const unrelated = await page.request.get(
    `/api/workspaces/${home!.origin_workspace_id}/studio-chat/target-workspaces/${home!.viewer_workspace_id}/workflow/active`
  )
  expect(unrelated.ok()).toBeTruthy()
  await send(page, '切到 Home B 后的新创作，默认读取当前 Home。')
  await expect(
    page.getByText('Home Workspace 已切换，历史与上下文已保留').first()
  ).toBeVisible()
  await expect(page.getByText(/Home A 的原始历史/)).toBeVisible()

  const admin = await browser.newPage()
  await login(admin, runtime.admin)
  await setTargetRole(admin, 'viewer')
  await refreshPermissions(page)
  await expect(currentHome(page, TARGET_NAME)).toContainText('仅查看')
  await page.getByRole('tab', { name: '对话', exact: true }).click()
  await expect(page.getByRole('textbox', { name: '消息输入' })).toBeDisabled()
  expect(
    (
      await page.request.post(`${sessionPath()}/messages`, {
        headers: CSRF,
        data: { text: 'viewer must not send' },
      })
    ).status()
  ).toBe(403)
  const currentRequest = (
    await (
      await page.request.get(
        `/api/workspaces/${home!.origin_workspace_id}/studio-chat/action-requests/${home!.request.id}`
      )
    ).json()
  ).request as ActionRequest
  expect(
    (
      await page.request.post(
        `/api/studio-agent/action-requests/${home!.request.id}/confirm`,
        {
          headers: CSRF,
          data: {
            expected_payload_hash: currentRequest.payload_hash,
            expected_version: currentRequest.version,
            confirmation_key: 'home-switch-viewer-confirm',
          },
        }
      )
    ).status()
  ).toBe(403)
  await capture(page, '02-viewer-current-home')

  await admin.request.delete(
    `/api/workspaces/${home!.target_workspace_id}/members/${home!.editor_user_id}`,
    { headers: CSRF }
  )
  await refreshPermissions(page)
  expect(
    (
      await page.request.post(`${sessionPath()}/messages`, {
        headers: CSRF,
        data: { text: 'revoked must not send' },
      })
    ).status()
  ).toBe(404)
  expect(
    (
      await page.request.get(
        `/api/workspaces/${home!.origin_workspace_id}/studio-chat/target-workspaces/${home!.viewer_workspace_id}/workflow/active`
      )
    ).status()
  ).toBe(200)
  const backToOrigin = workspaceCard(page, ORIGIN_NAME).getByRole('button', {
    name: '切到这里创作',
  })
  await expect(backToOrigin).toBeEnabled()
  await backToOrigin.click()
  await expect(currentHome(page, ORIGIN_NAME)).toBeVisible({ timeout: 90_000 })
  record = await readSession(page)
  expect(record.home_workspace_id).toBe(home!.origin_workspace_id)
  expect(record.home_generation).toBe(3)
  expect((await contextStatus(page, targetToken)).status).toBe(401)
  expect((await contextStatus(page, latestToken())).body.workspace_id).toBe(
    home!.origin_workspace_id
  )
  await send(page, '切回 Home A 后仍能继续同一段历史。')
  await expect(page.getByText(/切到 Home B 后的新创作/)).toBeVisible()

  const replay = await page.request.post(homeSwitchPath(), {
    headers: CSRF,
    data: JSON.parse(switchBodies[0]),
  })
  expect(replay.ok()).toBeTruthy()
  expect((await replay.json()).session.home_generation).toBe(3)
  expect(
    (
      await page.request.post(homeSwitchPath(), {
        headers: CSRF,
        data: {
          target_workspace_id: home!.origin_workspace_id,
          expected_generation: 1,
          intent_id: 'stale-new-intent',
        },
      })
    ).status()
  ).toBe(409)

  const viewer = await browser.newPage()
  await login(viewer, runtime.viewer)
  expect(
    (
      await viewer.request.post(homeSwitchPath(), {
        headers: CSRF,
        data: {
          target_workspace_id: home!.origin_workspace_id,
          expected_generation: 3,
          intent_id: 'non-owner-switch',
        },
      })
    ).status()
  ).toBe(403)
  await viewer.goto(`/workspaces/${home!.origin_workspace_id}/workflow-studio`)
  const viewerSessions = await viewer.request.get(
    `/api/workspaces/${home!.origin_workspace_id}/studio-chat/sessions`
  )
  expect(viewerSessions.ok()).toBeTruthy()
  expect((await viewerSessions.json()).sessions).toEqual([])
  await viewer.getByRole('button', { name: '选择会话', exact: true }).click()
  await expect(viewer.getByText('Home 切换 · 保留历史')).toHaveCount(0)
  await viewer.close()

  await setTargetRole(admin, 'editor')
  await admin.close()
  await page.setViewportSize({ width: 390, height: 844 })
  await refreshPermissions(page)
  const mobileSwitch = workspaceCard(page, TARGET_NAME).getByRole('button', {
    name: '切到这里创作',
  })
  await expect(mobileSwitch).toBeEnabled()
  const geometry = await mobileSwitch.evaluate((element) => {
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
  expect(geometry.hit).toBe(true)
  expect(geometry.horizontalFit).toBe(true)
  expect(geometry.height).toBeGreaterThanOrEqual(36)
  const tabs = page.getByRole('tablist', { name: 'Agent 助手视图' })
  await page.getByRole('tab', { name: 'Workspace 权限', exact: true }).focus()
  await page.keyboard.press('ArrowLeft')
  await expect(tabs.getByRole('tab', { name: /后台任务/ })).toBeFocused()
  await page.keyboard.press('ArrowRight')
  await expect(
    tabs.getByRole('tab', { name: 'Workspace 权限', exact: true })
  ).toBeFocused()
  await capture(page, '03-home-a-mobile-390')
  await expect(page.getByText('Home Workspace 切换失败')).toHaveCount(0)

  const output = process.env.UI_ACCEPTANCE_DIR
  if (output) {
    mkdirSync(output, { recursive: true })
    const notes = `# #1636 Home Workspace 切换验收\n\n状态：已验证（真实 Chromium、backend/frontend、PostgreSQL、隔离对象存储与真实 ACP 子进程）。\n\n- 00：首次请求在浏览器网络层失败，出现可恢复错误；重试复用同一 intent。\n- 01：真实 dblclick 只产生一次服务端迁移；A→B 后 home_generation=2，历史与固定 pending target 保留，新 prompt 使用 B 绑定 token，旧 token 401。\n- 02：B 降为 viewer 后输入与确认均 403；随后撤权发送/BFF 404，viewer target 的非目标 Workflow 读取仍为 200。\n- 撤权状态下从 B 切回 A 成功，home_generation=3；切回后 prompt、历史和 token 均正确。旧 intent 回放不重迁移，新 intent 的旧代次返回 409。\n- 另一 viewer 账号直接切换返回 403，会话列表不包含该私有会话；编辑器非 owner 的 404 由真实 API 回归覆盖。\n- 03：390×844、deviceScaleFactor=2 下无横向溢出，按钮 elementFromPoint 命中，tab 方向键与 Home 改变后的焦点恢复可用。\n\n自动模式目录假设：使用任务指定的当前 worktree data/artifacts/ui-acceptance/1636-home-switch-<timestamp> 新目录；未覆盖任何既有截图。没有使用原型截图。\n`
    writeFileSync(`${output}/NOTES.md`, notes, { flag: 'wx' })
    writeFileSync(
      `${output}/README.md`,
      '# UI 验收索引\n\n- `1636-home-switch`：当前目录，Home 会话内切换，状态：已验证；详见 `NOTES.md`。\n',
      { flag: 'wx' }
    )
  }
  await testInfo.attach('home-switch-session', {
    body: JSON.stringify({
      session_id: home!.session_id,
      origin: home!.origin_workspace_id,
      final_home: record.home_workspace_id,
      final_generation: record.home_generation,
    }),
    contentType: 'application/json',
  })
})

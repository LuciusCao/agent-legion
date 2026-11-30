import { expect, type Page } from '@playwright/test'
import {
  appendFileSync,
  existsSync,
  mkdirSync,
  readFileSync,
  writeFileSync,
} from 'node:fs'

const CSRF = { 'x-agent-legion-request': '1' }

type Capture = (
  page: Page,
  filename: string,
  selector?: string
) => Promise<void>

export async function assertDrawerLayout(page: Page, requireScroll: boolean) {
  const drawer = page
    .getByRole('complementary', { name: 'Workspace 发现' })
    .last()
  await expect(drawer).toBeVisible()
  const layout = await drawer.evaluate((panel) => {
    const paper = panel.parentElement!
    const scroll = panel.querySelector<HTMLElement>(
      '[data-testid="workspace-discovery-scroll"]'
    )!
    const header = panel.querySelector('h2')!.parentElement!
    const panelRect = panel.getBoundingClientRect()
    const scrollRect = scroll.getBoundingClientRect()
    scroll.scrollTop = 0
    return {
      viewportHeight: innerHeight,
      panelTop: panelRect.top,
      panelBottom: panelRect.bottom,
      panelHeight: panelRect.height,
      paperHeight: paper.getBoundingClientRect().height,
      panelOverflow: getComputedStyle(panel).overflowY,
      scrollOverflow: getComputedStyle(scroll).overflowY,
      headerBottom: header.getBoundingClientRect().bottom,
      scrollTop: scrollRect.top,
      horizontalFit: document.documentElement.scrollWidth <= innerWidth,
    }
  })
  expect(Math.abs(layout.panelHeight - layout.paperHeight)).toBeLessThanOrEqual(
    1
  )
  expect(
    Math.abs(layout.panelHeight - layout.viewportHeight)
  ).toBeLessThanOrEqual(1)
  expect(layout.panelTop).toBeGreaterThanOrEqual(0)
  expect(layout.panelBottom).toBeLessThanOrEqual(layout.viewportHeight + 1)
  expect(layout.panelOverflow).toBe('hidden')
  expect(layout.scrollOverflow).toBe('auto')
  expect(layout.headerBottom).toBeLessThanOrEqual(layout.scrollTop + 1)
  expect(layout.horizontalFit).toBe(true)

  const close = drawer.getByRole('button', { name: '关闭 Workspace 发现' })
  const finalCard = drawer.locator('article').last()
  await finalCard.scrollIntoViewIfNeeded()
  await expect(finalCard).toBeInViewport({ ratio: 0.99 })
  await expect(close).toBeInViewport({ ratio: 1 })
  const scrolled = await drawer
    .getByTestId('workspace-discovery-scroll')
    .evaluate((scroll) => ({
      top: scroll.scrollTop,
      clientHeight: scroll.clientHeight,
      scrollHeight: scroll.scrollHeight,
      scrollBottom: scroll.getBoundingClientRect().bottom,
    }))
  const finalBottom = await finalCard.evaluate(
    (card) => card.getBoundingClientRect().bottom
  )
  expect(finalBottom).toBeLessThanOrEqual(scrolled.scrollBottom + 1)
  if (requireScroll) {
    expect(scrolled.scrollHeight).toBeGreaterThan(scrolled.clientHeight)
    expect(scrolled.top).toBeGreaterThan(0)
  }
}

export async function assertViewControlsLayout(
  page: Page,
  wrapped: boolean,
  docked = true
) {
  const dock = page.getByRole('dialog', { name: 'Agent 助手' })
  if (docked) {
    const title = dock.getByTestId('dock-studio-chat-handle')
    await expect(title.getByRole('button', { name: '关闭' })).toBeVisible()
    await expect(title.getByLabel('选择 Agent')).toHaveCount(0)
    await expect(title.getByLabel('选择会话')).toHaveCount(0)
    await expect(title.getByRole('button', { name: '＋ 新对话' })).toHaveCount(
      0
    )
  }
  const root = docked ? dock : page
  const row = root.getByTestId('studio-chat-view-controls').last()
  const tabs = row.getByRole('tablist', { name: 'Agent 助手视图' })
  const controls = row.getByTestId('studio-chat-session-controls')
  await expect(controls.getByLabel('选择 Agent')).toBeEnabled()
  await expect(controls.getByLabel('选择会话')).toBeEnabled()
  const layout = await row.evaluate((rowElement) => {
    const tabsElement = rowElement.querySelector('[role="tablist"]')!
    const controlsElement = rowElement.querySelector(
      '[data-testid="studio-chat-session-controls"]'
    )!
    const rowRect = rowElement.getBoundingClientRect()
    const tabsRect = tabsElement.getBoundingClientRect()
    const controlsRect = controlsElement.getBoundingClientRect()
    const iconOffsets = [
      ...controlsElement.querySelectorAll<HTMLElement>('button'),
    ].flatMap((button) => {
      const icon = button.querySelector('svg')
      if (!icon) return []
      const buttonRect = button.getBoundingClientRect()
      const iconRect = icon.getBoundingClientRect()
      return [
        Math.abs(
          buttonRect.top +
            buttonRect.height / 2 -
            (iconRect.top + iconRect.height / 2)
        ),
      ]
    })
    return {
      tabsTop: tabsRect.top,
      tabsBottom: tabsRect.bottom,
      tabsRight: tabsRect.right,
      controlsTop: controlsRect.top,
      controlsLeft: controlsRect.left,
      rightGap: rowRect.right - controlsRect.right,
      paddingRight: parseFloat(getComputedStyle(rowElement).paddingRight),
      borderBottom: getComputedStyle(rowElement).borderBottomWidth,
      iconOffsets,
      horizontalFit: document.documentElement.scrollWidth <= innerWidth,
    }
  })
  if (wrapped) {
    expect(layout.controlsTop).toBeGreaterThanOrEqual(layout.tabsBottom - 1)
  } else {
    expect(Math.abs(layout.controlsTop - layout.tabsTop)).toBeLessThanOrEqual(1)
    expect(layout.controlsLeft).toBeGreaterThanOrEqual(layout.tabsRight)
  }
  expect(Math.abs(layout.rightGap - layout.paddingRight)).toBeLessThanOrEqual(1)
  expect(layout.borderBottom).toBe('1px')
  expect(layout.iconOffsets.every((offset) => offset <= 1.1)).toBe(true)
  expect(layout.horizontalFit).toBe(true)
}

export async function verifyAgentPanelAndDrawer(
  page: Page,
  capture: Capture,
  agentId: string,
  workspaceId: string
) {
  const agentToggle = page.getByLabel('toggle agent panel')
  if (await agentToggle.isVisible()) {
    if (
      !(await page
        .getByRole('button', { name: '打开 Workspace 发现' })
        .isVisible())
    ) {
      await agentToggle.click()
    }
  }
  await page.getByRole('button', { name: '打开 Workspace 发现' }).click()
  const drawer = page.getByRole('complementary', { name: 'Workspace 发现' })
  await expect(drawer).toBeVisible()
  await expect(drawer.getByText(/直接 target authoring/).first()).toBeVisible()
  expect(drawer).not.toContainText('直接发布')
  await assertDrawerLayout(page, false)
  await capture(page, '06-admin-target-discovery')
  await capture(
    page,
    '06b-workspace-drawer-desktop-detail',
    'aside[aria-label="Workspace 发现"]'
  )
  await page.setViewportSize({ width: 1100, height: 520 })
  await assertDrawerLayout(page, true)
  await capture(page, '06c-workspace-drawer-short')
  await page.setViewportSize({ width: 390, height: 844 })
  await assertDrawerLayout(page, false)
  await capture(page, '06d-workspace-drawer-mobile')
  await drawer.getByRole('button', { name: '关闭 Workspace 发现' }).click()
  await page.setViewportSize({ width: 1440, height: 900 })

  const dock = page.getByRole('dialog', { name: 'Agent 助手' })
  await expect(dock).toBeVisible()
  await assertViewControlsLayout(page, false)
  await capture(page, '07-agent-controls-desktop')
  await capture(
    page,
    '07b-agent-controls-desktop-detail',
    '[data-testid="studio-chat-view-controls"]'
  )
  const controls = dock.getByTestId('studio-chat-session-controls')
  const tabs = dock.getByRole('tablist', { name: 'Agent 助手视图' })
  const chatTab = tabs.getByRole('tab', { name: '对话', exact: true })
  const tasksTab = tabs.getByRole('tab', { name: /后台任务/ })
  await tasksTab.click()
  await expect(tasksTab).toHaveAttribute('aria-selected', 'true')
  await chatTab.click()
  await expect(chatTab).toHaveAttribute('aria-selected', 'true')
  await chatTab.focus()
  await page.keyboard.press('ArrowRight')
  await expect(tasksTab).toBeFocused()
  await page.keyboard.press('ArrowLeft')
  await expect(chatTab).toBeFocused()
  await expect(chatTab).toHaveAttribute('aria-selected', 'true')

  const sessionButton = controls.getByRole('button', { name: '选择会话' })
  await sessionButton.click()
  await expect(page.getByRole('list', { name: '会话列表' })).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(sessionButton).toBeFocused()
  await controls.getByLabel('选择 Agent').selectOption(agentId)

  const sessionsPath = `/api/workspaces/${workspaceId}/studio-chat/sessions`
  const readSessionIds = async () => {
    const response = await page.request.get(sessionsPath)
    expect(response.ok()).toBeTruthy()
    const payload = (await response.json()) as { sessions: { id: string }[] }
    return payload.sessions.map((session) => session.id)
  }
  const beforeNewChat = await readSessionIds()
  await controls.getByRole('button', { name: '＋ 新对话' }).click()
  await expect.poll(readSessionIds).toHaveLength(beforeNewChat.length + 1)
  const createdSessionId = (await readSessionIds()).find(
    (id) => !beforeNewChat.includes(id)
  )!
  const closedNewChat = await page.request.delete(
    `${sessionsPath}/${createdSessionId}`,
    { headers: CSRF }
  )
  expect(closedNewChat.ok()).toBeTruthy()

  await dock
    .getByTestId('dock-studio-chat-handle')
    .getByRole('button', { name: '关闭' })
    .click()
  await expect(dock).toBeHidden()
  await expect(agentToggle).toBeFocused()
  await agentToggle.press('Enter')
  await expect(dock).toBeVisible()
  await page.setViewportSize({ width: 390, height: 844 })
  const mobileAgentTab = page.getByRole('tab', { name: 'Agent', exact: true })
  await expect(mobileAgentTab).toBeVisible()
  await mobileAgentTab.click()
  await expect(dock).toBeVisible()
  await assertViewControlsLayout(page, true)
  await tasksTab.click()
  await expect(tasksTab).toHaveAttribute('aria-selected', 'true')
  await chatTab.click()
  await expect(chatTab).toHaveAttribute('aria-selected', 'true')
  await expect(
    controls.getByRole('button', { name: '＋ 新对话' })
  ).toBeEnabled()
  await capture(page, '08-agent-controls-mobile')
  await capture(
    page,
    '08b-agent-controls-mobile-detail',
    '[data-testid="studio-chat-view-controls"]'
  )
}

export function writeAcceptanceNotes() {
  const output = process.env.UI_ACCEPTANCE_DIR
  if (!output) return
  const directory = `${output}/1569-studio-agent-workspace`
  mkdirSync(directory, { recursive: true })
  const notesPath = `${directory}/NOTES.md`
  if (!existsSync(notesPath)) {
    writeFileSync(
      notesPath,
      `# #1569 Studio Agent 跨 Workspace 生产 UI\n\n状态：已验证（真实隔离 backend/frontend/S3 与真实 API）。\n\n- 00：editor 的 Home/Target 与 effective_role，member 无 Home authoring。\n- 01：Share full-session modal，展示源/目标角色、hash 与确认幂等键；焦点圈定。\n- 02：run_expansion_resume 第二门的 items 第二页，preview hash 与 items_total 不随翻页改变。\n- 03：第二门完成与重复确认，真实 run items 不重复。\n- 04：390px viewer 移动布局、只读会话与页面无横向溢出。\n- 05：editor 降为 viewer 后确认禁用，直接 API 仍 403。\n- 06：admin target 发现只保留读取与待确认请求，没有新增直接 authoring。\n- 06b：Workspace drawer 填满桌面视口，header 固定、内容独立滚动。\n- 06c：1100×520 矮视口中最后 Target 卡片可完整滚动到，关闭始终可达。\n- 06d：390px Drawer 无遮挡、无横向溢出。\n- 07/07b：Kimi Code、会话选择和新对话位于 tabs 行右侧，标题栏仅 Agent 助手与关闭。\n- 08/08b：390px 控制组整体换行，tabs 不挤压，键盘焦点与后台任务切换正常。\n- 09/09b：保留的 confirmed 双门卡片与实际 preview hash 在新布局下仍可见。\n- 10：390px viewer 控制组换行且新对话保持禁用。\n\n慢确认与 Escape 锁、403 错误、request 查询失败、items_total 不符、hash/version 与重复请求由 Vitest 覆盖。取消与 non-member 也由完整权限 spec 的真实 API 验证。登录身份、实际 environment.json 绝对路径与保留端口以隔离环境同目录的 UI_ACCEPTANCE.md 为准；用户实际验收前不清理环境。\n`,
      'utf8'
    )
  }
  const supplementalNotes: Record<string, string> = {
    '1565-run-expansion': `# #1565 Expanded run 与发布包联合验收\n\n状态：已验证（独立 smoke backend/frontend/S3、真实 API 与新 workspace/run）。\n\n- 00：发布包 Share 到目标 workspace，重复分享返回同一结果。\n- 01：目标展开配置与 member-safe editor 表单。\n- 02：awaiting_confirmation、暂停/恢复与确认控制。\n- 03：目标 Jobs、输入来源、params 与字节 hash；未过滤 Jobs 不含 planning。\n- 04/07：viewer 移动端与只读权限。\n- 08：planning 失败隐藏且 planning-only rerun 零副作用。\n- 09：preview 使用可读 title，重复标题与 Unicode 不混淆。\n- 10：最终 Jobs 与 preview 同名、顺序稳定。\n- 11：Job Detail 与 preview 同名，来源与接收字节一致。\n`,
    '1553-shared-resources': `# #1553 共享资源联合验收\n\n状态：已验证（独立 smoke backend/frontend/S3 与真实 API）。\n\n- 01：从现有材料创建共享资源并进入资源库。\n- 02：共享到目标 workspace 与重复回执。\n- 04：Workflow Studio 资源对话框。\n- 05：run 创建前实时确认 v1/v2，刷新期间禁止提交。\n- 06：目标 Job 使用共享资源版本。\n- 07：版本历史与对比。\n- 08：run 读取与详情。\n- 09/10：viewer 移动资源库与管理只读。\n- 11：无共享资源的 editor 仍可创建运行。\n`,
  }
  for (const [directoryName, notes] of Object.entries(supplementalNotes)) {
    const target = `${output}/${directoryName}`
    mkdirSync(target, { recursive: true })
    const path = `${target}/NOTES.md`
    if (!existsSync(path)) writeFileSync(path, notes, 'utf8')
  }
  const entries = [
    '- `1565-run-expansion/`：发布包、Share、展开可读标题、Jobs/Detail 同名与移动验收（已验证）\n',
    '- `1553-shared-resources/`：共享资源创建、版本、run 读取与移动权限验收（已验证）\n',
    '- `1569-studio-agent-workspace/`：Studio Agent 跨 Workspace 角色、Share/Run 双门、Agent controls 与 Drawer 桌面/移动验收（已验证）\n',
  ]
  const indexPath = `${output}/README.md`
  if (!existsSync(indexPath)) {
    writeFileSync(indexPath, `# UI 发版验收\n\n${entries.join('')}`, 'utf8')
  } else {
    const current = readFileSync(indexPath, 'utf8')
    for (const entry of entries) {
      if (!current.includes(entry)) appendFileSync(indexPath, entry, 'utf8')
    }
  }
}

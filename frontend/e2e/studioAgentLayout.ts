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

export async function assertTitleControlsAndTabs(
  page: Page,
  mobile: boolean,
  docked = true
) {
  const root = docked ? page.getByRole('dialog', { name: 'Agent 助手' }) : page
  const sessionControls = root
    .getByTestId('studio-chat-session-controls')
    .last()
  const tabs = root.getByRole('tablist', { name: 'Agent 助手视图' }).last()
  await expect(sessionControls.getByLabel('选择 Agent')).toBeEnabled()
  await expect(sessionControls.getByLabel('选择会话')).toBeEnabled()
  await expect(
    tabs.getByRole('tab', { name: '对话', exact: true })
  ).toBeVisible()
  await expect(tabs.getByRole('tab', { name: /后台任务/ })).toBeVisible()
  await expect(
    tabs.getByRole('tab', { name: 'Workspace 权限', exact: true })
  ).toBeVisible()
  if (docked) {
    const title = root.getByTestId('dock-studio-chat-handle')
    await expect(title.getByText('Agent 助手', { exact: true })).toBeVisible()
    await expect(title.getByRole('button', { name: '关闭' })).toBeVisible()
    await expect(title.getByTestId('studio-chat-session-controls')).toHaveCount(
      1
    )
    const geometry = await title.evaluate((titleElement) => {
      const titleRect = titleElement.getBoundingClientRect()
      const closeRect = titleElement
        .querySelector('button[aria-label="关闭"]')!
        .getBoundingClientRect()
      const controlsRect = titleElement
        .querySelector('[data-testid="studio-chat-session-controls"]')!
        .getBoundingClientRect()
      return {
        titleLeft: titleRect.left,
        titleRight: titleRect.right,
        closeLeft: closeRect.left,
        closeRight: closeRect.right,
        controlsRight: controlsRect.right,
      }
    })
    expect(geometry.controlsRight).toBeLessThanOrEqual(geometry.closeLeft + 1)
    expect(geometry.closeRight).toBeLessThanOrEqual(geometry.titleRight + 1)
  }
  const geometry = await tabs.evaluate((tablist) => {
    const rect = tablist.getBoundingClientRect()
    const tabs = [...tablist.querySelectorAll('button[role="tab"]')].map(
      (button) => {
        const buttonRect = button.getBoundingClientRect()
        return {
          left: buttonRect.left,
          right: buttonRect.right,
          top: buttonRect.top,
          bottom: buttonRect.bottom,
        }
      }
    )
    return {
      left: rect.left,
      right: rect.right,
      tabs,
      viewportWidth: innerWidth,
      horizontalFit: document.documentElement.scrollWidth <= innerWidth,
    }
  })
  expect(geometry.left).toBeGreaterThanOrEqual(0)
  expect(geometry.right).toBeLessThanOrEqual(geometry.viewportWidth + 1)
  for (const tab of geometry.tabs) {
    expect(tab.left).toBeGreaterThanOrEqual(geometry.left - 1)
    expect(tab.right).toBeLessThanOrEqual(geometry.right + 1)
  }
  if (mobile) {
    expect(geometry.tabs[2].right).toBeLessThanOrEqual(geometry.right + 1)
  }
  expect(geometry.horizontalFit).toBe(true)
}

export async function openWorkspacePermissions(page: Page) {
  const tab = page.getByRole('tab', { name: 'Workspace 权限', exact: true })
  await tab.click()
  await expect(tab).toHaveAttribute('aria-selected', 'true')
  const panel = page.getByRole('complementary', { name: 'Workspace 权限' })
  await expect(panel).toBeVisible()
  return panel
}

async function assertWorkspacePanel(page: Page, requireScroll: boolean) {
  await expect(
    page.locator('.MuiDrawer-anchorLeft, .MuiBackdrop-root')
  ).toHaveCount(0)
  const panel = page.getByRole('complementary', { name: 'Workspace 权限' })
  await expect(panel).toBeVisible()
  await expect
    .poll(() =>
      panel.evaluate((panelElement) => {
        const rect = panelElement.getBoundingClientRect()
        return (
          rect.left >= 0 &&
          rect.right <= innerWidth + 1 &&
          rect.bottom <= innerHeight + 1
        )
      })
    )
    .toBe(true)
  const layout = await panel.evaluate((panelElement) => {
    const scroll = panelElement.querySelector<HTMLElement>(
      '[data-testid="workspace-discovery-scroll"]'
    )!
    const panelRect = panelElement.getBoundingClientRect()
    const scrollRect = scroll.getBoundingClientRect()
    scroll.scrollTop = 0
    return {
      panelLeft: panelRect.left,
      panelRight: panelRect.right,
      panelBottom: panelRect.bottom,
      viewportWidth: innerWidth,
      viewportHeight: innerHeight,
      scrollOverflow: getComputedStyle(scroll).overflowY,
      headerBottom: panelElement
        .querySelector('h2')!
        .parentElement!.getBoundingClientRect().bottom,
      scrollTop: scrollRect.top,
      horizontalFit: document.documentElement.scrollWidth <= innerWidth,
    }
  })
  expect(layout.panelLeft).toBeGreaterThanOrEqual(0)
  expect(layout.panelRight).toBeLessThanOrEqual(layout.viewportWidth + 1)
  expect(layout.panelBottom).toBeLessThanOrEqual(layout.viewportHeight + 1)
  expect(layout.scrollOverflow).toBe('auto')
  expect(layout.headerBottom).toBeLessThanOrEqual(layout.scrollTop + 1)
  expect(layout.horizontalFit).toBe(true)

  const finalCard = panel.locator('article').last()
  await finalCard.scrollIntoViewIfNeeded()
  await expect(finalCard).toBeInViewport({ ratio: 0.99 })
  const scrolled = await panel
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

export async function verifyAgentPanelAndWorkspaceTabs(
  page: Page,
  capture: Capture,
  agentId: string,
  workspaceId: string
) {
  const agentToggle = page.getByLabel('toggle agent panel')
  if (await agentToggle.isVisible()) {
    if (!(await page.getByTestId('studio-chat-session-controls').isVisible())) {
      await agentToggle.click()
    }
  }
  const dock = page.getByRole('dialog', { name: 'Agent 助手' })
  await expect(dock).toBeVisible()
  await assertTitleControlsAndTabs(page, false)
  await capture(page, '06-agent-title-controls-desktop')
  await capture(
    page,
    '06b-agent-title-controls-detail',
    '[data-testid="dock-studio-chat-handle"]'
  )

  await openWorkspacePermissions(page)
  await assertWorkspacePanel(page, false)
  await capture(page, '06c-workspace-permissions-desktop')
  await capture(
    page,
    '06d-workspace-permissions-detail',
    'aside[aria-label="Workspace 权限"]'
  )
  await page.setViewportSize({ width: 1100, height: 520 })
  await assertWorkspacePanel(page, true)
  await capture(page, '06e-workspace-permissions-short')
  await page.setViewportSize({ width: 390, height: 844 })
  const mobileAgentTab = page.getByRole('tab', { name: 'Agent', exact: true })
  await expect(mobileAgentTab).toBeVisible()
  await mobileAgentTab.click()
  await expect(dock).toBeVisible()
  await assertTitleControlsAndTabs(page, true)
  await assertWorkspacePanel(page, true)
  await capture(page, '06f-workspace-permissions-mobile')

  await page.setViewportSize({ width: 1440, height: 900 })
  const tabs = dock.getByRole('tablist', { name: 'Agent 助手视图' })
  const chatTab = tabs.getByRole('tab', { name: '对话', exact: true })
  const tasksTab = tabs.getByRole('tab', { name: /后台任务/ })
  const workspaceTab = tabs.getByRole('tab', { name: 'Workspace 权限' })
  await chatTab.click()
  await chatTab.focus()
  await page.keyboard.press('ArrowRight')
  await expect(tasksTab).toBeFocused()
  await page.keyboard.press('ArrowRight')
  await expect(workspaceTab).toBeFocused()
  await expect(workspaceTab).toHaveAttribute('aria-selected', 'true')
  await page.keyboard.press('ArrowLeft')
  await expect(tasksTab).toBeFocused()
  await page.keyboard.press('Home')
  await expect(chatTab).toBeFocused()
  await page.keyboard.press('End')
  await expect(workspaceTab).toBeFocused()
  await chatTab.click()

  const controls = dock.getByTestId('studio-chat-session-controls')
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
  await expect(mobileAgentTab).toBeVisible()
  await mobileAgentTab.click()
  await expect(dock).toBeVisible()
  await assertTitleControlsAndTabs(page, true)
  await tasksTab.click()
  await expect(tasksTab).toHaveAttribute('aria-selected', 'true')
  await workspaceTab.click()
  await expect(workspaceTab).toHaveAttribute('aria-selected', 'true')
  await chatTab.click()
  await capture(page, '08-agent-three-tabs-mobile')
  await capture(
    page,
    '08b-agent-three-tabs-title-mobile',
    '[data-testid="dock-studio-chat-handle"]'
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
      `# #1569 Studio Agent 跨 Workspace 生产 UI\n\n状态：已验证（真实隔离 backend/frontend/S3 与真实 API）。\n\n- 00：editor 的 Home/Target 与 effective_role，member 无 Home authoring。\n- 01：Share full-session modal，展示源/目标角色、hash 与确认幂等键；焦点圈定。\n- 02：run_expansion_resume 第二门的 items 第二页，preview hash 与 items_total 不随翻页改变。\n- 03：第二门完成与重复确认，真实 run items 不重复。\n- 04：390px viewer 移动布局、只读会话与页面无横向溢出。\n- 05：editor 降为 viewer 后确认禁用，直接 API 仍 403。\n- 06/06b：Kimi Code/runtime、会话选择与新对话位于 Dock 顶部标题区，标题栏仅 Agent 助手、controls 与关闭，无重复控件或截断。\n- 06c/06d：对话、后台任务、Workspace 权限三个同级 tab；Workspace 权限直接在 Dock 内容区展示 Home/Target 与 Share/Run，不使用 Drawer/overlay/scrim。\n- 06e：1100×520 矮视口中 Workspace 权限最后卡片可完整滚动到。\n- 06f：390px Workspace 权限 tab、顶部 controls、长名称与内容滚动，无横向溢出。\n- 08/08b：390px 三 tab、键盘焦点、关闭恢复与顶部 controls 几何。\n- 09/09b：保留的 confirmed 双门卡片与实际 preview hash 在新布局下仍可见。\n- 10：390px viewer 顶部 controls 与只读状态，新对话保持禁用。\n\n桌面截图为 1440×900、deviceScaleFactor=2；移动截图为 390×844、deviceScaleFactor=2。本目录仅包含本轮 M63 证据，不沿用旧 Drawer 包。\n\nM45 串域修复由 \`WorkflowNodeSharedResourceSection.test.tsx\` 两项时序回归覆盖：A→B 后 B 慢加载或失败时不展示/写入 A 资源，B 恢复后只使用 B 资源。\n\n慢确认与 Escape 锁、403 错误、request 查询失败、items_total 不符、hash/version 与重复请求由 Vitest 覆盖。取消与 non-member 也由完整权限 spec 的真实 API 验证。登录身份、实际 environment.json 绝对路径与保留端口以隔离环境同目录的 UI_ACCEPTANCE.md 为准；用户实际验收前不清理环境。\n`,
      'utf8'
    )
  }
  const entries = [
    '- `1569-studio-agent-workspace/`：Studio Agent 跨 Workspace 角色、Share/Run 双门、Agent controls 与 Workspace 权限桌面/移动验收（已验证）\n',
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

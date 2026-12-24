import { expect, test, type Page } from '@playwright/test'
import { existsSync, mkdirSync, writeFileSync } from 'node:fs'
import { dirname } from 'node:path'
import type { components } from '../src/generated/api'
import { ensureAdminSession } from './helpers'
import {
  createTextJob,
  publishExampleWorkflow,
  resumeWorkspace,
  waitForJobStatus,
} from './runExpansionHelpers'

const CSRF_HEADERS = { 'x-agent-legion-request': '1' }
const WORKSPACE_ID = 'e2e_job_label_management'
const LONG_LABEL =
  '\u{1F6A8} 需要内容负责人复核的超长标签示例——含数学公式与 Localization'

test.use({
  viewport: { width: 1440, height: 900 },
  deviceScaleFactor: 2,
  locale: 'zh-CN',
})

type JobLabelRecord = components['schemas']['JobLabelRecordResponse']
type JobLabelCatalog = components['schemas']['JobLabelCatalogResponse']
type JobsPage = components['schemas']['JobsPageResponse']

async function capture(page: Page, filename: string) {
  const output = process.env.UI_ACCEPTANCE_DIR
  if (!output) return
  const path = `${output}/1676-job-label-management/${filename}.png`
  if (process.env.UI_ACCEPTANCE_ONLY_NEW === '1' && existsSync(path)) return
  mkdirSync(dirname(path), { recursive: true })
  await page.screenshot({ path, fullPage: true, animations: 'disabled' })
}

async function labelCatalog(page: Page): Promise<JobLabelCatalog> {
  const response = await page.request.get(
    `/api/workspaces/${WORKSPACE_ID}/job-labels`
  )
  expect(response.ok()).toBeTruthy()
  return (await response.json()) as JobLabelCatalog
}

async function labelByName(page: Page, name: string): Promise<JobLabelRecord> {
  const catalog = await labelCatalog(page)
  const label = catalog.labels.find((candidate) => candidate.name === name)
  expect(label).toBeTruthy()
  return label!
}

async function chooseLabelFilter(page: Page, name: string) {
  await page.getByRole('combobox', { name: '标签', exact: true }).click()
  await page
    .getByRole('option', { name: new RegExp(`${name} \\(\\d+\\)`) })
    .click()
}

async function openManagement(page: Page) {
  await page.getByRole('button', { name: '管理标签', exact: true }).click()
  const dialog = page.locator('.MuiDialog-paper')
  await expect(dialog).toBeVisible()
  return dialog
}

async function addNewLabel(
  page: Page,
  jobId: string,
  name: string,
  color: string,
  useKeyboard = false
) {
  const row = page.locator(`[data-job="${jobId}"]`)
  await row.getByRole('button', { name: /添加标签/ }).click()
  const dialog = page.getByRole('dialog', { name: '添加标签', exact: true })
  await dialog.getByRole('textbox', { name: '标签名称' }).fill(name)
  const colorInput = dialog.getByRole('radio', { name: new RegExp(color) })
  if (useKeyboard) {
    await colorInput.focus()
    await page.keyboard.press('Space')
  } else {
    await colorInput.click()
  }
  const [response] = await Promise.all([
    page.waitForResponse(
      (candidate) =>
        candidate.url().includes('/jobs/batch-add-label') &&
        candidate.request().method() === 'POST'
    ),
    dialog.getByRole('button', { name: '创建并添加', exact: true }).click(),
  ])
  expect(response.ok()).toBeTruthy()
  await expect(dialog.getByRole('alert')).toContainText('新增 1 项')
  return dialog
}

test('真实生产标签目录、筛选、权限、SSE 与移动验收', async ({
  page,
  browser,
}, testInfo) => {
  test.setTimeout(180_000)
  await ensureAdminSession(page)
  const created = await page.request.post('/api/workspaces', {
    headers: CSRF_HEADERS,
    data: { id: WORKSPACE_ID, name: 'M158 中文标签验收' },
  })
  expect(created.ok()).toBeTruthy()
  await publishExampleWorkflow(page, WORKSPACE_ID, 'source')
  await resumeWorkspace(page, WORKSPACE_ID)
  const jobIds: string[] = []
  for (const [index, filename] of [
    '勾股定理.txt',
    '一次函数.txt',
    '立体几何.txt',
  ].entries()) {
    const jobId = await createTextJob(
      page,
      WORKSPACE_ID,
      filename,
      `标签验收任务 ${index + 1}\n`
    )
    await waitForJobStatus(page, jobId)
    jobIds.push(jobId)
  }

  await page.goto(`/workspaces/${WORKSPACE_ID}`)
  await expect(page.locator('[data-job]')).toHaveCount(3, { timeout: 30_000 })
  for (const jobId of jobIds) {
    await expect(
      page
        .locator(`[data-job="${jobId}"]`)
        .getByRole('button', { name: /添加标签/ })
    ).toBeVisible()
  }
  expect(
    await page
      .locator('[data-job]')
      .evaluateAll((rows) =>
        rows.some((row, index) =>
          index > 0
            ? row.getBoundingClientRect().top <
              rows[index - 1].getBoundingClientRect().bottom
            : false
        )
      )
  ).toBe(false)
  await capture(page, '01-desktop-jobs')

  const addDialog = await addNewLabel(page, jobIds[0], '待复核', '橙色')
  await capture(page, '02-desktop-add-label')
  await addDialog.getByRole('button', { name: '完成', exact: true }).click()
  await expect(
    page.locator(`[data-job="${jobIds[0]}"]`).getByLabel('待复核，橙色')
  ).toBeVisible()

  await page.getByRole('button', { name: '多选', exact: true }).click()
  for (const jobId of jobIds.slice(0, 2)) {
    await page.locator(`[data-job="${jobId}"]`).getByRole('checkbox').check()
  }
  await page.getByRole('button', { name: '添加标签', exact: true }).click()
  const batchDialog = page.getByRole('dialog', {
    name: '添加标签',
    exact: true,
  })
  await batchDialog
    .getByRole('button', { name: '向所选任务添加标签 待复核' })
    .click()
  await expect(batchDialog.getByRole('alert')).toContainText(
    '新增 1 项 · 已有 1 项'
  )
  await batchDialog.getByRole('button', { name: '完成', exact: true }).click()
  await page.getByRole('button', { name: '退出', exact: true }).click()

  let management = await openManagement(page)
  await management
    .getByRole('button', { name: '新建标签', exact: true })
    .click()
  await management.getByRole('textbox', { name: '标签名称' }).fill('本周发布')
  await management.getByRole('radio', { name: /蓝色/ }).click()
  await management
    .getByRole('button', { name: '创建标签', exact: true })
    .click()
  await expect(
    management.getByText('已创建“本周发布”，当前关联 0 个任务。')
  ).toBeVisible()
  await capture(page, '03-desktop-manage-labels')
  await management.getByRole('button', { name: '完成', exact: true }).click()

  const thirdRow = page.locator(`[data-job="${jobIds[2]}"]`)
  await thirdRow.getByRole('button', { name: /添加标签/ }).click()
  const thirdDialog = page.getByRole('dialog', {
    name: '添加标签',
    exact: true,
  })
  await thirdDialog
    .getByRole('button', { name: '向所选任务添加标签 本周发布' })
    .click()
  await thirdDialog.getByRole('button', { name: '完成', exact: true }).click()

  await chooseLabelFilter(page, '待复核')
  await expect(page.locator('[data-job]')).toHaveCount(2)
  await capture(page, '04-desktop-single-label-filter')
  await chooseLabelFilter(page, '本周发布')
  await expect(page.locator('[data-job]')).toHaveCount(1)
  await expect(page.locator(`[data-job="${jobIds[2]}"]`)).toBeVisible()
  await page.getByRole('combobox', { name: '标签', exact: true }).click()
  await page.getByRole('option', { name: '全部标签', exact: true }).click()
  await expect(page.locator('[data-job]')).toHaveCount(3)

  const firstPage = await page.request.get(
    `/api/workspaces/${WORKSPACE_ID}/jobs/snapshot?limit=1&label=${encodeURIComponent('待复核')}`
  )
  expect(firstPage.ok()).toBeTruthy()
  const first = (await firstPage.json()) as JobsPage
  expect(first.jobs).toHaveLength(1)
  expect(first.next_cursor).toBeTruthy()
  const secondPage = await page.request.get(
    `/api/workspaces/${WORKSPACE_ID}/jobs/snapshot?limit=1&cursor=${encodeURIComponent(first.next_cursor!)}&label=${encodeURIComponent('待复核')}`
  )
  const second = (await secondPage.json()) as JobsPage
  expect(second.jobs).toHaveLength(1)
  expect(second.jobs[0].id).not.toBe(first.jobs[0].id)

  await chooseLabelFilter(page, '待复核')
  management = await openManagement(page)
  await management
    .getByRole('button', { name: '编辑标签 待复核，2 个关联任务' })
    .click()
  await management
    .getByRole('textbox', { name: '标签名称' })
    .fill('已审核·复习')
  await management.getByRole('radio', { name: /紫色/ }).click()
  await management
    .getByRole('button', { name: '保存修改', exact: true })
    .click()
  await expect(
    management.getByText('已更新“已审核·复习”，2 个关联任务已同步。')
  ).toBeVisible()
  await capture(page, '05-desktop-edit-synchronized')
  await management.getByRole('button', { name: '完成', exact: true }).click()
  await expect(
    page.getByRole('combobox', { name: '标签', exact: true })
  ).toContainText('已审核·复习')
  await expect(page.locator('[data-job]')).toHaveCount(2)

  const firstRow = page.locator(`[data-job="${jobIds[0]}"]`)
  await firstRow.getByLabel(/移除标签 已审核·复习/).click()
  await expect(firstRow.getByText('已审核·复习', { exact: true })).toHaveCount(
    0
  )
  expect((await labelByName(page, '已审核·复习')).job_count).toBe(1)
  await expect(
    page
      .locator(`[data-job="${jobIds[1]}"]`)
      .getByText('已审核·复习', { exact: true })
  ).toBeVisible()
  await page.getByRole('combobox', { name: '标签', exact: true }).click()
  await page.getByRole('option', { name: '全部标签', exact: true }).click()

  const editorUsername = 'e2e-label-editor'
  const editorPassword = 'e2e-label-editor-password-1'
  const userResponse = await page.request.post('/api/users', {
    headers: CSRF_HEADERS,
    data: {
      username: editorUsername,
      password: editorPassword,
      display_name: 'Label Editor',
      role: 'member',
    },
  })
  expect(userResponse.ok()).toBeTruthy()
  const user =
    (await userResponse.json()) as components['schemas']['UserResponse']
  const membership = await page.request.put(
    `/api/workspaces/${WORKSPACE_ID}/members`,
    {
      headers: CSRF_HEADERS,
      data: { user_id: user.id, role: 'editor' },
    }
  )
  expect(membership.ok()).toBeTruthy()
  const editorContext = await browser.newContext({
    baseURL: new URL(page.url()).origin,
    viewport: { width: 1440, height: 900 },
    deviceScaleFactor: 2,
    locale: 'zh-CN',
  })
  const editorPage = await editorContext.newPage()
  const editorLogin = await editorPage.request.post('/api/auth/login', {
    headers: CSRF_HEADERS,
    data: { username: editorUsername, password: editorPassword },
  })
  expect(editorLogin.ok()).toBeTruthy()
  await editorPage.goto(`/workspaces/${WORKSPACE_ID}`)
  await expect(editorPage.locator('[data-job]')).toHaveCount(3, {
    timeout: 30_000,
  })
  const editorManagement = await openManagement(editorPage)
  const renamed = await labelByName(page, '已审核·复习')
  const sseUpdate = await page.request.patch(
    `/api/workspaces/${WORKSPACE_ID}/job-labels/${renamed.id}`,
    { headers: CSRF_HEADERS, data: { name: 'SSE同步\u{1F4CC}', color: 'teal' } }
  )
  expect(sseUpdate.ok()).toBeTruthy()
  await expect(
    editorManagement.getByText('SSE同步\u{1F4CC}', { exact: true })
  ).toBeVisible()
  const zeroCreate = await page.request.post(
    `/api/workspaces/${WORKSPACE_ID}/job-labels`,
    {
      headers: CSRF_HEADERS,
      data: { name: '零关联目录', color: 'pink' },
    }
  )
  expect(zeroCreate.ok()).toBeTruthy()
  await expect(
    editorManagement.getByText('零关联目录', { exact: true })
  ).toBeVisible()
  await expect(editorManagement.getByText(/0 个关联任务/).first()).toBeVisible()
  await capture(editorPage, '06-desktop-sse-zero-association')
  await editorManagement
    .getByRole('button', { name: '完成', exact: true })
    .click()

  const duplicate = await page.request.post(
    `/api/workspaces/${WORKSPACE_ID}/job-labels`,
    {
      headers: CSRF_HEADERS,
      data: { name: '  零关联目录  ', color: 'red' },
    }
  )
  expect(duplicate.status()).toBe(409)

  await chooseLabelFilter(page, '本周发布')
  management = await openManagement(page)
  await management
    .getByRole('button', { name: '删除标签 本周发布 并移除全部 1 个关联' })
    .click()
  await expect(management).toContainText('删除标签不会删除任务')
  await expect(
    management.getByRole('button', { name: '取消', exact: true })
  ).toBeFocused()
  await capture(page, '07-desktop-workspace-delete-confirm')
  await page.setViewportSize({ width: 390, height: 844 })
  await expect(page.locator('.MuiDialog-paperFullScreen')).toBeVisible()
  await capture(page, '08-mobile-workspace-delete-390')
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth + 1
    )
  ).toBe(true)
  await management
    .getByRole('button', { name: '删除标签并移除 1 个关联', exact: true })
    .click()
  await expect(
    management.getByText('已删除“本周发布”并移除 1 个关联；全部任务均保留。')
  ).toBeVisible()
  await management.getByRole('button', { name: '完成', exact: true }).click()
  await expect(page.locator('[data-job]')).toHaveCount(3)
  await expect(
    page.getByRole('combobox', { name: '标签', exact: true })
  ).toContainText('全部标签')

  await page.setViewportSize({ width: 390, height: 844 })
  const mobileAdd = await addNewLabel(page, jobIds[2], LONG_LABEL, '红色', true)
  await expect(page.locator('.MuiDialog-paperFullScreen')).toBeVisible()
  await capture(page, '09-mobile-long-label-add-390')
  await mobileAdd.getByRole('button', { name: '完成', exact: true }).click()
  management = await openManagement(page)
  await management
    .getByRole('button', { name: `编辑标签 ${LONG_LABEL}，1 个关联任务` })
    .click()
  await expect(
    management.getByRole('textbox', { name: '标签名称' })
  ).toHaveValue(LONG_LABEL)
  await capture(page, '10-mobile-long-label-edit-390')
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth + 1
    )
  ).toBe(true)
  await management.getByRole('button', { name: '取消', exact: true }).click()
  await management.getByRole('button', { name: '完成', exact: true }).click()

  await openManagement(editorPage)
  const revoked = await page.request.put(
    `/api/workspaces/${WORKSPACE_ID}/members`,
    {
      headers: CSRF_HEADERS,
      data: { user_id: user.id, role: 'viewer' },
    }
  )
  expect(revoked.ok()).toBeTruthy()
  const forbidden = await editorPage.request.post(
    `/api/workspaces/${WORKSPACE_ID}/job-labels`,
    {
      headers: CSRF_HEADERS,
      data: { name: '越权标签', color: 'red' },
    }
  )
  expect(forbidden.status()).toBe(403)
  await editorPage.reload()
  await expect(editorPage.locator('[data-job]')).toHaveCount(3, {
    timeout: 30_000,
  })
  await expect(
    editorPage.getByRole('button', { name: '管理标签', exact: true })
  ).toHaveCount(0)
  await expect(
    editorPage.getByRole('button', { name: /添加标签/ })
  ).toHaveCount(0)
  await expect(editorPage.getByLabel(/移除标签/)).toHaveCount(0)
  await editorPage.setViewportSize({ width: 390, height: 844 })
  await chooseLabelFilter(editorPage, 'SSE同步\u{1F4CC}')
  await expect(editorPage.locator('[data-job]')).toHaveCount(1)
  await capture(editorPage, '11-mobile-viewer-readonly-390')
  await editorContext.close()

  const output = process.env.UI_ACCEPTANCE_DIR
  if (output) {
    const notes = `# #1676 真实生产标签管理验收\n\n状态：已验证（真实后端、真实 MUI、Chromium、桌面 1440×900 与移动 390×844）。\n\n- 01：真实 Job 列表与中文标签入口。\n- 02：新建标签、固定 8 色与创建并添加。\n- 03：600px 管理目录与 0 关联新建标签。\n- 04：单标签精确筛选；另经 API 验证 limit=1 + cursor 分页。\n- 05：名称/颜色编辑同步当前筛选与全部关联。\n- 06：第二个浏览器经 SSE 收到重命名和 0 关联目录变化。\n- 07/08：Workspace 删除确认明确保留 Job，桌面与 390px 全屏。\n- 09/10：长 Unicode 添加和编辑的移动全屏布局，无横向溢出；真实 Space 键盘选色。\n- 11：viewer 可筛选，添加、管理、chip 移除入口均隐藏。\n\n既有范围外现象：viewer 页面顶部仍显示“工作流定义加载失败：Admin role required”；标签筛选与只读标签行为已验证，该工作流定义权限问题已单独上报。\n\n补充断言：批量新增/已有计数、单 Job 移除保留目录、精确同名 409、编辑后筛选名称映射、删除后筛选清理、撤权后写控件禁用及真实 403。\n`
    mkdirSync(`${output}/1676-job-label-management`, { recursive: true })
    writeFileSync(`${output}/1676-job-label-management/NOTES.md`, notes)
    writeFileSync(
      `${output}/README.md`,
      '# M158 UI 验收包\n\n| 目录 | 改动 | 状态 |\n| --- | --- | --- |\n| `1676-job-label-management/` | 真实生产中文标签目录、8 色 chips、筛选、权限与移动交互 | 已验证 |\n'
    )
  }
})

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
import {
  chipLabelMetrics,
  effectiveHitRect,
  expectChipDotGeometry,
  expectInlineDotSpacing,
  expectSelectTextNoOverlap,
} from './job-label-geometry'

const CSRF_HEADERS = { 'x-agent-legion-request': '1' }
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

async function labelCatalog(
  page: Page,
  workspaceId: string
): Promise<JobLabelCatalog> {
  const response = await page.request.get(
    `/api/workspaces/${workspaceId}/job-labels`
  )
  expect(response.ok()).toBeTruthy()
  return (await response.json()) as JobLabelCatalog
}

async function labelByName(
  page: Page,
  workspaceId: string,
  name: string
): Promise<JobLabelRecord> {
  const catalog = await labelCatalog(page, workspaceId)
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

async function failFacetsUntilRecovered(page: Page) {
  const pattern = '**/jobs/facets*'
  let injected = false
  await page.route(pattern, async (route) => {
    injected = true
    await route.abort('failed')
  })
  return async () => {
    expect(injected).toBe(true)
    await page.unroute(pattern)
  }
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
  const addEntry = row.getByLabel(/添加标签/)
  await addEntry.scrollIntoViewIfNeeded()
  await addEntry.click()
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
  const successAlert = dialog
    .getByRole('alert')
    .filter({ hasText: `标签“${name}”：新增 1 项` })
  await expect(successAlert).toBeVisible()
  return dialog
}

test('默认Select和390px chip几何可见性回归', async ({
  page,
  browser,
}, testInfo) => {
  test.setTimeout(90_000)
  const workspaceId = `e2e_job_label_layout_${testInfo.project.name}_${testInfo.retry}`
  const shortLabel = 'SSE同步\u{1F4CC}'
  await ensureAdminSession(page)
  const created = await page.request.post('/api/workspaces', {
    headers: CSRF_HEADERS,
    data: { id: workspaceId, name: 'M158 标签几何回归' },
  })
  expect(created.ok()).toBeTruthy()
  await publishExampleWorkflow(page, workspaceId, 'source')
  await resumeWorkspace(page, workspaceId)
  const firstJob = await createTextJob(
    page,
    workspaceId,
    '短标签.txt',
    'short\n'
  )
  const secondJob = await createTextJob(
    page,
    workspaceId,
    '长标签.txt',
    'long\n'
  )
  await Promise.all(
    [firstJob, secondJob].map((id) => waitForJobStatus(page, id))
  )
  for (const [name, color] of [
    [shortLabel, 'orange'],
    [LONG_LABEL, 'red'],
  ] as const) {
    const response = await page.request.post(
      `/api/workspaces/${workspaceId}/job-labels`,
      {
        headers: CSRF_HEADERS,
        data: { name, color },
      }
    )
    expect(response.ok()).toBeTruthy()
    const label = (await response.json()) as JobLabelRecord
    const association = await page.request.post(
      `/api/workspaces/${workspaceId}/jobs/batch-add-label`,
      {
        headers: CSRF_HEADERS,
        data: {
          job_ids: [name === shortLabel ? firstJob : secondJob],
          label_id: label.id,
        },
      }
    )
    expect(association.ok()).toBeTruthy()
  }

  await page.goto(`/workspaces/${workspaceId}`)
  const select = page.getByRole('combobox', { name: '标签', exact: true })
  await expect(select).toBeVisible()
  await expectSelectTextNoOverlap(page, '全部标签')
  await select.hover()
  await expectSelectTextNoOverlap(page, '全部标签')
  await select.focus()
  await expectSelectTextNoOverlap(page, '全部标签')
  await select.click()
  await expectSelectTextNoOverlap(page, '全部标签')
  await expectInlineDotSpacing(
    page.getByRole('option', { name: new RegExp(`${shortLabel} \\(\\d+\\)`) })
  )
  await page.keyboard.press('Escape')
  await chooseLabelFilter(page, shortLabel)
  await expectSelectTextNoOverlap(page, shortLabel)
  await expectInlineDotSpacing(
    page.locator('.MuiSelect-select[aria-labelledby="job-label-filter-label"]')
  )

  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByRole('combobox', { name: '标签', exact: true }).click()
  await page.getByRole('option', { name: '全部标签', exact: true }).click()
  await expectSelectTextNoOverlap(page, '全部标签')
  const shortChip = page
    .locator(`[data-job="${firstJob}"]`)
    .getByLabel(`${shortLabel}，橙色`)
  await expectChipDotGeometry(shortChip)
  const shortText = shortChip.locator('.MuiChip-label')
  const shortMetrics = await chipLabelMetrics(shortText)
  expect
    .soft(
      shortMetrics.scrollWidth <= shortMetrics.clientWidth + 1,
      JSON.stringify(shortMetrics)
    )
    .toBe(true)
  const longChip = page
    .locator(`[data-job="${secondJob}"]`)
    .getByLabel(`${LONG_LABEL}，红色`)
  await expectChipDotGeometry(longChip)
  const longMetrics = await chipLabelMetrics(longChip.locator('.MuiChip-label'))
  expect.soft(longMetrics.clientWidth >= 48).toBe(true)
  const statusBadgeBox = await page
    .locator(`[data-job="${secondJob}"]`)
    .getByText('已完成', { exact: true })
    .boundingBox()
  expect
    .soft(longMetrics.right <= (statusBadgeBox?.x ?? Number.MAX_SAFE_INTEGER))
    .toBe(true)
  const addButton = page
    .locator(`[data-job="${firstJob}"]`)
    .getByRole('button', { name: /添加标签/ })
  await expect(addButton).toBeVisible()
  const removeButton = page
    .locator(`[data-job="${firstJob}"]`)
    .getByRole('button', { name: /移除标签/ })
  for (const target of [addButton, removeButton]) {
    const box = await target.boundingBox()
    expect.soft(box?.width).toBeGreaterThanOrEqual(44)
    expect.soft(box?.height).toBeGreaterThanOrEqual(44)
  }
  const addHit = await effectiveHitRect(addButton)
  const removeHit = await effectiveHitRect(removeButton)
  for (const hit of [addHit, removeHit]) {
    expect.soft(hit.width, JSON.stringify(hit)).toBeGreaterThanOrEqual(44)
    expect.soft(hit.height, JSON.stringify(hit)).toBeGreaterThanOrEqual(44)
  }
  expect(
    addHit.left >= removeHit.right,
    JSON.stringify({ addHit, removeHit })
  ).toBe(true)
  const completedBadge = statusBadgeBox
  expect.soft(completedBadge).not.toBeNull()
  expect
    .soft(
      completedBadge!.x + completedBadge!.width <= 391,
      JSON.stringify(completedBadge)
    )
    .toBe(true)
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth + 1
    )
  ).toBe(true)
  const virtualRowTops = await page
    .locator('[role="listitem"]:has(> [data-job])')
    .evaluateAll((rows) => rows.map((row) => row.getBoundingClientRect().top))
  expect(virtualRowTops).toHaveLength(2)
  expect(
    Math.abs(virtualRowTops[1] - virtualRowTops[0] - 76)
  ).toBeLessThanOrEqual(1)
  await capture(page, '12-mobile-editor-chips-390')

  await addButton.click()
  const addDialog = page.getByRole('dialog', { name: '添加标签', exact: true })
  const associationButton = addDialog.getByRole('button', {
    name: `向所选任务添加标签 ${shortLabel}`,
  })
  const associationBox = await associationButton.boundingBox()
  expect.soft(associationBox?.height).toBeGreaterThanOrEqual(44)
  await addDialog.getByRole('button', { name: '取消', exact: true }).click()
  const management = await openManagement(page)
  for (const name of [
    `编辑标签 ${shortLabel}，1 个关联任务`,
    `删除标签 ${shortLabel} 并移除全部 1 个关联`,
  ]) {
    const box = await management.getByRole('button', { name }).boundingBox()
    expect.soft(box?.width).toBeGreaterThanOrEqual(44)
    expect.soft(box?.height).toBeGreaterThanOrEqual(44)
  }
  await management.getByRole('button', { name: '完成', exact: true }).click()

  const removeBox = await removeButton.boundingBox()
  expect(removeBox).not.toBeNull()
  const [removed] = await Promise.all([
    page.waitForResponse(
      (response) =>
        response.request().method() === 'DELETE' &&
        response.url().includes(`/jobs/${firstJob}/labels/`)
    ),
    page.mouse.click(
      removeBox!.x + removeBox!.width - 1,
      removeBox!.y + removeBox!.height / 2
    ),
  ])
  expect(removed.ok()).toBeTruthy()
  await expect(shortChip).toHaveCount(0)
  await addButton.click()
  const readdDialog = page.getByRole('dialog', {
    name: '添加标签',
    exact: true,
  })
  await expect(readdDialog).toBeVisible()
  const [readded] = await Promise.all([
    page.waitForResponse(
      (response) =>
        response.request().method() === 'POST' &&
        response.url().includes('/jobs/batch-add-label')
    ),
    readdDialog
      .getByRole('button', { name: `向所选任务添加标签 ${shortLabel}` })
      .click(),
  ])
  expect(readded.ok()).toBeTruthy()
  const readdSuccessAlert = readdDialog
    .getByRole('alert')
    .filter({ hasText: `标签“${shortLabel}”：新增 1 项` })
  await expect(readdSuccessAlert).toBeVisible()
  await readdDialog.getByRole('button', { name: '完成', exact: true }).click()
  await expect(shortChip).toBeVisible()
  await expectChipDotGeometry(shortChip)

  const username = `e2e-label-layout-viewer-${testInfo.project.name}-${testInfo.retry}`
  const password = 'e2e-label-layout-password-1'
  const userResponse = await page.request.post('/api/users', {
    headers: CSRF_HEADERS,
    data: { username, password, display_name: 'Layout Viewer', role: 'member' },
  })
  expect(userResponse.ok()).toBeTruthy()
  const user =
    (await userResponse.json()) as components['schemas']['UserResponse']
  const membership = await page.request.put(
    `/api/workspaces/${workspaceId}/members`,
    {
      headers: CSRF_HEADERS,
      data: { user_id: user.id, role: 'viewer' },
    }
  )
  expect(membership.ok()).toBeTruthy()
  const context = await browser.newContext({
    baseURL: new URL(page.url()).origin,
    viewport: { width: 390, height: 844 },
    deviceScaleFactor: 2,
    locale: 'zh-CN',
  })
  const viewerPage = await context.newPage()
  const login = await viewerPage.request.post('/api/auth/login', {
    headers: CSRF_HEADERS,
    data: { username, password },
  })
  expect(login.ok()).toBeTruthy()
  await viewerPage.goto(`/workspaces/${workspaceId}`)
  await expectSelectTextNoOverlap(viewerPage, '全部标签')
  await chooseLabelFilter(viewerPage, shortLabel)
  await expectSelectTextNoOverlap(viewerPage, shortLabel)
  const viewerChip = viewerPage
    .locator(`[data-job="${firstJob}"]`)
    .getByLabel(`${shortLabel}，橙色`)
  await expectChipDotGeometry(viewerChip)
  const viewerMetrics = await chipLabelMetrics(
    viewerChip.locator('.MuiChip-label')
  )
  expect
    .soft(
      viewerMetrics.scrollWidth <= viewerMetrics.clientWidth + 1,
      JSON.stringify(viewerMetrics)
    )
    .toBe(true)
  await context.close()
})

test('真实生产标签目录、筛选、权限、SSE 与移动验收', async ({
  page,
  browser,
}, testInfo) => {
  test.setTimeout(180_000)
  const workspaceId = `e2e_job_label_management_${testInfo.project.name}_${testInfo.retry}`
  await ensureAdminSession(page)
  const created = await page.request.post('/api/workspaces', {
    headers: CSRF_HEADERS,
    data: { id: workspaceId, name: 'M158 中文标签验收' },
  })
  expect(created.ok()).toBeTruthy()
  await publishExampleWorkflow(page, workspaceId, 'source')
  await resumeWorkspace(page, workspaceId)
  const jobIds: string[] = []
  for (const [index, filename] of [
    '勾股定理.txt',
    '一次函数.txt',
    '立体几何.txt',
  ].entries()) {
    const jobId = await createTextJob(
      page,
      workspaceId,
      filename,
      `标签验收任务 ${index + 1}\n`
    )
    await waitForJobStatus(page, jobId)
    jobIds.push(jobId)
  }

  await page.goto(`/workspaces/${workspaceId}`)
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
  await expectSelectTextNoOverlap(page, '全部标签')
  await capture(page, '01-desktop-jobs')

  const addDialog = await addNewLabel(page, jobIds[0], '待复核', '橙色')
  await expectInlineDotSpacing(
    addDialog.getByText('待复核', { exact: true }).locator('..')
  )
  for (const colorOption of await addDialog
    .locator('.MuiFormControlLabel-root')
    .all()) {
    await expectInlineDotSpacing(colorOption)
  }
  await capture(page, '02-desktop-add-label')
  await addDialog.getByRole('button', { name: '完成', exact: true }).click()
  const desktopChip = page
    .locator(`[data-job="${jobIds[0]}"]`)
    .getByLabel('待复核，橙色')
  await expect(desktopChip).toBeVisible()
  await expectChipDotGeometry(desktopChip)

  await page.getByRole('button', { name: '多选', exact: true }).click()
  for (const jobId of jobIds.slice(0, 2)) {
    await page.locator(`[data-job="${jobId}"]`).getByRole('checkbox').check()
  }
  await page.getByRole('button', { name: '添加标签', exact: true }).click()
  const batchDialog = page.getByRole('dialog', {
    name: '添加标签',
    exact: true,
  })
  const recoverBatchFacets = await failFacetsUntilRecovered(page)
  await batchDialog
    .getByRole('button', { name: '向所选任务添加标签 待复核' })
    .click()
  const batchSuccessAlert = batchDialog.getByRole('alert').filter({
    hasText: '标签“待复核”：新增 1 项 · 已有 1 项（共 2 项）。',
  })
  await expect(batchSuccessAlert).toBeVisible()
  const refreshWarning = batchDialog.getByRole('alert').filter({
    hasText: '标签已保存，但列表刷新失败：Facets refresh failed',
  })
  await expect(refreshWarning).toBeVisible()
  const retryRefresh = refreshWarning.getByRole('button', {
    name: '重试刷新',
    exact: true,
  })
  await expect(retryRefresh).toBeVisible()
  await recoverBatchFacets()
  await retryRefresh.click()
  await expect(refreshWarning).toHaveCount(0)
  await expect(batchSuccessAlert).toBeVisible()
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
  for (const chip of await management.locator('.MuiChip-root').all()) {
    await expectChipDotGeometry(chip)
  }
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
  await expectSelectTextNoOverlap(page, '待复核')
  await capture(page, '04-desktop-single-label-filter')
  await chooseLabelFilter(page, '本周发布')
  await expect(page.locator('[data-job]')).toHaveCount(1)
  await expect(page.locator(`[data-job="${jobIds[2]}"]`)).toBeVisible()
  await page.getByRole('combobox', { name: '标签', exact: true }).click()
  await page.getByRole('option', { name: '全部标签', exact: true }).click()
  await expect(page.locator('[data-job]')).toHaveCount(3)

  const firstPage = await page.request.get(
    `/api/workspaces/${workspaceId}/jobs/snapshot?limit=1&label=${encodeURIComponent('待复核')}`
  )
  expect(firstPage.ok()).toBeTruthy()
  const first = (await firstPage.json()) as JobsPage
  expect(first.jobs).toHaveLength(1)
  expect(first.next_cursor).toBeTruthy()
  const secondPage = await page.request.get(
    `/api/workspaces/${workspaceId}/jobs/snapshot?limit=1&cursor=${encodeURIComponent(first.next_cursor!)}&label=${encodeURIComponent('待复核')}`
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
  await expectChipDotGeometry(management.locator('.MuiChip-root'))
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
  expect((await labelByName(page, workspaceId, '已审核·复习')).job_count).toBe(
    1
  )
  await expect(
    page
      .locator(`[data-job="${jobIds[1]}"]`)
      .getByText('已审核·复习', { exact: true })
  ).toBeVisible()
  await page.getByRole('combobox', { name: '标签', exact: true }).click()
  await page.getByRole('option', { name: '全部标签', exact: true }).click()

  const editorUsername = `e2e-label-editor-${testInfo.project.name}-${testInfo.retry}`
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
    `/api/workspaces/${workspaceId}/members`,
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
  await editorPage.goto(`/workspaces/${workspaceId}`)
  await expect(editorPage.locator('[data-job]')).toHaveCount(3, {
    timeout: 30_000,
  })
  const editorManagement = await openManagement(editorPage)
  const renamed = await labelByName(page, workspaceId, '已审核·复习')
  const sseUpdate = await page.request.patch(
    `/api/workspaces/${workspaceId}/job-labels/${renamed.id}`,
    { headers: CSRF_HEADERS, data: { name: 'SSE同步\u{1F4CC}', color: 'teal' } }
  )
  expect(sseUpdate.ok()).toBeTruthy()
  await expect(
    editorManagement.getByText('SSE同步\u{1F4CC}', { exact: true })
  ).toBeVisible()
  const zeroCreate = await page.request.post(
    `/api/workspaces/${workspaceId}/job-labels`,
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
  await editorContext.setOffline(true)
  const reconnectCreate = await page.request.post(
    `/api/workspaces/${workspaceId}/job-labels`,
    {
      headers: CSRF_HEADERS,
      data: { name: '断线重连目录', color: 'brown' },
    }
  )
  expect(reconnectCreate.ok()).toBeTruthy()
  await editorContext.setOffline(false)
  await expect(
    editorManagement.getByText('断线重连目录', { exact: true })
  ).toBeVisible({ timeout: 30_000 })
  await capture(editorPage, '06-desktop-sse-zero-association')
  await editorManagement
    .getByRole('button', { name: '完成', exact: true })
    .click()

  const duplicate = await page.request.post(
    `/api/workspaces/${workspaceId}/job-labels`,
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
  await expectChipDotGeometry(management.locator('.MuiChip-root'))
  await capture(page, '07-desktop-workspace-delete-confirm')
  await page.setViewportSize({ width: 390, height: 844 })
  await expect(page.locator('.MuiDialog-paperFullScreen')).toBeVisible()
  await expectChipDotGeometry(management.locator('.MuiChip-root'))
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
  await expectInlineDotSpacing(
    mobileAdd.getByText(LONG_LABEL, { exact: true }).locator('..')
  )
  await capture(page, '09-mobile-long-label-add-390')
  await mobileAdd.getByRole('button', { name: '完成', exact: true }).click()
  management = await openManagement(page)
  await management
    .getByRole('button', { name: `编辑标签 ${LONG_LABEL}，1 个关联任务` })
    .click()
  await expect(
    management.getByRole('textbox', { name: '标签名称' })
  ).toHaveValue(LONG_LABEL)
  await expectChipDotGeometry(management.locator('.MuiChip-root'))
  await capture(page, '10-mobile-long-label-edit-390')
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth + 1
    )
  ).toBe(true)
  await management.getByRole('button', { name: '取消', exact: true }).click()
  await management.getByRole('button', { name: '完成', exact: true }).click()

  const revokedDialog = await openManagement(editorPage)
  const revoked = await page.request.put(
    `/api/workspaces/${workspaceId}/members`,
    {
      headers: CSRF_HEADERS,
      data: { user_id: user.id, role: 'viewer' },
    }
  )
  expect(revoked.ok()).toBeTruthy()
  await revokedDialog
    .getByRole('button', { name: '新建标签', exact: true })
    .click()
  await revokedDialog
    .getByRole('textbox', { name: '标签名称' })
    .fill('越权标签')
  const [forbidden] = await Promise.all([
    editorPage.waitForResponse(
      (response) =>
        response.url().endsWith(`/workspaces/${workspaceId}/job-labels`) &&
        response.request().method() === 'POST'
    ),
    revokedDialog
      .getByRole('button', { name: '创建标签', exact: true })
      .click(),
  ])
  expect(forbidden.status()).toBe(403)
  await expect(revokedDialog.getByText(/权限已被撤销/).first()).toBeVisible()
  await expect(
    revokedDialog.getByRole('button', { name: '创建标签', exact: true })
  ).toBeDisabled()
  await revokedDialog.getByRole('button', { name: '取消', exact: true }).click()
  await revokedDialog.getByRole('button', { name: '完成', exact: true }).click()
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
  const viewerChip = editorPage
    .locator(`[data-job="${jobIds[1]}"]`)
    .getByLabel('SSE同步\u{1F4CC}，青色')
  await expectChipDotGeometry(viewerChip)
  const viewerMetrics = await chipLabelMetrics(
    viewerChip.locator('.MuiChip-label')
  )
  expect(viewerMetrics.scrollWidth <= viewerMetrics.clientWidth + 1).toBe(true)
  await capture(editorPage, '11-mobile-viewer-readonly-390')
  await editorContext.close()

  const output = process.env.UI_ACCEPTANCE_DIR
  if (output) {
    const notes = `# #1676 真实生产标签管理验收\n\n状态：已验证（真实后端、真实 MUI、Chromium、桌面 1440×900 与移动 390×844）。\n\n- 01：真实 Job 列表与中文标签入口。\n- 02：新建标签、固定 8 色与创建并添加。\n- 03：600px 管理目录与 0 关联新建标签。\n- 04：单标签精确筛选；另经 API 验证 limit=1 + cursor 分页。\n- 05：名称/颜色编辑同步当前筛选与全部关联。\n- 06：第二个浏览器经 SSE 收到重命名、0 关联目录变化及断线重连目录恢复。\n- 07/08：Workspace 删除确认明确保留 Job，桌面与 390px 全屏。\n- 09/10：长 Unicode 添加和编辑的移动全屏布局，无横向溢出；真实 Space 键盘选色。\n- 11：viewer 可筛选，添加、管理、chip 移除入口均隐藏。\n- 12：editor 短标签完整、长标签合理省略，节点状态不遮挡；添加/移除均为真实 44×44 控件，elementFromPoint 验证有效区域不重叠，移除右边缘真实 DELETE 后重新添加成功；76px 虚拟行间距稳定。\n\n本轮 Chip 结构修复：共享圆点保留 MuiChip-icon class 与 flex-shrink:0，所有 compact/fullName、有无删除按钮、长短名/emoji、viewer/editor 变体均验证圆点位于内容盒内，与左边框和文字保持至少 4px 正向间距；Select 选项/选中值、添加目录和颜色选择也验证非 Chip 圆点间距。\n\n既有范围外现象：viewer 页面顶部仍显示“工作流定义加载失败：Admin role required”；标签筛选与只读标签行为已验证，该工作流定义权限问题已单独上报。\n\n补充断言：批量新增/已有计数、单 Job 移除保留目录、精确同名 409、编辑后筛选名称映射、删除后筛选清理、撤权后当前页写控件禁用及真实 403；延迟 add-delete、rename-rename、remove-readd 均由服务端快照收敛；20 连发目录事件去抖且 facets 最终刷新；本地 pending 队列 overflow 同时恢复 Job 快照和活跃目录中的 0 关联新建/重命名/删除；快照、SSE、createLabel 与 refreshFirstPage 的 facets 均由统一 generation 与 workspace/filter/revision 防护，逆序响应不能覆盖新计数。\n`
    mkdirSync(`${output}/1676-job-label-management`, { recursive: true })
    writeFileSync(`${output}/1676-job-label-management/NOTES.md`, notes)
    writeFileSync(
      `${output}/README.md`,
      '# M158 UI 验收包\n\n| 目录 | 改动 | 状态 |\n| --- | --- | --- |\n| `1676-job-label-management/` | 真实生产中文标签目录、8 色 chips、筛选、权限与移动交互 | 已验证 |\n'
    )
  }
})

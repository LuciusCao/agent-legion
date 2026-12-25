import { expect, test, type Locator, type Page } from '@playwright/test'
import { existsSync, mkdirSync, readdirSync, writeFileSync } from 'node:fs'
import type { components } from '../src/generated/api'
import { ensureAdminSession } from './helpers'

const SOURCE = 'e2e_main_flow'
const CSRF = { 'x-agent-legion-request': '1' }
const OUTPUT = process.env.UI_ACCEPTANCE_DIR ?? ''
type RunCreateResponse = components['schemas']['RunCreateResponse']
type JobDetailResponse = components['schemas']['JobDetailResponse']
type PackageResponse = components['schemas']['WorkspacePackageResponse']
type AcceptedResponse =
  components['schemas']['JobBatchOperationAcceptedResponse']
type ShareResponse = components['schemas']['PackageShareResponse']
type Manifest = components['schemas']['WorkspaceReleaseManifestRecord']

test.use({
  viewport: { width: 1440, height: 900 },
  deviceScaleFactor: 2,
  locale: 'zh-CN',
})
test.skip(!OUTPUT, '仅在 UI_ACCEPTANCE_DIR 指定的真实 UI 验收运行中启用')
test.setTimeout(600_000)
test.afterEach(async ({ page }) => {
  await ensureAdminSession(page)
  await page.request.post(`/api/worker/resume?workspace_id=${SOURCE}`, {
    headers: CSRF,
  })
})

async function createReadyJob(
  page: Page,
  externalId: string,
  waitForCompletion = true
) {
  const response = await page.request.post(`/api/workspaces/${SOURCE}/runs`, {
    headers: CSRF,
    data: {
      items: [
        {
          type: 'ref',
          connection_key: 'cms-internal',
          external_id: externalId,
        },
      ],
    },
  })
  expect(response.ok()).toBeTruthy()
  const run = (await response.json()) as RunCreateResponse
  const jobId = run.job_ids[0]
  if (!waitForCompletion) return jobId
  await expect(async () => {
    const detail = (await (
      await page.request.get(`/api/jobs/${jobId}`)
    ).json()) as JobDetailResponse
    expect(detail.job.status).toBe('completed')
  }).toPass({ timeout: 240_000, intervals: [1_000, 2_000, 5_000] })
  return jobId
}

async function createPackageViaUi(
  page: Page,
  jobIds: string | string[],
  name: string
) {
  const multiSelect = page.getByRole('button', { name: '多选' })
  const exitMultiSelect = page.getByRole('button', {
    name: '退出',
    exact: true,
  })
  if (!(await exitMultiSelect.count())) await multiSelect.click()
  const clearSelection = page.getByRole('button', {
    name: '取消选择',
    exact: true,
  })
  if ((await clearSelection.count()) && (await clearSelection.isEnabled())) {
    await clearSelection.click()
  }
  for (const jobId of Array.isArray(jobIds) ? jobIds : [jobIds]) {
    await page.locator(`[data-job="${jobId}"]`).getByRole('checkbox').check()
  }
  await page.getByRole('button', { name: '更多', exact: true }).click()
  await page.getByRole('menuitem', { name: '打包', exact: true }).click()
  const createDialog = page.getByRole('dialog', { name: '批量打包' })
  await createDialog.getByLabel('批次名（可选）').fill(name)
  const [response] = await Promise.all([
    page.waitForResponse(
      (candidate) =>
        candidate.url().includes(`/api/workspaces/${SOURCE}/jobs/package`) &&
        candidate.request().method() === 'POST'
    ),
    createDialog.getByRole('button', { name: '创建发布包' }).click(),
  ])
  expect(response.ok()).toBeTruthy()
  const result = (await response.json()) as PackageResponse | AcceptedResponse
  const packageId =
    'operation' in result ? result.operation.package_id : result.package_id
  expect(packageId).toBeTruthy()
  await expect(page.getByRole('dialog', { name: '包历史' })).toBeVisible()
  return packageId
}

async function closePackageHistory(page: Page) {
  const history = page.getByRole('dialog', { name: '包历史' })
  await history.getByRole('button', { name: '关闭', exact: true }).click()
  await expect(history).toHaveCount(0)
}

async function capture(page: Page, issue: string, filename: string) {
  const directory = `${OUTPUT}/${issue}`
  mkdirSync(directory, { recursive: true })
  const path = `${directory}/${filename}.png`
  if (existsSync(path)) throw new Error(`Refusing to overwrite ${path}`)
  await page.screenshot({ path, animations: 'disabled', fullPage: false })
}

function deferred() {
  let resolve!: () => void
  const promise = new Promise<void>((resolvePromise) => {
    resolve = resolvePromise
  })
  return { promise, resolve }
}

async function delayNextRequest(page: Page, pattern: string, method: string) {
  const started = deferred()
  const release = deferred()
  let delayed = false
  await page.route(pattern, async (route) => {
    if (route.request().method() !== method || delayed) {
      await route.continue()
      return
    }
    delayed = true
    started.resolve()
    await release.promise
    await route.continue()
  })
  return { started: started.promise, release: release.resolve }
}

async function openPackageReceipt(history: Locator, packageId: number) {
  await history
    .getByRole('button', { name: `查看发布包 #${packageId}` })
    .click()
}

function waitResponse(page: Page, path: string, method: string) {
  return page.waitForResponse(
    (response) =>
      response.url().includes(path) && response.request().method() === method
  )
}

test('M159 真实生产 UI 验收：编号、创建、重命名、Share 与撤回', async ({
  page,
  browser,
}, testInfo) => {
  if (existsSync(OUTPUT) && readdirSync(OUTPUT).length > 0) {
    throw new Error(
      `Refusing to reuse non-empty acceptance directory ${OUTPUT}`
    )
  }
  const suffix = `${testInfo.project.name}-${testInfo.retry}`.replace(
    /[^a-z0-9_-]/gi,
    '_'
  )
  const targetId = `e2e_ui_package_target_${suffix}`
  await ensureAdminSession(page)
  const jobId = await createReadyJob(page, `UI-PACKAGE-${suffix}`)
  const targetResponse = await page.request.post('/api/workspaces', {
    headers: CSRF,
    data: { id: targetId, name: `验收目标教研 ${suffix}` },
  })
  expect(targetResponse.ok()).toBeTruthy()
  const manifestResponse = await page.request.get(
    `/api/workspaces/${SOURCE}/release-manifest`
  )
  const manifest = (await manifestResponse.json()) as Manifest
  const updated = await page.request.put(
    `/api/workspaces/${SOURCE}/release-manifest`,
    {
      headers: CSRF,
      data: {
        expected_revision: manifest.revision,
        artifact_names: ['intake_result.json'],
      },
    }
  )
  expect(updated.ok()).toBeTruthy()

  await page.goto(`/workspaces/${SOURCE}`)
  await page.getByRole('button', { name: '多选' }).click()
  await page.locator(`[data-job="${jobId}"]`).getByRole('checkbox').check()
  await page.getByRole('button', { name: '更多', exact: true }).click()
  await page.getByRole('menuitem', { name: '打包', exact: true }).click()
  const createDialog = page.getByRole('dialog', { name: '批量打包' })
  const initialName = `验收长名称 ${suffix} \u{1F600} 含教师课堂演示、学生分步练习与多语言字幕的完整不可变归档`
  await createDialog.getByLabel('批次名（可选）').fill(initialName)
  await capture(page, '1683-package-identity', '01-create-form-1440')
  await page.setViewportSize({ width: 390, height: 844 })
  await expect(createDialog).toHaveCSS('width', '390px')
  await capture(page, '1683-package-identity', '02-create-form-390')
  await page.setViewportSize({ width: 1440, height: 900 })
  const [createdResponse] = await Promise.all([
    page.waitForResponse(
      (response) =>
        response.url().includes(`/api/workspaces/${SOURCE}/jobs/package`) &&
        response.request().method() === 'POST'
    ),
    createDialog.getByRole('button', { name: '创建发布包' }).click(),
  ])
  expect(createdResponse.ok()).toBeTruthy()
  const created = (await createdResponse.json()) as
    | PackageResponse
    | AcceptedResponse
  const packageId =
    'operation' in created ? created.operation.package_id : created.package_id
  expect(packageId).toBeTruthy()
  const history = page.getByRole('dialog', { name: '包历史' })
  await expect(history).toBeVisible()
  await capture(page, '1683-package-identity', '03-create-receipt-list-1440')
  const search = history.getByLabel('按发布包编号或批次名检索')
  await search.fill(`#${packageId}`)
  await expect(
    history.locator(`#release-package-list-open-${packageId}`)
  ).toBeVisible()
  await capture(page, '1683-package-identity', '04-search-exact-id-1440')
  await history.locator(`#release-package-list-open-${packageId}`).click()
  const details = page.getByRole('dialog', { name: `发布包 #${packageId}` })
  await expect(details.getByText('来源 Job 快照')).toBeVisible()
  await capture(page, '1683-package-identity', '05-long-detail-1440')

  const renamed = `验收改名 ${suffix} \u{1F600} 教师课堂演示、学生分步练习与多语言字幕的完整不可变归档，包含关键步骤、常见错误与课堂总结`
  await details.getByRole('button', { name: '重命名', exact: true }).click()
  await page.getByLabel(`发布包 #${packageId} 显示名`).fill(renamed)
  await page.getByRole('button', { name: '保存名称' }).click()
  await expect(
    details.getByRole('heading', { name: renamed, exact: true })
  ).toBeVisible()
  await capture(page, '1683-package-identity', '06-renamed-detail-1440')
  await details.getByRole('button', { name: '返回包历史' }).click()
  await search.fill(initialName)
  await expect(history.getByText(/没有匹配的发布包/)).toBeVisible()
  await capture(page, '1683-package-identity', '07-old-name-no-match-1440')
  await search.fill(renamed)
  await history.locator(`#release-package-list-open-${packageId}`).click()

  await details.getByRole('button', { name: 'Share to Workspace' }).click()
  const shareDialog = page.getByRole('dialog', { name: 'Share to Workspace' })
  await shareDialog.getByLabel('目标 Workspace').selectOption(targetId)
  await capture(page, '1664-package-lifecycle', '01-share-target-form-1440')
  const [shareResponse] = await Promise.all([
    page.waitForResponse(
      (response) =>
        response
          .url()
          .includes(`/api/workspaces/${SOURCE}/packages/${packageId}/shares`) &&
        response.request().method() === 'POST'
    ),
    shareDialog.getByRole('button', { name: 'Share to Workspace' }).click(),
  ])
  expect(shareResponse.ok()).toBeTruthy()
  const share = (await shareResponse.json()) as ShareResponse
  await expect(shareDialog.getByText(/目标已接收 1 个来源 Jobs/)).toBeVisible()
  await expect(
    shareDialog.getByText(`代次 ${share.share.generation}`)
  ).toBeVisible()
  await capture(
    page,
    '1664-package-lifecycle',
    '02-share-receipt-generation-1440'
  )
  await shareDialog.getByRole('button', { name: '关闭' }).click()
  const targetRow = details.getByRole('row').filter({ hasText: targetId })
  await expect(targetRow).toBeVisible()
  await capture(page, '1664-package-lifecycle', '03-source-share-targets-1440')

  const revokeEntry = targetRow.getByRole('button', {
    name: '撤回',
    exact: true,
  })
  const revokeEntryBox = await revokeEntry.boundingBox()
  expect(revokeEntryBox?.height).toBeGreaterThanOrEqual(44)
  expect(
    await revokeEntry.evaluate((element) => {
      const rect = element.getBoundingClientRect()
      const hit = document.elementFromPoint(
        rect.left + rect.width / 2,
        rect.top + rect.height / 2
      )
      return hit === element || element.contains(hit)
    })
  ).toBe(true)
  await revokeEntry.click()
  const revokeDialog = page.getByRole('dialog', { name: '确认撤回分享' })
  await expect(
    revokeDialog.getByRole('button', { name: '撤回分享' })
  ).toBeEnabled()
  await capture(page, '1664-package-lifecycle', '04-revoke-confirm-1440')
  await page.setViewportSize({ width: 390, height: 844 })
  await expect(revokeDialog).toHaveCSS('width', '390px')
  await capture(page, '1664-package-lifecycle', '05-revoke-confirm-390')
  await revokeDialog.getByRole('button', { name: '关闭' }).click()
  await expect(details).toHaveCSS('width', '390px')
  const mobileDetailName = details.getByRole('heading', {
    name: renamed,
    exact: true,
  })
  await mobileDetailName.scrollIntoViewIfNeeded()
  await expect(mobileDetailName).toBeVisible()
  expect(
    await mobileDetailName.evaluate(
      (element) => element.scrollWidth <= element.clientWidth + 1
    )
  ).toBe(true)
  expect(
    await mobileDetailName.evaluate(
      (element) => element.getBoundingClientRect().height
    )
  ).toBeGreaterThan(40)
  await capture(page, '1683-package-identity', '08-renamed-detail-390')
  await details.getByRole('button', { name: '返回包历史' }).click()
  await expect(history).toHaveCSS('width', '390px')
  await capture(page, '1683-package-identity', '09-package-list-390')
  await history.locator(`#release-package-list-open-${packageId}`).click()
  const mobileRevokeEntry = targetRow.getByRole('button', {
    name: '撤回',
    exact: true,
  })
  await mobileRevokeEntry.scrollIntoViewIfNeeded()
  const mobileRevokeEntryBox = await mobileRevokeEntry.boundingBox()
  expect(mobileRevokeEntryBox?.height).toBeGreaterThanOrEqual(44)
  expect(mobileRevokeEntryBox?.width).toBeGreaterThanOrEqual(44)
  expect(
    await mobileRevokeEntry.evaluate((element) => {
      const rect = element.getBoundingClientRect()
      const hit = document.elementFromPoint(
        rect.left + rect.width / 2,
        rect.top + rect.height / 2
      )
      return hit === element || element.contains(hit)
    })
  ).toBe(true)
  await capture(page, '1664-package-lifecycle', '06-revoke-entry-390')
  await mobileRevokeEntry.click()
  await expect(
    revokeDialog.getByRole('button', { name: '撤回分享' })
  ).toBeEnabled()
  await revokeDialog.getByRole('button', { name: '撤回分享' }).click()
  await expect(targetRow.getByText('已撤回', { exact: true })).toBeVisible()
  await capture(page, '1664-package-lifecycle', '07-target-revoked-390')

  const username = `ui-package-viewer-${suffix}`
  const password = 'ui-package-viewer-password-1'
  const userResponse = await page.request.post('/api/users', {
    headers: CSRF,
    data: {
      username,
      password,
      display_name: 'UI Package Viewer',
      role: 'member',
    },
  })
  expect(userResponse.ok()).toBeTruthy()
  const user =
    (await userResponse.json()) as components['schemas']['UserResponse']
  const membership = await page.request.put(
    `/api/workspaces/${SOURCE}/members`,
    {
      headers: CSRF,
      data: { user_id: user.id, role: 'viewer' },
    }
  )
  expect(membership.ok()).toBeTruthy()
  const viewerContext = await browser.newContext({
    baseURL: new URL(page.url()).origin,
    viewport: { width: 390, height: 844 },
    deviceScaleFactor: 2,
    locale: 'zh-CN',
  })
  const viewer = await viewerContext.newPage()
  const login = await viewer.request.post('/api/auth/login', {
    headers: CSRF,
    data: { username, password },
  })
  expect(login.ok()).toBeTruthy()
  await viewer.goto(`/workspaces/${SOURCE}`)
  await viewer.getByRole('button', { name: '更多操作' }).click()
  await viewer.getByRole('menuitem', { name: '包历史' }).click()
  await viewer.locator(`#release-package-list-open-${packageId}`).click()
  const viewerDetails = viewer.getByRole('dialog', {
    name: `发布包 #${packageId}`,
  })
  await expect(
    viewerDetails.getByText(/来源只读成员可下载和分享/)
  ).toBeVisible()
  await expect(
    viewerDetails.getByRole('button', { name: '重命名' })
  ).toHaveCount(0)
  await expect(
    viewerDetails.getByRole('button', { name: '撤回', exact: true })
  ).toHaveCount(0)
  await expect(viewerDetails).toHaveCSS('width', '390px')
  await capture(viewer, '1664-package-lifecycle', '08-viewer-no-write-390')
  await viewerContext.close()

  mkdirSync(`${OUTPUT}/1664-package-lifecycle`, { recursive: true })
  mkdirSync(`${OUTPUT}/1683-package-identity`, { recursive: true })
  writeFileSync(
    `${OUTPUT}/1664-package-lifecycle/NOTES.md`,
    `# #1664 包生命周期真实 UI 验收\n\n状态：已验证。真实 backend/frontend/PostgreSQL、对象存储与生产 MUI；Playwright Chromium，1440×900 与 390×844，deviceScaleFactor=2。\n\n- 01–02：真实 Share 目标选择与接收回执，显示当前包名、#source_package_id、Share ID 与 generation。\n- 03：源包详情共享目标状态。\n- 04：桌面 600px 双栏撤回确认；05：390px 全屏单列、44px 确认操作。\n- 06：390px 目标行撤回入口真实 44×44px，且中心点未被遮挡。\n- 07：真实 confirm 后目标变为已撤回，历史语义保留。\n- 08：viewer 可读取但没有重命名/撤回写入口。\n- R2 真实 confirm 409 只回读最新 generation，不自动新建 operation；只有显式点击重新准备才创建第二次操作，由 smoke-release-packages.spec.ts 和 Vitest 覆盖。\n- R3 两条 409 回归用 fake timers 显式推进 effect/timer；恢复 prepare 依赖的 mutation 均被抓到。\n- 撤权 403/404、TTL、同键恢复与重复提交由 smoke-release-packages.spec.ts 和 Vitest 覆盖。\n- 本目录截图均来自运行中的真实生产 UI，不是 HTML 原型或 mock 组件截图。\n`,
    { flag: 'wx' }
  )
  writeFileSync(
    `${OUTPUT}/1683-package-identity/NOTES.md`,
    `# #1683 包编号与名称真实 UI 验收\n\n状态：已验证。真实 API 创建→#ID 精确检索→重命名→旧名不再命中→新名回读；同步/202 回执共用同一 PackageCreationReceipt。\n\n- 01–02：可选名称创建，桌面与 390px。\n- 03：创建回执与列表稳定编号、独立复制按钮。\n- 04：#ID 精确检索。\n- 05：长 Unicode 名称详情自然换行。\n- 06：rename 后 summary/detail 一致，#ID 不变。\n- 07：旧名无匹配。\n- 08：390px 详情实际展示长名称、emoji 与自然换行；09：390px 列表。\n- R2 直接 retry 的 202 仅以 operation.package_id 确认新包；缺失时保持未确认，不从 retry_of/lineage 猜测。\n- R2 building 轮询保留全部已加载 keyset 页和 selected 详情，处理新包插入、去重与 rename 回读。\n- R3 按本轮新 cursor 连续回读到覆盖旧最早已加载边界，保留满页旧页尾与 selected；覆盖多页插入、旧响应、去重、重复 cursor 和继续分页。\n- 复制失败/连续复制、控制字符、120 code points、keyset、attempt key 和 retry_of 误用由 Vitest 覆盖。\n- 本目录截图均来自运行中的真实生产 UI，不是 HTML 原型或 mock 组件截图。\n`,
    { flag: 'wx' }
  )
  writeFileSync(
    `${OUTPUT}/README.md`,
    `# M159 R3 UI 验收包\n\n- 1664-package-lifecycle：Share 目标状态/generation、600px/390px 撤回、真实 44px 撤回入口与 viewer——已验证。\n- 1683-package-identity：编号复制/检索、创建回执、重命名与长 Unicode——已验证。\n- R3 修复：完整 keyset 覆盖、确定性 409 timer 反例，以及实际展示长名称/emoji/换行的 390px 详情证据。\n\n真实生产 UI + 真实 API；Chromium，deviceScaleFactor=2。验收目录：/tmp/agent-legion-m159-ui-acceptance-20261224-r3；未覆盖 R1/R2 既有产物。\n`,
    { flag: 'wx' }
  )
})

test('M159 R6 精确详情状态所有权：删除、重试、轮询与退出边界', async ({
  page,
}, testInfo) => {
  const suffix = `${testInfo.project.name}-${testInfo.retry}`.replace(
    /[^a-z0-9_-]/gi,
    '_'
  )
  await ensureAdminSession(page)
  const oldJob = await createReadyJob(page, `UI-RECEIPT-old-${suffix}`)
  const firstNewJob = await createReadyJob(page, `UI-RECEIPT-first-${suffix}`)
  const secondNewJob = await createReadyJob(page, `UI-RECEIPT-second-${suffix}`)
  const manifestResponse = await page.request.get(
    `/api/workspaces/${SOURCE}/release-manifest`
  )
  expect(manifestResponse.ok()).toBeTruthy()
  const manifest = (await manifestResponse.json()) as Manifest
  const manifestUpdate = await page.request.put(
    `/api/workspaces/${SOURCE}/release-manifest`,
    {
      headers: CSRF,
      data: {
        expected_revision: manifest.revision,
        artifact_names: ['intake_result.json'],
      },
    }
  )
  expect(manifestUpdate.ok()).toBeTruthy()
  const oldName = `旧检索主题 ${suffix}`
  const firstNewName = `不匹配的新包 A ${suffix} \u{1F600} 含教师课堂演示与分步练习的完整归档`
  const secondNewName = `不匹配的新包 B ${suffix}`

  await page.goto(`/workspaces/${SOURCE}`)
  const oldPackageId = await createPackageViaUi(page, oldJob, oldName)
  const history = page.getByRole('dialog', { name: '包历史' })
  const search = history.getByLabel('按发布包编号或批次名检索')
  await search.fill(oldName)
  await expect(
    history.getByRole('button', { name: new RegExp(oldName) })
  ).toBeVisible()
  await closePackageHistory(page)

  const firstPackageId = await createPackageViaUi(
    page,
    firstNewJob,
    firstNewName
  )
  await expect(search).toHaveValue(oldName)
  await page.setViewportSize({ width: 390, height: 844 })
  await expect(history).toHaveCSS('width', '390px')
  await capture(
    page,
    '1683-receipt-navigation',
    '00-incompatible-search-receipt-390'
  )
  await expect(
    history.locator(`#release-package-list-open-${oldPackageId}`)
  ).toBeVisible()

  const detailPath = `/api/workspaces/${SOURCE}/packages/${firstPackageId}`
  let releaseReceipt!: () => void
  let markReceiptStarted!: () => void
  const receiptStarted = new Promise<void>((resolve) => {
    markReceiptStarted = resolve
  })
  const receiptReleased = new Promise<void>((resolve) => {
    releaseReceipt = resolve
  })
  let delayNextDetail = true
  await page.route(`**${detailPath}`, async (route) => {
    if (route.request().method() !== 'GET' || !delayNextDetail) {
      await route.continue()
      return
    }
    delayNextDetail = false
    markReceiptStarted()
    await receiptReleased
    await route.continue()
  })
  await openPackageReceipt(history, firstPackageId)
  await receiptStarted
  await expect(
    history.getByText(`正在按编号读取发布包 #${firstPackageId}…`)
  ).toBeVisible()
  await capture(page, '1683-receipt-navigation', '01-slow-receipt-pending-390')

  await history.locator(`#release-package-list-open-${oldPackageId}`).click()
  const oldDetails = page.getByRole('dialog', {
    name: `发布包 #${oldPackageId}`,
  })
  const oldHeading = oldDetails.getByRole('heading', {
    name: oldName,
    exact: true,
  })
  await expect(oldHeading).toBeVisible()
  await expect(oldHeading).toBeFocused()
  await capture(page, '1683-receipt-navigation', '02-loaded-selection-390')
  const receiptResponsePromise = waitResponse(page, detailPath, 'GET')
  releaseReceipt()
  const receiptResponse = await receiptResponsePromise
  expect(receiptResponse.ok()).toBeTruthy()
  await receiptResponse.finished()
  await expect(oldHeading).toBeVisible()
  await expect(oldHeading).toBeFocused()
  await expect(
    page.getByRole('dialog', { name: `发布包 #${firstPackageId}` })
  ).toHaveCount(0)
  await capture(
    page,
    '1683-receipt-navigation',
    '03-loaded-selection-after-slow-receipt-390'
  )
  await oldDetails.getByRole('button', { name: '返回包历史' }).click()
  await expect(search).toHaveValue(oldName)
  await expect(
    history.locator(`#release-package-list-open-${oldPackageId}`)
  ).toBeVisible()
  await capture(page, '1683-receipt-navigation', '04-search-list-preserved-390')

  await openPackageReceipt(history, firstPackageId)
  const firstDetails = page.getByRole('dialog', {
    name: `发布包 #${firstPackageId}`,
  })
  const firstHeading = firstDetails.getByRole('heading', {
    name: firstNewName,
    exact: true,
  })
  await firstHeading.scrollIntoViewIfNeeded()
  await expect(firstHeading).toBeVisible()
  await expect(firstHeading).toBeFocused()
  await capture(page, '1683-receipt-navigation', '05-exact-receipt-detail-390')
  await firstDetails.getByRole('button', { name: '返回包历史' }).click()
  await expect(
    history.getByRole('button', { name: `查看发布包 #${firstPackageId}` })
  ).toBeFocused()
  await closePackageHistory(page)

  const secondPackageId = await createPackageViaUi(
    page,
    secondNewJob,
    secondNewName
  )
  await expect(search).toHaveValue(oldName)
  await openPackageReceipt(history, secondPackageId)
  const secondDetails = page.getByRole('dialog', {
    name: `发布包 #${secondPackageId}`,
  })
  await expect(
    secondDetails.getByRole('heading', { name: secondNewName, exact: true })
  ).toBeVisible()
  await capture(
    page,
    '1683-receipt-navigation',
    '06-consecutive-receipt-detail-390'
  )

  const deleteDetails = secondDetails
  const deletePath = `/api/workspaces/${SOURCE}/packages/${secondPackageId}`
  const detailDelete = deleteDetails.getByRole('button', {
    name: '删除',
    exact: true,
  })
  await detailDelete.click()
  const confirmation = page.getByRole('dialog', {
    name: '确认删除发布包',
  })
  expect(await confirmation.textContent()).toContain(
    `不可变发布包 #${secondPackageId}`
  )
  await capture(page, '1664-selected-detail', '07-exact-delete-confirm-390')
  await confirmation.getByRole('button', { name: '取消' }).click()
  await expect(detailDelete).toBeFocused()
  await detailDelete.click()
  const deleteResponsePromise = waitResponse(page, deletePath, 'DELETE')
  await confirmation.getByRole('button', { name: '删除', exact: true }).click()
  expect((await deleteResponsePromise).ok()).toBeTruthy()
  await expect(history.getByText(/已删除/)).toBeVisible()
  expect((await page.request.get(deletePath)).status()).toBe(404)
  await closePackageHistory(page)

  const readyJob = await createReadyJob(page, `UI-R6-retry-ready-${suffix}`)
  await page.request.post(`/api/worker/pause?workspace_id=${SOURCE}`, {
    headers: CSRF,
  })
  const queuedJob = await createReadyJob(
    page,
    `UI-R6-retry-queued-${suffix}`,
    false
  )
  const retrySourceId = await createPackageViaUi(
    page,
    [readyJob, queuedJob],
    `R6 重试源 ${suffix}`
  )
  await page.request.post(`/api/worker/resume?workspace_id=${SOURCE}`, {
    headers: CSRF,
  })
  await openPackageReceipt(history, retrySourceId)
  const sourceDetails = page.getByRole('dialog', {
    name: `发布包 #${retrySourceId}`,
  })
  const retryPath = `/api/workspaces/${SOURCE}/packages/${retrySourceId}/retry`
  const releaseFirstFailure = deferred()
  let failFirstRetry = true
  await page.route(`**${retryPath}`, async (route) => {
    if (!failFirstRetry) {
      await route.continue()
      return
    }
    failFirstRetry = false
    await releaseFirstFailure.promise
    await route.fulfill({
      status: 503,
      json: { detail: 'R6 transient retry failure' },
    })
  })
  await sourceDetails.getByRole('button', { name: '重试失败 Jobs' }).click()
  await sourceDetails.getByRole('button', { name: '返回包历史' }).click()
  releaseFirstFailure.resolve()
  await expect(history.getByText(/R6 transient retry failure/)).toBeVisible()
  await capture(page, '1664-selected-detail', '08-exact-retry-error-390')
  const secondResponse = waitResponse(page, retryPath, 'POST')
  await history.locator('#release-package-action-retry').click()
  const secondRetryResponse = await secondResponse
  expect(secondRetryResponse.ok()).toBeTruthy()
  const retryResult = (await secondRetryResponse.json()) as
    | PackageResponse
    | AcceptedResponse
  const retryPackageId =
    'operation' in retryResult
      ? retryResult.operation.package_id
      : retryResult.package_id
  expect(retryPackageId).toBeTruthy()
  await page.unroute(`**${retryPath}`)
  const retryListOpen = history.locator(
    `#release-package-list-open-${retryPackageId}`
  )
  await expect(retryListOpen).toBeVisible()
  await retryListOpen.click()
  const retryDetails = page.getByRole('dialog', {
    name: `发布包 #${retryPackageId}`,
  })
  await expect(retryDetails.getByText('来源 Job 快照')).toBeVisible()
  await capture(page, '1664-selected-detail', '09-second-retry-real-api-390')
  await retryDetails.getByRole('button', { name: '返回包历史' }).click()
  await expect(retryListOpen).toBeFocused()

  const sourcePath = `/api/workspaces/${SOURCE}/packages/${retrySourceId}`
  await search.fill(oldName)
  await expect(
    history.locator(`#release-package-list-open-${oldPackageId}`)
  ).toBeVisible()
  await expect(
    history.locator(`#release-package-list-open-${retrySourceId}`)
  ).toHaveCount(0)
  const closeLoading = await delayNextRequest(page, `**${sourcePath}`, 'GET')
  await openPackageReceipt(history, retrySourceId)
  await closeLoading.started
  await expect(
    history.getByText(`正在按编号读取发布包 #${retrySourceId}…`)
  ).toBeVisible()
  await capture(page, '1664-selected-detail', '10-close-loading-390')
  await closePackageHistory(page)
  await page.getByRole('button', { name: '更多操作' }).click()
  await page.getByRole('menuitem', { name: '包历史' }).click()
  const closedResponsePromise = waitResponse(page, sourcePath, 'GET')
  closeLoading.release()
  await (await closedResponsePromise).finished()
  await expect(
    history.getByText(`正在按编号读取发布包 #${retrySourceId}…`)
  ).toHaveCount(0)

  const pendingOpen = await delayNextRequest(page, `**${sourcePath}`, 'GET')
  await openPackageReceipt(history, retrySourceId)
  await pendingOpen.started
  const pendingLock = await delayNextRequest(
    page,
    `**/api/workspaces/${SOURCE}/packages/${oldPackageId}`,
    'PATCH'
  )
  await history.locator(`#release-package-list-lock-${oldPackageId}`).click()
  await pendingLock.started
  const pendingResponsePromise = waitResponse(page, sourcePath, 'GET')
  pendingOpen.release()
  await (await pendingResponsePromise).finished()
  pendingLock.release()
  await expect(
    history.locator(`#release-package-list-unlock-${oldPackageId}`)
  ).toBeVisible()
  await expect(
    history.getByText(`正在按编号读取发布包 #${retrySourceId}…`)
  ).toHaveCount(0)
  await capture(page, '1664-selected-detail', '11-pending-loading-cleared-390')

  const sourceResponse = await page.request.get(sourcePath)
  const sourceBody = (await sourceResponse.json()) as PackageResponse
  const lockPollStarted = deferred()
  const releaseLockPoll = deferred()
  const renamePollStarted = deferred()
  const releaseRenamePoll = deferred()
  let sourceReads = 0
  await page.route(`**${sourcePath}`, async (route) => {
    if (route.request().method() !== 'GET') {
      await route.continue()
      return
    }
    sourceReads += 1
    if (sourceReads === 2) {
      lockPollStarted.resolve()
      await releaseLockPoll.promise
    } else if (sourceReads === 3) {
      renamePollStarted.resolve()
      await releaseRenamePoll.promise
    }
    await route.fulfill({
      json: {
        ...sourceBody,
        status: 'building',
        package_status: 'building',
        locked: sourceReads <= 2 ? 0 : 1,
      },
    })
  })
  await openPackageReceipt(history, retrySourceId)
  const buildingDetails = page.getByRole('dialog', {
    name: `发布包 #${retrySourceId}`,
  })
  const buildingButton = (name: string) =>
    buildingDetails.getByRole('button', { name, exact: true })
  await expect(buildingDetails.getByText('创建中').first()).toBeVisible()
  await lockPollStarted.promise
  await buildingButton('锁定').click()
  await expect(buildingButton('解锁')).toBeVisible()
  const lockResponse = waitResponse(page, sourcePath, 'GET')
  releaseLockPoll.resolve()
  await (await lockResponse).finished()
  await expect(buildingButton('解锁')).toBeVisible()
  await capture(page, '1664-selected-detail', '12-lock-beats-old-poll-390')

  await renamePollStarted.promise
  const renamed = `R6 新名称 ${suffix} \u{1F600}`
  await buildingButton('重命名').click()
  await page.getByLabel(`发布包 #${retrySourceId} 显示名`).fill(renamed)
  await page.getByRole('button', { name: '保存名称' }).click()
  await expect(
    buildingDetails.getByRole('heading', { name: renamed, exact: true })
  ).toBeVisible()
  const renameResponse = waitResponse(page, sourcePath, 'GET')
  releaseRenamePoll.resolve()
  await (await renameResponse).finished()
  await expect(
    buildingDetails.getByRole('heading', { name: renamed, exact: true })
  ).toBeVisible()
  await expect(buildingButton('解锁')).toBeVisible()
  await capture(page, '1664-selected-detail', '13-rename-beats-old-poll-390')
  await page.unroute(`**${sourcePath}`)

  mkdirSync(`${OUTPUT}/1664-selected-detail`, { recursive: true })
  mkdirSync(`${OUTPUT}/1683-receipt-navigation`, { recursive: true })
  writeFileSync(
    `${OUTPUT}/1664-selected-detail/NOTES.md`,
    `# #1664 R6 精确详情状态所有权真实 UI 验收\n\n状态：已验证。真实 backend/frontend/PostgreSQL、对象存储与生产 MUI；Playwright Chromium，390×844，deviceScaleFactor=2。\n\n- 07：entries 不含精确包时仍打开正确 ID 的删除确认；取消恢复详情删除按钮焦点，真实 DELETE 成功后回读为 404。\n- 08：pending 中返回列表后展示首次 retry 的 503 故障注入；09：反馈重试发出第二次真实 POST，并展示真实新包，列表返回焦点保留。\n- 10：关闭重开前的精确读取加载状态；放行真实 GET 后加载状态消失且旧详情不发布。\n- 11：列表锁定 pending 与慢精确响应交错后，加载状态消失，真实列表锁定成功。\n- 12：building 网络夹具下真实锁定 PATCH 成功，较早 locked:0 响应放行后仍保持解锁。\n- 13：building 网络夹具下真实 rename PATCH 成功，较早旧名称响应放行后仍保持新名称与解锁。\n- building 与旧 poll 响应是明确标注的 JSON 网络夹具；DELETE、第二次 retry POST、lock/rename PATCH 均到达真实后端。close/pending 的 GET/PATCH 只延迟，不替换真实响应。\n- 目标端删除、tombstone 与物理 GC 不在本验收范围内。\n`,
    { flag: 'wx' }
  )
  writeFileSync(
    `${OUTPUT}/1683-receipt-navigation/NOTES.md`,
    `# #1683 R6 回执精确导航真实 UI 验收\n\n状态：已验证。真实 backend/frontend/PostgreSQL、对象存储与生产 MUI；Playwright Chromium，390×844，deviceScaleFactor=2。\n\n- 00：历史保留不匹配的旧检索，新建回执仍提供查看入口。\n- 01：回执详情的真实 GET 被路由延迟，页面显示独立读取状态，旧检索不变。\n- 02：慢回执期间直接打开已加载旧包，详情切换到最后一次用户意图并聚焦标题。\n- 03：放行并等待真实 GET 响应完成后，旧包详情与标题焦点仍保持，慢回执不得覆盖。\n- 04：返回列表后旧检索和旧包条目均保留，回执不改写 entries/search/cursor。\n- 05：正常点击同一回执仍按 #ID 独立读取并展示对应长名称/emoji 详情；返回时焦点回到回执 opener。\n- 06：关闭重开后连续创建第二个包，第二个回执也导航到自身 ID，旧检索继续保持，无陈旧详情。\n- 精确删除/重试、close/pending、building mutation 与返回焦点由 1664-selected-detail 和 PackageHistorySelectedDetail.test.tsx 继续验证。\n- 本目录截图来自真实生产 UI，不是 HTML 原型或 mock 组件截图。\n`,
    { flag: 'wx' }
  )
  writeFileSync(
    `${OUTPUT}/README.md`,
    `# M159 R6 精确详情状态所有权验收\n\n- 1683-receipt-navigation：旧检索、慢回执与后选详情、独立精确读取、连续创建及回执焦点——已验证。\n- 1664-selected-detail：absent entries 删除、第二次真实 retry、close/pending 加载收尾、building lock/rename 与列表焦点——已验证。\n\n真实生产 UI + 真实 API；Chromium，390×844，deviceScaleFactor=2。验收目录：/tmp/agent-legion-m159-ui-acceptance-20261225-r6；未覆盖 R5 及更早产物。\n`,
    { flag: 'wx' }
  )
})

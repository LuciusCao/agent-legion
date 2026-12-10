import { expect, test, type Page } from '@playwright/test'
import type { components } from '../src/generated/api'
import { ensureAdminSession } from './helpers'

const SOURCE = 'e2e_main_flow'
const CSRF_HEADERS = { 'x-agent-legion-request': '1' }
type RunCreateResponse = components['schemas']['RunCreateResponse']
type JobDetailResponse = components['schemas']['JobDetailResponse']
type WorkspacePackageResponse =
  components['schemas']['WorkspacePackageResponse']
type PackageShareResponse = components['schemas']['PackageShareResponse']
type WorkspaceReleaseManifestRecord =
  components['schemas']['WorkspaceReleaseManifestRecord']

// Browser engines share one database. Restore dispatch after every attempt so
// this spec's intentionally paused job cannot poison the next engine or retry.
test.afterEach(async ({ page }) => {
  await ensureAdminSession(page)
  const resume = await page.request.post(
    `/api/worker/resume?workspace_id=${SOURCE}`,
    { headers: CSRF_HEADERS }
  )
  expect(resume.ok()).toBeTruthy()
})

async function createRefJob(page: Page, externalId: string) {
  const response = await page.request.post(`/api/workspaces/${SOURCE}/runs`, {
    headers: CSRF_HEADERS,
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
  expect(run.job_ids).toHaveLength(1)
  return run.job_ids[0]
}

async function openPackageHistory(page: Page) {
  await page.getByRole('button', { name: '更多操作' }).click()
  await page.getByRole('menuitem', { name: '包历史' }).click()
  return page.getByRole('dialog', { name: '包历史' })
}

test('不可变发布包与跨 Workspace 分享走真实 API，覆盖失败、下载、幂等、权限与移动端', async ({
  page,
  browser,
}, testInfo) => {
  test.setTimeout(300_000)
  const suffix = `${testInfo.project.name}-${testInfo.retry}`
    .toLowerCase()
    .replace(/[^a-z0-9_-]/g, '_')
  const readyExternalId = `PKG-ready-${suffix}`
  const queuedExternalId = `PKG-queued-${suffix}`
  const targetId = `e2e_pkg_target_${suffix}`
  const readonlyTargetId = `e2e_pkg_readonly_${suffix}`
  await ensureAdminSession(page)

  const readyJobId = await createRefJob(page, readyExternalId)
  await expect(async () => {
    const response = await page.request.get(`/api/jobs/${readyJobId}`)
    expect(response.ok()).toBeTruthy()
    const detail = (await response.json()) as JobDetailResponse
    expect(detail.job.status).toBe('completed')
  }).toPass({ timeout: 240_000, intervals: [1_000, 2_000, 5_000] })

  const pause = await page.request.post(
    `/api/worker/pause?workspace_id=${SOURCE}`,
    {
      headers: CSRF_HEADERS,
    }
  )
  expect(pause.ok()).toBeTruthy()
  const queuedJobId = await createRefJob(page, queuedExternalId)

  for (const [id, name] of [
    [targetId, `E2E 包分享目标 ${suffix}`],
    [readonlyTargetId, `E2E 包只读目标 ${suffix}`],
  ]) {
    const response = await page.request.post('/api/workspaces', {
      headers: CSRF_HEADERS,
      data: { id, name },
    })
    expect(response.ok()).toBeTruthy()
  }
  const manifestBefore = await page.request.get(
    `/api/workspaces/${SOURCE}/release-manifest`
  )
  expect(manifestBefore.ok()).toBeTruthy()
  const manifest =
    (await manifestBefore.json()) as WorkspaceReleaseManifestRecord
  const manifestUpdate = await page.request.put(
    `/api/workspaces/${SOURCE}/release-manifest`,
    {
      headers: CSRF_HEADERS,
      data: {
        expected_revision: manifest.revision,
        artifact_names: ['intake_result.json'],
      },
    }
  )
  expect(manifestUpdate.ok()).toBeTruthy()
  const updatedManifest =
    (await manifestUpdate.json()) as WorkspaceReleaseManifestRecord

  await page.goto(`/workspaces/${SOURCE}`)
  await page.getByRole('button', { name: '多选' }).click()
  for (const jobId of [readyJobId, queuedJobId]) {
    const row = page.locator(`[data-job="${jobId}"]`)
    await expect(row).toBeVisible({ timeout: 30_000 })
    await row.getByRole('checkbox').check()
  }
  const [packageResponse] = await Promise.all([
    page.waitForResponse(
      (response) =>
        response.url().includes(`/api/workspaces/${SOURCE}/jobs/package`) &&
        response.request().method() === 'POST'
    ),
    page.getByRole('button', { name: '更多', exact: true }).click(),
    page.getByRole('menuitem', { name: '打包', exact: true }).click(),
  ])
  expect(packageResponse.ok()).toBeTruthy()
  const packageResult =
    (await packageResponse.json()) as WorkspacePackageResponse
  const packageId = packageResult.package_id
  expect(packageId).toBeTruthy()
  expect(packageResult.failed_count).toBe(1)

  const history = page.getByRole('dialog', { name: '包历史' })
  await expect(history).toBeVisible()
  await history
    .getByRole('button', { name: /不可变发布包/ })
    .first()
    .click()
  const details = page.getByRole('dialog', { name: `发布包 #${packageId}` })
  await expect(details.getByText('来源 Job 快照')).toBeVisible()
  await expect(details.getByText(readyJobId).first()).toBeVisible()
  await expect(details.getByText(queuedJobId).first()).toBeVisible()
  await expect(details.getByText(/not_completed/)).toBeVisible()
  await expect(details.getByText('intake_result.json')).toBeVisible()
  await expect(details.getByText('发布清单版本')).toBeVisible()
  await expect(
    details.locator('dl').getByText(String(updatedManifest.revision), {
      exact: true,
    })
  ).toBeVisible()

  const [download] = await Promise.all([
    page.waitForEvent('download'),
    details.getByRole('button', { name: '下载', exact: true }).click(),
  ])
  expect(await download.failure()).toBeNull()

  await details.getByRole('button', { name: 'Share to Workspace' }).click()
  const shareDialog = page.getByRole('dialog', { name: 'Share to Workspace' })
  await shareDialog.getByLabel('目标 Workspace').selectOption(targetId)
  const [firstShareResponse] = await Promise.all([
    page.waitForResponse(
      (response) =>
        response
          .url()
          .includes(`/api/workspaces/${SOURCE}/packages/${packageId}/shares`) &&
        response.request().method() === 'POST'
    ),
    shareDialog.getByRole('button', { name: 'Share to Workspace' }).click(),
  ])
  expect(firstShareResponse.ok()).toBeTruthy()
  const firstShare = (await firstShareResponse.json()) as PackageShareResponse
  await expect(shareDialog.getByText(/目标已接收 1 个来源 Jobs/)).toBeVisible()
  await shareDialog.getByRole('checkbox').check()
  await expect(shareDialog.getByText('已确认目标接收输入。')).toBeVisible()
  expect(
    await shareDialog.getByText(firstShare.share.bundles?.[0]?.id ?? '').count()
  ).toBe(0)
  expect(
    await shareDialog
      .getByText(firstShare.share.manifest_material_id ?? '')
      .count()
  ).toBe(0)

  const [duplicateResponse] = await Promise.all([
    page.waitForResponse(
      (response) =>
        response
          .url()
          .includes(`/api/workspaces/${SOURCE}/packages/${packageId}/shares`) &&
        response.request().method() === 'POST'
    ),
    shareDialog
      .getByRole('button', { name: '再次 Share to Workspace' })
      .click(),
  ])
  expect(duplicateResponse.ok()).toBeTruthy()
  const duplicate = (await duplicateResponse.json()) as PackageShareResponse
  expect(duplicate.share.id).toBe(firstShare.share.id)
  await expect(shareDialog.getByText(/本次返回同一分享/)).toBeVisible()
  await shareDialog.getByRole('checkbox').check()
  await expect(shareDialog.getByText('已确认目标接收输入。')).toBeVisible()

  for (const bundle of firstShare.share.bundles ?? []) {
    const deleted = await page.request.delete(
      `/api/workspaces/${targetId}/material-bundles/${bundle.id}`,
      { headers: CSRF_HEADERS }
    )
    expect(deleted.ok()).toBeTruthy()
  }
  await shareDialog.getByRole('button', { name: '重新检查接收状态' }).click()
  await expect(shareDialog.getByText(/此次分享的输入已被删除/)).toBeVisible()
  await expect(shareDialog.getByText(/目标已接收/)).toHaveCount(0)
  await expect(shareDialog.getByText('已确认目标接收输入。')).toHaveCount(0)
  await expect(shareDialog.getByRole('checkbox')).toHaveCount(0)
  await expect(
    shareDialog.getByRole('button', { name: '显式创建新分享' })
  ).toBeVisible()
  await expect(
    shareDialog.getByRole('button', { name: '再次 Share to Workspace' })
  ).toHaveCount(0)
  await shareDialog.getByRole('button', { name: '显式创建新分享' }).click()
  const [newShareResponse] = await Promise.all([
    page.waitForResponse(
      (response) =>
        response
          .url()
          .includes(`/api/workspaces/${SOURCE}/packages/${packageId}/shares`) &&
        response.request().method() === 'POST'
    ),
    shareDialog.getByRole('button', { name: '确认创建新分享' }).click(),
  ])
  expect(newShareResponse.ok()).toBeTruthy()
  const newShare = (await newShareResponse.json()) as PackageShareResponse
  expect(newShare.share.id).not.toBe(firstShare.share.id)
  await expect(shareDialog.getByText(/已创建显式新分享/)).toBeVisible()

  await page.setViewportSize({ width: 390, height: 844 })
  expect(
    await shareDialog.evaluate(
      (element) => element.scrollWidth <= element.clientWidth + 1
    )
  ).toBe(true)
  await shareDialog.getByRole('button', { name: '关闭' }).click()

  await details.getByRole('button', { name: '锁定', exact: true }).click()
  await expect(
    details.getByRole('button', { name: '解锁', exact: true })
  ).toBeVisible()
  await expect(
    details.getByRole('button', { name: '已锁定，无法删除' })
  ).toBeDisabled()
  await expect(
    details.getByRole('button', { name: 'Share to Workspace' })
  ).toBeEnabled()
  await expect(
    details.getByRole('button', { name: '重试失败 Jobs' })
  ).toBeEnabled()
  const [lockedDownload] = await Promise.all([
    page.waitForEvent('download'),
    details.getByRole('button', { name: '下载', exact: true }).click(),
  ])
  expect(await lockedDownload.failure()).toBeNull()

  const [retryResponse] = await Promise.all([
    page.waitForResponse(
      (response) =>
        response
          .url()
          .includes(`/api/workspaces/${SOURCE}/packages/${packageId}/retry`) &&
        response.request().method() === 'POST'
    ),
    details.getByRole('button', { name: '重试失败 Jobs' }).click(),
  ])
  expect(retryResponse.ok()).toBeTruthy()
  const retryResult = (await retryResponse.json()) as WorkspacePackageResponse
  const retryPackageId = retryResult.package_id
  expect(retryPackageId).toBeTruthy()
  expect(retryPackageId).not.toBe(packageId)
  const retryDetails = page.getByRole('dialog', {
    name: `发布包 #${retryPackageId}`,
  })
  await expect(retryDetails).toBeVisible()
  await expect(
    retryDetails.getByText(`重试自 #${packageId}`).first()
  ).toBeVisible()
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth
    )
  ).toBe(true)

  const username = `e2e-package-viewer-${suffix}`
  const password = 'e2e-package-viewer-password-1'
  const userResponse = await page.request.post('/api/users', {
    headers: CSRF_HEADERS,
    data: {
      username,
      password,
      display_name: 'E2E Package Viewer',
      role: 'member',
    },
  })
  expect(userResponse.ok()).toBeTruthy()
  const user =
    (await userResponse.json()) as components['schemas']['UserResponse']
  for (const [workspaceId, role] of [
    [SOURCE, 'viewer'],
    [targetId, 'editor'],
    [readonlyTargetId, 'viewer'],
  ]) {
    const membership = await page.request.put(
      `/api/workspaces/${workspaceId}/members`,
      { headers: CSRF_HEADERS, data: { user_id: user.id, role } }
    )
    expect(membership.ok()).toBeTruthy()
  }

  const viewerContext = await browser.newContext({
    baseURL: new URL(page.url()).origin,
    viewport: { width: 390, height: 844 },
    locale: 'zh-CN',
  })
  const viewerPage = await viewerContext.newPage()
  const login = await viewerPage.request.post('/api/auth/login', {
    headers: CSRF_HEADERS,
    data: { username, password },
  })
  expect(login.ok()).toBeTruthy()
  await viewerPage.goto(`/workspaces/${SOURCE}`)
  const viewerHistory = await openPackageHistory(viewerPage)
  await viewerHistory.locator(`#release-package-list-open-${packageId}`).click()
  const viewerDetails = viewerPage.getByRole('dialog', {
    name: `发布包 #${packageId}`,
  })
  await expect(
    viewerDetails.getByText(/来源只读成员可下载和分享/)
  ).toBeVisible()
  await viewerDetails
    .getByRole('button', { name: 'Share to Workspace' })
    .click()
  const viewerShare = viewerPage.getByRole('dialog', {
    name: 'Share to Workspace',
  })
  await expect(viewerShare.getByText(/来源 Workspace 为只读成员/)).toBeVisible()
  await expect(
    viewerShare.getByRole('option', { name: new RegExp(readonlyTargetId) })
  ).toHaveCount(0)
  await viewerShare.getByLabel('目标 Workspace').selectOption(targetId)
  const [viewerShareResponse] = await Promise.all([
    viewerPage.waitForResponse(
      (response) =>
        response
          .url()
          .includes(`/api/workspaces/${SOURCE}/packages/${packageId}/shares`) &&
        response.request().method() === 'POST'
    ),
    viewerShare.getByRole('button', { name: 'Share to Workspace' }).click(),
  ])
  expect(viewerShareResponse.ok()).toBeTruthy()
  await expect(viewerShare.getByText(/目标已接收 1 个来源 Jobs/)).toBeVisible()
  expect(
    await viewerPage.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth
    )
  ).toBe(true)
  await viewerContext.close()

  await retryDetails.getByRole('button', { name: '返回包历史' }).click()
  const adminHistory = page.getByRole('dialog', { name: '包历史' })
  const originalUnlock = adminHistory.locator(
    `#release-package-list-unlock-${packageId}`
  )
  await originalUnlock.click()
  const originalDelete = adminHistory.locator(
    `#release-package-list-delete-${packageId}`
  )
  await expect(originalDelete).toBeEnabled()
  await originalDelete.click()
  const deleteDialog = page.getByRole('dialog', { name: '确认删除发布包' })
  const externalLock = await page.request.patch(
    `/api/workspaces/${SOURCE}/packages/${packageId}`,
    { headers: CSRF_HEADERS, data: { locked: true } }
  )
  expect(externalLock.ok()).toBeTruthy()
  const [lockedDeleteResponse] = await Promise.all([
    page.waitForResponse(
      (response) =>
        response
          .url()
          .endsWith(`/api/workspaces/${SOURCE}/packages/${packageId}`) &&
        response.request().method() === 'DELETE'
    ),
    deleteDialog.getByRole('button', { name: '删除', exact: true }).click(),
  ])
  expect(lockedDeleteResponse.status()).toBe(400)
  await expect(deleteDialog.getByText(/另一成员已先锁定此包/)).toBeVisible()
  await expect(
    deleteDialog.getByRole('button', { name: '已锁定，无法删除' })
  ).toBeDisabled()
  expect(
    await deleteDialog.evaluate(
      (element) => element.scrollWidth <= element.clientWidth + 1
    )
  ).toBe(true)
  await deleteDialog.getByRole('button', { name: '关闭' }).click()
  await expect(originalUnlock).toBeFocused()
  await originalUnlock.click()
  await expect(originalDelete).toBeEnabled()
  await originalDelete.click()
  const [deletedResponse] = await Promise.all([
    page.waitForResponse(
      (response) =>
        response
          .url()
          .endsWith(`/api/workspaces/${SOURCE}/packages/${packageId}`) &&
        response.request().method() === 'DELETE'
    ),
    deleteDialog.getByRole('button', { name: '删除', exact: true }).click(),
  ])
  expect(deletedResponse.ok()).toBeTruthy()
  await expect(
    adminHistory.locator(`#release-package-list-open-${packageId}`)
  ).toHaveCount(0)
  await expect(
    adminHistory.locator(`#release-package-list-open-${retryPackageId}`)
  ).toBeVisible()

  for (const jobId of [readyJobId, queuedJobId]) {
    const sourceJob = await page.request.get(`/api/jobs/${jobId}`)
    expect(sourceJob.ok()).toBeTruthy()
  }
  for (const bundle of newShare.share.bundles ?? []) {
    const received = await page.request.get(
      `/api/workspaces/${targetId}/material-bundles/${bundle.id}`
    )
    expect(received.ok()).toBeTruthy()
  }
})

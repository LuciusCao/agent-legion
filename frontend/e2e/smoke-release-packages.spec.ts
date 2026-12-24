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
type JobBatchOperationAcceptedResponse =
  components['schemas']['JobBatchOperationAcceptedResponse']
type PackageShareTargetsResponse =
  components['schemas']['PackageShareTargetsResponse']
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
  test.setTimeout(600_000)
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
  await page.getByRole('button', { name: '更多', exact: true }).click()
  await page.getByRole('menuitem', { name: '打包', exact: true }).click()
  const initialName = `E2E 初始长名称 ${suffix} 课程\u{1F600} 含教师课堂演示、学生分步练习与多语言字幕的完整不可变归档`
  const createDialog = page.getByRole('dialog', { name: '批量打包' })
  await createDialog.getByLabel('批次名（可选）').fill(initialName)
  const [packageResponse] = await Promise.all([
    page.waitForResponse(
      (response) =>
        response.url().includes(`/api/workspaces/${SOURCE}/jobs/package`) &&
        response.request().method() === 'POST'
    ),
    createDialog.getByRole('button', { name: '创建发布包' }).click(),
  ])
  expect(packageResponse.ok()).toBeTruthy()
  const packageResult = (await packageResponse.json()) as
    | WorkspacePackageResponse
    | JobBatchOperationAcceptedResponse
  const accepted = 'operation' in packageResult
  const packageId = accepted
    ? packageResult.operation.package_id
    : packageResult.package_id
  expect(packageId).toBeTruthy()
  if (accepted) expect(packageResult.operation.package_id).toBe(packageId)
  else expect(packageResult.failed_count).toBe(1)

  const history = page.getByRole('dialog', { name: '包历史' })
  await expect(history).toBeVisible()
  await expect(
    history.getByText(new RegExp(`发布包 #${packageId} (已创建|创建已受理)`))
  ).toBeVisible()
  const search = history.getByLabel('按发布包编号或批次名检索')
  await search.fill(`#${packageId}`)
  await expect(
    history.locator(`#release-package-list-open-${packageId}`)
  ).toBeVisible()
  await expect(
    history.getByRole('button', { name: `复制发布包编号 #${packageId}` }).last()
  ).toBeVisible()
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

  const renamedName = `E2E 改名后 ${suffix} \u{1F600}`
  await details.getByRole('button', { name: '重命名', exact: true }).click()
  const renameDialog = page.getByRole('dialog', {
    name: `重命名发布包 #${packageId}`,
  })
  await renameDialog.getByLabel(`发布包 #${packageId} 显示名`).fill(renamedName)
  await renameDialog.getByRole('button', { name: '保存名称' }).click()
  await expect(
    details.getByRole('heading', { name: renamedName, exact: true })
  ).toBeVisible()
  await details.getByRole('button', { name: '返回包历史' }).click()
  await search.fill(initialName)
  await expect(history.getByText(/没有匹配的发布包/)).toBeVisible()
  await search.fill(renamedName)
  await history.locator(`#release-package-list-open-${packageId}`).click()
  await expect(
    details.getByRole('heading', { name: renamedName, exact: true })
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

  const targetsBeforeRename = (await (
    await page.request.get(
      `/api/workspaces/${SOURCE}/packages/${packageId}/share-targets`
    )
  ).json()) as PackageShareTargetsResponse
  const targetBeforeRename = targetsBeforeRename.targets.find(
    (target) => target.target_workspace_id === targetId
  )
  expect(targetBeforeRename).toBeTruthy()
  const finalName = `E2E Share 前再次改名 ${suffix}`
  await details.getByRole('button', { name: '重命名', exact: true }).click()
  await page.getByLabel(`发布包 #${packageId} 显示名`).fill(finalName)
  await page.getByRole('button', { name: '保存名称' }).click()
  await expect(history.getByText(/没有匹配的发布包/)).toBeVisible()
  await search.fill(`#${packageId}`)
  await expect(
    details.getByRole('heading', { name: finalName, exact: true })
  ).toBeVisible()
  const targetsAfterRename = (await (
    await page.request.get(
      `/api/workspaces/${SOURCE}/packages/${packageId}/share-targets`
    )
  ).json()) as PackageShareTargetsResponse
  const targetAfterRename = targetsAfterRename.targets.find(
    (target) => target.target_workspace_id === targetId
  )
  expect(targetAfterRename?.generation).toBe(targetBeforeRename?.generation)
  expect(targetAfterRename?.package_manifest_hash).toBe(
    targetBeforeRename?.package_manifest_hash
  )

  await page.setViewportSize({ width: 1440, height: 900 })
  const shareTargetRow = page.locator('tr').filter({ hasText: targetId })
  await expect(shareTargetRow).toBeVisible()
  const revokeEntry = shareTargetRow.getByRole('button', {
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
  let revokeCreateCount = 0
  page.on('response', (response) => {
    if (
      response
        .url()
        .includes(
          `/api/workspaces/${SOURCE}/packages/${packageId}/share-targets/${targetId}/revoke-operations`
        ) &&
      response.request().method() === 'POST'
    ) {
      revokeCreateCount += 1
    }
  })
  const [revokeOperationResponse] = await Promise.all([
    page.waitForResponse(
      (response) =>
        response
          .url()
          .includes(
            `/api/workspaces/${SOURCE}/packages/${packageId}/share-targets/${targetId}/revoke-operations`
          ) && response.request().method() === 'POST'
    ),
    shareTargetRow.getByRole('button', { name: '撤回', exact: true }).click(),
  ])
  expect(revokeOperationResponse.ok()).toBeTruthy()
  const revokeDialog = page.getByRole('dialog', { name: '确认撤回分享' })
  await expect(
    revokeDialog.getByRole('button', { name: '撤回分享' })
  ).toBeEnabled()
  await expect(revokeDialog.getByRole('button', { name: '关闭' })).toBeFocused()
  expect(
    await revokeDialog.evaluate((element) =>
      Math.round(element.getBoundingClientRect().width)
    )
  ).toBe(600)
  await page.keyboard.press('Tab')
  expect(
    await revokeDialog.evaluate((element) =>
      element.contains(document.activeElement)
    )
  ).toBe(true)
  await page.keyboard.press('Shift+Tab')
  await expect(revokeDialog.getByRole('button', { name: '关闭' })).toBeFocused()
  await page.setViewportSize({ width: 390, height: 844 })
  await expect(revokeDialog).toHaveCSS('width', '390px')
  expect(
    await revokeDialog.evaluate((element) => ({
      width: Math.round(element.getBoundingClientRect().width),
      height: Math.round(element.getBoundingClientRect().height),
      overflow: element.scrollWidth > element.clientWidth + 1,
    }))
  ).toEqual({ width: 390, height: 844, overflow: false })
  expect(
    await revokeDialog
      .getByRole('button', { name: '撤回分享' })
      .evaluate((element) => element.getBoundingClientRect().height)
  ).toBeGreaterThanOrEqual(44)
  const preparedGeneration = targetAfterRename?.generation
  expect(preparedGeneration).toBeTruthy()
  const externalOperationResponse = await page.request.post(
    `/api/workspaces/${SOURCE}/packages/${packageId}/share-targets/${targetId}/revoke-operations`,
    {
      headers: CSRF_HEADERS,
      data: {
        expected_generation: preparedGeneration,
        idempotency_key: `e2e-conflict-revoke-${suffix}`,
        ttl_seconds: 300,
      },
    }
  )
  expect(externalOperationResponse.ok()).toBeTruthy()
  const externalOperation =
    (await externalOperationResponse.json()) as components['schemas']['PackageShareLifecycleOperationResponse']
  const externalConfirmResponse = await page.request.post(
    `/api/workspaces/${SOURCE}/packages/${packageId}/share-target-operations/${externalOperation.operation.id}/confirm`,
    {
      headers: CSRF_HEADERS,
      data: {
        expected_payload_hash: externalOperation.operation.payload_hash,
        expected_version: externalOperation.operation.version,
        confirmation_key: `e2e-conflict-confirm-${suffix}`,
      },
    }
  )
  expect(externalConfirmResponse.ok()).toBeTruthy()
  const conflictedGeneration = (preparedGeneration ?? 0) + 1
  const [revokeConflictResponse] = await Promise.all([
    page.waitForResponse(
      (response) =>
        response.url().includes('/share-target-operations/') &&
        response.url().endsWith('/confirm') &&
        response.request().method() === 'POST'
    ),
    revokeDialog.getByRole('button', { name: '撤回分享' }).click(),
  ])
  expect(revokeConflictResponse.status()).toBe(409)
  await expect(revokeDialog.getByText(/目标代次或操作状态已变化/)).toBeVisible()
  await expect(
    shareTargetRow.getByText(`generation ${conflictedGeneration}`, {
      exact: false,
    })
  ).toBeVisible()
  await expect(
    revokeDialog
      .locator('dl > div')
      .filter({ hasText: '当前授权代次' })
      .getByText(String(conflictedGeneration), { exact: true })
  ).toBeVisible()
  expect(revokeCreateCount).toBe(1)
  await expect(
    revokeDialog.getByRole('button', { name: '恢复并继续确认' })
  ).toBeDisabled()

  const [repreparedRevokeResponse] = await Promise.all([
    page.waitForResponse(
      (response) =>
        response
          .url()
          .includes(
            `/api/workspaces/${SOURCE}/packages/${packageId}/share-targets/${targetId}/revoke-operations`
          ) && response.request().method() === 'POST'
    ),
    revokeDialog.getByRole('button', { name: '重新准备' }).click(),
  ])
  expect(repreparedRevokeResponse.ok()).toBeTruthy()
  expect(revokeCreateCount).toBe(2)
  await expect(
    revokeDialog.getByRole('button', { name: '撤回分享' })
  ).toBeEnabled()
  const [revokeConfirmResponse] = await Promise.all([
    page.waitForResponse(
      (response) =>
        response.url().includes('/share-target-operations/') &&
        response.url().endsWith('/confirm') &&
        response.request().method() === 'POST'
    ),
    revokeDialog.getByRole('button', { name: '撤回分享' }).click(),
  ])
  expect(revokeConfirmResponse.ok()).toBeTruthy()
  await expect(
    shareTargetRow.getByText('已撤回', { exact: true })
  ).toBeVisible()
  await expect(
    details.getByText(/历史 Replay 与 lineage 保持不变/)
  ).toBeVisible()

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
  const retryResult = (await retryResponse.json()) as
    | WorkspacePackageResponse
    | JobBatchOperationAcceptedResponse
  const retryPackageId =
    'operation' in retryResult
      ? retryResult.operation.package_id
      : retryResult.package_id
  expect(retryPackageId).toBeTruthy()
  if (process.env.AGENT_LEGION_BATCH_OPS_ASYNC_THRESHOLD === '0') {
    expect(retryResponse.status()).toBe(202)
    expect('operation' in retryResult).toBe(true)
  }
  if ('operation' in retryResult) {
    expect(retryResult.operation.package_id).toBe(retryPackageId)
  }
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
  await expect(
    viewerDetails.getByRole('heading', { name: '共享目标' })
  ).toBeVisible()
  await expect(
    viewerDetails.getByRole('button', { name: '重命名', exact: true })
  ).toHaveCount(0)
  await expect(
    viewerDetails.getByRole('button', { name: '撤回', exact: true })
  ).toHaveCount(0)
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
  const viewerTargets = (await (
    await viewerPage.request.get(
      `/api/workspaces/${SOURCE}/packages/${packageId}/share-targets`
    )
  ).json()) as PackageShareTargetsResponse
  const viewerTarget = viewerTargets.targets.find(
    (target) => target.target_workspace_id === targetId
  )
  const forbiddenRevoke = await viewerPage.request.post(
    `/api/workspaces/${SOURCE}/packages/${packageId}/share-targets/${targetId}/revoke-operations`,
    {
      headers: CSRF_HEADERS,
      data: {
        expected_generation: viewerTarget?.generation,
        idempotency_key: `e2e-viewer-revoke-${suffix}`,
        ttl_seconds: 300,
      },
    }
  )
  expect(forbiddenRevoke.status()).toBe(403)
  const removedMembership = await page.request.delete(
    `/api/workspaces/${SOURCE}/members/${user.id}`,
    { headers: CSRF_HEADERS }
  )
  expect(removedMembership.ok()).toBeTruthy()
  const revokedShare = await viewerPage.request.post(
    `/api/workspaces/${SOURCE}/packages/${packageId}/shares`,
    {
      headers: CSRF_HEADERS,
      data: {
        target_workspace_id: targetId,
        idempotency_key: `e2e-revoked-share-${suffix}`,
      },
    }
  )
  expect(revokedShare.status()).toBe(404)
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

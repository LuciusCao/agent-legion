import { expect, test, type Page } from '@playwright/test'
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
type Manifest = components['schemas']['WorkspaceReleaseManifestRecord']

test.use({
  viewport: { width: 390, height: 844 },
  deviceScaleFactor: 2,
  locale: 'zh-CN',
})
test.skip(!OUTPUT, '仅在 UI_ACCEPTANCE_DIR 指定的真实 UI 验收运行中启用')
test.setTimeout(300_000)
test.afterEach(async ({ page }) => {
  await ensureAdminSession(page)
  await page.request.post(`/api/worker/resume?workspace_id=${SOURCE}`, {
    headers: CSRF,
  })
})

async function createReadyJob(page: Page, externalId: string) {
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
  await expect(async () => {
    const detail = (await (
      await page.request.get(`/api/jobs/${jobId}`)
    ).json()) as JobDetailResponse
    expect(detail.job.status).toBe('completed')
  }).toPass({ timeout: 240_000, intervals: [1_000, 2_000, 5_000] })
  return jobId
}

async function createPackageViaUi(page: Page, jobId: string, name: string) {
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
  await page.locator(`[data-job="${jobId}"]`).getByRole('checkbox').check()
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

async function capture(page: Page, filename: string) {
  const directory = `${OUTPUT}/1664-selected-detail`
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

function waitResponse(page: Page, path: string, method: string) {
  return page.waitForResponse(
    (response) =>
      response.url().includes(path) && response.request().method() === method
  )
}

test('M159 R8 终态精确刷新与删除关闭 404', async ({ page }, testInfo) => {
  if (existsSync(OUTPUT) && readdirSync(OUTPUT).length > 0) {
    throw new Error(
      `Refusing to reuse non-empty acceptance directory ${OUTPUT}`
    )
  }
  const suffix = `${testInfo.project.name}-${testInfo.retry}`.replace(
    /[^a-z0-9_-]/gi,
    '_'
  )
  await ensureAdminSession(page)
  const oldJob = await createReadyJob(page, `UI-R8-old-${suffix}`)
  const exactJob = await createReadyJob(page, `UI-R8-exact-${suffix}`)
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

  await page.goto(`/workspaces/${SOURCE}`)
  const oldName = `R8 旧列表 ${suffix}`
  const oldPackageId = await createPackageViaUi(page, oldJob, oldName)
  const createdHistory = page.getByRole('dialog', { name: '包历史' })
  await createdHistory
    .getByRole('button', { name: '关闭', exact: true })
    .click()
  await expect(createdHistory).toHaveCount(0)
  const exactPackageId = await createPackageViaUi(
    page,
    exactJob,
    `R8 精确包 ${suffix}`
  )
  const history = page.getByRole('dialog', { name: '包历史' })
  const search = history.getByLabel('按发布包编号或批次名检索')
  const filteredResponse = waitResponse(
    page,
    `/api/workspaces/${SOURCE}/packages?q=`,
    'GET'
  )
  await search.fill(oldName)
  await (await filteredResponse).finished()
  await expect(
    history.locator(`#release-package-list-open-${oldPackageId}`)
  ).toBeVisible()

  const sourcePath = `/api/workspaces/${SOURCE}/packages/${exactPackageId}`
  await page.request.patch(sourcePath, {
    headers: CSRF,
    data: { locked: true },
  })
  await history
    .getByRole('button', { name: `查看发布包 #${exactPackageId}` })
    .click()
  const details = page.getByRole('dialog', {
    name: `发布包 #${exactPackageId}`,
  })
  const remoteName = `R8 远端新名称 ${suffix} \u{1F600}`
  await page.request.patch(sourcePath, {
    headers: CSRF,
    data: { name: remoteName, locked: false },
  })
  const remoteRefresh = waitResponse(page, sourcePath, 'GET')
  await page.getByRole('button', { name: '刷新', exact: true }).click()
  await (await remoteRefresh).finished()
  await expect(
    details.getByRole('heading', { name: remoteName, exact: true })
  ).toBeVisible()
  await expect(
    details.getByRole('button', { name: '删除', exact: true })
  ).toBeEnabled()
  await capture(page, '01-terminal-remote-refresh-390')

  const sourceBody = (await (
    await page.request.get(sourcePath)
  ).json()) as PackageResponse
  const newerName = `R8 新刷新 ${suffix} \u{1F600}`
  const olderStarted = deferred()
  const olderPoll = deferred()
  const newerStarted = deferred()
  const newerPoll = deferred()
  let sourceReads = 0
  await page.route(`**${sourcePath}`, async (route) => {
    if (route.request().method() !== 'GET') {
      await route.continue()
      return
    }
    const read = ++sourceReads
    if (read === 1) {
      olderStarted.resolve()
      await olderPoll.promise
    } else if (read === 2) {
      newerStarted.resolve()
      await newerPoll.promise
    }
    await route.fulfill({
      json: {
        ...sourceBody,
        name: read === 2 ? newerName : `R8 旧刷新 ${suffix}`,
        locked: read === 2 ? 1 : 0,
      },
    })
  })
  await page.getByRole('button', { name: '刷新', exact: true }).click()
  await page.getByRole('button', { name: '刷新', exact: true }).click()
  await Promise.all([olderStarted.promise, newerStarted.promise])
  const newerResponse = waitResponse(page, sourcePath, 'GET')
  newerPoll.resolve()
  await (await newerResponse).finished()
  await expect(
    details.getByRole('heading', { name: newerName, exact: true })
  ).toBeVisible()
  await expect(
    details.getByRole('button', { name: '解锁', exact: true })
  ).toBeVisible()

  const olderResponse = waitResponse(page, sourcePath, 'GET')
  olderPoll.resolve()
  await (await olderResponse).finished()
  await expect(
    details.getByRole('heading', { name: newerName, exact: true })
  ).toBeVisible()
  await expect(
    details.getByRole('button', { name: '解锁', exact: true })
  ).toBeVisible()
  await capture(page, '02-terminal-latest-refresh-390')
  await page.unroute(`**${sourcePath}`)

  await details.getByRole('button', { name: '返回包历史' }).click()
  const oldPath = `/api/workspaces/${SOURCE}/packages/${oldPackageId}`
  const oldBody = (await (
    await page.request.get(oldPath)
  ).json()) as PackageResponse
  await page.route(`**${oldPath}`, async (route) => {
    if (route.request().method() !== 'GET') {
      await route.continue()
      return
    }
    await route.fulfill({
      json: { ...oldBody, status: 'building', package_status: 'building' },
    })
  })
  const buildingResponse = waitResponse(page, oldPath, 'GET')
  await page.getByRole('button', { name: '刷新', exact: true }).click()
  await (await buildingResponse).finished()
  await history.locator(`#release-package-list-open-${oldPackageId}`).click()
  const oldDetails = page.getByRole('dialog', {
    name: `发布包 #${oldPackageId}`,
  })
  await oldDetails.getByRole('button', { name: '删除', exact: true }).click()
  const confirmation = page.getByRole('dialog', { name: '确认删除发布包' })
  await expect(confirmation).toBeVisible()
  await page.unroute(`**${oldPath}`)
  const removedResponse = waitResponse(
    page,
    `/api/workspaces/${SOURCE}/packages`,
    'GET'
  )
  await page.request.delete(oldPath, { headers: CSRF })
  await (await removedResponse).finished()
  await confirmation.getByRole('button', { name: '取消' }).click()
  await expect(confirmation).toHaveCount(0)
  await expect(page.locator('#package-history-title')).toBeFocused()
  await capture(page, '03-delete-close-404-390')

  mkdirSync(`${OUTPUT}/1664-selected-detail`, { recursive: true })
  writeFileSync(
    `${OUTPUT}/1664-selected-detail/NOTES.md`,
    `# #1664 R8 终态精确刷新与关闭 404 真实 UI 验收\n\n状态：已验证。真实 backend/frontend/PostgreSQL、对象存储与生产 MUI；Playwright Chromium，390×844，deviceScaleFactor=2。\n\n- 01：真实 PATCH 先锁定，再由另一请求 rename 并解锁，显式刷新后新名称与删除权限恢复，旧锁定详情未伪装成新鲜。\n- 02：终态 A/B 手动刷新乱序，B 先返回新名称与 locked:1，A 后返回旧名称与 locked:0，最终仍保持 B。\n- 03：真实 DELETE 后由轮询移除 entries，取消关闭不依赖目标读取成功，模态退出且历史标题获得焦点。\n- A/B 刷新使用明确标注的 JSON 网络夹具；rename/unlock PATCH、DELETE 与轮询均使用真实后端。\n- R7 与其他边界证据继续保留，目标端删除、tombstone 与物理 GC 不在本验收范围内。\n`,
    { flag: 'wx' }
  )
  writeFileSync(
    `${OUTPUT}/README.md`,
    `# M159 R8 终态精确刷新与关闭 404 验收\n\n- 01：远端 rename/unlock 后显式刷新，名称与删除权限正确更新。\n- 02：终态手动 A/B 刷新只提交 latest-poll，旧名称与旧 locked:0 不得回滚。\n- 03：真实 DELETE 后取消关闭，模态退出并恢复历史标题焦点。\n\n真实生产 UI + 真实 API；Chromium，390×844，deviceScaleFactor=2。验收目录：${OUTPUT}；未覆盖 R7 及更早产物。\n`,
    { flag: 'wx' }
  )
})

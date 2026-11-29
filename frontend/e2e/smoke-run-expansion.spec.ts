import { expect, test, type Page } from '@playwright/test'
import { existsSync } from 'node:fs'
import type { components } from '../src/generated/api'
import { ensureAdminSession } from './helpers'
import {
  createTextJob,
  listRunJobs,
  publishExampleWorkflow,
  readJsonArtifact,
  resumeWorkspace,
  waitForJobStatus,
} from './runExpansionHelpers'

const CSRF_HEADERS = { 'x-agent-legion-request': '1' }
type WorkspacePackageResponse =
  components['schemas']['WorkspacePackageResponse']
type PackageShareResponse = components['schemas']['PackageShareResponse']
type RunAcceptedResponse = components['schemas']['RunAcceptedResponse']
type JobInputSourcesResponse = components['schemas']['JobInputSourcesResponse']
type WorkspaceReleaseManifestRecord =
  components['schemas']['WorkspaceReleaseManifestRecord']

test.use({
  viewport: { width: 1440, height: 900 },
  deviceScaleFactor: 2,
  locale: 'zh-CN',
})

async function capture(page: Page, filename: string, selector?: string) {
  const output = process.env.UI_ACCEPTANCE_DIR
  if (!output) return
  const path = `${output}/1565-run-expansion/${filename}.png`
  if (process.env.UI_ACCEPTANCE_ONLY_NEW === '1' && existsSync(path)) return
  if (selector) {
    await page.locator(selector).screenshot({ path, animations: 'disabled' })
    return
  }
  await page.screenshot({ path, fullPage: true, animations: 'disabled' })
}

async function inputSources(
  page: Page,
  workspaceId: string,
  jobId: string
): Promise<JobInputSourcesResponse> {
  const response = await page.request.get(
    `/api/workspaces/${workspaceId}/jobs/${jobId}/input-sources`
  )
  expect(response.ok()).toBeTruthy()
  return (await response.json()) as JobInputSourcesResponse
}

test('两个源 Jobs 展开为六个目标 Jobs，冻结 hash、params、来源与权限', async ({
  page,
  browser,
}, testInfo) => {
  test.setTimeout(300_000)
  const suffix = `${testInfo.project.name}-${testInfo.retry}`
    .toLowerCase()
    .replace(/[^a-z0-9_-]/g, '_')
  const sourceId = `e2e_handoff_source_${suffix}`
  const targetId = `e2e_handoff_target_${suffix}`
  await ensureAdminSession(page)
  for (const [id, name] of [
    [sourceId, `E2E 交接来源 ${suffix}`],
    [targetId, `E2E 交接目标 ${suffix}`],
  ]) {
    const response = await page.request.post('/api/workspaces', {
      headers: CSRF_HEADERS,
      data: { id, name },
    })
    expect(response.ok()).toBeTruthy()
  }
  await publishExampleWorkflow(page, sourceId, 'source')
  await publishExampleWorkflow(page, targetId, 'target')
  await resumeWorkspace(page, sourceId)
  await resumeWorkspace(page, targetId)

  const sourceJobs = [
    await createTextJob(page, sourceId, 'alpha.txt', 'Alpha source bytes\n'),
    await createTextJob(page, sourceId, 'beta.txt', 'Beta source bytes\n'),
  ]
  await Promise.all(sourceJobs.map((jobId) => waitForJobStatus(page, jobId)))
  const manifestBefore = await page.request.get(
    `/api/workspaces/${sourceId}/release-manifest`
  )
  expect(manifestBefore.ok()).toBeTruthy()
  const manifest =
    (await manifestBefore.json()) as WorkspaceReleaseManifestRecord
  const manifestUpdate = await page.request.put(
    `/api/workspaces/${sourceId}/release-manifest`,
    {
      headers: CSRF_HEADERS,
      data: {
        expected_revision: manifest.revision,
        artifact_names: ['source_result.json'],
      },
    }
  )
  expect(manifestUpdate.ok()).toBeTruthy()

  await page.goto(`/workspaces/${sourceId}`)
  await page.getByRole('button', { name: '多选' }).click()
  for (const jobId of sourceJobs) {
    const row = page.locator(`[data-job="${jobId}"]`)
    await expect(row).toBeVisible({ timeout: 30_000 })
    await row.getByRole('checkbox').check()
  }
  const [packageResponse] = await Promise.all([
    page.waitForResponse(
      (response) =>
        response.url().includes(`/api/workspaces/${sourceId}/jobs/package`) &&
        response.request().method() === 'POST'
    ),
    page.getByRole('button', { name: '打包', exact: true }).click(),
  ])
  expect(packageResponse.ok()).toBeTruthy()
  const packageResult =
    (await packageResponse.json()) as WorkspacePackageResponse
  const packageId = packageResult.package_id
  const history = page.getByRole('dialog', { name: '包历史' })
  await history
    .getByRole('button', { name: /不可变发布包/ })
    .first()
    .click()
  const details = page.getByRole('dialog', { name: `发布包 #${packageId}` })
  await details.getByRole('button', { name: 'Share to Workspace' }).click()
  const shareDialog = page.getByRole('dialog', { name: 'Share to Workspace' })
  await shareDialog.getByLabel('目标 Workspace').selectOption(targetId)
  const [shareResponse] = await Promise.all([
    page.waitForResponse(
      (response) =>
        response
          .url()
          .includes(
            `/api/workspaces/${sourceId}/packages/${packageId}/shares`
          ) && response.request().method() === 'POST'
    ),
    shareDialog.getByRole('button', { name: 'Share to Workspace' }).click(),
  ])
  expect(shareResponse.ok()).toBeTruthy()
  const firstShare = (await shareResponse.json()) as PackageShareResponse
  await expect(shareDialog.getByText(/目标已接收 2 个来源 Jobs/)).toBeVisible()
  for (const bundle of firstShare.share.bundles ?? []) {
    const bundleResponse = await page.request.get(
      `/api/workspaces/${targetId}/material-bundles/${bundle.id}`
    )
    expect(bundleResponse.ok()).toBeTruthy()
    const received =
      (await bundleResponse.json()) as components['schemas']['MaterialBundleResponse']
    expect(received.bundle.members?.map((member) => member.path)).toEqual([
      'source_result.json',
    ])
  }
  await shareDialog.getByRole('checkbox').check()
  const [duplicateResponse] = await Promise.all([
    page.waitForResponse(
      (response) =>
        response
          .url()
          .includes(
            `/api/workspaces/${sourceId}/packages/${packageId}/shares`
          ) && response.request().method() === 'POST'
    ),
    shareDialog
      .getByRole('button', { name: '再次 Share to Workspace' })
      .click(),
  ])
  const duplicate = (await duplicateResponse.json()) as PackageShareResponse
  expect(duplicate.share.id).toBe(firstShare.share.id)
  await expect(shareDialog.getByText(/本次返回同一分享/)).toBeVisible()
  await capture(page, '00-package-share-desktop')

  await page.goto(`/workspaces/${targetId}`)
  await page.getByRole('button', { name: '添加', exact: true }).click()
  const runDialog = page.getByRole('dialog', { name: '创建运行' })
  await expect(
    runDialog.getByRole('radio', {
      name: `来源 ${sourceId} 发布包 ${packageId}`,
    })
  ).toBeChecked()
  await expect(
    runDialog.getByRole('spinbutton', { name: 'variant_count' })
  ).toBeVisible()
  await capture(page, '01-target-config-desktop', '[role="dialog"]')
  const [acceptedResponse] = await Promise.all([
    page.waitForResponse(
      (response) =>
        response.url().includes(`/api/workspaces/${targetId}/runs`) &&
        response.request().method() === 'POST'
    ),
    runDialog.getByRole('button', { name: '创建运行' }).click(),
  ])
  expect(acceptedResponse.status()).toBe(202)
  const accepted = (await acceptedResponse.json()) as RunAcceptedResponse
  const runId = accepted.run.id
  await expect(runDialog).toBeHidden()

  await page.goto(`/workspaces/${targetId}/tasks`)
  const runCard = page.getByTestId(`task-card-${runId}`)
  await expect(runCard.getByText('待确认', { exact: true })).toBeVisible({
    timeout: 120_000,
  })
  await expect(runCard.getByText('共 6 条 · 等待确认')).toBeVisible()
  await expect(runCard.getByText(sourceJobs[0]).first()).toBeVisible()
  await capture(page, '02-awaiting-confirmation-desktop')
  await capture(
    page,
    '02-awaiting-confirmation-card-desktop',
    `[data-testid="task-card-${runId}"]`
  )
  await runCard.evaluate((element) => element.scrollIntoView({ block: 'end' }))
  await capture(
    page,
    '02c-confirmation-controls-desktop',
    `[data-testid="task-card-${runId}"]`
  )
  await runCard.getByRole('button', { name: '暂停' }).click()
  await expect(runCard.getByRole('button', { name: '继续' })).toBeVisible()
  await runCard.getByRole('button', { name: '继续' }).click()
  await expect(runCard.getByText('待确认', { exact: true })).toBeVisible()
  await runCard.getByRole('button', { name: '下一页' }).click()
  await expect(runCard.getByText(sourceJobs[1]).first()).toBeVisible()
  await expect(runCard.getByText('#6', { exact: true })).toBeVisible()
  await runCard.getByRole('button', { name: '确认并创建' }).click()

  let targetJobs: components['schemas']['JobSummaryResponse'][] = []
  await expect(async () => {
    targetJobs = await listRunJobs(page, targetId, runId)
    expect(targetJobs).toHaveLength(6)
    await Promise.all(targetJobs.map((job) => waitForJobStatus(page, job.id)))
  }).toPass({ timeout: 180_000, intervals: [1_000, 2_000, 5_000] })
  targetJobs = await listRunJobs(page, targetId, runId)

  const [duplicateRunResponse] = await Promise.all([
    page.request.post(`/api/workspaces/${targetId}/runs`, {
      headers: CSRF_HEADERS,
      data: {
        mode: 'async',
        items: [
          {
            type: 'material',
            material_id: firstShare.share.manifest_material_id,
          },
        ],
      },
    }),
  ])
  expect(duplicateRunResponse.status()).toBe(202)
  const duplicateRun =
    (await duplicateRunResponse.json()) as RunAcceptedResponse
  expect(duplicateRun.run.id).toBe(runId)
  expect(await listRunJobs(page, targetId, runId)).toHaveLength(6)

  const seen = new Set<string>()
  const frozenLineages: JobInputSourcesResponse[] = []
  for (const job of targetJobs) {
    const lineage = await inputSources(page, targetId, job.id)
    const source = lineage.sources?.[0]
    expect(source).toBeTruthy()
    expect(source!.source_content_hash).toBe(source!.target_content_hash)
    expect(sourceJobs).toContain(source!.source_job_id)
    const output = await readJsonArtifact(page, job.id, 'output.json')
    expect(output.content_hash).toBe(source!.source_content_hash)
    expect(output.params).toEqual(lineage.params)
    seen.add(`${source!.source_job_id}:${String(lineage.params.variant)}`)
    frozenLineages.push(lineage)
  }
  expect(seen.size).toBe(6)

  const rerun = await page.request.post(
    `/api/jobs/${sourceJobs[0]}/nodes/produce/rerun`,
    { headers: CSRF_HEADERS }
  )
  expect(rerun.ok()).toBeTruthy()
  await waitForJobStatus(page, sourceJobs[0])
  const afterRerun = await listRunJobs(page, targetId, runId)
  expect(afterRerun.map((job) => job.id).sort()).toEqual(
    targetJobs.map((job) => job.id).sort()
  )
  for (const job of afterRerun) {
    expect(await inputSources(page, targetId, job.id)).toEqual(
      frozenLineages.find((lineage) => lineage.job_id === job.id)
    )
  }

  await page.goto(`/workspaces/${targetId}/jobs/${targetJobs[0].id}`)
  await expect(page.getByRole('heading', { name: '输入与来源' })).toBeVisible()
  await expect(page.getByText('接收字节与来源一致').first()).toBeVisible()
  await capture(page, '03-job-input-sources-desktop')

  const pauseTarget = await page.request.post(
    `/api/worker/pause?workspace_id=${targetId}`,
    { headers: CSRF_HEADERS }
  )
  expect(pauseTarget.ok()).toBeTruthy()
  await page.goto(`/workspaces/${targetId}`)
  await page.getByRole('button', { name: '添加', exact: true }).click()
  const cancelDialog = page.getByRole('dialog', { name: '创建运行' })
  await expect(
    cancelDialog.getByRole('radio', {
      name: `来源 ${sourceId} 发布包 ${packageId}`,
    })
  ).toBeChecked()
  await cancelDialog
    .getByRole('spinbutton', { name: 'variant_count' })
    .fill('4')
  await expect(
    cancelDialog.getByRole('button', { name: '创建运行' })
  ).toBeDisabled()
  await cancelDialog.getByRole('button', { name: '保存配置' }).click()
  const createSecond = cancelDialog.getByRole('button', { name: '创建运行' })
  await expect(createSecond).toBeEnabled()
  const [secondResponse] = await Promise.all([
    page.waitForResponse(
      (response) =>
        response.url().includes(`/api/workspaces/${targetId}/runs`) &&
        response.request().method() === 'POST'
    ),
    createSecond.click(),
  ])
  const secondAccepted = (await secondResponse.json()) as RunAcceptedResponse
  expect(secondAccepted.run.id).not.toBe(runId)
  await page.goto(`/workspaces/${targetId}/tasks`)
  const secondCard = page.getByTestId(`task-card-${secondAccepted.run.id}`)
  await expect(secondCard.getByText('准备中', { exact: true })).toBeVisible()
  await capture(
    page,
    '02b-planning-card-desktop',
    `[data-testid="task-card-${secondAccepted.run.id}"]`
  )
  await resumeWorkspace(page, targetId)
  await expect(secondCard.getByText('共 8 条 · 等待确认')).toBeVisible({
    timeout: 120_000,
  })
  await secondCard.getByRole('button', { name: '取消' }).click()
  await expect(secondCard.getByText('已取消', { exact: true })).toBeVisible()
  expect(await listRunJobs(page, targetId, secondAccepted.run.id)).toHaveLength(
    0
  )
  expect(await listRunJobs(page, targetId, runId)).toHaveLength(6)

  const username = `e2e-handoff-viewer-${suffix}`
  const password = 'e2e-handoff-viewer-password-1'
  const userResponse = await page.request.post('/api/users', {
    headers: CSRF_HEADERS,
    data: {
      username,
      password,
      display_name: 'E2E Handoff Viewer',
      role: 'member',
    },
  })
  expect(userResponse.ok()).toBeTruthy()
  const user =
    (await userResponse.json()) as components['schemas']['UserResponse']
  const membership = await page.request.put(
    `/api/workspaces/${targetId}/members`,
    {
      headers: CSRF_HEADERS,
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
  const viewerPage = await viewerContext.newPage()
  const login = await viewerPage.request.post('/api/auth/login', {
    headers: CSRF_HEADERS,
    data: { username, password },
  })
  expect(login.ok()).toBeTruthy()
  await viewerPage.goto(`/workspaces/${targetId}/jobs/${targetJobs[0].id}`)
  await expect(
    viewerPage.getByRole('heading', { name: '输入与来源' })
  ).toBeVisible()
  await expect(viewerPage.getByText('接收字节与来源一致').first()).toBeVisible()
  const forbidden = await viewerPage.request.post(
    `/api/workspaces/${targetId}/runs`,
    {
      headers: CSRF_HEADERS,
      data: {
        mode: 'async',
        items: [
          {
            type: 'material',
            material_id: firstShare.share.manifest_material_id,
          },
        ],
      },
    }
  )
  expect(forbidden.status()).toBe(403)
  for (const source of frozenLineages[0].sources ?? []) {
    await expect(viewerPage.getByText(source.target_bundle_id)).toHaveCount(0)
    await expect(viewerPage.getByText(source.target_material_id)).toHaveCount(0)
  }
  expect(
    await viewerPage.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth
    )
  ).toBe(true)
  await capture(viewerPage, '04-viewer-job-mobile')
  await capture(
    viewerPage,
    '04-viewer-input-sources-mobile',
    'section[aria-label="输入与来源"]'
  )
  await viewerContext.close()
})

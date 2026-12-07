import { expect, test, type Page } from '@playwright/test'
import { readFileSync } from 'node:fs'
import type { components } from '../src/generated/api'
import { ensureAdminSession } from './helpers'
import {
  createTextJob,
  publishExampleWorkflow,
  resumeWorkspace,
  waitForJobStatus,
} from './runExpansionHelpers'

const CSRF_HEADERS = { 'x-agent-legion-request': '1' }
type WorkspacePackageResponse =
  components['schemas']['WorkspacePackageResponse']
type PackageShareResponse = components['schemas']['PackageShareResponse']
type RunAcceptedResponse = components['schemas']['RunAcceptedResponse']
type RunBatchListResponse = components['schemas']['RunBatchListResponse']
type WorkspaceReleaseManifestRecord =
  components['schemas']['WorkspaceReleaseManifestRecord']

test.use({
  viewport: { width: 1440, height: 900 },
  deviceScaleFactor: 2,
  locale: 'zh-CN',
})

async function capture(page: Page) {
  const output = process.env.UI_ACCEPTANCE_DIR
  if (!output) return
  await page.screenshot({
    path: `${output}/1565-run-expansion/15-viewer-running-mobile.png`,
    fullPage: true,
    animations: 'disabled',
  })
}

test('真实 running 批量展开中 viewer 保留只读信息且无写按钮', async ({
  page,
  browser,
}, testInfo) => {
  test.setTimeout(300_000)
  const suffix = `running-${testInfo.project.name}-${testInfo.retry}`
    .toLowerCase()
    .replace(/[^a-z0-9_-]/g, '_')
  const sourceId = `e2e_handoff_source_${suffix}`
  const targetId = `e2e_handoff_target_${suffix}`
  await ensureAdminSession(page)
  for (const [id, name] of [
    [sourceId, `E2E running 来源 ${suffix}`],
    [targetId, `E2E running 目标 ${suffix}`],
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
    await createTextJob(page, sourceId, 'running-alpha.txt', 'Alpha\n'),
    await createTextJob(page, sourceId, 'running-beta.txt', 'Beta\n'),
  ]
  await Promise.all(sourceJobs.map((jobId) => waitForJobStatus(page, jobId)))
  const manifestResponse = await page.request.get(
    `/api/workspaces/${sourceId}/release-manifest`
  )
  expect(manifestResponse.ok()).toBeTruthy()
  const manifest =
    (await manifestResponse.json()) as WorkspaceReleaseManifestRecord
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
  const packageResponse = await page.request.post(
    `/api/workspaces/${sourceId}/jobs/package`,
    { headers: CSRF_HEADERS, data: { job_ids: sourceJobs } }
  )
  expect(packageResponse.ok()).toBeTruthy()
  const packageBody = (await packageResponse.json()) as WorkspacePackageResponse
  const shareResponse = await page.request.post(
    `/api/workspaces/${sourceId}/packages/${packageBody.package_id}/shares`,
    {
      headers: CSRF_HEADERS,
      data: {
        target_workspace_id: targetId,
        idempotency_key: `running-share-${suffix}`,
      },
    }
  )
  expect(shareResponse.ok()).toBeTruthy()
  const share = (await shareResponse.json()) as PackageShareResponse
  expect(share.share.manifest_material_id).toBeTruthy()

  const prepareUrl = new URL(
    '../../examples/artifact-handoff/prepare.py',
    import.meta.url
  )
  const originalPrepare = readFileSync(prepareUrl, 'utf8')
  const prepare = originalPrepare.replace(
    'variant_count = int(ctx.config.get("variant_count", 3))',
    'variant_count = 240'
  )
  expect(prepare).not.toBe(originalPrepare)
  const draft = await page.request.put(
    `/api/workspaces/${targetId}/nodes/prepare/code`,
    {
      headers: CSRF_HEADERS,
      data: {
        code: prepare,
        change_note: 'Create a durable running E2E state',
      },
    }
  )
  expect(draft.ok()).toBeTruthy()
  const draftBody = (await draft.json()) as { code_hash: string }
  const published = await page.request.post(
    `/api/workspaces/${targetId}/nodes/prepare/code/publish`,
    { headers: CSRF_HEADERS, data: { expected_hash: draftBody.code_hash } }
  )
  expect(published.ok()).toBeTruthy()

  const username = `e2e-running-viewer-${suffix}`
  const password = 'e2e-running-viewer-password-1'
  const userResponse = await page.request.post('/api/users', {
    headers: CSRF_HEADERS,
    data: {
      username,
      password,
      display_name: 'E2E Running Viewer',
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
    baseURL: process.env.E2E_BASE_URL,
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

  const runResponse = await page.request.post(
    `/api/workspaces/${targetId}/runs`,
    {
      headers: CSRF_HEADERS,
      data: {
        mode: 'async',
        items: [
          {
            type: 'material',
            material_id: share.share.manifest_material_id,
          },
        ],
      },
    }
  )
  expect(runResponse.status()).toBe(202)
  const accepted = (await runResponse.json()) as RunAcceptedResponse
  const runId = accepted.run.id
  await expect(async () => {
    const response = await page.request.get(
      `/api/workspaces/${targetId}/run-batches?view=active`
    )
    expect(response.ok()).toBeTruthy()
    const body = (await response.json()) as RunBatchListResponse
    expect(body.batches.find((batch) => batch.run_id === runId)?.status).toBe(
      'awaiting_confirmation'
    )
  }).toPass({ timeout: 120_000, intervals: [500, 1_000, 2_000] })

  await viewerPage.goto(`/workspaces/${targetId}/tasks`)
  const runningCard = viewerPage.getByTestId(`task-card-${runId}`)
  await expect(runningCard.getByText('待确认', { exact: true })).toBeVisible()
  const confirmation = await page.request.post(
    `/api/workspaces/${targetId}/runs/${runId}/resume`,
    { headers: CSRF_HEADERS }
  )
  expect(confirmation.ok()).toBeTruthy()
  await expect(async () => {
    const response = await page.request.get(
      `/api/workspaces/${targetId}/run-batches?view=active`
    )
    expect(response.ok()).toBeTruthy()
    const body = (await response.json()) as RunBatchListResponse
    expect(body.batches.find((batch) => batch.run_id === runId)?.status).toBe(
      'running'
    )
  }).toPass({ timeout: 15_000, intervals: [25, 50, 100] })
  await viewerPage.reload()
  await expect(runningCard.getByText('进行中', { exact: true })).toBeVisible({
    timeout: 15_000,
  })
  await expect(runningCard.getByRole('button', { name: '暂停' })).toHaveCount(0)
  await expect(runningCard.getByRole('button', { name: '取消' })).toHaveCount(0)
  expect(
    await runningCard.evaluate(
      (element) => element.scrollWidth <= element.clientWidth + 1
    )
  ).toBe(true)
  await capture(viewerPage)
  await viewerContext.close()
})

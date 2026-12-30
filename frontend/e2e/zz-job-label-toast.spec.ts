import { expect, test, type Page } from '@playwright/test'
import type { components } from '../src/generated/api'
import { ensureAdminSession } from './helpers'
import {
  createTextJob,
  publishExampleWorkflow,
  resumeWorkspace,
  waitForJobStatus,
} from './runExpansionHelpers'

const CSRF_HEADERS = { 'x-agent-legion-request': '1' }
const LONG_LABEL =
  '发布前复核\u{1F680}-国际化-é-\u{1F469}\u200D\u{1F4BB}-ABCDEFGHIJKLMNOPQRSTUVWXYZ-0123456789'
const UPDATED_LABEL = `${LONG_LABEL}-已更新\u{1F3AF}`

test.use({
  viewport: { width: 1440, height: 900 },
  deviceScaleFactor: 2,
  locale: 'zh-CN',
})

async function failNextSnapshot(page: Page) {
  const pattern = '**/jobs/snapshot?*'
  let injected = false
  await page.route(pattern, async (route) => {
    if (!injected) {
      injected = true
      await route.abort('failed')
      return
    }
    await route.continue()
  })
  return async () => {
    expect(injected).toBe(true)
    await page.unroute(pattern)
  }
}

async function removeLongLabel(page: Page, jobId: string) {
  const row = page.locator(`[data-job="${jobId}"]`)
  const [response] = await Promise.all([
    page.waitForResponse(
      (candidate) =>
        candidate.request().method() === 'DELETE' &&
        candidate.url().includes(`/jobs/${jobId}/labels/`)
    ),
    row.getByRole('button', { name: /移除标签/ }).click(),
  ])
  expect(response.ok()).toBeTruthy()
  const toast = page.getByRole('status').filter({
    hasText: `已从当前任务移除“${UPDATED_LABEL}”，但列表刷新失败，请重试刷新。`,
  })
  await expect(toast).toBeVisible()
  return toast
}

async function toastMetrics(locator: ReturnType<Page['getByRole']>) {
  return locator.evaluate((root) => {
    const message = root.querySelector('.MuiAlert-message') ?? root
    const range = document.createRange()
    range.selectNodeContents(message)
    const lines = Array.from(range.getClientRects())
      .filter((rect) => rect.width > 0 && rect.height > 0)
      .map((rect) => ({
        left: rect.left,
        right: rect.right,
        top: rect.top,
        bottom: rect.bottom,
      }))
    const rect = root.getBoundingClientRect()
    const style = getComputedStyle(message)
    return {
      className: root.className,
      left: rect.left,
      right: rect.right,
      viewport: window.innerWidth,
      lineCount: new Set(lines.map((line) => Math.round(line.top))).size,
      lineLeft: Math.min(...lines.map((line) => line.left)),
      lineRight: Math.max(...lines.map((line) => line.right)),
      clientWidth: message.clientWidth,
      scrollWidth: message.scrollWidth,
      whiteSpace: style.whiteSpace,
      overflowWrap: style.overflowWrap,
    }
  })
}

function expectToastInViewport(
  metrics: Awaited<ReturnType<typeof toastMetrics>>
) {
  const detail = JSON.stringify(metrics)
  expect.soft(metrics.className, detail).toContain('MuiAlert-filledError')
  expect.soft(metrics.left, detail).toBeGreaterThanOrEqual(0)
  expect.soft(metrics.right, detail).toBeLessThanOrEqual(metrics.viewport)
  expect.soft(metrics.lineLeft, detail).toBeGreaterThanOrEqual(0)
  expect.soft(metrics.lineRight, detail).toBeLessThanOrEqual(metrics.viewport)
  expect.soft(metrics.scrollWidth <= metrics.clientWidth + 1, detail).toBe(true)
  expect.soft(metrics.whiteSpace, detail).toBe('normal')
  expect.soft(metrics.overflowWrap, detail).toBe('anywhere')
}

test('标签长通知在桌面和390px视口内完整换行', async ({ page }, testInfo) => {
  test.setTimeout(90_000)
  const workspaceId = `e2e_job_label_toast_${testInfo.project.name}_${testInfo.retry}`
  await ensureAdminSession(page)
  const created = await page.request.post('/api/workspaces', {
    headers: CSRF_HEADERS,
    data: { id: workspaceId, name: 'M158 标签通知几何回归' },
  })
  expect(created.ok()).toBeTruthy()
  await publishExampleWorkflow(page, workspaceId, 'source')
  await resumeWorkspace(page, workspaceId)
  const jobIds = await Promise.all([
    createTextJob(page, workspaceId, '桌面通知.txt', 'desktop\n'),
    createTextJob(page, workspaceId, '移动通知.txt', 'mobile\n'),
  ])
  await Promise.all(jobIds.map((jobId) => waitForJobStatus(page, jobId)))
  const labelResponse = await page.request.post(
    `/api/workspaces/${workspaceId}/job-labels`,
    {
      headers: CSRF_HEADERS,
      data: { name: LONG_LABEL, color: 'pink' },
    }
  )
  expect(labelResponse.ok()).toBeTruthy()
  const label =
    (await labelResponse.json()) as components['schemas']['JobLabelRecordResponse']
  const associated = await page.request.post(
    `/api/workspaces/${workspaceId}/jobs/batch-add-label`,
    {
      headers: CSRF_HEADERS,
      data: { job_ids: jobIds, label_id: label.id },
    }
  )
  expect(associated.ok()).toBeTruthy()

  await page.goto(`/workspaces/${workspaceId}`)
  await expect(page.locator('[data-job]')).toHaveCount(2)
  await page.setViewportSize({ width: 390, height: 844 })
  await page.getByRole('button', { name: '管理标签', exact: true }).click()
  const management = page.locator('.MuiDialog-paper')
  await management
    .getByRole('button', { name: `编辑标签 ${LONG_LABEL}，2 个关联任务` })
    .click()
  await management
    .getByRole('textbox', { name: '标签名称', exact: true })
    .fill(UPDATED_LABEL)
  let updateWrites = 0
  page.on('request', (request) => {
    if (
      request.method() === 'PATCH' &&
      request.url().includes(`/job-labels/${label.id}`)
    )
      updateWrites += 1
  })
  const confirmUpdateSnapshotFailure = await failNextSnapshot(page)
  const [updated] = await Promise.all([
    page.waitForResponse(
      (response) =>
        response.request().method() === 'PATCH' &&
        response.url().includes(`/job-labels/${label.id}`)
    ),
    management.getByRole('button', { name: '保存修改', exact: true }).click(),
  ])
  expect(updated.ok()).toBeTruthy()
  const retry = management.getByRole('button', {
    name: '重试刷新',
    exact: true,
  })
  await expect(retry).toBeVisible()
  await confirmUpdateSnapshotFailure()
  const retryBox = await retry.boundingBox()
  expect.soft(retryBox?.width).toBeGreaterThanOrEqual(44)
  expect.soft(retryBox?.height).toBeGreaterThanOrEqual(44)
  expect.soft(retryBox?.x).toBeGreaterThanOrEqual(0)
  expect.soft((retryBox?.x ?? 0) + (retryBox?.width ?? 0) <= 390).toBe(true)
  await retry.focus()
  await expect(retry).toBeFocused()
  expect(
    await retry.evaluate((element) => {
      const rect = element.getBoundingClientRect()
      return (
        document
          .elementFromPoint(
            rect.left + rect.width / 2,
            rect.top + rect.height / 2
          )
          ?.closest('button') === element
      )
    })
  ).toBe(true)
  await retry.click()
  await expect(retry).toHaveCount(0)
  expect(updateWrites).toBe(1)
  await management.getByRole('button', { name: '完成', exact: true }).click()

  await page.setViewportSize({ width: 1440, height: 900 })
  const confirmDesktopSnapshotFailure = await failNextSnapshot(page)
  const desktopToast = await removeLongLabel(page, jobIds[0])
  await confirmDesktopSnapshotFailure()
  const desktopMetrics = await toastMetrics(desktopToast)
  expectToastInViewport(desktopMetrics)
  await expect(desktopToast).toHaveCount(0, { timeout: 5_000 })

  await page.setViewportSize({ width: 390, height: 844 })
  const confirmMobileSnapshotFailure = await failNextSnapshot(page)
  const mobileToast = await removeLongLabel(page, jobIds[1])
  await confirmMobileSnapshotFailure()
  const mobileMetrics = await toastMetrics(mobileToast)
  expectToastInViewport(mobileMetrics)
  expect(mobileMetrics.lineCount).toBeGreaterThan(1)

  const snapshotResponse = await page.request.get(
    `/api/workspaces/${workspaceId}/jobs/snapshot?limit=500`
  )
  expect(snapshotResponse.ok()).toBeTruthy()
  const snapshot = await snapshotResponse.json()
  expect(
    snapshot.jobs.every(
      (job: { label_details?: unknown[] }) =>
        !job.label_details || job.label_details.length === 0
    )
  ).toBe(true)
  const catalogResponse = await page.request.get(
    `/api/workspaces/${workspaceId}/job-labels`
  )
  expect(catalogResponse.ok()).toBeTruthy()
  const catalog = await catalogResponse.json()
  expect(catalog.labels).toHaveLength(1)
  expect(catalog.labels[0]).toMatchObject({
    id: label.id,
    name: UPDATED_LABEL,
    job_count: 0,
  })
})

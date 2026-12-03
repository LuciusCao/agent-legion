import { createHash } from 'node:crypto'
import {
  appendFileSync,
  existsSync,
  mkdirSync,
  readFileSync,
  writeFileSync,
} from 'node:fs'
import { expect, test, type Page } from '@playwright/test'
import type { components } from '../src/generated/api'
import { ensureAdminSession } from './helpers'
import {
  createTextJob,
  publishExampleWorkflow,
  resumeWorkspace,
  waitForJobStatus,
} from './runExpansionHelpers'

const CSRF = { 'x-agent-legion-request': '1' }

test.use({
  viewport: { width: 1440, height: 900 },
  deviceScaleFactor: 2,
  locale: 'zh-CN',
})

async function capture(page: Page, filename: string, selector?: string) {
  const output = process.env.UI_ACCEPTANCE_DIR
  if (!output) return
  mkdirSync(`${output}/1565-run-expansion`, { recursive: true })
  const path = `${output}/1565-run-expansion/${filename}.png`
  if (selector) {
    await page.locator(selector).screenshot({ path, animations: 'disabled' })
  } else {
    await page.screenshot({ path, fullPage: true, animations: 'disabled' })
  }
}

function writeNotes() {
  const output = process.env.UI_ACCEPTANCE_DIR
  if (!output) return
  const directory = `${output}/1565-run-expansion`
  mkdirSync(directory, { recursive: true })
  const notesPath = `${directory}/PAGINATION.md`
  if (!existsSync(notesPath)) {
    writeFileSync(
      notesPath,
      '# Run expansion 共享包分页验收\n\n- 第一页为 50 条普通材料，合法共享包 manifest 位于第 51+ 条。\n- 第二页首次返回 503 时显示错误与重试，不显示「暂无可用共享包」。\n- 点击重试后读取全部页面与真实 provenance，共享包自动选中。\n- 桌面 1440×900、deviceScaleFactor=2，移动 390×844、deviceScaleFactor=2，无横向溢出。\n',
      'utf8'
    )
  }
  const entry =
    '- `1565-run-expansion/PAGINATION.md`：第 51+ 条共享包、第二页失败重试与移动布局（已验证）\n'
  const indexPath = `${output}/README.md`
  if (!existsSync(indexPath)) {
    writeFileSync(indexPath, `# UI 发版验收\n\n${entry}`, 'utf8')
  } else {
    if (!readFileSync(indexPath, 'utf8').includes(entry)) {
      appendFileSync(indexPath, entry, 'utf8')
    }
  }
}

async function createOrdinaryMaterial(
  page: Page,
  workspaceId: string,
  index: number,
  suffix: string
) {
  const content = `ordinary-material-${index}-${suffix}`
  const presign = await page.request.post(
    `/api/workspaces/${workspaceId}/materials/presign`,
    {
      headers: CSRF,
      data: {
        filename: `ordinary-${index}.txt`,
        content_type: 'text/plain',
        size_bytes: Buffer.byteLength(content),
        content_hash: createHash('sha256').update(content).digest('hex'),
      },
    }
  )
  expect(presign.ok()).toBeTruthy()
  const pending = (await presign.json()) as {
    material: { id: string; upload_generation: number }
    upload_url: string | null
  }
  if (pending.upload_url) {
    const upload = await page.request.put(pending.upload_url, {
      headers: { 'If-None-Match': '*' },
      data: content,
    })
    expect(upload.ok() || upload.status() === 412).toBeTruthy()
  }
  const completed = await page.request.post(
    `/api/workspaces/${workspaceId}/materials/${pending.material.id}/complete`,
    {
      headers: CSRF,
      data: { expected_upload_generation: pending.material.upload_generation },
    }
  )
  expect(completed.ok()).toBeTruthy()
}

test('第 51+ 条共享包在第二页失败后可重试并用于运行配置', async ({
  page,
}, testInfo) => {
  test.setTimeout(180_000)
  const suffix = `${testInfo.project.name}-${testInfo.retry}`
  const sourceId = `pagination_source_${suffix}`
  const targetId = `pagination_target_${suffix}`
  await ensureAdminSession(page)
  for (const [id, name] of [
    [sourceId, '分页验收来源'],
    [targetId, '分页验收目标'],
  ]) {
    const response = await page.request.post('/api/workspaces', {
      headers: CSRF,
      data: { id, name },
    })
    expect(response.ok()).toBeTruthy()
  }
  await publishExampleWorkflow(page, sourceId, 'source')
  await publishExampleWorkflow(page, targetId, 'target')
  await resumeWorkspace(page, sourceId)
  await resumeWorkspace(page, targetId)
  const sourceJobs = [
    await createTextJob(page, sourceId, 'first.txt', 'first'),
    await createTextJob(page, sourceId, 'second.txt', 'second'),
  ]
  await Promise.all(sourceJobs.map((jobId) => waitForJobStatus(page, jobId)))
  const manifestResponse = await page.request.put(
    `/api/workspaces/${sourceId}/release-manifest`,
    {
      headers: CSRF,
      data: { expected_revision: 0, artifact_names: ['source_result.json'] },
    }
  )
  expect(manifestResponse.ok()).toBeTruthy()
  const manifest =
    (await manifestResponse.json()) as components['schemas']['WorkspaceReleaseManifestRecord']
  const packageResponse = await page.request.post(
    `/api/workspaces/${sourceId}/jobs/package`,
    {
      headers: CSRF,
      data: {
        job_ids: sourceJobs,
        idempotency_key: `pagination-package-${suffix}`,
        expected_release_manifest_revision: manifest.revision,
        expected_release_manifest_hash: manifest.manifest_hash,
      },
    }
  )
  expect(packageResponse.ok()).toBeTruthy()
  const packageResult =
    (await packageResponse.json()) as components['schemas']['WorkspacePackageResponse']
  const shareResponse = await page.request.post(
    `/api/workspaces/${sourceId}/packages/${packageResult.package_id}/shares`,
    {
      headers: CSRF,
      data: {
        target_workspace_id: targetId,
        idempotency_key: `pagination-share-${suffix}`,
      },
    }
  )
  expect(shareResponse.ok()).toBeTruthy()
  const share =
    (await shareResponse.json()) as components['schemas']['PackageShareResponse']
  const baselineResponse = await page.request.get(
    `/api/workspaces/${targetId}/materials?limit=1&offset=0`
  )
  const baseline = (await baselineResponse.json()) as {
    total: number
  }
  for (let index = 0; index < 50; index += 1) {
    await createOrdinaryMaterial(page, targetId, index, suffix)
  }

  const firstPage = await page.request.get(
    `/api/workspaces/${targetId}/materials?limit=50&offset=0`
  )
  const secondPage = await page.request.get(
    `/api/workspaces/${targetId}/materials?limit=50&offset=50`
  )
  const firstMaterials =
    (await firstPage.json()) as components['schemas']['MaterialListResponse']
  const secondMaterials =
    (await secondPage.json()) as components['schemas']['MaterialListResponse']
  expect(firstMaterials.total).toBe(baseline.total + 50)
  expect(firstMaterials.materials).toHaveLength(50)
  expect(
    firstMaterials.materials.some(
      (material) => material.id === share.share.manifest_material_id
    )
  ).toBe(false)
  expect(secondMaterials.materials.map((material) => material.id)).toContain(
    share.share.manifest_material_id
  )

  const secondPageRequests: string[] = []
  let failSecondPage = true
  await page.route(
    new RegExp(`/api/workspaces/${targetId}/materials\\?limit=50&offset=50$`),
    async (route) => {
      secondPageRequests.push(route.request().url())
      if (failSecondPage) {
        await route.fulfill({
          status: 503,
          contentType: 'application/json',
          body: JSON.stringify({ detail: 'injected pagination failure' }),
        })
      } else {
        await route.continue()
      }
    }
  )
  await page.goto(`/workspaces/${targetId}`)
  await page.getByRole('button', { name: '添加', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '创建运行' })
  await expect(dialog.getByRole('alert')).toContainText(
    'injected pagination failure'
  )
  await expect(dialog.getByText(/暂无可用共享包/)).toHaveCount(0)
  await capture(page, 'pagination-error-desktop', '[role="dialog"]')

  failSecondPage = false
  await dialog.getByRole('button', { name: '重新加载共享包' }).click()
  await expect(
    dialog.getByRole('radio', {
      name: `来源 ${sourceId} 发布包 ${packageResult.package_id}`,
    })
  ).toBeChecked()
  expect(secondPageRequests.length).toBeGreaterThanOrEqual(2)
  await expect(
    dialog.getByRole('spinbutton', { name: 'variant_count' })
  ).toBeVisible()
  await capture(page, 'pagination-success-desktop', '[role="dialog"]')

  await page.setViewportSize({ width: 390, height: 844 })
  await expect(
    dialog.getByRole('radio', {
      name: `来源 ${sourceId} 发布包 ${packageResult.package_id}`,
    })
  ).toBeChecked()
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth
    )
  ).toBe(true)
  await capture(page, 'pagination-success-mobile', '[role="dialog"]')
  writeNotes()
})

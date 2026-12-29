import { expect, test, type Locator, type Page } from '@playwright/test'
import { ensureAdminSession } from './helpers'

const JOB_ID = 'memo-job'
const WORKSPACE_ID = 'memo-e2e'
const FINGERPRINT = 'a'.repeat(64)
const SOURCE_JOB_ID = 'x'.repeat(32)
const TOKEN_MODEL = 'gpt-4o-with-a-long-model-name-that-wraps-without-overflow'
const LOG_TEXT = `API log line\n${'l'.repeat(240)}`

function memoEvent(event: string) {
  return {
    event,
    reason:
      event === 'memo_cache_miss' ? 'no_active_entry' : 'storage_unavailable',
    execution_generation: 0,
    node_run_id: null,
    fingerprint_version: 1,
    fingerprint_hash: FINGERPRINT,
    node_execution_started: false,
    worker_claim_count: 0,
    sandbox_start_count: 0,
    business_external_http_count: 0,
    cache_write_attempted: false,
    occurrence_count: 1,
    first_seen_at: '2026-07-01T00:00:00Z',
    last_seen_at: '2026-07-01T00:00:03Z',
  }
}

function detail(
  scenario:
    | 'idle'
    | 'hit'
    | 'defer'
    | 'store'
    | 'unknown'
    | 'miss'
    | 'historical'
    | 'ownStore'
    | 'deferRunning'
    | 'deferCompleted'
) {
  const pending = scenario === 'defer' || scenario === 'unknown'
  const deferredRecovery =
    scenario === 'deferRunning' || scenario === 'deferCompleted'
  const running = scenario === 'miss' || scenario === 'deferRunning'
  const runStartedAt = deferredRecovery
    ? '2026-07-01T00:00:04Z'
    : '2026-07-01T00:00:01Z'
  const runFinishedAt = running
    ? null
    : deferredRecovery
      ? '2026-07-01T00:00:05Z'
      : '2026-07-01T00:00:02Z'
  const runId =
    scenario === 'historical' || scenario === 'ownStore' || deferredRecovery
      ? 11
      : 1
  const memoEventValue =
    scenario === 'defer' || deferredRecovery
      ? {
          ...memoEvent('memo_cache_defer'),
          reason: 'run_identity_unavailable',
        }
      : scenario === 'store' ||
          scenario === 'historical' ||
          scenario === 'ownStore'
        ? {
            ...memoEvent('memo_cache_store_failed'),
            reason: scenario === 'ownStore' ? 'EntryCollision' : 'TimeoutError',
            node_run_id: scenario === 'historical' ? 10 : runId,
            node_execution_started: true,
            cache_write_attempted: true,
            occurrence_count: scenario === 'ownStore' ? 4 : 1,
          }
        : scenario === 'unknown'
          ? memoEvent('memo_cache_publication_unknown')
          : scenario === 'miss'
            ? memoEvent('memo_cache_miss')
            : null
  const run =
    scenario === 'hit' ||
    scenario === 'store' ||
    scenario === 'miss' ||
    scenario === 'historical' ||
    scenario === 'ownStore' ||
    deferredRecovery
  const node = {
    id: 1,
    job_id: JOB_ID,
    node_key: 'memo',
    status: pending ? 'pending' : running ? 'running' : 'completed',
    stale_reason: '',
    error_message: '',
    started_at: pending ? null : runStartedAt,
    finished_at: pending ? null : runFinishedAt,
    created_at: '2026-07-01T00:00:00Z',
    label: '复用节点',
    capability: 'memo',
    after: [],
    inputs: [],
    outputs: ['out.json'],
    execution_type: 'code',
    memoize: true,
    memo_event: memoEventValue,
  }
  return {
    job: {
      id: JOB_ID,
      workspace_id: WORKSPACE_ID,
      source_type: 'question',
      source_id: 'memo',
      batch_id: 'batch',
      title: 'Memo browser test',
      labels: [],
      label_details: [],
      status: pending || running ? 'running' : 'completed',
      storage_dir: '',
      error_message: '',
      created_at: '2026-07-01T00:00:00Z',
      updated_at: '2026-07-01T00:00:03Z',
      workflow_revision_id: 'revision-1',
      workflow_version: 1,
      workflow_definition_hash: 'hash',
      outcome: '',
      current_workflow_revision_id: 'revision-1',
      current_workflow_revision_version: 1,
      is_workflow_outdated: false,
      node_summaries: [
        {
          node_key: 'memo',
          label: '复用节点',
          status: node.status,
          error_message: '',
          memoize: true,
        },
      ],
      completed_nodes: pending || running ? 0 : 1,
      total_nodes: 1,
      active_node_key: pending || running ? 'memo' : null,
      error_summary: '',
      packed: 0,
      execution_control: {
        mode: 'full',
        target_node_key: null,
        paused: false,
        pause_reason: '',
      },
    },
    nodes: [node],
    runs: run
      ? [
          {
            id: runId,
            job_id: JOB_ID,
            node_key: 'memo',
            status: running ? 'running' : 'completed',
            started_at: runStartedAt,
            finished_at: runFinishedAt,
            command_json: '[]',
            exit_code: running ? null : 0,
            log_path: 'memo.log',
            error_message: '',
            run_dir: '',
            session_dir: '',
            runner: scenario === 'hit' ? 'memo_hit' : 'local',
            skill_version: '',
            skill: '',
            memo_reuse:
              scenario === 'hit'
                ? {
                    entry_id: 'entry-1',
                    source_job_id: SOURCE_JOB_ID,
                    source_node_run_id: 44,
                    source_execution_generation: 3,
                    fingerprint_version: 1,
                    fingerprint_hash: FINGERPRINT,
                    node_execution_started: false,
                    worker_claim_count: 0,
                    sandbox_start_count: 0,
                    business_external_http_count: 0,
                  }
                : null,
          },
        ]
      : [],
    artifacts: [],
    shared_resources: [],
  }
}

async function installMemoRoutes(page: Page, scenario: () => string) {
  await page.route(
    `**/api/workspaces/${WORKSPACE_ID}/jobs/batch-rerun/preview`,
    async (route) => {
      await route.fulfill({
        json: {
          total_count: 1,
          eligible_count: 1,
          plans: [
            {
              job_id: JOB_ID,
              planned_targets: ['memo'],
              memoize_eligible_node_keys: ['memo'],
            },
          ],
        },
      })
    }
  )
  await page.route(
    `**/api/jobs/${JOB_ID}/runs/*/token-usage`,
    async (route) => {
      const runId = Number(
        route
          .request()
          .url()
          .match(/\/runs\/(\d+)\//)?.[1]
      )
      await route.fulfill({
        json: {
          job_id: JOB_ID,
          run_id: runId,
          usage: {
            node_run_id: runId,
            node_key: 'memo',
            provider: 'openai',
            model: TOKEN_MODEL,
            skill_version: 'v1.2.3',
            message_count: 5,
            input_tokens: 1000,
            output_tokens: 200,
            cache_read_tokens: 50,
            total_tokens: 1250,
            cost: {
              input: 0.005,
              output: 0.003,
              cache_read: 0.0001,
              total: 0.0081,
              currency: 'USD',
            },
            pricing_missing: false,
            is_complete: true,
            usage_source: 'events_jsonl',
          },
          reason: null,
        },
      })
    }
  )
  await page.route(`**/api/jobs/${JOB_ID}/runs/*/log`, async (route) => {
    const runId = Number(
      route
        .request()
        .url()
        .match(/\/runs\/(\d+)\//)?.[1]
    )
    await route.fulfill({
      json: { run_id: runId, log: LOG_TEXT, truncated: false },
    })
  })
  await page.route(`**/api/jobs/${JOB_ID}`, async (route) => {
    await route.fulfill({
      json: detail(scenario() as Parameters<typeof detail>[0]),
    })
  })
}

async function expectUsableAction(button: Locator, minimumHeight: number) {
  await button.scrollIntoViewIfNeeded()
  const geometry = await button.evaluate((element) => {
    const bounds = element.getBoundingClientRect()
    const hit = document.elementFromPoint(
      bounds.left + bounds.width / 2,
      bounds.top + bounds.height / 2
    )
    return {
      left: bounds.left,
      right: bounds.right,
      top: bounds.top,
      bottom: bounds.bottom,
      height: bounds.height,
      viewportWidth: window.innerWidth,
      viewportHeight: window.innerHeight,
      hitTarget: hit === element || element.contains(hit),
    }
  })
  expect(geometry.left).toBeGreaterThanOrEqual(0)
  expect(geometry.right).toBeLessThanOrEqual(geometry.viewportWidth)
  expect(geometry.top).toBeGreaterThanOrEqual(0)
  expect(geometry.bottom).toBeLessThanOrEqual(geometry.viewportHeight)
  expect(geometry.height).toBeGreaterThanOrEqual(minimumHeight)
  expect(geometry.hitTarget).toBe(true)
  return geometry
}

async function memoGeometry(region: Locator) {
  return region.evaluate((element) => ({
    left: element.getBoundingClientRect().left,
    right: element.getBoundingClientRect().right,
    width: element.getBoundingClientRect().width,
    clientWidth: element.clientWidth,
    scrollWidth: element.scrollWidth,
    viewportWidth: window.innerWidth,
  }))
}

async function compactMemoGeometry(region: Locator) {
  return region.evaluate((element) => {
    const trigger = element.querySelector('button[aria-haspopup="dialog"]')
    if (!trigger) throw new Error('memo hit dialog trigger is missing')
    const bounds = element.getBoundingClientRect()
    const triggerBounds = trigger.getBoundingClientRect()
    const style = getComputedStyle(element)
    return {
      width: bounds.width,
      height: bounds.height,
      triggerWidth: triggerBounds.width,
      triggerHeight: triggerBounds.height,
      backgroundColor: style.backgroundColor,
      borderTopWidth: style.borderTopWidth,
      borderRightWidth: style.borderRightWidth,
      borderBottomWidth: style.borderBottomWidth,
      borderLeftWidth: style.borderLeftWidth,
    }
  })
}

async function runActionGeometry(actions: Locator) {
  return actions.evaluate((element) => {
    const bounds = element.getBoundingClientRect()
    return {
      left: bounds.left,
      right: bounds.right,
      top: bounds.top,
      bottom: bounds.bottom,
      width: bounds.width,
      height: bounds.height,
      clientWidth: element.clientWidth,
      scrollWidth: element.scrollWidth,
      viewportWidth: window.innerWidth,
      controls: Array.from(element.querySelectorAll('button')).map((button) => {
        const control = button.getBoundingClientRect()
        return {
          left: control.left,
          right: control.right,
          top: control.top,
          bottom: control.bottom,
          width: control.width,
          height: control.height,
        }
      }),
    }
  })
}

function expectCompactRunActions(
  geometry: Awaited<ReturnType<typeof runActionGeometry>>,
  singleLine: boolean
) {
  expectMemoWithinViewport(geometry)
  expect(geometry.controls).toHaveLength(3)
  for (const [index, control] of geometry.controls.entries()) {
    expect(control.left).toBeGreaterThanOrEqual(geometry.left - 1)
    expect(control.right).toBeLessThanOrEqual(geometry.right + 1)
    expect(control.width).toBeGreaterThan(0)
    expect(control.height).toBeLessThanOrEqual(32)
    for (const other of geometry.controls.slice(index + 1)) {
      const overlaps =
        control.left < other.right &&
        control.right > other.left &&
        control.top < other.bottom &&
        control.bottom > other.top
      expect(overlaps).toBe(false)
    }
  }
  if (singleLine) {
    const tops = geometry.controls.map((control) => control.top)
    expect(Math.max(...tops) - Math.min(...tops)).toBeLessThanOrEqual(1)
    expect(geometry.height).toBeLessThanOrEqual(32)
  } else {
    expect(geometry.height).toBeLessThanOrEqual(52)
  }
}

function expectMemoWithinViewport(geometry: {
  left: number
  right: number
  clientWidth: number
  scrollWidth: number
  viewportWidth: number
}) {
  expect(geometry.left).toBeGreaterThanOrEqual(0)
  expect(geometry.right).toBeLessThanOrEqual(geometry.viewportWidth)
  expect(geometry.scrollWidth).toBeLessThanOrEqual(geometry.clientWidth + 1)
}

test('memo rerun keeps legacy default, sends force and handles mobile focus', async ({
  page,
}) => {
  await ensureAdminSession(page)
  await installMemoRoutes(page, () => 'idle')
  const bodies: (string | null)[] = []
  await page.route(`**/api/jobs/${JOB_ID}/nodes/memo/rerun`, async (route) => {
    bodies.push(route.request().postData())
    await route.fulfill({
      json: {
        job_id: JOB_ID,
        operation: 'rerun',
        status: 'succeeded',
        node_key: 'memo',
        reason_code: null,
        message: null,
      },
    })
  })

  await page.goto(`/workspaces/${WORKSPACE_ID}/jobs/${JOB_ID}`)
  const rerun = page.getByRole('button', { name: '重跑', exact: true })
  await expect(rerun).toBeEnabled()
  await rerun.focus()
  await rerun.click()
  let dialog = page.getByRole('dialog')
  await expect(
    dialog.getByRole('heading', { name: '选择重跑节点' })
  ).toBeFocused()
  const force = dialog.getByRole('checkbox', {
    name: '重新计算可复用的节点',
  })
  await expect(force).not.toBeChecked()
  await dialog.getByRole('button', { name: '确认重跑' }).click()
  await expect(dialog).toBeHidden()
  expect(bodies).toEqual([null])

  await rerun.click()
  dialog = page.getByRole('dialog')
  await dialog.getByRole('checkbox', { name: '重新计算可复用的节点' }).check()
  const desktopConfirm = dialog.getByRole('button', {
    name: '重新计算 · 确认重跑',
  })
  const desktopAction = await expectUsableAction(desktopConfirm, 36)
  await desktopConfirm.click()
  await expect(dialog).toBeHidden()
  expect(bodies).toEqual([null, JSON.stringify({ force_recompute: true })])

  await rerun.click()
  dialog = page.getByRole('dialog')
  await dialog.getByRole('heading', { name: '选择重跑节点' }).press('Escape')
  await expect(dialog).toBeHidden()
  await expect(rerun).toBeFocused()

  await page.setViewportSize({ width: 390, height: 844 })
  await page.reload()
  await page.getByRole('button', { name: '更多任务操作' }).click()
  await page.getByRole('menuitem', { name: '重跑', exact: true }).click()
  dialog = page.getByRole('dialog')
  await expect(
    dialog.getByRole('checkbox', { name: '重新计算可复用的节点' })
  ).not.toBeChecked()
  await expect(dialog).toHaveClass(/MuiDialog-paperFullScreen/)
  const dialogFitsViewport = await dialog.evaluate((element) => {
    const bounds = element.getBoundingClientRect()
    return (
      bounds.left >= 0 && bounds.right <= document.documentElement.clientWidth
    )
  })
  expect(dialogFitsViewport).toBe(true)
  await expect(
    dialog.getByRole('heading', { name: '选择重跑节点' })
  ).toBeFocused()
  await dialog.getByRole('heading', { name: '选择重跑节点' }).press('Enter')
  expect(bodies).toHaveLength(2)
  await dialog.getByRole('checkbox', { name: '重新计算可复用的节点' }).check()
  const mobileAction = await expectUsableAction(
    dialog.getByRole('button', { name: '重新计算 · 确认重跑' }),
    44
  )
  console.info(
    '[memo-action-geometry]',
    JSON.stringify({ desktop: desktopAction, mobile: mobileAction })
  )
  await dialog.getByRole('heading', { name: '选择重跑节点' }).press('Escape')
  await expect(dialog).toBeHidden()
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth > window.innerWidth
  )
  expect(overflow).toBe(false)
})

test('memo hit actions and dialog stay compact across breakpoints', async ({
  page,
}) => {
  await ensureAdminSession(page)
  await installMemoRoutes(page, () => 'hit')
  await page.goto(`/workspaces/${WORKSPACE_ID}/jobs/${JOB_ID}`)

  const provenance = page.getByRole('region', { name: '缓存复用结果' })
  const actions = page.getByRole('group', { name: '节点运行操作' })
  const trigger = page.getByRole('button', { name: '缓存', exact: true })
  const progressContent = page
    .locator('div[role="group"][aria-label="节点运行操作"]')
    .locator('..')
  for (const width of [390, 600, 601, 602, 899, 900, 901, 902, 1280]) {
    await page.setViewportSize({ width, height: 844 })
    await page.reload()
    await expect(trigger).toBeVisible()
    await expect(trigger).toHaveText('缓存')
    await expect(page.getByRole('dialog')).toHaveCount(0)
    await expect(provenance.locator('details')).toHaveCount(0)
    await expect(page.getByText(SOURCE_JOB_ID)).toHaveCount(0)
    const compact = await compactMemoGeometry(provenance)
    expectMemoWithinViewport(await memoGeometry(provenance))
    expect(compact.height).toBeLessThanOrEqual(32)
    expect(compact.triggerHeight).toBeLessThanOrEqual(32)
    expect(compact.width).toBeLessThan(160)
    expect(Math.abs(compact.width - compact.triggerWidth)).toBeLessThanOrEqual(
      1
    )
    expect(compact.backgroundColor).toBe('rgba(0, 0, 0, 0)')
    expect(compact.borderTopWidth).toBe('0px')
    expect(compact.borderRightWidth).toBe('0px')
    expect(compact.borderBottomWidth).toBe('0px')
    expect(compact.borderLeftWidth).toBe('0px')
    const actionGeometry = await runActionGeometry(actions)
    expectCompactRunActions(actionGeometry, true)
    const closedProgressHeight = await progressContent.evaluate(
      (element) => element.getBoundingClientRect().height
    )

    await trigger.press('Space')
    const dialog = page.getByRole('dialog', {
      name: '缓存命中详情',
      exact: true,
    })
    await expect(dialog).toBeVisible()
    await expect(
      dialog.getByRole('heading', { name: '缓存命中详情' })
    ).toBeVisible()
    await expect(dialog.getByText(SOURCE_JOB_ID)).toBeVisible()
    await expect(dialog.getByTitle(FINGERPRINT)).toBeVisible()
    await expect(
      dialog.getByRole('button', { name: '关闭缓存命中详情' })
    ).toBeVisible()
    await expect(
      dialog.getByRole('button', { name: '关闭', exact: true })
    ).toBeVisible()
    expect(
      await progressContent.evaluate(
        (element) => element.getBoundingClientRect().height
      )
    ).toBe(closedProgressHeight)
    const dialogGeometry = await memoGeometry(dialog)
    expectMemoWithinViewport(dialogGeometry)
    const factColumns = await dialog
      .locator('dl > div')
      .first()
      .evaluate((element) => getComputedStyle(element).gridTemplateColumns)
    const columnCount = factColumns.split(' ').filter(Boolean).length
    expect(columnCount).toBe(width <= 900 ? 1 : 2)
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= window.innerWidth
      )
    ).toBe(true)

    const closeIcon = dialog.getByRole('button', {
      name: '关闭缓存命中详情',
    })
    const closeButton = dialog.getByRole('button', {
      name: '关闭',
      exact: true,
    })
    await expect(closeIcon).toBeFocused()
    await page.keyboard.press('Tab')
    await expect(closeButton).toBeFocused()
    await page.keyboard.press('Tab')
    await expect(closeIcon).toBeFocused()
    await page.keyboard.press('Shift+Tab')
    await expect(closeButton).toBeFocused()
    await page.keyboard.press('Escape')
    await expect(dialog).toHaveCount(0)
    await expect(trigger).toBeFocused()
    expect(
      await progressContent.evaluate(
        (element) => element.getBoundingClientRect().height
      )
    ).toBe(closedProgressHeight)
    console.info(
      `[memo-dialog-breakpoint-${width}]`,
      JSON.stringify({ compact, actions: actionGeometry, dialogGeometry })
    )
  }
})

test('cache, log and Token dialogs expose API content on desktop and mobile', async ({
  page,
}) => {
  await ensureAdminSession(page)
  await installMemoRoutes(page, () => 'hit')
  const tokenRequests: string[] = []
  page.on('request', (request) => {
    const path = new URL(request.url()).pathname
    if (path.endsWith('/token-usage')) tokenRequests.push(path)
  })
  for (const width of [1280, 390]) {
    await page.setViewportSize({ width, height: 844 })
    const responses = Promise.all([
      page.waitForResponse(`**/api/jobs/${JOB_ID}`),
      page.waitForResponse('**/token-usage'),
    ])
    await page.goto(`/workspaces/${WORKSPACE_ID}/jobs/${JOB_ID}`)
    const [jobResponse, tokenResponse] = await responses
    expect((await jobResponse.json()).runs[0].memo_reuse.source_job_id).toBe(
      SOURCE_JOB_ID
    )
    expect((await tokenResponse.json()).usage.model).toBe(TOKEN_MODEL)
    const tokenRequestCount = tokenRequests.length
    const actions = page.getByRole('group', { name: '节点运行操作' })
    const cache = page.getByRole('button', { name: '缓存', exact: true })
    const log = page.getByRole('button', { name: '日志', exact: true })
    const token = page.getByRole('button', { name: 'Token', exact: true })
    for (const [button, text, iconTestId] of [
      [cache, '缓存', 'Inventory2Icon'],
      [log, '日志', 'DescriptionIcon'],
      [token, 'Token', 'DataObjectIcon'],
    ] as const) {
      await expect(button).toHaveText(text)
      await expect(button).toHaveAttribute('aria-haspopup', 'dialog')
      const icon = button.locator('svg')
      await expect(icon).toHaveCount(1)
      await expect(icon).toHaveAttribute('data-testid', iconTestId)
      await expect(icon).toHaveAttribute('aria-hidden', 'true')
      await expect(icon).toHaveAttribute('focusable', 'false')
      await expect(icon).toHaveCSS('width', '14px')
      await expect(icon).toHaveCSS('height', '14px')
      await expect(button).toHaveCSS('align-items', 'center')
      const geometry = await button.evaluate((element) => {
        const buttonBounds = element.getBoundingClientRect()
        const iconBounds = element.querySelector('svg')!.getBoundingClientRect()
        return {
          buttonHeight: buttonBounds.height,
          centerDelta: Math.abs(
            iconBounds.top +
              iconBounds.height / 2 -
              (buttonBounds.top + buttonBounds.height / 2)
          ),
        }
      })
      expect(geometry.buttonHeight).toBeLessThanOrEqual(24)
      expect(geometry.centerDelta).toBeLessThanOrEqual(1)
    }
    await expect(actions).not.toContainText('1,250')
    const progress = actions.locator('..')
    const closedHeight = await progress.evaluate(
      (element) => element.getBoundingClientRect().height
    )
    const expectHeight = async () =>
      expect(
        await progress.evaluate(
          (element) => element.getBoundingClientRect().height
        )
      ).toBe(closedHeight)

    await cache.click()
    let dialog = page.getByRole('dialog', { name: '缓存命中详情', exact: true })
    await expect(dialog.getByText(SOURCE_JOB_ID)).toBeVisible()
    await expect(dialog.getByTitle(FINGERPRINT)).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(dialog).toHaveCount(0)
    await expect(cache).toBeFocused()
    await expectHeight()

    const logResponsePromise = page.waitForResponse('**/log')
    await log.click()
    expect((await (await logResponsePromise).json()).log).toBe(LOG_TEXT)
    dialog = page.getByRole('dialog', { name: '日志 — 复用节点', exact: true })
    await expect(dialog.locator('pre')).toContainText('API log line')
    await expect(dialog.getByRole('button', { name: '原始日志' })).toBeVisible()
    expectMemoWithinViewport(await memoGeometry(dialog))
    await dialog.getByRole('button', { name: '关闭', exact: true }).click()
    await expect(dialog).toHaveCount(0)
    await expect(log).toBeFocused()
    await expectHeight()

    await token.click()
    dialog = page.getByRole('dialog', { name: 'Token 用量', exact: true })
    await expect(dialog.getByText(`openai / ${TOKEN_MODEL}`)).toBeVisible()
    await expect(dialog.getByText('1,250', { exact: true })).toBeVisible()
    await expect(dialog.getByText('USD 0.0081', { exact: true })).toBeVisible()
    expectMemoWithinViewport(await memoGeometry(dialog))
    await dialog.getByRole('button', { name: '关闭Token 用量' }).click()
    await expect(dialog).toHaveCount(0)
    await expect(token).toBeFocused()
    await expectHeight()
    expect(tokenRequests).toHaveLength(tokenRequestCount)
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= window.innerWidth
      )
    ).toBe(true)
  }
})

test('memo hit and operational events keep execution and cache outcomes truthful', async ({
  page,
}) => {
  let scenario = 'hit'
  await ensureAdminSession(page)
  await installMemoRoutes(page, () => scenario)
  await page.goto(`/workspaces/${WORKSPACE_ID}/jobs/${JOB_ID}`)

  const provenance = page.getByRole('region', { name: '缓存复用结果' })
  const trigger = page.getByRole('button', { name: '缓存', exact: true })
  await expect(trigger).toBeVisible()
  await expect(provenance.getByText('已复用缓存结果')).toHaveCount(0)
  await expect(
    provenance.getByText('输入、代码与配置一致，已恢复产物。')
  ).toHaveCount(0)
  await expect(page.getByText(SOURCE_JOB_ID)).toHaveCount(0)
  expectCompactRunActions(
    await runActionGeometry(page.getByRole('group', { name: '节点运行操作' })),
    true
  )
  await trigger.focus()
  await trigger.press('Enter')
  let dialog = page.getByRole('dialog', { name: '缓存命中详情', exact: true })
  await expect(dialog.getByText(SOURCE_JOB_ID)).toBeVisible()
  await expect(dialog.getByText('#44')).toBeVisible()
  await expect(dialog.getByText(/Runner: memo_hit/)).toContainText(
    'Worker 0 · 沙箱 0 · 业务外部 HTTP 0'
  )
  expect(await dialog.getByRole('link').count()).toBe(0)
  expectMemoWithinViewport(await memoGeometry(dialog))
  await dialog.getByRole('button', { name: '关闭', exact: true }).click()
  await expect(dialog).toHaveCount(0)
  await expect(trigger).toBeFocused()

  await trigger.click()
  dialog = page.getByRole('dialog', { name: '缓存命中详情', exact: true })
  await expect(dialog).toBeVisible()
  await page.mouse.click(2, 2)
  await expect(dialog).toHaveCount(0)
  await expect(trigger).toBeFocused()

  scenario = 'defer'
  await page.reload()
  await expect(page.getByText('缓存状态未知 · 本次查询已延后')).toBeVisible()
  await expect(
    page.getByText(/真实执行 0 · Worker 0 · 沙箱 0 · 业务外部 HTTP 0/)
  ).toBeVisible()
  await expect(
    page.getByRole('button', { name: '缓存', exact: true })
  ).toHaveCount(0)
  await expect(page.getByRole('group', { name: '节点运行操作' })).toHaveCount(0)

  scenario = 'deferRunning'
  await page.reload()
  await expect(page.getByText('缓存状态未知 · 本次查询已延后')).toHaveCount(0)
  await expect(page.getByText(/真实执行 0 · Worker/)).toHaveCount(0)
  await expect(page.getByText('运行中', { exact: true }).first()).toBeVisible()

  scenario = 'deferCompleted'
  await page.reload()
  await expect(page.getByText('缓存状态未知 · 本次查询已延后')).toHaveCount(0)
  await expect(page.getByText(/真实执行 0 · Worker/)).toHaveCount(0)
  await expect(page.getByText('已完成', { exact: true }).first()).toBeVisible()

  scenario = 'unknown'
  await page.reload()
  await expect(page.getByText('缓存发布结果未知')).toBeVisible()
  await expect(page.getByText(/可能已提交或已回滚/)).toBeVisible()
  await expect(page.getByRole('group', { name: '节点运行操作' })).toHaveCount(0)

  scenario = 'store'
  await page.reload()
  await expect(page.getByRole('alert')).toContainText(
    '真实执行完成 · 缓存写入失败'
  )
  await expect(page.getByText(/旧缓存条目保留/)).toBeVisible()
  await expect(
    page.getByRole('button', { name: '缓存', exact: true })
  ).toHaveCount(0)
  await expect(page.getByRole('group', { name: '节点运行操作' })).toBeVisible()

  scenario = 'historical'
  await page.reload()
  await expect(page.getByRole('alert')).toHaveCount(0)
  await expect(page.getByText(/缓存写入失败/)).toHaveCount(0)

  scenario = 'ownStore'
  await page.reload()
  await expect(page.getByRole('alert')).toContainText(/EntryCollision/)
  await expect(page.getByText(/同类 4 次/)).toBeVisible()

  scenario = 'miss'
  await page.reload()
  const missEvent = page.getByText('确定 miss · 本次未复用旧产物')
  await expect(missEvent).toBeVisible()
  await expect(
    page.getByRole('button', { name: '缓存', exact: true })
  ).toHaveCount(0)
  const actions = page.getByRole('group', { name: '节点运行操作' })
  await expect(actions).toBeVisible()
  const log = page.getByRole('button', { name: '日志', exact: true })
  const token = page.getByRole('button', { name: 'Token', exact: true })
  await expect(log).toBeVisible()
  await expect(token).toBeVisible()
  const eventBounds = await missEvent.boundingBox()
  const actionBounds = await actions.boundingBox()
  const logBounds = await log.boundingBox()
  const tokenBounds = await token.boundingBox()
  if (!eventBounds || !actionBounds || !logBounds || !tokenBounds) {
    throw new Error('non-hit event and run controls must have geometry')
  }
  expect(actionBounds.y).toBeGreaterThanOrEqual(
    eventBounds.y + eventBounds.height
  )
  expect(Math.abs(tokenBounds.y - logBounds.y)).toBeLessThanOrEqual(1)
})

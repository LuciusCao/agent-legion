import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { JobProgressPanel } from './JobProgressPanel'
import { TestQueryProvider } from '../../testing/testQueryClient'
import type { JobNode, NodeRun } from '../../types/jobTypes'
import * as jobApi from '../../api/jobApi'

vi.mock('../../api/jobApi', () => ({
  fetchJobLog: vi.fn(),
  fetchRunTokenUsage: vi.fn(),
}))

const baseNode: JobNode = {
  id: 1,
  job_id: 'current-job',
  node_key: 'memo-node',
  label: '复用节点',
  status: 'completed',
  stale_reason: '',
  error_message: '',
  created_at: '2026-07-01T00:00:00Z',
  started_at: '2026-07-01T00:00:01Z',
  finished_at: '2026-07-01T00:00:02Z',
  capability: 'memo-node',
  after: [],
  inputs: [],
  outputs: ['out.json'],
  execution_type: 'code',
  memoize: true,
}

const baseRun: NodeRun = {
  id: 10,
  job_id: 'current-job',
  node_key: 'memo-node',
  status: 'completed',
  started_at: '2026-07-01T00:00:01Z',
  finished_at: '2026-07-01T00:00:02Z',
  command_json: '[]',
  exit_code: 0,
  log_path: 'memo.log',
  error_message: '',
  run_dir: '',
  session_dir: '',
  runner: 'memo_hit',
  skill_version: '',
  skill: '',
}

const baseEvent: NonNullable<JobNode['memo_event']> = {
  event: 'memo_cache_defer',
  reason: 'storage_unavailable',
  execution_generation: 0,
  node_run_id: null,
  fingerprint_version: 1,
  fingerprint_hash: 'a'.repeat(64),
  node_execution_started: false,
  worker_claim_count: 0,
  sandbox_start_count: 0,
  business_external_http_count: 0,
  cache_write_attempted: false,
  occurrence_count: 2,
  first_seen_at: '2026-07-01T00:00:00Z',
  last_seen_at: '2026-07-01T00:00:03Z',
}

function renderPanel(node: JobNode, run?: NodeRun) {
  return render(
    <TestQueryProvider>
      <JobProgressPanel
        jobId="current-job"
        nodes={[node]}
        runs={run ? [run] : []}
      />
    </TestQueryProvider>
  )
}

describe('JobProgressPanel memo presentation', () => {
  beforeEach(() => {
    vi.mocked(jobApi.fetchRunTokenUsage).mockReset()
    vi.mocked(jobApi.fetchRunTokenUsage).mockImplementation(
      () => new Promise(() => {})
    )
  })

  it('groups hit actions and keeps provenance in an accessible dialog', async () => {
    const user = userEvent.setup()
    renderPanel(baseNode, {
      ...baseRun,
      memo_reuse: {
        entry_id: 'entry-1',
        source_job_id: 'deleted-cross-job-source-with-a-long-id',
        source_node_run_id: 44,
        source_execution_generation: 3,
        fingerprint_version: 1,
        fingerprint_hash: 'a'.repeat(64),
        node_execution_started: false,
        worker_claim_count: 0,
        sandbox_start_count: 0,
        business_external_http_count: 0,
      },
    })

    const trigger = screen.getByRole('button', { name: '缓存' })
    const log = screen.getByRole('button', { name: '日志' })
    const token = screen.getByRole('button', { name: 'Token' })
    const actions = screen.getByRole('group', { name: '节点运行操作' })
    expect(actions).toContainElement(trigger)
    expect(actions).toContainElement(log)
    expect(actions).toContainElement(token)
    expect(trigger).toHaveAttribute('aria-haspopup', 'dialog')
    expect(log).toHaveAttribute('aria-haspopup', 'dialog')
    expect(token).toHaveAttribute('aria-haspopup', 'dialog')
    const icons = actions.querySelectorAll('button > svg')
    expect(icons).toHaveLength(3)
    for (const icon of icons) {
      expect(icon).toHaveAttribute('aria-hidden', 'true')
      expect(icon).toHaveAttribute('focusable', 'false')
    }
    expect(trigger).toHaveAccessibleName('缓存')
    expect(log).toHaveAccessibleName('日志')
    expect(token).toHaveAccessibleName('Token')
    expect(actions).toHaveTextContent('缓存日志Token')
    expect(actions).not.toHaveTextContent('Token:')
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(document.querySelector('details')).toBeNull()
    expect(
      screen.queryByText('deleted-cross-job-source-with-a-long-id')
    ).not.toBeInTheDocument()

    await user.click(trigger)

    const dialog = screen.getByRole('dialog', { name: '缓存命中详情' })
    const title = within(dialog).getByText('缓存命中详情')
    expect(within(dialog).getByRole('heading')).toContainElement(title)
    expect(dialog).toHaveAttribute('aria-labelledby', title.id)
    expect(
      Array.from(
        document.querySelectorAll(`[id="${title.id}"]`),
        (element) => `${element.tagName}#${element.id}`
      )
    ).toEqual([`${title.tagName}#${title.id}`])
    expect(actions).not.toHaveTextContent(
      'deleted-cross-job-source-with-a-long-id'
    )
    expect(
      within(dialog).getByText('deleted-cross-job-source-with-a-long-id')
    ).toBeVisible()
    expect(within(dialog).getByText('#44')).toBeVisible()
    expect(within(dialog).getByTitle('a'.repeat(64))).toBeVisible()
    expect(within(dialog).getByText(/Runner: memo_hit/)).toHaveTextContent(
      'Worker 0 · 沙箱 0 · 业务外部 HTTP 0'
    )
    expect(within(dialog).queryByRole('link')).not.toBeInTheDocument()
    expect(within(dialog).getByText(/来源历史可能已删除/)).toBeVisible()

    const closeIcon = within(dialog).getByRole('button', {
      name: '关闭缓存命中详情',
    })
    const closeButton = within(dialog).getByRole('button', {
      name: '关闭',
    })
    await waitFor(() => expect(closeIcon).toHaveFocus())
    await user.tab()
    expect(closeButton).toHaveFocus()
    await user.tab()
    expect(closeIcon).toHaveFocus()
    await user.tab({ shift: true })
    expect(closeButton).toHaveFocus()
    await user.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(trigger).toHaveFocus()
    expect(screen.getByText('已完成')).toBeVisible()

    await user.keyboard('{Enter}')
    const reopened = screen.getByRole('dialog', { name: '缓存命中详情' })
    await user.click(within(reopened).getByRole('button', { name: '关闭' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(trigger).toHaveFocus()
  })

  it('keeps dialog ids unique and restores focus to each node trigger', async () => {
    const user = userEvent.setup()
    const reuse = {
      entry_id: 'entry-1',
      source_job_id: 'source',
      source_node_run_id: 44,
      source_execution_generation: 3,
      fingerprint_version: 1,
      fingerprint_hash: 'a'.repeat(64),
      node_execution_started: false,
      worker_claim_count: 0,
      sandbox_start_count: 0,
      business_external_http_count: 0,
    }
    render(
      <TestQueryProvider>
        <JobProgressPanel
          jobId="current-job"
          nodes={[
            baseNode,
            {
              ...baseNode,
              id: 2,
              node_key: 'memo-node-2',
              label: '第二复用节点',
            },
          ]}
          runs={[
            { ...baseRun, memo_reuse: reuse },
            {
              ...baseRun,
              id: 11,
              node_key: 'memo-node-2',
              memo_reuse: reuse,
            },
          ]}
        />
      </TestQueryProvider>
    )
    const triggers = screen.getAllByRole('button', {
      name: '缓存',
    })
    expect(triggers).toHaveLength(2)

    await user.click(triggers[0])
    const firstTitle = screen.getByText('缓存命中详情')
    await user.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(triggers[0]).toHaveFocus()

    await user.click(triggers[1])
    const secondTitle = screen.getByText('缓存命中详情')
    expect(secondTitle.id).not.toBe(firstTitle.id)
    const dialog = screen.getByRole('dialog', { name: '缓存命中详情' })
    await user.click(within(dialog).getByRole('button', { name: '关闭' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(triggers[1]).toHaveFocus()
  })

  it('does not show a hit badge when runner and provenance disagree', () => {
    renderPanel(baseNode, {
      ...baseRun,
      runner: 'local',
      memo_reuse: {
        entry_id: 'entry-1',
        source_job_id: 'source',
        source_node_run_id: 44,
        source_execution_generation: 3,
        fingerprint_version: 1,
        fingerprint_hash: 'a'.repeat(64),
        node_execution_started: false,
        worker_claim_count: 0,
        sandbox_start_count: 0,
        business_external_http_count: 0,
      },
    })
    expect(screen.queryByText('缓存')).not.toBeInTheDocument()
  })

  it('keeps store failure separate from real node completion', () => {
    renderPanel(
      {
        ...baseNode,
        memo_event: {
          ...baseEvent,
          event: 'memo_cache_store_failed',
          reason: 'TimeoutError',
          node_run_id: 10,
          node_execution_started: true,
          cache_write_attempted: true,
        },
      },
      { ...baseRun, runner: 'local' }
    )

    expect(screen.getByRole('alert')).toHaveTextContent(
      '真实执行完成 · 缓存写入失败'
    )
    expect(screen.getByText(/旧缓存条目保留/)).toBeInTheDocument()
    expect(screen.queryByText('缓存')).not.toBeInTheDocument()
  })

  it('does not attach a historical store failure to a later successful run', () => {
    renderPanel(
      {
        ...baseNode,
        memo_event: {
          ...baseEvent,
          event: 'memo_cache_store_failed',
          reason: 'TimeoutError',
          node_run_id: 10,
          node_execution_started: true,
          cache_write_attempted: true,
        },
      },
      { ...baseRun, id: 11, runner: 'local' }
    )

    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(screen.queryByText(/缓存写入失败/)).not.toBeInTheDocument()
  })

  it('does not attach a store failure with no run identity', () => {
    renderPanel(
      {
        ...baseNode,
        memo_event: {
          ...baseEvent,
          event: 'memo_cache_store_failed',
          reason: 'TimeoutError',
          node_run_id: null,
          node_execution_started: true,
          cache_write_attempted: true,
        },
      },
      { ...baseRun, id: 11, runner: 'local' }
    )

    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('shows reason, age and occurrence count for the same run store failure', () => {
    renderPanel(
      {
        ...baseNode,
        memo_event: {
          ...baseEvent,
          event: 'memo_cache_store_failed',
          reason: 'EntryCollision',
          node_run_id: 11,
          node_execution_started: true,
          cache_write_attempted: true,
          occurrence_count: 4,
          last_seen_at: '2026-07-02T00:00:00Z',
        },
      },
      { ...baseRun, id: 11, runner: 'local' }
    )

    expect(screen.getByRole('alert')).toHaveTextContent(/EntryCollision/)
    expect(screen.getByText(/最近记录：/)).toBeInTheDocument()
    expect(screen.getByText(/同类 4 次/)).toBeInTheDocument()
  })

  it('presents pre-dispatch defer with zero execution and event age', () => {
    renderPanel(
      {
        ...baseNode,
        status: 'pending',
        started_at: null,
        finished_at: null,
        memo_event: baseEvent,
      },
      undefined
    )

    expect(
      screen.getByText('缓存状态未知 · 本次查询已延后')
    ).toBeInTheDocument()
    expect(
      screen.getByText(/真实执行 0 · Worker 0 · 沙箱 0 · 业务外部 HTTP 0/)
    ).toBeInTheDocument()
    expect(screen.getByText(/同类 2 次/)).toBeInTheDocument()
    expect(screen.getByText(/这不是持久的延后状态/)).toBeInTheDocument()
  })

  it.each([
    ['running', '运行中'],
    ['completed', '已完成'],
  ])(
    'supersedes a historical defer when the current attempt is %s',
    (status, statusLabel) => {
      renderPanel(
        {
          ...baseNode,
          status,
          started_at: '2026-07-01T00:00:04Z',
          finished_at: status === 'completed' ? '2026-07-01T00:00:05Z' : null,
          memo_event: baseEvent,
        },
        {
          ...baseRun,
          id: 11,
          status,
          runner: 'local',
          started_at: '2026-07-01T00:00:04Z',
          finished_at: status === 'completed' ? '2026-07-01T00:00:05Z' : null,
        }
      )

      expect(
        screen.queryByText('缓存状态未知 · 本次查询已延后')
      ).not.toBeInTheDocument()
      expect(screen.queryByText(/真实执行 0 · Worker/)).not.toBeInTheDocument()
      expect(screen.getByText(statusLabel)).toBeInTheDocument()
    }
  )

  it('keeps defer when the available run predates the event', () => {
    renderPanel(
      { ...baseNode, status: 'pending', memo_event: baseEvent },
      { ...baseRun, runner: 'local', started_at: '2026-07-01T00:00:02Z' }
    )

    expect(
      screen.getByText('缓存状态未知 · 本次查询已延后')
    ).toBeInTheDocument()
  })

  it('does not resolve publication ambiguity from a later run', () => {
    renderPanel(
      {
        ...baseNode,
        status: 'running',
        memo_event: {
          ...baseEvent,
          event: 'memo_cache_publication_unknown',
        },
      },
      {
        ...baseRun,
        id: 11,
        status: 'running',
        runner: 'local',
        started_at: '2026-07-01T00:00:04Z',
        finished_at: null,
      }
    )

    expect(screen.getByText('缓存发布结果未知')).toBeInTheDocument()
  })

  it('does not hide a matching run store failure behind the defer guard', () => {
    renderPanel(
      {
        ...baseNode,
        memo_event: {
          ...baseEvent,
          event: 'memo_cache_store_failed',
          node_run_id: 10,
          node_execution_started: true,
          cache_write_attempted: true,
          last_seen_at: '2026-07-01T00:00:00Z',
        },
      },
      { ...baseRun, runner: 'local' }
    )

    expect(screen.getByRole('alert')).toHaveTextContent(
      '真实执行完成 · 缓存写入失败'
    )
  })

  it('retains publication ambiguity instead of claiming durable pending', () => {
    renderPanel(
      {
        ...baseNode,
        status: 'pending',
        memo_event: {
          ...baseEvent,
          event: 'memo_cache_publication_unknown',
          reason: 'reconciliation_unavailable',
        },
      },
      undefined
    )

    expect(screen.getByText('缓存发布结果未知')).toBeInTheDocument()
    expect(screen.getByText(/可能已提交或已回滚/)).toBeInTheDocument()
    expect(screen.queryByText('缓存')).not.toBeInTheDocument()
  })

  it('shows a definite miss without claiming a later store result', () => {
    renderPanel(
      {
        ...baseNode,
        status: 'running',
        memo_event: {
          ...baseEvent,
          event: 'memo_cache_miss',
          reason: 'no_active_entry',
          node_run_id: 10,
        },
      },
      { ...baseRun, runner: 'local', status: 'running', finished_at: null }
    )

    expect(screen.getByText('确定 miss · 本次未复用旧产物')).toBeInTheDocument()
    expect(
      screen.getByText(/后续真实执行是否成功、缓存是否写入/)
    ).toBeInTheDocument()
  })

  it('keeps the legacy presentation when no public memo evidence exists', () => {
    renderPanel(baseNode, { ...baseRun, runner: 'local', memo_reuse: null })
    expect(screen.queryByText('缓存')).not.toBeInTheDocument()
    expect(screen.queryByText(/memo_cache/)).not.toBeInTheDocument()
    expect(
      screen.getByRole('group', { name: '节点运行操作' })
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '日志' })).toBeVisible()
    expect(screen.getByRole('button', { name: 'Token' })).toBeVisible()
  })
})

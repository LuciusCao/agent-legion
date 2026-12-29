import {
  render,
  screen,
  fireEvent,
  waitFor,
  within,
} from '@testing-library/react'
import { describe, it, expect, vi } from 'vitest'
import { NodeDetailsPanel } from './NodeDetailsPanel'
import type { DagNodeData } from './dag/DagNode'
import type { components } from '../generated/api'

const baseData: DagNodeData = {
  label: 'generate_summary',
  status: 'running',
  duration: 4.2,
  executionType: 'code',
  inputs: ['keywords.json'],
  outputs: ['summary.json', 'report.md'],
}

const baseRun: components['schemas']['NodeRunResponse'] = {
  id: 42,
  status: 'running',
  started_at: '2026-06-17T13:45:02Z',
  exit_code: null,
  error_message: '',
  command_json: '{}',
  job_id: 'job-1',
  log_path: '/tmp/log',
  node_key: 'generate_summary',
  run_dir: '/tmp/run',
  session_dir: '/tmp/session',
  runner: '',
  skill_version: '',
  skill: '',
}

describe('NodeDetailsPanel', () => {
  it('renders node details and log button', () => {
    render(
      <NodeDetailsPanel
        nodeKey="generate_summary"
        data={baseData}
        latestRun={baseRun}
        onViewLogs={vi.fn()}
      />
    )
    expect(screen.getByText('generate_summary')).toBeInTheDocument()
    expect(screen.getByText('执行类型')).toBeInTheDocument()
    expect(screen.getByText('code')).toBeInTheDocument()
    expect(screen.getByText('keywords.json')).toBeInTheDocument()
    expect(screen.getByText('summary.json')).toBeInTheDocument()
    expect(screen.getByText('查看日志')).toBeInTheDocument()
  })

  it('calls onViewLogs when log button clicked', () => {
    const onViewLogs = vi.fn()
    render(
      <NodeDetailsPanel
        nodeKey="generate_summary"
        data={baseData}
        latestRun={null}
        onViewLogs={onViewLogs}
      />
    )
    fireEvent.click(screen.getByText('查看日志'))
    expect(onViewLogs).toHaveBeenCalledWith('generate_summary')
  })

  it('shows em dash when inputs and outputs are empty', () => {
    render(
      <NodeDetailsPanel
        nodeKey="generate_summary"
        data={{ ...baseData, inputs: [], outputs: [] }}
        latestRun={null}
        onViewLogs={vi.fn()}
      />
    )
    expect(screen.getAllByText('—')).toHaveLength(2)
  })

  it.each([
    ['pending', 'radio_button_unchecked', '等待中'],
    ['running', 'hourglass_empty', '运行中'],
    ['completed', 'check_circle', '已完成'],
    ['failed', 'error', '失败'],
    ['stale', 'warning', '需重跑'],
    ['ready', 'play_circle', '就绪'],
    ['not_applicable', 'block', '不适用'],
  ] as const)(
    'renders %s status with icon %s and label %s',
    (status, icon, label) => {
      void icon
      render(
        <NodeDetailsPanel
          nodeKey="generate_summary"
          data={{ ...baseData, status }}
          latestRun={null}
          onViewLogs={vi.fn()}
        />
      )
      expect(screen.getByTestId(`node-icon-${status}`)).toBeInTheDocument()
      expect(screen.getByText(label)).toBeInTheDocument()
    }
  )

  it('still shows log button when latestRun is absent', () => {
    render(
      <NodeDetailsPanel
        nodeKey="generate_summary"
        data={baseData}
        latestRun={null}
        onViewLogs={vi.fn()}
      />
    )
    const button = screen.getByText('查看日志')
    expect(button).toBeInTheDocument()
    expect(button).toHaveAttribute('type', 'button')
  })

  it('shows public cache-hit provenance in a dialog on request', async () => {
    render(
      <NodeDetailsPanel
        nodeKey="generate_summary"
        data={{ ...baseData, status: 'completed' }}
        latestRun={{
          ...baseRun,
          status: 'completed',
          runner: 'memo_hit',
          memo_reuse: {
            entry_id: 'entry-1',
            source_job_id: 'deleted-source-job',
            source_node_run_id: 41,
            source_execution_generation: 2,
            fingerprint_version: 1,
            fingerprint_hash: 'a'.repeat(64),
            node_execution_started: false,
            worker_claim_count: 0,
            sandbox_start_count: 0,
            business_external_http_count: 0,
          },
        }}
        onViewLogs={vi.fn()}
      />
    )

    const trigger = screen.getByRole('button', { name: '缓存命中' })
    expect(screen.queryByText('deleted-source-job')).not.toBeInTheDocument()
    expect(screen.queryByText('#41')).not.toBeInTheDocument()
    expect(screen.queryByText(/Runner: memo_hit/)).not.toBeInTheDocument()

    fireEvent.click(trigger)
    const dialog = screen.getByRole('dialog', { name: '缓存命中详情' })
    expect(within(dialog).getByText('deleted-source-job')).toBeVisible()
    expect(within(dialog).getByText('#41')).toBeVisible()
    expect(within(dialog).getByText(/Runner: memo_hit/)).toBeVisible()
    expect(within(dialog).queryByRole('link')).not.toBeInTheDocument()

    fireEvent.click(within(dialog).getByRole('button', { name: '关闭' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(screen.queryByText('deleted-source-job')).not.toBeInTheDocument()
    expect(screen.queryByText('#41')).not.toBeInTheDocument()
    expect(screen.queryByText(/Runner: memo_hit/)).not.toBeInTheDocument()
  })

  it('shows the runner in the latest run card when present', () => {
    render(
      <NodeDetailsPanel
        nodeKey="generate_summary"
        data={baseData}
        latestRun={{
          id: 3,
          status: 'completed',
          started_at: '2026-07-18 10:00:00.000000',
          exit_code: 0,
          error_message: '',
          runner: 'mac-mini-3',
          skill_version: '',
        }}
        onViewLogs={vi.fn()}
      />
    )
    expect(screen.getByText(/mac-mini-3/)).toBeInTheDocument()
  })

  it('omits the runner badge when empty', () => {
    render(
      <NodeDetailsPanel
        nodeKey="generate_summary"
        data={baseData}
        latestRun={{
          id: 3,
          status: 'completed',
          started_at: '2026-07-18 10:00:00.000000',
          exit_code: 0,
          error_message: '',
          runner: '',
          skill_version: '',
        }}
        onViewLogs={vi.fn()}
      />
    )
    expect(screen.queryByText(/Runner/)).not.toBeInTheDocument()
  })

  it('shows the skill version in the latest run card when present (#410)', () => {
    render(
      <NodeDetailsPanel
        nodeKey="generate_summary"
        data={baseData}
        latestRun={{
          ...baseRun,
          skill_version: 'latest@abc123def456',
        }}
        onViewLogs={vi.fn()}
      />
    )
    expect(
      screen.getByText('Skill 版本：latest@abc123def456')
    ).toBeInTheDocument()
  })

  it('omits the skill version when empty (#410)', () => {
    render(
      <NodeDetailsPanel
        nodeKey="generate_summary"
        data={baseData}
        latestRun={{ ...baseRun, skill_version: '' }}
        onViewLogs={vi.fn()}
      />
    )
    expect(screen.queryByText(/Skill 版本/)).not.toBeInTheDocument()
  })

  it('renders error_message when latestRun has one', () => {
    render(
      <NodeDetailsPanel
        nodeKey="generate_summary"
        data={{ ...baseData, status: 'failed' }}
        latestRun={{ ...baseRun, status: 'failed', error_message: 'disk full' }}
        onViewLogs={vi.fn()}
      />
    )
    expect(screen.getByText('disk full')).toBeInTheDocument()
  })
})

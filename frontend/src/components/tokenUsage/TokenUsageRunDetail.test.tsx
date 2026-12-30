import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ReactElement } from 'react'
import { TokenUsageRunDetail } from './TokenUsageRunDetail'
import * as jobApi from '../../api/jobApi'
import type { NodeRun } from '../../types/jobTypes'
import { TestQueryProvider } from '../../testing/testQueryClient'

vi.mock('../../api/jobApi', () => ({
  fetchRunTokenUsage: vi.fn(),
}))

const mockFetchRunTokenUsage = vi.mocked(jobApi.fetchRunTokenUsage)

function makeRun(status: string): NodeRun {
  return {
    id: 1,
    job_id: 'j1',
    node_key: 'extract',
    status,
    command_json: '',
    error_message: '',
    log_path: '',
    run_dir: '',
    runner: 'pi',
    session_dir: '',
    started_at: '2026-07-22 02:00:00',
    skill_version: '',
    skill: '',
  }
}

const mockUsageResponse = {
  job_id: 'j1',
  run_id: 1,
  usage: {
    node_run_id: 1,
    node_key: 'extract',
    provider: 'openai',
    model: 'gpt-4o',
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
}

function renderWithClient(ui: ReactElement) {
  return render(<TestQueryProvider>{ui}</TestQueryProvider>)
}

async function openTokenDialog() {
  const user = userEvent.setup()
  await user.click(screen.getByRole('button', { name: 'Token' }))
  const dialog = screen.getByRole('dialog', { name: 'Token 用量' })
  await waitFor(() =>
    expect(
      within(dialog).getByRole('button', { name: '关闭Token 用量' })
    ).toHaveFocus()
  )
  return dialog
}

describe('TokenUsageRunDetail', () => {
  beforeEach(() => {
    mockFetchRunTokenUsage.mockReset()
  })

  it('keeps token totals and cost out of the compact trigger', async () => {
    mockFetchRunTokenUsage.mockResolvedValue(mockUsageResponse)

    renderWithClient(
      <TokenUsageRunDetail jobId="j1" run={makeRun('completed')} />
    )
    const trigger = screen.getByRole('button', { name: 'Token' })
    expect(trigger).toHaveAttribute('aria-haspopup', 'dialog')
    expect(trigger.querySelectorAll('svg')).toHaveLength(1)
    expect(trigger.querySelector('svg')).toHaveAttribute('aria-hidden', 'true')
    expect(trigger.querySelector('svg')).toHaveAttribute('focusable', 'false')
    expect(trigger).toHaveAccessibleName('Token')
    expect(screen.queryByText(/Token: 1,250/)).not.toBeInTheDocument()
    expect(screen.queryByText(/USD 0.0081/)).not.toBeInTheDocument()

    await openTokenDialog()
    const dialog = screen.getByRole('dialog', { name: 'Token 用量' })
    expect(await screen.findByText('1,250')).toBeInTheDocument()
    expect(screen.getByText('USD 0.0081')).toBeInTheDocument()
    expect(dialog).toBeInTheDocument()
    expect(mockFetchRunTokenUsage).toHaveBeenCalledTimes(1)
    expect(mockFetchRunTokenUsage).toHaveBeenCalledWith(
      'j1',
      1,
      expect.any(AbortSignal)
    )
  })

  it('opens a dialog with provider, model, skill version and breakdowns', async () => {
    mockFetchRunTokenUsage.mockResolvedValue(mockUsageResponse)

    renderWithClient(
      <TokenUsageRunDetail jobId="j1" run={makeRun('completed')} />
    )
    await waitFor(() => {
      expect(mockFetchRunTokenUsage).toHaveBeenCalledWith(
        'j1',
        1,
        expect.any(AbortSignal)
      )
    })

    await openTokenDialog()

    expect(screen.getByText('openai / gpt-4o')).toBeInTheDocument()
    expect(screen.getByText('v1.2.3')).toBeInTheDocument()
    expect(screen.getByText('5')).toBeInTheDocument()

    expect(screen.getByText('1,000')).toBeInTheDocument()
    expect(screen.getByText('200')).toBeInTheDocument()
    expect(screen.getByText('50')).toBeInTheDocument()

    expect(screen.getAllByText('USD 0.0050').length).toBeGreaterThanOrEqual(1)
    expect(screen.getAllByText('USD 0.0030').length).toBeGreaterThanOrEqual(1)
    expect(screen.getAllByText('USD 0.0001').length).toBeGreaterThanOrEqual(1)
    expect(screen.getAllByText('USD 0.0081').length).toBeGreaterThanOrEqual(1)
  })

  it('shows incomplete warning when usage is not complete', async () => {
    mockFetchRunTokenUsage.mockResolvedValue({
      ...mockUsageResponse,
      usage: { ...mockUsageResponse.usage, is_complete: false },
    })

    renderWithClient(
      <TokenUsageRunDetail jobId="j1" run={makeRun('completed')} />
    )
    await waitFor(() => {
      expect(mockFetchRunTokenUsage).toHaveBeenCalledWith(
        'j1',
        1,
        expect.any(AbortSignal)
      )
    })

    await openTokenDialog()

    expect(screen.getByText('部分 token 数据可能不完整')).toBeInTheDocument()
  })

  it('shows missing usage message with backend reason', async () => {
    mockFetchRunTokenUsage.mockResolvedValue({
      job_id: 'j1',
      run_id: 1,
      usage: null,
      reason: 'no token usage recorded for run',
    })

    renderWithClient(
      <TokenUsageRunDetail jobId="j1" run={makeRun('completed')} />
    )
    await waitFor(() => {
      expect(mockFetchRunTokenUsage).toHaveBeenCalledWith(
        'j1',
        1,
        expect.any(AbortSignal)
      )
    })

    await openTokenDialog()

    expect(
      screen.getByText('no token usage recorded for run')
    ).toBeInTheDocument()
  })

  it('shows missing usage message when fetch fails', async () => {
    mockFetchRunTokenUsage.mockRejectedValue(new Error('network error'))

    renderWithClient(
      <TokenUsageRunDetail jobId="j1" run={makeRun('completed')} />
    )
    await waitFor(() => {
      expect(mockFetchRunTokenUsage).toHaveBeenCalledWith(
        'j1',
        1,
        expect.any(AbortSignal)
      )
    })

    await openTokenDialog()
    expect(await screen.findByText('无 token 数据')).toBeInTheDocument()
  })

  it('shows which provider/model is missing pricing', async () => {
    mockFetchRunTokenUsage.mockResolvedValue({
      ...mockUsageResponse,
      usage: {
        ...mockUsageResponse.usage,
        provider: 'gateway',
        model: 'unpriced-model',
        cost: null,
        pricing_missing: true,
      },
    })

    renderWithClient(
      <TokenUsageRunDetail jobId="j1" run={makeRun('completed')} />
    )
    await waitFor(() => {
      expect(mockFetchRunTokenUsage).toHaveBeenCalledWith(
        'j1',
        1,
        expect.any(AbortSignal)
      )
    })

    await openTokenDialog()

    expect(
      screen.getByText('gateway / unpriced-model 缺少定价配置')
    ).toBeInTheDocument()
    expect(screen.queryByText('费用明细')).not.toBeInTheDocument()
  })

  it('shows the loading state inside the dialog', async () => {
    mockFetchRunTokenUsage.mockImplementation(() => new Promise(() => {}))

    renderWithClient(
      <TokenUsageRunDetail jobId="j1" run={makeRun('completed')} />
    )

    expect(screen.queryByText('Token 用量...')).not.toBeInTheDocument()
    await openTokenDialog()
    expect(screen.getByText('Token 用量...')).toBeInTheDocument()
  })

  it('refetches and updates an open dialog when run status changes', async () => {
    mockFetchRunTokenUsage.mockResolvedValue({
      job_id: 'j1',
      run_id: 1,
      usage: null,
      reason: null,
    })

    const { rerender } = renderWithClient(
      <TokenUsageRunDetail jobId="j1" run={makeRun('running')} />
    )
    await openTokenDialog()
    expect(await screen.findByText('无 token 数据')).toBeInTheDocument()

    mockFetchRunTokenUsage.mockResolvedValue(mockUsageResponse)
    rerender(
      <TestQueryProvider>
        <TokenUsageRunDetail jobId="j1" run={makeRun('completed')} />
      </TestQueryProvider>
    )

    expect(await screen.findByText('openai / gpt-4o')).toBeInTheDocument()
    expect(screen.getByText('1,250')).toBeInTheDocument()
    expect(screen.queryByText('无 token 数据')).not.toBeInTheDocument()
    expect(mockFetchRunTokenUsage).toHaveBeenCalledTimes(2)
    expect(mockFetchRunTokenUsage).toHaveBeenLastCalledWith(
      'j1',
      1,
      expect.any(AbortSignal)
    )
  })
})

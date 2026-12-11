import { describe, expect, it, vi, type Mock } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { JobActionBar } from './JobActionBar'
import { TestQueryProvider } from '../../testing/testQueryClient'
import { makeJob } from '../../testing/fixtures'
import styles from './JobActionBarBatch.module.css'

function renderExecutionBar({
  jobs = [
    makeJob({ id: 'running', status: 'running' }),
    makeJob({ id: 'paused', status: 'paused' }),
    makeJob({ id: 'completed', status: 'completed' }),
  ],
  selectedCount = jobs.length,
  allMatchingCount = null as number | null,
  allMatchingJobsLoaded = null as boolean | null,
  allMatchingCountKnown = null as boolean | null,
  loading = false,
  withApproval = false,
  onPause = vi.fn<() => void>(),
  onResume = vi.fn<() => void>(),
  onDelete = vi.fn<() => void>(),
}: {
  jobs?: ReturnType<typeof makeJob>[]
  selectedCount?: number
  allMatchingCount?: number | null
  allMatchingJobsLoaded?: boolean | null
  allMatchingCountKnown?: boolean | null
  loading?: boolean
  withApproval?: boolean
  onPause?: Mock<() => void>
  onResume?: Mock<() => void>
  onDelete?: Mock<() => void>
} = {}) {
  render(
    <JobActionBar
      jobs={jobs}
      mode="batch"
      selectedCount={selectedCount}
      allMatchingCount={allMatchingCount}
      allMatchingJobsLoaded={allMatchingJobsLoaded}
      allMatchingCountKnown={allMatchingCountKnown}
      loading={loading}
      onApproval={withApproval ? vi.fn() : undefined}
      onPause={onPause}
      onResume={onResume}
      onRerun={vi.fn()}
      onRunTo={vi.fn()}
      onPackage={vi.fn()}
      onClearPacked={vi.fn()}
      onDelete={onDelete}
      onUpgradeWorkflow={vi.fn()}
    />,
    { wrapper: TestQueryProvider }
  )
  return { onPause, onResume, onDelete }
}

describe('JobActionBar state-aware pause and resume', () => {
  it('shows a mixed split button and submits only the selected direction', async () => {
    const user = userEvent.setup()
    const { onPause, onResume } = renderExecutionBar()

    expect(screen.getByRole('button', { name: '暂停' })).toBeEnabled()
    expect(
      screen.getByRole('button', { name: '展开暂停或恢复选项' })
    ).toBeEnabled()
    expect(screen.getByRole('note')).toHaveTextContent(
      '可暂停 1 项 · 可恢复 1 项 · 其他 1 项'
    )

    await user.click(screen.getByRole('button', { name: '展开暂停或恢复选项' }))
    const menu = screen.getByRole('menu')
    expect(menu).toHaveTextContent('暂停可暂停项')
    expect(menu).toHaveTextContent('1 项')
    expect(menu).toHaveTextContent('恢复已暂停项')
    await user.click(screen.getByRole('menuitem', { name: /恢复已暂停项/ }))
    expect(onResume).toHaveBeenCalledTimes(1)
    expect(onPause).not.toHaveBeenCalled()
  })

  it('shows only pause when pause is the unique loaded direction', async () => {
    const user = userEvent.setup()
    const { onPause, onResume } = renderExecutionBar({
      jobs: [
        makeJob({ id: 'running', status: 'running' }),
        makeJob({ id: 'waiting', status: 'awaiting_approval' }),
        makeJob({ id: 'done', status: 'completed' }),
      ],
    })

    await user.click(screen.getByRole('button', { name: '暂停' }))
    expect(onPause).toHaveBeenCalledTimes(1)
    expect(onResume).not.toHaveBeenCalled()
    expect(
      screen.queryByRole('button', { name: '展开暂停或恢复选项' })
    ).not.toBeInTheDocument()
    expect(screen.getByRole('note')).toHaveTextContent(
      '可暂停 2 项 · 其他 1 项将跳过'
    )
  })

  it('shows only resume when every actionable loaded job is paused', async () => {
    const user = userEvent.setup()
    const { onPause, onResume } = renderExecutionBar({
      jobs: [
        makeJob({ id: 'paused-1', status: 'paused' }),
        makeJob({ id: 'paused-2', status: 'paused' }),
      ],
    })

    await user.click(screen.getByRole('button', { name: '恢复' }))
    expect(onResume).toHaveBeenCalledTimes(1)
    expect(onPause).not.toHaveBeenCalled()
    expect(
      screen.queryByRole('button', { name: '展开暂停或恢复选项' })
    ).not.toBeInTheDocument()
  })

  it('displays a visible reason and preserves target_reached outside ordinary resume', () => {
    renderExecutionBar({
      jobs: [
        makeJob({ id: 'done', status: 'completed' }),
        makeJob({ id: 'failed', status: 'failed' }),
        makeJob({
          id: 'target',
          status: 'paused',
          execution_control: {
            paused: true,
            pause_reason: 'target_reached',
            mode: 'until_node',
            target_node_key: 'review',
          },
        }),
      ],
    })

    expect(screen.getByRole('button', { name: '暂停 / 恢复' })).toBeDisabled()
    expect(screen.getByRole('note')).toHaveTextContent('没有可暂停或可恢复项')
    expect(
      screen.queryByRole('button', { name: '恢复' })
    ).not.toBeInTheDocument()
  })

  it('keeps both directions server-determined for a known cross-page selection', async () => {
    const user = userEvent.setup()
    renderExecutionBar({
      jobs: [makeJob({ id: 'done', status: 'completed' })],
      selectedCount: 20,
      allMatchingCount: 20,
      allMatchingJobsLoaded: false,
      allMatchingCountKnown: true,
    })

    expect(screen.getByRole('note')).not.toHaveTextContent('可暂停 0 项')
    await user.click(screen.getByRole('button', { name: '展开暂停或恢复选项' }))
    expect(screen.getByRole('menu')).toHaveTextContent('服务端判定')
    expect(screen.getByRole('menuitem', { name: /暂停可暂停项/ })).toBeEnabled()
    expect(screen.getByRole('menuitem', { name: /恢复已暂停项/ })).toBeEnabled()
  })

  it('does not fabricate counts or disable an unknown nonempty selection', async () => {
    const user = userEvent.setup()
    renderExecutionBar({
      jobs: [],
      selectedCount: 0,
      allMatchingCount: 0,
      allMatchingJobsLoaded: false,
      allMatchingCountKnown: false,
    })

    expect(screen.getByText('已选择筛选命中任务')).toBeInTheDocument()
    expect(screen.queryByText('已选择 0 项')).not.toBeInTheDocument()
    expect(screen.getByRole('note')).toHaveTextContent('筛选总数待确认')
    await user.click(screen.getByRole('button', { name: '展开暂停或恢复选项' }))
    expect(screen.getAllByText('服务端判定')).toHaveLength(2)
  })

  it('disables execution controls for an actually empty loaded selection', () => {
    renderExecutionBar({ jobs: [], selectedCount: 0 })
    expect(screen.getByRole('button', { name: '暂停 / 恢复' })).toBeDisabled()
    expect(screen.getByRole('note')).toHaveTextContent('请先选择至少一个任务')
  })

  it('returns focus to the split trigger after Escape', async () => {
    const user = userEvent.setup()
    renderExecutionBar()
    const toggle = screen.getByRole('button', {
      name: '展开暂停或恢复选项',
    })

    await user.click(toggle)
    expect(screen.getByRole('menu')).toBeInTheDocument()
    await user.keyboard('{Escape}')
    expect(screen.queryByRole('menu')).not.toBeInTheDocument()
    expect(toggle).toHaveFocus()
  })
})

describe('JobActionBar overflow actions', () => {
  it('keeps four primary entries and moves low-frequency actions into more', async () => {
    const user = userEvent.setup()
    const { onDelete } = renderExecutionBar({
      jobs: [makeJob({ id: 'awaiting', status: 'awaiting_approval' })],
      withApproval: true,
    })

    for (const name of ['批量审批', '暂停', '重跑', '更多']) {
      expect(screen.getByRole('button', { name })).toBeVisible()
    }
    for (const name of ['通过', '终止', '恢复', '运行到', '打包', '删除']) {
      expect(screen.queryByRole('button', { name })).not.toBeInTheDocument()
    }
    expect(
      screen
        .getByTestId('job-action-bar')
        .querySelector(`.${styles.batchActions}`)
    ).not.toBeNull()

    await user.click(screen.getByRole('button', { name: '更多' }))
    for (const name of [
      /升级 workflow/,
      /运行到/,
      /^打包/,
      /清空打包状态/,
      /删除/,
    ]) {
      expect(screen.getByRole('menuitem', { name })).toBeInTheDocument()
    }
    await user.click(screen.getByRole('menuitem', { name: /删除/ }))
    expect(onDelete).toHaveBeenCalledTimes(1)
  })

  it('keeps run-to disabled with next-step guidance for cross-page filters', async () => {
    const user = userEvent.setup()
    renderExecutionBar({
      jobs: [makeJob({ id: 'failed', status: 'failed' })],
      selectedCount: 20,
      allMatchingCount: 20,
      allMatchingJobsLoaded: false,
      allMatchingCountKnown: true,
    })

    await user.click(screen.getByRole('button', { name: '更多' }))
    const runTo = screen.getByRole('menuitem', { name: /运行到/ })
    expect(runTo).toHaveAttribute('aria-disabled', 'true')
    expect(runTo).toHaveTextContent('请改为逐项选择')
  })
})

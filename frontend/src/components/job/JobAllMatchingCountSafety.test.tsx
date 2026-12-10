import { describe, expect, it, vi, type Mock } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { TestQueryProvider } from '../../testing/testQueryClient'
import { makeJob } from '../../testing/fixtures'
import { JobActionBar } from './JobActionBar'
import { JobAllMatchingUpgradeDialog } from './JobAllMatchingUpgradeDialog'

vi.mock('./useBatchRerunPreview', () => ({
  useBatchRerunPreview: () => ({ data: undefined }),
}))

function renderSafetyBar({
  jobs = [makeJob({ id: 'j1', status: 'failed' })],
  selectedCount = 12,
  allMatchingCount = 12,
  onRerun = vi.fn<() => void>(),
  onUpgradeWorkflow = vi.fn<() => void>(),
}: {
  jobs?: ReturnType<typeof makeJob>[]
  selectedCount?: number
  allMatchingCount?: number
  onRerun?: Mock<() => void>
  onUpgradeWorkflow?: Mock<() => void>
} = {}) {
  render(
    <JobActionBar
      jobs={jobs}
      mode="batch"
      selectedCount={selectedCount}
      allMatchingCount={allMatchingCount}
      allMatchingJobsLoaded={false}
      allMatchingCountKnown={false}
      onRerun={onRerun}
      onPackage={vi.fn()}
      onDelete={vi.fn()}
      onUpgradeWorkflow={onUpgradeWorkflow}
    />,
    { wrapper: TestQueryProvider }
  )
  return { onRerun, onUpgradeWorkflow }
}

describe('all-matching selections with unknown totals', () => {
  it('blocks unknown-zero clean upgrades at the menu instead of showing a zero-count dialog', async () => {
    const user = userEvent.setup()
    const { onUpgradeWorkflow } = renderSafetyBar({
      jobs: [],
      selectedCount: 0,
      allMatchingCount: 0,
    })

    await user.click(screen.getByRole('button', { name: '更多' }))
    expect(
      screen.getByRole('menuitem', { name: '升级 workflow' })
    ).toHaveAttribute('aria-disabled', 'true')
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(onUpgradeWorkflow).not.toHaveBeenCalled()
  })

  it('also blocks unknown-zero upgrades at the confirmation button', () => {
    const onConfirm = vi.fn()
    render(
      <JobAllMatchingUpgradeDialog
        open
        count={0}
        countKnown={false}
        confirmDisabled
        onClose={vi.fn()}
        onConfirm={onConfirm}
      />
    )

    expect(screen.getByRole('dialog')).toHaveTextContent('总数待确认')
    expect(screen.getByRole('dialog')).not.toHaveTextContent('0 个 job')
    expect(screen.getByRole('button', { name: '确认升级' })).toBeDisabled()
    expect(onConfirm).not.toHaveBeenCalled()
  })

  it('keeps filter-based upgrades available with an indeterminate total instead of a loaded lower bound', async () => {
    const user = userEvent.setup()
    const { onUpgradeWorkflow } = renderSafetyBar()

    await user.click(screen.getByRole('button', { name: '更多' }))
    await user.click(screen.getByRole('menuitem', { name: '升级 workflow' }))
    const dialog = screen.getByRole('dialog', { name: '确认升级 workflow' })
    expect(dialog).toHaveTextContent('总数待确认')
    expect(dialog).not.toHaveTextContent('12 个 job')

    await user.click(screen.getByRole('button', { name: '确认升级' }))
    expect(onUpgradeWorkflow).toHaveBeenCalledWith(undefined, 'clean')
  })

  it('keeps filter-based reruns available without presenting a loaded lower bound as the total', async () => {
    const user = userEvent.setup()
    const { onRerun } = renderSafetyBar()

    await user.click(screen.getByRole('button', { name: '重跑' }))
    const dialog = screen.getByRole('dialog', { name: '批量重跑' })
    expect(dialog).toHaveTextContent('总数待确认')
    expect(dialog).not.toHaveTextContent('12 个 job')

    await user.click(screen.getByRole('button', { name: '确认重跑' }))
    expect(onRerun).toHaveBeenCalledWith(null, true, undefined, undefined)
  })

  it('preserves the existing disabled rerun guard for a zero display count', () => {
    renderSafetyBar({ jobs: [], selectedCount: 0, allMatchingCount: 0 })
    expect(screen.getByRole('button', { name: '重跑' })).toBeDisabled()
  })
})

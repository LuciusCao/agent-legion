import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import { TaskCard } from './TaskCard'
import type { TaskCardModel } from './taskCardModel'

const baseCard = {
  kind: 'job-batch-op',
  id: 'op-unknown',
  icon: 'pause',
  title: '批量暂停',
  subtitle: '执行控制',
  status: 'running',
  refLabel: '操作',
  refId: 'op-op-unknown',
  startedAt: null,
  finishedAt: null,
  processed: 10,
  total: 1000,
  selectionComplete: false,
  okCount: 8,
  okLabel: '暂停',
  skippedCount: 2,
  skipNote: '',
  failedCount: 0,
  failedLowerBound: false,
  reasons: [],
  downloadUrl: null,
  controllable: true,
  errorMessage: '',
  createdBy: 'tester',
  archivedAt: null,
  archiveSource: null,
  feedingGated: false,
  workspaceBacklog: null,
  watermark: null,
} as TaskCardModel

describe('TaskCard selection totals', () => {
  it('shows an indeterminate total instead of a partial total while selecting', () => {
    render(<TaskCard card={baseCard} nowMs={0} />)

    expect(
      screen.getByText('已处理 10 · 已知 1,000+ 条（仍在计算） · 总量未定')
    ).toBeVisible()
    expect(screen.queryByText(/1,000 \/ 1,000/)).not.toBeInTheDocument()
    expect(screen.getByRole('progressbar')).toHaveAttribute(
      'aria-label',
      '正在计算选择集，总量未定'
    )
  })
})

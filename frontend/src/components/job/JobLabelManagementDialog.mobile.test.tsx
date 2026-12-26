import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { JobLabelDialog } from './JobLabelDialog'
import { JobLabelManagementDialog } from './JobLabelManagementDialog'
import { makeJob } from '../../testing/fixtures'
import { TestQueryProvider } from '../../testing/testQueryClient'
import type { JobLabelRecord } from '../../api/jobLabels'

const apiMocks = vi.hoisted(() => ({
  fetchJobLabels: vi.fn(),
  fetchJobFacets: vi.fn(),
}))
vi.mock('../../api/jobLabels', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/jobLabels')>()
  return { ...actual, fetchJobLabels: apiMocks.fetchJobLabels }
})
vi.mock('../../api/jobFacets', () => ({
  fetchJobFacets: apiMocks.fetchJobFacets,
}))

const longName =
  '\u{1F6A8} 需要内容负责人复核的超长标签示例——含数学公式与 Localization'
const labels: JobLabelRecord[] = [
  {
    id: 'l1',
    workspace_id: 'ws1',
    name: longName,
    color: 'red',
    job_count: 1,
    created_at: '',
    updated_at: '',
  },
]
const originalMatchMedia = globalThis.matchMedia

beforeEach(() => {
  vi.clearAllMocks()
  apiMocks.fetchJobLabels.mockResolvedValue({
    labels,
    palette: [
      'blue',
      'orange',
      'green',
      'purple',
      'red',
      'teal',
      'pink',
      'brown',
    ],
  })
  apiMocks.fetchJobFacets.mockResolvedValue({
    workspace_id: 'ws1',
    total: 0,
    status_counts: {},
    version_counts: {},
    node_counts: {},
  })
  globalThis.matchMedia = ((query: string) => ({
    matches: query === '(max-width:760px)',
    media: query,
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => false,
  })) as unknown as typeof globalThis.matchMedia
})

afterEach(() => {
  globalThis.matchMedia = originalMatchMedia
})

describe('job label dialogs at a 390px mobile breakpoint', () => {
  it('uses a full-screen add dialog with keyboard-operable named colors', async () => {
    const user = userEvent.setup()
    render(
      <TestQueryProvider>
        <JobLabelDialog
          open
          workspaceId="ws1"
          jobs={[makeJob()]}
          visibleCount={1}
          canEdit
          onClose={vi.fn()}
        />
      </TestQueryProvider>
    )

    await screen.findByRole('textbox', { name: '标签名称' })
    await screen.findByText(longName)
    expect(
      document.querySelector('.MuiDialog-paperFullScreen')
    ).toBeInTheDocument()
    const pink = screen.getByRole('radio', { name: /粉色/ })
    act(() => pink.focus())
    await user.keyboard(' ')
    expect(pink).toBeChecked()
    expect(screen.getByRole('button', { name: '创建并添加' })).toBeDisabled()
  })

  it('keeps long unicode labels usable in a full-screen management dialog', async () => {
    const user = userEvent.setup()
    render(
      <TestQueryProvider>
        <JobLabelManagementDialog
          open
          workspaceId="ws1"
          canEdit
          onClose={vi.fn()}
        />
      </TestQueryProvider>
    )

    await user.click(
      await screen.findByRole('button', {
        name: `编辑标签 ${longName}，1 个关联任务`,
      })
    )
    expect(
      document.querySelector('.MuiDialog-paperFullScreen')
    ).toBeInTheDocument()
    expect(screen.getByRole('textbox', { name: '标签名称' })).toHaveValue(
      longName
    )
    expect(screen.getByRole('textbox', { name: '标签名称' })).toHaveFocus()
    expect(screen.getAllByRole('radio')).toHaveLength(8)
  })

  it('puts initial focus on cancel in the full-screen workspace delete confirmation', async () => {
    const user = userEvent.setup()
    render(
      <TestQueryProvider>
        <JobLabelManagementDialog
          open
          workspaceId="ws1"
          canEdit
          onClose={vi.fn()}
        />
      </TestQueryProvider>
    )

    await user.click(
      await screen.findByRole('button', {
        name: `删除标签 ${longName} 并移除全部 1 个关联`,
      })
    )
    expect(
      document.querySelector('.MuiDialog-paperFullScreen')
    ).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '取消' })).toHaveFocus()
  })
})

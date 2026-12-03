import { describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { TaskCardFooter, type TaskCardActions } from './TaskCardFooter'
import type {
  TaskCardKind,
  TaskCardModel,
  TaskCardStatus,
} from './taskCardModel'

const actions: TaskCardActions = {
  onPause: vi.fn(),
  onResume: vi.fn(),
  onConfirm: vi.fn(),
  onCancel: vi.fn(),
  onArchive: vi.fn(),
  onViewJobs: vi.fn(),
  onViewResults: vi.fn(),
}

const baseCard = {
  id: 'run-control',
  kind: 'run-batch',
  status: 'running',
  icon: 'add_task',
  title: '批量创建',
  subtitle: '添加条目',
  refLabel: '运行',
  refId: 'run-control',
  startedAt: null,
  finishedAt: null,
  processed: 0,
  total: 1,
  okCount: 1,
  okLabel: '新建',
  skippedCount: 0,
  skipNote: '',
  failedCount: 0,
  failedLowerBound: false,
  reasons: [],
  downloadUrl: 'https://example.com/package.zip',
  controllable: true,
  errorMessage: '',
  createdBy: 'tester',
  archivedAt: null,
  archiveSource: null,
  feedingGated: false,
  workspaceBacklog: null,
  watermark: null,
} as TaskCardModel

const cases: {
  status: TaskCardStatus
  mutations: string[]
  readOnly: string[]
}[] = [
  { status: 'running', mutations: ['暂停', '取消'], readOnly: [] },
  { status: 'paused', mutations: ['继续', '取消'], readOnly: [] },
  { status: 'queued', mutations: ['取消'], readOnly: [] },
  {
    status: 'done',
    mutations: ['归档'],
    readOnly: ['下载打包', '查看任务', '逐条结果'],
  },
  { status: 'failed', mutations: ['归档'], readOnly: ['查看任务', '逐条结果'] },
  {
    status: 'cancelled',
    mutations: ['归档'],
    readOnly: ['查看任务', '逐条结果'],
  },
]

function renderFooter(
  kind: TaskCardKind,
  status: TaskCardStatus,
  controlsAllowed: boolean
) {
  return render(
    <TaskCardFooter
      card={{ ...baseCard, kind, status }}
      nowMs={0}
      readonly={false}
      controlsAllowed={controlsAllowed}
      actions={actions}
    />
  )
}

describe('TaskCardFooter controlsAllowed', () => {
  it.each(cases)(
    'gates %s mutations for run-batch and job-batch-op',
    ({ status, mutations, readOnly }) => {
      for (const kind of ['run-batch', 'job-batch-op'] as const) {
        const viewer = renderFooter(kind, status, false)
        for (const name of mutations) {
          expect(screen.queryByRole('button', { name })).not.toBeInTheDocument()
        }
        if (readOnly.length === 0) {
          expect(screen.queryByRole('button')).not.toBeInTheDocument()
        }
        for (const name of readOnly) {
          if (kind === 'run-batch' && name === '逐条结果') continue
          const role = name === '下载打包' ? 'link' : 'button'
          expect(screen.getByRole(role, { name })).toBeInTheDocument()
        }
        viewer.unmount()

        const editor = renderFooter(kind, status, true)
        for (const name of mutations) {
          expect(screen.getByRole('button', { name })).toBeInTheDocument()
        }
        for (const name of readOnly) {
          if (kind === 'run-batch' && name === '逐条结果') continue
          const role = name === '下载打包' ? 'link' : 'button'
          expect(screen.getByRole(role, { name })).toBeInTheDocument()
        }
        editor.unmount()
      }
    }
  )
})

import { memo } from 'react'
import { useNavigate } from 'react-router-dom'
import { useMediaQuery } from '@mui/material'
import { JOB_STATUS_LABELS } from '../../labels'
import type { JobSummary, JobNodeSummary } from '../../types/jobTypes'
import { JobListItemDescription } from './JobListItemDescription'
import { JobLabelChips } from './JobLabelChip'
import { JobListItemDiagnosis } from './JobListItemDiagnosis'
import { JobNodeStepper } from './JobNodeStepper'
import styles from './JobListItem.module.css'

const TITLE_MAX_LEN = 30

export interface JobListItemProps {
  job: JobSummary
  selected: boolean
  selectMode: boolean
  onToggleSelect: (jobId: string) => void
  workspaceId?: string
}

const STATUS_CLASS: Record<string, string> = {
  running: styles.running,
  completed: styles.completed,
  failed: styles.failed,
  awaiting_approval: styles.awaitingApproval,
}

function statusClass(status: string): string {
  return STATUS_CLASS[status] ?? styles.pending
}

function activeLabelClass(nodeStatus: string): string {
  return nodeStatus === 'running' ? styles.running : ''
}

function progressText(job: JobSummary): string {
  const completed = job.completed_nodes ?? 0
  const total = job.total_nodes ?? 0
  if (total <= 0) return '—'
  return `${completed}/${total}`
}

function currentNodeSummary(job: JobSummary): JobNodeSummary | undefined {
  const summaries = job.node_summaries ?? []

  if (summaries.length === 0 && (job.total_nodes ?? 0) > 0) {
    return {
      node_key: 'pending-start',
      label: '待调度',
      status: 'pending',
      error_message: '',
    }
  }

  if (job.active_node_key) {
    const found = summaries.find((n) => n.node_key === job.active_node_key)
    if (found) return found
  }

  const running = summaries.find((n) => n.status === 'running')
  if (running) return running

  // 缺省回退链与 server _job_summary 的 active_node_key 解析同序（#1277）：
  // failed 在 awaiting_approval 之前（与 scheduler 的 job 级状态推导一致，
  // 并行分支「一门一败」时指向失败节点）；awaiting_approval/ready 同属
  // 「执行面当前所在」——停在审批门或就绪待跑时当前节点是门/就绪节点
  // 本身，不能落到下游首个 pending。
  const failed = summaries.find((n) => n.status === 'failed')
  if (failed) return failed
  const awaitingApproval = summaries.find(
    (n) => n.status === 'awaiting_approval'
  )
  if (awaitingApproval) return awaitingApproval
  const ready = summaries.find((n) => n.status === 'ready')
  if (ready) return ready

  if (job.status === 'failed') {
    return (
      summaries.find((n) => n.status === 'stale') ??
      summaries[summaries.length - 1]
    )
  }
  if (job.status === 'completed') {
    const completed = summaries.filter((n) => n.status === 'completed')
    return completed[completed.length - 1] ?? summaries[summaries.length - 1]
  }

  return (
    summaries.find((n) => n.status === 'pending') ??
    summaries.find((n) => n.status === 'stale') ??
    summaries[0]
  )
}

// Memoized: the job list re-renders on every SSE patch batch (jobsById is
// rebuilt), but only the rows whose job object actually changed should render.
// The virtual-row parents must pass stable props (jobId + a toggle callback
// that takes the id) for this memo to hold.
export const JobListItem = memo(function JobListItem({
  job,
  selected,
  selectMode,
  onToggleSelect,
  workspaceId,
}: JobListItemProps) {
  const navigate = useNavigate()
  const compactLabels =
    useMediaQuery('(max-width:760px)') &&
    Boolean(job.label_details?.length || job.labels?.length)

  const handleRowClick = () => {
    if (workspaceId) {
      navigate(`/workspaces/${workspaceId}/jobs/${job.id}`)
    }
  }

  const currentSummary = currentNodeSummary(job)
  const status = job.status

  return (
    <div
      className={styles.row}
      data-job={job.id}
      onClick={handleRowClick}
      role="button"
      tabIndex={0}
      onKeyDown={(e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault()
          handleRowClick()
        }
      }}
      title={`${job.title || job.source_id} · ${progressText(job)}`}
    >
      {selectMode && (
        <input
          type="checkbox"
          className={styles.checkbox}
          checked={selected}
          onChange={(e) => {
            e.stopPropagation()
            onToggleSelect(job.id)
          }}
          onClick={(e) => e.stopPropagation()}
          aria-label={`选择任务 ${job.source_id}`}
        />
      )}
      <div className={styles.main}>
        <div className={styles.title}>
          {job.title
            ? job.title.length > TITLE_MAX_LEN
              ? job.title.slice(0, TITLE_MAX_LEN) + '…'
              : job.title
            : '未命名'}
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          {!compactLabels && <JobListItemDescription job={job} />}
          <JobLabelChips job={job} workspaceId={workspaceId} />
        </div>
      </div>
      <div className={styles.statusEnd}>
        <div className={styles.statusEndRow}>
          <JobListItemDiagnosis job={job} workspaceId={workspaceId} />
          {currentSummary && !compactLabels && (
            <span
              className={`${styles.activeLabel} ${activeLabelClass(currentSummary.status)}`}
              title={currentSummary.label}
            >
              {currentSummary.label}
            </span>
          )}
          <div style={{ width: compactLabels ? 96 : undefined, flexShrink: 0 }}>
            <JobNodeStepper
              nodeSummaries={job.node_summaries ?? []}
              activeNodeKey={currentSummary?.node_key}
              totalNodes={job.total_nodes ?? 0}
            />
          </div>
          {job.packed ? <span className={styles.packed}>已打包</span> : null}
          {job.execution_control?.paused && job.status !== 'paused' ? (
            <span
              className={styles.pausedBadge}
              title={job.execution_control.pause_reason || undefined}
            >
              已暂停
            </span>
          ) : null}
          <span className={`${styles.badge} ${statusClass(status)}`}>
            {JOB_STATUS_LABELS[job.status] || job.status}
          </span>
        </div>
      </div>
    </div>
  )
})

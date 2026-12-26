import { memo } from 'react'
import { useNavigate } from 'react-router-dom'
import { Box, useMediaQuery } from '@mui/material'
import { JOB_STATUS_LABELS } from '../../labels'
import type { JobSummary } from '../../types/jobTypes'
import { currentNodeSummary, progressText } from './JobListItemSummary'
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
      style={{
        paddingBlock: compactLabels ? 1 : undefined,
        columnGap: compactLabels ? 4 : undefined,
      }}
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
        <div
          className={styles.statusEndRow}
          style={{ gap: compactLabels ? 4 : undefined }}
        >
          <JobListItemDiagnosis job={job} workspaceId={workspaceId} />
          {currentSummary && !compactLabels && (
            <span
              className={`${styles.activeLabel} ${activeLabelClass(currentSummary.status)}`}
              title={currentSummary.label}
            >
              {currentSummary.label}
            </span>
          )}
          <Box
            sx={{
              width: compactLabels ? 60 : undefined,
              flexShrink: 0,
              '& > *': { minWidth: compactLabels ? 0 : undefined },
            }}
          >
            <JobNodeStepper
              nodeSummaries={job.node_summaries ?? []}
              activeNodeKey={currentSummary?.node_key}
              totalNodes={job.total_nodes ?? 0}
            />
          </Box>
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

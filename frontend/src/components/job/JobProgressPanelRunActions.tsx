import type { NodeRun } from '../../types/jobTypes'
import { TokenUsageRunDetail } from '../tokenUsage/TokenUsageRunDetail'
import {
  hasPublicMemoHit,
  JobProgressPanelMemoReuse,
} from './JobProgressPanelMemoDialog'
import { RunActionIcon } from './RunDetailsDialog'
import styles from './JobProgressPanel.module.css'

export function JobProgressPanelRunActions({
  jobId,
  nodeLabel,
  run,
  onOpenLog,
}: {
  jobId: string
  nodeLabel: string
  run: NodeRun | undefined
  onOpenLog: (target: {
    nodeLabel: string
    runId: number
    trigger: HTMLButtonElement
  }) => void
}) {
  if (!run) return null
  return (
    <div className={styles.runActions} role="group" aria-label="节点运行操作">
      {hasPublicMemoHit(run) && <JobProgressPanelMemoReuse run={run} />}
      {run.log_path && (
        <button
          type="button"
          className={styles.logBtn}
          onClick={(event) =>
            onOpenLog({
              nodeLabel,
              runId: run.id,
              trigger: event.currentTarget,
            })
          }
          aria-haspopup="dialog"
        >
          <RunActionIcon name="description" />
          日志
        </button>
      )}
      <TokenUsageRunDetail jobId={jobId} run={run} />
    </div>
  )
}

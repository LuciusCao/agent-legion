import { useId, useState } from 'react'
import {
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  IconButton,
} from '@mui/material'
import type { NodeRun } from '../../types/jobTypes'
import { MaterialIcon } from '../MaterialIcon'
import { TokenUsageRunDetail } from '../tokenUsage/TokenUsageRunDetail'
import memoStyles from './JobProgressPanelMemo.module.css'
import styles from './JobProgressPanel.module.css'

export type MemoRun = Pick<
  NodeRun,
  'id' | 'status' | 'started_at' | 'memo_reuse'
> & {
  runner?: string
}

export function hasPublicMemoHit(run: MemoRun | null | undefined): boolean {
  return run?.runner === 'memo_hit' && run.memo_reuse != null
}

function fingerprintSummary(value: string) {
  return value.length > 24 ? `${value.slice(0, 12)}…${value.slice(-12)}` : value
}

export function JobProgressPanelMemoReuse({ run }: { run: MemoRun }) {
  const [open, setOpen] = useState(false)
  const titleId = useId()
  const dialogId = `${titleId}-dialog`
  if (!hasPublicMemoHit(run)) return null
  const reuse = run.memo_reuse!
  const closeDialog = () => setOpen(false)
  return (
    <section className={memoStyles.memoDetails} aria-label="缓存复用结果">
      <button
        type="button"
        className={memoStyles.memoHitStatus}
        onClick={() => setOpen(true)}
        aria-haspopup="dialog"
        aria-controls={open ? dialogId : undefined}
      >
        <MaterialIcon
          name="inventory_2"
          className={memoStyles.metaIcon}
          sx={{ fontSize: 14 }}
        />
        缓存命中
      </button>
      <Dialog
        id={dialogId}
        open={open}
        onClose={closeDialog}
        aria-labelledby={titleId}
        fullWidth
        maxWidth="sm"
      >
        <DialogTitle
          id={`${titleId}-heading`}
          className={memoStyles.memoDialogTitle}
        >
          <span id={titleId}>缓存命中详情</span>
          <IconButton
            aria-label="关闭缓存命中详情"
            onClick={closeDialog}
            size="small"
            autoFocus
          >
            <MaterialIcon name="close" />
          </IconButton>
        </DialogTitle>
        <DialogContent className={memoStyles.memoTraceBody}>
          <dl className={memoStyles.memoFacts}>
            <div>
              <dt>来源 Job</dt>
              <dd>
                <code title={reuse.source_job_id}>{reuse.source_job_id}</code>
              </dd>
            </div>
            <div>
              <dt>来源 node_run</dt>
              <dd>#{reuse.source_node_run_id}</dd>
            </div>
            <div>
              <dt>来源 generation</dt>
              <dd>{reuse.source_execution_generation}</dd>
            </div>
            <div>
              <dt>精确指纹</dt>
              <dd>
                <code title={reuse.fingerprint_hash}>
                  SHA-256 {fingerprintSummary(reuse.fingerprint_hash)}
                </code>
              </dd>
            </div>
          </dl>
          <p className={memoStyles.memoCopy}>
            输入内容、code_hash
            与有效配置完全匹配；仅恢复权威产物。来源标识用于追溯，来源历史可能已删除。
          </p>
          <p className={memoStyles.memoZeroExecution}>
            本次未真实执行节点 · Runner: memo_hit · Worker{' '}
            {reuse.worker_claim_count} · 沙箱 {reuse.sandbox_start_count} ·
            业务外部 HTTP {reuse.business_external_http_count}
          </p>
        </DialogContent>
        <DialogActions>
          <Button onClick={closeDialog}>关闭</Button>
        </DialogActions>
      </Dialog>
    </section>
  )
}

export function JobProgressPanelRunActions({
  jobId,
  nodeLabel,
  run,
  onOpenLog,
}: {
  jobId: string
  nodeLabel: string
  run: NodeRun | undefined
  onOpenLog: (target: { nodeLabel: string; runId: number }) => void
}) {
  if (!run) return null
  const logButton = run.log_path ? (
    <button
      className={styles.logBtn}
      onClick={() => onOpenLog({ nodeLabel, runId: run.id })}
    >
      <MaterialIcon
        name="description"
        className={styles.toggleIcon}
        sx={{ fontSize: 14 }}
      />
      查看日志
    </button>
  ) : null
  if (!hasPublicMemoHit(run)) return logButton
  return (
    <div className={styles.runActions} role="group" aria-label="节点运行操作">
      <JobProgressPanelMemoReuse run={run} />
      {logButton}
      <TokenUsageRunDetail jobId={jobId} run={run} />
    </div>
  )
}
